"""Boot-local confirmation capabilities. Native handlers, never execution approval.

The host deduplicates factories by qualname on each live adapter. Each plugin
registration owns a fresh factory incarnation so native rediscovery can rewire
its handlers after unload, without reviving the previous registration's buttons.
"""
import asyncio
import logging
from dataclasses import dataclass, replace
import secrets
import time

from .connect_store import ConnectDenied

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Capability:
    request: str
    action: str
    origin: object
    adapter: object
    native: object
    message: str
    expires: float


class ConnectButtons:
    PREFIX = 'cmx1:'
    DENIED = 'Кнопка недоступна или устарела. Используйте команду из запроса.'

    def __init__(self, connect, ctx, handle):
        self.connect = connect
        self.handle = handle
        self.manager = getattr(ctx, '_manager', None)
        self.entry = self.manager._plugin_commands.get('connectmax') if self.manager is not None else None
        self.closed = False
        self.transports = {}
        self.dispatchers = {}
        self.pending = {}
        self.cleanup = []
        self.transport_cleanup = {}
        register = getattr(ctx, 'register_platform_handler', None)
        unload = getattr(ctx, 'on_unload', None)
        if register is not None and unload is not None:
            # A nonce belongs to this registration, not the module or each rewire.
            # Use function wrappers: a bound method's qualname cannot be assigned.
            incarnation = secrets.token_hex(16)
            for platform, factory in (('telegram', self.telegram_factory), ('max', self.max_factory)):
                def wire(native, adapter, factory=factory):
                    return factory(native, adapter)
                wire.__qualname__ = f'{factory.__qualname__}.{incarnation}'
                register(platform, wire)
            unload(self.close)

    def active(self):
        return (not self.closed and self.manager is not None and self.handle is not None and self.handle.active and
                self.manager._plugin_commands.get('connectmax') is self.entry)

    def close(self):
        self.closed = True
        self.pending.clear()
        self.transports.clear()
        self.dispatchers.clear()
        self.connect.origins.clear()
        for cleanup in self.cleanup:
            cleanup()
        self.cleanup.clear()

    def telegram_factory(self, native, adapter):
        # Lazy optional SDK: MAX-only installs do not need python-telegram-bot.
        from telegram.ext import Application, CallbackQueryHandler, ApplicationHandlerStop
        from gateway.platforms.base import BasePlatformAdapter
        # Bundled adapters are loaded under profile-specific host namespaces. A
        # second source-path import creates a different class for the same code.
        if (not self.active() or not isinstance(native, Application) or
                not isinstance(adapter, BasePlatformAdapter) or adapter.platform.value != 'telegram' or
                getattr(adapter, '_app', None) is not native):
            return
        if self.transports.get(adapter) is native:
            return
        if adapter in self.transport_cleanup:
            self.transport_cleanup[adapter]()
        async def callback(update, context):
            query = update.callback_query
            notice = self.DENIED
            committed = False
            try:
                from telegram import Message
                msg = query.message
                actor = query.from_user
                if (not isinstance(msg, Message) or actor is None or actor.is_bot is not False or
                        msg.from_user is None or msg.from_user.id != native.bot.id):
                    raise ConnectDenied('Missing human callback')
                # Only immutable native callback fields; never message.from_user as clicker.
                kind = 'group' if msg.chat.type in {'group', 'supergroup'} else 'dm'
                if msg.chat.type not in {'private', 'group', 'supergroup'}:
                    raise ConnectDenied('Unsupported chat')
                source = adapter.build_source(str(msg.chat.id), user_id=str(actor.id), chat_type=kind,
                    thread_id=adapter._effective_message_thread_id(msg), is_bot=False,
                    message_id=str(msg.message_id))
                gateway = self.connect.gateway() if self.connect.gateway else None
                if gateway is None:
                    raise ConnectDenied('Gateway unavailable')
                gateway._canonicalize(source)
                notice = self.apply(query.data, gateway, source, adapter, native, str(msg.message_id))
                committed = True
            except Exception:
                pass
            # No network await occurs before the shared synchronous commit path.
            try:
                await query.answer(text=notice[:180])
            except Exception:
                pass
            if committed and self.active() and self._native_current(adapter, native):
                try:
                    from telegram import InlineKeyboardMarkup
                    await query.edit_message_text(text=notice, reply_markup=InlineKeyboardMarkup([]))
                except Exception as error:
                    logger.warning('Telegram connection feedback edit failed (%s)', type(error).__name__)
            if self.active():
                raise ApplicationHandlerStop
        handler = CallbackQueryHandler(callback, pattern=r'^cmx1:[A-Za-z0-9_-]{32}$')
        # Core registers a broad callback in group 0. A distinct earlier group
        # works regardless of discovery order; stop only this owned prefix.
        native.add_handler(handler, group=-40)
        cleanup = lambda: native.remove_handler(handler, group=-40)
        self.cleanup.append(cleanup)
        self.transport_cleanup[adapter] = cleanup
        self.transports[adapter] = native

    def max_factory(self, native, adapter):
        from .adapter import MaxAdapter
        from .interactive import InteractionRejected
        from gateway.platforms.base import BasePlatformAdapter
        # Rediscovery creates a new class while the host retains the connected
        # adapter. Require our scoped class lineage, the native base and client;
        # matching attributes alone must not admit a foreign platform adapter.
        own_adapter = any(cls.__module__ == MaxAdapter.__module__ and cls.__qualname__ == MaxAdapter.__qualname__
                          for cls in type(adapter).__mro__)
        if (not self.active() or not isinstance(adapter, BasePlatformAdapter) or not own_adapter or
                adapter.platform.value != 'max' or adapter.client is not native):
            return
        if self.transports.get(adapter) is native and self.dispatchers.get(adapter) is adapter.interactions:
            return
        if adapter in self.transport_cleanup:
            self.transport_cleanup[adapter]()
        dispatcher = adapter.interactions
        async def callback(interaction):
            try:
                gateway = self.connect.gateway() if self.connect.gateway else None
                if gateway is None or interaction.source is None:
                    raise ConnectDenied('Missing callback receipt')
                notice = self.apply(interaction.data.get('cap'), gateway, interaction.source,
                                    adapter, native, interaction.binding.message_id)
            except Exception:
                raise InteractionRejected(self.DENIED) from None
            try:
                await native.request('PUT', '/messages', params={'message_id': interaction.binding.message_id},
                                     json={'text': notice, 'attachments': []})
            except Exception as error:
                # The grant is already committed; never replay it after an edit failure.
                logger.warning('MAX connection feedback edit failed (%s)', type(error).__name__)
            return notice
        cleanup = dispatcher.register('connectmax.v1', callback)
        self.cleanup.append(cleanup)
        self.transport_cleanup[adapter] = cleanup
        self.transports[adapter] = native
        self.dispatchers[adapter] = dispatcher

    def _native_current(self, adapter, native):
        if self.transports.get(adapter) is not native:
            return False
        if adapter.platform.value == 'max':
            return adapter.client is native and adapter.interactions is self.dispatchers.get(adapter)
        return getattr(adapter, '_app', None) is native

    def issue(self, request, action, origin, adapter, native, message):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v.expires > now}
        if len(self.pending) >= 512:
            raise ConnectDenied('Button capacity reached')
        token = self.PREFIX + secrets.token_urlsafe(24)
        self.pending[token] = Capability(request, action, origin, adapter, native, str(message), now + 300)
        return token

    def apply(self, token, gateway, source, adapter, native, message):
        cap = self.pending.get(token)
        if (not self.active() or cap is None or cap.expires <= time.monotonic() or
                cap.adapter is not adapter or cap.native is not native or cap.message != str(message) or
                not self._native_current(adapter, native)):
            raise ConnectDenied('Stale button')
        from gateway.session_identity import identity_of
        identity = identity_of(source)
        if identity is None or identity.adapter() is not adapter or self.connect._origin(gateway, source) != cap.origin:
            raise ConnectDenied('Wrong callback authority')
        # Consume without awaiting; paired action becomes unusable through the same DB transition.
        del self.pending[token]
        return self.connect.action(gateway, source, cap.request, cap.action)

    async def notice(self, gateway, source, origin, request, text):
        from gateway.session_identity import identity_of
        identity = identity_of(source)
        adapter = gateway._delivery_adapter_for(source)
        native = self.transports.get(adapter)
        if (not self.active() or identity is None or adapter is not identity.adapter() or
                native is None or not self._native_current(adapter, native)):
            return await self.connect._send(gateway, source, text)
        metadata = {'thread_id': source.thread_id} if source.thread_id else {}
        if source.scope_id:
            metadata['scope_id'] = source.scope_id
        if source.platform.value == 'max':
            return await self.max_notice(adapter, native, source, origin, request, text, metadata)
        from .connectmax import control_text
        text = control_text(text, source.platform.value)
        tokens = []
        # Unknown send outcome is inert. Only keyboard failure after explicit text
        # delivery leaves the universal typed path usable. No duplicate text send.
        async with asyncio.timeout(15):
            result = await adapter.send(source.chat_id, text, metadata=metadata)
        if result.success is not True or not result.message_id:
            return False
        try:
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup
            if not self.active() or not self._native_current(adapter, native):
                return False
            for action in ('confirm', 'cancel'):
                tokens.append(self.issue(request, action, origin, adapter, native, result.message_id))
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton('Подключить', callback_data=tokens[0]),
                InlineKeyboardButton('Отменить', callback_data=tokens[1])]])
            async with asyncio.timeout(15):
                await native.bot.edit_message_reply_markup(chat_id=source.chat_id,
                    message_id=int(result.message_id), reply_markup=keyboard)
        except asyncio.CancelledError:
            for token in tokens:
                self.pending.pop(token, None)
            raise
        except Exception:
            for token in tokens:
                self.pending.pop(token, None)
        return self.active() and self._native_current(adapter, native)

    async def max_notice(self, adapter, native, source, origin, request, text, metadata):
        tokens = []
        try:
            for action in ('confirm', 'cancel'):
                tokens.append(self.issue(request, action, origin, adapter, native, 'pending'))
            buttons = [dict(label=label, namespace='connectmax.v1', action=action, data={'cap':token})
                       for label, action, token in zip(('Подключить', 'Отменить'), ('confirm', 'cancel'), tokens)]
            async with asyncio.timeout(15):
                result = await adapter.send_card(source.chat_id, text, actor_id=origin.actor,
                    session_key=adapter._source_session_key(source), buttons=buttons, metadata=metadata, ttl=300)
            delivered = result.success is True or (result.raw_response or {}).get('card_text_delivered') is True
            if not delivered or not result.message_id:
                return False
            if result.success is True:
                for token in tokens:
                    if token in self.pending:
                        self.pending[token] = replace(self.pending[token], message=str(result.message_id))
            else:
                for token in tokens:
                    self.pending.pop(token, None)
            return self.active() and self._native_current(adapter, native)
        except BaseException:
            for token in tokens:
                self.pending.pop(token, None)
            raise

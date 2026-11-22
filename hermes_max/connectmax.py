"""Native off-turn connection flow: exact home + explicit native admin + actor.

The hook consumes the event before generic dispatch. The command registration is
also a fail-closed fallback (CLI has no trusted gateway context). No core mutation,
config writer, session history, generic execution, or approval-owner inference.
"""
import asyncio
from dataclasses import replace
from pathlib import Path
import re
import weakref
from .connect_ingress import looks_control
from .connect_store import Origin, Candidate, ConnectDenied


def control_text(text, platform):
    """Telegram's native send path converts Markdown code to copyable entities."""
    if platform != 'telegram':
        return text
    text = re.sub(r'(?m)^(Код: )([A-Za-z0-9_-]+)', r'\1`\2`', text)
    return re.sub(r'/connectmax(?: [A-Za-z0-9_-]+){0,2}', lambda m: '`' + m[0] + '`', text)


class ConnectMax:
    def __init__(self):
        self.gateway = None
        self.origins = {}
        self.buttons = None

    def factory(self, config):
        from .adapter import MaxAdapter
        return MaxAdapter(config, connect_handler=self.claim)

    def command_fallback(self, raw_args='', *, source=None, **kwargs):
        # Registered commands receive source but NOT gateway. Never infer authority.
        return 'Подключение недоступно без проверенного gateway, home и явных прав управления.'

    @staticmethod
    def _origin(gateway, source):
        from gateway.session_identity import identity_of
        from gateway.slash_access import policy_for_runner_source
        identity = identity_of(source)
        if (identity is None or identity.transport_inferred or identity.adapter() is None or
                not source.user_id or source.is_bot is not False or
                source.platform.value in {'local', 'cli', 'webhook', 'api_server', 'ntfy', 'a2a', 'raft'}):
            raise ConnectDenied('No authenticated home source')
        owner = gateway._transport_owner(source)
        if owner is None or owner[0] is not identity.adapter():
            raise ConnectDenied('No receiving transport')
        primary = getattr(gateway, '_primary_profile_name', None) or 'default'
        config = gateway.config if identity.runtime_profile == primary else gateway._profile_configs.get(identity.runtime_profile)
        if config is None:
            raise ConnectDenied('No profile configuration')
        home = config.get_home_channel(source.platform)
        if (home is None or home.platform != source.platform or str(home.chat_id) != str(source.chat_id) or
                str(home.thread_id or '') != str(source.thread_id or '') or
                str(home.scope_id or '') != str(source.scope_id or '')):
            raise ConnectDenied('Not the current exact home')
        policy = policy_for_runner_source(gateway, source)
        if not policy.enabled or not policy.is_admin(source.user_id) or not gateway._is_user_authorized_for_source(source):
            raise ConnectDenied('Native management permission required')
        return Origin(identity.runtime_profile, str(identity.runtime_home.resolve()), source.platform.value,
                      str(source.chat_id), str(source.thread_id or ''), str(source.user_id), identity.transport_profile,
                      str(source.scope_id or ''))

    @staticmethod
    def _max_adapter(gateway, origin):
        from gateway.config import Platform
        from gateway.platforms.base import BasePlatformAdapter
        from .connect_store import ConnectStore
        adapter = gateway._adapters_for_profile(origin.profile).get(Platform('max'))
        if (not isinstance(adapter, BasePlatformAdapter) or adapter.platform != Platform('max') or
                adapter.state_dir.resolve() != Path(origin.home)/'max-platform'):
            raise ConnectDenied('No MAX adapter belonging to this profile')
        if not adapter.connect_grants_enabled() or adapter._authorization_check is None:
            raise ConnectDenied('Explicit MAX DM and group management policies required')
        # Hot discovery keeps the live transport. Reopen only our store facade so
        # persisted Origin values use the current registration's model classes.
        if adapter.connect_store is not None and type(adapter.connect_store) is not ConnectStore:
            adapter.connect_store.close()
            adapter.connect_store = None
        return adapter

    @staticmethod
    async def _send(gateway, source, text, *, copy_text=None):
        from gateway.session_identity import identity_of
        identity = identity_of(source)
        adapter = gateway._delivery_adapter_for(source)
        if identity is None or adapter is None or adapter is not identity.adapter():
            return False
        metadata = {'thread_id': source.thread_id} if source.thread_id else {}
        if source.scope_id:
            metadata['scope_id'] = source.scope_id
        text = control_text(text, source.platform.value)
        if source.platform.value == 'max':
            # Control text is literal, notably URL-safe code underscores.
            import html
            text = html.escape(text, quote=False)
            metadata['format'] = 'html'
        try:
            async with asyncio.timeout(15):
                copy_sender = getattr(adapter, 'send_copy', None)
                if source.platform.value == 'max' and copy_text is not None and callable(copy_sender):
                    result = await copy_sender(source.chat_id, text, copy_text,
                                               language='shell', metadata=metadata)
                else:
                    result = await adapter.send(source.chat_id, text, metadata=metadata)
            return result.success is True
        except Exception:
            # Never expose transport exception bodies (may contain content/credentials).
            return False

    async def pre_dispatch(self, *, event, gateway, **kwargs):
        text = event.text
        if not looks_control(text):
            return None
        # FIRST, before imports, stores, authorization, delivery or other awaits can fail.
        event.text = ''
        event.raw_message = None
        event.reply_to_text = None
        event.channel_context = None
        event.metadata = {}
        result = {'action': 'skip', 'reason': 'MAX connection control consumed'}
        try:
            if event.internal or not event.allow_gateway_control:
                return result
            origin = self._origin(gateway, event.source)
            adapter = self._max_adapter(gateway, origin)
            adapter.connect_handler = self.claim
            store = adapter.load_connect_grants()
            policy = adapter.connect_policy()
            parts = str(text).strip().split()
            if not parts or parts[0] != '/connectmax':
                return result
            if len(parts) == 1 or parts[1:] == ['all']:
                group_all = parts[1:] == ['all']
                if group_all and event.source.chat_type not in {'dm', 'direct', 'private'}:
                    raise ConnectDenied('Group-wide scope requires a private home')
                if len(self.origins) >= 256 and origin.key() not in self.origins:
                    raise ConnectDenied('Origin capacity reached')
                from gateway.session_identity import replace_source
                snapshot = replace_source(event.source)
                self.gateway = weakref.ref(gateway)
                self.origins[origin.key()] = snapshot
                code = store.issue(origin, policy, mode='all' if group_all else 'pair')
                instruction = (
                    'Запрос доступа для всех участников-людей одной группы, без прав управления. '
                    'Уже связанный владелец MAX должен отправить в нужной группе: '
                    if group_all else 'Сначала отправьте боту MAX в личке: ')
                try:
                    sent = await self._send(gateway, snapshot,
                        'Код: '+code+'\nДействует 5 минут, одно использование. '+instruction+
                        '/connectmax '+code+'\nДоступ появится только после подтверждения здесь.',
                        copy_text='/connectmax '+code)
                except BaseException:
                    store.cancel(origin)
                    raise
                finally:
                    code = None
                if not sent:
                    store.cancel(origin)
                return result
            if parts[1:] == ['revoke']:
                store.revoke(origin)
                adapter.sync_connect_grants()
                await self._send(gateway, event.source, 'Связь и все выданные из этой home права MAX отозваны. Ручные списки не изменены.')
                return result
            if parts[1:] == ['cancel'] or (len(parts) == 3 and parts[1] == 'cancel' and re.fullmatch('[a-f0-9]{32}', parts[2])):
                store.cancel(origin, parts[2] if len(parts) == 3 else None)
                await self._send(gateway, event.source, 'Запрос подключения отменён. Новых прав не выдано.')
                return result
            if len(parts) == 3 and parts[1] == 'confirm' and re.fullmatch('[a-f0-9]{32}', parts[2]):
                message = self.action(gateway, event.source, parts[2], 'confirm')
                await self._send(gateway, event.source, message)
                return result
        except asyncio.CancelledError:
            raise
        except Exception:
            # Fail closed even on store/serialization/transport failures. No raw input logs.
            return result
        return result

    def action(self, gateway, source, request, action):
        """One synchronous authority/transaction path for typed and button actions."""
        origin = self._origin(gateway, source)
        adapter = self._max_adapter(gateway, origin)
        store = adapter.load_connect_grants()
        policy = adapter.connect_policy()
        row = store.pending(request)
        if row is None or row[:3] != (origin, policy, 'ready'):
            raise ConnectDenied('Request expired or changed')
        if row[3].kind == 'chat_all' and source.chat_type not in {'dm', 'direct', 'private'}:
            raise ConnectDenied('Group-wide scope requires a private home')
        if action == 'cancel':
            store.cancel(origin, request)
            return 'Запрос подключения отменён. Новых прав не выдано.'
        if action != 'confirm' or not self._candidate_supported(adapter, row[3]):
            raise ConnectDenied('Native policy refuses this candidate')
        # No await between final live authority check, atomic commit and mirror.
        if self._origin(gateway, source) != origin or self._max_adapter(gateway, origin) is not adapter:
            raise ConnectDenied('Authority changed')
        if not store.confirm(request, origin, adapter.connect_policy()):
            raise ConnectDenied('Request unavailable')
        adapter.sync_connect_grants()
        if row[3].kind == 'chat_all':
            return ('Подключено. Обычный доступ для всех участников-людей только группы chat:'+row[3].chat+
                    '. Другие чаты и лички не открыты; новых прав управления нет.')
        return 'Подключено. Доступ разрешён только подтверждённой паре MAX-пользователь и чат, без новых прав управления.'

    @staticmethod
    def _candidate_supported(adapter, candidate):
        """Exercise the ACTUAL core callback against the proposed derived user mirror.

        Synchronous, no await/no event admission. Restore exactly even on error.
        Native env/global allowlists can override extra; never weaken that decision.
        """
        from gateway.slash_access import _coerce_id_list
        if candidate.kind not in {'dialog', 'chat', 'chat_all'}:
            return False
        key = 'allow_from' if candidate.kind == 'dialog' else 'group_allow_from'
        present, old = key in adapter.config.extra, adapter.config.extra.get(key)
        try:
            adapter.config.extra[key] = sorted(set(_coerce_id_list(old)) | {candidate.user})
            kind = 'dm' if candidate.kind == 'dialog' else 'group'
            return adapter._authorization_check(candidate.user, kind, 'chat:'+candidate.chat) is True
        finally:
            if present:
                adapter.config.extra[key] = old
            else:
                adapter.config.extra.pop(key, None)

    async def claim(self, adapter, control):
        gateway = self.gateway() if self.gateway is not None else None
        if gateway is None or not adapter.connect_grants_enabled():
            return
        store = adapter.load_connect_grants()
        candidate = Candidate(control['user'], control['chat'], control['kind'])
        request = store.claim_digest(control['digest'], candidate)
        if request is None:
            return
        row = store.pending(request)
        if row is None:
            return
        origin, policy, state, candidate = row
        source = self.origins.get(origin.key())
        try:
            if (source is None or self._origin(gateway, source) != origin or
                    self._max_adapter(gateway, origin) is not adapter or policy != adapter.connect_policy()):
                raise ConnectDenied('Origin changed')
            if candidate.kind == 'chat_all' and source.chat_type not in {'dm', 'direct', 'private'}:
                raise ConnectDenied('Group-wide scope requires a private home')
            # Canonical receiving MAX transport/profile, not user supplied profile metadata.
            from gateway.session_identity import identity_of
            received = adapter.build_source('chat:'+candidate.chat, user_id=candidate.user,
                                            chat_type='dm' if candidate.kind == 'dialog' else 'group')
            gateway._canonicalize(received)
            identity = identity_of(received)
            if identity is None or identity.runtime_profile != origin.profile or identity.adapter() is not adapter:
                raise ConnectDenied('Candidate transport scope mismatch')
            if not self._candidate_supported(adapter, candidate):
                raise ConnectDenied('Native policy refuses candidate')
            store.notice_started(request)
            text = (
                'Запрос подключения MAX.\nПользователь: user:'+candidate.user+'\nЧат: chat:'+candidate.chat+
                '\nТип: '+candidate.kind+'\nДоступ ещё не выдан. Подтверждает только инициатор в этой home.\n'
                '/connectmax confirm '+request+'\n/connectmax cancel '+request)
            if candidate.kind == 'chat_all':
                text = ('ВНИМАНИЕ: подтверждение выдаст обычный доступ для всех участников-людей '
                        '(включая будущих) только группы chat:'+candidate.chat+
                        '. Не только указанному владельцу. Другие группы и лички не открываются; '
                        'права управления не выдаются.\n'+text)
            if self.buttons is not None:
                sent = await self.buttons.notice(gateway, source, origin, request, text)
            else:
                sent = await self._send(gateway, source, text)
            if sent:
                # A policy/home change while send awaited cannot arm confirmation.
                if (self._origin(gateway, source) == origin and adapter.connect_policy() == policy and
                        self._max_adapter(gateway, origin) is adapter):
                    store.notice_done(request)
                    return
        except asyncio.CancelledError:
            store.cancel(origin, request)
            raise
        except Exception:
            pass
        store.cancel(origin, request)

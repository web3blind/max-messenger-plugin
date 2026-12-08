"""Native core prompts, using genuine ingress + the registered TurnRunner owner.

The public send signatures contain no actor. Never infer one from a session key:
match the actual bound approval notify callback's TurnContext.source BY IDENTITY
against a snapshot recorded after native human ingress admission. Registration,
run-generation liveness, profile, transport and source fields must still match.
Restored/cloned/internal sources or hosts without this seam use core text fallback.
This is a version-sensitive READ-ONLY core seam; no callback or core is replaced.

Extensions remain independent: interactions.register(namespace, handler) returns
an unregister function that invalidates its capabilities. send_card still takes
explicit actor_id/session_key; Interaction.source comes only from native callback
admission. The native prompt consumer follows exactly that same button contract.
"""
from collections import OrderedDict
from dataclasses import dataclass
import secrets

from gateway.platforms.base import BasePlatformAdapter, SendResult
from .interactive import InteractionRejected


_FIELDS = ('platform', 'user_id', 'chat_id', 'chat_type', 'thread_id', 'scope_id',
           'profile', 'is_bot', 'profile_route_rejected', 'shared_session')


def fingerprint(source):
    return tuple(getattr(source, field, None) for field in _FIELDS)


@dataclass(frozen=True)
class Origin:
    source: object
    fields: tuple
    session: str
    message: str
    client: object
    dispatcher: object
    profile: object


class NativePrompts:
    def __init__(self, adapter):
        self.adapter = adapter
        self.origins = OrderedDict()
        self.cards = {}

    def remember(self, source, message):
        self.prune()
        if not isinstance(message, str) or not message:
            return
        a = self.adapter
        self.origins[id(source)] = Origin(source, fingerprint(source), a._source_session_key(source),
            message, a.client, a.interactions, getattr(a, '_owner_profile', None))
        while len(self.origins) > 512:
            self.origins.popitem(last=False)

    def close(self):
        for card in list(self.cards.values()):
            card['unregister']()
        self.cards.clear()
        self.origins.clear()

    def prune(self):
        for namespace, card in list(self.cards.items()):
            if card['entry'].event.is_set() or len(self.cards) >= 100:
                card['ready'] = False
                card['unregister']()
                self.cards.pop(namespace, None)

    async def retire(self, clarify_id, notice):
        from html import escape
        from .client import APIError
        a = self.adapter
        for namespace, card in list(self.cards.items()):
            if getattr(card['entry'], 'clarify_id', None) != clarify_id:
                continue
            card['ready'] = False
            card['unregister']()
            self.cards.pop(namespace, None)
            origin = card['owner'][0]
            if (not card.get('message') or origin.client is not a.client
                    or origin.dispatcher is not a.interactions
                    or origin.profile != getattr(a, '_owner_profile', None)):
                continue
            if a.projects is not None:
                a.projects.controls(origin.source.chat_id, card['message'], [])
            try:
                from .project_controls import tagged_html
                text = tagged_html(a, origin.source.chat_id, card['message'], escape(str(notice)))
                await origin.client.request('PUT', '/messages', params={'message_id': card['message']},
                    json={'text': text, 'format': 'html', 'attachments': []})
            except (APIError, OSError, ValueError):
                # Capability invalidation is local and already committed; never
                # retry a notice as another question when its edit is uncertain.
                continue

    async def acknowledge(self, card, notice):
        """Edit only the known prompt; a settled decision never authorizes a new POST."""
        from html import escape
        from .client import APIError
        origin = card['owner'][0]
        a = self.adapter
        if (not card.get('message') or origin.client is not a.client
                or origin.dispatcher is not a.interactions
                or origin.profile != getattr(a, '_owner_profile', None)):
            return
        if a.projects is not None:
            a.projects.controls(origin.source.chat_id, card['message'], [])
        try:
            from .project_controls import tagged_html
            text = tagged_html(a, origin.source.chat_id, card['message'], escape(notice))
            await origin.client.request('PUT', '/messages', params={'message_id': card['message']},
                json={'text': text, 'format': 'html', 'attachments': []})
        except (APIError, OSError, ValueError):
            # The decision is already settled; do not re-open it or replay the ask.
            return

    async def arm(self, card, receipt):
        origin = card['owner'][0]
        if self.owner(origin.session, origin.source.chat_id) != card['owner']:
            raise ValueError('Prompt owner retired')
        card['message'] = receipt.message_id
        card['ready'] = True

    def owner(self, session, chat):
        if not self.origins or self.adapter.gateway_runner is None:
            return None
        from tools import approval
        with approval._lock:
            callback = approval._gateway_notify_cbs.get(session)
        turn = getattr(callback, '__self__', None)
        if turn is None:
            return None
        from gateway.run_turn_runner import TurnRunner
        if not isinstance(turn, TurnRunner) or callback.__func__ is not TurnRunner._approval_notify_sync:
            return None
        ctx = turn._ctx
        origin = self.origins.get(id(ctx.source))
        if origin is None:
            bridge = getattr(self, '_admission_bridge', None)
            if bridge is not None:
                bridge.restore_turn(self, turn)
                origin = self.origins.get(id(ctx.source))
        if origin is None or ctx.source is not origin.source:
            return None
        a = self.adapter
        runner = a.gateway_runner
        if (turn._runner is not runner or runner is None or ctx.session_key != session
                or ctx._status_adapter is not a or ctx._status_chat_id != chat
                or ctx.inbound_message_id != origin.message or origin.session != session
                or ctx.source.chat_id != chat or fingerprint(ctx.source) != origin.fields
                or origin.client is not a.client or origin.dispatcher is not a.interactions
                or origin.profile != getattr(a, '_owner_profile', None)
                or not callable(ctx._run_still_current) or not ctx._run_still_current()
                or runner._transport_owner(ctx.source) is None
                or runner._delivery_adapter_for(ctx.source) is not a):
            return None
        return origin, turn

    def valid(self, card, source):
        a = self.adapter
        origin, turn = card['owner']
        return (card['ready'] and self.owner(origin.session, origin.source.chat_id) == card['owner']
                and source is not None and fingerprint(source) == origin.fields
                and a.gateway_runner._transport_owner(source) is not None
                and a.gateway_runner._delivery_adapter_for(source) is a
                and a._source_session_key(source) == origin.session)

    async def approval(self, prompt):
        self.prune()
        owner = self.owner(prompt.session_key, prompt.chat_id)
        if owner is None:
            return SendResult(False, error='Cannot safely identify approval; use core text fallback')
        from tools import approval as core
        from gateway.run import _redact_approval_command
        with core._lock:
            candidates = [e for e in core._gateway_queues.get(prompt.session_key, ())
                if not e.event.is_set() and e.result is None
                and _redact_approval_command(str(e.data.get('command') or '')) == prompt.command
                and (e.data.get('description') or prompt.description) == prompt.description]
        if owner is None or len(candidates) != 1:
            return SendResult(False, error='Cannot safely identify approval; use core text fallback')
        entry = candidates[0]
        request = entry.data.get('request_id')
        # Native core registrations generate UUID request IDs: the public resolver's
        # atomic generation selector. Never fall back to its session-only FIFO mode.
        if not isinstance(request, str) or len(request) != 32 or any(c not in '0123456789abcdef' for c in request):
            return SendResult(False, error='Approval generation unavailable; use core text fallback')
        namespace = 'max.approval.' + secrets.token_urlsafe(18)
        card = {'owner': owner, 'entry': entry, 'ready': False}
        actions = frozenset(action for _, action, _ in prompt.actions)
        async def callback(interaction):
            if not self.valid(card, interaction.source):
                raise InteractionRejected('Approval unavailable')
            with core._lock:
                pending = [e for e in core._gateway_queues.get(prompt.session_key, ())
                           if e.data.get('request_id') == request]
                if (len(pending) != 1
                        or pending[0] is not entry or entry.event.is_set() or entry.result is not None
                        or interaction.action not in actions):
                    raise InteractionRejected('Approval unavailable')
            # No await: request_id is the core's unique generation, resolved under
            # its own non-reentrant lock. Never mutate the queue or execute here.
            count = core.resolve_gateway_approval(prompt.session_key, interaction.action, request_id=request)
            card['ready'] = False
            card['unregister']()
            self.cards.pop(namespace, None)
            if count != 1:
                raise InteractionRejected('Approval unavailable')
            label = next(label for label, action, _ in prompt.actions if action == interaction.action)
            await self.acknowledge(card, prompt.text + '\n\nРешение принято: ' + label)
            return 'Решение принято.'
        card['unregister'] = self.adapter.interactions.register(namespace, callback)
        self.cards[namespace] = card
        try:
            result = await self.adapter.send_card(prompt.chat_id, prompt.text,
                actor_id=owner[0].source.user_id, session_key=prompt.session_key,
                buttons=[dict(label=label, namespace=namespace, action=action)
                         for label, action, _ in prompt.actions], metadata=prompt.metadata, ttl=3600,
                on_text_delivered=lambda receipt: self.arm(card, receipt), reply_to=owner[0].message)
        except BaseException:
            card['unregister']()
            self.cards.pop(namespace, None)
            raise
        card['message'] = result.message_id
        card['ready'] = result.success
        if not result.success:
            card['unregister']()
            self.cards.pop(namespace, None)
            if (result.raw_response or {}).get('card_text_delivered'):
                return SendResult(True, message_id=result.message_id)
        return result

    def await_text(self, entry):
        from tools import clarify_gateway as core
        with core._lock:
            if core.get_pending(entry.clarify_id) is entry:
                core.mark_awaiting_text(entry.clarify_id)

    async def redraw(self, card, namespace, buttons):
        from .interactive import Binding
        from .client import APIError
        from tools import clarify_gateway as core
        origin = card['owner'][0]
        binding = Binding(origin.source.user_id, origin.session, origin.source.chat_id, card['message'])
        keys = [dict(type='callback', text=b['label'], payload=origin.dispatcher.issue(
            namespace, b['action'], binding, ttl=3600)) for b in buttons]
        keyboard = {'type': 'inline_keyboard', 'payload': {'buttons': [keys[i:i+2] for i in range(0, len(keys), 2)]}}
        store = self.adapter.projects
        project = store.delivered(origin.source.chat_id, card['message']) if store else None
        lease = origin.dispatcher.registration(namespace)
        if project:
            store.controls(origin.source.chat_id, card['message'], [])
        try:
            attachments = [keyboard]
            if project:
                result = await origin.client.request('GET', '/messages/' + card['message'])
                message = result.get('message', result)
                if (str(message.get('recipient', {}).get('chat_id')) != origin.source.chat_id.removeprefix('chat:')
                        or (message.get('body') or {}).get('mid') != card['message']):
                    raise ValueError('Prompt readback mismatch')
                for item in (message.get('body') or {}).get('attachments', []):
                    if item.get('type') == 'inline_keyboard':
                        for row in item.get('payload', {}).get('buttons', []):
                            copies = [b for b in row if b.get('type') == 'clipboard']
                            if copies:
                                keyboard['payload']['buttons'].append(copies)
            if origin.dispatcher.registration(namespace) is not lease:
                raise ValueError('Prompt retired during redraw')
            ack = await origin.client.request('PUT', '/messages', params={'message_id': card['message']},
                                              json={'attachments': attachments})
            if ack.get('success') is False:
                raise APIError(code='edit.refused')
            if origin.dispatcher.registration(namespace) is not lease:
                raise ValueError('Prompt retired during redraw')
            if project:
                explicit = {'type': 'inline_keyboard', 'payload': {'buttons': [keys[i:i+2] for i in range(0, len(keys), 2)]}}
                store.controls(origin.source.chat_id, card['message'], [explicit])
            card['ready'] = True
        except (APIError, TimeoutError, OSError, ValueError):
            card['unregister']()
            self.await_text(card['entry'])

    async def clarify(self, chat, question, choices, cid, session, metadata):
        self.prune()
        from tools import clarify_gateway as core
        owner = self.owner(session, chat)
        entry = core.get_pending(cid)
        if (owner is None or entry is None or entry.session_key != session
                or list(entry.choices or []) != list(choices or []) or not choices):
            return await BasePlatformAdapter.send_clarify(self.adapter, chat, question, choices, cid, session, metadata)
        # Done + Other leave eight multi-select choices in the ten-button budget.
        if len(choices) > (8 if entry.multi_select else 9):
            return await BasePlatformAdapter.send_clarify(self.adapter, chat, question, choices, cid, session, metadata)
        namespace = 'max.clarify.' + secrets.token_urlsafe(18)
        import json
        choices = tuple(entry.choices)
        card = {'owner': owner, 'entry': entry, 'ready': False, 'selected': set()}
        async def callback(interaction):
            redraw = False
            with core._lock:
                if (not self.valid(card, interaction.source) or core.get_pending(cid) is not entry):
                    raise InteractionRejected('Question unavailable')
                action = interaction.action
                if action == 'other':
                    core.mark_awaiting_text(cid)
                elif action == 'done' and entry.multi_select and card['selected']:
                    core.resolve_gateway_clarify(cid, json.dumps(
                        [c for i, c in enumerate(choices) if i in card['selected']], ensure_ascii=False))
                elif action.isdigit() and int(action) < len(choices):
                    if entry.multi_select:
                        index = int(action)
                        card['selected'].symmetric_difference_update({index})
                        redraw = True
                    else:
                        core.resolve_gateway_clarify(cid, choices[int(action)])
                else:
                    raise InteractionRejected('Question unavailable')
                card['ready'] = False
                if redraw:
                    self.adapter.interactions.revoke_binding(namespace, interaction.binding)
                else:
                    card['unregister']()
                    self.cards.pop(namespace, None)
            if redraw:
                await self.redraw(card, namespace, buttons())
                return 'Выбор обновлён.'
            notice = ('Напишите свой ответ.' if action == 'other'
                      else 'Ответ принят: ' + str(entry.response or ''))
            await self.acknowledge(card, question + '\n\n' + notice)
            return 'Ответ принят.' if action != 'other' else 'Напишите свой ответ.'
        def buttons():
            rows = [dict(label=('✓ ' if i in card['selected'] else '') + str(i + 1),
                         namespace=namespace, action=str(i)) for i in range(len(choices))]
            if entry.multi_select:
                rows.append(dict(label='Готово', namespace=namespace, action='done'))
            rows.append(dict(label='Другой ответ', namespace=namespace, action='other'))
            return rows
        card['unregister'] = self.adapter.interactions.register(namespace, callback)
        self.cards[namespace] = card
        text = question + '\n\n' + '\n'.join(f'{i+1}. {choice}' for i, choice in enumerate(choices))
        text += '\n\nМожно ответить номером, текстом или skip.'
        try:
            result = await self.adapter.send_card(chat, text, actor_id=owner[0].source.user_id,
                session_key=session, buttons=buttons(), metadata=metadata, ttl=3600,
                on_text_delivered=lambda receipt: self.arm(card, receipt), reply_to=owner[0].message)
        except BaseException:
            card['unregister']()
            self.cards.pop(namespace, None)
            raise
        card['message'] = result.message_id
        card['ready'] = result.success
        if not result.success:
            card['unregister']()
            self.cards.pop(namespace, None)
            if (result.raw_response or {}).get('ambiguous'):
                self.await_text(entry)
            if (result.raw_response or {}).get('card_text_delivered'):
                self.await_text(entry)
                return SendResult(True, message_id=result.message_id)
        return result

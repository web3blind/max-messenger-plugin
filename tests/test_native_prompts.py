"""Real native factory, admission and callbacks; HTTP alone is replaced."""
import asyncio
import importlib
import unittest
from unittest.mock import patch
import test_connectmax_native as fixture


class NativePrompts(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativeFlow.asyncSetUp
    dispatch = fixture.NativeFlow.dispatch
    claim_update = fixture.NativeFlow.claim_update
    ready_request = fixture.NativeFlow.ready_request

    async def prepare(self):
        from gateway.turn_context import TurnContext
        from gateway.run_turn_runner import TurnRunner
        from tools import approval, clarify_gateway
        request = await self.ready_request()
        await self.dispatch('/connectmax confirm ' + request)
        self.calls = []
        async def remote(method, path, params=None, json=None):
            self.calls.append((method, path, params, json))
            if method == 'POST' and path == '/messages':
                return {'message': {'body': {'mid': 'card-' + str(len(self.calls))}}}
            return {'success': True}
        self.max.client = type('Remote', (), {'request': staticmethod(remote)})()
        self.max._state()
        self.addCleanup(self.max.projects.close)
        self.turns = []
        async def receive(event):
            key = self.max._event_session_key(event)
            ctx = TurnContext(source=event.source, session_key=key,
                inbound_message_id=event.message_id, message=event.text,
                _status_adapter=self.max, _status_chat_id=event.source.chat_id,
                _loop_for_step=asyncio.get_running_loop(), _run_still_current=lambda: True)
            turn = TurnRunner(self.runner, ctx)
            approval.register_gateway_notify(key, turn._approval_notify_sync)
            self.turns.append(turn)
            event._gateway_accepted = True
        # No invented source: receive the native adapter's genuinely admitted event.
        self.max.set_message_handler(receive)
        update = self.claim_update('')
        update['message']['body']['text'] = '/hello'
        update['message']['body']['mid'] = 'inbound-A'
        await self.max.process_update(update)
        tasks = list(self.max._session_tasks.values())
        if tasks:
            await asyncio.gather(*tasks)
        self.assertEqual(len(self.turns), 1)
        self.ctx = self.turns[0]._ctx
        self.key = self.ctx.session_key
        self.addCleanup(approval.unregister_gateway_notify, self.key)
        self.addCleanup(clarify_gateway.clear_session, self.key)
        self.calls.clear()

    def keyboard(self):
        edit = [c for c in self.calls if c[0] == 'PUT' and c[1] == '/messages'
                and c[3].get('attachments')][-1]
        return edit[2]['message_id'], [b for row in edit[3]['attachments'][0]['payload']['buttons']
                                      for b in row if b['type'] == 'callback']

    async def click(self, button, mid, actor=71):
        await self.max.process_update({'update_type': 'message_callback',
            'callback': {'callback_id': 'synthetic-click', 'user': {'user_id': actor, 'is_bot': False},
                         'payload': button['payload']},
            'message': {'recipient': {'chat_id': 91, 'chat_type': 'dialog'}, 'body': {'mid': mid}}})

    async def question(self, choices=None, multi=False, cid='q1'):
        from tools import clarify_gateway as clarify
        entry = clarify.register(cid, self.key, 'Choose?', choices or ['A', 'B'], multi)
        result = await self.max.send_clarify('chat:91', 'Choose?', entry.choices, cid, self.key)
        return entry, result

    async def test_multi_select_redraw_done_other_and_bounded_fallback(self):
        await self.prepare()
        entry, result = await self.question(multi=True)
        self.assertTrue(result.success)
        mid, buttons = self.keyboard()
        self.assertLessEqual(len(buttons), 10)
        await self.click(buttons[0], mid)
        self.assertFalse(entry.event.is_set())
        _, fresh = self.keyboard()
        await self.click(buttons[1], mid)  # all old-page capabilities were revoked
        self.assertFalse(entry.event.is_set())
        await self.click(fresh[1], mid)
        _, fresh = self.keyboard()
        await self.click(next(b for b in fresh if b['text'] == 'Готово'), mid)
        self.assertEqual(entry.response, '["A", "B"]')
        from tools import clarify_gateway as core
        self.assertEqual(core.wait_for_response('q1', 1), '["A", "B"]')
        other, _ = await self.question(cid='other')
        mid, buttons = self.keyboard()
        await self.click(buttons[-1], mid)
        self.assertTrue(other.awaiting_text)
        self.assertFalse(other.event.is_set())
        from tools import clarify_gateway as core
        self.assertTrue(core.resolve_text_response_for_session(self.key, 'custom answer'))
        self.assertEqual(other.response, 'custom answer')
        self.calls.clear()
        entry, result = await self.question(choices=[str(i) for i in range(20)], cid='long')
        self.assertTrue(result.success)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))
        self.assertTrue(entry.awaiting_text)

    async def test_exec_exact_request_and_core_action_flags(self):
        await self.prepare()
        from tools import approval
        from tools.approval_gateway_wait import _ApprovalEntry
        for flags, expected in [({}, {'once', 'session', 'always', 'deny'}),
                                ({'smart_denied': True}, {'once', 'deny'}),
                                ({'allow_session': False}, {'once', 'deny'}),
                                ({'allow_permanent': False}, {'once', 'session', 'deny'})]:
            entry = _ApprovalEntry(dict(command='echo safe', description='test reason', **flags))
            with approval._lock:
                approval._gateway_queues[self.key] = [entry]
            result = await self.max.send_exec_approval('chat:91', 'echo safe', self.key,
                                                       description='test reason', **flags)
            self.assertTrue(result.success)
            mid, buttons = self.keyboard()
            labels = dict(zip([a[1] for a in self.max._exec_approval_actions(
                allow_permanent=flags.get('allow_permanent', True),
                allow_session=flags.get('allow_session', True), smart_denied=flags.get('smart_denied', False))], buttons))
            self.assertEqual(set(labels), expected)
            await self.click(labels['once'], mid)
            self.assertEqual(entry.result, 'once')
        old = _ApprovalEntry(dict(command='echo safe', description='test reason'))
        with approval._lock:
            approval._gateway_queues[self.key] = [old]
        await self.max.send_exec_approval('chat:91', 'echo safe', self.key, description='test reason')
        mid, buttons = self.keyboard()
        approval.withdraw_gateway_approval(self.key, old.data['request_id'], 'replaced')
        new = _ApprovalEntry(dict(command='echo safe', description='test reason'))
        with approval._lock:
            approval._gateway_queues[self.key] = [new]
        await self.click(buttons[0], mid)
        self.assertIsNone(new.result)

    async def test_native_fast_click_while_keyboard_ack_pending_is_not_lost(self):
        await self.prepare()
        original = self.max.client.request
        async def remote(method, path, **kwargs):
            reply = await original(method, path, **kwargs)
            if method == 'PUT' and kwargs.get('json', {}).get('attachments'):
                mid, buttons = self.keyboard()
                await self.click(buttons[0], mid)
            return reply
        self.max.client.request = remote
        entry, result = await self.question()
        self.assertTrue(result.success)
        self.assertEqual(entry.response, 'A')

    async def test_disconnect_releases_prompt_registrations_and_origins(self):
        await self.prepare()
        entry, _ = await self.question()
        self.assertTrue(self.max._native_prompts.cards)
        self.assertTrue(self.max._native_prompts.origins)
        # Don't close the fixture HTTP object or unrelated adapters.
        self.max.client = None
        await self.max.disconnect()
        self.assertFalse(self.max._native_prompts.cards)
        self.assertFalse(self.max._native_prompts.origins)

    async def test_retire_card_removes_keyboard_without_duplicate_ask(self):
        await self.prepare()
        entry, _ = await self.question()
        mid, buttons = self.keyboard()
        await self.max.retire_clarify_card('q1', 'Expired')
        edit = [c for c in self.calls if c[0] == 'PUT'][-1]
        self.assertEqual(edit[3]['attachments'], [])
        self.assertEqual(sum(c[0] == 'POST' and c[1] == '/messages' for c in self.calls), 1)
        await self.click(buttons[0], mid)
        self.assertIsNone(entry.response)

    async def test_answered_by_text_card_is_reclaimed_before_next_prompt(self):
        await self.prepare()
        from tools import clarify_gateway as core
        entry, _ = await self.question()
        self.assertTrue(core.resolve_text_response_for_session(self.key, '1'))
        self.assertEqual(core.wait_for_response('q1', 1), 'A')
        await self.question(cid='next')
        self.assertEqual(len(self.max._native_prompts.cards), 1)

    async def test_uncertain_text_post_is_ambiguous_to_core_never_a_second_ask(self):
        await self.prepare()
        from concurrent.futures import Future
        from gateway.run import _approval_send_outcome
        package = type(self.max).__module__.rsplit('.', 1)[0]
        APIError = importlib.import_module(package + '.client').APIError
        original = self.max.client.request
        async def remote(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if method == 'POST' and path == '/messages':
                raise APIError(code='network.unknown')
            return result
        self.max.client.request = remote
        entry, result = await self.question()
        future = Future()
        future.set_result(result)
        self.assertEqual(_approval_send_outcome(future, 0), 'ambiguous')
        self.assertTrue(entry.awaiting_text)
        self.assertEqual(sum(c[0] == 'POST' and c[1] == '/messages' for c in self.calls), 1)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))

    async def test_native_single_question_callback_resolves_exact_core_entry(self):
        await self.prepare()
        entry, result = await self.question()
        self.assertTrue(result.success)
        mid, buttons = self.keyboard()
        await self.click(buttons[0], mid, actor=72)
        self.assertFalse(entry.event.is_set())
        await self.click(buttons[0], 'wrong-message')
        self.assertFalse(entry.event.is_set())
        await self.click(buttons[0], mid)
        self.assertEqual(entry.response, 'A')
        await self.click(buttons[1], mid)
        self.assertEqual(entry.response, 'A')

"""Resolved native prompts visibly acknowledge the decision and remove buttons."""
import unittest
import test_native_prompts as fixture


class Feedback(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativePrompts.asyncSetUp
    prepare = fixture.NativePrompts.prepare
    dispatch = fixture.NativePrompts.dispatch
    claim_update = fixture.NativePrompts.claim_update
    ready_request = fixture.NativePrompts.ready_request
    question = fixture.NativePrompts.question
    keyboard = fixture.NativePrompts.keyboard
    click = fixture.NativePrompts.click

    async def test_choice_removes_keyboard_and_acknowledges_answer(self):
        await self.prepare()
        entry, _ = await self.question()
        mid, buttons = self.keyboard()
        self.calls.clear()
        await self.click(buttons[0], mid)
        self.assertEqual(entry.response, 'A')
        edits = [c for c in self.calls if c[0] == 'PUT' and c[2].get('message_id') == mid]
        self.assertTrue(edits, 'answered question must visibly change')
        self.assertEqual(edits[-1][3]['attachments'], [])
        self.assertIn('Ответ принят', edits[-1][3]['text'])
        await self.click(buttons[0], mid)
        self.assertEqual(entry.response, 'A')

    async def test_feedback_failure_does_not_reopen_or_resend_question(self):
        await self.prepare()
        entry, _ = await self.question()
        mid, buttons = self.keyboard()
        remote = self.max.client.request
        import importlib
        APIError = importlib.import_module(type(self.max).__module__.rsplit('.', 1)[0] + '.client').APIError
        async def fail_edit(method, path, **kwargs):
            if method == 'PUT':
                raise APIError(code='network.failed')
            return await remote(method, path, **kwargs)
        self.max.client.request = fail_edit
        self.calls.clear()
        await self.click(buttons[0], mid)
        self.assertEqual(entry.response, 'A')
        self.assertFalse(any(c[0] == 'POST' and c[1] == '/messages' for c in self.calls))

    async def test_approval_removes_keyboard_and_acknowledges_decision(self):
        await self.prepare()
        from tools import approval
        from tools.approval_gateway_wait import _ApprovalEntry
        entry = _ApprovalEntry(dict(command='echo safe', description='Test'))
        with approval._lock:
            approval._gateway_queues[self.key] = [entry]
        await self.max.send_exec_approval('chat:91', 'echo safe', self.key, description='Test')
        mid, buttons = self.keyboard()
        self.calls.clear()
        await self.click(buttons[0], mid)
        self.assertEqual(entry.result, 'once')
        edits = [c for c in self.calls if c[0] == 'PUT' and c[2].get('message_id') == mid]
        self.assertTrue(edits, 'resolved approval must visibly change')
        self.assertEqual(edits[-1][3]['attachments'], [])
        self.assertIn('Решение принято', edits[-1][3]['text'])

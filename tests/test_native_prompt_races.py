"""Regression contracts for fast clicks and replaced pending entries."""
import importlib
import unittest
import test_native_prompts as fixture
from tools import clarify_gateway as core


class NativePromptRaces(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativePrompts.asyncSetUp
    dispatch = fixture.NativePrompts.dispatch
    claim_update = fixture.NativePrompts.claim_update
    ready_request = fixture.NativePrompts.ready_request
    prepare = fixture.NativePrompts.prepare
    question = fixture.NativePrompts.question
    click = fixture.NativePrompts.click
    keyboard = fixture.NativePrompts.keyboard

    async def test_fast_multi_first_click_preserves_redrawn_card(self):
        await self.prepare()
        original = self.max.client.request
        first = True
        async def remote(method, path, **kwargs):
            nonlocal first
            result = await original(method, path, **kwargs)
            if method == 'PUT' and first:
                first = False
                mid, buttons = self.keyboard()
                await self.click(buttons[0], mid)
            return result
        self.max.client.request = remote
        entry, result = await self.question(multi=True)
        self.assertTrue(result.success)
        self.assertFalse(entry.awaiting_text)
        mid, buttons = self.keyboard()
        await self.click(buttons[1], mid)
        _, buttons = self.keyboard()
        await self.click(next(b for b in buttons if b['text'] == 'Готово'), mid)
        self.assertEqual(entry.response, '["A", "B"]')

    async def test_failed_old_attachment_cannot_mark_new_generation_awaiting_text(self):
        await self.prepare()
        original = self.max.client.request
        APIError = importlib.import_module(type(self.max).__module__.rsplit('.', 1)[0]+'.client').APIError
        replacement = None
        async def remote(method, path, **kwargs):
            nonlocal replacement
            if method == 'PUT':
                replacement = core.register('reused', self.key, 'Replacement?', ['New'])
                raise APIError(400)
            return await original(method, path, **kwargs)
        self.max.client.request = remote
        await self.question(cid='reused')
        self.assertIsNotNone(replacement)
        self.assertFalse(replacement.awaiting_text)

    async def test_failed_old_redraw_cannot_mark_new_generation_awaiting_text(self):
        await self.prepare()
        await self.question(multi=True, cid='reused')
        original = self.max.client.request
        APIError = importlib.import_module(type(self.max).__module__.rsplit('.', 1)[0]+'.client').APIError
        replacement = None
        async def remote(method, path, **kwargs):
            nonlocal replacement
            if method == 'PUT':
                replacement = core.register('reused', self.key, 'Replacement?', ['New'])
                raise APIError(400)
            return await original(method, path, **kwargs)
        self.max.client.request = remote
        mid, buttons = self.keyboard()
        await self.click(buttons[0], mid)
        self.assertIsNotNone(replacement)
        self.assertFalse(replacement.awaiting_text)

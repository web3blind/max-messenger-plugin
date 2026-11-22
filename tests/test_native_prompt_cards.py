"""Reusable card delivery transaction and namespace-generation boundaries."""
import asyncio
import unittest
from gateway.platforms.base import SendResult
import test_native_prompts as fixture


class CardDelivery(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativePrompts.asyncSetUp
    dispatch = fixture.NativePrompts.dispatch
    claim_update = fixture.NativePrompts.claim_update
    ready_request = fixture.NativePrompts.ready_request
    prepare = fixture.NativePrompts.prepare
    click = fixture.NativePrompts.click
    keyboard = fixture.NativePrompts.keyboard

    async def test_receipt_precedes_fast_callback_and_is_immutable(self):
        await self.prepare()
        persisted = []
        seen = []
        self.max.interactions.register('third.party', lambda i: seen.append((tuple(persisted), i.source.user_id)))
        async def receipt(result):
            self.assertIsInstance(result, SendResult)
            self.assertTrue(result.success)
            with self.assertRaises((AttributeError, TypeError)):
                result.message_id = 'changed'
            persisted.append(result.message_id)
        original = self.max.client.request
        async def remote(method, path, **kwargs):
            reply = await original(method, path, **kwargs)
            if method == 'PUT':
                mid, buttons = self.keyboard()
                await self.click(buttons[0], mid)
            return reply
        self.max.client.request = remote
        result = await self.max.send_card('chat:91', 'Question', actor_id='71', session_key=self.key,
            buttons=[dict(label='Act', namespace='third.party', action='act')], on_text_delivered=receipt)
        self.assertTrue(result.success)
        self.assertEqual(seen, [((result.message_id,), '71')])

    async def test_failed_receipt_never_attaches_or_resends(self):
        await self.prepare()
        self.max.interactions.register('third.party', lambda i: None)
        async def failed(result):
            raise RuntimeError('persistence refused')
        result = await self.max.send_card('chat:91', 'Question', actor_id='71', session_key=self.key,
            buttons=[dict(label='Act', namespace='third.party', action='act')], on_text_delivered=failed)
        self.assertFalse(result.success)
        self.assertTrue(result.raw_response['card_text_delivered'])
        self.assertEqual(sum(c[0] == 'POST' and c[1] == '/messages' for c in self.calls), 1)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))

    async def test_namespace_replacement_during_send_cannot_publish_stale_card(self):
        await self.prepare()
        seen = []
        remove = self.max.interactions.register('third.party', lambda i: seen.append('old'))
        original = self.max.client.request
        async def remote(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if method == 'POST' and path == '/messages':
                remove()
                self.max.interactions.register('third.party', lambda i: seen.append('new'))
            return result
        self.max.client.request = remote
        result = await self.max.send_card('chat:91', 'Question', actor_id='71', session_key=self.key,
            buttons=[dict(label='Act', namespace='third.party', action='act')])
        self.assertFalse(result.success)
        self.assertTrue(result.raw_response['card_text_delivered'])
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))
        self.assertEqual(seen, [])

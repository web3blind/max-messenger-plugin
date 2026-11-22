import unittest
from unittest.mock import AsyncMock
import test_adapter
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from hermes_max.adapter import MaxAdapter


class RichContentTests(unittest.IsolatedAsyncioTestCase):
    a: 'MaxAdapter'
    sent: list
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    update = test_adapter.AdapterTests.update

    async def test_send_native_share_and_sticker(self):
        result = await self.a.send_share('chat:-9', 'https://example.com/a', caption='Link', reply_to='parent')
        self.assertTrue(result.success)
        self.assertEqual(self.sent[-1][3]['attachments'], [{'type': 'share', 'payload': {'url': 'https://example.com/a'}}])
        self.assertEqual(self.sent[-1][3]['link'], {'type': 'reply', 'mid': 'parent'})
        self.assertTrue((await self.a.send_sticker('chat:-9', '2fd04f94e')).success)
        self.assertEqual(self.sent[-1][3]['attachments'], [{'type': 'sticker', 'payload': {'code': '2fd04f94e'}}])
        before = len(self.sent)
        self.assertFalse((await self.a.send_share('chat:-9', 'file:///etc/passwd')).success)
        self.assertFalse((await self.a.send_sticker('chat:-9', '../invalid')).success)
        self.assertEqual(len(self.sent), before)

    async def test_sticker_and_unsafe_preview_are_bounded_without_fetch(self):
        events = []
        async def collect(event):
            events.append(event)
            event._gateway_accepted = True
        self.a.handle_message = collect
        u = self.update('')
        u['message']['body']['attachments'] = [
            {'type': 'sticker', 'payload': {'code': 'abc'}},
            {'type': 'share', 'payload': {'url': 'javascript:alert(1)'}},
            *[{'type': 'share', 'payload': {'url': 'https://example.com/a', 'title': 'X' * 10000}} for _ in range(20)]]
        await self.a.process_update(u)
        event, = events
        self.assertIn('Стикер', event.text)
        self.assertNotIn('javascript:', event.text)
        self.assertNotIn('не поддерживается', event.text)
        self.assertLess(len(event.text), 9000)
        from gateway.session_envelope import _native_metadata
        self.assertEqual(_native_metadata(event), {})

    async def test_reply_keyboard_is_not_an_unsupported_user_attachment(self):
        events = []
        async def collect(event):
            events.append(event)
            event._gateway_accepted = True
        self.a.handle_message = collect
        u = self.update('После нажатия')
        u['message']['link'] = {'type': 'reply', 'message': {'mid': 'parent', 'text': 'Question',
            'attachments': [{'type': 'inline_keyboard', 'payload': {'buttons': [[
                {'type': 'callback', 'text': 'Choose', 'payload': 'synthetic-capability'}]]}}]}}
        await self.a.process_update(u)
        event, = events
        self.assertNotIn('не поддерживается', event.text)
        self.assertNotIn('synthetic-capability', event.text)
        self.assertEqual(event.media_urls, [])

    async def test_reply_preview_is_context_not_a_user_attachment(self):
        events = []
        async def collect(event):
            events.append(event)
            event._gateway_accepted = True
        self.a.handle_message = collect
        self.a._state()
        self.a.media.download_attachment = AsyncMock(side_effect=AssertionError('no download'))
        u = self.update('Тест')
        u['message']['link'] = {'type': 'reply', 'message': {'mid': 'parent', 'text': 'A link',
            'attachments': [{'type': 'share', 'payload': {'url': 'https://example.com/article', 'title': 'Article'}}]}}
        await self.a.process_update(u)
        event, = events
        self.assertNotIn('не поддерживается', event.text)
        self.assertIn('https://example.com/article', event.text)
        self.assertIn('Контекст', event.text)
        self.assertEqual(event.metadata, {})
        self.assertEqual(event.media_urls, [])
        self.a.media.download_attachment.assert_not_awaited()

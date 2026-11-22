import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from gateway.config import PlatformConfig
from gateway.platform_registry import PlatformEntry, platform_registry
from hermes_max.adapter import MaxAdapter
from hermes_max.config import Settings


class CommentIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        platform_registry.register(PlatformEntry('max', 'MAX', MaxAdapter, lambda: True))

    async def test_comment_configuration_drives_subscription_without_passive_watch_setting(self):
        from hermes_max.comment_watch import subscription_events
        cfg = PlatformConfig(token='fixture', extra={'comment_chats': [
            {'chat_id': -9, 'posts': [{'post_id': 'mid.post1', 'name': 'Infra',
                                      'allowed_users': [7], 'skills': ['coding'], 'prompt': 'Fixture scope'}]}
        ]})
        settings = Settings.from_platform(cfg)
        self.assertEqual(settings.comment_chats[0].thread_id, 'max-comment-v1-mid.post1')
        self.assertIn('comment_created', subscription_events(settings))
        self.assertFalse(settings.allow_channels)
        self.assertFalse(settings.allowed_chats)
        self.assertFalse(settings.allowed_users)

    async def test_comment_media_is_refused_before_upload_even_for_unknown_route(self):
        with tempfile.TemporaryDirectory() as d:
            adapter = MaxAdapter(PlatformConfig(token='fixture', extra={}), state_dir=Path(d))
            adapter._state = lambda: None
            adapter.media = SimpleNamespace(upload=AsyncMock(return_value={'type': 'file', 'payload': {'token': 'fixture'}}))
            adapter.client = SimpleNamespace(request=AsyncMock())
            result = await adapter.send_document('chat:-9', '/nonexistent/fixture.txt',
                                                 metadata={'thread_id': 'max-comment-v1-mid.post1'})
            self.assertFalse(result.success)
            self.assertFalse(result.retryable)
            adapter.media.upload.assert_not_awaited()
            adapter.client.request.assert_not_awaited()

    async def test_comment_url_image_is_refused_before_initialization_and_download(self):
        from unittest.mock import Mock
        for configured in (False, True):
            with self.subTest(configured=configured), tempfile.TemporaryDirectory() as d:
                extra = {'comment_chats': [{'chat_id': -9, 'posts': [
                    {'post_id': 'mid.post1', 'name': 'Infra', 'allowed_users': [7]}]}]} if configured else {}
                adapter = MaxAdapter(PlatformConfig(token='fixture', extra=extra), state_dir=Path(d))
                image = Path(d)/'image.bin'
                image.write_bytes(b'fixture')
                adapter._state = Mock()
                adapter.media = SimpleNamespace(download_attachment=AsyncMock(return_value=(str(image), None)),
                                                upload=AsyncMock())
                metadata = None if configured else {'thread_id': 'max-comment-v1-mid.unknown'}
                result = await adapter.send_image('chat:-9', 'https://example.org/fixture.png', metadata=metadata)
                self.assertFalse(result.success)
                adapter._state.assert_not_called()
                adapter.media.download_attachment.assert_not_awaited()
                adapter.media.upload.assert_not_awaited()

    async def test_comment_typing_is_suppressed_before_network(self):
        with tempfile.TemporaryDirectory() as d:
            adapter = MaxAdapter(PlatformConfig(token='fixture', extra={}), state_dir=Path(d))
            adapter.client = SimpleNamespace(request=AsyncMock())
            await adapter.send_typing('chat:-9', metadata={'thread_id': 'max-comment-v1-mid.post1'})
            adapter.client.request.assert_not_awaited()

    async def test_configured_comment_channel_root_media_is_refused_before_upload(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = PlatformConfig(token='fixture', extra={'comment_chats': [
                {'chat_id': -9, 'posts': [{'post_id': 'mid.post1', 'name': 'Infra', 'allowed_users': [7]}]}]})
            adapter = MaxAdapter(cfg, state_dir=Path(d))
            adapter._state = lambda: None
            adapter.media = SimpleNamespace(upload=AsyncMock(return_value={'type': 'file', 'payload': {'token': 'fixture'}}))
            adapter.client = SimpleNamespace(request=AsyncMock())
            result = await adapter.send_document('chat:-9', '/nonexistent/fixture.txt')
            self.assertFalse(result.success)
            adapter.media.upload.assert_not_awaited()
            adapter.client.request.assert_not_awaited()

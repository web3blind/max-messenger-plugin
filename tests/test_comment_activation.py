import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from hermes_max.comment_threads import parse_comment_chats
from hermes_max.config import Settings


class CommentActivationTests(unittest.TestCase):
    def fixtures(self):
        post = parse_comment_chats([{'chat_id': -9, 'posts': [
            {'post_id': 'mid.post1', 'name': 'Infra', 'allowed_users': [7]}]}])[0]
        old = SimpleNamespace(settings=Settings('fixture', 'polling', frozenset({'7'}), frozenset()),
                              connect_store=None, _is_sender_authorized=Mock(return_value=True))
        candidate = SimpleNamespace(settings=SimpleNamespace(comment_chats=(post,)),
                                    _is_sender_authorized=Mock(return_value=True))
        return old, candidate

    def checker(self):
        from hermes_max import runtime_reload
        check = getattr(runtime_reload, '_check_comment_policy', None)
        self.assertTrue(callable(check), 'Native pre-teardown comment authorization gate is missing')
        return check

    def test_current_published_callback_is_checked_not_unpublished_candidate(self):
        old, candidate = self.fixtures()
        self.checker()(old, candidate)
        old._is_sender_authorized.assert_called_once_with('7', 'channel', 'chat:-9',
                                                         thread_id='max-comment-v1-mid.post1')
        candidate._is_sender_authorized.assert_not_called()

    def test_denied_current_callback_refuses_activation(self):
        from hermes_max.connect_store import ConnectDenied
        old, candidate = self.fixtures()
        old._is_sender_authorized.return_value = False
        with self.assertRaises(ConnectDenied):
            self.checker()(old, candidate)
        candidate._is_sender_authorized.assert_not_called()

    def test_missing_independent_owner_refuses_before_native_callback(self):
        from hermes_max.connect_store import ConnectDenied
        old, candidate = self.fixtures()
        old.settings = Settings('fixture', 'polling', frozenset(), frozenset())
        with self.assertRaises(ConnectDenied):
            self.checker()(old, candidate)
        old._is_sender_authorized.assert_not_called()

    def test_disabled_comment_conversations_do_not_require_an_owner(self):
        old, candidate = self.fixtures()
        candidate.settings.comment_chats = ()
        self.checker()(old, candidate)
        old._is_sender_authorized.assert_not_called()

    def test_native_callback_exception_fails_closed(self):
        from hermes_max.connect_store import ConnectDenied
        old, candidate = self.fixtures()
        old._is_sender_authorized.side_effect = RuntimeError('fixture callback unavailable')
        with self.assertRaises(ConnectDenied):
            self.checker()(old, candidate)


class CommentSwitchPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_late_revocation_keeps_old_receiver_and_cleans_candidate(self):
        import asyncio
        from unittest.mock import AsyncMock
        from gateway.config import Platform
        from gateway.platform_registry import PlatformEntry, platform_registry
        from hermes_max.adapter import MaxAdapter
        platform_registry.register(PlatformEntry('max', 'MAX', MaxAdapter, lambda: True))
        from hermes_max import runtime_reload
        from hermes_max.connect_store import ConnectDenied
        old, candidate = CommentActivationTests().fixtures()
        runtime_reload._check_comment_policy(old, candidate)
        old._is_sender_authorized.return_value = False
        old._lifecycle_lock = asyncio.Lock()
        old.queue = SimpleNamespace(_lock=asyncio.Lock(), counts={})
        old.client = SimpleNamespace(_lock=asyncio.Lock())
        old._disconnect_locked = AsyncMock()
        old._running = True
        candidate.disconnect = AsyncMock()
        candidate.connect = AsyncMock(return_value=False)
        mapping = {Platform('max'): old}
        with self.assertRaises(ConnectDenied):
            await runtime_reload._switch(SimpleNamespace(), SimpleNamespace(), old, mapping,
                                         candidate, None, lambda: None, lambda _: None)
        old._disconnect_locked.assert_not_awaited()
        candidate.connect.assert_not_awaited()
        candidate.disconnect.assert_awaited_once()
        self.assertIs(mapping[Platform('max')], old)
        self.assertTrue(old._running)
        self.assertFalse(old.queue._lock.locked())
        self.assertFalse(old.client._lock.locked())

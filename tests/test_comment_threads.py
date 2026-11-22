"""Configurable comment lanes, independent owner ACL and native source contracts."""
import asyncio
import copy
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gateway.config import PlatformConfig
from gateway.session import SessionSource, build_session_key
from hermes_max.adapter import MaxAdapter


def policy(post='mid.Post_1'):
    return [{'chat_id': -9, 'posts': [{'post_id': post, 'name': 'Infrastructure',
             'allowed_users': [7], 'skills': ['hermes-agent'], 'prompt': 'Keep scope.'}]}]


def created():
    return {'update_type': 'comment_created', 'timestamp': 1234, 'message': {
        'sender': {'user_id': 7, 'is_bot': False, 'name': 'Owner'},
        'recipient': {'chat_id': -9, 'chat_type': 'channel', 'post_id': 'mid.Post_1'},
        'body': {'mid': 'mid.comment_1', 'text': 'hello'}}}


class PolicyTests(unittest.TestCase):
    def test_parse_frozen_policy_exact_mid_and_lookup(self):
        from hermes_max.comment_threads import parse_comment_chats, find_comment_post
        posts = parse_comment_chats(policy())
        post, = posts
        self.assertEqual((post.chat_id, post.post_id, post.thread_id),
                         ('-9', 'mid.Post_1', 'max-comment-v1-mid.Post_1'))
        self.assertEqual(post.allowed_users, frozenset({'7'}))
        self.assertEqual(post.skills, ('hermes-agent',))
        with self.assertRaises(FrozenInstanceError):
            post.name = 'changed'
        settings = SimpleNamespace(comment_chats=posts)
        self.assertIs(find_comment_post(settings, 'chat:-9', post.thread_id), post)
        self.assertIsNone(find_comment_post(settings, 'chat:-10', post.thread_id))
        self.assertIsNone(find_comment_post(settings, 'chat:-9', 'max-comment-v1-mid.post_1'))
        self.assertEqual(parse_comment_chats([]), ())

    def test_strict_structure_identifiers_duplicates_and_options(self):
        from hermes_max.comment_threads import parse_comment_chats
        invalid = [None, {}, 'bad', [None], [{'chat_id': -9, 'posts': []}]]
        for key, values in {
            'post_id': [' mid.p', 'mid.p ', '../p', '', 9, 'mid.a.b'],
            'name': ['', None, 2], 'allowed_users': [[], None, '7', [True], [0], [-1], ['07'], [7, '7']],
            'skills': ['hermes-agent', [None], [''], ['a', 'a']], 'prompt': [None, 1],
        }.items():
            for value in values:
                item = policy()
                item[0]['posts'][0][key] = value
                invalid.append(item)
        for value in [True, ' -9', '-09', 2**63]:
            item = policy()
            item[0]['chat_id'] = value
            invalid.append(item)
        for level, key in [(0, 'unknown'), (1, 'unknown')]:
            item = policy()
            (item[0] if level == 0 else item[0]['posts'][0])[key] = 1
            invalid.append(item)
        item = policy()
        del item[0]['posts'][0]['allowed_users']
        invalid.extend([item, policy() + policy()])
        item = policy()
        item[0]['posts'] *= 2
        invalid.append(item)
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(ValueError):
                parse_comment_chats(item)


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        from gateway.platform_registry import PlatformEntry, platform_registry
        from hermes_max.comment_threads import parse_comment_chats
        platform_registry.register(PlatformEntry('max', 'MAX', MaxAdapter, lambda: True))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.adapter = MaxAdapter(PlatformConfig(token='fixture', extra={}), state_dir=Path(self.tmp.name))
        self.post, = parse_comment_chats(policy())
        self.adapter.settings = SimpleNamespace(allowed_users=frozenset({'7'}), comment_chats=(self.post,))
        self.calls = []
        def authorize(actor, kind, chat, *, thread_id=None):
            self.calls.append((actor, kind, chat, thread_id))
            return True
        self.adapter.set_authorization_check(authorize)

    def test_intersection_owner_post_and_native_acl_without_mutation(self):
        from hermes_max.comment_threads import comment_authorized
        before = copy.deepcopy(self.adapter.config.extra)
        self.assertTrue(comment_authorized(self.adapter, self.post, '7'))
        self.assertEqual(self.calls, [('7', 'channel', 'chat:-9', self.post.thread_id)])
        self.assertFalse(comment_authorized(self.adapter, self.post, '8'))
        self.adapter.settings.allowed_users = frozenset()
        self.assertFalse(comment_authorized(self.adapter, self.post, '7'))
        self.assertEqual(before, self.adapter.config.extra)

    def test_native_unknown_false_nonboolean_exception_fail_closed(self):
        from hermes_max.comment_threads import comment_authorized
        with self.assertLogs('gateway.platforms.base', level='WARNING'):
            for decision in [None, False, 1, 'yes']:
                self.adapter.set_authorization_check(lambda *a, **k: decision)
                self.assertFalse(comment_authorized(self.adapter, self.post, '7'))
            self.adapter.set_authorization_check(None)
            self.assertFalse(comment_authorized(self.adapter, self.post, '7'))
            def broken(*a, **k):
                raise ValueError('fixture')
            self.adapter.set_authorization_check(broken)
            self.assertFalse(comment_authorized(self.adapter, self.post, '7'))
        for actor in [None, True, 0, -7, '07', ' 7']:
            self.assertFalse(comment_authorized(self.adapter, self.post, actor))

    def test_real_core_channel_callback_requires_native_group_allowlist(self):
        from hermes_max.comment_threads import comment_authorized
        from gateway.config import GatewayConfig
        with patch('hermes_cli.venv_sync.prepare_launch', return_value=None), patch('pm.environments.activate_dependencies'):
            from gateway.run import GatewayRunner
        runner = object.__new__(GatewayRunner)
        runner.config = GatewayConfig(multiplex_profiles=False)
        runner._primary_profile_name = 'default'
        runner._profile_adapters = {}
        runner._profile_configs = {}
        runner.pairing_store = None
        runner.adapters = {self.adapter.platform: self.adapter}
        runner.config.platforms = {self.adapter.platform: self.adapter.config}
        self.adapter.gateway_runner = runner
        self.adapter.set_authorization_check(runner._make_adapter_auth_check(self.adapter.platform))
        self.adapter.config.extra['allow_from'] = ['7']
        self.assertFalse(comment_authorized(self.adapter, self.post, '7'))
        self.adapter.config.extra['group_allow_from'] = ['7']
        self.assertTrue(comment_authorized(self.adapter, self.post, '7'))
        self.adapter.config.extra['group_allow_from'] = []
        self.assertFalse(comment_authorized(self.adapter, self.post, '7'))

    def test_current_connect_owner_policy_and_disabled_grants(self):
        from hermes_max.comment_threads import comment_authorized
        from hermes_max.connect_store import ConnectStore, Origin, Candidate
        store = ConnectStore(Path(self.tmp.name) / 'connect.sqlite3')
        self.addCleanup(store.close)
        self.adapter.connect_store = store
        self.adapter.settings.allowed_users = frozenset()
        self.adapter.config.extra.update(allow_admin_from=['2'], group_allow_admin_from=['2'])
        origin = Origin('default', self.tmp.name, 'telegram', '1', '', '2', 'default')
        code = store.issue(origin, self.adapter.connect_policy())
        request = store.claim(code, Candidate('7', '7', 'dialog'))
        store.notice_started(request)
        store.notice_done(request)
        self.assertTrue(store.confirm(request, origin, self.adapter.connect_policy()))
        before = copy.deepcopy(self.adapter.config.extra)
        self.assertTrue(comment_authorized(self.adapter, self.post, '7'))
        self.assertEqual(before, self.adapter.config.extra)
        self.adapter._connect_conflict = True
        self.assertFalse(comment_authorized(self.adapter, self.post, '7'))
        self.adapter._connect_conflict = False
        self.adapter.config.extra['allowed_chats'] = [-10]
        self.assertFalse(comment_authorized(self.adapter, self.post, '7'))


class DispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from gateway.platform_registry import PlatformEntry, platform_registry
        from hermes_max.comment_threads import parse_comment_chats
        platform_registry.register(PlatformEntry('max', 'MAX', MaxAdapter, lambda: True))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.adapter = MaxAdapter(PlatformConfig(token='fixture', extra={}), state_dir=Path(self.tmp.name))
        posts = parse_comment_chats([{'chat_id': -9, 'posts':
            policy()[0]['posts'] + policy('post_TWO')[0]['posts']}])
        self.adapter.settings = SimpleNamespace(allowed_users=frozenset({'7'}), comment_chats=posts)
        self.adapter.set_authorization_check(lambda *a, **k: True)
        self.events = []
        async def accept(event):
            self.events.append(event)
            event._gateway_accepted = True
        self.adapter.handle_message = accept

    async def test_exact_native_sources_serialize_two_posts_isolated(self):
        from hermes_max.comment_threads import dispatch_comment
        update = created()
        before = copy.deepcopy(update)
        self.assertTrue(await dispatch_comment(self.adapter, update))
        event, = self.events
        self.assertIs(event.raw_message, update)
        self.assertEqual(update, before)
        self.assertEqual((event.source.chat_type, event.source.chat_id, event.source.thread_id),
                         ('channel', 'chat:-9', 'max-comment-v1-mid.Post_1'))
        self.assertEqual(event.source.chat_topic, 'Infrastructure')
        self.assertEqual(event.auto_skill, ['hermes-agent'])
        self.assertEqual(event.channel_prompt, 'Keep scope.')
        self.assertEqual(event.metadata, {})
        self.assertFalse(event.source.role_authorized)
        self.assertEqual(event.message_id, 'mid.comment_1')
        restored = SessionSource.from_dict(event.source.to_dict())
        self.assertEqual(restored.thread_id, event.source.thread_id)
        self.assertEqual(build_session_key(restored), build_session_key(event.source))
        update = created()
        update['message']['recipient']['post_id'] = 'post_TWO'
        self.assertTrue(await dispatch_comment(self.adapter, update))
        self.assertNotEqual(build_session_key(self.events[0].source), build_session_key(self.events[1].source))

    async def test_ignored_events_never_touch_native_or_media(self):
        from hermes_max.comment_threads import dispatch_comment
        bad = [None, {}, {'update_type': 'comment_removed'}]
        for kind in ['comment_edited', 'message_created']:
            update = created()
            update['update_type'] = kind
            bad.append(update)
        for field, values in {'sender': [None, {}], 'recipient': [None, {}], 'body': [None, {}]}.items():
            for value in values:
                update = created()
                update['message'][field] = value
                bad.append(update)
        for field, key, values in [
            ('sender', 'is_bot', [True, None, 0, 'false']),
            ('sender', 'user_id', [None, 8, True, 0, -7, '07']),
            ('recipient', 'chat_id', [-10, '-09', None]),
            ('recipient', 'post_id', ['mid.post_1', ' mid.Post_1', None]),
            ('recipient', 'chat_type', ['dialog', None]),
            ('body', 'mid', [None, '', '../bad', 'mid.a.b']),
            ('body', 'text', [None, 7, {}]),
            ('body', 'attachments', [[{'type': 'image'}], [None]*10000, {}, None]),
        ]:
            for value in values:
                update = created()
                update['message'][field][key] = value
                bad.append(update)
        self.adapter.media = SimpleNamespace(download=AsyncMock())
        for update in bad:
            with self.subTest(update=str(update)[:180]):
                self.assertTrue(await dispatch_comment(self.adapter, update))
        self.assertEqual(self.events, [])
        self.adapter.media.download.assert_not_awaited()
        self.adapter.settings.comment_chats = ()
        self.assertTrue(await dispatch_comment(self.adapter, created()))
        self.assertEqual(self.events, [])

    async def test_native_refusal_not_reinterpreted_as_accepted(self):
        from hermes_max.comment_threads import dispatch_comment
        for result in [None, False, 1, 'yes']:
            async def refuse(event):
                event._gateway_accepted = result
            self.adapter.handle_message = refuse
            self.assertFalse(await dispatch_comment(self.adapter, created()))
        self.adapter.set_authorization_check(lambda *a, **k: False)
        self.adapter.handle_message = AsyncMock()
        self.assertTrue(await dispatch_comment(self.adapter, created()))
        self.adapter.handle_message.assert_not_awaited()

    async def test_real_native_handle_message_acceptance_and_no_prompt_memory(self):
        from hermes_max.comment_threads import dispatch_comment
        from gateway.platforms.base import BasePlatformAdapter
        self.adapter.handle_message = BasePlatformAdapter.handle_message.__get__(self.adapter)
        self.adapter._native_prompts.remember = lambda *a: self.fail('comment prompt memory forbidden')
        self.adapter.start_typing = AsyncMock()
        self.adapter.stop_typing = AsyncMock()
        seen = []
        async def handler(event):
            seen.append(event)
            return None
        self.adapter.set_message_handler(handler)
        self.assertTrue(await dispatch_comment(self.adapter, created()))
        await asyncio.gather(*list(self.adapter._session_tasks.values()))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].source.chat_type, 'channel')

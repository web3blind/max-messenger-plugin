"""Global presentation policy must not change routing, authority or clipboard bytes."""
import unittest
from dataclasses import replace
from types import SimpleNamespace
from gateway.config import PlatformConfig
from hermes_max.config import Settings
from hermes_max.project_controls import tagged_html
from hermes_max.project_navigator import contents
import test_adapter


class TagModes(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp

    def setup_project(self, mode, copy=False):
        self.a.settings = replace(self.a.settings, project_tag_mode=mode)
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Direction')
        self.a.projects.set_copy_response('chat:-9', '7', p.id, copy)
        return self.a.projects.get('chat:-9', '7', p.id)

    def buttons(self, body):
        return [b for a in body.get('attachments', []) if a['type'] == 'inline_keyboard'
                for row in a['payload']['buttons'] for b in row]

    def test_strict_config_and_default(self):
        self.assertEqual(Settings.from_platform(PlatformConfig()).project_tag_mode, 'messages')
        for mode in ('off', 'messages', 'switch'):
            self.assertEqual(Settings.from_platform(PlatformConfig(extra={'project_tag_mode': mode})).project_tag_mode, mode)
        for bad in (None, False, True, 0, [], {}, 'OFF', 'message', ' switch', ''):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Settings.from_platform(PlatformConfig(extra={'project_tag_mode': bad}))

    def test_strict_chat_override_config_and_global_fallback(self):
        import yaml
        extra = yaml.safe_load('project_tag_modes:\n  "-9": switch\n  "-10": "off"\n')
        cfg = Settings.from_platform(PlatformConfig(extra=extra))
        self.assertEqual(cfg.tag_mode_for('chat:-9'), 'switch')
        self.assertEqual(cfg.tag_mode_for('chat:-10'), 'off')
        self.assertEqual(cfg.tag_mode_for('chat:-11'), 'messages')
        extra['project_tag_modes']['-9'] = 'off'
        self.assertEqual(cfg.tag_mode_for('chat:-9'), 'switch')
        for bad in (None, [], '-9', {'chat:-9': 'switch'}, {'-09': 'switch'},
                    {-9: 'switch'}, {True: 'messages'}, {'-9': False},
                    {'-9': None}, {'-9': 'SWITCH'}, {'-9': ' switch'}, {'-9': []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Settings.from_platform(PlatformConfig(extra={'project_tag_modes': bad}))

    async def test_chat_override_controls_send_edit_card_and_switch_without_changing_other_chats(self):
        for mode in ('off', 'switch', 'messages'):
            p = self.setup_project('messages', copy=True)
            self.a.settings = replace(self.a.settings, project_tag_modes={'-9': mode})
            original = '  Literal #maxdir999 日本語\n'
            result = await self.a.send('chat:-9', original, metadata={'thread_id': p.thread_id})
            self.assertTrue(result.success)
            self.assertEqual(p.hashtag in self.sent[-1][3]['text'], mode == 'messages')
            self.assertIn(original, [b.get('payload') for b in self.buttons(self.sent[-1][3])])
            self.assertTrue((await self.a.edit_message('chat:-9', result.message_id, original)).success)
            self.assertEqual(p.hashtag in self.sent[-1][3]['text'], mode == 'messages')
            self.assertEqual(p.hashtag in tagged_html(self.a, 'chat:-9', result.message_id, 'Card'), mode == 'messages')
            await self.a.process_update(test_adapter.AdapterTests.update(self, '/project select ' + p.id, 'chat', 7))
            self.assertEqual(p.hashtag in self.sent[-1][3]['text'], mode != 'off')
            other = self.a.projects.create('chat:-10', '7', 'Other')
            from hermes_max.project_controls import project_tag
            self.assertEqual(project_tag(self.a.settings, other), '\n\n' + other.hashtag)
            self.assertEqual(self.a.settings.project_tag_mode, 'messages')

    async def test_send_split_edit_copy_and_literal_preservation(self):
        for mode in ('off', 'switch', 'messages'):
            with self.subTest(mode=mode):
                p = self.setup_project(mode, copy=True)
                original = '  Literal #maxdir999 日本語\n'
                result = await self.a.send('chat:-9', original, metadata={'thread_id': p.thread_id})
                self.assertTrue(result.success)
                body = self.sent[-1][3]
                self.assertEqual(p.hashtag in body['text'], mode == 'messages')
                self.assertIn(original, [b.get('payload') for b in self.buttons(body)])
                self.assertTrue((await self.a.edit_message('chat:-9', result.message_id, original)).success)
                self.assertIn('#maxdir999', self.sent[-1][3]['text'])
                self.assertEqual(p.hashtag in self.sent[-1][3]['text'], mode == 'messages')
                start = len(self.sent)
                result = await self.a.send('chat:-9', 'x' * 8000, metadata={'thread_id': p.thread_id})
                self.assertTrue(result.success)
                posts = [c[3] for c in self.sent[start:] if c[0] == 'POST']
                self.assertGreater(len(posts), 1)
                for body in posts:
                    self.assertLessEqual(len(body['text']), 4000)
                    self.assertIn('1024', body['text'])
                    self.assertEqual(p.hashtag in body['text'], mode == 'messages')

    async def test_inflight_selection_change_does_not_rebind_chunks(self):
        for mode in ('off', 'switch', 'messages'):
            p = self.setup_project(mode)
            q = self.a.projects.create('chat:-9', '7', 'Other')
            remote = self.a.client.request
            async def change_selection(method, path, **kwargs):
                result = await remote(method, path, **kwargs)
                if method == 'POST':
                    self.a.projects.select('chat:-9', '7', q.id)
                return result
            self.a.client.request = change_selection
            start = len(self.sent)
            result = await self.a.send('chat:-9', 'x' * 8000, metadata={'thread_id': p.thread_id})
            self.a.client.request = remote
            self.assertTrue(result.success)
            for call in self.sent[start:]:
                if call[0] == 'POST':
                    self.assertNotIn(q.hashtag, call[3]['text'])
                    self.assertEqual(p.hashtag in call[3]['text'], mode == 'messages')
            self.assertEqual(self.a.projects.delivered('chat:-9', result.message_id).id, p.id)

    async def test_no_tag_reserve_without_copy_note(self):
        for mode in ('off', 'switch'):
            p = self.setup_project(mode)
            start = len(self.sent)
            r = await self.a.send('chat:-9', 'x' * 4000, metadata={'thread_id': p.thread_id})
            self.assertTrue(r.success)
            self.assertEqual([c[3]['text'] for c in self.sent[start:] if c[0] == 'POST'], ['x' * 4000])
            self.assertTrue((await self.a.edit_message('chat:-9', r.message_id, 'x' * 4000)).success)

    async def test_card_send_redraw_settlement_and_retirement(self):
        for mode in ('off', 'switch', 'messages'):
            p = self.setup_project(mode, copy=True)
            remove = self.a.interactions.register('test.tags', lambda i: None)
            r = await self.a.send_card('chat:-9', 'Question', actor_id='7', session_key='test',
                buttons=[dict(label='Accept', namespace='test.tags', action='accept')],
                metadata={'thread_id': p.thread_id})
            self.assertTrue(r.success)
            self.assertEqual(p.hashtag in self.sent[-1][3]['text'], mode == 'messages')
            self.assertIn('Question', [b.get('payload') for b in self.buttons(self.sent[-1][3])])
            self.assertEqual(tagged_html(self.a, 'chat:-9', r.message_id, 'Redraw'),
                             'Redraw' + ('\n\n' + p.hashtag if mode == 'messages' else ''))
            origin = SimpleNamespace(client=self.a.client, dispatcher=self.a.interactions,
                profile=getattr(self.a, '_owner_profile', None), source=SimpleNamespace(chat_id='chat:-9'))
            card = dict(owner=(origin, None), message=r.message_id, unregister=remove,
                        ready=True, entry=SimpleNamespace(clarify_id='q'))
            await self.a._native_prompts.acknowledge(card, 'Accepted')
            self.assertEqual(p.hashtag in self.sent[-1][3]['text'], mode == 'messages')
            self.a._native_prompts.cards['test.tags'] = card
            await self.a._native_prompts.retire('q', 'Expired')
            self.assertEqual(p.hashtag in self.sent[-1][3]['text'], mode == 'messages')
            remove()

    async def test_shared_navigator_panel_listing_and_switch_commands(self):
        for mode in ('off', 'switch', 'messages'):
            self.a.settings = replace(self.a.settings, project_tag_mode=mode,
                project_chats=frozenset({'-9'}), shared_project_chats=frozenset({'-9'}))
            self.a._state()
            p = self.a.projects.create('chat:-9', 'shared', 'Shared')
            self.assertEqual(p.hashtag in contents(self.a, 'chat:-9')[0], mode == 'messages')
            for command, tagged in [('/project select ' + p.id, mode != 'off'),
                                    ('/projects', False), ('/project messages ' + p.id, mode == 'messages'),
                                    ('/project create Created', mode != 'off'),
                                    ('/project select missing', False)]:
                start = len(self.sent)
                update = test_adapter.AdapterTests.update(self, command, 'chat', 7)
                await self.a.process_update(update)
                posts = [c[3]['text'] for c in self.sent[start:] if c[0] == 'POST']
                self.assertTrue(posts)
                generated = any(row.hashtag in posts[0] for row in self.a.projects.menu('chat:-9', 'shared', limit=10))
                self.assertEqual(generated, tagged, (mode, command, posts))

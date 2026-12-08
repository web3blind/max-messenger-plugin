import unittest
from dataclasses import replace
from gateway.config import PlatformConfig
from gateway.session import SessionSource, build_session_key
from hermes_max.config import Settings
import test_adapter


class SharedDirections(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp

    def update(self, text='hello', actor=7, mid='input', reply=None):
        u = test_adapter.AdapterTests.update(self, text, 'chat', actor)
        u['message']['body']['mid'] = mid
        if reply:
            u['message']['link'] = {'type': 'reply', 'message': {'mid': reply}}
        return u

    async def setup_shared(self):
        self.a.settings = replace(self.a.settings, allowed_users=frozenset({'7', '8'}),
            project_chats=frozenset({'-9'}), shared_project_chats=frozenset({'-9'}))
        self.a._state()
        self.events = []
        async def handler(e):
            self.events.append(e)
            e._gateway_accepted = True
        self.a.handle_message = handler
        self.p = self.a.projects.create('chat:-9', 'shared', 'Home', context='Common context')
        self.q = self.a.projects.create('chat:-9', 'shared', 'Travel', context='Other context')
        for actor in ('7', '8'):
            self.a.projects.selected_shared('chat:-9', actor, self.p.id)

    async def test_real_actors_common_native_session_and_per_participant_selection(self):
        await self.setup_shared()
        private = self.a.projects.create('chat:-9', '7', 'Private secret', context='Do not expose')
        await self.a.process_update(self.update(actor=7, mid='one'))
        await self.a.process_update(self.update(actor=8, mid='two'))
        a, b = self.events
        self.assertEqual((a.source.user_id, b.source.user_id), ('7', '8'))
        restored = SessionSource.from_dict(a.source.to_dict())
        self.assertTrue(restored.shared_session)
        self.assertEqual(build_session_key(restored, thread_sessions_per_user=True),
                         build_session_key(b.source, thread_sessions_per_user=True))
        self.assertEqual(a.channel_prompt, 'Common context')
        await self.a.process_update(self.update('/project select ' + self.q.id, mid='select'))
        await self.a.process_update(self.update(actor=7, mid='three'))
        await self.a.process_update(self.update(actor=8, mid='four'))
        self.assertEqual([e.source.thread_id for e in self.events[-2:]], [self.q.thread_id, self.p.thread_id])
        await self.a.process_update(self.update('/projects', actor=8, mid='panel'))
        self.assertNotIn('Private secret', self.sent[-1][3]['text'])
        self.assertEqual(self.a.projects.get('chat:-9', '7', private.id), private)
        before = len(self.events)
        await self.a.process_update(self.update(actor=9, mid='denied'))
        self.assertEqual(len(self.events), before)

    async def test_inflight_reply_provenance_split_edit_listing_and_revocation(self):
        await self.setup_shared()
        await self.a.process_update(self.update(mid='source'))
        self.a.projects.selected_shared('chat:-9', '7', self.q.id)
        r = await self.a.send('chat:-9', 'a' * 8000, reply_to='source', metadata={'thread_id': self.p.thread_id})
        self.assertTrue(r.success)
        posts = [r for r in self.sent if r[0] == 'POST']
        self.assertEqual(len(posts), 3)
        for post in posts:
            self.assertLessEqual(len(post[3]['text']), 4000)
            self.assertTrue(post[3]['text'].endswith(self.p.hashtag))
            self.assertNotIn(self.q.hashtag, post[3]['text'])
        self.assertTrue((await self.a.edit_message('chat:-9', r.message_id, 'edited')).success)
        self.assertTrue(self.sent[-1][3]['text'].endswith(self.p.hashtag))
        await self.a.process_update(self.update(actor=8, mid='reply', reply=r.message_id))
        self.assertEqual(self.events[-1].source.thread_id, self.p.thread_id)
        await self.a.process_update(self.update('/project messages ' + self.p.id, actor=8, mid='list'))
        self.assertIn('source', self.sent[-1][3]['text'])
        self.assertIn(r.message_id, self.sent[-1][3]['text'])
        self.a.settings = replace(self.a.settings, allowed_users=frozenset({'8'}))
        before = len(self.sent)
        self.assertFalse((await self.a.send('chat:-9', 'denied', reply_to='source', metadata={'thread_id': self.p.thread_id})).success)
        self.assertEqual(len(self.sent), before)

    async def test_new_routes_selected_not_reply_and_anchorless_shared_send_fails(self):
        await self.setup_shared()
        await self.a.process_update(self.update(mid='old'))
        self.a.projects.selected_shared('chat:-9', '7', self.q.id)
        await self.a.process_update(self.update('/new', mid='new', reply='old'))
        self.assertEqual(self.events[-1].text, '/new')
        self.assertEqual(self.events[-1].source.thread_id, self.q.thread_id)
        self.assertFalse((await self.a.send('chat:-9#project=' + self.p.id, 'no anchor')).success)
        self.a.settings = replace(self.a.settings, project_chats=frozenset())
        await self.a.process_update(self.update(mid='disabled'))
        self.assertIsNone(self.events[-1].source.thread_id)
        self.assertFalse(self.events[-1].source.shared_session)

    async def test_message_listing_reads_only_indexed_exact_chat_and_shows_text(self):
        await self.setup_shared()
        await self.a.process_update(self.update('Original text', mid='indexed'))
        original = self.a.client.request
        reads = []
        async def request(method, path, params=None, json=None):
            if method == 'GET' and path.startswith('/messages/'):
                reads.append(path)
                return {'recipient': {'chat_id': -9}, 'body': {'mid': 'indexed', 'text': 'Читаемый перевод & <текст>'}}
            return await original(method, path, params=params, json=json)
        self.a.client.request = request
        await self.a.process_update(self.update('/project messages ' + self.p.id, mid='list'))
        self.assertEqual(reads, ['/messages/indexed'])
        self.assertIn('Читаемый перевод &amp; &lt;текст&gt;', self.sent[-1][3]['text'])
        self.assertEqual(self.sent[-1][3]['format'], 'html')
        async def wrong_chat(method, path, params=None, json=None):
            if method == 'GET':
                return {'recipient': {'chat_id': -10}, 'body': {'mid': 'indexed', 'text': 'Private foreign content'}}
            return await original(method, path, params=params, json=json)
        self.a.client.request = wrong_chat
        await self.a.process_update(self.update('/project messages ' + self.p.id, mid='list2'))
        self.assertNotIn('Private foreign content', self.sent[-1][3]['text'])
        self.assertIn('Сообщение недоступно.', self.sent[-1][3]['text'])

    async def test_native_command_policy_and_explicit_target_denials_precede_mutation_and_reads(self):
        await self.setup_shared()
        self.a.config.extra.update(group_allow_admin_from=['7'], group_user_allowed_commands=['projects'])
        await self.a.process_update(self.update('/project context ' + self.p.id + ' changed', actor=8, mid='restricted'))
        self.assertEqual(self.a.projects.get('chat:-9', 'shared', self.p.id).context, 'Common context')
        self.assertIn('нет права', self.sent[-1][3]['text'])
        self.a.config.extra['group_user_allowed_commands'] = ['project', 'projects']
        await self.a.process_update(self.update('/project context ' + self.p.id + ' allowed', actor=8, mid='allowed'))
        self.assertEqual(self.a.projects.get('chat:-9', 'shared', self.p.id).context, 'allowed')
        original = self.a._authorized
        def authorize(actor, chat, kind, **kwargs):
            return kwargs.get('thread_id') != self.q.thread_id and original(actor, chat, kind, **kwargs)
        self.a._authorized = authorize
        self.a.projects.record_message('chat:-9', 'shared', self.q.id, 'hidden', '7', 'chat', 'in')
        for action in ('context ' + self.q.id + ' forbidden', 'copy-response ' + self.q.id + ' on',
                       'pin ' + self.q.id, 'messages ' + self.q.id):
            start = len(self.sent)
            await self.a.process_update(self.update('/project ' + action, actor=8, mid='deny-' + action.split()[0]))
            self.assertFalse(any(c[0] == 'GET' and c[1].startswith('/messages/') for c in self.sent[start:]))
        unchanged = self.a.projects.get('chat:-9', 'shared', self.q.id)
        self.assertEqual(unchanged.context, 'Other context')
        self.assertFalse(unchanged.copy_response)
        self.assertFalse(unchanged.pinned)

    async def test_six_categories_reachable_with_readable_text_tags_and_independent_choices(self):
        from hermes_max.project_navigator import contents
        await self.setup_shared()
        names = ('Переводы', 'Поиск и места', 'Еда и покупки', 'Автомобили', 'Расходы', 'Быт и техника')
        # Categories are data, never runtime constants.
        rows = [self.a.projects.rename('chat:-9', 'shared', p.id, name)
                for p, name in zip((self.p, self.q), names[:2])]
        rows += [self.a.projects.create('chat:-9', 'shared', name) for name in names[2:]]
        self.a.settings = replace(self.a.settings, project_tag_modes={'-9': 'messages'})
        text, attachments = contents(self.a, 'chat:-9')
        buttons = [b for a in attachments for row in a['payload']['buttons'] for b in row]
        self.assertEqual(len(buttons), 9)
        self.assertLessEqual(len(text), 4000)
        self.assertTrue(all(b['type'] == 'message' and set(b) == {'type', 'text'} for b in buttons))
        self.assertFalse(any(p.hashtag in b['text'] for p in rows for b in buttons))
        for p in rows:
            self.assertIn(p.name + ' ' + p.hashtag, text)
            button = next(b for b in buttons if b['text'] == '/project select ' + p.id)
            await self.a.process_update(self.update(button['text'], actor=8, mid='select-' + p.id))
            await self.a.process_update(self.update(actor=8, mid='after-' + p.id))
            self.assertEqual(self.events[-1].source.thread_id, p.thread_id)
            self.assertEqual(self.events[-1].source.user_id, '8')
            await self.a.process_update(self.update(actor=7, mid='other-' + p.id))
            self.assertEqual(self.events[-1].source.thread_id, self.p.thread_id)
            self.assertEqual(self.events[-1].channel_prompt, 'Common context')
        self.assertEqual(self.a.projects.selected_shared('chat:-9', '8').id, rows[-1].id)
        self.assertEqual(self.a.projects.selected_shared('chat:-9', '7').id, self.p.id)

    def test_strict_shared_and_navigator_configuration(self):
        for key in ('shared_project_chats', 'project_navigator_chats'):
            for value in ('-9', [True], ['chat:-9'], ['-09']):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    Settings.from_platform(PlatformConfig(extra={key: value}))
        cfg = Settings.from_platform(PlatformConfig(extra={'project_chats': [], 'project_navigator_chats': [-9], 'shared_project_chats': [-9]}))
        self.assertFalse(cfg.shared_projects_enabled('chat:-9'))

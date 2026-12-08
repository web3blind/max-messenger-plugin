import unittest
from dataclasses import replace
from gateway.config import PlatformConfig
from hermes_max.config import Settings
import test_adapter
import test_connectmax_native as native


class ProjectConfig(unittest.TestCase):
    def test_strict_ids_and_absent_legacy(self):
        self.assertIsNone(Settings.from_platform(PlatformConfig()).project_chats)
        self.assertEqual(Settings.from_platform(PlatformConfig(extra={'project_chats': [-9, '7']})).project_chats, frozenset({'-9', '7'}))
        self.assertEqual(Settings.from_platform(PlatformConfig(extra={'project_chats': []})).project_chats, frozenset())
        for value in (None, '-9', {}, True, ['*'], ['chat:-9'], ['-09'], ['+9'], [' 9'], [False], [1.0], [2**63]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Settings.from_platform(PlatformConfig(extra={'project_chats': value}))


class ProjectRouting(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    update = test_adapter.AdapterTests.update

    async def test_disabled_input_ignores_stored_selection_reply_and_context_without_mutation(self):
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Private', cwd='/private', skills=['secret'], context='secret')
        self.a.projects.select('chat:-9', '7', p.id)
        self.a.projects.set_chat_context('chat:-9', '7', cwd='/common', skills=['common'], context='common')
        self.a.projects.record_delivery('chat:-9', '7', 'old', p.id)
        before = self.a.projects._db.total_changes
        self.a.settings = replace(self.a.settings, project_chats=frozenset({'-10'}))
        events = []
        async def handle(event):
            events.append(event)
            event._gateway_accepted = True
        self.a.handle_message = handle
        u = self.update()
        u['message']['link'] = {'type': 'reply', 'message': {'mid': 'old'}}
        self.assertTrue(await self.a.process_update(u))
        event = events[0]
        self.assertIsNone(event.source.thread_id)
        self.assertIsNone(event.auto_skill)
        self.assertIsNone(event.channel_prompt)
        self.assertNotIn('max_project_cwd', event.metadata)
        for command in ('/projects', '/project create Blocked', '/project select '+p.id,
                        '/project context '+p.id+' changed', '/project chat-settings {}'):
            await self.a.process_update(self.update(command))
            self.assertIn('отключены', self.sent[-1][3]['text'])
        self.assertEqual(self.a.projects._db.total_changes, before)
        self.assertEqual(self.a.projects.selected('chat:-9', '7'), p)

    async def test_opt_in_does_not_grant_access_and_enabled_context_still_routes(self):
        self.a.settings = replace(self.a.settings, project_chats=frozenset({'-9'}))
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Work', cwd='/work', skills=['research'], context='Project context')
        self.a.projects.select('chat:-9', '7', p.id)
        events = []
        async def handle(event):
            events.append(event)
            event._gateway_accepted = True
        self.a.handle_message = handle
        await self.a.process_update(self.update('/projects', actor=8))
        self.assertEqual(self.sent, [])
        await self.a.process_update(self.update())
        self.assertEqual(events[0].source.thread_id, p.thread_id)
        self.assertEqual(events[0].auto_skill, ['research'])
        self.assertEqual(events[0].channel_prompt, 'Project context')
        self.assertEqual(events[0].metadata['max_project_cwd'], '/work')

    async def test_disabled_callback_keeps_generic_dispatch_but_has_no_project_source(self):
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Private')
        self.a.projects.select('chat:-9', '7', p.id)
        self.a.projects.record_delivery('chat:-9', '7', 'old', p.id)
        self.a.settings = replace(self.a.settings, project_chats=frozenset())
        from hermes_max.interactive import Binding
        source = self.a.build_source('chat:-9', user_id='7', chat_type='dm', is_bot=False)
        self.a._canonicalize(source)
        seen = []
        self.a.interactions.register('generic', lambda i: seen.append(i.source))
        binding = Binding('7', self.a._source_session_key(source), 'chat:-9', 'old')
        token = self.a.interactions.issue('generic', 'ok', binding)
        await self.a.process_update({'update_type': 'message_callback', 'callback': {
            'callback_id': 'c', 'payload': token, 'user': {'user_id': 7, 'is_bot': False}},
            'message': {'recipient': {'chat_id': -9, 'chat_type': 'dialog'}, 'body': {'mid': 'old'}}})
        self.assertEqual(len(seen), 1)
        self.assertIsNone(seen[0].thread_id)

    async def test_disabled_explicit_project_send_cannot_record_provenance(self):
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Private')
        self.a.settings = replace(self.a.settings, project_chats=frozenset())
        self.assertFalse((await self.a.send('chat:-9#project='+p.id, 'blocked')).success)
        self.assertEqual(self.sent, [])


class ProjectPanel(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    update = test_adapter.AdapterTests.update

    def buttons(self):
        return [b for row in self.sent[-1][3]['attachments'][0]['payload']['buttons'] for b in row]

    async def test_explicit_panel_empty_and_paged_scoped_ordered_selection(self):
        self.a.settings = replace(self.a.settings, project_chats=frozenset({'-9'}))
        await self.a.process_update(self.update('/projects'))
        self.assertIn('Пока нет проектов', self.sent[-1][3]['text'])
        self.assertEqual(self.buttons(), [{'type': 'message', 'text': '/project create'}, {'type': 'message', 'text': '/new'}, {'type': 'message', 'text': '/help'}])
        self.assertIn('/project create Название', self.sent[-1][3]['text'])
        projects = [self.a.projects.create('chat:-9', '7', 'P'+str(i)) for i in range(7)]
        self.a.projects.select('chat:-9', '7', projects[0].id)
        self.a.projects.pin('chat:-9', '7', projects[1].id)
        self.a.projects.create('chat:-9', '8', 'Other actor secret')
        self.a.projects.create('chat:-10', '7', 'Other chat secret')
        await self.a.process_update(self.update('/projects'))
        text = self.sent[-1][3]['text']
        buttons = self.buttons()
        self.assertIn('Выбран: P0', text)
        self.assertNotIn('secret', text)
        self.assertEqual(buttons[0], {'type': 'message', 'text': '/project select '+projects[1].id})
        self.assertIn({'type': 'message', 'text': '/projects 5'}, buttons)
        self.assertTrue(all(set(b) == {'type', 'text'} and b['type'] == 'message' for b in buttons))
        await self.a.process_update(self.update('/projects 5'))
        self.assertIn({'type': 'message', 'text': '/projects 0'}, self.buttons())
        self.assertNotIn({'type': 'message', 'text': '/projects 10'}, self.buttons())
        await self.a.process_update(self.update('/projects 100'))
        self.assertIn('На этой странице нет проектов', self.sent[-1][3]['text'])

    async def test_real_select_and_new_messages_keep_native_source_and_no_unsolicited_panel(self):
        self.a.settings = replace(self.a.settings, project_chats=frozenset({'-9'}))
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Work')
        await self.a.process_update(self.update('/project select '+p.id))
        self.assertEqual(self.a.projects.selected('chat:-9', '7'), p)
        self.assertNotIn('attachments', self.sent[-1][3])
        events = []
        async def native_handler(event):
            events.append(event)
            self.assertIs(event.source._transport_adapter_ref(), self.a)
            event._gateway_accepted = True
        self.a.handle_message = native_handler
        for enabled in (True, False):
            self.a.settings = replace(self.a.settings, project_chats=frozenset({'-9'}) if enabled else frozenset())
            for command in ('/new', '/help', '/stop', 'ordinary'):
                update = self.update(command)
                self.assertTrue(await self.a.process_update(update))
                self.assertEqual(events[-1].text, command)
                self.assertEqual(events[-1].raw_message, update)
                self.assertEqual(events[-1].source.thread_id, p.thread_id if enabled else None)
            await self.a.send('chat:-9', 'ordinary reply')
            self.assertNotIn('attachments', self.sent[-1][3])

    async def test_real_new_reaches_native_base_handler_with_original_admission(self):
        self.a.settings = replace(self.a.settings, project_chats=frozenset({'-9'}))
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Work')
        self.a.projects.select('chat:-9', '7', p.id)
        seen = []
        async def handler(event):
            seen.append(event)
            return None
        self.a.set_message_handler(handler)
        update = self.update('/new')
        self.assertTrue(await self.a.process_update(update))
        import asyncio
        await asyncio.gather(*list(self.a._session_tasks.values()))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].get_command(), 'new')
        self.assertEqual(seen[0].raw_message, update)
        self.assertEqual(seen[0].source.thread_id, p.thread_id)
        self.assertIs(seen[0].source._transport_adapter_ref(), self.a)
        self.assertEqual(self.sent, [])

    async def test_other_actor_cannot_select_panel_project_and_legacy_has_only_text(self):
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Hidden')
        self.a.settings = replace(self.a.settings, allowed_users=frozenset({'7', '8'}), project_chats=frozenset({'-9'}))
        await self.a.process_update(self.update('/projects', actor=8))
        self.assertNotIn('Hidden', self.sent[-1][3]['text'])
        await self.a.process_update(self.update('/project select '+p.id, actor=8))
        self.assertIsNone(self.a.projects.selected('chat:-9', '8'))
        self.a.settings = replace(self.a.settings, project_chats=None)
        await self.a.process_update(self.update('/projects'))
        self.assertIn('Hidden', self.sent[-1][3]['text'])
        self.assertNotIn('attachments', self.sent[-1][3])


class NativeProjectConfig(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeFlow.asyncSetUp

    async def test_native_yaml_and_factory(self):
        from hermes_cli.config import read_user_config_raw, atomic_config_write
        from gateway.config import load_gateway_config, Platform
        from hermes_max.initmax import owner_scope
        raw = read_user_config_raw(self.home/'config.yaml')
        raw['platforms']['max']['extra']['project_chats'] = ['-9']
        raw['telegram'] = {'project_chats': ['-10']}
        atomic_config_write(self.home/'config.yaml', raw)
        (self.home/'.env').write_text('MAX_BOT_TOKEN=synthetic-token\n')
        with owner_scope(self.home):
            cfg = load_gateway_config()
            candidate = self.runner._create_adapter(Platform('max'), cfg.platforms[Platform('max')])
        self.assertIsNotNone(candidate)
        self.addAsyncCleanup(candidate.disconnect)
        self.assertEqual(candidate.settings.project_chats, frozenset({'-9'}))

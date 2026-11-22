import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from gateway.config import PlatformConfig
import test_adapter
import test_connectmax_native as native


class MentionPatternsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await test_adapter.AdapterTests.asyncSetUp(self)

    def configured(self, patterns=None):
        from hermes_max.adapter import MaxAdapter
        adapter = MaxAdapter(PlatformConfig(token='fixture', extra={
            'allowed_users': ['7'], 'allowed_chats': ['-9'],
            'mention_patterns': patterns,
        }), state_dir=Path(self.tmp.name)/'mentions')
        self.addAsyncCleanup(adapter.disconnect)
        adapter._bot_id = '99'
        adapter._bot_username = 'fixture_bot'
        events = []
        async def handle(event):
            events.append(event)
            event._gateway_accepted = True
        adapter.handle_message = handle
        return adapter, events

    async def test_configured_name_triggers_authorized_group_message(self):
        adapter, events = self.configured([r'(?<![\w@])зв[её]здочка\b'])
        update = test_adapter.AdapterTests.update(self, 'ЗВЁЗДОЧКА, помоги', 'chat')
        self.assertTrue(await adapter.process_update(update))
        self.assertEqual([e.text for e in events], ['ЗВЁЗДОЧКА, помоги'])

    async def test_names_do_not_bypass_author_or_chat_access_or_download_media(self):
        adapter, events = self.configured(r'звездочка\b')
        with patch.object(adapter, '_attachments', new_callable=AsyncMock) as media:
            for sender, chat in [(8, -9), (7, -10)]:
                update = test_adapter.AdapterTests.update(self, 'звездочка', 'chat')
                update['message']['sender']['user_id'] = sender
                update['message']['recipient']['chat_id'] = chat
                await adapter.process_update(update)
            self.assertEqual(events, [])
            media.assert_not_awaited()

    async def test_empty_patterns_do_not_invent_any_names(self):
        adapter, events = self.configured([])
        await adapter.process_update(test_adapter.AdapterTests.update(self, 'ИИЛада, курсор, звездочка', 'chat'))
        self.assertEqual(events, [])
        await adapter.process_update(test_adapter.AdapterTests.update(self, '@fixture_bot помоги', 'chat'))
        self.assertEqual(len(events), 1)

    async def test_word_boundaries_do_not_trigger_inside_another_word_or_username(self):
        adapter, events = self.configured(r'(?<![\w@])звездочка\b')
        for text in ['суперзвездочка', '@звездочка', 'звездочкадругая']:
            await adapter.process_update(test_adapter.AdapterTests.update(self, text, 'chat'))
        self.assertEqual(events, [])
        await adapter.process_update(test_adapter.AdapterTests.update(self, 'Привет, звездочка!', 'chat'))
        self.assertEqual(len(events), 1)

    async def test_operator_attach_preserves_concurrent_pending_requests(self):
        from hermes_max.connect_store import ConnectStore, Origin
        from pathlib import Path
        path = Path(self.tmp.name)/'operator.sqlite3'
        live = ConnectStore(path)
        self.addCleanup(live.close)
        origin = Origin('default', '/fixture', 'telegram', '1', '', '1', 'default')
        live.issue(origin, 'policy')
        request = live.db.execute('SELECT request FROM pending').fetchone()[0]
        operator = ConnectStore(path, clear_pending=False)
        self.addCleanup(operator.close)
        self.assertEqual(operator.db.execute('SELECT request FROM pending').fetchone()[0], request)

    async def test_invalid_pattern_does_not_open_group_access(self):
        with self.assertLogs('hermes_max.adapter', level='WARNING'):
            adapter, events = self.configured(['[', 123])
        await adapter.process_update(test_adapter.AdapterTests.update(self, 'любой текст', 'chat'))
        self.assertEqual(events, [])


class NativeMentionConfiguration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await native.NativeFlow.asyncSetUp(self)

    async def test_native_yaml_and_factory_deliver_custom_patterns_without_telegram_inheritance(self):
        from hermes_cli.config import read_user_config_raw, atomic_config_write
        from gateway.config import load_gateway_config, Platform
        from hermes_max.initmax import owner_scope
        raw = read_user_config_raw(self.home/'config.yaml')
        pattern = r'(?<![\w@])лютик\b'
        raw['platforms']['max']['extra']['mention_patterns'] = [pattern]
        raw['telegram'] = {'mention_patterns': ['другоеимя']}
        atomic_config_write(self.home/'config.yaml', raw)
        (self.home/'.env').write_text('MAX_BOT_TOKEN=synthetic-token\n')
        with owner_scope(self.home):
            config = load_gateway_config()
            candidate = self.runner._create_adapter(Platform('max'), config.platforms[Platform('max')])
        self.addAsyncCleanup(candidate.disconnect)
        self.assertEqual(candidate.config.extra['mention_patterns'], [pattern])
        self.assertTrue(candidate._mentioned({'text': 'ЛЮТИК, помоги'}))
        self.assertFalse(candidate._mentioned({'text': 'другоеимя'}))

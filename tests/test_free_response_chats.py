import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from gateway.config import PlatformConfig
import test_adapter
import test_connectmax_native as native


class FreeResponseChats(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp

    def configured(self, extra=None):
        from hermes_max.adapter import MaxAdapter
        settings = {'allowed_users': ['7'], 'allowed_chats': ['-9', '-10'],
                    'free_response_chats': ['-9'], 'mention_patterns': [r'лютик\b']}
        settings.update(extra or {})
        adapter = MaxAdapter(PlatformConfig(token='fixture', extra=settings), state_dir=Path(self.tmp.name)/'free')
        self.addAsyncCleanup(adapter.disconnect)
        events = []
        async def handle(event):
            events.append(event)
            event._gateway_accepted = True
        adapter.handle_message = handle
        return adapter, events

    async def test_only_selected_authorized_group_accepts_unaddressed_messages(self):
        adapter, events = self.configured()
        await adapter.process_update(test_adapter.AdapterTests.update(self, 'Обычный разговор', 'chat'))
        self.assertEqual(len(events), 1)
        other = test_adapter.AdapterTests.update(self, 'Обычный разговор', 'chat')
        other['message']['recipient']['chat_id'] = -10
        await adapter.process_update(other)
        self.assertEqual(len(events), 1)
        other['message']['body']['text'] = 'Лютик, помоги'
        await adapter.process_update(other)
        self.assertEqual(len(events), 2)

    async def test_free_mode_does_not_allow_unknown_author_or_other_chat_or_bots(self):
        adapter, events = self.configured()
        with patch.object(adapter, '_attachments', new_callable=AsyncMock) as media:
            for user, chat, bot in [(8, -9, False), (7, -11, False), (7, -9, True)]:
                update = test_adapter.AdapterTests.update(self, 'Обычный разговор', 'chat')
                update['message']['sender'].update(user_id=user, is_bot=bot)
                update['message']['recipient']['chat_id'] = chat
                await adapter.process_update(update)
            self.assertEqual(events, [])
            media.assert_not_awaited()

    async def test_empty_list_keeps_mention_required(self):
        adapter, events = self.configured({'free_response_chats': []})
        await adapter.process_update(test_adapter.AdapterTests.update(self, 'Обычный разговор', 'chat'))
        self.assertEqual(events, [])

    async def test_invalid_or_wildcard_chat_setting_is_rejected(self):
        from hermes_max.config import Settings
        for value in ['-9', ['*'], ['chat:-9'], ['-09'], [False]]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                Settings.from_platform(PlatformConfig(extra={'free_response_chats': value}))


class NativeFreeResponseConfig(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeFlow.asyncSetUp

    async def test_native_yaml_and_factory_deliver_exact_free_chat_setting(self):
        from hermes_cli.config import read_user_config_raw, atomic_config_write
        from gateway.config import load_gateway_config, Platform
        from hermes_max.initmax import owner_scope
        raw = read_user_config_raw(self.home/'config.yaml')
        raw['platforms']['max']['extra']['free_response_chats'] = ['-9']
        raw['telegram'] = {'free_response_chats': ['-10']}
        atomic_config_write(self.home/'config.yaml', raw)
        (self.home/'.env').write_text('MAX_BOT_TOKEN=synthetic-token\n')
        with owner_scope(self.home):
            cfg = load_gateway_config()
            candidate = self.runner._create_adapter(Platform('max'), cfg.platforms[Platform('max')])
        self.assertIsNotNone(candidate)
        self.addAsyncCleanup(candidate.disconnect)
        self.assertEqual(candidate.settings.free_response_chats, frozenset({'-9'}))
        self.assertNotIn('-10', candidate.settings.free_response_chats)

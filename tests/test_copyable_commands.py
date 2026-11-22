"""Telegram control instructions expose exact copyable command entities."""
import re
import unittest
import test_connectmax_buttons as fixture
from hermes_max.connectmax import ConnectMax
from gateway.config import Platform


class CopyableCommands(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.Buttons.asyncSetUp
    telegram_home = fixture.Buttons.telegram_home

    async def test_telegram_sdk_receives_exact_command_and_code_entities(self):
        await self.telegram_home()
        text = 'Код: Code_123-abc\nОтправьте: /connectmax Code_123-abc\n/connectmax confirm abc123\n/connectmax cancel abc123'
        self.assertTrue(await ConnectMax._send(self.runner, self.source, text))
        sent = [d for n, d in self.remote.calls if n == 'sendMessage'][-1]
        rendered = re.sub(r'\\(.)', r'\1', sent['text'])
        self.assertIn('`Code_123-abc`', rendered)
        self.assertIn('`/connectmax Code_123-abc`', rendered)
        self.assertIn('`/connectmax confirm abc123`', rendered)
        self.assertIn('`/connectmax cancel abc123`', rendered)
        self.assertEqual(sent['parse_mode'], 'MarkdownV2')

    async def test_unknown_platform_is_not_given_markup(self):
        # Unknown platforms retain their existing literal control text.
        from hermes_max.connectmax import control_text
        self.assertEqual(control_text('/connectmax confirm abc123', 'discord'), '/connectmax confirm abc123')

"""Button factories must accept the real host-loaded Telegram adapter."""
import unittest
from pathlib import Path
from telegram.ext import Application
import test_connectmax_buttons as fixture
from gateway.config import Platform


class HostTelegramButtons(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.Buttons.asyncSetUp
    dispatch = fixture.Buttons.dispatch
    claim_update = fixture.Buttons.claim_update
    pending_telegram = fixture.Buttons.pending_telegram
    tokens = fixture.Buttons.tokens
    callback = fixture.Buttons.callback

    async def test_host_namespace_adapter_dispatches_confirmation_buttons(self):
        from hermes_cli.plugins import get_plugin_manager
        from hermes_cli.plugins_manifest import PluginManifest
        import hermes_cli.plugins as host
        root = Path(host.__file__).resolve().parents[1] / 'plugins' / 'platforms' / 'telegram'
        module = get_plugin_manager()._load_directory_module(PluginManifest(
            name='telegram', key='platforms/telegram', source='bundled', path=str(root), kind='platform'))
        Adapter = module.register.__globals__['TelegramAdapter']
        self.remote = fixture.Remote()
        self.app = Application.builder().token('123:synthetic').request(self.remote).updater(None).build()
        await self.app.initialize()
        self.addAsyncCleanup(self.app.shutdown)
        self.telegram = Adapter(self.runner.config.platforms[Platform.TELEGRAM])
        self.telegram._app = self.app
        self.telegram._bot = self.app.bot
        self.runner.adapters[Platform.TELEGRAM] = self.telegram
        self.telegram.gateway_runner = self.runner
        self.telegram.set_authorization_check(self.runner._make_adapter_auth_check(Platform.TELEGRAM))
        self.source = self.telegram.build_source('10', user_id='7', chat_type='dm', thread_id='4')
        self.runner._canonicalize(self.source)
        self.telegram._wire_plugin_handlers(self.app)
        self.telegram._register_handlers(self.app)
        self.assertIn(self.telegram, self.coordinator.buttons.transports)
        tokens = await self.pending_telegram()
        await self.app.process_update(self.callback(tokens[0]))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.max._authorized('72', '91', 'dialog'))

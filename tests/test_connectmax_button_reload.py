"""Offline native rediscovery on existing clients, with only remote I/O replaced."""
import unittest

import test_connectmax_buttons as fixture
from gateway.config import Platform


class Reload(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.Buttons.asyncSetUp
    dispatch = fixture.Buttons.dispatch
    claim_update = fixture.Buttons.claim_update
    telegram_home = fixture.Buttons.telegram_home
    callback = fixture.Buttons.callback
    tokens = fixture.Buttons.tokens
    pending_telegram = fixture.Buttons.pending_telegram
    max_home = fixture.Buttons.max_home
    max_callback = fixture.Buttons.max_callback
    pending_max = fixture.Buttons.pending_max

    def reload_connected(self):
        from hermes_cli.plugins import get_plugin_manager
        from gateway.platform_registry import platform_registry

        previous = self.coordinator.buttons
        get_plugin_manager().discover_and_load(force=True)
        self.coordinator = platform_registry.get('max').adapter_factory.__self__
        self.assertIsNot(self.coordinator.buttons, previous)
        self.assertTrue(previous.closed)
        self.assertFalse(previous.handle.active)
        self.assertFalse(previous.pending)
        for adapter in self.runner.adapters.values():
            adapter.rewire_plugin_handlers()
            adapter.rewire_plugin_handlers()
        return previous

    def telegram_handler(self):
        handlers = [h for group in self.app.handlers.values() for h in group if getattr(h, 'pattern', None)
                    and h.pattern.pattern.startswith('^cmx1:')]
        self.assertEqual(len(handlers), 1, 'Exactly one current SDK handler after rediscovery')
        return handlers[0]

    async def test_telegram_rediscovery_rewires_same_application_and_fences_old_closures(self):
        await self.telegram_home()
        old_tokens = await self.pending_telegram()
        old_mid = self.remote.mid
        saved = self.telegram_handler()
        previous = self.reload_connected()
        self.assertIs(self.telegram._app, self.app)
        self.assertIs(self.coordinator.buttons.transports.get(self.telegram), self.app)
        self.assertNotIn(saved, [h for group in self.app.handlers.values() for h in group])
        self.telegram_handler()
        await saved.callback(self.callback(old_tokens[0], mid=old_mid), None)
        await self.app.process_update(self.callback(old_tokens[0], mid=old_mid))
        self.assertFalse(previous.active())
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        tokens = await self.pending_telegram()
        self.assertNotEqual(tokens, old_tokens)
        # Old capabilities cannot borrow the new registration or request generation.
        await self.app.process_update(self.callback(old_tokens[0], mid=old_mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.app.process_update(self.callback(tokens[1]))
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.reload_connected()
        self.telegram_handler()
        tokens = await self.pending_telegram()
        await self.app.process_update(self.callback(tokens[0]))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.max._authorized('71', '92', 'dialog'))

    async def test_max_rediscovery_rewires_same_client_and_dispatcher(self):
        await self.max_home()
        client, dispatcher = self.max.client, self.max.interactions
        old_tokens, old_mid = await self.pending_max()
        self.reload_connected()
        self.assertIs(self.runner.adapters[Platform('max')], self.max)
        self.assertIs(self.max.client, client)
        self.assertIs(self.max.interactions, dispatcher)
        self.assertIs(self.coordinator.buttons.transports.get(self.max), client)
        self.assertIs(self.coordinator.buttons.dispatchers.get(self.max), dispatcher)
        await self.max.process_update(self.max_callback(old_tokens[0], old_mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        tokens, mid = await self.pending_max()
        self.assertNotEqual(tokens, old_tokens)
        await self.max.process_update(self.max_callback(old_tokens[0], old_mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.max.process_update(self.max_callback(tokens[1], mid))
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.reload_connected()
        tokens, mid = await self.pending_max()
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.max._authorized('71', '92', 'dialog'))

    async def test_max_factory_rejects_foreign_adapter_and_wrong_native_client(self):
        from plugins.platforms.telegram.adapter import TelegramAdapter
        from types import SimpleNamespace

        await self.max_home()
        self.reload_connected()
        buttons = self.coordinator.buttons
        current = buttons.transports[self.max]
        buttons.max_factory(object(), self.max)
        self.assertIs(buttons.transports[self.max], current)
        foreign = TelegramAdapter(self.runner.config.platforms[Platform.TELEGRAM])
        foreign.platform = Platform('max')
        foreign.client = current
        foreign.interactions = SimpleNamespace(register=lambda *args: self.fail('Foreign adapter was wired'))
        buttons.max_factory(current, foreign)
        self.assertNotIn(foreign, buttons.transports)

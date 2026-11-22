"""Read-only characterization of the actual installed host surfaces."""
import inspect
from types import SimpleNamespace
import unittest


class HostInteractiveContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_ctx_registration_and_native_base_text_fallback(self):
        from hermes_cli.plugins import PluginContext
        from gateway.config import Platform, PlatformConfig
        from gateway.platforms.base import BasePlatformAdapter, SendResult
        from hermes_max.interactive import InteractionDispatcher
        from examples.fake_mail import FakeMailService, register_mail_extension
        manager = SimpleNamespace(_platform_handler_factories={})
        cleanups = []
        ctx = SimpleNamespace(_manager=manager, manifest=SimpleNamespace(name='offline-mail-example'),
                              on_unload=cleanups.append)
        ctx.register_platform_handler = lambda platform, factory: PluginContext.register_platform_handler(ctx, platform, factory)
        self.assertEqual(list(inspect.signature(PluginContext.register_platform_handler).parameters), ['self', 'platform', 'factory'])
        self.assertIsNone(register_mail_extension(ctx, FakeMailService([])))
        factory, plugin_name = manager._platform_handler_factories['max'][0]
        self.assertEqual(plugin_name, 'offline-mail-example')
        self.assertEqual(list(inspect.signature(factory).parameters), ['native', 'adapter'])
        factory(None, SimpleNamespace(interactions=InteractionDispatcher()))
        self.assertEqual(len(cleanups), 1)
        cleanups[0]()

        class Probe(BasePlatformAdapter):
            async def connect(self, *, is_reconnect=False): return False
            async def disconnect(self): pass
            async def get_chat_info(self, chat_id): return {}
            async def send(self, chat_id, content, reply_to=None, metadata=None):
                sent.append((chat_id, content, metadata))
                return SendResult(True, message_id='synthetic')
        sent = []
        adapter = Probe(PlatformConfig(), Platform.TELEGRAM)
        self.assertFalse(adapter.supports_exec_approval_buttons())
        self.assertFalse((await adapter.send_exec_approval('chat', 'echo no-op', 'session')).success)
        self.assertFalse((await adapter.send_slash_confirm('chat', 'Title', 'Message', 'session', 'id')).success)
        self.assertTrue((await adapter.send_clarify('chat', 'What next?', None, 'synthetic', 'session', metadata={'thread_id': 'lane'})).success)
        self.assertIn('What next?', sent[0][1])
        self.assertEqual(sent[0][2], {'thread_id': 'lane'})
        self.assertFalse(hasattr(BasePlatformAdapter, 'send_model_picker'))
        self.assertFalse(hasattr(BasePlatformAdapter, 'send_choice_picker'))


if __name__ == '__main__':
    unittest.main()

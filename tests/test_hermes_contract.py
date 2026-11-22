"""Characterization probes of real Hermes imports, never a candidate installed plugin."""
import asyncio
import inspect
from pathlib import Path
import tempfile
import unittest


class HermesContractTests(unittest.TestCase):
    def test_real_gateway_loader_preserves_yaml_and_scoped_policy(self):
        from gateway.config import Platform, load_gateway_config
        from gateway.platform_registry import PlatformEntry, platform_registry
        from hermes_constants import set_hermes_home_override, reset_hermes_home_override, hermes_home_key
        from hermes_max.config import Settings
        from agent.secret_scope import set_secret_scope, reset_secret_scope
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / 'config.yaml').write_text('''platforms:
  max:
    enabled: false
    extra:
      transport: polling
      allowed_users: ['11']
      allowed_chats: ['-12']
      require_mention: false
''')
            override = set_hermes_home_override(home)
            scope = set_secret_scope({})
            key = hermes_home_key()
            # Probe registration only: not an adapter or deployed plugin, and never started.
            platform_registry.register(PlatformEntry('max', 'MAX contract probe', Settings.from_platform,
                                                     lambda: True), scope=key)
            try:
                cfg = load_gateway_config().platforms[Platform('max')]
                self.assertFalse(cfg.enabled)
                settings = Settings.from_platform(cfg)
                self.assertFalse(settings.require_mention)
                self.assertTrue(settings.permits('11', '-12', 'chat'))
                self.assertFalse(settings.permits('22', '-12', 'chat'))
                self.assertFalse(settings.token)
            finally:
                platform_registry.unregister('max', scope=key)
                reset_secret_scope(scope)
                reset_hermes_home_override(override)

    def test_native_source_and_approval_prompt_do_not_supply_requester(self):
        from gateway.config import Platform, PlatformConfig
        from gateway.platform_registry import PlatformEntry, platform_registry
        from gateway.platforms.base import BasePlatformAdapter, SendResult
        from hermes_constants import hermes_home_key
        captured = []

        class Probe(BasePlatformAdapter):
            async def connect(self, *, is_reconnect=False):
                return False

            async def disconnect(self):
                pass

            async def send(self, chat_id, content, reply_to=None, metadata=None):
                return SendResult(True, message_id='synthetic')

            async def get_chat_info(self, chat_id):
                return {}

            async def _send_exec_approval_prompt(self, prompt):
                captured.append(prompt)
                return SendResult(True, message_id='synthetic')

        scope = hermes_home_key()
        platform_registry.register(PlatformEntry('max', 'MAX contract probe', lambda c: c, lambda: True), scope=scope)
        try:
            adapter = Probe(PlatformConfig(), Platform('max'))
            source = adapter.build_source('chat:-12', user_id='11', chat_type='group')
            self.assertEqual(source.chat_id, 'chat:-12')
            self.assertEqual(source.user_id, '11')
            self.assertEqual(source.platform.value, 'max')
            asyncio.run(adapter.send_exec_approval('chat:-12', 'echo synthetic', 'synthetic-session', metadata=None))
            self.assertIsNone(captured[0].metadata)
            self.assertEqual(captured[0].session_key, 'synthetic-session')
            self.assertNotIn('user_id', inspect.signature(adapter.send_exec_approval).parameters)
        finally:
            platform_registry.unregister('max', scope=scope)


if __name__ == '__main__':
    unittest.main()

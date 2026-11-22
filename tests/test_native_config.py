"""Production-shaped YAML must survive native core authorization bridging."""
import tempfile
import unittest
from pathlib import Path


class NativeConfigTests(unittest.TestCase):
    def test_loader_acl_can_construct_adapter_and_authorize_known_user(self):
        from gateway.config import Platform, load_gateway_config
        from gateway.platform_registry import PlatformEntry, platform_registry
        from gateway.authz_mixin import GatewayAuthorizationMixin
        from hermes_constants import set_hermes_home_override, reset_hermes_home_override, hermes_home_key
        from agent.secret_scope import set_secret_scope, reset_secret_scope
        from hermes_max.adapter import MaxAdapter
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / 'config.yaml').write_text('''platforms:
  max:
    enabled: false
    allow_from: ['7']
    group_allow_from: ['7']
    allow_admin_from: ['7']
    extra:
      allowed_users: ['7']
      allowed_chats: ['-9']
      transport: polling
''')
            override = set_hermes_home_override(home)
            secret = set_secret_scope({})
            scope = hermes_home_key()
            platform_registry.register(PlatformEntry('max', 'MAX', MaxAdapter, lambda: True), scope=scope)
            try:
                config = load_gateway_config().platforms[Platform('max')]
                adapter = MaxAdapter(config, state_dir=home / 'state')
                self.assertTrue(adapter.settings.permits('7', '-9', 'chat'))
                self.assertFalse(adapter.settings.permits('8', '-9', 'chat'))

                class Authorization(GatewayAuthorizationMixin):
                    def _delivery_adapter_for(self, source):
                        return adapter

                auth = Authorization()
                for native_kind, is_group in [('dm', False), ('group', True)]:
                    source = adapter.build_source('chat:-9', user_id='7', chat_type=native_kind)
                    self.assertTrue(auth._adapter_extra_allowlist_authorizes(source, '7', is_group))
                    self.assertFalse(auth._adapter_extra_allowlist_authorizes(source, '8', is_group))
            finally:
                platform_registry.unregister('max', scope=scope)
                reset_secret_scope(secret)
                reset_hermes_home_override(override)

    def test_unknown_plugin_setting_is_still_rejected(self):
        from gateway.config import PlatformConfig
        from hermes_max.config import Settings
        with self.assertRaises(ValueError):
            Settings.from_platform(PlatformConfig(extra={'allow_from': ['7'], 'allowd_users': ['7']}))

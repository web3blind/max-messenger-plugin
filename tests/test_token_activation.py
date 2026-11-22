"""Real native loader contracts for token-only setup and explicit disable."""
import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch


class TokenActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from hermes_cli.plugins import discover_plugins
        cls.home = Path(os.environ['HERMES_HOME'])
        shutil.copytree(Path(__file__).resolve().parents[1], cls.home / 'plugins' / 'max-platform',
                        ignore=shutil.ignore_patterns('dist', '__pycache__'), dirs_exist_ok=True)
        (cls.home / 'config.yaml').write_text('plugins:\n  enabled: [max-platform]\n  isolation: in_process\n')
        discover_plugins(force=True)

    def load(self, token, enabled=None):
        from agent.secret_scope import set_secret_scope, reset_secret_scope
        from gateway.config import load_gateway_config, Platform
        text = 'plugins:\n  enabled: [max-platform]\n  isolation: in_process\n'
        if enabled is not None:
            text += 'platforms:\n  max:\n    enabled: ' + str(enabled).lower() + '\n'
        (self.home / 'config.yaml').write_text(text)
        scope = set_secret_scope({'MAX_BOT_TOKEN': token} if token else {}, profile_home=str(self.home))
        try:
            with patch('socket.socket.connect', side_effect=AssertionError('configuration must be offline')):
                config = load_gateway_config()
            return config.platforms.get(Platform('max'))
        finally:
            reset_secret_scope(scope)

    def test_token_enables_without_manual_enabled_flag(self):
        config = self.load('synthetic-max-token')
        self.assertIsNotNone(config)
        assert config is not None
        self.assertTrue(config.enabled)
        from hermes_max.config import Settings
        self.assertFalse(Settings.from_platform(config).allowed_users)

    def test_explicit_disable_survives_token(self):
        config = self.load('synthetic-max-token', enabled=False)
        assert config is not None
        self.assertFalse(config.enabled)

    def test_scoped_missing_token_does_not_borrow_process_secret(self):
        from agent.secret_scope import set_multiplex_context, reset_multiplex_context
        ctx = set_multiplex_context(True)
        try:
            with patch.dict(os.environ, {'MAX_BOT_TOKEN': 'other-profile-token'}):
                config = self.load(None)
            self.assertTrue(config is None or not config.enabled)
        finally:
            reset_multiplex_context(ctx)

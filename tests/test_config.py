"""Fail-closed policy and scoped credential access with actual Hermes helpers."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch


class ConfigTests(unittest.TestCase):
    def test_access_requires_explicit_user_and_group_allowlist(self):
        from hermes_max.config import Settings
        cfg = Settings.from_platform(SimpleNamespace(token=None, extra={
            'transport': 'polling', 'allowed_users': ['11'], 'allowed_chats': ['-12']}))
        self.assertTrue(cfg.permits('11', '30', 'dialog'))
        self.assertFalse(cfg.permits('22', '30', 'dialog'))
        self.assertTrue(cfg.permits('11', '-12', 'chat'))
        self.assertFalse(cfg.permits('11', '-13', 'chat'))
        self.assertFalse(cfg.permits('22', '-12', 'chat'))
        self.assertFalse(cfg.permits(None, '-12', 'chat'))
        self.assertFalse(cfg.permits('11', '-12', 'channel'))
        self.assertFalse(cfg.permits('11', '-12', 'unknown'))
        self.assertFalse(cfg.permits('011', '-12', 'chat'))
        empty = Settings.from_platform(SimpleNamespace(token=None, extra={}))
        self.assertFalse(empty.permits('11', '30', 'dialog'))

    def test_bad_policy_never_becomes_allow_all(self):
        from hermes_max.config import Settings
        invalid = [
            {'allowed_users': '11'}, {'allowed_users': [True]}, {'allowed_chats': [1.0]},
            {'transport': 'auto'}, {'require_mention': 'false'}, {'allow_channels': 'false'},
            {'transport': 'webhook'}, {'transport': 'webhook', 'webhook_secret': 'short'},
        ]
        for extra in invalid:
            with self.subTest(extra=extra):
                with self.assertRaises(ValueError):
                    Settings.from_platform(SimpleNamespace(token=None, extra=extra))

    def test_webhook_secret_accepts_only_documented_ascii_charset(self):
        from agent.secret_scope import set_secret_scope, reset_secret_scope
        from hermes_max.config import Settings
        for secret in ['abcde!', 'тестоваястрока', 'abcd\n', 'with space', 'x' * 257]:
            scope = set_secret_scope({'MAX_WEBHOOK_SECRET': secret})
            try:
                with self.subTest(secret_length=len(secret)):
                    with self.assertRaises(ValueError):
                        Settings.from_platform(SimpleNamespace(token=None, extra={'transport': 'webhook'}))
            finally:
                reset_secret_scope(scope)
        scope = set_secret_scope({'MAX_WEBHOOK_SECRET': 'abcde_123-Z'})
        try:
            cfg = Settings.from_platform(SimpleNamespace(token=None, extra={'transport': 'webhook'}))
            self.assertEqual(cfg.transport, 'webhook')
        finally:
            reset_secret_scope(scope)

    def test_secondary_missing_token_does_not_borrow_ambient_default(self):
        from agent.secret_scope import set_multiplex_context, reset_multiplex_context, set_secret_scope, reset_secret_scope
        from hermes_max.config import Settings
        mode = set_multiplex_context(True)
        try:
            with patch.dict(os.environ, {'MAX_BOT_TOKEN': 'synthetic-default-token'}):
                for scope, expected in [({'MAX_BOT_TOKEN': 'synthetic-A'}, 'synthetic-A'), ({}, ''), ({'MAX_BOT_TOKEN': 'synthetic-B'}, 'synthetic-B'), ({}, '')]:
                    token = set_secret_scope(scope)
                    try:
                        cfg = Settings.from_platform(SimpleNamespace(token=None, extra={}))
                        self.assertEqual(cfg.token, expected)
                        for secret in ['synthetic-default-token', 'synthetic-A', 'synthetic-B']:
                            self.assertNotIn(secret, repr(cfg))
                    finally:
                        reset_secret_scope(token)
                self.assertEqual(os.environ['MAX_BOT_TOKEN'], 'synthetic-default-token')
        finally:
            reset_multiplex_context(mode)


if __name__ == '__main__':
    unittest.main()

"""Offline pairing: fixtures are synthetic; no codes are printed."""
import tempfile
import unittest
from pathlib import Path


class StoreTests(unittest.TestCase):
    def test_claim_is_not_grant_and_confirmation_is_atomic(self):
        from hermes_max.connect_store import ConnectStore, Origin, Candidate
        with tempfile.TemporaryDirectory() as directory:
            store = ConnectStore(Path(directory) / 'connect.sqlite3')
            self.addCleanup(store.close)
            origin = Origin('default', '/fixture', 'telegram', '10', '4', '7', 'default')
            code = store.issue(origin, 'policy-v1')
            request = store.claim(code, Candidate('71', '91', 'dialog'))
            self.assertIsNotNone(request)
            self.assertFalse(store.permits('71', '91', 'dialog'))
            self.assertFalse(store.confirm(request, origin, 'policy-v1'))
            store.notice_started(request)
            store.notice_done(request)
            self.assertTrue(store.confirm(request, origin, 'policy-v1'))
            self.assertTrue(store.permits('71', '91', 'dialog'))
            self.assertFalse(store.permits('71', '92', 'dialog'))
            self.assertFalse(store.confirm(request, origin, 'policy-v1'))

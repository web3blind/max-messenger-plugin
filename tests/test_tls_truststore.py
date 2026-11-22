"""The gateway injects truststore globally before starting platform servers."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


class InjectedTruststore(unittest.TestCase):
    def test_real_tls_rotations_with_gateway_trust_injection(self):
        root = Path(__file__).resolve().parents[1]
        worker = '''
import ssl, truststore, unittest, sys
truststore.inject_into_ssl()
original = ssl.SSLContext
sys.path.insert(0, 'tests')
from test_tls_successive_rotation import Rotation
suite = unittest.defaultTestLoader.discover('tests', pattern='test_webhook_tls.py')
for name in ('test_multiple_rotations_sni_and_ip', 'test_atomic_lineage_swap_multiple_times',
             'test_rotation_with_unchanged_size_and_mtime',
             'test_mismatch_refuses_then_recovers_without_restart'):
    suite.addTest(Rotation(name))
result = unittest.TextTestRunner(verbosity=2).run(suite)
# Exercise activation on an already-created truststore listener, not only new startup.
import test_webhook_tls
production = test_webhook_tls.server_tls_context
def adopted(extra):
    outer = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    outer.minimum_version = ssl.TLSVersion.TLSv1_2
    outer.load_cert_chain(extra['webhook_tls_cert'], extra['webhook_tls_key'])
    fresh = production(extra)
    assert outer._ctx.sni_callback is None
    outer._ctx.sni_callback = fresh.sni_callback
    outer.sni_callback = fresh.sni_callback
    return outer
test_webhook_tls.server_tls_context = adopted
activation = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(test_webhook_tls))
assert ssl.SSLContext is original, 'server construction changed global client trust'
raise SystemExit(not (result.wasSuccessful() and activation.wasSuccessful()))
'''
        result = subprocess.run([sys.executable, '-c', worker], cwd=root,
            env=dict(os.environ), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

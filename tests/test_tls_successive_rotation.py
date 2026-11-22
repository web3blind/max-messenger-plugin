"""Real TLS contracts for repeated rotations, unchanged metadata and error windows."""
import asyncio
import hashlib
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import unittest
from hermes_max.transport_webhook import server_tls_context


class Rotation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for n in ('one', 'two', 'three'):
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt',
                'ec_paramgen_curve:P-256', '-nodes', '-keyout', str(self.root/(n+'.key')),
                '-out', str(self.root/(n+'.pem')), '-days', '1', '-subj', '/CN=localhost',
                '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1'],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Padding is ignored by PEM parsing; equal sizes isolate the metadata blind spot.
        for suffix in ('.pem', '.key'):
            paths = [self.root/(n+suffix) for n in ('one', 'two', 'three')]
            size = max(p.stat().st_size for p in paths) + 8
            for p in paths:
                p.write_bytes(p.read_bytes().ljust(size, b'\n'))
        self.cert, self.key = self.root/'cert.pem', self.root/'key.pem'
        self.install('one')
        self.context = server_tls_context({'webhook_tls_cert': str(self.cert),
                                          'webhook_tls_key': str(self.key)})
        self.server = await asyncio.start_server(self.accept, '127.0.0.1', 0, ssl=self.context)
        self.port = self.server.sockets[0].getsockname()[1]
        self.client = ssl.create_default_context(cadata=''.join(
            (self.root/(n+'.pem')).read_text() for n in ('one', 'two', 'three')))
        self.client.minimum_version = ssl.TLSVersion.TLSv1_2

    async def accept(self, reader, writer):
        writer.close()
        await writer.wait_closed()

    def install(self, n, preserve=False):
        for src, dst in ((self.root/(n+'.pem'), self.cert), (self.root/(n+'.key'), self.key)):
            stamp = dst.stat() if dst.exists() else None
            shutil.copyfile(src, dst)
            if preserve and stamp:
                os.utime(dst, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    async def peer(self, hostname):
        _, w = await asyncio.open_connection('127.0.0.1', self.port,
            ssl=self.client, server_hostname=hostname)
        der = w.get_extra_info('ssl_object').getpeercert(binary_form=True)
        w.close()
        await w.wait_closed()
        return hashlib.sha256(der).hexdigest()

    def fingerprint(self, n):
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(
            (self.root/(n+'.pem')).read_text())).hexdigest()

    async def test_startup_rotation_during_load_is_not_cached(self):
        from unittest.mock import patch
        original = ssl.SSLContext.load_cert_chain
        loads = []
        def load_then_rotate(context, *args, **kwargs):
            original(context, *args, **kwargs)
            loads.append(True)
            if len(loads) == 1:
                self.install('two')
        with patch.object(ssl.SSLContext, 'load_cert_chain', load_then_rotate):
            context = server_tls_context({'webhook_tls_cert': str(self.cert),
                                          'webhook_tls_key': str(self.key)})
        self.assertEqual(len(loads), 2)
        self.server.close()
        await self.server.wait_closed()
        self.server = await asyncio.start_server(self.accept, '127.0.0.1', 0, ssl=context)
        self.port = self.server.sockets[0].getsockname()[1]
        self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint('two'))

    async def test_startup_repeated_changes_are_bounded(self):
        from unittest.mock import patch
        original = ssl.SSLContext.load_cert_chain
        calls = []
        def changing(context, *args, **kwargs):
            original(context, *args, **kwargs)
            calls.append(True)
            self.install('two' if len(calls) % 2 else 'one')
        with patch.object(ssl.SSLContext, 'load_cert_chain', changing):
            with self.assertRaises(OSError):
                server_tls_context({'webhook_tls_cert': str(self.cert),
                                    'webhook_tls_key': str(self.key)})
        self.assertEqual(len(calls), 3)

    async def test_aba_contents_during_load_are_not_cached(self):
        from unittest.mock import patch
        original = ssl.SSLContext.load_cert_chain
        calls = []
        def aba(context, *args, **kwargs):
            calls.append(True)
            if len(calls) == 1:
                self.install('two', preserve=True)
                original(context, *args, **kwargs)
                self.install('one', preserve=True)
            else:
                original(context, *args, **kwargs)
        with patch.object(ssl.SSLContext, 'load_cert_chain', aba):
            context = server_tls_context({'webhook_tls_cert': str(self.cert),
                                          'webhook_tls_key': str(self.key)})
        self.assertEqual(len(calls), 2)
        self.server.close()
        await self.server.wait_closed()
        self.server = await asyncio.start_server(self.accept, '127.0.0.1', 0, ssl=context)
        self.port = self.server.sockets[0].getsockname()[1]
        self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint('one'))

    async def test_directory_target_does_not_leak_descriptors(self):
        self.key.unlink()
        self.key.mkdir()
        descriptors = Path('/proc/self/fd')
        before = len(list(descriptors.iterdir()))
        for _ in range(20):
            with self.assertRaises(OSError):
                server_tls_context({'webhook_tls_cert': str(self.cert),
                                    'webhook_tls_key': str(self.key)})
        self.assertEqual(len(list(descriptors.iterdir())), before)
        self.key.rmdir()
        self.install('two')
        self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint('two'))

    async def test_fifo_is_refused_without_reading(self):
        self.key.unlink()
        os.mkfifo(self.key)
        with self.assertRaises((ConnectionError, ssl.SSLError)):
            await asyncio.wait_for(self.peer('127.0.0.1'), 2)
        self.key.unlink()
        self.install('two')
        self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint('two'))

    async def test_missing_pair_refuses_then_recovers(self):
        saved = self.key.read_bytes()
        self.key.unlink()
        with self.assertRaises((ConnectionError, ssl.SSLError)):
            await self.peer('127.0.0.1')
        self.key.write_bytes(saved)
        self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint('one'))

    async def test_multiple_rotations_sni_and_ip(self):
        for n in ('one', 'two', 'three', 'one'):
            self.install(n)
            for host in ('localhost', '127.0.0.1'):
                self.assertEqual(await self.peer(host), self.fingerprint(n))

    async def test_rotation_with_unchanged_size_and_mtime(self):
        self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint('one'))
        self.install('two', preserve=True)
        self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint('two'))

    async def test_mismatch_refuses_then_recovers_without_restart(self):
        shutil.copyfile(self.root/'two.pem', self.cert)
        with self.assertRaises((ConnectionError, ssl.SSLError)):
            await self.peer('127.0.0.1')
        shutil.copyfile(self.root/'two.key', self.key)
        self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint('two'))

    async def test_atomic_lineage_swap_multiple_times(self):
        for n in ('one', 'two', 'three'):
            d = self.root/n
            d.mkdir(exist_ok=True)
            shutil.copyfile(self.root/(n+'.pem'), d/'cert.pem')
            shutil.copyfile(self.root/(n+'.key'), d/'key.pem')
        self.server.close()
        await self.server.wait_closed()
        current = self.root/'current'
        current.symlink_to(self.root/'one', target_is_directory=True)
        context = server_tls_context({'webhook_tls_cert': str(current/'cert.pem'),
                                      'webhook_tls_key': str(current/'key.pem')})
        self.server = await asyncio.start_server(self.accept, '127.0.0.1', 0, ssl=context)
        self.port = self.server.sockets[0].getsockname()[1]
        for n in ('one', 'two', 'three', 'one'):
            nxt = self.root/'next'
            nxt.symlink_to(self.root/n, target_is_directory=True)
            nxt.replace(current)
            self.assertEqual(await self.peer('127.0.0.1'), self.fingerprint(n))

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        await asyncio.sleep(0)
        self.tmp.cleanup()

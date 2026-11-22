"""The loopback TLS receiver follows renewed cert files without a restart."""
import asyncio
import shutil
import ssl
import subprocess
import tempfile
import unittest
from pathlib import Path
from aiohttp import ClientSession, TCPConnector
from hermes_max.ingress import Queue
from hermes_max.transport_webhook import Webhook, server_tls_context


class TlsReceiver(unittest.IsolatedAsyncioTestCase):
    async def test_real_tls_header_auth_and_certificate_rotation(self):
        openssl = shutil.which('openssl')
        self.assertIsNotNone(openssl, 'TLS acceptance requires openssl on the test host')
        assert openssl is not None
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for n in ('one','two'):
                subprocess.run([openssl,'req','-x509','-newkey','rsa:2048','-nodes',
                    '-keyout',str(root/(n+'.key')),'-out',str(root/(n+'.pem')),
                    '-days','1','-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost,IP:127.0.0.1'],
                    check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            cert, key = root/'current.pem', root/'current.key'
            shutil.copyfile(root/'one.pem',cert);shutil.copyfile(root/'one.key',key)
            trust = root/'trust.pem';trust.write_bytes((root/'one.pem').read_bytes()+(root/'two.pem').read_bytes())
            context = server_tls_context({'webhook_tls_cert':str(cert),'webhook_tls_key':str(key)})
            queue = Queue(root/'queue.db')
            receiver = Webhook(queue,'synthetic-secret')
            try:
                port = await receiver.start(port=0,path='/webhook/max/fixture',ssl_context=context)
                client_context = ssl.create_default_context(cafile=str(trust))
                async def peer():
                    reader,writer = await asyncio.open_connection('127.0.0.1',port,ssl=client_context,server_hostname='localhost')
                    result=writer.get_extra_info('ssl_object').getpeercert(binary_form=True)
                    writer.close();await writer.wait_closed();return result
                original = await peer()
                async with ClientSession(connector=TCPConnector(ssl=client_context)) as session:
                    url=f'https://127.0.0.1:{port}/webhook/max/fixture'
                    async with session.post(url,json={'update_type':'bot_started'}) as r:self.assertEqual(r.status,401)
                    async with session.post(url,json={'update_type':'bot_started'},headers={'X-Max-Bot-Api-Secret':'synthetic-secret'}) as r:self.assertEqual(r.status,200)
                self.assertEqual(queue.counts,{'pending':1})
                shutil.copyfile(root/'two.pem',cert);shutil.copyfile(root/'two.key',key)
                self.assertNotEqual(await peer(),original)
            finally:
                await receiver.stop();queue.close()

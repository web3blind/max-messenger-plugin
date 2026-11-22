import unittest
from types import SimpleNamespace
from unittest.mock import patch
import httpx
from hermes_max.initmax import post_subscription, public_origin, probe_endpoint
from hermes_max.client import Client


class NetworkContracts(unittest.IsolatedAsyncioTestCase):
    async def test_subscription_post_never_retries_even_429(self):
        calls = []
        def response(request):
            calls.append(request)
            return httpx.Response(429, json={'code': 'rate.limit'})
        def client(token, **kwargs):
            return Client(token, transport=httpx.MockTransport(response), **kwargs)
        adapter = SimpleNamespace(client=SimpleNamespace(_token='synthetic-token'), config=SimpleNamespace(extra={}))
        with patch('hermes_max.client.Client', side_effect=client):
            with self.assertRaises(Exception):
                await post_subscription(adapter, {'url': 'https://8.8.8.8/test'})
        self.assertEqual(len(calls), 1)

    async def test_probe_passes_text_sni_to_native_tls_backend(self):
        import asyncio
        import socket
        from unittest.mock import AsyncMock
        client_class=httpx.AsyncClient
        seen=[]
        def response(request):
            seen.append(request)
            self.assertIsInstance(request.extensions['sni_hostname'],str)
            self.assertEqual(request.extensions['sni_hostname'],'example.com')
            self.assertEqual(request.headers['Host'],'example.com')
            self.assertEqual(request.url.host,'8.8.8.8')
            return httpx.Response(401)
        def client(**kwargs):
            return client_class(transport=httpx.MockTransport(response),**kwargs)
        resolved=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('8.8.8.8',443))]
        with patch.object(asyncio.get_running_loop(),'getaddrinfo',AsyncMock(return_value=resolved)), patch('hermes_max.initmax.httpx.AsyncClient',side_effect=client):
            await probe_endpoint('https://example.com/webhook/max/test')
        self.assertEqual(len(seen),1)

    async def test_probe_rejects_private_address_without_http(self):
        with self.assertRaises(Exception):
            await probe_endpoint('https://127.0.0.1/webhook/max/test')

    def test_origin_rejects_credentials_paths_and_non443(self):
        for value in ['http://8.8.8.8', 'https://user@8.8.8.8', 'https://8.8.8.8/path',
                      'https://8.8.8.8:444', 'https://8.8.8.8?x=1', 'https://8.8.8.8#x']:
            with self.subTest(value=value), self.assertRaises(Exception):
                public_origin(value)
        self.assertEqual(public_origin('https://8.8.8.8'), 'https://8.8.8.8')

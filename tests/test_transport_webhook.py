import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from aiohttp import ClientSession
from hermes_max.ingress import Queue
from hermes_max.transport_webhook import Webhook

SECRET = 'synthetic-secret'
HEADER = {'X-Max-Bot-Api-Secret': SECRET}


class NoReadRequest:
    headers = {'X-Max-Bot-Api-Secret': 'wrong'}
    @property
    def content_length(self):
        raise AssertionError('invalid secret touched body metadata')
    @property
    def content(self):
        raise AssertionError('invalid secret touched body')


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'q.db')
        self.queue = Queue(self.path, max_pending=1)
        self.webhook = Webhook(self.queue, SECRET, max_body=256)

    async def asyncTearDown(self):
        await self.webhook.stop()
        self.queue.close()
        self.tmp.cleanup()

    async def test_auth_before_any_body_access_constant_time(self):
        with patch('hermes_max.transport_webhook.hmac.compare_digest', wraps=__import__('hmac').compare_digest) as compare:
            response = await self.webhook.handle(NoReadRequest())
        self.assertEqual(response.status, 401)
        compare.assert_called_once()

    async def test_loopback_real_http_durable_ack_duplicate_overload(self):
        port = await self.webhook.start(host='127.0.0.1', port=0, path='/max')
        url = f'http://127.0.0.1:{port}/max'
        async with ClientSession() as session:
            for _ in range(2):
                async with session.post(url, json={'update_type': 'message_created'}, headers=HEADER) as response:
                    self.assertEqual(response.status, 200)
            async with session.post(url, json={'update_type': 'message_edited'}, headers=HEADER) as response:
                self.assertEqual(response.status, 503)
                self.assertIn('Retry-After', response.headers)
        await self.webhook.stop()
        self.queue.close()
        self.queue = Queue(self.path)
        seen = []
        async def accept(update):
            seen.append(update)
            return True
        await self.queue.deliver(accept)
        self.assertEqual(seen, [{'update_type': 'message_created'}])

    async def test_real_invalid_secret_json_oversize_chunked_and_body(self):
        port = await self.webhook.start(port=0)
        url = f'http://127.0.0.1:{port}/max'
        async def chunks():
            for _ in range(4):
                yield b'x' * 100
        async with ClientSession() as session:
            async with session.post(url, data='not-json', headers={'X-Max-Bot-Api-Secret': 'bad'}) as response:
                self.assertEqual(response.status, 401)
            async with session.post(url, data='not-json', headers=HEADER) as response:
                self.assertEqual(response.status, 400)
            async with session.post(url, data=b'x' * 257, headers=HEADER) as response:
                self.assertEqual(response.status, 413)
            async with session.post(url, data=chunks(), headers=HEADER) as response:
                self.assertEqual(response.status, 413)
        self.assertEqual(self.queue.counts, {})

    async def test_listener_rejects_non_loopback(self):
        for host in ['0.0.0.0', '::', 'example.com', '127.0.0.1.evil']:
            with self.assertRaises(ValueError):
                await self.webhook.start(host=host, port=0)

    async def test_invalid_constructor(self):
        for secret in ['', 'bad', 'x'*257, 'abcde\n']:
            with self.assertRaises(ValueError):
                Webhook(self.queue, secret)
        with self.assertRaises(ValueError):
            Webhook(self.queue, SECRET, max_body=0)

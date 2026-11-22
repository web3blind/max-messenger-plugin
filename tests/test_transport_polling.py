import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from hermes_max.ingress import Queue, QueueFull
from hermes_max.transport_polling import Poller


class PollingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Queue(os.path.join(self.tmp.name, 'q.db'), max_pending=1)
        self.client = type('Client', (), {})()
        self.client.request = AsyncMock(return_value={'updates': [], 'marker': 10})
        self.poller = Poller(self.client, self.queue)

    async def asyncTearDown(self):
        self.queue.close()
        self.tmp.cleanup()

    async def test_commit_cursor_only_after_durable_batch(self):
        await self.poller.poll_once()
        self.client.request.assert_awaited_with('GET', '/updates', params={'limit': 100, 'timeout': 30})
        self.assertEqual(self.queue.marker, 10)
        self.client.request.return_value = {'updates': [{'update_type': 'message_created'}, {'update_type': 'message_edited'}], 'marker': 11}
        with self.assertRaises(QueueFull):
            await self.poller.poll_once()
        self.assertEqual(self.queue.marker, 10)
        self.client.request.assert_awaited_with('GET', '/updates', params={'limit': 100, 'timeout': 30, 'marker': 10})
        self.assertEqual(self.queue.counts, {})

    async def test_marker_zero_included(self):
        self.queue.admit_batch([], 0)
        await self.poller.poll_once()
        self.assertEqual(self.client.request.call_args.kwargs['params']['marker'], 0)

    async def test_invalid_reply_does_not_clear_cursor(self):
        self.queue.admit_batch([], 8)
        for data in [{}, {'updates': []}, {'updates': 'bad', 'marker': 9}]:
            self.client.request.return_value = data
            with self.assertRaises(ValueError):
                await self.poller.poll_once()
            self.assertEqual(self.queue.marker, 8)

    async def test_run_retries_bounded_exponential_then_cancels(self):
        self.client.request.side_effect = RuntimeError('network')
        delays = []
        async def sleep(delay):
            delays.append(delay)
            if len(delays) == 9:
                raise asyncio.CancelledError()
        with patch('hermes_max.transport_polling.asyncio.sleep', sleep):
            with self.assertRaises(asyncio.CancelledError):
                await self.poller.run()
        self.assertEqual(delays[:3], [0.5, 1, 2])
        self.assertLessEqual(max(delays), 30)

    async def test_real_client_query_serialization_and_restart(self):
        import httpx
        from hermes_max.client import Client
        requests = []
        def api(request):
            requests.append(request)
            return httpx.Response(200, json={'updates': [{'update_type': 'message_created', 'timestamp': 1}], 'marker': 42})
        client = Client('synthetic-token', transport=httpx.MockTransport(api), retries=0)
        try:
            await Poller(client, self.queue).poll_once()
            self.queue.close()
            self.queue = Queue(os.path.join(self.tmp.name, 'q.db'))
            await Poller(client, self.queue).poll_once()
        finally:
            await client.close()
        self.assertEqual(requests[0].method, 'GET')
        self.assertEqual(requests[0].url.path, '/updates')
        self.assertNotIn('marker', requests[0].url.params)
        self.assertEqual(requests[1].url.params['marker'], '42')
        self.assertEqual(self.queue.counts, {'pending': 1})

    async def test_cancel_request_propagates_without_retry(self):
        self.client.request.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.poller.run()
        self.assertEqual(self.client.request.await_count, 1)

"""A long poll must not hold outgoing delivery hostage."""
import asyncio
import unittest
import httpx
from hermes_max.client import Client


class PollSendConcurrency(unittest.IsolatedAsyncioTestCase):
    async def test_send_completes_while_long_poll_is_still_pending(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def remote(request):
            if request.url.path == '/updates':
                entered.set()
                await release.wait()
                return httpx.Response(200, json={'updates': [], 'marker': 1})
            return httpx.Response(200, json={'message': {'body': {'mid': 'reply'}}})
        client = Client('synthetic', transport=httpx.MockTransport(remote))
        poll = asyncio.create_task(client.request('GET', '/updates'))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            result = await asyncio.wait_for(client.request('POST', '/messages', json={'text': 'test'}), .5)
            self.assertEqual(result['message']['body']['mid'], 'reply')
            self.assertFalse(poll.done())
        finally:
            release.set()
            await poll
            await client.close()

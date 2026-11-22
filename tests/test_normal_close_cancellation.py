"""Cancelling a typing request during successful response close must free the pool."""
import asyncio
import unittest
from unittest.mock import patch
from hermes_max.client import Client, APIError


class NormalCloseCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_normal_close_twice_then_send_once(self):
        requests = []
        handlers = set()

        async def peer(reader, writer):
            handlers.add(asyncio.current_task())
            try:
                while True:
                    headers = await reader.readuntil(b'\r\n\r\n')
                    length = next((int(row.split(b':', 1)[1]) for row in headers.split(b'\r\n')
                                   if row.lower().startswith(b'content-length:')), 0)
                    requests.append(await reader.readexactly(length))
                    body = b'{"success":true}'
                    writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: '
                                 + str(len(body)).encode() + b'\r\n\r\n' + body)
                    await writer.drain()
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(peer, '127.0.0.1', 0)
        origin = 'http://127.0.0.1:' + str(server.sockets[0].getsockname()[1])
        client = Client('dummy', retries=0, timeout=.2, rate_limit=30)
        caller = None
        triggered = False

        async def observe_response(response):
            original = response.request.extensions['trace']

            async def trace(event, info):
                nonlocal triggered
                if event == 'http11.response_closed.started' and not triggered:
                    triggered = True
                    caller.cancel()
                await original(event, info)
            response.request.extensions['trace'] = trace

        client._http.event_hooks['response'].append(observe_response)
        try:
            with patch('hermes_max.client.API_ORIGIN', origin):
                for _ in range(2):
                    triggered = False
                    caller = asyncio.create_task(client.request('POST', '/chats/1/actions',
                                                                json={'action': 'typing_on'}))
                    with self.assertRaises(asyncio.CancelledError):
                        await caller
                    self.assertTrue(triggered, 'Cancel at actual HTTP11 normal close')
                client._http.event_hooks['response'].remove(observe_response)
                try:
                    response = await client.request('POST', '/messages', json={'text': 'dummy'})
                except APIError as error:
                    self.fail('Normal close cancellation stranded pool: ' + str(error.network_kind))
                self.assertTrue(response['success'])
                self.assertEqual(len(requests), 3, 'Never replay an interrupted POST')
        finally:
            await client.close()
            server.close()
            await server.wait_closed()
            if handlers:
                await asyncio.wait_for(asyncio.gather(*handlers), 2)

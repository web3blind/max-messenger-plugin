"""Caller cancellation must not strand the real HTTP connection pool."""
import asyncio
import unittest
import httpx
from unittest.mock import patch

from hermes_max.client import Client


class ClientCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_request_error_does_not_replace_caller_cancellation(self):
        calls = []

        async def handle(request):
            calls.append(request.method)
            asyncio.get_running_loop().call_soon(task.cancel)
            raise httpx.ConnectError('controlled transport failure', request=request)

        client = Client('dummy', transport=httpx.MockTransport(handle), retries=0)
        task = asyncio.create_task(client.request('POST', '/messages', json={'text': 'dummy'}))
        try:
            with self.assertLogs(Client.__module__, level='WARNING'):
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(calls, ['POST'])
        finally:
            await client.close()

    async def test_cleanup_failure_does_not_replace_caller_cancellation(self):
        reading = asyncio.Event()

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                reading.set()
                await asyncio.Event().wait()
                yield b'{}'

            async def aclose(self):
                raise RuntimeError('controlled cleanup failure')

        client = Client('dummy', transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=Body())))
        task = asyncio.create_task(client.request('POST', '/messages', json={'text': 'dummy'}))
        try:
            await asyncio.wait_for(reading.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            await client.close()

    async def test_caller_waits_for_cleanup_despite_more_cancellations(self):
        reading = asyncio.Event()
        closing = asyncio.Event()
        release = asyncio.Event()
        cleaned = asyncio.Event()
        calls = []

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                reading.set()
                await asyncio.Event().wait()
                yield b'{}'

            async def aclose(self):
                closing.set()
                await release.wait()
                cleaned.set()

        async def handle(request):
            calls.append(request.method)
            return httpx.Response(200, stream=Body())

        client = Client('dummy', transport=httpx.MockTransport(handle))
        task = asyncio.create_task(client.request('POST', '/messages', json={'text': 'dummy'}))
        try:
            await asyncio.wait_for(reading.wait(), 2)
            task.cancel()
            await asyncio.wait_for(closing.wait(), 2)
            for _ in range(3):
                task.cancel()
                await asyncio.sleep(0)
            self.assertFalse(task.done(), 'Caller must join cleanup, not detach it')
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(cleaned.is_set())
            self.assertEqual(calls, ['POST'])
        finally:
            release.set()
            if not task.done():
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await client.close()

    async def test_repeated_cancellation_does_not_block_next_send(self):
        arrived = asyncio.Queue()
        release = asyncio.Event()
        handlers = set()
        requests = []

        async def peer(reader, writer):
            handlers.add(asyncio.current_task())
            try:
                headers = await reader.readuntil(b'\r\n\r\n')
                length = next(int(line.split(b':', 1)[1]) for line in headers.split(b'\r\n')
                              if line.lower().startswith(b'content-length:'))
                requests.append(await reader.readexactly(length))
                if len(requests) <= 2:
                    writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{')
                    await writer.drain()
                    await arrived.put(True)
                    await release.wait()
                else:
                    body = b'{"message":{"body":{"mid":"confirmed"}}}'
                    writer.write(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: '
                                 + str(len(body)).encode() + b'\r\n\r\n' + body)
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(peer, '127.0.0.1', 0)
        origin = 'http://127.0.0.1:' + str(server.sockets[0].getsockname()[1])
        client = Client('dummy', retries=0, timeout=.2, rate_limit=30)
        try:
            with patch('hermes_max.client.API_ORIGIN', origin):
                for i in range(2):
                    task = asyncio.create_task(client.request('POST', '/messages',
                                                             json={'text': str(i)}))
                    await asyncio.wait_for(arrived.get(), 2)
                    task.cancel()
                    asyncio.get_running_loop().call_soon(task.cancel)
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                try:
                    response = await client.request('POST', '/messages', json={'text': 'last'})
                except Exception as error:
                    self.fail('Next send failed after cancelled requests: '
                              + str(getattr(error, 'network_kind', type(error).__name__)))
                self.assertEqual(response['message']['body']['mid'], 'confirmed')
                self.assertEqual(len(requests), 3, 'Cancelled POST must not be replayed')
        finally:
            release.set()
            await client.close()
            server.close()
            await server.wait_closed()
            if handlers:
                await asyncio.wait_for(asyncio.gather(*handlers), 2)

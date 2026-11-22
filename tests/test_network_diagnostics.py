"""Transport failure evidence must survive without leaking HTTP contents."""
import asyncio
import unittest
import httpx
from hermes_max.client import Client, APIError


class NetworkDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_transport_types_phase_and_no_post_replay(self):
        for error_type, kind, event, phase in [
            (httpx.ConnectTimeout, 'connect_timeout', 'connection.connect_tcp.started', 'tcp_connect'),
            (httpx.ReadTimeout, 'read_timeout', 'http11.receive_response_headers.started', 'response_headers'),
            (httpx.WriteTimeout, 'write_timeout', 'http11.send_request_body.started', 'send_body'),
            (httpx.PoolTimeout, 'pool_timeout', None, 'request_start'),
            (httpx.ReadError, 'read_error', 'http11.receive_response_body.started', 'response_body'),
        ]:
            with self.subTest(kind=kind):
                calls=[]
                async def handle(request):
                    calls.append(request)
                    trace=request.extensions.get('trace')
                    if trace and event:
                        await trace(event, {})
                    raise error_type('SENSITIVE-EXCEPTION https://private.test/?token=SENSITIVE-TOKEN',request=request)
                c=Client('SENSITIVE-TOKEN',transport=httpx.MockTransport(handle),retries=2,retry_delay=0)
                try:
                    with self.assertLogs(Client.__module__,level='WARNING') as logs:
                        with self.assertRaises(APIError) as caught:
                            await c.request('POST','/messages',params={'chat_id':12345},json={'text':'SENSITIVE-BODY'})
                    self.assertEqual(len(calls),1)
                    error=caught.exception
                    self.assertEqual((error.status,error.code),(0,'network.failed'))
                    self.assertEqual(error.network_kind,kind)
                    self.assertEqual(error.network_phase,phase)
                    self.assertGreaterEqual(error.request_ms,0)
                    text=' '.join(logs.output)+str(error)
                    self.assertIn('kind='+kind,text)
                    self.assertIn('operation=message_send',text)
                    for forbidden in ['SENSITIVE','private.test','12345','Authorization']:
                        self.assertNotIn(forbidden,text)
                finally:await c.close()

    async def test_get_retries_remain_bounded(self):
        calls=[]
        async def handle(request):
            calls.append(request)
            raise httpx.ConnectError('not logged',request=request)
        c=Client('test',transport=httpx.MockTransport(handle),retries=1,retry_delay=0)
        try:
            with self.assertLogs(Client.__module__,level='WARNING'):
                with self.assertRaises(APIError) as caught:await c.request('GET','/me')
            self.assertEqual(len(calls),2)
            self.assertEqual(caught.exception.network_kind,'connect_error')
        finally:await c.close()

    async def test_cancellation_is_not_reported_as_network_failure_or_retried(self):
        calls=[]
        async def handle(request):
            calls.append(request);raise asyncio.CancelledError()
        c=Client('test',transport=httpx.MockTransport(handle),retries=2,retry_delay=0)
        try:
            with self.assertNoLogs(Client.__module__,level='WARNING'):
                with self.assertRaises(asyncio.CancelledError):await c.request('POST','/messages',json={'text':'x'})
            self.assertEqual(len(calls),1)
        finally:await c.close()

    async def test_real_socket_header_timeout_is_identified(self):
        from unittest.mock import patch
        received=asyncio.Event();release=asyncio.Event();done=asyncio.Event();requests=[]
        async def stall(reader,writer):
            try:
                requests.append(await reader.readuntil(b'\r\n\r\n'))
                received.set();await release.wait()
            finally:
                writer.close();await writer.wait_closed();done.set()
        server=await asyncio.start_server(stall,'127.0.0.1',0)
        c=Client('dummy',retries=0,timeout=.1)
        try:
            address=server.sockets[0].getsockname()
            with patch('hermes_max.client.API_ORIGIN',f'http://127.0.0.1:{address[1]}'):
                with self.assertLogs(Client.__module__,level='WARNING'):
                    with self.assertRaises(APIError) as caught:
                        await c.request('POST','/messages',json={'text':'dummy'})
            self.assertTrue(received.is_set());self.assertEqual(len(requests),1)
            self.assertEqual(caught.exception.network_kind,'read_timeout')
            self.assertEqual(caught.exception.network_phase,'response_headers')
        finally:
            release.set();await c.close();server.close();await server.wait_closed()
            if received.is_set():await asyncio.wait_for(done.wait(),1)

    async def test_unknown_trace_event_is_never_logged(self):
        async def handle(request):
            trace=request.extensions.get('trace')
            if trace:await trace('SENSITIVE-TRACE.started',{'exception':RuntimeError('SENSITIVE-CONTEXT')})
            raise httpx.RemoteProtocolError('SENSITIVE-EXCEPTION',request=request)
        c=Client('test',transport=httpx.MockTransport(handle),retries=0)
        try:
            with self.assertLogs(Client.__module__,level='WARNING') as logs:
                with self.assertRaises(APIError) as caught:await c.request('POST','/chats/123/actions',json={'action':'typing_on'})
            self.assertEqual(caught.exception.network_phase,'request_start')
            self.assertNotIn('SENSITIVE',' '.join(logs.output))
        finally:await c.close()

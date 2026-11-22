import asyncio
import unittest
import httpx
from hermes_max.client import Client, APIError


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_serialized_authorized_requests_and_origin_guard(self):
        active = 0
        peak = 0
        seen = []
        async def handler(request):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            seen.append(request)
            await asyncio.sleep(0.001)
            active -= 1
            return httpx.Response(200, json={'ok': True})
        client = Client('secret', transport=httpx.MockTransport(handler), rate_limit=1000)
        try:
            result = await asyncio.gather(*(client.request('GET', '/me') for _ in range(3)))
            self.assertEqual(result, [{'ok': True}] * 3)
            self.assertEqual(peak, 1)
            self.assertTrue(all(r.headers['Authorization'] == 'secret' for r in seen))
            for path in ('https://evil.test/me', '//evil.test/me', '/\\evil', '/me?access_token=secret'):
                with self.assertRaises(ValueError):
                    await client.request('GET', path)
            self.assertEqual(len(seen), 3)
        finally:
            await client.close()

    async def test_bounded_retries_no_unsafe_replay_and_redaction(self):
        calls = []
        async def handler(request):
            calls.append(request)
            return httpx.Response(429 if len(calls) == 1 else 200, headers={'Retry-After':'0'}, json={'ok':True})
        client = Client('secret', transport=httpx.MockTransport(handler), rate_limit=1000)
        self.assertEqual(await client.request('GET', '/me'), {'ok':True})
        self.assertEqual(len(calls), 2)
        await client.close()
        calls.clear()
        async def failure(request):
            calls.append(request)
            return httpx.Response(503, json={'message':'secret https://signed.test/?token=secret'})
        client = Client('secret', transport=httpx.MockTransport(failure), rate_limit=1000, retry_delay=0)
        try:
            with self.assertRaises(APIError) as caught:
                await client.request('POST', '/messages', json={'text':'x'})
            self.assertEqual(len(calls), 1)
            self.assertNotIn('secret', str(caught.exception))
            with self.assertRaises(APIError):
                await client.request('GET', '/me')
            self.assertEqual(len(calls), 4)
        finally:
            await client.close()

    async def test_pending_attachment_backoff_retry_after_and_network_read_only(self):
        from unittest.mock import AsyncMock, patch
        calls = []
        async def pending(request):
            calls.append(request)
            return httpx.Response(400, json={'code':'attachment.not.ready'}) if len(calls) < 3 else httpx.Response(200, json={'message':{'body':{'mid':'one'}}})
        client = Client('secret', transport=httpx.MockTransport(pending), retry_delay=0.25)
        with patch('hermes_max.client.asyncio.sleep', new_callable=AsyncMock) as sleep:
            result = await client.request('POST', '/messages', json={'attachments':[{'type':'video','payload':{'token':'v'}}]})
            self.assertEqual(result['message']['body']['mid'], 'one')
            delays = [c.args[0] for c in sleep.call_args_list]
            self.assertIn(0.25, delays); self.assertIn(0.5, delays)
        await client.close()
        calls.clear()
        async def network(request):
            calls.append(request)
            raise httpx.ConnectError('secret signed URL', request=request)
        client = Client('secret', transport=httpx.MockTransport(network), retry_delay=0, rate_limit=1000)
        for method, expected in [('POST',1), ('GET',4)]:
            with self.assertRaises(APIError) as caught: await client.request(method, '/messages')
            self.assertEqual(len(calls), expected)
            self.assertNotIn('secret', str(caught.exception))
        await client.close()

    async def test_retry_after_date_is_bounded_and_honored(self):
        from unittest.mock import AsyncMock, patch
        calls = []
        async def limited(request):
            calls.append(request)
            return httpx.Response(429, headers={'Retry-After':'Wed, 21 Oct 2099 07:28:00 GMT'}, json={}) if len(calls) == 1 else httpx.Response(200, json={})
        client = Client('secret', transport=httpx.MockTransport(limited), retry_delay=0)
        with patch('hermes_max.client.asyncio.sleep', new_callable=AsyncMock) as sleep:
            await client.request('GET', '/me')
            self.assertIn(30, [c.args[0] for c in sleep.call_args_list])
        await client.close()

    async def test_configured_rate_cannot_exceed_documented_30_rps(self):
        import time
        arrivals = []
        async def handler(request):
            arrivals.append(time.monotonic())
            return httpx.Response(200, json={})
        client = Client('secret', transport=httpx.MockTransport(handler), rate_limit=1000)
        try:
            await asyncio.gather(*(client.request('GET','/me') for _ in range(3)))
            self.assertTrue(all(b-a >= 0.03 for a,b in zip(arrivals, arrivals[1:])))
        finally:
            await client.close()

    async def test_redirect_and_oversized_or_invalid_response_rejected(self):
        for response in (httpx.Response(307, headers={'Location':'https://evil.test/'}),
                         httpx.Response(200, content=b'[]'),
                         httpx.Response(200, content=b'x'*101)):
            client = Client('secret', transport=httpx.MockTransport(lambda r: response), max_response_bytes=100)
            try:
                with self.assertRaises(APIError):
                    await client.request('GET', '/me')
            finally:
                await client.close()

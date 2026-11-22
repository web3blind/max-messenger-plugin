import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
import httpx
from hermes_max.client import Client
from hermes_max.media import Media, MediaError
from hermes_max.media_security import MediaBudget, MediaSecurityError


async def public(host, port): return ['93.184.216.34']
MP4 = b'\x00\x00\x00\x18ftypisom' + b'x'*20


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.api_calls = []
        async def api(request):
            self.api_calls.append(request)
            return httpx.Response(200, json={'urls': {'mp4_1080':'https://files.test/high','mp4_480':'https://files.test/video','hls':'https://files.test/hls'}})
        self.client = Client('secret', transport=httpx.MockTransport(api), rate_limit=1000)
    async def asyncTearDown(self):
        await self.client.close()
        self.temp.cleanup()

    async def test_video_details_mp4_stream_private_cache_and_no_authorization(self):
        requests = []
        async def external(request):
            requests.append(request)
            return httpx.Response(200, headers={'Content-Type':'video/mp4'}, content=MP4)
        media = Media(self.client, self.root/'cache', transport=httpx.MockTransport(external), resolver=public)
        path, mime = await media.download_attachment({'type':'video','payload':{'token':'t/one'}}, MediaBudget())
        self.assertEqual(Path(path).read_bytes(), MP4)
        self.assertEqual(mime, 'video/mp4')
        self.assertEqual(requests[0].url.path, '/video')
        self.assertNotIn('Authorization', requests[0].headers)
        self.assertEqual(self.api_calls[0].url.raw_path, b'/videos/t%2Fone')
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.root/'cache').st_mode & 0o777, 0o700)

    async def test_reject_redirect_html_unknown_round_and_clean_partial(self):
        for response in (httpx.Response(307, headers={'Location':'https://else.test/x'}),
                         httpx.Response(200, headers={'Content-Type':'text/html'}, content=b'<html>'),
                         httpx.Response(200, headers={'Content-Type':'video/mp4'}, content=MP4*10)):
            media = Media(self.client, self.root/'cache', transport=httpx.MockTransport(lambda r: response), resolver=public)
            budget = MediaBudget(max_file_bytes=100)
            with self.assertRaises((MediaError, MediaSecurityError)):
                await media.download_attachment({'type':'video','payload':{'token':'t'}}, budget)
            self.assertEqual(list((self.root/'cache').iterdir()), [])
        media = Media(self.client, self.root/'cache', resolver=public)
        with self.assertRaisesRegex(MediaError, 'unsupported'):
            await media.download_attachment({'type':'video_note','payload':{}}, MediaBudget())

    async def test_injected_stream_keeps_file_writes_bounded(self):
        sizes = []
        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(5): yield b'x'*40000
        def external(request):
            return httpx.Response(200, headers={'Content-Type':'application/octet-stream'}, stream=Stream())
        media = Media(self.client, self.root/'cache', transport=httpx.MockTransport(external), resolver=public)
        original = os.write
        def write(fd, data):
            sizes.append(len(data)); return original(fd, data)
        from unittest.mock import patch
        with patch('hermes_max.media.os.write', write):
            path, _ = await media.download_attachment({'type':'file','payload':{'url':'https://files.test/f'}}, MediaBudget())
        self.assertEqual(Path(path).stat().st_size, 200000)
        self.assertTrue(sizes and max(sizes) <= 65536)

    async def test_video_unavailable_hls_and_token_url_are_explicit(self):
        await self.client.close()
        for urls in (None, {'hls':'https://files.test/hls'}):
            self.client = Client('secret', transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'urls':urls})))
            media = Media(self.client, self.root/'cache', resolver=public)
            with self.assertRaises(MediaError): await media.download_attachment({'type':'video','payload':{'token':'t'}}, MediaBudget())
            await self.client.close()
        self.client = Client('secret', transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
        media = Media(self.client, self.root/'cache', resolver=public)
        with self.assertRaises(MediaSecurityError) as caught:
            await media.download_attachment({'type':'file','payload':{'url':'https://files.test/f?key=%73ecret'}}, MediaBudget())
        self.assertNotIn('secret', str(caught.exception))

    async def test_documented_numeric_ack_for_audio_video_and_exact_cdn_defaults(self):
        path = self.root/'sample.mp4'; path.write_bytes(MP4)
        async def api(request):
            return httpx.Response(200, json={'url':'https://omub.okcdn.ru/upload.do?sig=opaque','token':'endpoint-token'})
        await self.client.close()
        self.client = Client('secret', transport=httpx.MockTransport(api), rate_limit=1000)
        media = Media(self.client, self.root/'cache', resolver=public, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b'1')))
        self.assertEqual(await media.upload(path, 'video'), {'type':'video','payload':{'token':'endpoint-token'}})
        for host in ('iu.oneme.ru','fu.oneme.ru','omu.okcdn.ru','omub.okcdn.ru'):
            self.assertIn(host, media.upload_hosts)
        self.assertNotIn('evil.okcdn.ru', media.upload_hosts)

    async def test_streamed_upload_uses_one_file_and_no_cdn_credentials(self):
        path = self.root/'document.pdf'; path.write_bytes(b'%PDF-'+b'x'*150000)
        seen = []
        async def api(request):
            self.api_calls.append(request)
            return httpx.Response(200, json={'url':'https://upload.test/signed?key=opaque'})
        await self.client.close()
        self.client = Client('secret', transport=httpx.MockTransport(api), rate_limit=1000)
        async def external(request):
            data = await request.aread()
            seen.append((request, data))
            return httpx.Response(200, json={'token':'uploaded'})
        media = Media(self.client, self.root/'cache', transport=httpx.MockTransport(external), resolver=public, upload_hosts={'upload.test'})
        attachment = await media.upload(path, 'file')
        self.assertEqual(attachment, {'type':'file','payload':{'token':'uploaded'}})
        self.assertEqual(self.api_calls[0].url.params['type'], 'file')
        self.assertNotIn('Authorization', seen[0][0].headers)
        self.assertEqual(seen[0][1].count(b'name="data"'), 1)
        self.assertIn(path.read_bytes(), seen[0][1])
        self.assertEqual(len(seen[0][1]), int(seen[0][0].headers['Content-Length']))

    async def test_upload_policy_symlinks_limits_and_redirect_fail_closed(self):
        path = self.root/'sample.mp4'; path.write_bytes(MP4)
        link = self.root/'link.mp4'; link.symlink_to(path)
        async def api(request):
            return httpx.Response(200, json={'url':'https://upload.test/x', 'token':'endpoint-token'})
        await self.client.close()
        self.client = Client('secret', transport=httpx.MockTransport(api), rate_limit=1000)
        seen = []
        async def external(request):
            seen.append(request)
            return httpx.Response(308, headers={'Location':'https://evil.test/'})
        media = Media(self.client, self.root/'cache', transport=httpx.MockTransport(external), resolver=public, upload_hosts={'upload.test'})
        with self.assertRaises(MediaError): await media.upload(link, 'video')
        with self.assertRaises(MediaError): await media.upload(path, 'photo')
        with self.assertRaises(MediaError): await media.upload(path, 'video')
        self.assertEqual(len(seen), 1)
        denied = Media(self.client, self.root/'cache', transport=httpx.MockTransport(external), resolver=public)
        with self.assertRaises(MediaSecurityError): await denied.upload(path, 'video')
        limited = Media(self.client, self.root/'cache', max_upload_bytes=4)
        with self.assertRaises(MediaError): await limited.upload(path, 'file')

    async def test_shared_total_budget_all_download_types(self):
        async def external(request):
            return httpx.Response(200, headers={'Content-Type':'application/pdf'}, content=b'%PDF-1234')
        media = Media(self.client, self.root/'cache', transport=httpx.MockTransport(external), resolver=public)
        budget = MediaBudget(max_bytes=12, max_file_bytes=20)
        attachment = {'type':'file','payload':{'url':'https://files.test/file'},'filename':'../../oops.pdf'}
        path, mime = await media.download_attachment(attachment, budget)
        self.assertEqual(mime, 'application/pdf')
        self.assertEqual(Path(path).parent, self.root/'cache')
        with self.assertRaises(MediaSecurityError): await media.download_attachment(attachment, budget)
        self.assertEqual(len(list((self.root/'cache').iterdir())), 1)

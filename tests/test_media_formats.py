import asyncio
import base64
import io
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import wave
import httpx
from hermes_max.client import Client
from hermes_max.media import Media, MediaError, validate_attachments
from hermes_max.media_security import MediaBudget, MediaSecurityError


async def public(host, port): return ['93.184.216.34']
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/lN8AAAAASUVORK5CYII=')


class FormatsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)
        self.uploads = []
        async def api(request):
            kind = request.url.params['type']
            return httpx.Response(200, json={'url':'https://upload.test/'+kind, 'token':'endpoint-token'})
        self.client = Client('secret', transport=httpx.MockTransport(api), rate_limit=1000)
        async def external(request):
            self.uploads.append((request.url.path, await request.aread()))
            return httpx.Response(200, json={'photos':{'1':{'token':'photo-token'}}} if request.url.path == '/image' else {})
        self.media = Media(self.client, self.root/'cache', transport=httpx.MockTransport(external), resolver=public, upload_hosts={'upload.test'})
    async def asyncTearDown(self):
        await self.client.close(); self.temp.cleanup()

    async def test_downloaded_audio_keeps_safe_format_suffix_for_native_stt(self):
        samples=[('audio/ogg',b'OggS'+b'\x00'*40,'.ogg'),
                 ('audio/mp4',b'\x00\x00\x00\x20ftypM4A '+b'\x00'*32,'.m4a'),
                 ('audio/wav',b'RIFF\x00\x00\x00\x00WAVE'+b'\x00'*32,'.wav')]
        for mime,data,suffix in samples:
            with self.subTest(mime=mime):
                media=Media(self.client,self.root/'cache',resolver=public,transport=httpx.MockTransport(
                    lambda r:httpx.Response(200,headers={'Content-Type':mime},content=data)))
                path,detected=await media.download_attachment({'type':'audio','payload':{'url':'https://files.test/no-extension?name=../../evil.exe'}},MediaBudget())
                self.assertEqual(Path(path).suffix,suffix)
                self.assertEqual(Path(path).read_bytes(),data)
                self.assertEqual(detected,mime)
                self.assertEqual(Path(path).parent,self.root/'cache')

    @unittest.skipUnless(shutil.which('ffprobe'), 'ffprobe not available')
    async def test_actual_png_and_wave_metadata_and_tokens(self):
        image = self.root/'image.png'; image.write_bytes(PNG)
        self.assertEqual(await self.media.upload(image, 'image'), {'type':'image','payload':{'photos':{'1':{'token':'photo-token'}}}})
        audio = self.root/'audio.wav'
        with wave.open(str(audio), 'wb') as stream:
            stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(8000); stream.writeframes(b'\x00'*16000)
        self.assertEqual(await self.media.upload(audio, 'audio'), {'type':'audio','payload':{'token':'endpoint-token'}})
        self.assertEqual([x[0] for x in self.uploads], ['/image', '/audio'])

    async def test_xml_upload_success_is_narrow_and_requires_endpoint_token(self):
        audio = self.root/'audio.wav'
        with wave.open(str(audio), 'wb') as stream:
            stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(8000); stream.writeframes(b'\x00'*16000)
        for body, accepted in [(b'<retval>1</retval>\n', True), (b'<retval>0</retval>', False), (b'<html>ok</html>', False)]:
            with self.subTest(body=body):
                media = Media(self.client, self.root/'cache', transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)), resolver=public, upload_hosts={'upload.test'})
                if accepted:
                    self.assertEqual(await media.upload(audio, 'audio'), {'type':'audio','payload':{'token':'endpoint-token'}})
                else:
                    with self.assertRaises(MediaError): await media.upload(audio, 'audio')

    async def test_unsupported_media_metadata_is_explicit_not_silent_fallback(self):
        image = self.root/'image.png'; image.write_bytes(b'not image')
        with self.assertRaises(MediaError): await self.media.upload(image, 'image')
        self.assertEqual(self.uploads, [])

    async def test_cancel_download_removes_partial_and_consumes_shared_budget(self):
        entered = asyncio.Event()
        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'x'*65536
                entered.set()
                await asyncio.Event().wait()
        media = Media(self.client, self.root/'cache', resolver=public, transport=httpx.MockTransport(lambda r: httpx.Response(200, headers={'Content-Type':'application/octet-stream'}, stream=Stream())))
        budget = MediaBudget()
        task = asyncio.create_task(media.download_attachment({'type':'file','payload':{'url':'https://files.test/f'}}, budget))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertEqual(list((self.root/'cache').iterdir()), [])
        self.assertEqual(budget.used_bytes, 65536)

    async def test_metadata_subprocess_output_is_capped_before_collection(self):
        from unittest.mock import AsyncMock
        class Process:
            def __init__(self):
                self.stdout = asyncio.StreamReader(); self.stdout.feed_data(b' '*70000); self.stdout.feed_eof()
                self.returncode = None
                self.communicate = AsyncMock(return_value=(b' '*70000, None))
                self.wait = AsyncMock(side_effect=self.finish)
            def finish(self):
                if self.returncode is None: self.returncode = 0
            def kill(self): self.returncode = -9
        process = Process()
        image = self.root/'probe.png'; image.write_bytes(PNG)
        with patch('hermes_max.media.shutil.which', return_value='/usr/bin/ffprobe'), patch('hermes_max.media.asyncio.create_subprocess_exec', new=AsyncMock(return_value=process)):
            with self.assertRaises(MediaError): await self.media.upload(image, 'image')
        self.assertEqual(process.communicate.await_count, 0)
        self.assertEqual(process.returncode, -9)

    async def test_real_aiohttp_boundary_uses_pin_sni_separate_tls_and_no_redirects(self):
        from types import SimpleNamespace
        from hermes_max.media_security import PinnedResolver
        import ssl
        captured = {}
        class Content:
            async def iter_chunked(self, size):
                self.size = size
                yield PNG
        class Response:
            status = 200
            headers = {'Content-Type':'image/png'}
            content = Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Session:
            def __init__(self, **kwargs): captured['session'] = kwargs
            async def __aenter__(self): return self
            async def __aexit__(self, *args): await captured['session']['connector'].close()
            def request(self, *args, **kwargs):
                captured['args'], captured['request'] = args, kwargs
                return Response()
        media = Media(self.client, self.root/'cache', resolver=public)
        with patch('hermes_max.media.aiohttp.ClientSession', Session):
            path, mime = await media.download_attachment({'type':'image','payload':{'url':'https://files.test/image'}}, MediaBudget())
        connector = captured['session']['connector']
        self.assertIsInstance(connector._resolver, PinnedResolver)
        self.assertEqual(connector._resolver.destination.addresses, ('93.184.216.34',))
        self.assertEqual(connector._resolver.destination.host, 'files.test')
        self.assertFalse(captured['session']['trust_env'])
        self.assertFalse(captured['session']['auto_decompress'])
        self.assertEqual(connector._ssl.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(connector._ssl.check_hostname)
        self.assertFalse(captured['request']['allow_redirects'])
        self.assertIsNone(captured['request']['headers'])
        self.assertEqual(captured['args'], ('GET','https://files.test/image'))
        self.assertEqual(Path(path).read_bytes(), PNG)

    async def test_audio_requires_real_signature_and_private_cache_rejects_symlink(self):
        media = Media(self.client, self.root/'cache', resolver=public, transport=httpx.MockTransport(lambda r: httpx.Response(200, headers={'Content-Type':'audio/ogg'}, content=b'not an audio file')))
        with self.assertRaises(MediaError):
            await media.download_attachment({'type':'audio','payload':{'url':'https://files.test/audio'}}, MediaBudget())
        link = self.root/'cache-link'; link.symlink_to(self.root/'cache', target_is_directory=True)
        with self.assertRaises(MediaSecurityError): Media(self.client, link)

    async def test_disk_full_deadline_and_mime_signature(self):
        media = Media(self.client, self.root/'cache', resolver=public, transport=httpx.MockTransport(lambda r: httpx.Response(200, headers={'Content-Type':'image/png'}, content=PNG)))
        attachment = {'type':'image','payload':{'url':'https://files.test/image'}}
        with patch('hermes_max.media.shutil.disk_usage', return_value=shutil._ntuple_diskusage(1,1,0)):
            with self.assertRaisesRegex(MediaError, 'space'): await media.download_attachment(attachment, MediaBudget())
        budget = MediaBudget(timeout=0.001)
        await asyncio.sleep(0.005)
        with self.assertRaises(MediaSecurityError): await media.download_attachment(attachment, budget)
        path, mime = await media.download_attachment(attachment, MediaBudget())
        self.assertEqual(Path(path).read_bytes(), PNG); self.assertEqual(mime, 'image/png')

    def test_outbound_combinations_are_validated_without_dropping_items(self):
        validate_attachments([{'type':'video'}]*12)
        validate_attachments([{'type':'file'}, {'type':'inline_keyboard'}])
        for attachments in ([{'type':'video'}]*13, [{'type':'image'}]*13, [{'type':'video'}]*6 + [{'type':'image'}]*6 + [{'type':'inline_keyboard'}], [{'type':'file'},{'type':'image'}], [{'type':'file'}]*2, [{'type':'video_note'}]):
            with self.assertRaises(MediaError): validate_attachments(attachments)

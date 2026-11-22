"""GIF validation must support seekable approved file descriptors."""
import base64
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from hermes_max.media import Media, MediaError

SMALL_GIF = base64.b64decode('R0lGODlhAgACAIEAAP8AAAAAAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQACgAAACwAAAAAAgACAAAIBgABCAQQEAAh+QQBCgABACwAAAAAAgACAIEAAP8AAAAAAAAAAAAIBgABCAQQEAA7')

@unittest.skipUnless(shutil.which('ffprobe'), 'ffprobe required')
class GifValidation(unittest.IsolatedAsyncioTestCase):
    async def check(self, data, *, rejects=False):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'asset.gif';p.write_bytes(data)
            media=Media(None,root/'cache');fd=os.open(p,os.O_RDONLY)
            try:
                if rejects:
                    with self.assertRaises(MediaError):await media._validate_upload(fd,'image','.gif')
                else:
                    await media._validate_upload(fd,'image','.gif')
                    self.assertEqual(os.lseek(fd,0,os.SEEK_CUR),0)
            finally:os.close(fd)

    async def test_animated_gif_beyond_pipe_probe_buffer(self):
        # A legal large GIF comment forces the demuxer to seek back to its header.
        comment=b'\x21\xfe'+(b'\xff'+b'A'*255)*300+b'\x00'
        await self.check(SMALL_GIF[:25]+comment+SMALL_GIF[25:])

    async def test_small_animated_gif_remains_valid(self):
        await self.check(SMALL_GIF)

    async def test_gif_suffix_cannot_admit_a_playlist(self):
        await self.check(b'#EXTM3U\nhttps://example.invalid/secret\n',rejects=True)

    async def test_upload_requests_uncompressed_json(self):
        from contextlib import asynccontextmanager
        from unittest.mock import patch
        import json
        test=self
        class Client:
            async def request(self,*args,**kwargs):
                return {'url':'https://iu.oneme.ru/offline-fixture'}
        class Response:
            status=200
            async def chunks(self):
                yield json.dumps({'token':'OFFLINE_FIXTURE_TOKEN'}).encode()
        @asynccontextmanager
        async def opened(self,url,method,*,headers,body,upload):
            test.assertEqual(headers['Accept-Encoding'],'identity')
            test.assertTrue(upload)
            async for chunk in body:
                test.assertIsInstance(chunk,bytes)
            yield Response()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'asset.gif';p.write_bytes(SMALL_GIF)
            media=Media(Client(),root/'cache')
            with patch.object(Media,'_open',opened):
                result=await media.upload(p,'image')
            self.assertEqual(result,{'type':'image','payload':{'token':'OFFLINE_FIXTURE_TOKEN'}})

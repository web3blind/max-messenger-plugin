import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from gateway.config import PlatformConfig

class NativeStandaloneMedia(unittest.IsolatedAsyncioTestCase):
    async def test_core_media_caption_voice_and_multipart(self):
        from hermes_max.plugin import register
        from gateway.platform_registry import PlatformEntry, platform_registry
        from hermes_constants import hermes_home_key
        from hermes_cli.plugins import discover_plugins
        # Complete the same lazy discovery core send invokes before installing this test's
        # scoped HTTP boundary; otherwise discovery can replace the fixture mid-send.
        discover_plugins()
        class Context:
            def register_cli_command(self, *args, **kwargs):
                pass  # This fixture exercises standalone delivery, not the read-only CLI.
            def register_command(self, *args, **kwargs):
                pass  # This test exercises standalone media, not command dispatch.
            def on_unload(self, *args, **kwargs):
                pass  # Native lifecycle is covered by PluginManager integration tests.
            def register_hook(self, *args, **kwargs):
                pass
            def register_platform(self,name,label,factory,check,**kwargs):
                # Match PluginContext's profile-local registration, not a shadowed global entry.
                platform_registry.register(PlatformEntry(name,label,factory,check,**kwargs), scope=hermes_home_key())
        register(Context())
        from tools.send_message_tool import _send_plugin_standalone
        from hermes_max.client import Client
        requests=[];uploads=[]
        def handler(request):
            requests.append(request)
            return httpx.Response(200,json={'message':{'body':{'mid':'mid-'+str(len(requests))}}})
        def client(token,**kwargs):return Client(token,transport=httpx.MockTransport(handler))
        async def upload(_,path,kind):
            uploads.append((Path(path).name,kind));return {'type':kind,'payload':{'token':'fixture-upload'}}
        with tempfile.TemporaryDirectory() as tmp,patch('hermes_max.standalone.Client',side_effect=client),patch('hermes_max.media.Media.upload',upload):
            for name in ['image.png','doc.txt','voice.ogg','second.png']:Path(tmp,name).write_bytes(b'fixture')
            config=PlatformConfig(token='fixture',extra={'allowed_users':['7']})
            async def send(text,files,force=False):
                return await _send_plugin_standalone('max',config,'user:7',text,[text],[(str(Path(tmp,p)),v) for p,v in files],thread_id=None,max_len=4000,force_document=force)
            self.assertTrue((await send('caption',[('image.png',False)]))['success'])
            self.assertEqual(json.loads(requests[-1].content)['text'],'caption')
            self.assertTrue((await send('',[('doc.txt',False)]))['success'])
            self.assertTrue((await send('',[('voice.ogg',True)]))['success'])
            self.assertEqual(uploads[-1][1],'audio')
            self.assertTrue((await send('two',[('image.png',False),('second.png',False)]))['success'])
            self.assertEqual(len(json.loads(requests[-1].content)['attachments']),2)
            self.assertTrue((await send('forced',[('image.png',False)],True))['success'])
            self.assertEqual(uploads[-1][1],'file')
            from tools.send_message_tool import _send_to_platform
            from gateway.config import Platform
            anchor='[Long title]('+'https://example.org/'+'a'*4100+')'
            result=await _send_to_platform(Platform('max'),config,'user:7',anchor)
            self.assertIn('error',result)  # indivisible over-limit anchor is refused, never silently corrupted
            self.assertTrue(platform_registry.get('max').standalone_send.all_sends)
            self.assertEqual(platform_registry.get('max').max_message_length,0)
    async def test_bad_media_is_structured_error(self):
        from hermes_max.standalone import send_standalone
        result=await send_standalone(PlatformConfig(token='fixture'),'user:7','',media_files=[(object(),False)])
        self.assertIn('error',result)

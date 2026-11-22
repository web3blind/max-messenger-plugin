import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from gateway.platform_registry import platform_registry
from gateway.config import PlatformConfig

class PluginTests(unittest.TestCase):
    def test_real_discovery_in_isolated_home(self):
        import os
        from hermes_cli.plugins import PluginManager
        dest=Path(os.environ['HERMES_HOME'])/'plugins'/'max-platform'
        shutil.copytree(Path(__file__).resolve().parents[1],dest,ignore=shutil.ignore_patterns('dist','__pycache__'))
        (Path(os.environ['HERMES_HOME'])/'config.yaml').write_text('plugins:\n  enabled: [max-platform]\n  isolation: in_process\n')
        manager=PluginManager()
        with patch('socket.socket.connect',side_effect=AssertionError('registration network forbidden')):
            manager.discover_and_load()
            entry=platform_registry.get('max')
        self.assertIsNotNone(entry)
        self.assertTrue(entry.check_fn())
        adapter=entry.adapter_factory(PlatformConfig(extra={'allowed_users':['7']}))
        self.assertEqual(adapter.platform.value,'max')
        self.assertFalse(adapter.is_connected)
        self.assertTrue(entry.validate_target_ref_fn('chat:-9'))
        self.assertEqual(entry.parse_target_ref_fn('chat:-9#project='+'a'*32),('chat:-9','max-project-'+'a'*32))
        self.assertIsNot(entry.validate_target_ref_fn('9'),True)
        self.assertFalse(entry.trusted_inbound)
        self.assertIsNotNone(entry.standalone_sender_fn)

class StandaloneTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_protocol_serialization(self):
        import httpx
        from hermes_max.standalone import send_standalone
        requests=[]
        def handler(request):
            requests.append(request)
            return httpx.Response(200,json={'message':{'body':{'mid':'m'}}})
        result=await send_standalone(PlatformConfig(token='fixture'), 'user:7','[Link](https://example.org)',transport=httpx.MockTransport(handler))
        self.assertTrue(result['success']);self.assertEqual(result['message_id'],'m')
        self.assertEqual(requests[0].url.params['user_id'],'7')
        self.assertEqual(requests[0].headers['Authorization'],'fixture')
        self.assertIn(b'<a href=',requests[0].content)

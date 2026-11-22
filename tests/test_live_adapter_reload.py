"""Native hot reload keeps the live adapter but must preserve typed linking."""
import unittest
import test_connectmax_native as fixture


class LiveAdapterReload(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativeFlow.asyncSetUp
    dispatch = fixture.NativeFlow.dispatch
    claim_update = fixture.NativeFlow.claim_update

    async def test_media_facade_refresh_keeps_live_client_cache_and_limits(self):
        import importlib
        from hermes_cli.plugins import discover_plugins
        from gateway.platform_registry import platform_registry
        old_module=importlib.import_module(type(self.max).__module__.rsplit('.',1)[0]+'.media')
        self.max.client=object()
        old=old_module.Media(self.max.client,self.max.state_dir/'media',max_upload_bytes=12345,timeout=17)
        self.max.media=old
        discover_plugins(force=True)
        owner=platform_registry.get('max').adapter_factory.__self__
        fresh_module=importlib.import_module(type(owner).__module__.rsplit('.',1)[0]+'.media')
        fresh_module.refresh_live_media(self.max)
        self.assertIs(type(self.max.media),fresh_module.Media)
        self.assertIs(self.max.media.client,old.client)
        self.assertEqual(self.max.media.cache_dir,old.cache_dir)
        self.assertEqual((self.max.media.max_upload_bytes,self.max.media.timeout),(12345,17))
        fresh=self.max.media
        fresh_module.refresh_live_media(self.max)
        self.assertIs(self.max.media,fresh)

    async def test_reload_rebinds_only_max_handshake_and_preserves_grants(self):
        from hermes_cli.plugins import get_plugin_manager
        from gateway.platform_registry import platform_registry
        adapter = self.max
        await self.dispatch('/connectmax')
        original_code = self.sent[-1][1].split('Код: ',1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(original_code))
        original_request = self.sent[-1][1].split('/connectmax confirm ',1)[1].split()[0].strip('`')
        await self.dispatch('/connectmax confirm '+original_request)
        self.assertTrue(self.max._authorized('71','91','dialog'))
        self.sent.clear()
        # Reload exactly as native discovery does; no new adapter is constructed.
        from hermes_cli.plugins import discover_plugins
        discover_plugins(force=True)
        self.coordinator = platform_registry.get('max').adapter_factory.__self__
        await self.dispatch('/connectmax')
        self.assertTrue(self.sent, 'Reloaded command must accept the existing live MAX adapter')
        code = self.sent[-1][1].split('Код: ',1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(code))
        request = self.sent[-1][1].split('/connectmax confirm ',1)[1].split()[0].strip('`')
        await self.dispatch('/connectmax confirm '+request)
        self.assertIs(self.max,adapter)
        self.assertTrue(self.max._authorized('71','91','dialog'))
        self.assertFalse(self.max._authorized('72','91','dialog'))

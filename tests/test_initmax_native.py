"""Initializer exercises native discovery and authority; only network is synthetic."""
import importlib
from unittest.mock import AsyncMock, patch
import test_connectmax_native as native
import unittest

class InitFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await native.NativeFlow.asyncSetUp(self)
        module=importlib.import_module(type(self.coordinator).__module__.rsplit('.',1)[0]+'.initmax')
        boundary=patch.object(module,'replace_runtime',AsyncMock(return_value=self.max),create=True)
        self.rebuild=boundary.start()
        self.addCleanup(boundary.stop)
    dispatch = native.NativeFlow.dispatch

    async def test_owner_setup_failure_gets_safe_static_message(self):
        self.max.client = AsyncMock()
        await self.dispatch('/initmax')
        self.assertEqual(len(self.sent), 1)
        self.assertIn('не подтверждён', self.sent[0][1])
        self.assertNotIn('synthetic-token', self.sent[0][1])
        self.max.client.request.assert_not_called()

    async def test_initmax_owner_stable_and_scrubbed(self):
        module = importlib.import_module(type(self.coordinator).__module__.rsplit('.', 1)[0] + '.initmax')
        self.max.config.extra['webhook_public_url'] = 'https://8.8.8.8'
        self.max.client = AsyncMock()
        subscriptions = []
        async def request(method, path, **kwargs):
            if path == '/me': return {'user_id': 123}
            if method == 'GET': return {'subscriptions': list(subscriptions)}
            subscriptions.append({'url': kwargs['json']['url'], 'update_types': kwargs['json']['update_types']})
            return {'success': True}
        self.max.client.request.side_effect = request
        async def post(adapter, payload):
            return await self.max.client.request('POST', '/subscriptions', json=payload)
        with patch.object(module, 'post_subscription', side_effect=post), patch.object(module, 'probe_endpoint', AsyncMock()), patch.object(module, 'activate_webhook', AsyncMock()):
            await self.dispatch('/initmax')
            await self.dispatch('/initmax')
        posts = [c for c in self.max.client.request.call_args_list if c.args[0] == 'POST']
        self.assertEqual(len(posts), 1)
        self.assertIn('/webhook/max/', subscriptions[0]['url'])
        self.assertIn(subscriptions[0]['url'], self.sent[-1][1])
        self.assertEqual(len(posts[0].kwargs['json']['secret']), 43)
        self.assertNotIn(posts[0].kwargs['json']['secret'], str(self.sent))
        self.assertEqual(self.rebuild.await_count,2)

    async def test_unauthorized_group_and_argument_commands_scrub_without_io(self):
        from gateway.platforms.event import MessageEvent
        self.max.client = AsyncMock()
        sources = [self.telegram.build_source('10', user_id='8', chat_type='dm', thread_id='4'),
                   self.telegram.build_source('10', user_id='7', chat_type='group', thread_id='4')]
        for source in sources:
            self.runner._canonicalize(source)
            await self.dispatch('/initmax', source)
        await self.dispatch('/initmax https://evil.invalid')
        self.max.client.request.assert_not_called()
        self.assertFalse((self.home / 'max-platform' / 'initmax.json').exists())
        self.assertEqual(self.sent, [])

    async def test_foreign_subscriptions_refuse_before_state_or_activation(self):
        module = importlib.import_module(type(self.coordinator).__module__.rsplit('.', 1)[0] + '.initmax')
        self.max.config.extra['webhook_public_url'] = 'https://8.8.8.8'
        self.max.client = AsyncMock()
        self.max.client.request.side_effect = [{'user_id': 123}, {'subscriptions': [{'url': 'https://foreign.invalid'}]}]
        with patch.object(module, 'activate_webhook', AsyncMock()) as activate:
            await self.dispatch('/initmax')
            activate.assert_not_awaited()
        self.assertFalse((self.home / 'max-platform' / 'initmax.json').exists())
        self.assertEqual(len(self.sent), 1)
        self.assertIn('не подтверждён', self.sent[0][1])
        self.assertNotIn('foreign.invalid', self.sent[0][1])

    async def test_failed_public_probe_preserves_real_polling_and_disk_transport(self):
        import asyncio
        from dataclasses import replace
        from hermes_max.ingress import Queue
        from hermes_cli.config import read_user_config_raw, atomic_config_write
        module = importlib.import_module(type(self.coordinator).__module__.rsplit('.',1)[0]+'.initmax')
        transport = importlib.import_module(type(self.coordinator).__module__.rsplit('.',1)[0]+'.transport_polling')
        raw = read_user_config_raw(self.home/'config.yaml')
        raw['platforms']['max']['extra']['transport']='polling'
        atomic_config_write(self.home/'config.yaml',raw)
        self.max.config.extra.update(transport='polling',webhook_port=0,webhook_public_url='https://8.8.8.8')
        self.max.settings=replace(self.max.settings,transport='polling')
        self.max.queue=Queue(self.home/'max-platform'/'test-ingress.sqlite3')
        self.max._running=True
        entered=asyncio.Event()
        self.max.client=AsyncMock()
        async def request(method,path,**kwargs):
            if path=='/updates':entered.set();await asyncio.Event().wait()
            if path=='/me':return {'user_id':123}
            return {'subscriptions':[]}
        self.max.client.request.side_effect=request
        poll=asyncio.create_task(transport.Poller(self.max.client,self.max.queue).run())
        self.max._tasks=[poll]
        async def cleanup():
            poll.cancel();await asyncio.gather(poll,return_exceptions=True)
            if self.max.webhook:await self.max.webhook.stop()
            self.max.queue.close()
        self.addAsyncCleanup(cleanup)
        await entered.wait()
        with patch.object(module,'probe_endpoint',AsyncMock(side_effect=module.ConnectDenied('probe failed'))), patch.object(module,'post_subscription',AsyncMock()) as post:
            await self.dispatch('/initmax')
            post.assert_not_awaited()
        self.assertFalse(poll.done())
        self.assertIsNone(self.max.webhook)
        self.assertEqual(self.max.settings.transport,'polling')
        self.assertEqual(read_user_config_raw(self.home/'config.yaml')['platforms']['max']['extra']['transport'],'polling')

    async def test_registration_cannot_initialize_another_runtime_home(self):
        from hermes_cli.plugins import get_plugin_manager
        manager = get_plugin_manager()
        original = manager.scope_key
        self.max.config.extra['webhook_public_url'] = 'https://8.8.8.8'
        self.max.client = AsyncMock()
        try:
            manager.scope_key = str(self.home / 'different-registration-home')
            await self.dispatch('/initmax')
            self.max.client.request.assert_not_called()
            self.assertEqual(self.sent, [])
        finally:
            manager.scope_key = original

    async def test_profile_adapter_substitution_is_rejected_without_network(self):
        from gateway.config import Platform
        self.max.client = AsyncMock()
        self.max.state_dir = self.home / 'other-profile' / 'max-platform'
        await self.dispatch('/initmax')
        self.max.client.request.assert_not_called()
        self.assertEqual(self.sent, [])

    async def test_unload_during_me_prevents_writes(self):
        module = importlib.import_module(type(self.coordinator).__module__.rsplit('.', 1)[0] + '.initmax')
        self.max.config.extra['webhook_public_url'] = 'https://8.8.8.8'
        self.max.client = AsyncMock()
        async def request(*args, **kwargs):
            from hermes_cli.plugins import get_plugin_manager
            get_plugin_manager()._plugin_commands.pop('initmax')
            return {'user_id': 123}
        self.max.client.request.side_effect = request
        await self.dispatch('/initmax')
        self.assertFalse((self.home / 'max-platform' / 'initmax.json').exists())
        self.assertEqual(self.sent, [])

    async def test_ambiguous_post_is_read_back_and_never_replayed(self):
        module = importlib.import_module(type(self.coordinator).__module__.rsplit('.', 1)[0] + '.initmax')
        self.max.config.extra['webhook_public_url'] = 'https://8.8.8.8'
        self.max.client = AsyncMock()
        async def request(method, path, **kwargs):
            if path == '/me': return {'user_id': 123}
            if method == 'GET': return {'subscriptions': []}
            raise TimeoutError()
        self.max.client.request.side_effect = request
        async def post(adapter, payload):
            return await self.max.client.request('POST', '/subscriptions', json=payload)
        with patch.object(module, 'post_subscription', side_effect=post), patch.object(module, 'probe_endpoint', AsyncMock()), patch.object(module, 'activate_webhook', AsyncMock()):
            await self.dispatch('/initmax')
            await self.dispatch('/initmax')
        self.assertEqual(sum(c.args[0] == 'POST' for c in self.max.client.request.call_args_list), 1)
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(all('не подтверждён' in item[1] for item in self.sent))
        import json
        self.assertEqual(json.loads((self.home / 'max-platform' / 'initmax.json').read_text())['phase'], 'uncertain')



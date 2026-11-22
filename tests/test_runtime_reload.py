"""Real native discovery, locks, SQLite and loopback; only API/voice boundary mocked."""
import asyncio
import importlib
import importlib.util
import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch, AsyncMock
import httpx
import test_connectmax_native as native


class RuntimeReload(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await native.NativeFlow.asyncSetUp(self)
        from hermes_cli.config import read_user_config_raw, atomic_config_write
        from gateway.config import Platform
        from hermes_cli.plugins import discover_plugins
        self.platform=Platform('max')
        self.state={'bot':123,'public':'https://8.8.8.8','path':'/webhook/max/'+'p'*43,'secret':'s'*43,'phase':'confirmed'}
        self.url=self.state['public']+self.state['path']
        env=self.home/'.env';env.write_text('MAX_BOT_TOKEN=synthetic-token\nMAX_WEBHOOK_SECRET='+'s'*43+'\n');env.chmod(0o600)
        raw=read_user_config_raw(self.home/'config.yaml');raw['platforms']['max']['enabled']=True
        raw['platforms']['max']['extra'].update(transport='webhook',webhook_port=0,webhook_path=self.state['path'],webhook_public_url=self.state['public'])
        atomic_config_write(self.home/'config.yaml',raw)
        self.calls=[]
        def api(request):
            self.calls.append((request.method,request.url.path))
            if request.url.path=='/me':return httpx.Response(200,json={'user_id':123})
            if request.url.path=='/subscriptions':return httpx.Response(200,json={'subscriptions':[{'url':self.url,'update_types':['message_created','message_edited','message_callback','bot_started']}]})
            return httpx.Response(200,json={'message':{'body':{'mid':'synthetic-result'}}})
        from hermes_max.client import Client
        self.created_clients=[]
        def factory(token,**kw):
            client=Client(token,transport=httpx.MockTransport(api),**kw)
            self.created_clients.append(client)
            return client
        self.client_factory=factory
        self.max.config.extra.update(raw['platforms']['max']['extra'])
        self.max.settings=replace(self.max.settings,transport='webhook',webhook_secret=self.state['secret'])
        self.max.client=self.client_factory('synthetic-token')
        self.runner._running=True;self.runner._draining=False
        self.runner._failed_platforms={};self.runner._profile_failed_platforms={}
        self.runner.session_store=None;self.runner._busy_text_mode='steer'
        self.runner._sync_voice_mode_state_to_adapter=Mock()
        self.runner._bind_voice_input_callback=Mock()
        self.runner._update_platform_runtime_status=Mock()
        prefix=type(self.coordinator).__module__.rsplit('.',1)[0]
        origin_module=importlib.import_module(prefix+'.connectmax')
        origin=origin_module.ConnectMax._origin(self.runner,self.source)
        self.expected=[(origin,self.max)]
        scope=importlib.import_module(prefix+'.initmax').owner_scope
        with scope(self.home):await self.max.connect()
        (self.home/'max-platform/initmax.json').write_text(json.dumps(self.state))
        self.old_client=self.max.client
        self.unrelated=self.runner.adapters[Platform.TELEGRAM]
        self.registry=self.runner.adapters
        discover_plugins(force=True)
        from gateway.platform_registry import platform_registry
        coordinator=platform_registry.get('max').adapter_factory.__self__
        self.prefix=type(coordinator).__module__.rsplit('.',1)[0]
        adapter_module=importlib.import_module(self.prefix+'.adapter')
        p=patch.object(adapter_module,'Client',side_effect=self.client_factory);p.start();self.addCleanup(p.stop)
        async def cleanup():
            current=self.runner.adapters.get(self.platform)
            if current:await current.disconnect()
            if current is not self.max:await self.max.disconnect()
        self.addAsyncCleanup(cleanup)

    def runtime(self):
        name=self.prefix+'.runtime_reload'
        self.assertIsNotNone(importlib.util.find_spec(name),'MAX-only runtime replacement must exist')
        return importlib.import_module(name)

    def check(self):
        self.assertIs(self.runner.adapters[self.platform],self.expected[0][1])

    def published(self,candidate):
        self.expected[0]=(self.expected[0][0],candidate)

    async def test_forced_reload_replaces_only_max_with_current_factory(self):
        module=self.runtime()
        with patch.object(module,'probe_endpoint',AsyncMock()):
            fresh=await module.replace_runtime(self.runner,self.expected[0],self.check,self.published)
        self.assertIsNot(fresh,self.max)
        self.assertIs(self.runner.adapters,self.registry)
        self.assertIs(self.runner.adapters[self.platform],fresh)
        from gateway.config import Platform
        self.assertIs(self.runner.adapters[Platform.TELEGRAM],self.unrelated)
        self.assertFalse(self.max._running)
        self.assertTrue(self.old_client._closed)
        self.assertTrue(fresh._running)
        self.assertIsNot(fresh.client,self.old_client)
        current_adapter=importlib.import_module(self.prefix+'.adapter').MaxAdapter
        self.assertIs(type(fresh),current_adapter)
        self.assertTrue(fresh.webhook._port)
        self.assertEqual((self.home/'max-platform/initmax.json').read_text(),json.dumps(self.state))
        self.assertFalse(any(method=='POST' for method,path in self.calls))
        self.assertIs(fresh.gateway_runner,self.runner)
        self.assertIsNotNone(fresh._authorization_check)
        self.runner._bind_voice_input_callback.assert_called_with(fresh)

    async def test_busy_turn_pending_text_and_media_reader_leave_old_runtime_untouched(self):
        module=self.runtime()
        for field in ['_active_sessions','_pending_messages','_pending_text_batches','_media_readers']:
            with self.subTest(field=field):
                original=getattr(self.max,field)
                setattr(self.max,field,{'busy':object()})
                try:
                    with self.assertRaises(module.RuntimeBusy):
                        await module.replace_runtime(self.runner,self.expected[0],self.check,self.published)
                finally:setattr(self.max,field,original)
                self.assertIs(self.runner.adapters[self.platform],self.max)
                self.assertTrue(self.max._running)
                self.assertFalse(self.old_client._closed)

    async def test_active_queue_or_outgoing_lock_is_not_cancelled(self):
        module=self.runtime()
        for lock in [self.max.queue._lock,self.max.client._lock]:
            async with lock:
                with patch.object(module,'probe_endpoint',AsyncMock()), self.assertRaises(module.RuntimeBusy):
                    await module.replace_runtime(self.runner,self.expected[0],self.check,self.published)
            self.assertTrue(self.max._running)
            self.assertFalse(self.old_client._closed)

    async def test_max_origin_cannot_cancel_its_own_receipt(self):
        module=self.runtime()
        origin=replace(self.expected[0][0],platform='max')
        with self.assertRaises(module.RuntimeBusy):
            await module.replace_runtime(self.runner,(origin,self.max),self.check,self.published)
        self.assertTrue(self.max._running)
        self.assertFalse(self.old_client._closed)

    async def test_revoked_authority_while_waiting_for_lock_has_no_teardown(self):
        module=self.runtime();valid=True;entered=asyncio.Event()
        def guard():
            self.check()
            if not valid:raise module.ConnectDenied('unloaded')
        async def probe(url):entered.set()
        async with self.max._lifecycle_lock:
            with patch.object(module,'probe_endpoint',side_effect=probe):
                task=asyncio.create_task(module.replace_runtime(self.runner,self.expected[0],guard,self.published))
                await entered.wait()
                valid=False
        with self.assertRaises(module.ConnectDenied):await task
        self.assertTrue(self.max._running)
        self.assertFalse(self.old_client._closed)
        self.assertTrue(self.created_clients[-1]._closed)

    async def test_bind_failure_recovers_using_current_code_and_retains_databases(self):
        module=self.runtime();web=importlib.import_module(self.prefix+'.transport_webhook')
        real_start=web.Webhook.start;calls=0
        async def start(receiver,**kwargs):
            nonlocal calls
            calls+=1
            if calls==1:raise OSError('synthetic transient bind failure')
            return await real_start(receiver,**kwargs)
        with patch.object(module,'probe_endpoint',AsyncMock()),patch.object(web.Webhook,'start',new=start):
            fresh=await module.replace_runtime(self.runner,self.expected[0],self.check,self.published)
        self.assertEqual(calls,2)
        self.assertIs(self.runner.adapters[self.platform],fresh)
        self.assertTrue(fresh._running)
        self.assertFalse(any(method=='POST' for method,path in self.calls))

    async def test_failed_connection_never_publishes_success_and_next_attempt_repairs(self):
        module=self.runtime();cls=importlib.import_module(self.prefix+'.adapter').MaxAdapter
        with patch.object(module,'probe_endpoint',AsyncMock()),patch.object(cls,'connect',AsyncMock(return_value=False)):
            with self.assertRaises(module.RuntimeReplacementFailed):
                await module.replace_runtime(self.runner,self.expected[0],self.check,self.published)
        self.assertIs(self.runner.adapters[self.platform],self.max)
        self.assertFalse(self.max._running)
        self.assertTrue(self.created_clients[-1]._closed)
        with patch.object(module,'probe_endpoint',AsyncMock()):
            fresh=await module.replace_runtime(self.runner,self.expected[0],self.check,self.published)
        self.assertTrue(fresh._running)
        self.assertIs(self.runner.adapters[self.platform],fresh)

    async def test_native_pair_grants_survive_replacement_without_admin_promotion(self):
        await native.NativeFlow.dispatch(self,'/connectmax')
        code=self.sent[-1][1].split('Код: ',1)[1].split()[0].strip('`')
        await self.max.process_update(native.NativeFlow.claim_update(self,code))
        request=self.sent[-1][1].split('/connectmax confirm ',1)[1].split()[0].strip('`')
        await native.NativeFlow.dispatch(self,'/connectmax confirm '+request)
        self.assertTrue(self.max._authorized('71','91','dialog'))
        module=self.runtime()
        with patch.object(module,'probe_endpoint',AsyncMock()):
            fresh=await module.replace_runtime(self.runner,self.expected[0],self.check,self.published)
        self.assertTrue(fresh._authorized('71','91','dialog'))
        self.assertFalse(fresh._authorized('72','91','dialog'))
        self.assertFalse(fresh._authorized('71','92','dialog'))

    async def test_actual_initmax_native_hook_replaces_and_reauthorizes_new_owner(self):
        module=self.runtime();initializer=importlib.import_module(self.prefix+'.initmax')
        with patch.object(module,'probe_endpoint',AsyncMock()),patch.object(initializer,'probe_endpoint',AsyncMock()):
            await native.NativeFlow.dispatch(self,'/initmax')
        fresh=self.runner.adapters[self.platform]
        self.assertIsNot(fresh,self.max)
        self.assertTrue(fresh._running)
        self.assertIn('Подключение MAX обновлено',self.sent[-1][1])
        self.assertIn(self.url,self.sent[-1][1])
        self.assertNotIn(self.state['secret'],str(self.sent))
        self.assertFalse(any(method=='POST' for method,path in self.calls))

    async def test_non_owner_cannot_trigger_actual_replacement(self):
        source=self.telegram.build_source('10',user_id='8',chat_type='dm',thread_id='4')
        self.runner._canonicalize(source)
        before=list(self.calls)
        await native.NativeFlow.dispatch(self,'/initmax',source)
        self.assertIs(self.runner.adapters[self.platform],self.max)
        self.assertTrue(self.max._running)
        self.assertEqual(self.calls,before)
        self.assertFalse(self.sent)

    async def test_delivery_failure_is_logged_without_content_or_replay(self):
        adapter_module=importlib.import_module(type(self.max).__module__)
        secret='private-voice-transcript'
        failure=self.max._send_payload.__func__.__globals__['APIError'](403,'request.failed')
        with patch.object(self.max.client,'request',AsyncMock(side_effect=failure)) as send:
            with self.assertLogs(adapter_module.logger.name,level='ERROR') as logs:
                result=await self.max.send('chat:91',secret)
        self.assertFalse(result.success)
        self.assertEqual(send.await_count,1)
        self.assertIn('403',''.join(logs.output))
        self.assertNotIn(secret,''.join(logs.output))

    async def test_cancellation_during_preflight_keeps_predecessor_alive(self):
        module=self.runtime();entered=asyncio.Event()
        async def probe(url):
            entered.set();await asyncio.Event().wait()
        with patch.object(module,'probe_endpoint',side_effect=probe):
            task=asyncio.create_task(module.replace_runtime(self.runner,self.expected[0],self.check,self.published))
            await entered.wait();task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
        self.assertTrue(self.max._running)
        self.assertFalse(self.old_client._closed)
        self.assertTrue(self.created_clients[-1]._closed)

    async def test_cancellation_during_teardown_joins_cleanup_and_restores_current_runtime(self):
        module=self.runtime();entered=asyncio.Event();release=asyncio.Event()
        disconnect=self.max._disconnect_locked
        async def stop():
            entered.set();await release.wait();await disconnect()
        with patch.object(module,'probe_endpoint',AsyncMock()),patch.object(self.max,'_disconnect_locked',side_effect=stop):
            task=asyncio.create_task(module.replace_runtime(self.runner,self.expected[0],self.check,self.published))
            await entered.wait();task.cancel();await asyncio.sleep(0)
            self.assertFalse(task.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):await task
        fresh=self.runner.adapters[self.platform]
        self.assertIsNot(fresh,self.max)
        self.assertTrue(fresh._running)
        self.assertTrue(self.old_client._closed)

    async def test_shutdown_during_candidate_start_closes_candidate_without_publication(self):
        module=self.runtime();web=importlib.import_module(self.prefix+'.transport_webhook')
        original=web.Webhook.start
        async def start(receiver,**kwargs):
            result=await original(receiver,**kwargs)
            self.runner._draining=True
            return result
        with patch.object(module,'probe_endpoint',AsyncMock()),patch.object(web.Webhook,'start',new=start):
            with self.assertRaises(module.RuntimeReplacementFailed):
                await module.replace_runtime(self.runner,self.expected[0],self.check,self.published)
        self.assertIs(self.runner.adapters[self.platform],self.max)
        self.assertTrue(self.created_clients[-1]._closed)

    async def test_secondary_replacement_does_not_replace_primary_max(self):
        module=self.runtime()
        secondary={self.platform:self.max}
        self.runner._profile_adapters={'secondary':secondary}
        self.runner._served_profile_homes={'secondary':self.home}
        self.runner._profile_configs={'secondary':self.runner.config}
        primary=self.telegram
        self.runner.adapters[self.platform]=primary
        self.expected[0]=(replace(self.expected[0][0],profile='secondary'),self.max)
        def guard():self.assertIs(secondary[self.platform],self.expected[0][1])
        fresh=None
        try:
            with patch.object(module,'probe_endpoint',AsyncMock()):
                fresh=await module.replace_runtime(self.runner,self.expected[0],guard,self.published)
            self.assertIs(self.runner.adapters[self.platform],primary)
            self.assertIs(self.runner._profile_adapters['secondary'],secondary)
            self.assertIs(secondary[self.platform],fresh)
            self.assertEqual(fresh._owner_profile,'secondary')
            self.assertTrue(fresh._running)
        finally:
            if fresh:await fresh.disconnect()
            self.runner.adapters[self.platform]=self.max

    async def test_registry_change_after_start_disposes_unpublished_candidate(self):
        module=self.runtime();calls=0;candidates=[]
        create=self.runner._create_adapter
        def factory(*args):
            candidate=create(*args);candidates.append(candidate);return candidate
        def guard():
            if self.runner.adapters[self.platform] is not self.max:
                raise module.ConnectDenied('predecessor replaced')
        async def probe(url):
            nonlocal calls
            calls+=1
            if calls==2:self.runner.adapters[self.platform]=self.telegram
        try:
            with patch.object(module,'probe_endpoint',side_effect=probe),patch.object(self.runner,'_create_adapter',side_effect=factory):
                with self.assertRaises(module.ConnectDenied):
                    await module.replace_runtime(self.runner,self.expected[0],guard,self.published)
            self.assertFalse(candidates[-1]._running)
            self.assertIsNone(candidates[-1].client)
        finally:
            self.runner.adapters[self.platform]=self.max
            for candidate in candidates:await candidate.disconnect()

    async def test_cancellation_in_restorative_probe_disposes_unpublished_candidate(self):
        module=self.runtime();web=importlib.import_module(self.prefix+'.transport_webhook')
        real_start=web.Webhook.start;starts=0;probes=0;entered=asyncio.Event();candidates=[]
        real_factory=self.runner._create_adapter
        def factory(*args):
            candidate=real_factory(*args);candidates.append(candidate);return candidate
        async def start(receiver,**kwargs):
            nonlocal starts
            starts+=1
            if starts==1:raise OSError('synthetic bind failure')
            return await real_start(receiver,**kwargs)
        async def probe(url):
            nonlocal probes
            probes+=1
            if probes==2:
                entered.set();await asyncio.Event().wait()
        try:
            with patch.object(module,'probe_endpoint',side_effect=probe),patch.object(web.Webhook,'start',new=start),patch.object(self.runner,'_create_adapter',side_effect=factory):
                task=asyncio.create_task(module.replace_runtime(self.runner,self.expected[0],self.check,self.published))
                await entered.wait();task.cancel()
                with self.assertRaises(asyncio.CancelledError):await task
            self.assertEqual(starts,2)
            self.assertIs(self.runner.adapters[self.platform],self.max)
            self.assertFalse(candidates[-1]._running)
            self.assertIsNone(candidates[-1].client)
        finally:
            for candidate in candidates:await candidate.disconnect()

    async def test_repeated_cancellation_cannot_interrupt_predecessor_cleanup(self):
        module=self.runtime();entered=asyncio.Event();release=asyncio.Event()
        cancelled=asyncio.Event();completed=asyncio.Event();disconnect=self.max._disconnect_locked
        async def stop():
            entered.set()
            try:await release.wait()
            except asyncio.CancelledError:
                cancelled.set();raise
            await disconnect();completed.set()
        task=None
        try:
            with patch.object(module,'probe_endpoint',AsyncMock()),patch.object(self.max,'_disconnect_locked',side_effect=stop):
                task=asyncio.create_task(module.replace_runtime(self.runner,self.expected[0],self.check,self.published))
                await entered.wait();task.cancel();await asyncio.sleep(0)
                task.cancel();await asyncio.sleep(0);await asyncio.sleep(0)
                self.assertFalse(cancelled.is_set())
                self.assertFalse(task.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):await task
            self.assertTrue(completed.is_set())
        finally:
            release.set()
            if task is not None:await asyncio.gather(task,return_exceptions=True)

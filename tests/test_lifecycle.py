import asyncio
from unittest.mock import patch
import test_adapter


class LifecycleTests(test_adapter.AdapterTests):
    async def test_overlapping_connect_and_reconnect_reset(self):
        calls=[];entered=asyncio.Event();release=asyncio.Event()
        async def request(method,path,params=None,json=None):
            calls.append(path);entered.set();await release.wait();return {'user_id':99}
        self.a.client.request=request
        async def polling(_): await asyncio.Event().wait()
        registrations=[]
        def wire(client):
            registrations.append(client)
            self.a.interactions.register('fixture',lambda i:None)
        self.a._wire_plugin_handlers=wire
        with patch('gateway.status.acquire_scoped_lock',return_value=(True,None)),patch('gateway.status_scoped_locks.release_scoped_lock'),patch('hermes_max.transport_polling.Poller.run',polling):
            first=asyncio.create_task(self.a.connect());await entered.wait()
            second=asyncio.create_task(self.a.connect());await asyncio.sleep(0)
            release.set();self.assertEqual(await asyncio.gather(first,second),[True,True])
            self.assertEqual(calls,['/me','/me/commands','/me'])
            old=self.a.client
            await self.a.disconnect()
            self.assertIsNone(self.a.media)
            class Client:
                async def request(_,method,path,**kw): return {'user_id':99}
                async def close(_): pass
            self.a.client=Client()
            self.assertTrue(await self.a.connect(is_reconnect=True))
            self.assertIs(self.a.media.client,self.a.client)
            self.assertIsNot(self.a.client,old)
            self.assertEqual(len(registrations),2)

    async def test_native_factory_rewiring_after_disconnect(self):
        from types import SimpleNamespace
        calls=[]
        def factory(native,adapter):calls.append(native);adapter.interactions.register('fixture',lambda i:None)
        manager=SimpleNamespace(get_platform_handler_factories=lambda p:[(factory,'fixture')])
        native=self.a.client
        with patch('hermes_cli.plugins.get_plugin_manager',return_value=manager):
            self.a._wire_plugin_handlers(native);self.a._wire_plugin_handlers(native)
            self.assertEqual(len(calls),1)
            await self.a.disconnect()
            self.a.client=native
            self.a._wire_plugin_handlers(native)
            self.assertEqual(len(calls),2)
            self.assertIn('fixture',self.a.interactions._handlers)

    async def test_same_token_instances_have_one_owner(self):
        from hermes_max.adapter import MaxAdapter
        entered=asyncio.Event();release=asyncio.Event()
        async def request(*args,**kwargs):entered.set();await release.wait();return {'user_id':99}
        self.a.client.request=request
        other=MaxAdapter(self.a.config,state_dir=self.a.state_dir/'other',client=self.a.client)
        self.addAsyncCleanup(other.disconnect)
        async def polling(_):await asyncio.Event().wait()
        with patch('gateway.status.acquire_scoped_lock',return_value=(True,None)),patch('gateway.status_scoped_locks.release_scoped_lock'),patch('hermes_max.transport_polling.Poller.run',polling):
            connecting=asyncio.create_task(self.a.connect());await entered.wait()
            with self.assertRaisesRegex(RuntimeError,'already owned'):
                await other.connect()
            release.set();self.assertTrue(await connecting)
            await self.a.disconnect()
            self.assertTrue(await other.connect())
            await other.disconnect()

    async def test_disconnect_serializes_with_connect(self):
        entered=asyncio.Event();release=asyncio.Event()
        async def request(*args,**kwargs):entered.set();await release.wait();return {'user_id':99}
        self.a.client.request=request
        async def polling(_):await asyncio.Event().wait()
        with patch('gateway.status.acquire_scoped_lock',return_value=(True,None)),patch('gateway.status_scoped_locks.release_scoped_lock'),patch('hermes_max.transport_polling.Poller.run',polling):
            connecting=asyncio.create_task(self.a.connect());await entered.wait()
            stopping=asyncio.create_task(self.a.disconnect());await asyncio.sleep(0)
            release.set();await asyncio.gather(connecting,stopping)
            self.assertFalse(self.a._running)
            self.assertEqual(self.a._tasks,[])
            self.assertIsNone(self.a.client)

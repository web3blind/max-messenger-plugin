"""Review counterexamples: preparation, lifecycle fences and profile secrets."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from hermes_max.config import Settings
from hermes_max.ingress import Queue
from hermes_max.transport_polling import Poller
from hermes_max.transport_webhook import activate_webhook


class Recovery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.queue=Queue(Path(self.temp.name)/'queue.db');self.addCleanup(self.queue.close)
        self.entered=asyncio.Event()
        entered=self.entered
        class Remote:
            async def request(self,*args,**kwargs):
                entered.set();await asyncio.Event().wait()
        client=Remote();self.poll=asyncio.create_task(Poller(client,self.queue).run())
        self.adapter=SimpleNamespace(_running=True,_lifecycle_lock=asyncio.Lock(),client=client,
            queue=self.queue,webhook=None,_tasks=[self.poll],
            settings=Settings('synthetic','polling',frozenset(),frozenset()),
            config=SimpleNamespace(extra={'webhook_port':0,'transport':'polling'}))
        await self.entered.wait()
        async def cleanup():
            self.poll.cancel();await asyncio.gather(self.poll,return_exceptions=True)
            if self.adapter.webhook:await self.adapter.webhook.stop()
        self.addAsyncCleanup(cleanup)

    async def test_preparation_keeps_polling_until_commit(self):
        receiver=await activate_webhook(self.adapter,'synthetic-secret','/max/test',prepare_only=True)
        self.assertFalse(self.poll.done())
        self.assertEqual(self.adapter.settings.transport,'polling')
        self.assertEqual(self.adapter.config.extra['transport'],'polling')
        await activate_webhook(self.adapter,'synthetic-secret','/max/test')
        self.assertTrue(self.poll.cancelled())
        self.assertIs(receiver,self.adapter.webhook)

    async def test_authority_is_rechecked_after_waiting_for_lifecycle_lock(self):
        valid=True
        def check():
            if not valid:raise PermissionError('registration unloaded')
        async with self.adapter._lifecycle_lock:
            pending=asyncio.create_task(activate_webhook(self.adapter,'synthetic-secret','/max/test',check=check))
            await asyncio.sleep(0)
            valid=False
        with self.assertRaises(PermissionError):await pending
        self.assertIsNone(self.adapter.webhook)
        self.assertFalse(self.poll.done())


class SecretScope(unittest.TestCase):
    def test_persist_does_not_publish_into_another_profile_mapping(self):
        from agent.secret_scope import set_secret_scope,reset_secret_scope
        from hermes_max.initmax import InitMax
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp);(home/'config.yaml').write_text('platforms:\n  max:\n    extra:\n      transport: polling\n')
            origin=SimpleNamespace(home=str(home))
            adapter=SimpleNamespace(config=SimpleNamespace(extra={'transport':'polling'}),settings=SimpleNamespace(transport='polling'))
            state={'public':'https://8.8.8.8','path':'/webhook/max/'+'p'*43,'secret':'s'*43}
            source={'MAX_WEBHOOK_SECRET':'source-profile-secret'}
            token=set_secret_scope(source,profile_home=str(home/'other'))
            try:
                InitMax.persist_settings(origin,adapter,state)
                self.assertEqual(source['MAX_WEBHOOK_SECRET'],'source-profile-secret')
                from dotenv import dotenv_values
                self.assertEqual(dotenv_values(home/'.env')['MAX_WEBHOOK_SECRET'],'s'*43)
            finally:reset_secret_scope(token)

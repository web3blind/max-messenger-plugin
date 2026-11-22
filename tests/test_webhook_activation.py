"""Webhook-first initialization and isolated live transport switching."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from hermes_max.config import Settings
from hermes_max.ingress import Queue
from aiohttp import ClientSession


class WebhookActivation(unittest.IsolatedAsyncioTestCase):
    async def test_cancellation_during_poll_cleanup_is_consistent_and_retryable(self):
        from hermes_max.transport_webhook import activate_webhook
        from hermes_max.transport_polling import Poller
        with tempfile.TemporaryDirectory() as tmp:
            queue = Queue(Path(tmp)/'q.sqlite3')
            entered, cleaning = asyncio.Event(), asyncio.Event()
            class Remote:
                async def request(self, *args, **kwargs):
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        cleaning.set()
                        await asyncio.Event().wait()
                        raise
            client = Remote()
            poll = asyncio.create_task(Poller(client,queue).run())
            adapter = SimpleNamespace(_running=True,_lifecycle_lock=asyncio.Lock(),
                client=client,queue=queue,webhook=None,_tasks=[poll],
                settings=Settings('synthetic','polling',frozenset(),frozenset()),
                config=SimpleNamespace(extra={'webhook_port':0}))
            await entered.wait()
            switching = asyncio.create_task(activate_webhook(adapter,'synthetic-secret','/webhook/max/cancel'))
            try:
                await asyncio.wait_for(cleaning.wait(),2)
                switching.cancel()
                with self.assertRaises(asyncio.CancelledError):await switching
                self.assertEqual(adapter.settings.transport,'webhook')
                self.assertEqual(adapter.config.extra['transport'],'webhook')
                receiver = adapter.webhook
                self.assertIs(await activate_webhook(adapter,'synthetic-secret','/webhook/max/cancel'),receiver)
                self.assertTrue(poll.done())
            finally:
                switching.cancel();poll.cancel()
                await asyncio.gather(switching,poll,return_exceptions=True)
                if adapter.webhook:await adapter.webhook.stop()
                queue.close()

    def test_new_install_defaults_to_closed_webhook_setup(self):
        cfg = Settings.from_platform(SimpleNamespace(token='synthetic', extra={}))
        self.assertEqual(cfg.transport, 'webhook')
        self.assertEqual(cfg.webhook_secret, '')

    async def test_switch_stops_only_owned_poller_and_keeps_queue(self):
        from hermes_max.transport_webhook import activate_webhook
        from hermes_max.transport_polling import Poller
        with tempfile.TemporaryDirectory() as tmp:
            queue = Queue(Path(tmp)/'q.sqlite3')
            started = asyncio.Event()
            class Remote:
                async def request(self, *args, **kwargs):
                    started.set()
                    await asyncio.Event().wait()
            client = Remote()
            poll = asyncio.create_task(Poller(client, queue).run())
            drain = asyncio.create_task(asyncio.Event().wait())
            adapter = SimpleNamespace(_running=True, _lifecycle_lock=asyncio.Lock(),
                client=client, queue=queue, webhook=None, _tasks=[poll,drain],
                settings=Settings('synthetic','polling',frozenset(),frozenset()),
                config=SimpleNamespace(extra={'webhook_port':0}))
            await started.wait()
            try:
                receiver = await activate_webhook(adapter,'synthetic-secret','/webhook/max/test-path')
                self.assertTrue(poll.cancelled())
                self.assertFalse(drain.done())
                self.assertIs(adapter.queue,queue)
                self.assertIs(await activate_webhook(adapter,'synthetic-secret','/webhook/max/test-path'),receiver)
                self.assertEqual(adapter.settings.transport,'webhook')
                async with ClientSession() as session:
                    u=f'http://127.0.0.1:{receiver._port}/webhook/max/test-path'
                    async with session.post(u,json={'update_type':'message_created'}) as r:
                        self.assertEqual(r.status,401)
                    async with session.post(u,json={'update_type':'message_created'},headers={'X-Max-Bot-Api-Secret':'synthetic-secret'}) as r:
                        self.assertEqual(r.status,200)
                self.assertEqual(queue.counts,{'pending':1})
            finally:
                if adapter.webhook:await adapter.webhook.stop()
                for t in [poll,drain]:t.cancel()
                await asyncio.gather(poll,drain,return_exceptions=True)
                queue.close()

"""Pairing grants, not static allowlists, must authorize project delivery and replies."""
import unittest
import json
import httpx
import test_connectmax_native as native


class PairedProjectDelivery(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeFlow.asyncSetUp
    dispatch = native.NativeFlow.dispatch
    claim_update = native.NativeFlow.claim_update
    ready_request = native.NativeFlow.ready_request

    async def prepare(self):
        request = await self.ready_request()
        await self.dispatch('/connectmax confirm ' + request)
        self.assertEqual(self.max.settings.allowed_users, frozenset())
        self.max._state()
        self.calls = []
        def api(request):
            self.calls.append(json.loads(request.content))
            return httpx.Response(200, json={'message': {'body': {'mid': 'delivered-project-message'}}})
        from hermes_max.client import Client
        self.max.client = Client('synthetic-token', transport=httpx.MockTransport(api))
        self.addAsyncCleanup(self.max.client.close)
        project = self.max.projects.create('chat:91', '71', 'Work')
        self.max.projects.select('chat:91', '71', project.id)
        return project

    async def test_paired_owner_send_records_exact_reply_provenance(self):
        project = await self.prepare()
        result = await self.max.send('chat:91', 'answer', metadata={'thread_id': project.thread_id})
        self.assertTrue(result.success)
        self.assertEqual(len(self.calls), 1)
        other = self.max.projects.create('chat:91', '71', 'Other')
        self.max.projects.select('chat:91', '71', other.id)
        self.assertEqual(self.max.projects.route('chat:91', '71', reply_to=result.message_id), project)
        self.assertEqual(self.max.projects.selected('chat:91', '71'), other)

    async def test_paired_group_owner_can_deliver_without_static_allowlist(self):
        await self.prepare()
        await self.dispatch('/connectmax')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(code, user=71, chat=-2, kind='chat'))
        request = self.sent[-1][1].split('/connectmax confirm ', 1)[1].split()[0].strip('`')
        await self.dispatch('/connectmax confirm ' + request)
        project = self.max.projects.create('chat:-2', '71', 'Group work')
        result = await self.max.send('chat:-2', 'answer', metadata={'thread_id': project.thread_id})
        self.assertTrue(result.success)
        self.assertEqual(self.max.projects.route('chat:-2', '71', reply_to=result.message_id), project)

    async def test_foreign_or_revoked_owner_cannot_deliver(self):
        project = await self.prepare()
        foreign = self.max.projects.create('chat:91', '72', 'Private')
        self.assertFalse((await self.max.send('chat:91', 'blocked', metadata={'thread_id': foreign.thread_id})).success)
        prefix = type(self.coordinator).__module__.rsplit('.', 1)[0]
        import importlib
        origin = importlib.import_module(prefix+'.connectmax').ConnectMax._origin(self.runner, self.source)
        self.max.connect_store.revoke(origin)
        self.assertFalse((await self.max.send('chat:91', 'blocked', metadata={'thread_id': project.thread_id})).success)
        self.assertEqual(self.calls, [])

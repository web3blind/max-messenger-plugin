import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from gateway.config import PlatformConfig
from gateway.platform_registry import PlatformEntry, platform_registry as registry
from hermes_max.config import Settings

class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from hermes_max.adapter import MaxAdapter
        registry.register(PlatformEntry('max','MAX',MaxAdapter,lambda:True))
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.a=MaxAdapter(PlatformConfig(token='fixture',extra={'allowed_users':['7'],'allowed_chats':['-9'],'require_mention':False}),state_dir=Path(self.tmp.name))
        self.addAsyncCleanup(self.a.disconnect)
        self.sent=[]
        class C:
            async def request(_,method,path,params=None,json=None):
                self.sent.append((method,path,params,json))
                return {'message':{'body':{'mid':str(len(self.sent))}}}
            async def close(_):pass
        self.a.client=C()
    def update(self,text='hello',kind='dialog',actor=7):
        return {'update_type':'message_created','timestamp':1,'message':{'sender':{'user_id':actor},'recipient':{'chat_id':-9,'chat_type':kind},'body':{'mid':'m','text':text,'seq':1}}}
    async def test_native_ingress_receipt(self):
        events=[]
        async def handle(e):events.append(e); e._gateway_accepted=True
        self.a.handle_message=handle
        self.assertTrue(await self.a.process_update(self.update('/new')))
        e=events[0]; self.assertEqual(e.source.chat_id,'chat:-9'); self.assertEqual(e.source.user_id,'7'); self.assertTrue(e.is_command())
        self.assertIs(e.source._transport_adapter_ref(),self.a)
    async def test_denied_before_download(self):
        self.assertTrue(await self.a.process_update(self.update(actor=8)))
        self.assertEqual(self.sent,[])
    async def test_local_id_uses_sender(self):
        self.assertTrue(await self.a.process_update(self.update('/id')))
        self.assertIn('user:7',self.sent[0][3]['text']); self.assertIn('chat:-9',self.sent[0][3]['text'])
    async def test_shared_commands_bypass_mention(self):
        self.a.settings=Settings('fixture','polling',frozenset({'7'}),frozenset({'-9'}),True)
        events=[]
        async def handle(e):events.append(e); e._gateway_accepted=True
        self.a.handle_message=handle
        self.assertTrue(await self.a.process_update(self.update('/stop','chat')))
        self.assertEqual(len(events),1)
        self.assertTrue(await self.a.process_update(self.update('not addressed','chat')))
        self.assertEqual(len(events),1)
    async def test_compaction_status_one_message(self):
        from agent.conversation_compression import (
            COMPACTION_STATUS, COMPACTION_HEARTBEAT_STATUS, COMPACTION_DONE_STATUS,
            IDLE_COMPACTION_STATUS_TEMPLATE,
        )
        from gateway.run import _prepare_gateway_status_message, _send_or_update_status_coro

        async def status(text, kind='lifecycle', run=1, chat='chat:-9'):
            with patch('gateway.run._gateway_compression_progress_notices_enabled', return_value=True):
                prepared = _prepare_gateway_status_message(
                    self.a.platform, kind, text, 'dm' if chat == 'chat:-9' else 'group')
            self.assertIsNotNone(prepared)
            return await _send_or_update_status_coro(
                self.a, chat, f'session:run:{run}:{kind}', prepared, None)

        idle = IDLE_COMPACTION_STATUS_TEMPLATE.format(idle_seconds=3600, tokens=120000)
        await asyncio.gather(status(idle), status(COMPACTION_STATUS))
        for _ in range(8):
            await status(COMPACTION_HEARTBEAT_STATUS)
        await status('Provider changed')
        await status(COMPACTION_STATUS, run=2)
        await status(COMPACTION_STATUS, chat='chat:-8')
        await status(COMPACTION_DONE_STATUS, 'compacted')
        self.assertEqual([r[0] for r in self.sent], ['POST'] * 4 + ['PUT'])
        self.assertIn('Provider changed', self.sent[1][3]['text'])
        self.assertEqual(self.sent[-1][2], {'message_id': '1'})
        self.assertIn('compaction complete', self.sent[-1][3]['text'])
        with patch.object(self.a.client, 'request', return_value={'success': False}) as request:
            result = await status(COMPACTION_DONE_STATUS, 'compacted', run=2)
            self.assertFalse(result.success)
            request.assert_awaited_once()
            self.assertEqual(request.await_args.args[0], 'PUT')
            self.assertEqual(request.await_args.kwargs['params'], {'message_id': '3'})
        from hermes_max.client import APIError
        with patch.object(self.a.client, 'request', side_effect=APIError(code='unknown')) as request:
            self.assertFalse((await status(idle, run=3)).success)
            await status(COMPACTION_STATUS, run=3)
            await status(COMPACTION_HEARTBEAT_STATUS, run=3)
            request.assert_awaited_once()
        await self.a.send('chat:-9', str(COMPACTION_HEARTBEAT_STATUS))
        self.assertEqual(self.sent[-1][0], 'POST')

    async def test_chunks_and_edits_serialized(self):
        result=await self.a.send('user:7','Ж'*5000)
        self.assertTrue(result.success); self.assertEqual(len(self.sent),2)
        self.assertTrue(all(len(row[3]['text'])<=4000 for row in self.sent))
        self.assertEqual(self.sent[0][2],{'user_id':7})
        self.assertTrue((await self.a.edit_message('user:7','m','edit')).success)
        self.assertTrue(await self.a.delete_message('user:7','m'))
    async def test_unknown_attachment_notice(self):
        events=[]
        async def handle(e):events.append(e); e._gateway_accepted=True
        self.a.handle_message=handle
        u=self.update();u['message']['body']['attachments']=[{'type':'future-round'}]
        await self.a.process_update(u)
        self.assertIn('не поддерживается',events[0].text)
    async def test_not_accepted_not_acknowledged(self):
        async def handle(e):pass
        self.a.handle_message=handle
        self.assertFalse(await self.a.process_update(self.update()))

if __name__=='__main__':unittest.main()

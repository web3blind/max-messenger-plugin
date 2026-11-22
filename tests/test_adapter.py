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

import unittest
from pathlib import Path
import test_adapter

class ProjectDelivery(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    update = test_adapter.AdapterTests.update
    async def test_explicit_project_send_then_reply_original_lane(self):
        self.a._state()
        old=self.a.projects.create('chat:-9','7','Old')
        other=self.a.projects.create('chat:-9','7','Other')
        self.a.projects.select('chat:-9','7',other.id)
        result=await self.a.send('chat:-9#project='+old.id,'answer')
        self.assertTrue(result.success)
        self.assertEqual(self.a.projects.route('chat:-9','7',reply_to=result.message_id).id,old.id)
        self.assertEqual(self.a.projects.selected('chat:-9','7').id,other.id)
        events=[]
        async def handle(e):events.append(e);e._gateway_accepted=True
        self.a.handle_message=handle
        u=self.update();u['message']['link']={'type':'reply','message':{'mid':result.message_id,'text':'old'},'sender':{'user_id':99}}
        await self.a.process_update(u)
        self.assertEqual(events[0].source.thread_id,old.thread_id)
    async def test_unknown_project_never_posts(self):
        result=await self.a.send('chat:-9#project='+'a'*32,'answer')
        self.assertFalse(result.success);self.assertEqual(self.sent,[])
    async def test_projects_numeric_offset(self):
        self.a._state()
        for i in range(7):self.a.projects.create('chat:-9','7','P'+str(i))
        await self.a.process_update(self.update('/projects 5'))
        self.assertIn('P1.',self.sent[0][3]['text']);self.assertNotIn('P6.',self.sent[0][3]['text'])

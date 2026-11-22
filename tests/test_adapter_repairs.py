"""Regression boundaries using the installed, read-only Hermes core."""
import asyncio
from unittest.mock import patch
import test_adapter
from hermes_max.media_security import MediaSecurityError
from hermes_max.ingress import Queue

from hermes_max.client import APIError


class RepairTests(test_adapter.AdapterTests):
    async def test_native_busy_inline_receipt(self):
        from gateway.platforms.event import MessageEvent
        for text in ('/approve','/stop','/new','2'):
            source=self.a.build_source('chat:-9',user_id='7',chat_type='dm')
            e=MessageEvent(text=text,source=source)
            calls=[]
            async def handler(event): calls.append(event.text)
            self.a.set_message_handler(handler)
            with patch('tools.clarify_gateway.get_pending_for_session',return_value=object()):
                await self.a._handle_message_while_active(e,self.a._event_session_key(e))
            self.assertEqual(calls,[text])
            self.assertTrue(e._gateway_accepted)

    async def test_media_refusals_are_notices(self):
        for error in (MediaSecurityError('denied'),APIError(code='video.denied')):
            class Media:
                async def download_attachment(_,attachment,budget): raise error
            self.a.media=Media()
            events=[]
            async def handler(e): events.append(e);e._gateway_accepted=True
            self.a.handle_message=handler
            u=self.update();u['message']['body']['attachments']=[{'type':'video'}]
            self.assertTrue(await self.a.process_update(u))
            self.assertIn('недоступно',events[0].text)

    async def test_drain_survives_quarantined_event(self):
        self.a.queue=Queue(self.a.state_dir/'drain.sqlite3')
        self.a.queue.admit({'update_type':'bad'})
        self.a.queue.admit({'update_type':'good'})
        async def process(u):
            if u['update_type']=='bad': raise RuntimeError('private content')
            self.a._running=False
            return True
        self.a.process_update=process;self.a._running=True
        await asyncio.wait_for(self.a._drain(),timeout=2)
        self.assertEqual(self.a.queue.counts,{'uncertain':1,'done':1})
        self.assertEqual(self.a.last_ingress_error,'RuntimeError')

    async def test_link_message_body_and_sender(self):
        events=[]
        async def handler(e): events.append(e);e._gateway_accepted=True
        self.a.handle_message=handler; self.a._bot_id='99'
        u=self.update();u['message']['link']={'type':'reply','sender':{'user_id':99},'message':{'mid':'quoted','text':'quote','attachments':[{'type':'audio'}]}}
        media_path=self.a.state_dir/'media'/'linked.ogg';media_path.parent.mkdir();media_path.write_bytes(b'fixture')
        class Media:
            async def download_attachment(_,a,b): return str(media_path),'audio/ogg'
        self.a.media=Media()
        await self.a.process_update(u)
        e=events[0]
        self.assertEqual(e.reply_to_message_id,'quoted')
        self.assertEqual(e.reply_to_text,'quote')
        self.assertEqual(e.reply_to_author_id,'99')
        self.assertTrue(e.reply_to_is_own_message)
        self.assertEqual(e.message_type.value,'voice')
        self.assertEqual(e.media_urls,[str(media_path)])

    async def test_native_authorization_context(self):
        from dataclasses import replace
        self.a.settings=replace(self.a.settings,allow_channels=True)
        seen=[]
        def check(user,kind,chat,**kw): seen.append((user,kind,chat,kw));return False
        self.a.set_authorization_check(check)
        for native,core in (('dialog','dm'),('chat','group'),('channel','channel')):
            await self.a.process_update(self.update(kind=native))
            self.assertEqual(seen[-1][:3],('7',core,'chat:-9'))
        self.assertIsNone(self.a.projects)

    async def test_native_media_signatures_and_html(self):
        class Media:
            async def upload(_,path,kind): return {'type':kind,'payload':{'token':'fixture'}}
        self.a.media=Media()
        for name,key in (('send_document','file_path'),('send_image_file','image_path'),('send_video','video_path'),('send_voice','audio_path')):
            result=await getattr(self.a,name)(chat_id='chat:-9',**{key:'fixture'},caption='<b>caption</b>',reply_to='parent',metadata={'format':'html'},file_name='safe',custom=True)
            self.assertTrue(result.success)
            body=self.sent[-1][3]
            self.assertEqual(body['link'],{'type':'reply','mid':'parent'})
            self.assertEqual(body['text'],'<b>caption</b>')

    async def test_cache_budget_protects_reader_and_cleans_cancel(self):
        from hermes_max.adapter import MediaCache
        root=self.a.state_dir/'media';root.mkdir()
        cache=MediaCache(root,max_bytes=6,max_age=0)
        first=root/'one';first.write_bytes(b'1234')
        cache.hold(str(first))
        second=root/'two';second.write_bytes(b'5678')
        with self.assertRaises(MediaSecurityError): cache.hold(str(second))
        self.assertTrue(first.exists());self.assertFalse(second.exists())
        cache.release([str(first)]);cache.prune()
        self.assertFalse(first.exists())
        self.a._media_cache=cache
        started=asyncio.Event()
        class Media:
            n=0
            async def download_attachment(_,a,b):
                _.n+=1
                if _.n==2: started.set();await asyncio.Event().wait()
                p=root/'download';p.write_bytes(b'12');return str(p),'image/png'
        self.a.media=Media()
        u=self.update();u['message']['body']['attachments']=[{'type':'image'},{'type':'image'}]
        task=asyncio.create_task(self.a.process_update(u));await started.wait();task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertFalse((root/'download').exists())

    async def test_send_card_binds_actual_mid_and_copied_data(self):
        from hermes_max.interactive import Binding
        seen=[]
        self.a.interactions.register('fixture',lambda i:seen.append(i))
        source=self.a.build_source('chat:-9',user_id='7',chat_type='dm');self.a._canonicalize(source)
        key=self.a._source_session_key(source)
        buttons=[{'label':'Act','namespace':'fixture','action':'delete','data':{'ids':['original']}}]
        original=self.a.client.request
        async def request(*args,**kwargs):
            buttons[0]['data']['ids'][0]='raced'
            return await original(*args,**kwargs)
        self.a.client.request=request
        result=await self.a.send_card('chat:-9','card',actor_id='7',session_key=key,buttons=buttons)
        self.assertTrue(result.success)
        edit=self.sent[-1]
        self.assertEqual(edit[0],'PUT');self.assertEqual(edit[2],{'message_id':'1'})
        payload=edit[3]['attachments'][0]['payload']['buttons'][0][0]['payload']
        u={'update_type':'message_callback','callback':{'user':{'user_id':7,'is_bot':False},'callback_id':'cb','payload':payload},'message':{'recipient':{'chat_id':-9,'chat_type':'dialog'},'body':{'mid':'1'}}}
        await self.a.process_update(u)
        self.assertEqual(seen[0].data['ids'],('original',))
        self.assertEqual(seen[0].binding,Binding('7',key,'chat:-9','1'))
        await self.a.process_update(u);self.assertEqual(len(seen),1)

    async def test_native_final_path_does_not_schedule_unsafe_redelivery(self):
        from gateway.platforms.event import MessageEvent
        source=self.a.build_source('chat:-9',user_id='7',chat_type='dm')
        event=MessageEvent(text='hello',source=source,message_id='inbound')
        async def request(*a,**kw):raise APIError(code='network.uncertain')
        self.a.client.request=request
        with patch('gateway.delivery_ledger.ledger_enabled',return_value=True),patch('gateway.delivery_ledger.record_obligation') as record:
            result,adapter=await self.a.send_final_ledgered(event,self.a._event_session_key(event),'answer',{},reply_to=None)
            self.assertFalse(result.success)
            record.assert_not_called()

    async def test_chat_settings_command_flows_to_native_source(self):
        import json
        settings={'skills':['one','two'],'context':'Shared instructions','cwd':'/advisory-only'}
        await self.a.process_update(self.update('/project chat-settings '+repr(json.dumps(settings))))
        events=[]
        async def handler(event):events.append(event);event._gateway_accepted=True
        self.a.handle_message=handler
        await self.a.process_update(self.update())
        self.assertEqual(events[0].auto_skill,['one','two'])
        self.assertIn('Shared instructions',events[0].channel_prompt)
        self.assertEqual(events[0].metadata['max_project_cwd'],'/advisory-only')

    async def test_native_core_media_delivery_serializes_all_types(self):
        from gateway.platforms.event import MessageEvent
        kinds=[]
        class Media:
            async def upload(_,path,kind):kinds.append(kind);return {'type':kind,'payload':{'token':'fixture'}}
        self.a.media=Media()
        paths=[]
        for ext in ('png','mp4','ogg','txt'):
            p=self.a.state_dir/('out.'+ext);p.write_bytes(b'fixture');paths.append(str(p))
        source=self.a.build_source('chat:-9',user_id='7',chat_type='dm')
        event=MessageEvent(text='hello',source=source)
        results=[]
        await self.a._deliver_media_attachments(event,[(p,p.endswith('ogg')) for p in paths],[],force_document_attachments=False,human_delay=0,metadata={},record_delivery=results.append)
        self.assertTrue(all(r.success for r in results),results)
        self.assertEqual(kinds,['image','video','audio','file'])
        self.assertEqual(len(self.sent),4)

    async def test_unproven_owner_does_not_require_turnrunner_import(self):
        from unittest.mock import patch
        with patch.dict('sys.modules', {'gateway.run_turn_runner': None, 'gateway.run': None}):
            result = await self.a.send_exec_approval('chat:-9', 'echo no-op', 'session')
        self.assertFalse(result.success)

    async def test_native_text_prompt_fallbacks(self):
        self.assertTrue(self.a.supports_exec_approval_buttons())
        # Rendering support never supplies an unproven actor or pending owner.
        self.assertFalse((await self.a.send_exec_approval('chat:-9','echo no-op','session')).success)
        self.assertFalse((await self.a.send_slash_confirm('chat:-9','Title','Message','session','id')).success)
        self.assertTrue((await self.a.send_clarify('chat:-9','Choose',['One','Two'],'id','session')).success)
        self.assertIn('One',self.sent[-1][3]['text'])

    async def test_cache_restart_and_partial_files_remain_protected(self):
        from hermes_max.adapter import MediaCache
        root=self.a.state_dir/'media';root.mkdir()
        first=root/'owned';first.write_bytes(b'1234')
        cache=MediaCache(root,max_bytes=6,max_age=0);cache.hold(str(first))
        cache=MediaCache(root,max_bytes=6,max_age=0)
        partial=root/'stream.part';partial.write_bytes(b'12')
        cache.prune()
        self.assertTrue(first.exists());self.assertTrue(partial.exists())
        cache.release([str(first)]);cache.prune()
        self.assertFalse(first.exists())
        owned=root/'again';owned.write_bytes(b'1')
        cache.hold(str(owned))
        cache.pinned.update(str(root/('p'+str(i))) for i in range(999))
        cache.hold(str(owned))
        self.assertTrue(owned.exists())

    async def test_native_reader_file_survives_until_core_task_finishes(self):
        root=self.a.state_dir/'media';root.mkdir()
        path=root/'owned';path.write_bytes(b'fixture')
        self.a._media_cache.max_age=0
        entered=asyncio.Event();release=asyncio.Event()
        class Media:
            async def download_attachment(_,a,b):return str(path),'image/png'
        self.a.media=Media()
        async def handler(event):entered.set();await release.wait();self.assertTrue(path.exists())
        self.a.set_message_handler(handler)
        u=self.update();u['message']['body']['attachments']=[{'type':'image'}]
        self.assertTrue(await self.a.process_update(u))
        await asyncio.wait_for(entered.wait(),2)
        self.a._media_cache.prune();self.assertTrue(path.exists())
        release.set()
        await asyncio.wait_for(asyncio.gather(*list(self.a._background_tasks)),2)
        self.a._media_cache.prune();self.assertFalse(path.exists())

    async def test_authorization_receives_exact_project_thread(self):
        self.a._state()
        p=self.a.projects.create('chat:-9','7','First');self.a.projects.select('chat:-9','7',p.id)
        seen=[]
        def authorize(user,kind,chat,*,thread_id=None):seen.append(thread_id);return False
        self.a.set_authorization_check(authorize)
        await self.a.process_update(self.update())
        self.assertEqual(seen,[p.thread_id])
        self.a.projects.record_delivery('chat:-9','7','card',p.id)
        second=self.a.projects.create('chat:-9','7','Second');self.a.projects.select('chat:-9','7',second.id)
        await self.a.process_update({'update_type':'message_callback','callback':{'user':{'user_id':7,'is_bot':False},'payload':'x'},'message':{'recipient':{'chat_id':-9,'chat_type':'dialog'},'body':{'mid':'card'}}})
        self.assertEqual(seen[-1],p.thread_id)
        self.assertEqual(self.sent,[])

    async def test_malformed_send_ack_is_terminal(self):
        calls=[]
        async def request(*a,**kw):calls.append(kw);return {'message':{'body':None}}
        self.a.client.request=request
        result=await self.a._send_with_retry('chat:-9','text',base_delay=0)
        self.assertFalse(result.success)
        self.assertTrue(self.a._send_retry_is_final(result))
        self.assertEqual(len(calls),1)

    async def test_explicit_edit_refusal_is_not_success(self):
        async def request(method,path,**kwargs):
            return {'success':False} if method=='PUT' else {'message':{'body':{'mid':'sent'}}}
        self.a.client.request=request
        self.a.interactions.register('fixture',lambda i:None)
        result=await self.a.send_card('chat:-9','card',actor_id='7',session_key='session',buttons=[{'label':'Do','namespace':'fixture','action':'act'}])
        self.assertFalse(result.success)
        self.assertEqual(result.message_id,'sent')
        self.assertFalse((await self.a.edit_message('chat:-9','sent','changed')).success)

    async def test_forwarded_bot_content_does_not_bypass_mention(self):
        from dataclasses import replace
        self.a.settings=replace(self.a.settings,require_mention=True)
        self.a._bot_id='99';seen=[]
        async def handler(event):seen.append(event);event._gateway_accepted=True
        self.a.handle_message=handler
        u=self.update(kind='chat');u['message']['link']={'type':'forward','sender':{'user_id':99},'message':{'mid':'old','text':'from bot'}}
        await self.a.process_update(u)
        self.assertEqual(seen,[])

    async def test_core_retry_never_replays_partial_or_uncertain(self):
        for fail_at in (1, 2):
            calls=[]
            async def request(method,path,params=None,json=None):
                calls.append(json)
                if len(calls)==fail_at:
                    raise APIError(code='uncertain')
                return {'message':{'body':{'mid':'first'}}}
            self.a.client.request=request
            result=await self.a._send_with_retry('chat:-9','x'*5000,base_delay=0)
            self.assertFalse(result.success)
            self.assertEqual(len(calls),fail_at)
            self.assertTrue(self.a._send_retry_is_final(result))
            if fail_at==2:
                self.assertTrue(self.a._is_partial_delivery(result))

"""MAX shared sources survive real durable commit/claim/restore and final delivery."""
import asyncio
import unittest
from dataclasses import replace
import test_comment_native_authority as fixture


class SharedNativeAuthority(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.CommentNativeAuthority.asyncSetUp
    prepare = fixture.CommentNativeAuthority.prepare
    dispatch = fixture.CommentNativeAuthority.dispatch
    claim_update = fixture.CommentNativeAuthority.claim_update
    ready_request = fixture.CommentNativeAuthority.ready_request
    question = fixture.CommentNativeAuthority.question
    keyboard = fixture.CommentNativeAuthority.keyboard
    click = fixture.CommentNativeAuthority.click
    prepare_authority = fixture.CommentNativeAuthority.prepare_authority

    async def test_native_restored_shared_authors_context_and_settled_egress_ignore_selection_changes(self):
        await self.prepare_authority()
        for platform in self.runner.config.platforms.values():
            if 'group_allow_from' in platform.extra:
                platform.extra['group_allow_from'] = ['71', '72']
        self.max.settings = replace(self.max.settings, allowed_users=frozenset({'71', '72'}),
            allowed_chats=frozenset({'-9'}), require_mention=False, project_chats=frozenset({'-9'}),
            shared_project_chats=frozenset({'-9'}))
        store = self.max.projects
        p = store.create('chat:-9', 'shared', 'Home', context='Home context', skills=['hermes-agent'])
        q = store.create('chat:-9', 'shared', 'Other')
        for actor in ('71', '72'):
            store.selected_shared('chat:-9', actor, p.id)
        self.originals.clear(); self.restored.clear(); self.commits.clear(); self.calls.clear()
        async def remote(method, path, params=None, json=None):
            self.calls.append((method, path, params, json))
            if (method, path) == ('POST', '/chats/-9/actions'):
                return {'success': True}
            self.assertEqual((method, path), ('POST', '/messages'))
            return {'message': {'body': {'mid': 'sent-' + str(len(self.calls))}}}
        self.max.client = type('Remote', (), {'request': staticmethod(remote)})()
        keys = []
        async def model_boundary(event):
            self.restored.append(event)
            keys.append(self.max._event_session_key(event))
            self.assertTrue(event.source.shared_session)
            self.assertEqual(event.channel_prompt, 'Home context')
            self.assertEqual(event.auto_skill, ['hermes-agent'])
            return 'Reply ' + event.text
        self.runner._handle_message = model_boundary
        from gateway.session_ingress_context import native_callback
        async def admit(event):
            self.originals.append(event)
            event._on_commit = lambda: self.commits.append(event.message_id)
            with native_callback(self.runner, event, self.home):
                await self.runner._hm_pre_gateway_dispatch_hook(event, event.source)
                await self.authority.admit_native(event)
            store.selected_shared('chat:-9', event.source.user_id, q.id)
            event.source.thread_id = q.thread_id
            event.text = 'mutated after commit'
        self.max.set_message_handler(admit)
        for actor in (71, 72):
            await self.max.process_update({'update_type': 'message_created', 'timestamp': actor,
                'message': {'sender': {'user_id': actor, 'is_bot': False},
                    'recipient': {'chat_id': -9, 'chat_type': 'chat'},
                    'body': {'mid': 'input-' + str(actor), 'text': 'hello' + str(actor)}}})
            tasks = list(self.max._session_tasks.values())
            if tasks: await asyncio.gather(*tasks)
            tasks = [s.task for s in self.authority.sessions.values() if s.task]
            if tasks: await asyncio.gather(*tasks)
        self.assertEqual(len(self.restored), 2)
        self.assertEqual(keys[0], keys[1])
        self.assertEqual([e.source.user_id for e in self.restored], ['71', '72'])
        self.assertEqual(self.commits, ['input-71', 'input-72'])
        self.assertTrue(all(e.source.thread_id == p.thread_id for e in self.restored))
        messages = [c for c in self.calls if c[1] == '/messages']
        self.assertEqual(len(messages), 2)
        for call, actor in zip(messages, (71, 72)):
            self.assertEqual(call[2], {'chat_id': -9})
            self.assertEqual(call[3]['text'], 'Reply hello' + str(actor) + '\n\n' + p.hashtag)
            self.assertEqual(call[3]['link']['mid'], 'input-' + str(actor))

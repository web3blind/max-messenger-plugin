"""Real native commit/claim/restore to comment egress; only HTTP/model are fake."""
import asyncio
import unittest
from dataclasses import replace
import test_native_prompt_authority as authority_fixture


class CommentNativeAuthority(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # This fixture explicitly permits the existing owner in native channel/
        # group policy before constructing the adapter. Do not stub authorization.
        from unittest.mock import patch
        from gateway.config import load_gateway_config
        def configured_fixture(*args, **kwargs):
            config = load_gateway_config(*args, **kwargs)
            for key, platform in config.platforms.items():
                if getattr(key, 'value', key) == 'max':
                    platform.extra['group_allow_from'] = ['71']
            return config
        with patch('gateway.config.load_gateway_config', side_effect=configured_fixture):
            await authority_fixture.NativeAuthority.asyncSetUp(self)
    prepare = authority_fixture.NativeAuthority.prepare
    dispatch = authority_fixture.NativeAuthority.dispatch
    claim_update = authority_fixture.NativeAuthority.claim_update
    ready_request = authority_fixture.NativeAuthority.ready_request
    question = authority_fixture.NativeAuthority.question
    keyboard = authority_fixture.NativeAuthority.keyboard
    click = authority_fixture.NativeAuthority.click
    prepare_authority = authority_fixture.NativeAuthority.prepare_authority

    async def test_two_post_committed_sources_keep_context_and_egress_after_original_mutation(self):
        await self.prepare_authority()
        from hermes_max.comment_threads import parse_comment_chats
        posts = parse_comment_chats([{'chat_id': -9, 'posts': [
            {'post_id': 'mid.post1', 'name': 'Infra', 'allowed_users': [71],
             'skills': ['coding'], 'prompt': 'Infra fixture'},
            {'post_id': 'mid.post2', 'name': 'Other', 'allowed_users': [71],
             'skills': ['hermes-agent'], 'prompt': 'Other fixture'}]}])
        self.max.settings = replace(self.max.settings, comment_chats=posts)
        self.originals.clear(); self.restored.clear(); self.commits.clear(); self.calls.clear()
        remote_messages = {}
        async def remote(method, path, params=None, json=None):
            self.calls.append((method, path, params, json))
            if method == 'POST':
                self.assertTrue(path.startswith('/messages/mid.post'))
                self.assertTrue(path.endswith('/comments'))
                parent = path.split('/')[2]
                mid = 'mid.sent' + str(len(remote_messages))
                m = {'recipient': {'chat_id': -9, 'chat_type': 'chat', 'post_id': parent},
                     'body': {'mid': mid, 'text': json['text']},
                     'sender': {'user_id': 100, 'is_bot': True}}
                remote_messages[(parent, mid)] = m
                return {'message': m}
            self.assertEqual(method, 'GET')
            parts = path.split('/')
            return remote_messages[(parts[2], parts[4])]
        self.max.client = type('Remote', (), {'request': staticmethod(remote)})()
        keys = []
        async def model_boundary(event):
            self.restored.append(event)
            keys.append(self.max._event_session_key(event))
            from gateway.turn_context import TurnContext
            from gateway.run_turn_runner import TurnRunner
            ctx = TurnContext(source=event.source, session_key=keys[-1],
                inbound_message_id=event.message_id, message=event.text,
                _status_adapter=self.max, _status_chat_id=event.source.chat_id,
                _loop_for_step=asyncio.get_running_loop(), _run_still_current=lambda: True)
            turn = TurnRunner(self.runner, ctx)
            metadata = self.runner._thread_metadata_for_source(turn._ctx.source)
            self.assertEqual(metadata['thread_id'], event.source.thread_id)
            # Return the fake model result: native settle/deliver_response must
            # perform the actual final send, including its real reply metadata.
            return 'Reply ' + event.text
        self.runner._handle_message = model_boundary
        from gateway.session_ingress_context import native_callback
        async def admit(event):
            self.originals.append(event)
            event._on_commit = lambda: self.commits.append(event.message_id)
            with native_callback(self.runner, event, self.home):
                await self.runner._hm_pre_gateway_dispatch_hook(event, event.source)
                await self.authority.admit_native(event)
            event.text = 'mutated after commit'
            event.source.thread_id = 'max-comment-v1-mid.foreign'
        self.max.set_message_handler(admit)
        for index in (1, 2):
            remote_messages[('mid.post'+str(index), 'mid.input'+str(index))] = {
                'recipient': {'chat_id': -9, 'chat_type': 'chat', 'post_id': 'mid.post'+str(index)},
                'body': {'mid': 'mid.input'+str(index), 'text': 'hello'+str(index)}}
            await self.max.process_update({'update_type': 'comment_created', 'timestamp': 1000+index,
                'message': {'sender': {'user_id': 71, 'is_bot': False},
                    'recipient': {'chat_id': -9, 'chat_type': 'chat', 'post_id': 'mid.post'+str(index)},
                    'body': {'mid': 'mid.input'+str(index), 'text': 'hello'+str(index)}}})
            tasks = list(self.max._session_tasks.values())
            if tasks: await asyncio.gather(*tasks)
            tasks = [live.task for live in self.authority.sessions.values() if live.task]
            if tasks: await asyncio.gather(*tasks)
        self.assertEqual(len(self.restored), 2)
        self.assertEqual(len(set(keys)), 2)
        self.assertEqual(self.commits, ['mid.input1', 'mid.input2'])
        for index, event in enumerate(self.restored, 1):
            self.assertIsNot(event.source, self.originals[index-1].source)
            self.assertEqual(event.source.thread_id, 'max-comment-v1-mid.post'+str(index))
            self.assertEqual(event.text, 'hello'+str(index))
            self.assertEqual(event.channel_prompt, 'Infra fixture' if index == 1 else 'Other fixture')
            self.assertEqual(event.auto_skill, ['coding'] if index == 1 else ['hermes-agent'])
            self.assertFalse(event.metadata)
        self.assertEqual([c[1] for c in self.calls if c[0] == 'POST'],
            ['/messages/mid.post1/comments', '/messages/mid.post2/comments'])
        self.assertFalse(any(c[1] == '/messages' for c in self.calls))

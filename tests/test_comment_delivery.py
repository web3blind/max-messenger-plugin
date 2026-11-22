import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import httpx
from hermes_max.client import Client


class CommentDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        self.messages = {}
        self.response_hook = None
        from hermes_max.comment_threads import CommentPost
        self.post = CommentPost('-9', 'mid.post', 'fixture', frozenset({'7'}), (), '')
        self.client = Client('fixture', transport=httpx.MockTransport(self.http), retries=2,
                             retry_delay=0, rate_limit=30)
        self.addAsyncCleanup(self.client.close)
        self.adapter = SimpleNamespace(state_dir=Path(self.tmp.name), client=self.client,
                                       settings=SimpleNamespace(comment_chats=(self.post,), allowed_users=frozenset({'7'})),
                                       connect_store=None, _is_sender_authorized=lambda *args, **kwargs: True)

    def http(self, request):
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, dict(request.url.params), body))
        if self.response_hook:
            response = self.response_hook(request)
            if response is not None:
                return response
        if request.method == 'POST':
            mid = 'mid.c' + str(len(self.messages) + 1)
            message = {'recipient': {'chat_id': -9, 'chat_type': 'channel', 'post_id': 'mid.post'},
                       'body': {'mid': mid, 'text': body['text']}}
            self.messages[mid] = message
            return httpx.Response(200, json={'message': message})
        if request.method == 'GET':
            return httpx.Response(200, json=self.messages[request.url.path.rsplit('/', 1)[-1]])
        if request.method == 'PUT':
            mid = request.url.params['comment_id']
            self.messages[mid]['body']['text'] = body['text']
            return httpx.Response(200, json={'success': True})
        raise AssertionError('Unexpected HTTP operation')

    async def send(self, text='hello', **kwargs):
        from hermes_max.comment_delivery import send_comment
        return await send_comment(self.adapter, 'chat:-9', self.post.thread_id, text,
                                  kwargs.pop('attachments', []), kwargs.pop('reply_to', None),
                                  kwargs.pop('metadata', {'format': 'plain'}))

    async def test_html_and_markdown_links_are_visible_plain_text(self):
        for source, fmt, expected in [
            ('<b>Hi</b> <a href="https://x.test/a_b?q=1&amp;x=2">link</a>', 'html',
             'Hi link (https://x.test/a_b?q=1&x=2)'),
            ('**Hi** [link](https://x.test/a_b) https://x.test/a_b_c', 'markdown',
             'Hi link (https://x.test/a_b) https://x.test/a_b_c'),
            ('[https://x.test/a_b_c](https://dest.test/q_r_s)', 'markdown',
             'https://x.test/a_b_c (https://dest.test/q_r_s)'),
        ]:
            result = await self.send(source, metadata={'format': fmt})
            self.assertTrue(result.success)
            self.assertEqual(self.calls[-2][3], {'text': expected})

    async def test_same_parent_reply_is_read_before_post(self):
        self.messages['mid.reply'] = {'recipient': {'chat_id': -9, 'chat_type': 'channel', 'post_id': 'mid.post'},
                                      'body': {'mid': 'mid.reply', 'text': 'original'}}
        result = await self.send(reply_to='mid.reply')
        self.assertTrue(result.success)
        self.assertEqual([c[0] for c in self.calls], ['GET', 'POST', 'GET'])
        self.assertEqual(self.calls[1][3]['link'], {'type': 'reply', 'mid': 'mid.reply'})

    async def test_foreign_reply_refuses_without_send(self):
        self.messages['mid.reply'] = {'recipient': {'chat_id': -9, 'chat_type': 'channel', 'post_id': 'mid.other'},
                                      'body': {'mid': 'mid.reply', 'text': 'original'}}
        result = await self.send(reply_to='mid.reply')
        self.assertFalse(result.success)
        self.assertFalse(result.retryable)
        self.assertEqual([c[0] for c in self.calls], ['GET'])

    async def test_unsupported_payload_metadata_has_no_network_effects(self):
        for kwargs in [
            {'attachments': [{'type': 'inline_keyboard'}]},
            {'metadata': {'link': {'type': 'forward', 'mid': 'mid.x'}}},
            {'metadata': {'mentions': ['7']}},
            {'metadata': {'thread_id': 'max-comment-v1-mid.other'}},
        ]:
            result = await self.send(**kwargs)
            self.assertFalse(result.success)
            self.assertTrue(result.raw_response['max_terminal'])
        self.assertEqual(self.calls, [])

    async def test_edit_uses_durable_parent_and_verifies_after_put(self):
        from hermes_max.comment_delivery import edit_comment
        result = await self.send()
        # A fresh adapter has no in-memory delivery cache.
        adapter = SimpleNamespace(**vars(self.adapter))
        edited = await edit_comment(adapter, 'chat:-9', result.message_id, '**updated**')
        self.assertTrue(edited.success)
        self.assertEqual(self.calls[-2], ('PUT', '/messages/mid.post/comments',
                                          {'comment_id': 'mid.c1'}, {'text': 'updated'}))
        self.assertEqual(self.calls[-1][0], 'GET')

    async def test_edit_unknown_returns_none_but_wrong_channel_and_expired_refuse(self):
        from hermes_max.comment_delivery import edit_comment
        self.assertIsNone(await edit_comment(self.adapter, 'chat:-9', 'mid.unknown', 'hello'))
        sent = await self.send()
        self.calls.clear()
        wrong = await edit_comment(self.adapter, 'chat:-10', sent.message_id, 'no')
        self.assertFalse(wrong.success)
        with closing(sqlite3.connect(self.adapter.state_dir / 'comment-delivery.sqlite3')) as db:
            db.execute('UPDATE deliveries SET created=1')
            db.commit()
        expired = await edit_comment(self.adapter, 'chat:-9', sent.message_id, 'no')
        self.assertFalse(expired.success)
        self.assertEqual(self.calls, [])

    async def test_invalid_routes_and_disallowed_owners_have_no_side_effects(self):
        from hermes_max.comment_delivery import is_comment_lane, send_comment
        self.assertTrue(is_comment_lane('max-comment-v1-'))
        self.assertFalse(is_comment_lane('prefix-max-comment-v1-mid.post'))
        for base, thread in [('chat:-10', self.post.thread_id), ('user:7', self.post.thread_id),
                             ('chat:-9', 'max-comment-v1-../escape'), ('chat:-9', 'max-project-abc'),
                             ('chat:-9', 'max-comment-v1-mid.unknown')]:
            result = await send_comment(self.adapter, base, thread, 'no', [], None, {})
            self.assertFalse(result.success)
            self.assertFalse(result.retryable)
        self.adapter.settings.allowed_users = frozenset()
        self.assertFalse((await self.send()).success)
        self.adapter.settings.allowed_users = frozenset({'7'})
        self.adapter._is_sender_authorized = lambda *args, **kwargs: False
        self.assertFalse((await self.send()).success)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.adapter.state_dir / 'comment-delivery.sqlite3').exists())

    async def test_uncertain_second_post_preserves_partial_ids_without_replay(self):
        def fail_second(request):
            if request.method == 'POST' and self.messages:
                raise httpx.ReadError('private transport details', request=request)
        self.response_hook = fail_second
        result = await self.send('x' * 8001)
        self.assertFalse(result.success)
        self.assertEqual(result.message_id, 'mid.c1')
        self.assertEqual(result.raw_response['delivered_ids'], ['mid.c1'])
        self.assertTrue(result.raw_response['ambiguous'])
        self.assertFalse(result.retryable)
        self.assertEqual([c[0] for c in self.calls], ['POST', 'GET', 'POST'])
        self.assertNotIn('private transport', result.error)

    async def test_malformed_ack_is_terminal_without_readback_or_replay(self):
        self.response_hook = lambda request: httpx.Response(200, json={'message': {'body': {'mid': '../bad'}}})
        result = await self.send()
        self.assertFalse(result.success)
        self.assertTrue(result.raw_response['ambiguous'])
        self.assertEqual([c[0] for c in self.calls], ['POST'])

    async def test_readback_must_match_channel_parent_mid_and_text(self):
        for recipient, body in [
            ({'chat_id': -10, 'chat_type': 'channel', 'post_id': 'mid.post'}, {'mid': 'mid.c1', 'text': 'hello'}),
            ({'chat_id': -9, 'chat_type': 'channel', 'post_id': 'mid.other'}, {'mid': 'mid.c1', 'text': 'hello'}),
            ({'chat_id': -9, 'chat_type': 'channel', 'post_id': 'mid.post'}, {'mid': 'mid.foreign', 'text': 'hello'}),
            ({'chat_id': -9, 'chat_type': 'channel', 'post_id': 'mid.post'}, {'mid': 'mid.c1', 'text': 'changed'}),
        ]:
            self.messages.clear()
            self.calls.clear()
            self.response_hook = lambda req: httpx.Response(200, json={'recipient': recipient, 'body': body}) if req.method == 'GET' else None
            result = await self.send()
            self.assertFalse(result.success)
            self.assertTrue(result.raw_response['max_terminal'])
            self.assertTrue(result.raw_response['ambiguous'])
            self.assertEqual(result.raw_response['delivered_ids'], ['mid.c1'])
            self.assertEqual([c[0] for c in self.calls], ['POST', 'GET'])
        with closing(sqlite3.connect(self.adapter.state_dir / 'comment-delivery.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)

    async def test_edit_refuses_revoked_route_and_oversize_before_put(self):
        from hermes_max.comment_delivery import edit_comment
        sent = await self.send()
        self.calls.clear()
        self.assertFalse((await edit_comment(self.adapter, 'chat:-9', sent.message_id, 'x' * 4001)).success)
        self.adapter.settings.comment_chats = ()
        self.assertFalse((await edit_comment(self.adapter, 'chat:-9', sent.message_id, 'no')).success)
        self.assertEqual(self.calls, [])

    async def test_edit_readback_mismatch_is_terminal_no_ordinary_put(self):
        from hermes_max.comment_delivery import edit_comment
        sent = await self.send()
        self.calls.clear()
        def mismatch(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'recipient': {'chat_id': -9, 'chat_type': 'channel', 'post_id': 'mid.post'},
                                                 'body': {'mid': sent.message_id, 'text': 'not updated'}})
        self.response_hook = mismatch
        result = await edit_comment(self.adapter, 'chat:-9', sent.message_id, 'updated')
        self.assertFalse(result.success)
        self.assertTrue(result.raw_response['max_terminal'])
        self.assertFalse(result.retryable)
        self.assertEqual([c[0] for c in self.calls], ['PUT', 'GET'])
        self.assertTrue(all(c[1].startswith('/messages/mid.post/comments') for c in self.calls))

    async def test_recheck_authority_between_chunks_preserves_completed_ids(self):
        def revoke(request):
            if request.method == 'GET':
                self.adapter._is_sender_authorized = lambda *args, **kwargs: False
        self.response_hook = revoke
        result = await self.send('x' * 8000)
        self.assertFalse(result.success)
        self.assertEqual(result.raw_response['delivered_ids'], ['mid.c1'])
        self.assertEqual([c[0] for c in self.calls], ['POST', 'GET'])

    async def test_symlink_store_is_refused_before_post(self):
        target = self.adapter.state_dir / 'other.sqlite3'
        target.write_text('untouched')
        (self.adapter.state_dir / 'comment-delivery.sqlite3').symlink_to(target)
        result = await self.send()
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertEqual(target.read_text(), 'untouched')

    async def test_private_provenance_is_bounded(self):
        await self.send()
        path = self.adapter.state_dir / 'comment-delivery.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            db.executemany('INSERT INTO deliveries VALUES (?,?,?,?)',
                           [(f'mid.old{i}', 'chat:-9', 'mid.post', 1) for i in range(2000)])
            db.commit()
        self.assertTrue((await self.send('fresh')).success)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 2000)
            self.assertIsNotNone(db.execute('SELECT 1 FROM deliveries WHERE comment_id=?', ('mid.c2',)).fetchone())

    async def test_plain_chunks_are_read_back_and_private_provenance_survives(self):
        result = await self.send('x' * 4001)
        self.assertTrue(result.success)
        self.assertEqual(result.continuation_message_ids, ('mid.c1',))
        self.assertEqual(result.message_id, 'mid.c2')
        self.assertEqual([c[0] for c in self.calls], ['POST', 'GET', 'POST', 'GET'])
        self.assertEqual([len(c[3]['text']) for c in self.calls if c[0] == 'POST'], [4000, 1])
        self.assertTrue(all(set(c[3]) == {'text'} for c in self.calls if c[0] == 'POST'))
        path = self.adapter.state_dir / 'comment-delivery.sqlite3'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(path)) as db:
            rows = db.execute('SELECT channel_id,post_id,comment_id FROM deliveries').fetchall()
            self.assertEqual(rows, [('chat:-9', 'mid.post', 'mid.c1'), ('chat:-9', 'mid.post', 'mid.c2')])
            self.assertNotIn('xxxxx', str(db.execute('SELECT * FROM deliveries').fetchall()))

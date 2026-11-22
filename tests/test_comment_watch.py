import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from gateway.config import PlatformConfig
from hermes_max.adapter import MaxAdapter
from hermes_max.config import Settings


def created(kind='comment_created', *, chat=-9, actor=7, post='mid.post1'):
    sender = {'user_id': actor, 'is_bot': False} if actor is not None else None
    return {'update_type': kind, 'timestamp': 1234, 'message': {
        'sender': sender, 'recipient': {'chat_id': chat, 'chat_type': 'chat', 'post_id': post},
        'body': {'mid': 'mid.comment1', 'text': 'not-for-metadata',
                 'attachments': [{'type': 'location', 'latitude': 12.3, 'longitude': 45.6}]}}}


class CommentWatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from gateway.platform_registry import PlatformEntry, platform_registry
        platform_registry.register(PlatformEntry('max','MAX',MaxAdapter,lambda:True))

    async def test_native_ingress_records_allowed_channel_without_admitting_conversation(self):
        from hermes_max.ingress import Queue
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = PlatformConfig(token='fixture', extra={'comment_watch_chats': [-9]})
            adapter = MaxAdapter(cfg, state_dir=root)
            adapter.handle_message = AsyncMock()
            queue = Queue(root/'ingress.sqlite3')
            try:
                queue.admit(created())
                self.assertEqual(await queue.deliver(adapter.process_update), 1)
                adapter.handle_message.assert_not_awaited()
                self.assertEqual(queue.counts, {'done': 1})
                with closing(sqlite3.connect(root/'comment-watch.sqlite3')) as db:
                    row = db.execute('SELECT kind,channel_id,post_id,comment_id,actor_id FROM observations').fetchone()
                    self.assertEqual(row, ('comment_created','-9','mid.post1','mid.comment1','7'))
                    all_text = str(db.execute('SELECT * FROM observations').fetchall())
                    self.assertNotIn('not-for-metadata', all_text)
                    self.assertNotIn('latitude', all_text)
            finally:
                queue.close()

    async def test_disabled_foreign_and_malformed_events_do_not_create_store(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for watched, event in [([],created()),([-9],created(chat=-10)),([-9],created(post='../unsafe'))]:
                a = MaxAdapter(PlatformConfig(token='fixture',extra={'comment_watch_chats':watched}),state_dir=root)
                a.handle_message = AsyncMock()
                self.assertTrue(await a.process_update(event))
                a.handle_message.assert_not_awaited()
                self.assertFalse((root/'comment-watch.sqlite3').exists())

    async def test_anonymous_edit_remove_and_duplicate_are_metadata_only(self):
        from hermes_max.comment_watch import observe_comment
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            observe_comment(created(actor=None), frozenset({'-9'}), root)
            observe_comment(created(actor=None), frozenset({'-9'}), root)
            observe_comment(created('comment_edited'), frozenset({'-9'}), root)
            observe_comment({'update_type':'comment_removed','timestamp':1235,
                             'chat_id':-9,'post_id':'mid.post1','message_id':'mid.comment1','user_id':7},
                            frozenset({'-9'}), root)
            with closing(sqlite3.connect(root/'comment-watch.sqlite3')) as db:
                rows = db.execute('SELECT kind,actor_id FROM observations ORDER BY rowid').fetchall()
                self.assertEqual(rows,[('comment_created',None),('comment_edited','7'),('comment_removed','7')])

    async def test_expected_subscription_types_are_explicit_opt_in(self):
        from hermes_max.comment_watch import subscription_events
        base = Settings.from_platform(PlatformConfig(token='fixture',extra={}))
        enabled = Settings.from_platform(PlatformConfig(token='fixture',extra={'comment_watch_chats':[-9]}))
        self.assertEqual(subscription_events(base), ['message_created','message_edited','message_callback','bot_started'])
        self.assertEqual(subscription_events(enabled),subscription_events(base)+['comment_created','comment_edited','comment_removed'])
        with self.assertRaises(ValueError):
            Settings.from_platform(PlatformConfig(token='fixture',extra={'comment_watch_chats':'-9'}))

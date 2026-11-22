"""Durable admission and replay contract (synthetic MAX events)."""
import asyncio
import os
import tempfile
import unittest
from hermes_max.ingress import Queue, QueueFull, IngressError


def message(text='hello', revision=1, kind='message_created'):
    return {'update_type': kind, 'timestamp': revision,
            'message': {'body': {'mid': 'm1', 'text': text}}}


class IngressTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'ingress.db')
        self.queue = Queue(self.path)

    def tearDown(self):
        self.queue.close()
        self.tmp.cleanup()

    def test_second_owner_cannot_recover_active_deliveries(self):
        with self.assertRaises(IngressError):
            other = Queue(self.path)
            other.close()

    async def test_storage_failure_rolls_back_marker_and_receipts(self):
        import sqlite3
        from contextlib import closing
        self.queue.admit_batch([], 3)
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("CREATE TRIGGER fail_cursor BEFORE INSERT ON cursor BEGIN SELECT RAISE(ABORT, 'full'); END")
        with self.assertRaises(IngressError):
            self.queue.admit_batch([message()], 4)
        self.assertEqual(self.queue.marker, 3)
        self.assertEqual(self.queue.counts, {})

    async def test_completed_receipt_retains_dedupe_without_message_content(self):
        import sqlite3
        from contextlib import closing
        self.queue.admit(message('private message'))
        async def accept(update):
            return True
        await self.queue.deliver(accept)
        with closing(sqlite3.connect(self.path)) as db:
            payload = db.execute("SELECT payload FROM receipts WHERE state='done'").fetchone()[0]
        self.assertEqual(payload, '')
        self.queue.admit(message('private message'))
        self.assertEqual(await self.queue.deliver(accept), 0)

    async def test_pending_restart_and_edit_revision_dedup(self):
        self.assertTrue(self.queue.admit(message()))
        self.queue.close()
        self.queue = Queue(self.path)
        self.assertTrue(self.queue.admit(message()))
        self.queue.admit(message('edited', 2, 'message_edited'))
        seen = []
        async def accept(update):
            seen.append(update)
            return True
        await self.queue.deliver(accept)
        self.assertEqual([u['message']['body']['text'] for u in seen], ['hello', 'edited'])
        self.queue.close()
        self.queue = Queue(self.path)
        self.queue.admit(message())
        await self.queue.deliver(accept)
        self.assertEqual(len(seen), 2)

    async def test_marker_rolls_back_whole_batch_on_overload(self):
        self.queue.close()
        self.queue = Queue(self.path, max_pending=1)
        self.queue.admit_batch([], 4)
        with self.assertRaises(QueueFull):
            self.queue.admit_batch([message(), message('other', 2)], 5)
        self.assertEqual(self.queue.marker, 4)
        self.queue.close()
        self.queue = Queue(self.path, max_pending=1)
        self.assertEqual(self.queue.marker, 4)
        self.assertTrue(self.queue.admit(message('other', 2)))

    async def test_cancelled_command_is_uncertain_and_never_replayed(self):
        for update in [message('/new'), {'update_type': 'message_callback', 'callback': {'callback_id': 'c1'}}]:
            self.queue.admit(update)
            started = asyncio.Event()
            async def blocked(event):
                started.set()
                await asyncio.Event().wait()
            task = asyncio.create_task(self.queue.deliver(blocked))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.queue.close()
            self.queue = Queue(self.path)
            async def forbidden(event):
                self.fail('uncertain operation replayed')
            await self.queue.deliver(forbidden)
        self.assertEqual(self.queue.counts.get('uncertain'), 2)

    async def test_false_is_bounded_and_backpressure_includes_failed(self):
        self.queue.close()
        self.queue = Queue(self.path, max_pending=1)
        self.queue.admit(message('/status'))
        attempts = []
        async def reject(update):
            attempts.append(update)
            return False
        self.assertEqual(await self.queue.deliver(reject), 0)
        await self.queue.deliver(reject)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.queue.counts, {'failed': 1})
        with self.assertRaises(QueueFull):
            self.queue.admit(message('another', 2))
        self.assertTrue(self.queue.admit(message('/status')))

    async def test_reopen_started_receipt_fails_closed(self):
        # Simulates a power-loss boundary AFTER durable started, BEFORE completion.
        import sqlite3
        self.queue.admit(message('/new'))
        from contextlib import closing
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("UPDATE receipts SET state='started'")
        self.queue.close()
        self.queue = Queue(self.path)
        seen = []
        async def accept(update):
            seen.append(update)
            return True
        await self.queue.deliver(accept)
        self.assertEqual(seen, [])
        self.assertEqual(self.queue.counts, {'uncertain': 1})

    async def test_exceptions_do_not_replay_and_do_not_leak_payload(self):
        self.queue.admit(message('/delete'))
        async def broken(update):
            raise RuntimeError('host failed')
        with self.assertRaises(RuntimeError):
            await self.queue.deliver(broken)
        self.assertEqual(self.queue.counts, {'uncertain': 1})

    async def test_concurrent_deliver_serializes(self):
        self.queue.admit(message())
        seen = []
        async def accept(update):
            await asyncio.sleep(0)
            seen.append(update)
            return True
        counts = await asyncio.gather(self.queue.deliver(accept), self.queue.deliver(accept))
        self.assertEqual(sum(counts), 1)
        self.assertEqual(len(seen), 1)

    async def test_marker_rolls_back_on_invalid_update(self):
        self.queue.admit_batch([], 3)
        with self.assertRaises(ValueError):
            self.queue.admit_batch([message(), []], 4)
        self.assertEqual(self.queue.marker, 3)
        seen = []
        async def accept(update):
            seen.append(update)
            return True
        await self.queue.deliver(accept)
        self.assertEqual(seen, [])

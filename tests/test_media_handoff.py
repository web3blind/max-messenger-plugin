"""Media ownership through the installed core's real self-requeue path."""
import asyncio
import unittest
from unittest.mock import patch

import test_adapter
from hermes_max.adapter import MaxAdapter


class MediaHandoffTests(unittest.IsolatedAsyncioTestCase):
    a: MaxAdapter
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    update = test_adapter.AdapterTests.update

    async def prepare_media(self):
        root = self.a.state_dir / 'media'
        root.mkdir()
        path = root / 'handoff.png'
        path.write_bytes(b'fixture')
        self.a._media_cache.max_age = 0

        class Media:
            async def download_attachment(_, attachment, budget):
                return str(path), 'image/png'

        self.enterContext(patch.object(self.a, 'media', Media()))
        self.addAsyncCleanup(self.stop_readers)
        return path

    async def stop_readers(self):
        for task in list(self.a._background_tasks):
            task.cancel()
        await asyncio.gather(*list(self.a._background_tasks), return_exceptions=True)

    async def wait_idle(self):
        while self.a._background_tasks:
            await asyncio.wait_for(asyncio.gather(*list(self.a._background_tasks),
                                                  return_exceptions=True), 3)

    async def admit_image(self):
        update = self.update()
        update['message']['body']['attachments'] = [{'type': 'image'}]
        self.assertTrue(await self.a.process_update(update))

    async def test_native_self_requeue_keeps_file_until_final_reader_finishes(self):
        path = await self.prepare_media()
        second = asyncio.Event()
        finish = asyncio.Event()
        readers = []

        async def handler(event):
            readers.append(asyncio.current_task())
            if len(readers) == 1:
                self.a._pending_messages[self.a._event_session_key(event)] = event
            else:
                second.set()
                await finish.wait()

        self.a.set_message_handler(handler)
        await self.admit_image()
        await asyncio.wait_for(second.wait(), 3)
        await asyncio.wait_for(readers[0], 3)
        self.a._media_cache.prune()
        self.assertTrue(path.exists(), 'first completion unlinked the active second reader')
        self.assertIn(str(path), self.a._media_cache.pinned)
        finish.set()
        await self.wait_idle()
        self.assertNotIn(str(path), self.a._media_cache.pinned)
        self.assertFalse(path.exists())

    async def test_multiple_native_handoffs_protect_backoff_and_final_reader(self):
        path = await self.prepare_media()
        entered = [asyncio.Event() for _ in range(4)]
        advance = [asyncio.Event() for _ in range(4)]
        calls = []

        async def handler(event):
            index = len(calls)
            calls.append(event)
            entered[index].set()
            await advance[index].wait()
            if index < 3:
                self.a._pending_messages[self.a._event_session_key(event)] = event

        self.a.set_message_handler(handler)
        await self.admit_image()
        for index in range(4):
            await asyncio.wait_for(entered[index].wait(), 3)
            self.a._media_cache.prune()
            self.assertTrue(path.exists())
            self.assertIn(str(path), self.a._media_cache.pinned)
            if index < 3:
                current = self.a._session_tasks[self.a._event_session_key(calls[index])]
                advance[index].set()
                await asyncio.wait_for(current, 3)
                # Second/third self-bounces use the core's real backoff queue.
                self.a._media_cache.prune()
                self.assertTrue(path.exists(), 'file lost between readers')
        advance[-1].set()
        await self.wait_idle()
        self.assertEqual(len(calls), 4)
        self.assertFalse(self.a._media_cache.pinned)
        self.assertFalse(self.a._media_readers)
        self.assertFalse(path.exists())

    async def test_cancel_active_handoff_releases_only_when_reader_exits(self):
        path = await self.prepare_media()
        second = asyncio.Event()
        cancelling = asyncio.Event()
        finish_cancel = asyncio.Event()
        calls = []

        async def handler(event):
            calls.append(event)
            if len(calls) == 1:
                self.a._pending_messages[self.a._event_session_key(event)] = event
                return
            second.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelling.set()
                await finish_cancel.wait()

        self.a.set_message_handler(handler)
        await self.admit_image()
        await asyncio.wait_for(second.wait(), 3)
        task = self.a._session_tasks[self.a._event_session_key(calls[-1])]
        task.cancel()
        await asyncio.wait_for(cancelling.wait(), 3)
        self.a._media_cache.prune()
        self.assertTrue(path.exists())
        self.assertIn(str(path), self.a._media_cache.pinned)
        finish_cancel.set()
        await self.wait_idle()
        self.assertFalse(self.a._media_cache.pinned)
        self.assertFalse(self.a._media_readers)
        self.assertFalse(path.exists())

    async def test_cancel_old_cleanup_does_not_release_new_reader(self):
        path = await self.prepare_media()
        old_cleanup = asyncio.Event()
        second = asyncio.Event()
        finish = asyncio.Event()
        readers = []

        async def cleanup():
            old_cleanup.set()
            await asyncio.Event().wait()

        async def handler(event):
            readers.append(asyncio.current_task())
            if len(readers) == 1:
                key = self.a._event_session_key(event)
                self.a.register_post_delivery_callback(key, cleanup)
                self.a._pending_messages[key] = event
            else:
                second.set()
                await finish.wait()

        self.a.set_message_handler(handler)
        await self.admit_image()
        await asyncio.wait_for(second.wait(), 3)
        await asyncio.wait_for(old_cleanup.wait(), 3)
        readers[0].cancel()
        await asyncio.gather(readers[0], return_exceptions=True)
        self.a._media_cache.prune()
        self.assertTrue(path.exists())
        self.assertFalse(readers[1].done())
        finish.set()
        await self.wait_idle()
        self.assertFalse(self.a._media_cache.pinned)
        self.assertFalse(self.a._media_readers)
        self.assertFalse(path.exists())

    async def test_cancelled_drain_keeps_pending_owner_until_explicit_discard(self):
        path = await self.prepare_media()
        second = asyncio.Event()
        advance = asyncio.Event()
        calls = []

        async def handler(event):
            calls.append(event)
            if len(calls) == 2:
                second.set()
                await advance.wait()
            self.a._pending_messages[self.a._event_session_key(event)] = event

        self.a.set_message_handler(handler)
        await self.admit_image()
        await asyncio.wait_for(second.wait(), 3)
        key = self.a._event_session_key(calls[-1])
        previous = self.a._session_tasks[key]
        advance.set()
        await asyncio.wait_for(previous, 3)
        queued = self.a._session_tasks[key]
        queued.cancel()
        await asyncio.gather(queued, return_exceptions=True)
        self.assertIs(self.a._pending_messages[key], calls[-1])
        self.a._media_cache.prune()
        self.assertTrue(path.exists(), 'cancelled drain still has a queued owner')
        await self.a.cancel_session_processing(key)
        await self.wait_idle()
        self.assertFalse(self.a._media_cache.pinned)
        self.assertFalse(self.a._media_readers)
        self.assertFalse(path.exists())

    async def test_cancel_backoff_before_reader_starts_releases_reservation(self):
        path = await self.prepare_media()
        second = asyncio.Event()
        advance = asyncio.Event()
        calls = []

        async def handler(event):
            calls.append(event)
            if len(calls) == 2:
                second.set()
                await advance.wait()
            self.a._pending_messages[self.a._event_session_key(event)] = event

        self.a.set_message_handler(handler)
        await self.admit_image()
        await asyncio.wait_for(second.wait(), 3)
        key = self.a._event_session_key(calls[-1])
        previous = self.a._session_tasks[key]
        advance.set()
        await asyncio.wait_for(previous, 3)
        queued = self.a._session_tasks[key]
        self.assertIsNot(previous, queued)
        self.assertIn(key, self.a._pending_messages)
        self.a._media_cache.prune()
        self.assertTrue(path.exists())
        await self.a.cancel_session_processing(key)
        await self.wait_idle()
        self.assertEqual(len(calls), 2)
        self.assertNotIn(key, self.a._pending_messages)
        self.assertFalse(self.a._media_cache.pinned)
        self.assertFalse(self.a._media_readers)
        self.assertFalse(path.exists())

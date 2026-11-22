"""Core worker -> native MAX -> core resolver contract, no model/network calls."""
import asyncio
import unittest
import test_native_prompts as fixture
from tools import approval, clarify_gateway as clarify


class RunnerPrompts(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativePrompts.asyncSetUp
    dispatch = fixture.NativePrompts.dispatch
    claim_update = fixture.NativePrompts.claim_update
    ready_request = fixture.NativePrompts.ready_request
    prepare = fixture.NativePrompts.prepare
    question = fixture.NativePrompts.question
    click = fixture.NativePrompts.click
    keyboard = fixture.NativePrompts.keyboard

    async def test_actual_core_clarify_worker_scheduling_and_resolution(self):
        await self.prepare()
        attached = asyncio.Event()
        original = self.max.client.request
        async def remote(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if method == 'PUT':
                attached.set()
            return result
        self.max.client.request = remote
        worker = asyncio.create_task(asyncio.to_thread(
            self.turns[0]._ask_clarify_question, 'Core question?', ['First', 'Second'], False))
        try:
            await asyncio.wait_for(attached.wait(), 5)
            mid, buttons = self.keyboard()
            await self.click(buttons[1], mid)
            self.assertEqual(await asyncio.wait_for(worker, 5), ('Second', True))
        finally:
            clarify.clear_session(self.key)
            await worker

    async def test_actual_core_exec_worker_redacts_and_resolves_exact_request(self):
        await self.prepare()
        from tools.approval_gateway_wait import _await_gateway_decision
        attached = asyncio.Event()
        original = self.max.client.request
        async def remote(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if method == 'PUT':
                attached.set()
            return result
        self.max.client.request = remote
        # Deliberately synthetic sensitive value: it must never reach the HTTP boundary.
        data = dict(command='SYNTHETIC_API_KEY=sk-synthetic-secret-value echo safe', description='Core reason')
        worker = asyncio.create_task(asyncio.to_thread(_await_gateway_decision, self.key,
            self.turns[0]._approval_notify_sync, data, surface='gateway'))
        try:
            await asyncio.wait_for(attached.wait(), 5)
            self.assertFalse(any('sk-synthetic-secret-value' in str(c[3]) for c in self.calls))
            mid, buttons = self.keyboard()
            await self.click(buttons[-1], mid)
            answer = await asyncio.wait_for(worker, 5)
            self.assertTrue(answer['resolved'])
            self.assertEqual(answer['choice'], 'deny')
        finally:
            approval.unregister_gateway_notify(self.key)
            await worker

    async def test_stale_timeout_reset_replacement_owner_profile_transport(self):
        await self.prepare()
        for variant in ('timeout', 'reset', 'replace', 'owner', 'profile', 'transport', 'lifecycle'):
            with self.subTest(variant=variant):
                entry, _ = await self.question(cid=variant)
                mid, buttons = self.keyboard()
                restore = lambda: None
                if variant == 'timeout':
                    clarify.wait_for_response(variant, 0.001)
                elif variant == 'reset':
                    clarify.clear_session(self.key)
                elif variant == 'replace':
                    replacement = clarify.register(variant, self.key, 'Replacement?', ['X'])
                    self.addCleanup(clarify.clear_session, self.key)
                elif variant == 'owner':
                    callback = approval._gateway_notify_cbs[self.key]
                    approval.register_gateway_notify(self.key, lambda _: None)
                    restore = lambda: approval.register_gateway_notify(self.key, callback)
                elif variant == 'profile':
                    self.max.set_owner_profile('other')
                    restore = lambda: self.max.set_owner_profile(None)
                elif variant == 'transport':
                    self.runner.adapters.pop(self.max.platform)
                    restore = lambda: self.runner.adapters.__setitem__(self.max.platform, self.max)
                else:
                    self.ctx._run_still_current = lambda: False
                    restore = lambda: setattr(self.ctx, '_run_still_current', lambda: True)
                try:
                    await self.click(buttons[0], mid)
                    self.assertIsNone(entry.response if variant != 'reset' else None)
                    if variant == 'replace':
                        self.assertFalse(replacement.event.is_set())
                finally:
                    restore()
                    clarify.clear_session(self.key)

    async def test_missing_initiator_or_cloned_source_uses_text_not_guessed_actor(self):
        await self.prepare()
        from copy import copy
        original = self.ctx.source
        self.ctx.source = copy(original)
        entry, result = await self.question(cid='clone')
        self.assertTrue(result.success)
        self.assertTrue(entry.awaiting_text)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))
        self.ctx.source = original
        self.calls.clear()
        approval.unregister_gateway_notify(self.key)
        _, result = await self.question(cid='no-registration')
        self.assertTrue(result.success)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))

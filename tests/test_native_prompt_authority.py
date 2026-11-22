"""Ordinary native ingress through real durable admission/claim/restore, offline."""
import asyncio
import unittest
import test_native_prompts as fixture


class NativeAuthority(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativePrompts.asyncSetUp
    prepare = fixture.NativePrompts.prepare
    dispatch = fixture.NativePrompts.dispatch
    claim_update = fixture.NativePrompts.claim_update
    ready_request = fixture.NativePrompts.ready_request
    question = fixture.NativePrompts.question
    keyboard = fixture.NativePrompts.keyboard
    click = fixture.NativePrompts.click
    async def prepare_authority(self, mutation=None, worker=None):
        await self.prepare()
        from gateway.run import GatewayRunner
        from gateway.session_authority import initialize_session_authority
        from gateway.session_ingress_context import native_callback
        from gateway.turn_context import TurnContext
        from gateway.run_turn_runner import TurnRunner
        from tools import approval
        config = self.runner.config
        config.sessions_dir = self.home / 'sessions'
        self.runner = GatewayRunner(config)
        self.runner.adapters = {self.max.platform: self.max}
        self.max.gateway_runner = self.runner
        self.runner._wire_adapter_handlers(self.max)
        from gateway.session_ingress_context import register_transport_home
        register_transport_home(self.runner, None, self.home)
        self.authority = await initialize_session_authority(self.runner,
            profile_id='default', instance_id='native-question-test')
        self.addCleanup(self.authority.db.close)
        self.originals, self.restored, self.results, self.commits = [], [], [], []

        async def model_boundary(event):
            self.restored.append(event)
            if mutation:
                mutation(event)
            await self.runner._hm_pre_gateway_dispatch_hook(event, event.source)
            key = self.max._event_session_key(event)
            sid, generation = event._claimed_owner
            ctx = TurnContext(source=event.source, session_key=key,
                inbound_message_id=event.message_id, message=event.text,
                _status_adapter=self.max, _status_chat_id=event.source.chat_id,
                _loop_for_step=asyncio.get_running_loop(),
                _run_still_current=lambda: self.authority.executing.get(sid) == generation)
            turn = TurnRunner(self.runner, ctx)
            approval.register_gateway_notify(key, turn._approval_notify_sync)
            self.ctx, self.key = ctx, key
            self.addCleanup(approval.unregister_gateway_notify, key)
            from tools import clarify_gateway
            self.addCleanup(clarify_gateway.clear_session, key)
            if worker:
                attached = asyncio.Event()
                remote = self.max.client.request
                async def observe(method, path, **kwargs):
                    result = await remote(method, path, **kwargs)
                    if method == 'PUT' and kwargs.get('json', {}).get('attachments'):
                        attached.set()
                    return result
                self.max.client.request = observe
                if worker == 'clarify':
                    work = asyncio.create_task(asyncio.to_thread(
                        turn._ask_clarify_question, 'Choose?', ['A', 'B'], False))
                else:
                    from tools.approval_gateway_wait import _await_gateway_decision
                    work = asyncio.create_task(asyncio.to_thread(_await_gateway_decision, key,
                        turn._approval_notify_sync, dict(command='echo safe', description='Test'),
                        surface='gateway'))
                try:
                    await asyncio.wait_for(attached.wait(), 5)
                    mid, buttons = self.keyboard()
                    await self.click(buttons[0] if worker == 'clarify' else buttons[-1], mid)
                    self.worker_answer = await asyncio.wait_for(work, 5)
                finally:
                    clarify_gateway.clear_session(key)
                    approval.unregister_gateway_notify(key)
                    await work
            else:
                self.results.append(await self.question(cid='durable-question'))
                if any(c[0] == 'PUT' and c[3].get('attachments') for c in self.calls):
                    mid, buttons = self.keyboard()
                    await self.click(buttons[0], mid)
            return 'offline result'
        self.runner._handle_message = model_boundary

        async def admit(event):
            self.originals.append(event)
            event._on_commit = lambda: self.commits.append(event.message_id)
            with native_callback(self.runner, event, self.home):
                await self.runner._hm_pre_gateway_dispatch_hook(event, event.source)
                await self.authority.admit_native(event)
        self.max.set_message_handler(admit)
        update = self.claim_update('')
        update['message']['body'].update(text='Ask me an ordinary question', mid='ordinary-input')
        update['message']['body']['attachments'] = []
        await self.max.process_update(update)
        await asyncio.gather(*list(self.max._session_tasks.values()))
        await asyncio.gather(*(live.task for live in self.authority.sessions.values() if live.task))

    async def test_ordinary_question_keeps_native_buttons_after_durable_restore(self):
        await self.prepare_authority()
        self.assertEqual(self.commits, ['ordinary-input'])
        self.assertEqual(len(self.restored), 1)
        self.assertIsNot(self.originals[0].source, self.restored[0].source)
        self.assertTrue(self.results[0][1].success)
        self.assertTrue(any(c[0] == 'PUT' and c[3].get('attachments') for c in self.calls),
                        'durably restored ordinary question lost native keyboard')
        self.assertEqual(self.results[0][0].response, 'A')

    async def test_actual_clarify_worker_after_native_commit(self):
        await self.prepare_authority(worker='clarify')
        self.assertEqual(self.worker_answer, ('A', True))

    async def test_actual_approval_worker_after_native_commit(self):
        await self.prepare_authority(worker='approval')
        self.assertTrue(self.worker_answer['resolved'])
        self.assertEqual(self.worker_answer['choice'], 'deny')

    async def test_missing_live_ingress_binding_falls_back(self):
        await self.prepare_authority(mutation=lambda _: self.max._native_prompts._admission_bridge.pending.clear())
        self.assertTrue(self.results[0][0].awaiting_text)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))

    async def test_unloaded_binding_falls_back(self):
        await self.prepare_authority(mutation=lambda _: self.max._native_prompts._admission_bridge.close())
        self.assertTrue(self.results[0][0].awaiting_text)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))

    async def test_changed_actor_cannot_borrow_committed_binding(self):
        await self.prepare_authority(mutation=lambda event: setattr(event.source, 'user_id', '72'))
        self.assertTrue(self.results[0][0].awaiting_text)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))

    async def test_replaced_dispatcher_cannot_borrow_committed_binding(self):
        def replace_dispatcher(_):
            self.addCleanup(setattr, self.max, 'interactions', self.max.interactions)
            self.max.interactions = object()
        await self.prepare_authority(mutation=replace_dispatcher)
        self.assertTrue(self.results[0][0].awaiting_text)
        self.assertFalse(any(c[0] == 'PUT' for c in self.calls))

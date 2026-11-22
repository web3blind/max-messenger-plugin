"""Owner/context checks execute before any registered extension handler."""
import asyncio
from dataclasses import FrozenInstanceError, replace
import unittest


class InteractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_bound_once_only_dispatch_and_immutable_snapshot(self):
        from hermes_max.interactive import Binding, InteractionDispatcher, InteractionRejected
        dispatcher = InteractionDispatcher()
        seen = []
        async def handler(interaction):
            seen.append(interaction)
            return interaction.action
        dispatcher.register('example', handler)
        binding = Binding('alice', 'session-a', 'chat:1', 'mid-1')
        data = {'nested': ['original']}
        token = dispatcher.issue('example', 'delete', binding, data=data)
        self.assertLess(len(token), 100)
        self.assertNotIn('alice', token)
        data['nested'].append('tampered')
        for field, value in [('actor_id', 'bob'), ('session_key', 'other'), ('chat_id', 'chat:2'), ('message_id', 'other')]:
            with self.assertRaises(InteractionRejected):
                await dispatcher.dispatch(token, replace(binding, **{field: value}))
        self.assertEqual(seen, [])
        self.assertEqual(await dispatcher.dispatch(token, binding), 'delete')
        self.assertEqual(seen[0].data['nested'], ('original',))
        with self.assertRaises(TypeError):
            seen[0].data['new'] = 'no'
        with self.assertRaises(FrozenInstanceError):
            binding.actor_id = 'bob'
        with self.assertRaises(InteractionRejected):
            await dispatcher.dispatch(token, binding)
        self.assertEqual(len(seen), 1)

    async def test_ttl_capacity_missing_context_and_unregister_invalidate(self):
        from hermes_max.interactive import Binding, InteractionDispatcher, InteractionRejected
        now = [100.0]
        dispatcher = InteractionDispatcher(clock=lambda: now[0], max_pending=1)
        cleanup = dispatcher.register('example', lambda event: 'ok')
        binding = Binding('alice', 'session', 'chat', 'mid')
        token = dispatcher.issue('example', 'once', binding, ttl=2)
        with self.assertRaises(ValueError):
            dispatcher.issue('example', 'once', binding)
        now[0] = 102.0
        with self.assertRaises(InteractionRejected):
            await dispatcher.dispatch(token, binding)
        token = dispatcher.issue('example', 'once', binding)
        with self.assertRaises(InteractionRejected):
            await dispatcher.dispatch(token, None)
        cleanup()
        dispatcher.register('example', lambda event: 'new handler')
        with self.assertRaises(InteractionRejected):
            await dispatcher.dispatch(token, binding)
        for value in ('', None, 123):
            with self.assertRaises(ValueError):
                Binding(value, 's', 'c', 'm')
        for ttl in (0, -1, float('inf'), float('nan'), True, '1'):
            with self.assertRaises(ValueError):
                dispatcher.issue('example', 'once', binding, ttl=ttl)

    async def test_concurrent_clicks_and_handler_errors_are_single_use(self):
        from hermes_max.interactive import Binding, InteractionDispatcher, InteractionRejected
        dispatcher = InteractionDispatcher()
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def handler(event):
            calls.append(event.action)
            entered.set()
            await release.wait()
            raise RuntimeError('external failure')
        dispatcher.register('example', handler)
        binding = Binding('alice', 's', 'c', 'm')
        token = dispatcher.issue('example', 'delete', binding)
        first = asyncio.create_task(dispatcher.dispatch(token, binding))
        await entered.wait()
        with self.assertRaises(InteractionRejected):
            await dispatcher.dispatch(token, binding)
        release.set()
        with self.assertRaises(RuntimeError):
            await first
        with self.assertRaises(InteractionRejected):
            await dispatcher.dispatch(token, binding)
        self.assertEqual(calls, ['delete'])

    async def test_cleanup_is_idempotent_even_when_same_callable_is_registered_again(self):
        from hermes_max.interactive import Binding, InteractionDispatcher
        dispatcher = InteractionDispatcher()
        handler = lambda event: 'current'
        first_cleanup = dispatcher.register('example', handler)
        first_cleanup()
        dispatcher.register('example', handler)
        first_cleanup()
        binding = Binding('a', 's', 'c', 'm')
        token = dispatcher.issue('example', 'one', binding)
        self.assertEqual(await dispatcher.dispatch(token, binding), 'current')


if __name__ == '__main__':
    unittest.main()

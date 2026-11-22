"""Delivery and lifecycle failures; typed fallback must remain a real native path."""
import asyncio
import unittest
import test_connectmax_button_guards as fixture
from gateway.config import Platform


class Delivery(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.Guards.asyncSetUp
    dispatch = fixture.Guards.dispatch
    claim_update = fixture.Guards.claim_update
    telegram_home = fixture.Guards.telegram_home
    callback = fixture.Guards.callback
    tokens = fixture.Guards.tokens
    pending_telegram = fixture.Guards.pending_telegram
    max_home = fixture.Guards.max_home
    max_callback = fixture.Guards.max_callback
    pending_max = fixture.Guards.pending_max

    async def test_third_messenger_without_callback_contract_uses_typed(self):
        self.telegram.platform = Platform.DISCORD
        self.runner.adapters.pop(Platform.TELEGRAM)
        self.runner.adapters[Platform.DISCORD] = self.telegram
        self.runner.config.platforms[Platform.DISCORD] = self.runner.config.platforms.pop(Platform.TELEGRAM)
        self.telegram.config.home_channel.platform = Platform.DISCORD
        self.source = self.telegram.build_source('10', user_id='7', chat_type='dm', thread_id='4')
        self.runner._canonicalize(self.source)
        await self.dispatch('/connectmax')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(code))
        request = self.sent[-1][1].split('/connectmax confirm ', 1)[1].split()[0].strip('`')
        self.assertFalse(self.coordinator.buttons.pending)
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_callback_wrong_transport_profile_rejected(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        self.telegram.set_owner_profile('other')
        self.runner.adapters.pop(Platform.TELEGRAM)
        self.runner._profile_adapters['other'] = {Platform.TELEGRAM: self.telegram}
        self.runner._profile_configs['other'] = self.runner.config
        self.runner.config.multiplex_profiles = True
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_ordinary_authorization_revoked_after_notice(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        self.telegram.config.extra['allow_from'] = ['8']
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_keyboard_timeout_after_text_keeps_typed_fallback(self):
        await self.telegram_home()
        async def timeout(data):
            raise TimeoutError()
        self.remote.edit_hook = timeout
        tokens = await self.pending_telegram()
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        request = self.max.connect_store.db.execute('SELECT request FROM pending').fetchone()[0]
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_max_keyboard_refusal_is_single_text_and_typed_ready(self):
        await self.max_home()
        original = self.max.client.request
        async def refusal(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            return {'success': False} if method == 'PUT' else result
        self.max.client.request = refusal
        tokens, mid = await self.pending_max()
        self.assertEqual(sum(m == 'POST' and p == '/messages' for m, p, d in self.max_calls), 2)
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        request = self.max.connect_store.db.execute('SELECT request FROM pending').fetchone()[0]
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_max_keyboard_unknown_timeout_is_inert(self):
        await self.max_home()
        original = self.max.client.request
        async def timeout(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if method == 'PUT':
                raise TimeoutError()
            return result
        self.max.client.request = timeout
        tokens, mid = await self.pending_max()
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)

    async def test_max_home_change_during_keyboard_await_is_inert(self):
        await self.max_home()
        original = self.max.client.request
        async def change(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if method == 'PUT':
                self.max.config.home_channel.chat_id = 'chat:11'
            return result
        self.max.client.request = change
        tokens, mid = await self.pending_max()
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_max_early_click_and_cancel_replay(self):
        await self.max_home()
        original = self.max.client.request
        async def early(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if method == 'PUT' and kwargs.get('json', {}).get('attachments'):
                token = kwargs['json']['attachments'][0]['payload']['buttons'][0][0]['payload']
                await self.max.process_update(self.max_callback(token, kwargs['params']['message_id']))
                self.assertFalse(self.max._authorized('71', '91', 'dialog'))
            return result
        self.max.client.request = early
        tokens, mid = await self.pending_max()
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.max.process_update(self.max_callback(tokens[1], mid))
        request = next(iter(self.coordinator.buttons.pending.values())).request
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_max_dispatcher_replaced_cannot_use_old_callbacks(self):
        await self.max_home()
        tokens, mid = await self.pending_max()
        self.max.interactions = type(self.max.interactions)()
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_new_native_app_wires_fresh_buttons(self):
        import test_connectmax_buttons as native_fixture
        from telegram.ext import Application
        await self.telegram_home()
        old_tokens = await self.pending_telegram()
        old_app = self.app
        self.remote = native_fixture.Remote()
        self.app = Application.builder().token('123:new-synthetic').request(self.remote).updater(None).build()
        await self.app.initialize()
        self.addAsyncCleanup(self.app.shutdown)
        self.telegram._app = self.app
        self.telegram._bot = self.app.bot
        self.telegram._wire_plugin_handlers(self.app)
        self.telegram._register_handlers(self.app)
        await self.app.process_update(self.callback(old_tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        fresh = await self.pending_telegram()
        await self.app.process_update(self.callback(fresh[0]))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_max_callback_through_durable_queue(self):
        from importlib import import_module
        await self.max_home()
        tokens, mid = await self.pending_max()
        module = import_module(type(self.max).__module__.rsplit('.', 1)[0] + '.ingress')
        queue = module.Queue(self.home / 'button-queue.sqlite3', control_scope=str(self.max.state_dir.resolve()))
        self.addCleanup(queue.close)
        self.assertTrue(queue.admit(self.max_callback(tokens[0], mid)))
        await queue.deliver(self.max.process_update)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.assertEqual(queue.counts, {'done': 1})

    async def test_telegram_superseded_request_button_cannot_commit(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        mid = self.remote.mid
        await self.dispatch('/connectmax')
        await self.app.process_update(self.callback(tokens[0], mid=mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_max_admin_changed_during_keyboard_await_cannot_arm(self):
        await self.max_home()
        original = self.max.client.request
        async def change(method, path, **kwargs):
            result = await original(method, path, **kwargs)
            if method == 'PUT':
                self.max.config.extra['allow_admin_from'] = ['901']
            return result
        self.max.client.request = change
        tokens, mid = await self.pending_max()
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

"""Adversarial end-to-end callback checks against the real core authorization."""
import asyncio
import json
import unittest
import test_connectmax_buttons as fixture


class Guards(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.Buttons.asyncSetUp
    dispatch = fixture.Buttons.dispatch
    claim_update = fixture.Buttons.claim_update
    telegram_home = fixture.Buttons.telegram_home
    callback = fixture.Buttons.callback
    tokens = fixture.Buttons.tokens
    pending_telegram = fixture.Buttons.pending_telegram
    max_home = fixture.Buttons.max_home
    max_callback = fixture.Buttons.max_callback
    pending_max = fixture.Buttons.pending_max

    async def test_telegram_wrong_actor_message_chat_thread_bot(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        self.telegram.config.extra['allow_from'].append('8')
        self.telegram.config.extra['allow_admin_from'].append('8')
        for change in ({'actor': 8}, {'mid': 666}, {'chat': 11}, {'thread': 5}, {'bot': True}):
            with self.subTest(change=change):
                await self.app.process_update(self.callback(tokens[0], **change))
                self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.app.process_update(self.callback(tokens[0]))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_replay_doubleclick_and_paired_cancel(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        await asyncio.gather(*(self.app.process_update(self.callback(tokens[0])) for _ in range(2)))
        await self.app.process_update(self.callback(tokens[1]))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM grants').fetchone()[0], 1)
        await self.dispatch('/connectmax revoke')
        await self.app.process_update(self.callback(tokens[0], mid=self.remote.mid - 1))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_cancel_button_and_typed_confirmation_converge(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        request = next(iter(self.coordinator.buttons.pending.values())).request
        await self.app.process_update(self.callback(tokens[1]))
        await self.dispatch('/connectmax confirm ' + request)
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_expiry_leaves_old_buttons_inert(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        self.max.connect_store.db.execute('UPDATE pending SET created=created-301')
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_pending_store_restart_invalidates_button(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        cls = type(self.max.connect_store)
        self.max.connect_store.close()
        self.max.connect_store = cls(self.max.state_dir / 'connect.sqlite3')
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_current_admin_and_scope_not_snapshot(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        self.telegram.config.extra['allow_admin_from'] = ['8']
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.telegram.config.extra['allow_admin_from'] = ['7']
        self.telegram.config.home_channel.scope_id = 'new-tenant'
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_home_change_during_keyboard_await_cannot_arm(self):
        await self.telegram_home()
        async def change(data):
            self.telegram.config.home_channel.chat_id = '11'
        self.remote.edit_hook = change
        tokens = await self.pending_telegram()
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)

    async def test_telegram_admin_change_during_keyboard_await_cannot_arm(self):
        await self.telegram_home()
        async def change(data):
            self.telegram.config.extra['allow_admin_from'] = ['8']
        self.remote.edit_hook = change
        tokens = await self.pending_telegram()
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_early_click_during_keyboard_await_cannot_commit(self):
        await self.telegram_home()
        async def early(data):
            raw = data['reply_markup']
            if isinstance(raw, str):
                raw = json.loads(raw)
            token = raw['inline_keyboard'][0][0]['callback_data']
            await self.app.process_update(self.callback(token))
            self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.remote.edit_hook = early
        tokens = await self.pending_telegram()
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        request = self.max.connect_store.db.execute('SELECT request FROM pending').fetchone()[0]
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_keyboard_failure_keeps_one_usable_text_notice(self):
        await self.telegram_home()
        self.remote.fail_edit = True
        tokens = await self.pending_telegram()
        self.assertEqual(sum(n == 'sendMessage' for n, d in self.remote.calls), 2)
        self.assertFalse(self.coordinator.buttons.pending)
        await self.app.process_update(self.callback(tokens[0]))
        request = self.max.connect_store.db.execute('SELECT request FROM pending').fetchone()[0]
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_keyboard_cancellation_leaves_request_inert(self):
        await self.telegram_home()
        async def cancel(data):
            raise asyncio.CancelledError()
        self.remote.edit_hook = cancel
        with self.assertRaises(asyncio.CancelledError):
            await self.pending_telegram()
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.coordinator.buttons.pending)
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)

    async def test_telegram_native_connection_replaced_cannot_commit(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        self.telegram._app = object()
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_unload_removes_handler_and_fences_saved_closure(self):
        from hermes_cli.plugins import get_plugin_manager
        await self.telegram_home()
        tokens = await self.pending_telegram()
        saved = next(h for group in self.app.handlers.values() for h in group if getattr(h, 'pattern', None) and h.pattern.pattern.startswith('^cmx1:'))
        self.assertTrue(get_plugin_manager().unload('max-platform'))
        self.assertNotIn(saved, [h for group in self.app.handlers.values() for h in group])
        await saved.callback(self.callback(tokens[0]), None)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        get_plugin_manager().discover_and_load(force=True)
        self.telegram.rewire_plugin_handlers()
        self.assertTrue(any(getattr(h, 'pattern', None) and h.pattern.pattern.startswith('^cmx1:') for group in self.app.handlers.values() for h in group))
        await saved.callback(self.callback(tokens[0]), None)
        await self.app.process_update(self.callback(tokens[0]))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_telegram_core_unrelated_callbacks_not_consumed(self):
        await self.telegram_home()
        handler = next(h for group in self.app.handlers.values() for h in group if getattr(h, 'pattern', None) and h.pattern.pattern.startswith('^cmx1:'))
        for token in ('ea:once:1', 'sc:yes:1', 'cl:1:a', 'cp:fast:normal', 'mx', 'mx:another', 'cmx1:bad'):
            self.assertFalse(handler.check_update(self.callback(token)), token)

    async def test_max_wrong_actor_message_chat_and_bot_cannot_commit(self):
        await self.max_home()
        tokens, mid = await self.pending_max()
        for change in ({'actor': 901}, {'chat': 11}, {'bot': True}):
            await self.max.process_update(self.max_callback(tokens[0], mid, **change))
            self.assertFalse(self.max._authorized('71', '91', 'dialog'))
            self.assertEqual(self.max_calls[-1][1], '/answers')
            self.assertIn('недоступна', self.max_calls[-1][2]['json']['notification'])
        await self.max.process_update(self.max_callback(tokens[0], 'other'))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_max_live_project_thread_not_snapshot(self):
        await self.max_home()
        tokens, mid = await self.pending_max()
        other = self.max.projects.create('chat:10', '900', 'Other')
        self.max.projects.select('chat:10', '900', other.id)
        # Notice's delivery association keeps its original lane, independently of
        # current selection. A callback on an unrelated mid cannot borrow it.
        await self.max.process_update(self.max_callback(tokens[0], 'unrelated'))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_max_callback_missing_live_receipt_fails_closed(self):
        await self.max_home()
        tokens, mid = await self.pending_max()
        from importlib import import_module
        mod = import_module(type(self.max).__module__.rsplit('.', 1)[0] + '.interactive')
        binding = mod.Binding('900', self.max._source_session_key(self.source), 'chat:10', mid)
        with self.assertRaises(mod.InteractionRejected):
            await self.max.interactions.dispatch(tokens[0], binding)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_max_unload_and_old_dispatcher_are_inert(self):
        from hermes_cli.plugins import get_plugin_manager
        await self.max_home()
        tokens, mid = await self.pending_max()
        get_plugin_manager().unload('max-platform')
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_max_visible_secret_preserves_markdown_characters(self):
        import secrets
        import re
        import html
        from unittest.mock import patch
        await self.max_home()
        original = secrets.token_urlsafe
        code = 'a_b_c' + 'D' * 38
        with patch('secrets.token_urlsafe', side_effect=lambda n: code if n == 32 else original(n)):
            await self.dispatch('/connectmax')
        wire = [d['json']['text'] for m, p, d in self.max_calls if m == 'POST' and p == '/messages'][-1]
        visible = html.unescape(re.sub('<[^>]+>', '', wire))
        self.assertIn('Код: ' + code + '\n', visible)

    async def test_max_only_explicit_human_receipt_may_confirm(self):
        await self.max_home()
        tokens, mid = await self.pending_max()
        for user in (None, {}, {'is_bot': False}, {'user_id': 900},
                     {'user_id': 900, 'is_bot': None}, {'user_id': 900, 'is_bot': 0},
                     {'user_id': 900, 'is_bot': True}):
            with self.subTest(user=user):
                update = self.max_callback(tokens[0], mid)
                update['callback']['user'] = user
                await self.max.process_update(update)
                self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

"""Native confirmation routing must survive core-first registration and show results."""
import unittest
import test_connectmax_buttons as fixture


class ConfirmationFeedback(unittest.IsolatedAsyncioTestCase):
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

    async def test_telegram_core_first_registration_does_not_swallow_confirmation(self):
        await self.telegram_home()
        # Production may register its broad native callback before plugin discovery.
        for group, handlers in self.app.handlers.items():
            ours = [h for h in handlers if getattr(h, 'pattern', None) and h.pattern.pattern.startswith('^cmx1:')]
            if group == 0:
                self.app.handlers[group] = [h for h in handlers if h not in ours] + ours
        tokens = await self.pending_telegram()
        await self.app.process_update(self.callback(tokens[0]))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        feedback = [d for n, d in self.remote.calls if n == 'editMessageText']
        self.assertTrue(feedback, 'Accepted confirmation must remain visible, not only a toast')
        self.assertIn('Подключено', feedback[-1]['text'])

    async def test_max_issued_code_has_literal_full_command_copy_button(self):
        await self.max_home()
        await self.dispatch('/connectmax')
        posts = [d['json'] for method, path, d in self.max_calls if method == 'POST' and path == '/messages']
        body = posts[-1]
        code = body['text'].split('Код: ', 1)[1].split()[0]
        button = body['attachments'][0]['payload']['buttons'][0][0]
        self.assertEqual(button['type'], 'clipboard')
        self.assertEqual(button['text'], 'shell')
        self.assertEqual(button['payload'], '/connectmax ' + code)

    async def test_max_confirmation_retires_card_and_keeps_exact_grant(self):
        await self.max_home()
        tokens, mid = await self.pending_max()
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        edits = [d for method, path, d in self.max_calls if method == 'PUT' and path == '/messages']
        self.assertEqual(edits[-1]['params']['message_id'], mid)
        self.assertIn('Подключено', edits[-1]['json']['text'])
        self.assertEqual(edits[-1]['json']['attachments'], [])
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertEqual(self.max.connect_store.db.execute('select count(*) from grants').fetchone()[0], 1)

import unittest
import test_adapter


class ProjectCopyResponse(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp

    def buttons(self, body):
        return [b for a in body.get('attachments', []) if a['type'] == 'inline_keyboard'
                for row in a['payload']['buttons'] for b in row]

    def project_card(self):
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Card')
        self.a.projects.set_copy_response('chat:-9', '7', p.id, True)
        remove = self.a.interactions.register('test.card', lambda i: None)
        return p, remove

    async def send_card(self, p, text):
        return await self.a.send_card('chat:-9', text, actor_id='7', session_key='test',
            buttons=[dict(label='Accept', namespace='test.card', action='accept')],
            metadata={'thread_id': p.thread_id})

    async def test_card_keeps_copy_code_and_persisted_callback_on_later_edit(self):
        p, _ = self.project_card()
        text = '  Answer 日本語\n```sh\nprintf hi\n```\n'
        result = await self.send_card(p, text)
        self.assertTrue(result.success)
        buttons = self.buttons(self.sent[-1][3])
        callback = next(b for b in buttons if b['type'] == 'callback')
        self.assertIn('printf hi\n', [b.get('payload') for b in buttons])
        self.assertIn({'type': 'clipboard', 'text': 'Копировать ответ', 'payload': text}, buttons)
        stored = self.a.projects.controls('chat:-9', result.message_id)
        self.assertEqual(self.buttons({'attachments': stored}), [callback])
        self.assertTrue((await self.a.edit_message('chat:-9', result.message_id, '`fresh`')).success)
        self.assertIn(callback, self.buttons(self.sent[-1][3]))
        self.assertIn('fresh', [b.get('payload') for b in self.buttons(self.sent[-1][3])])

    async def test_multichunk_card_keeps_final_chunk_copy_note_and_code(self):
        p, _ = self.project_card()
        result = await self.send_card(p, 'Ж' * 8000 + '\n`last_code`')
        self.assertTrue(result.success)
        posts = [row for row in self.sent if row[0] == 'POST']
        self.assertGreater(len(posts), 1)
        final = self.sent[-1][3]
        self.assertEqual(final['text'], posts[-1][3]['text'])
        self.assertIn('1024', final['text'])
        self.assertLessEqual(len(final['text']), 4000)
        self.assertIn('last_code', [b.get('payload') for b in self.buttons(final)])
        self.assertTrue(any(b['type'] == 'callback' for b in self.buttons(final)))
        self.assertFalse(any(b['text'] == 'Копировать ответ' for b in self.buttons(final)))

    async def test_settlement_clears_controls_even_if_notice_edit_fails(self):
        from types import SimpleNamespace
        from hermes_max.client import APIError
        for retire in (False, True):
            with self.subTest(retire=retire):
                p, remove = self.project_card()
                result = await self.send_card(p, '`Question`')
                origin = SimpleNamespace(client=self.a.client, dispatcher=self.a.interactions,
                    profile=getattr(self.a, '_owner_profile', None), source=SimpleNamespace(chat_id='chat:-9'))
                card = dict(owner=(origin, None), message=result.message_id, unregister=remove,
                    ready=True, entry=SimpleNamespace(clarify_id='q'))
                self.a._native_prompts.cards['test.card'] = card
                remote = self.a.client.request
                async def fail(method, path, **kwargs):
                    self.assertEqual(self.a.projects.controls('chat:-9', result.message_id), [])
                    raise APIError(code='edit.failed')
                self.a.client.request = fail
                if retire:
                    await self.a._native_prompts.retire('q', 'Expired')
                else:
                    await self.a._native_prompts.acknowledge(card, 'Accepted')
                    self.a._native_prompts.cards.pop('test.card')
                    remove()
                self.a.client.request = remote
                self.assertEqual(self.a.projects.controls('chat:-9', result.message_id), [])
                await self.a.edit_message('chat:-9', result.message_id, 'Settled')
                self.assertFalse(any(b['type'] == 'callback' for b in self.buttons(self.sent[-1][3])))

    async def test_uncertain_keyboard_install_does_not_persist_controls_or_replay(self):
        from hermes_max.client import APIError
        p, _ = self.project_card()
        remote = self.a.client.request
        async def uncertain(method, path, **kwargs):
            if method == 'PUT':
                raise APIError(code='network.failed')
            return await remote(method, path, **kwargs)
        self.a.client.request = uncertain
        result = await self.send_card(p, 'Question')
        self.assertFalse(result.success)
        self.assertTrue(result.raw_response['card_text_delivered'])
        self.assertEqual(self.a.projects.controls('chat:-9', result.message_id), [])
        self.assertEqual(sum(row[0] == 'POST' for row in self.sent), 1)

    async def test_settlement_during_keyboard_ack_cannot_repersist_callbacks(self):
        from types import SimpleNamespace
        p, remove = self.project_card()
        remote = self.a.client.request
        async def settle(method, path, **kwargs):
            ack = await remote(method, path, **kwargs)
            if method == 'PUT' and any(b['type'] == 'callback' for b in self.buttons(kwargs['json'])):
                origin = SimpleNamespace(client=self.a.client, dispatcher=self.a.interactions,
                    profile=getattr(self.a, '_owner_profile', None), source=SimpleNamespace(chat_id='chat:-9'))
                remove()
                await self.a._native_prompts.acknowledge(
                    dict(owner=(origin, None), message=kwargs['params']['message_id']), 'Accepted')
            return ack
        self.a.client.request = settle
        result = await self.send_card(p, 'Question')
        self.assertFalse(result.success)
        self.assertTrue(result.raw_response['card_text_delivered'])
        self.assertEqual(self.a.projects.controls('chat:-9', result.message_id), [])
        await self.a.edit_message('chat:-9', result.message_id, 'Settled')
        self.assertFalse(any(b['type'] == 'callback' for b in self.buttons(self.sent[-1][3])))

    async def test_redraw_preserves_copy_replaces_persisted_callbacks_and_later_edits(self):
        from types import SimpleNamespace
        from hermes_max.interactive import Binding
        p, remove = self.project_card()
        result = await self.send_card(p, '`Question`')
        previous = self.sent[-1][3]
        old_callbacks = [b for b in self.buttons(previous) if b['type'] == 'callback']
        remote = self.a.client.request
        async def read_message(method, path, **kwargs):
            if method == 'GET':
                return {'recipient': {'chat_id': -9}, 'body': dict(previous, mid=result.message_id)}
            return await remote(method, path, **kwargs)
        self.a.client.request = read_message
        origin = SimpleNamespace(client=self.a.client, dispatcher=self.a.interactions, session='test',
            source=SimpleNamespace(chat_id='chat:-9', user_id='7'))
        card = dict(owner=(origin, None), message=result.message_id, unregister=remove,
                    ready=False, entry=SimpleNamespace(clarify_id='q'))
        binding = Binding('7', 'test', 'chat:-9', result.message_id)
        self.a.interactions.revoke_binding('test.card', binding)
        await self.a._native_prompts.redraw(card, 'test.card', [dict(label='New', action='new')])
        self.assertTrue(card['ready'])
        redrawn = self.buttons(self.sent[-1][3])
        self.assertIn('`Question`', [b.get('payload') for b in redrawn])
        self.assertFalse(any(b in redrawn for b in old_callbacks))
        fresh = next(b for b in redrawn if b['type'] == 'callback')
        self.assertEqual(self.buttons({'attachments': self.a.projects.controls('chat:-9', result.message_id)}), [fresh])
        await self.a.edit_message('chat:-9', result.message_id, 'Updated')
        self.assertIn(fresh, self.buttons(self.sent[-1][3]))
        self.assertFalse(any(b in self.buttons(self.sent[-1][3]) for b in old_callbacks))

    async def test_exact_unicode_newlines_whitespace_no_tag_and_edit_refresh(self):
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Configurable name')
        self.a.projects.set_copy_response('chat:-9', '7', p.id, True)
        content = '  Перевод 日本語 😀\n\nстрока\t с пробелами  \n'
        r = await self.a.send('chat:-9#project=' + p.id, content)
        self.assertTrue(r.success)
        b = self.buttons(self.sent[-1][3])
        self.assertEqual(next(x['payload'] for x in b if x['text'] == 'Копировать ответ'), content)
        self.assertTrue(self.sent[-1][3]['text'].endswith(p.hashtag))
        edited = '\n Исправленный текст  \n'
        self.assertTrue((await self.a.edit_message('chat:-9', r.message_id, edited)).success)
        self.assertEqual(self.buttons(self.sent[-1][3])[-1]['payload'], edited)
        self.assertNotIn(p.hashtag, self.buttons(self.sent[-1][3])[-1]['payload'])
        self.a.projects.set_copy_response('chat:-9', '7', p.id, False)
        self.assertTrue((await self.a.edit_message('chat:-9', r.message_id, 'no copy')).success)
        self.assertFalse(any(b['text'] == 'Копировать ответ' for b in self.buttons(self.sent[-1][3])))

    async def test_code_and_explicit_keyboard_merge_long_limit_and_disabled_unaffected(self):
        self.a._state()
        p = self.a.projects.create('chat:-9', '7', 'Copy')
        self.a.projects.set_copy_response('chat:-9', '7', p.id, True)
        command = {'type': 'message', 'text': '/help'}
        keyboard = {'type': 'inline_keyboard', 'payload': {'buttons': [[command]]}}
        text = '```shell\nprintf hi\n```\n`literal_x`'
        r = await self.a._send_payload('chat:-9#project=' + p.id, text, [keyboard])
        self.assertTrue(r.success)
        buttons = self.buttons(self.sent[-1][3])
        self.assertIn(command, buttons)
        self.assertIn({'type': 'clipboard', 'text': 'shell', 'payload': 'printf hi\n'}, buttons)
        self.assertIn({'type': 'clipboard', 'text': 'literal_x', 'payload': 'literal_x'}, buttons)
        self.assertEqual(buttons[-1]['payload'], text)
        self.assertTrue((await self.a.edit_message('chat:-9', r.message_id, '`fresh`')).success)
        buttons = self.buttons(self.sent[-1][3])
        self.assertIn(command, buttons)
        self.assertNotIn('printf hi\n', [b.get('payload') for b in buttons])
        self.assertIn('fresh', [b.get('payload') for b in buttons])
        self.sent.clear()
        result = await self.a.send('chat:-9#project=' + p.id, 'Ж' * 8000)
        self.assertTrue(result.success)
        for row in self.sent:
            self.assertLessEqual(len(row[3]['text']), 4000)
            self.assertIn('1024', row[3]['text'])
            self.assertFalse(any(b['text'] == 'Копировать ответ' for b in self.buttons(row[3])))
        self.sent.clear()
        self.a.projects.set_copy_response('chat:-9', '7', p.id, False)
        self.assertTrue((await self.a.send('chat:-9#project=' + p.id, 'ordinary')).success)
        self.assertNotIn('attachments', self.sent[-1][3])

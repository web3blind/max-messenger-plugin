"""General send path must add copy controls, not just /connectmax."""
import test_adapter


class AutoCopyTests(test_adapter.AdapterTests):
    async def test_regular_send_adds_language_button(self):
        code = 'console.log("A_b-7");\n'
        result = await self.a.send('chat:-9', 'Пример:\n```javascript\n'+code+'```')
        self.assertTrue(result.success)
        buttons = self.sent[-1][3]['attachments'][0]['payload']['buttons'][0]
        self.assertEqual(buttons, [{'type':'clipboard','text':'javascript','payload':code}])

    async def test_inline_code_button_is_literal(self):
        await self.a.send('chat:-9', 'Отправь `/example A_b-7`.')
        button = self.sent[-1][3]['attachments'][0]['payload']['buttons'][0][0]
        self.assertEqual(button['text'], '/example A_b-7')
        self.assertEqual(button['payload'], '/example A_b-7')

    async def test_split_block_copies_full_code_not_fragment(self):
        code = 'echo A_b-7\n'*50
        await self.a.send('chat:-9', 'x'*3800+'\n```shell\n'+code+'```')
        buttons = [b for row in self.sent for att in row[3].get('attachments',[]) if att['type']=='inline_keyboard'
                   for group in att['payload']['buttons'] for b in group]
        self.assertEqual(buttons, [{'type':'clipboard','text':'shell','payload':code}])

    async def test_multiple_blocks_and_html_entities_keep_exact_payloads(self):
        await self.a.send('chat:-9', '```javascript\nif (a < b && b > 0) run();\n```\nИ `A_b-7`.')
        buttons = [b for a in self.sent[-1][3]['attachments'] for row in a['payload']['buttons'] for b in row]
        self.assertEqual([b['text'] for b in buttons], ['javascript', 'A_b-7'])
        self.assertEqual([b['payload'] for b in buttons], ['if (a < b && b > 0) run();\n', 'A_b-7'])

    async def test_oversized_block_is_not_silently_truncated(self):
        code = 'x'*1025
        result = await self.a.send('chat:-9', '```text\n'+code+'\n```')
        self.assertTrue(result.success)
        self.assertNotIn('attachments', self.sent[-1][3])
        self.assertIn(code, self.sent[-1][3]['text'])

    async def test_plain_message_has_no_copy_keyboard(self):
        await self.a.send('chat:-9', 'Обычный ответ без кода.')
        self.assertNotIn('attachments', self.sent[-1][3])

    async def test_explicit_copy_keyboard_is_not_duplicated(self):
        await self.a.send_copy('chat:-9', '`A_b-7`', 'A_b-7')
        self.assertEqual(len(self.sent[-1][3]['attachments']), 1)
        self.assertEqual(len(self.sent[-1][3]['attachments'][0]['payload']['buttons'][0]), 1)

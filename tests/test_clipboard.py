"""Copy buttons carry literal text, never callback/approval authority."""
import test_adapter


class ClipboardTests(test_adapter.AdapterTests):
    async def test_clipboard_keeps_literal_command_and_underscores(self):
        text = '/example A_b-7 <tag> & value'
        result = await self.a.send_copy('chat:-9', 'Тест копирования', text)
        self.assertTrue(result.success)
        payload = self.sent[-1][3]
        button = payload['attachments'][0]['payload']['buttons'][0][0]
        self.assertEqual(button, {'type': 'clipboard', 'text': text, 'payload': text})
        self.assertNotIn('callback', str(button))

    async def test_program_copy_button_shows_language(self):
        code = 'console.log("A_b-7");'
        result = await self.a.send_copy('chat:-9', '```javascript\n'+code+'\n```', code, language='javascript')
        self.assertTrue(result.success)
        button = self.sent[-1][3]['attachments'][0]['payload']['buttons'][0][0]
        self.assertEqual(button['text'], 'javascript')
        self.assertEqual(button['payload'], code)

    async def test_invalid_copy_payload_fails_before_send(self):
        for value in [None, '', 'x'*1025, 'bad\x00text']:
            result = await self.a.send_copy('chat:-9', 'Тест', value)
            self.assertFalse(result.success)
        self.assertEqual(self.sent, [])

    async def test_copy_refuses_comment_lane_before_network(self):
        result = await self.a.send_copy('chat:-9', 'Тест', 'copy', metadata={'thread_id':'max-comment-v1-parent'})
        self.assertFalse(result.success)
        self.assertEqual(self.sent, [])

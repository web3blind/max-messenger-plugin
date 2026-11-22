import unittest
from dataclasses import replace


class FakeMailTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_delete_uses_exact_mail_and_readback_and_preserves_links(self):
        from examples.fake_mail import FakeMailService, MailMessage, register_mail_extension, delete_button, render_mail
        from hermes_max.interactive import Binding, InteractionDispatcher, InteractionRejected
        from types import SimpleNamespace
        mail = MailMessage('mail-a', 'alice', '<Subject>', 'very long body ' * 900,
                           'https://mail.example.test/view?q=' + 'x' * 1800 + '&key=one')
        other = replace(mail, id='mail-b')
        service = FakeMailService([mail, other])
        factories, cleanups = [], []
        ctx = SimpleNamespace(register_platform_handler=lambda platform, factory: factories.append((platform, factory)),
                              on_unload=cleanups.append)
        register_mail_extension(ctx, service)
        self.assertEqual(factories[0][0], 'max')
        adapter = SimpleNamespace(interactions=InteractionDispatcher())
        factories[0][1](None, adapter)
        binding = Binding('alice', 'session', 'chat:1', 'mid')
        button = delete_button(adapter.interactions, binding, mail.id)
        self.assertEqual(button['text'], 'Delete this email')
        self.assertEqual(button['type'], 'callback')
        with self.assertRaises(InteractionRejected):
            await adapter.interactions.dispatch(button['payload'], replace(binding, actor_id='bob'))
        self.assertEqual(service.calls, [])
        self.assertEqual(await adapter.interactions.dispatch(button['payload'], binding), 'Email deleted (verified).')
        self.assertEqual(service.calls, [('read', 'alice', 'mail-a'), ('delete', 'alice', 'mail-a'), ('read', 'alice', 'mail-a')])
        self.assertIsNotNone(await service.read('alice', 'mail-b'))
        html = render_mail(mail)
        self.assertIn('&lt;Subject&gt;', html)
        self.assertIn(mail.body, html)
        self.assertIn(mail.url.replace('&', '&amp;'), html)
        self.assertGreater(len(html), 4000)
        # Exercise the real shared renderer/chunker boundary, not a fake splitter.
        from hermes_max.formatting import chunk_text
        from html.parser import HTMLParser
        class Reader(HTMLParser):
            def __init__(self):
                super().__init__()
                self.text, self.links = [], []
            def handle_data(self, text):
                self.text.append(text)
            def handle_starttag(self, tag, attrs):
                if tag == 'a':
                    self.links.append(dict(attrs)['href'])
        chunks = chunk_text(html, format='html')
        self.assertGreater(len(chunks), 1)
        reader = Reader()
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 4000)
            reader.feed(chunk)
        self.assertIn(mail.body, ''.join(reader.text))
        self.assertIn(mail.url, reader.links)
        cleanups[0]()
        with self.assertRaises(ValueError):
            delete_button(adapter.interactions, binding, mail.id)

    async def test_delete_readback_failure_cannot_claim_success(self):
        from examples.fake_mail import FakeMailService, MailMessage, register_mail_extension, delete_button
        from hermes_max.interactive import Binding, InteractionDispatcher
        from types import SimpleNamespace
        class BrokenDelete(FakeMailService):
            async def delete(self, owner_id, mail_id):
                pass
        service = BrokenDelete([MailMessage('one', 'alice', 'Subject', 'Body', 'https://example.test/')])
        factories = []
        ctx = SimpleNamespace(register_platform_handler=lambda platform, factory: factories.append(factory), on_unload=lambda cleanup: None)
        adapter = SimpleNamespace(interactions=InteractionDispatcher())
        register_mail_extension(ctx, service)
        factories[0](None, adapter)
        binding = Binding('alice', 's', 'c', 'm')
        button = delete_button(adapter.interactions, binding, 'one')
        with self.assertRaises(RuntimeError):
            await adapter.interactions.dispatch(button['payload'], binding)


if __name__ == '__main__':
    unittest.main()

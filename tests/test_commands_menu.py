import unittest
from unittest.mock import AsyncMock
from test_adapter import AdapterTests
from hermes_max.commands import command_catalog, register_commands


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_registry_and_readback(self):
        from hermes_cli.commands import COMMAND_REGISTRY
        commands = command_catalog()
        names = {c['name'] for c in commands}
        self.assertIn('new', names)
        self.assertNotIn('commands', names)
        self.assertNotIn('clear', names)
        self.assertTrue(names - {'id', 'projects'} <= {c.name for c in COMMAND_REGISTRY})
        client = AsyncMock()
        client.request.side_effect = [{}, {'commands': commands[:32]}]
        self.assertEqual(await register_commands(client), commands[:32])
        self.assertEqual(client.request.call_args_list[0].args, ('PATCH', '/me/commands'))
        client.request.side_effect = [{}, {'commands': []}]
        with self.assertRaises(ValueError):
            await register_commands(client)


class NativeOnlyTests(AdapterTests):
    async def test_plain_reply_has_no_command_keyboard(self):
        await self.a.send('chat:-9', 'Ответ')
        self.assertNotIn('attachments', self.sent[-1][3])

    async def test_commands_use_existing_authenticated_dispatch(self):
        events = []
        async def handle(event):
            events.append(event)
            event._gateway_accepted = True
        self.a.handle_message = handle
        await self.a.process_update(self.update('/new'))
        self.assertEqual(events[0].source.user_id, '7')
        self.assertFalse(getattr(events[0], 'internal', False))
        events.clear()
        await self.a.process_update(self.update('/new', actor=8))
        self.assertEqual(events, [])

"""Real native callback must agree with exact-chat grants, including after restart."""
import unittest
from unittest.mock import patch, AsyncMock
import test_connect_all as all_flow


class AllIngress(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = all_flow.NativeAll.asyncSetUp
    dispatch = all_flow.NativeAll.dispatch
    claim_update = all_flow.NativeAll.claim_update
    ready_request = all_flow.NativeAll.ready_request
    owner = all_flow.NativeAll.owner
    all_request = all_flow.NativeAll.all_request

    async def grant(self):
        await self.owner()
        request = await self.all_request()
        await self.dispatch('/connectmax confirm ' + request)

    async def test_new_participant_exact_group_and_revoke(self):
        await self.grant()
        self.assertTrue(self.max._authorized('72', '-2', 'chat'))
        self.assertTrue(self.max._authorization_check('72', 'group', 'chat:-2'))
        for chat, kind in [('-3', 'chat'), ('-2', 'dialog'), ('-2', 'channel')]:
            self.assertFalse(self.max._authorized('72', chat, kind))
        self.assertNotIn('72', self.max.config.extra.get('allow_from') or [])
        self.assertNotIn('*', self.max.config.extra.get('group_allow_from') or [])
        from gateway.slash_access import policy_for_runner_source
        source = self.max.build_source('chat:-2', user_id='72', chat_type='group')
        self.assertFalse(policy_for_runner_source(self.runner, source).is_admin('72'))
        await self.dispatch('/connectmax revoke')
        self.assertFalse(self.max._authorized('72', '-2', 'chat'))
        self.assertNotIn('72', self.max.config.extra.get('group_allow_from') or [])

    async def test_all_participants_can_speak_without_names_only_in_free_group(self):
        await self.grant()
        from dataclasses import replace
        before = self.max.connect_policy()
        self.max.config.extra['free_response_chats'] = ['-2']
        self.max.settings = replace(self.max.settings, free_response_chats=frozenset({'-2'}))
        self.assertEqual(self.max.connect_policy(), before)
        events = []
        async def handle(event):
            events.append(event)
            event._gateway_accepted = True
        self.max.handle_message = handle
        for chat in [-3, -2]:
            update = self.claim_update('', user=72, chat=chat, kind='chat')
            update['message']['body'] = {'text': 'Привет всем', 'mid': str(chat)}
            await self.max.process_update(update)
        self.assertEqual([event.text for event in events], ['Привет всем'])

    async def test_in_place_policy_tightening_invalidates_grant_and_derived_sender(self):
        await self.grant()
        self.assertTrue(self.max._authorized('72', '-2', 'chat'))
        old_policy = self.max.connect_policy()
        self.max.config.extra['group_allow_from'].clear()
        self.max.sync_connect_grants()
        self.assertNotEqual(self.max.connect_policy(), old_policy)
        self.assertFalse(self.max._authorized('72', '-2', 'chat'))
        self.assertEqual(self.max.config.extra['group_allow_from'], [])
        self.assertEqual(self.max.connect_store.group_chats(policy=old_policy), set())

    async def test_global_allowlist_still_refuses_other_participants(self):
        await self.grant()
        with patch.dict('os.environ', {'GATEWAY_ALLOWED_USERS': '71'}):
            self.assertFalse(self.max._authorized('72', '-2', 'chat'))
        self.assertNotIn('72', self.max.config.extra.get('group_allow_from') or [])

    async def test_name_trigger_reaches_native_ingress_only_for_humans_in_exact_group(self):
        await self.grant()
        from gateway.platforms.helpers import compile_mention_patterns
        self.max._mention_patterns = compile_mention_patterns([r'лютик\b'], log_prefix='fixture', platform_label='max')
        events = []
        async def handle(event):
            events.append(event)
            event._gateway_accepted = True
        self.max.handle_message = handle
        def update(user=72, chat=-2, kind='chat', bot=False):
            message = self.claim_update('', user=user, chat=chat, kind=kind)
            message['message']['sender']['is_bot'] = bot
            message['message']['body'] = {'text': 'ЛЮТИК, помоги', 'mid': str((user, chat, kind, bot))}
            return message
        with patch.object(self.max, '_attachments', new_callable=AsyncMock) as media:
            for candidate in [update(chat=-3), update(kind='dialog'), update(bot=True)]:
                await self.max.process_update(candidate)
            self.assertEqual(events, [])
            media.assert_not_awaited()
            await self.max.process_update(update())
        self.assertEqual([e.text for e in events], ['ЛЮТИК, помоги'])

    async def test_restart_rebuilds_observed_sender_without_broadening_other_chats(self):
        await self.grant()
        from gateway.config import load_gateway_config, Platform
        config = load_gateway_config().platforms[Platform('max')]
        config.token = 'synthetic-token'
        candidate = self.runner._create_adapter(Platform('max'), config)
        self.assertIsNotNone(candidate)
        self.addAsyncCleanup(candidate.disconnect)
        self.runner.adapters[Platform('max')] = candidate
        candidate.set_authorization_check(self.runner._make_adapter_auth_check(Platform('max')))
        candidate.load_connect_grants()
        self.assertTrue(candidate._authorized('73', '-2', 'chat'))
        self.assertFalse(candidate._authorized('73', '-3', 'chat'))
        self.assertFalse(candidate._authorized('73', '99', 'dialog'))

"""Group-wide grants remain exact-chat capabilities, not global sender grants."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from hermes_max.connect_store import Candidate, ConnectDenied, ConnectStore, Origin
import test_connectmax_native as native


class StoreAll(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000
        self.path = Path(self.temp.name) / 'connect.sqlite3'
        self.store = ConnectStore(self.path, clock=lambda: self.now)
        self.addCleanup(lambda: self.store.close())
        self.origin = Origin('default', self.temp.name, 'telegram', '10', '', '7', 'default')
        self.policy = 'policy'

    def ready(self, candidate, mode='pair'):
        self.now += 61
        code = self.store.issue(self.origin, self.policy, mode=mode)
        request = self.store.claim(code, candidate)
        self.assertIsNotNone(request)
        self.store.notice_started(request)
        self.store.notice_done(request)
        return request

    def owner(self):
        request = self.ready(Candidate('71', '91', 'dialog'))
        self.assertTrue(self.store.confirm(request, self.origin, self.policy))

    def test_all_known_owner_only_and_no_dialog_or_candidate_mode_injection(self):
        code = self.store.issue(self.origin, self.policy, mode='all')
        self.assertIsNone(self.store.claim(code, Candidate('71', '-2', 'chat')))
        self.owner()
        code = self.store.issue(self.origin, self.policy, mode='all')
        self.assertIsNone(self.store.claim(code, Candidate('71', '91', 'dialog')))
        self.assertIsNone(self.store.claim(code, Candidate('72', '-2', 'chat')))
        self.assertIsNone(self.store.claim(code, Candidate('71', '-2', 'chat_all')))
        self.assertIsNotNone(self.store.claim(code, Candidate('71', '-2', 'chat')))
        self.assertIsNone(self.store.claim(code, Candidate('71', '-3', 'chat')))

    def test_pair_cannot_escalate_and_all_scope_is_durable(self):
        self.owner()
        request = self.ready(Candidate('71', '-2', 'chat'))
        self.assertTrue(self.store.confirm(request, self.origin, self.policy))
        self.assertFalse(self.store.permits('72', '-2', 'chat', policy=self.policy))
        request = self.ready(Candidate('71', '-2', 'chat'), 'all')
        self.assertEqual(self.store.pending(request)[3].kind, 'chat_all')
        self.assertFalse(self.store.permits('72', '-2', 'chat', policy=self.policy))
        self.assertFalse(self.store.confirm(request, replace(self.origin, actor='8'), self.policy))
        self.assertFalse(self.store.confirm(request, self.origin, 'other'))
        self.assertTrue(self.store.confirm(request, self.origin, self.policy))
        self.assertFalse(self.store.confirm(request, self.origin, self.policy))
        self.store.close()
        self.store = ConnectStore(self.path, clock=lambda: self.now)
        self.assertTrue(self.store.permits('72', '-2', 'chat', policy=self.policy))
        for user, chat, kind in [('72', '-3', 'chat'), ('72', '-2', 'dialog'), ('72', '-2', 'channel')]:
            self.assertFalse(self.store.permits(user, chat, kind, policy=self.policy))
        self.assertFalse(self.store.permits('72', '-2', 'chat', policy='other'))
        self.assertEqual(self.store.group_chats(policy=self.policy), {'-2'})
        self.assertEqual(self.store.users(True, policy=self.policy), {'71'})
        self.store.revoke(self.origin)
        self.assertFalse(self.store.permits('72', '-2', 'chat'))
        self.assertFalse(self.store.permits('71', '91', 'dialog'))

    def test_all_grant_never_enters_sender_mirror(self):
        self.owner()
        request = self.ready(Candidate('71', '-2', 'chat'), 'all')
        self.assertTrue(self.store.confirm(request, self.origin, self.policy))
        self.assertEqual(self.store.users(True), set())
        self.assertEqual(self.store.group_chats(), {'-2'})

    def test_confirmed_all_policy_revocation_never_resurrects(self):
        self.owner()
        request = self.ready(Candidate('71', '-2', 'chat'), 'all')
        self.assertTrue(self.store.confirm(request, self.origin, self.policy))
        self.store.discard_stale_policy('changed')
        self.store.discard_stale_policy(self.policy)
        self.assertFalse(self.store.permits('72', '-2', 'chat'))
        self.assertEqual(self.store.group_chats(), set())
        code = self.store.issue(self.origin, self.policy, mode='all')
        self.assertIsNone(self.store.claim(code, Candidate('71', '-2', 'chat')))

    def test_cancel_expiry_policy_and_invalid_mode(self):
        self.owner()
        with self.assertRaises(ConnectDenied):
            self.store.issue(self.origin, self.policy, mode='global')
        for transition in ('cancel', 'expiry', 'policy', 'revoke'):
            if transition == 'revoke':
                self.owner()
            request = self.ready(Candidate('71', '-2', 'chat'), 'all')
            if transition == 'expiry':
                self.now += 301
            elif transition == 'policy':
                self.store.discard_stale_policy('changed')
            else:
                getattr(self.store, transition)(self.origin)
            self.assertFalse(self.store.confirm(request, self.origin, self.policy))
            self.assertFalse(self.store.permits('72', '-2', 'chat'))
            if transition == 'policy':
                self.owner()


class NativeAll(unittest.IsolatedAsyncioTestCase):
    # Attributes provisioned by the existing real directory-loader fixture.
    sent: list
    max: Any
    telegram: Any
    runner: Any
    coordinator: Any
    source: Any
    asyncSetUp = native.NativeFlow.asyncSetUp
    dispatch = native.NativeFlow.dispatch
    claim_update = native.NativeFlow.claim_update
    ready_request = native.NativeFlow.ready_request

    async def owner(self):
        request = await self.ready_request()
        await self.dispatch('/connectmax confirm ' + request)

    async def all_request(self):
        await self.dispatch('/connectmax all')
        self.assertIn('всех участников', self.sent[-1][1])
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(code, chat=-2, kind='chat'))
        self.assertIn('всех участников', self.sent[-1][1])
        return self.sent[-1][1].split('/connectmax confirm ', 1)[1].split()[0].strip('`')

    async def test_native_confirmation_uses_persisted_all_scope_and_revoke(self):
        await self.owner()
        request = await self.all_request()
        store = self.max.connect_store
        self.assertFalse(store.permits('72', '-2', 'chat'))
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(store.permits('72', '-2', 'chat'))
        self.assertIn('всех участников', self.sent[-1][1])
        self.assertNotIn('*', self.max.config.extra.get('group_allow_from', []))
        from gateway.slash_access import policy_for_runner_source
        source = self.max.build_source('chat:-2', user_id='72', chat_type='group')
        self.assertFalse(policy_for_runner_source(self.runner, source).is_admin('72'))
        await self.dispatch('/connectmax revoke')
        self.assertFalse(store.permits('72', '-2', 'chat'))

    async def test_native_all_requires_private_home_and_known_owner(self):
        await self.dispatch('/connectmax all')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        before = len(self.sent)
        await self.max.process_update(self.claim_update(code, chat=-2, kind='chat'))
        self.assertEqual(len(self.sent), before)
        self.source.chat_type = 'group'
        self.telegram.config.extra['group_allow_admin_from'] = ['7']
        await self.dispatch('/connectmax all')
        self.assertEqual(len(self.sent), before)

    async def test_native_wrong_actor_policy_change_cancel(self):
        await self.owner()
        request = await self.all_request()
        self.telegram.config.extra.update(allow_admin_from=['7', '8'], allow_from=['7', '8'])
        other = self.telegram.build_source('10', user_id='8', chat_type='dm', thread_id='4')
        self.runner._canonicalize(other)
        await self.dispatch('/connectmax confirm ' + request, other)
        self.assertFalse(self.max.connect_store.permits('72', '-2', 'chat'))
        await self.dispatch('/connectmax cancel ' + request)
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(self.max.connect_store.permits('72', '-2', 'chat'))
        request = await self.all_request()
        self.max.config.extra['group_allow_admin_from'] = ['901']
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(self.max.connect_store.permits('72', '-2', 'chat'))

    async def test_native_all_preserves_external_allowlist_refusal(self):
        from unittest.mock import patch
        await self.owner()
        await self.dispatch('/connectmax all')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        before = len(self.sent)
        with patch.dict('os.environ', {'GATEWAY_ALLOWED_USERS': '999'}):
            await self.max.process_update(self.claim_update(code, chat=-2, kind='chat'))
        self.assertEqual(len(self.sent), before)
        self.assertFalse(self.max.connect_store.permits('72', '-2', 'chat'))

    async def test_button_notice_contains_warning_and_shared_action_is_single_use(self):
        await self.owner()
        notices = []
        class Buttons:
            async def notice(buttons, gateway, source, origin, request, text):
                notices.append((request, text))
                return True
        self.coordinator.buttons = Buttons()
        await self.dispatch('/connectmax all')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(code, chat=-2, kind='chat'))
        request, warning = notices[0]
        self.assertIn('всех участников', warning)
        self.assertIn('chat:-2', warning)
        self.assertIn('будущих', warning)
        self.assertFalse(self.max.connect_store.permits('72', '-2', 'chat'))
        self.coordinator.action(self.runner, self.source, request, 'confirm')
        self.assertTrue(self.max.connect_store.permits('72', '-2', 'chat'))
        with self.assertRaises(ValueError):
            self.coordinator.action(self.runner, self.source, request, 'confirm')

    async def test_native_expiry_and_home_change_prevent_all_confirmation(self):
        await self.owner()
        request = await self.all_request()
        store = self.max.connect_store
        now = store.clock()
        store.clock = lambda: now + 301
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(store.permits('72', '-2', 'chat'))
        store.clock = lambda: now + 302
        request = await self.all_request()
        self.telegram.config.home_channel.scope_id = 'different'
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(store.permits('72', '-2', 'chat'))

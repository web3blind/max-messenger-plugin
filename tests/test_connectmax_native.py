"""Native authorization/dispatcher consumers with only network boundary replaced."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from gateway.config import GatewayConfig, PlatformConfig, Platform, HomeChannel
from gateway.platforms.base import SendResult
from gateway.platforms.event import MessageEvent


class NativeFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from hermes_cli.plugins import discover_plugins
        discover_plugins()
        # Bootstrap provisioning is an external installer boundary, not auth/dispatch.
        # unittest is not recognized as a runtime consumer by this core release.
        with patch('hermes_cli.venv_sync.prepare_launch', return_value=None), patch('pm.environments.activate_dependencies'):
            from gateway.run import GatewayRunner
        from hermes_constants import set_hermes_home_override, reset_hermes_home_override

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        token = set_hermes_home_override(self.home)
        self.addCleanup(reset_hermes_home_override, token)
        import shutil
        from hermes_cli.plugins import get_plugin_manager
        from gateway.platform_registry import platform_registry
        shutil.copytree(Path(__file__).resolve().parents[1], self.home / 'plugins' / 'max-platform',
                        ignore=shutil.ignore_patterns('dist', '__pycache__'))
        (self.home / 'config.yaml').write_text('plugins:\n  enabled: [max-platform]\n  isolation: in_process\nplatforms:\n  max:\n    enabled: false\n')
        manager = get_plugin_manager()
        manager.discover_and_load()
        entry = platform_registry.get('max')
        self.coordinator = entry.adapter_factory.__self__
        MaxAdapter = type(entry.adapter_factory(PlatformConfig()))
        self.runner = object.__new__(GatewayRunner)
        self.runner.config = GatewayConfig(multiplex_profiles=False)
        self.runner._primary_profile_name = 'default'
        self.runner._profile_adapters = {}
        self.runner._profile_configs = {}
        self.runner.pairing_store = None
        from gateway.config import load_gateway_config
        (self.home / 'config.yaml').write_text("plugins:\n  enabled: [max-platform]\n  isolation: in_process\nplatforms:\n  max:\n    enabled: false\n    allow_admin_from: ['900']\n    group_allow_admin_from: ['900']\n    extra:\n      allowed_users: []\n")
        self.max_config = load_gateway_config().platforms[Platform('max')]
        self.max_config.token = 'synthetic-token'
        self.max = self.runner._create_adapter(Platform('max'), self.max_config)
        self.assertIsNotNone(self.max)
        self.telegram = MaxAdapter(PlatformConfig(extra={'allowed_users': ['7']}), state_dir=self.home / 'dummy')
        self.telegram.platform = Platform.TELEGRAM
        self.runner.adapters = {Platform('max'): self.max, Platform.TELEGRAM: self.telegram}
        self.runner.config.platforms = {
            Platform('max'): self.max_config,
            Platform.TELEGRAM: PlatformConfig(home_channel=HomeChannel(Platform.TELEGRAM, '10', 'fixture', thread_id='4'),
                                             extra={'allow_from': ['7'], 'allow_admin_from': ['7']})}
        self.telegram.config = self.runner.config.platforms[Platform.TELEGRAM]
        self.max.set_authorization_check(self.runner._make_adapter_auth_check(Platform('max')))
        self.sent = []
        async def send(chat_id, text, **kwargs):
            self.sent.append((chat_id, text, kwargs))
            return SendResult(success=True, message_id='notice')
        self.telegram.send = send
        self.source = self.telegram.build_source('10', user_id='7', chat_type='dm', thread_id='4')
        self.runner._canonicalize(self.source)
        self.addCleanup(lambda: self.max.connect_store.close() if self.max.connect_store else None)

    async def dispatch(self, text, source=None):
        event = MessageEvent(text, source=source or self.source)
        result = await self.runner._hm_pre_gateway_dispatch_hook(event, event.source)
        self.assertIsNone(result)
        self.assertEqual(event.text, '')

    def claim_update(self, code, user=71, chat=91, kind='dialog'):
        return {'update_type': 'message_created', 'message': {
            'sender': {'user_id': user, 'is_bot': False},
            'recipient': {'chat_id': chat, 'chat_type': kind},
            'body': {'text': '/connectmax ' + code, 'mid': 'claim',
                     'attachments': [{'type': 'video'}]}}}

    async def test_issue_unpaired_claim_exact_home_confirm_native_acl_restart(self):
        await self.dispatch('/connectmax')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        with patch.object(self.max, '_attachments', side_effect=AssertionError('no media')):
            self.assertTrue(await self.max.process_update(self.claim_update(code)))
        request = self.sent[-1][1].split('/connectmax confirm ', 1)[1].split()[0].strip('`')
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max.settings.permits('71', '91', 'dialog', grants=self.max.connect_store))
        self.assertTrue(self.max._authorization_check('71', 'dm', 'chat:91'))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.max._authorized('72', '91', 'dialog'))
        self.assertFalse(self.max._authorized('71', '92', 'dialog'))
        from gateway.slash_access import policy_for_runner_source
        source = self.max.build_source('chat:91', user_id='71', chat_type='dm')
        self.assertFalse(policy_for_runner_source(self.runner, source).is_admin('71'))
        MaxAdapter = type(self.max)
        from gateway.config import load_gateway_config
        (self.home / 'config.yaml').write_text("platforms:\n  max:\n    enabled: false\n    allow_admin_from: ['900']\n    group_allow_admin_from: ['900']\n    extra:\n      allowed_users: []\n")
        fresh = load_gateway_config().platforms[Platform('max')]
        fresh.token = 'synthetic-token'
        restarted = self.runner._create_adapter(Platform('max'), fresh)
        self.assertIsNotNone(restarted)
        self.addCleanup(lambda: restarted.connect_store.close() if restarted.connect_store else None)
        self.runner.adapters[Platform('max')] = restarted
        restarted.set_authorization_check(self.runner._make_adapter_auth_check(Platform('max')))
        restarted.load_connect_grants()
        self.assertTrue(restarted._authorized('71', '91', 'dialog'))

    async def test_ordinary_home_participant_and_wrong_thread_fail_closed(self):
        await self.dispatch('/connectmax', self.telegram.build_source('10', user_id='8', chat_type='dm', thread_id='4'))
        self.assertEqual(self.sent, [])
        wrong = self.telegram.build_source('10', user_id='7', chat_type='dm', thread_id='5')
        self.runner._canonicalize(wrong)
        await self.dispatch('/connectmax', wrong)
        self.assertEqual(self.sent, [])

    async def test_real_native_instantiation_accepts_injected_session_policy(self):
        from gateway.config import load_gateway_config
        config = load_gateway_config().platforms[Platform('max')]
        config.token = 'synthetic-token'
        adapter = self.runner._create_adapter(Platform('max'), config)
        self.assertIsNotNone(adapter)
        self.assertIs(adapter.gateway_runner, self.runner)

    async def test_scope_change_cannot_confirm_old_home_request(self):
        await self.dispatch('/connectmax')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(code))
        request = self.sent[-1][1].split('/connectmax confirm ', 1)[1].split()[0].strip('`')
        self.telegram.config.home_channel.scope_id = 'tenant-B'
        new = self.telegram.build_source('10', user_id='7', chat_type='dm', thread_id='4', scope_id='tenant-B')
        self.runner._canonicalize(new)
        await self.dispatch('/connectmax confirm ' + request, new)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def ready_request(self):
        await self.dispatch('/connectmax')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(code))
        return self.sent[-1][1].split('/connectmax confirm ', 1)[1].split()[0].strip('`')

    async def test_issuance_cancellation_invalidates_even_partially_delivered_code(self):
        import asyncio
        async def cancelled(*args, **kwargs):
            raise asyncio.CancelledError()
        self.telegram.send = cancelled
        event = MessageEvent('/connectmax', source=self.source)
        with self.assertRaises(asyncio.CancelledError):
            await self.coordinator.pre_dispatch(event=event, gateway=self.runner)
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)

    async def test_home_change_and_rights_loss_before_confirm(self):
        request = await self.ready_request()
        self.telegram.config.extra['allow_admin_from'] = ['8']
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.telegram.config.extra['allow_admin_from'] = ['7']
        self.telegram.config.home_channel.chat_id = '11'
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_wrong_initiator_cannot_confirm_even_when_independent_admin(self):
        request = await self.ready_request()
        self.telegram.config.extra.update(allow_admin_from=['7', '8'], allow_from=['7', '8'])
        other = self.telegram.build_source('10', user_id='8', chat_type='dm', thread_id='4')
        self.runner._canonicalize(other)
        await self.dispatch('/connectmax confirm ' + request, other)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_notification_timeout_cannot_arm_confirmation(self):
        await self.dispatch('/connectmax')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        async def timeout(*args, **kwargs):
            raise TimeoutError()
        self.telegram.send = timeout
        await self.max.process_update(self.claim_update(code))
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_cancel_and_revoke_never_resurrect_stale_pending(self):
        request = await self.ready_request()
        await self.dispatch('/connectmax cancel ' + request)
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        request = await self.ready_request()
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        await self.dispatch('/connectmax revoke')
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.max._authorization_check('71', 'dm', 'chat:91'))
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_explicit_native_admin_policies_are_required_on_both_sides(self):
        self.telegram.config.extra.pop('allow_admin_from')
        await self.dispatch('/connectmax')
        self.assertEqual(self.sent, [])
        self.telegram.config.extra['allow_admin_from'] = ['7']
        self.max.config.extra.pop('group_allow_admin_from')
        await self.dispatch('/connectmax')
        self.assertFalse(any('Код: ' in row[1] for row in self.sent))

    async def test_groups_require_same_bound_owner_and_only_user_chat_pair(self):
        request = await self.ready_request()
        await self.dispatch('/connectmax confirm ' + request)
        await self.dispatch('/connectmax')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        before = len(self.sent)
        await self.max.process_update(self.claim_update(code, user=72, chat=-2, kind='chat'))
        self.assertEqual(len(self.sent), before)
        await self.max.process_update(self.claim_update(code, user=71, chat=-2, kind='chat'))
        request = self.sent[-1][1].split('/connectmax confirm ', 1)[1].split()[0].strip('`')
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '-2', 'chat'))
        self.assertTrue(self.max._authorization_check('71', 'group', 'chat:-2'))
        self.assertFalse(self.max._authorized('72', '-2', 'chat'))
        self.assertFalse(self.max._authorized('71', '-3', 'chat'))

    async def test_native_env_allowlist_refusal_is_not_bypassed(self):
        await self.dispatch('/connectmax')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        with patch.dict('os.environ', {'GATEWAY_ALLOWED_USERS': '999'}):
            await self.max.process_update(self.claim_update(code))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM grants').fetchone()[0], 0)
        self.assertEqual(self.max.connect_store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)

    async def test_config_revocation_change_invalidates_existing_grant(self):
        request = await self.ready_request()
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.max.config.extra['allow_from'] = ['999']
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_old_policy_restoration_does_not_resurrect_revoked_grants(self):
        request = await self.ready_request()
        await self.dispatch('/connectmax confirm ' + request)
        self.max.config.extra['allow_admin_from'] = ['901']
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        self.max.config.extra['allow_admin_from'] = ['900']
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

    async def test_non_telegram_home_uses_same_native_flow_and_exact_thread(self):
        platform = Platform.SLACK
        self.runner.adapters.pop(Platform.TELEGRAM)
        self.runner.adapters[platform] = self.telegram
        config = self.runner.config.platforms.pop(Platform.TELEGRAM)
        self.runner.config.platforms[platform] = config
        config.home_channel.platform = platform
        self.telegram.platform = platform
        self.source = self.telegram.build_source('10', user_id='7', chat_type='dm', thread_id='4')
        self.runner._canonicalize(self.source)
        request = await self.ready_request()
        self.assertEqual(self.sent[-1][2]['metadata']['thread_id'], '4')
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))

    async def test_independently_trusted_max_home_does_not_promote_candidate(self):
        from importlib import import_module
        self.max.config.extra.update(allowed_users=['900'], allow_from=['900'])
        Settings = import_module(type(self.max).__module__.rsplit('.', 1)[0] + '.config').Settings
        self.max.settings = Settings.from_platform(self.max.config)
        self.max._connect_base_allow['allow_from'] = ['900']
        self.max._connect_mirror['allow_from'] = ['900']
        self.max.config.home_channel = HomeChannel(Platform('max'), 'chat:901', 'trusted MAX home')
        self.max.send = self.telegram.send
        async def send_copy(chat_id, text, copy_text, **kwargs):
            self.max.clipboard_button(copy_text)
            return await self.telegram.send(chat_id, text, **kwargs)
        self.max.send_copy = send_copy
        self.source = self.max.build_source('chat:901', user_id='900', chat_type='dm')
        self.runner._canonicalize(self.source)
        request = await self.ready_request()
        self.assertEqual(self.sent[-1][0], 'chat:901')
        await self.dispatch('/connectmax confirm ' + request)
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        from gateway.slash_access import policy_for_runner_source
        self.assertFalse(policy_for_runner_source(self.runner,
            self.max.build_source('chat:91', user_id='71', chat_type='dm')).is_admin('71'))

    async def test_max_control_preserves_selected_project_thread_before_home_dispatch(self):
        from importlib import import_module
        package = type(self.max).__module__.rsplit('.', 1)[0]
        self.max.config.extra.update(allowed_users=['900'], allow_from=['900'])
        self.max.settings = import_module(package + '.config').Settings.from_platform(self.max.config)
        self.max._connect_base_allow['allow_from'] = ['900']
        self.max._connect_mirror['allow_from'] = ['900']
        self.max._state()
        self.addCleanup(self.max.projects.close)
        project = self.max.projects.create('chat:901', '900', 'Home')
        self.max.projects.select('chat:901', '900', project.id)
        captured = []
        async def receive(event):
            captured.append(event.source.thread_id)
            event._gateway_accepted = True
        with patch.object(self.max, 'handle_message', receive):
            update = self.claim_update('', user=900, chat=901)
            update['message']['body']['text'] = '/connectmax'
            await self.max.process_update(update)
        self.assertEqual(captured, [project.thread_id])

    async def test_native_registered_command_fails_closed_without_live_gateway(self):
        from hermes_cli.plugins import get_plugin_command_handler
        from hermes_cli.plugin_command_dispatch import invoke_plugin_command
        handler = get_plugin_command_handler('connectmax')
        self.assertIsNotNone(handler)
        reply = invoke_plugin_command(handler, '', source=None, platform='cli')
        self.assertTrue(isinstance(reply, str) and 'Код:' not in reply)
        self.assertEqual(self.sent, [])

    async def test_poller_and_real_webhook_share_private_unpaired_handshake(self):
        import importlib
        import aiohttp
        package = type(self.max).__module__.rsplit('.', 1)[0]
        Queue = importlib.import_module(package + '.ingress').Queue
        Poller = importlib.import_module(package + '.transport_polling').Poller
        Webhook = importlib.import_module(package + '.transport_webhook').Webhook
        scope = str(self.max.state_dir.resolve())
        for transport in ('polling', 'webhook'):
            await self.dispatch('/connectmax')
            code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
            update = self.claim_update(code)
            path = self.home / (transport + '.sqlite3')
            queue = Queue(path, control_scope=scope)
            try:
                if transport == 'polling':
                    class Client:
                        async def request(self, *args, **kwargs):
                            return {'marker': 1, 'updates': [update]}
                    await Poller(Client(), queue).poll_once()
                else:
                    webhook = Webhook(queue, 'fixture-secret')
                    port = await webhook.start()
                    try:
                        async with aiohttp.ClientSession() as session:
                            async with session.post(f'http://127.0.0.1:{port}/max', json=update,
                                headers={'X-Max-Bot-Api-Secret': 'fixture-secret'}) as response:
                                self.assertEqual(response.status, 200)
                    finally:
                        await webhook.stop()
                self.assertFalse(code.encode() in path.read_bytes())
                self.assertEqual(await queue.deliver(self.max.process_update), 1)
                self.assertFalse(code in self.sent[-1][1])
                self.assertIn('/connectmax confirm ', self.sent[-1][1])
                self.assertFalse(self.max._authorized('71', '91', 'dialog'))
                self.assertFalse((self.home / 'state.db').exists())
            finally:
                queue.close()

    async def test_cross_profile_code_and_home_are_not_ambient_launch_profile(self):
        import os
        import shutil
        from hermes_cli.profiles import get_profile_dir
        name = 'connectmax-fixture-secondary'
        secondary_home = get_profile_dir(name)
        self.assertTrue(secondary_home.is_relative_to(Path(os.environ['HERMES_HOME'])))
        secondary_home.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, secondary_home)
        (secondary_home / 'config.yaml').write_text('platforms: {}\n')
        self.runner.config.multiplex_profiles = True
        secondary_config = GatewayConfig(multiplex_profiles=True)
        max_config = PlatformConfig(token='synthetic-token', extra={'allowed_users': [],
            'allow_admin_from': ['900'], 'group_allow_admin_from': ['900']})
        MaxAdapter = type(self.max)
        other_max = MaxAdapter(max_config, state_dir=secondary_home / 'max-platform', connect_handler=self.coordinator.claim)
        other_max.set_owner_profile(name)
        home_config = PlatformConfig(home_channel=HomeChannel(Platform.TELEGRAM, '20', 'fixture', thread_id='6'),
                                    extra={'allow_from': ['8'], 'allow_admin_from': ['8']})
        other_home = MaxAdapter(PlatformConfig(), state_dir=secondary_home / 'dummy')
        other_home.platform = Platform.TELEGRAM
        other_home.config = home_config
        other_home.set_owner_profile(name)
        other_home.send = self.telegram.send
        secondary_config.platforms = {Platform('max'): max_config, Platform.TELEGRAM: home_config}
        self.runner._profile_configs[name] = secondary_config
        self.runner._profile_adapters[name] = {Platform('max'): other_max, Platform.TELEGRAM: other_home}
        other_max.set_authorization_check(self.runner._make_adapter_auth_check(Platform('max'), profile_name=name))
        self.addCleanup(lambda: other_max.connect_store.close() if other_max.connect_store else None)
        source = other_home.build_source('20', user_id='8', chat_type='dm', thread_id='6')
        self.runner._canonicalize(source)
        await self.dispatch('/connectmax', source)
        self.assertEqual(self.sent[-1][0], '20')
        code = self.sent[-1][1].split('Код: ', 1)[1].split()[0].strip('`')
        count = len(self.sent)
        await self.max.process_update(self.claim_update(code))
        self.assertEqual(len(self.sent), count)
        await other_max.process_update(self.claim_update(code))
        request = self.sent[-1][1].split('/connectmax confirm ', 1)[1].split()[0].strip('`')
        await self.dispatch('/connectmax confirm ' + request)
        self.assertFalse(other_max._authorized('71', '91', 'dialog'))
        await self.dispatch('/connectmax confirm ' + request, source)
        self.assertTrue(other_max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))

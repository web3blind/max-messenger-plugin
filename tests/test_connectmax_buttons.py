"""Native SDK dispatch with synthetic remote boundaries; no live credentials."""
import datetime
import json
import re
import unittest
import test_connectmax_native as native
from gateway.config import Platform
from telegram import Update
from telegram.ext import Application
from telegram.request import BaseRequest


class Remote(BaseRequest):
    def __init__(self):
        self.calls = []
        self.mid = 100
        self.edit_hook = None
        self.fail_edit = False

    @property
    def read_timeout(self):
        return 1

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **kwargs):
        name = url.rsplit('/', 1)[-1]
        data = request_data.parameters if request_data else {}
        self.calls.append((name, data))
        if name == 'getMe':
            value = {'id': 999, 'is_bot': True, 'first_name': 'Fixture', 'username': 'fixture_bot'}
        elif name == 'sendMessage':
            self.mid += 1
            value = {'message_id': self.mid, 'date': 1, 'chat': {'id': int(data['chat_id']), 'type': 'private'},
                     'from': {'id': 999, 'is_bot': True, 'first_name': 'Fixture'}, 'text': data['text']}
        elif name == 'editMessageReplyMarkup':
            if self.edit_hook:
                await self.edit_hook(data)
            if self.fail_edit:
                return 400, json.dumps({'ok': False, 'description': 'fixture edit refused'}).encode()
            value = True
        else:
            value = True
        return 200, json.dumps({'ok': True, 'result': value}).encode()


class Buttons(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeFlow.asyncSetUp
    dispatch = native.NativeFlow.dispatch
    claim_update = native.NativeFlow.claim_update

    async def telegram_home(self):
        from plugins.platforms.telegram.adapter import TelegramAdapter
        self.remote = Remote()
        self.app = Application.builder().token('123:synthetic').request(self.remote).updater(None).build()
        await self.app.initialize()
        self.addAsyncCleanup(self.app.shutdown)
        self.telegram = TelegramAdapter(self.runner.config.platforms[Platform.TELEGRAM])
        self.telegram._app = self.app
        self.telegram._bot = self.app.bot
        self.runner.adapters[Platform.TELEGRAM] = self.telegram
        self.telegram.gateway_runner = self.runner
        self.telegram.set_authorization_check(self.runner._make_adapter_auth_check(Platform.TELEGRAM))
        self.source = self.telegram.build_source('10', user_id='7', chat_type='dm', thread_id='4')
        self.runner._canonicalize(self.source)
        self.telegram._wire_plugin_handlers(self.app)
        self.telegram._register_handlers(self.app)
        self.assertIn(self.telegram, self.coordinator.buttons.transports)

    def callback(self, token, *, actor=7, mid=None, chat=10, thread=4, bot=False):
        return Update.de_json({'update_id': 5, 'callback_query': {'id': 'fixture-click', 'chat_instance': 'fixture',
            'from': {'id': actor, 'is_bot': bot, 'first_name': 'Actor'}, 'data': token,
            'message': {'message_id': mid or self.remote.mid, 'date': 1,
                'chat': {'id': chat, 'type': 'private'}, 'message_thread_id': thread, 'is_topic_message': True,
                'from': {'id': 999, 'is_bot': True, 'first_name': 'Fixture'}, 'text': 'Notice'}}}, self.app.bot)

    def tokens(self):
        edits = [d for n, d in self.remote.calls if n == 'editMessageReplyMarkup']
        self.assertTrue(edits, 'Pending notice must carry native confirmation buttons')
        keyboard = edits[-1]['reply_markup']
        if isinstance(keyboard, str):
            keyboard = json.loads(keyboard)
        return [b['callback_data'] for row in keyboard['inline_keyboard'] for b in row]

    async def pending_telegram(self):
        await self.dispatch('/connectmax')
        text = [d['text'] for n, d in self.remote.calls if n == 'sendMessage'][-1]
        code = re.sub(r'\\(.)', r'\1', text.split('Код: ', 1)[1].split()[0].strip('`'))
        await self.max.process_update(self.claim_update(code))
        self.assertTrue(any(n == 'editMessageReplyMarkup' for n, d in self.remote.calls), repr(self.remote.calls))
        return self.tokens()

    async def test_telegram_real_sdk_dispatch_grants_exact_pair(self):
        await self.telegram_home()
        tokens = await self.pending_telegram()
        self.assertEqual(len(tokens), 2)
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.app.process_update(self.callback(tokens[0]))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.max._authorized('71', '92', 'dialog'))
        from gateway.slash_access import policy_for_runner_source
        self.assertFalse(policy_for_runner_source(self.runner, self.max.build_source('chat:91', user_id='71', chat_type='dm')).is_admin('71'))

    async def max_home(self):
        from gateway.config import HomeChannel
        from dataclasses import replace
        self.max.settings = replace(self.max.settings, allowed_users=frozenset({'900'}))
        self.max.config.extra['allowed_users'] = ['900']
        self.max.config.extra['allow_from'] = ['900']
        self.max._connect_base_allow['allow_from'] = ['900']
        self.max._connect_mirror['allow_from'] = ['900']
        self.max._state()
        self.addCleanup(self.max.projects.close)
        project = self.max.projects.create('chat:10', '900', 'Fixture')
        self.max.projects.select('chat:10', '900', project.id)
        self.max.config.home_channel = HomeChannel(Platform('max'), 'chat:10', 'fixture', thread_id=project.thread_id)
        self.source = self.max.build_source('chat:10', user_id='900', chat_type='dm', thread_id=project.thread_id)
        self.runner._canonicalize(self.source)
        self.max_calls = []
        async def request(method, path, **kwargs):
            self.max_calls.append((method, path, kwargs))
            if method == 'POST' and path == '/messages':
                return {'message': {'body': {'mid': 'max-notice-' + str(len(self.max_calls))}}}
            return {'success': True}
        from types import SimpleNamespace
        self.max.client = SimpleNamespace(request=request)
        self.max._wire_plugin_handlers(self.max.client)

    def max_callback(self, token, mid, *, actor=900, chat=10, bot=False):
        return {'update_type': 'message_callback', 'callback': {'callback_id': 'fixture',
                'user': {'user_id': actor, 'is_bot': bot}, 'payload': token},
                'message': {'recipient': {'chat_id': chat, 'chat_type': 'dialog'},
                            'body': {'mid': mid}}}

    async def pending_max(self):
        await self.dispatch('/connectmax')
        text = [d['json']['text'] for m, p, d in self.max_calls if m == 'POST' and p == '/messages'][-1]
        code = text.split('Код: ', 1)[1].split()[0].strip('`')
        await self.max.process_update(self.claim_update(code))
        edits = [d for m, p, d in self.max_calls if m == 'PUT' and p == '/messages']
        self.assertTrue(edits, 'MAX home must receive native connect buttons')
        edit = edits[-1]
        buttons = edit['json']['attachments'][0]['payload']['buttons'][0]
        self.assertEqual([b['text'] for b in buttons], ['Подключить', 'Отменить'])
        return [b['payload'] for b in buttons], edit['params']['message_id']

    async def test_max_callback_canonical_project_grants_exact_pair(self):
        await self.max_home()
        tokens, mid = await self.pending_max()
        self.assertFalse(self.max._authorized('71', '91', 'dialog'))
        await self.max.process_update(self.max_callback(tokens[0], mid))
        self.assertTrue(self.max._authorized('71', '91', 'dialog'))
        self.assertFalse(self.max._authorized('71', '92', 'dialog'))
        self.assertIn('Подключено', self.max_calls[-1][2]['json']['notification'])

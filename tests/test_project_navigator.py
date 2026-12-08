import unittest
from dataclasses import replace
from hermes_max.project_navigator import reconcile, reconcile_all
from hermes_max.client import APIError
from hermes_max.projects import ProjectStore
import test_adapter


class ManagedNavigator(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp

    def remote(self):
        self.messages, self.calls, self.pin = {}, [], None
        self.fail_post = False
        async def request(method, path, params=None, json=None):
            self.calls.append((method, path, params, json))
            if path == '/chats/-9':
                return {'type': 'chat'}
            if path == '/chats/-9/pin':
                if method == 'GET':
                    return {'message': {'body': {'mid': self.pin}} if self.pin else None}
                if method == 'PUT':
                    self.pin = json['message_id']
                if method == 'DELETE':
                    self.pin = None
                return {'success': True}
            if path == '/messages' and method == 'POST':
                if self.fail_post:
                    raise APIError(code='uncertain')
                mid = 'nav' + str(len(self.messages))
                self.messages[mid] = {'recipient': {'chat_id': -9}, 'body': dict(json, mid=mid)}
                return {'message': self.messages[mid]}
            if path == '/messages' and method == 'PUT':
                self.messages[params['message_id']]['body'].update(json)
                return {'success': True}
            if method == 'GET' and path.startswith('/messages/'):
                from copy import deepcopy
                import html
                message = deepcopy(self.messages[path.split('/')[-1]])
                message['body']['text'] = html.unescape(message['body']['text'])
                return message
            raise AssertionError((method, path))
        async def close():
            pass
        self.a.client = type('Remote', (), {'request': staticmethod(request), 'close': staticmethod(close)})()
        self.a.settings = replace(self.a.settings, project_chats=frozenset({'-9'}),
            shared_project_chats=frozenset({'-9'}), project_navigator_chats=frozenset({'-9'}))
        self.a._state()

    async def test_one_message_same_id_after_mutations_and_reopen_then_disable_reenable(self):
        self.remote()
        await reconcile_all(self.a)
        mid = self.pin
        self.assertIsNotNone(mid)
        p = self.a.projects.create('chat:-9', 'shared', 'Home')
        await reconcile(self.a, 'chat:-9')
        self.assertIn('Home', self.messages[mid]['body']['text'])
        self.assertTrue(self.messages[mid]['body']['attachments'])
        self.a.projects.close()
        self.a.projects = ProjectStore(self.a.state_dir / 'projects.sqlite3')
        self.a.projects.rename('chat:-9', 'shared', p.id, 'Renamed & <shared>')
        await reconcile_all(self.a)
        self.assertIn('Renamed', self.messages[mid]['body']['text'])
        self.assertEqual(self.pin, mid)
        self.assertEqual(len([c for c in self.calls if c[:2] == ('POST', '/messages')]), 1)
        self.a.settings = replace(self.a.settings, project_navigator_chats=frozenset())
        await reconcile_all(self.a)
        self.assertIsNone(self.pin)
        self.assertEqual(self.messages[mid]['body']['attachments'], [])
        self.a.settings = replace(self.a.settings, project_navigator_chats=frozenset({'-9'}))
        await reconcile_all(self.a)
        self.assertEqual(self.pin, mid)
        self.assertEqual(len(self.messages), 1)
        self.a.settings = replace(self.a.settings, project_chats=frozenset())
        await reconcile_all(self.a)
        self.assertIsNone(self.pin)

    async def test_foreign_pin_and_uncertain_create_never_replaced_or_reposted(self):
        self.remote()
        self.pin = 'foreign'
        await reconcile_all(self.a)
        self.assertEqual(self.messages, {})
        self.assertEqual(self.pin, 'foreign')
        self.pin = None
        self.fail_post = True
        await reconcile_all(self.a)
        await reconcile_all(self.a)
        self.assertEqual(len([c for c in self.calls if c[:2] == ('POST', '/messages')]), 1)
        self.assertEqual(self.a.projects.navigator('chat:-9')['state'], 'creating')

    async def test_no_pin_option_no_side_effect_and_personal_nav_hides_names(self):
        self.remote()
        self.a.settings = replace(self.a.settings, project_navigator_chats=frozenset())
        await reconcile_all(self.a)
        self.assertEqual(self.calls, [])
        self.a.projects.create('chat:-9', '7', 'Never public')
        self.a.settings = replace(self.a.settings, project_navigator_chats=frozenset({'-9'}), shared_project_chats=frozenset())
        await reconcile_all(self.a)
        text = self.messages[self.pin]['body']['text']
        self.assertNotIn('Never public', text)
        self.pin = 'foreign'
        before = len(self.calls)
        self.a.settings = replace(self.a.settings, project_navigator_chats=frozenset())
        await reconcile_all(self.a)
        self.assertFalse(any(c[0] in {'PUT', 'DELETE', 'POST'} and c[1].endswith('/pin') for c in self.calls[before:]))
        self.assertEqual(self.messages['nav0']['body']['attachments'], [])
        self.assertEqual(self.pin, 'foreign')

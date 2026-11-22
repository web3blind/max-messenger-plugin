"""Offline ID extraction must not echo text, tokens, URLs, or foreign nested IDs."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


def event():
    return {'update_type': 'message_created', 'timestamp': 1, 'message': {
        'sender': {'user_id': 9007199254740993, 'is_bot': False},
        'recipient': {'chat_id': -420, 'chat_type': 'dialog', 'user_id': 999},
        'body': {'mid': 'mid.private', 'text': 'PRIVATE-TEXT', 'attachments': [
            {'type': 'file', 'payload': {'url': 'https://cdn.invalid/SECRET', 'token': 'SECRET'}}]},
        'link': {'type': 'forward', 'sender': {'user_id': 123}}}}


class IdentityTests(unittest.TestCase):
    def test_message_extracts_author_not_recipient_or_forwarded_sender(self):
        from hermes_max.ids import extract_ids
        self.assertEqual(extract_ids(event()), [{
            'update_type': 'message_created', 'user_id': '9007199254740993',
            'chat_id': '-420', 'chat_type': 'dialog', 'sender_is_bot': False,
            'user_target': 'user:9007199254740993', 'chat_target': 'chat:-420'}])

    def test_started_and_me_have_distinct_id_roles_and_chats_are_not_a_current_api(self):
        from hermes_max.ids import extract_ids
        started = {'update_type': 'bot_started', 'chat_id': 17,
                   'user': {'user_id': 5, 'is_bot': False}, 'payload': 'SECRET'}
        self.assertEqual(extract_ids(started)[0]['user_target'], 'user:5')
        self.assertEqual(extract_ids({'user_id': 999, 'is_bot': True})[0],
                         {'bot_id': '999', 'sender_is_bot': True})
        self.assertEqual(extract_ids({'chats': [{'chat_id': -2, 'type': 'chat'}]}), [])

    def test_added_event_yields_chat_type_and_action_user(self):
        from hermes_max.ids import extract_ids
        for is_channel, kind in [(True, 'channel'), (False, 'chat')]:
            added = {'update_type': 'bot_added', 'chat_id': -7,
                     'user': {'user_id': 5, 'is_bot': False}, 'is_channel': is_channel}
            result = extract_ids(added)
            self.assertEqual(result[0]['chat_target'], 'chat:-7')
            self.assertEqual(result[0]['chat_type'], kind)
            self.assertEqual(result[0]['user_id'], '5')

    def test_callback_actor_not_bot_message_sender_and_null_message(self):
        from hermes_max.ids import extract_ids
        callback = {'update_type': 'message_callback', 'callback': {
            'user': {'user_id': 5, 'is_bot': False}, 'payload': 'SECRET'},
            'message': {'sender': {'user_id': 999, 'is_bot': True},
                        'recipient': {'chat_id': 7, 'chat_type': 'dialog'}}}
        result = extract_ids(callback)[0]
        self.assertEqual(result['user_id'], '5')
        self.assertNotIn('999', json.dumps(result))
        callback['message'] = None
        result = extract_ids(callback)[0]
        self.assertEqual(result['user_id'], '5')
        self.assertNotIn('chat_id', result)

    def test_bad_ids_are_rejected_and_errors_do_not_echo_input(self):
        from hermes_max.ids import extract_ids
        for bad in [True, 1.0, '01', '9223372036854775808', 'SECRET']:
            incoming = event()
            incoming['message']['sender']['user_id'] = bad
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as caught:
                    extract_ids(incoming)
                self.assertNotIn('SECRET', str(caught.exception))
        self.assertEqual(extract_ids({'update_type': 'message_created', 'message': {'body': None}}),
                         [{'update_type': 'message_created'}])
        self.assertEqual(extract_ids({'arbitrary': {'user_id': 7}}), [])

    def test_cli_uses_stdin_only_and_does_not_echo_raw_json(self):
        run = subprocess.run([sys.executable, '-m', 'hermes_max.ids'], cwd=ROOT,
                             input=json.dumps({'updates': [event()], 'marker': 111}),
                             text=True, capture_output=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('9007199254740993', run.stdout)
        for secret in ['PRIVATE-TEXT', 'SECRET', 'mid.private', 'marker', '999', '123']:
            self.assertNotIn(secret, run.stdout + run.stderr)
        self.assertEqual(json.loads(run.stdout)[0]['chat_target'], 'chat:-420')

    def test_cli_bad_json_and_oversize_have_sanitized_errors(self):
        for data in ['{"SECRET":', 'x' * (1024 * 1024 + 1), '[[[[[[[]]]]]]]']:
            run = subprocess.run([sys.executable, '-m', 'hermes_max.ids'], cwd=ROOT,
                                 input=data, text=True, capture_output=True, timeout=10)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(run.stdout, '')
            self.assertNotIn('SECRET', run.stderr)
            self.assertNotIn('Traceback', run.stderr)


if __name__ == '__main__':
    unittest.main()

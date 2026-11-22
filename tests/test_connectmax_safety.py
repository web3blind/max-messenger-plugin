import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from hermes_max.connect_store import ConnectStore, Origin, Candidate, ConnectDenied


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.now = 1000
        self.path = Path(self.directory.name) / 'state'
        self.store = ConnectStore(self.path, clock=lambda: self.now)
        self.addCleanup(self.store.close)
        self.origin = Origin('p', '/fixture/p', 'slack', 'C1', 'T1', 'A1', 'p')

    def ready(self, candidate, origin=None):
        code = self.store.issue(origin or self.origin, 'v1')
        request = self.store.claim(code, candidate)
        self.store.notice_started(request)
        self.store.notice_done(request)
        return request

    def test_wrong_guess_does_not_consume_other_capabilities(self):
        code = self.store.issue(self.origin, 'v1')
        self.assertIsNone(self.store.claim('x' * 43, Candidate('1', '2', 'dialog')))
        self.assertIsNotNone(self.store.claim(code, Candidate('1', '2', 'dialog')))
        self.assertNotIn(code.encode(), self.path.read_bytes())

    def test_group_requires_linked_owner_and_does_not_cross_product(self):
        code = self.store.issue(self.origin, 'v1')
        self.assertIsNone(self.store.claim(code, Candidate('1', '-2', 'chat')))
        request = self.store.claim(code, Candidate('1', '2', 'dialog'))
        self.store.notice_started(request)
        self.store.notice_done(request)
        self.assertTrue(self.store.confirm(request, self.origin, 'v1'))
        request = self.ready(Candidate('1', '-2', 'chat'))
        self.assertTrue(self.store.confirm(request, self.origin, 'v1'))
        self.assertTrue(self.store.permits('1', '-2', 'chat'))
        self.assertFalse(self.store.permits('2', '-2', 'chat'))
        self.assertFalse(self.store.permits('1', '-3', 'chat'))

    def test_expiry_refresh_wrong_actor_policy_cancel_revoke(self):
        first = self.store.issue(self.origin, 'v1')
        code = self.store.issue(self.origin, 'v1')
        self.assertIsNone(self.store.claim(first, Candidate('1', '2', 'dialog')))
        request = self.store.claim(code, Candidate('1', '2', 'dialog'))
        self.store.notice_started(request)
        self.store.notice_done(request)
        self.assertFalse(self.store.confirm(request, replace(self.origin, actor='B'), 'v1'))
        self.assertFalse(self.store.confirm(request, self.origin, 'v2'))
        self.store.revoke(self.origin)
        self.assertFalse(self.store.confirm(request, self.origin, 'v1'))
        self.now += 61
        code = self.store.issue(self.origin, 'v1')
        self.now += 301
        self.assertIsNone(self.store.claim(code, Candidate('1', '2', 'dialog')))

    def test_first_claim_wins_and_rates_are_bounded(self):
        code = self.store.issue(self.origin, 'v1')
        request = self.store.claim(code, Candidate('1', '2', 'dialog'))
        self.assertIsNone(self.store.claim(code, Candidate('2', '3', 'dialog')))
        self.assertEqual(self.store.pending(request)[3].user, '1')
        self.store.issue(self.origin, 'v1')
        self.store.issue(self.origin, 'v1')
        with self.assertRaises(ConnectDenied):
            self.store.issue(self.origin, 'v1')

    def test_restart_preserves_grants_not_pending(self):
        request = self.ready(Candidate('1', '2', 'dialog'))
        self.assertTrue(self.store.confirm(request, self.origin, 'v1'))
        code = self.store.issue(self.origin, 'v1')
        other = ConnectStore(self.path, clock=lambda: self.now)
        self.addCleanup(other.close)
        self.assertTrue(other.permits('1', '2', 'dialog'))
        self.assertIsNone(other.claim(code, Candidate('1', '3', 'dialog')))

    def test_concurrent_claims_select_one_immutable_candidate(self):
        import concurrent.futures
        import threading
        ready = threading.Barrier(3)
        issued = threading.Barrier(3)
        shared = {}
        def race(user):
            connection = ConnectStore(self.path, clock=lambda: self.now)
            ready.wait(timeout=5)
            issued.wait(timeout=5)
            try:
                return user, connection.claim_digest(shared['digest'], Candidate(user, '2', 'dialog'))
            finally:
                connection.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(race, str(user)) for user in (1, 2)]
            ready.wait(timeout=5)
            shared['digest'] = self.store.digest(self.store.issue(self.origin, 'v1'))
            issued.wait(timeout=5)
            winners = [(user, request) for user, request in (f.result(timeout=5) for f in futures) if request]
        self.assertEqual(len(winners), 1)
        self.assertEqual(self.store.pending(winners[0][1])[3].user, winners[0][0])

    def test_commit_failure_rolls_back_owner_and_grant_together(self):
        import sqlite3
        request = self.ready(Candidate('1', '2', 'dialog'))
        self.store.db.execute("CREATE TRIGGER fixture_failure BEFORE INSERT ON grants BEGIN SELECT RAISE(ABORT, 'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.confirm(request, self.origin, 'v1')
        self.assertFalse(self.store.permits('1', '2', 'dialog'))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM owners').fetchone()[0], 0)
        self.assertEqual(self.store.pending(request)[2], 'ready')

    def test_invalid_claim_rate_limit_does_not_erase_valid_code(self):
        code = self.store.issue(self.origin, 'v1')
        for unused in range(10):
            self.assertIsNone(self.store.claim('x' * 43, Candidate('1', '2', 'dialog')))
        self.assertIsNone(self.store.claim(code, Candidate('1', '2', 'dialog')))
        self.now += 61
        self.assertIsNotNone(self.store.claim(code, Candidate('1', '2', 'dialog')))

    def test_capacity_and_expired_retention_are_bounded(self):
        self.store.CAPACITY = 2
        self.store.issue(self.origin, 'v1')
        self.store.issue(replace(self.origin, actor='B'), 'v1')
        with self.assertRaises(ConnectDenied):
            self.store.issue(replace(self.origin, actor='C'), 'v1')
        self.now += 301
        self.store.issue(replace(self.origin, actor='C'), 'v1')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 1)


class IngressTests(unittest.TestCase):
    def test_missing_sender_bot_channel_edits_malformed_and_forgery_are_inert(self):
        from hermes_max.connect_ingress import sanitize_update, verify_control
        def event():
            return {'update_type': 'message_created', 'message': {
                'sender': {'user_id': 1, 'is_bot': False},
                'recipient': {'chat_id': 2, 'chat_type': 'dialog'},
                'body': {'text': '/connectmax ' + 'x' * 43}}}
        variants = []
        update = event(); update['message'].pop('sender'); variants.append(update)
        update = event(); update['message']['sender']['is_bot'] = True; variants.append(update)
        update = event(); update['message']['sender'].pop('is_bot'); variants.append(update)
        update = event(); update['message']['recipient']['chat_type'] = 'channel'; variants.append(update)
        update = event(); update['update_type'] = 'message_edited'; variants.append(update)
        update = event(); update['message']['body']['text'] += ' extra'; variants.append(update)
        for update in variants:
            with self.subTest(case=len(variants)):
                self.assertEqual(verify_control(sanitize_update(update, 'a'), 'a')['verb'], 'invalid')
        valid = sanitize_update(event(), 'a')
        self.assertIsNone(verify_control(sanitize_update(valid, 'a'), 'a'))
        valid['seal'] = 'invented'
        self.assertIsNone(verify_control(valid, 'a'))

    def test_queue_redacts_before_durable_admission(self):
        from hermes_max.ingress import Queue
        from hermes_max.connect_ingress import verify_control
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'ingress'
            queue = Queue(path, control_scope='fixture')
            self.addCleanup(queue.close)
            code = 'x' * 43
            update = {'update_type': 'message_created', 'message': {
                'sender': {'user_id': 1, 'is_bot': False},
                'recipient': {'chat_id': 2, 'chat_type': 'dialog'},
                'body': {'text': '/connectmax ' + code, 'mid': 'm',
                         'attachments': [{'type': 'video'}]}}}
            queue.admit(update)
            self.assertNotIn(code.encode(), path.read_bytes())
            payload = json.loads(queue._db.execute('SELECT payload FROM receipts').fetchone()[0])
            control = verify_control(payload, 'fixture')
            self.assertEqual(control['user'], '1')
            self.assertNotIn('attachments', control)
            self.assertIsNone(verify_control(payload, 'other-profile'))
            payload['user'] = '9'
            self.assertIsNone(verify_control(payload, 'fixture'))

"""Single authoritative pairing store. Codes never enter SQLite; only SHA-256.

Pending capabilities are boot-local and expire after five minutes. Grants survive
restart. All transitions serialize with BEGIN IMMEDIATE; no configuration writes.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time


@dataclass(frozen=True)
class Origin:
    profile: str
    home: str
    platform: str
    chat: str
    thread: str
    actor: str
    transport_profile: str
    scope: str = ''

    def key(self):
        return json.dumps(asdict(self), sort_keys=True, separators=(',', ':'))


@dataclass(frozen=True)
class Candidate:
    user: str
    chat: str
    kind: str


class ConnectDenied(ValueError):
    """Content-free denial; do not interpolate caller input."""


class ConnectStore:
    TTL = 300
    CAPACITY = 128

    def __init__(self, path, *, clock=time.time, clear_pending=True):
        self.clock = clock
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path, timeout=1, isolation_level=None)
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA journal_mode=DELETE')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS pending (
                request TEXT PRIMARY KEY, origin TEXT UNIQUE, policy TEXT, digest TEXT,
                created REAL, state TEXT, user TEXT, chat TEXT, kind TEXT);
            CREATE TABLE IF NOT EXISTS owners (origin TEXT PRIMARY KEY, user TEXT);
            CREATE TABLE IF NOT EXISTS grants (
                origin TEXT, user TEXT, chat TEXT, kind TEXT, policy TEXT,
                PRIMARY KEY(origin,user,chat,kind));
            CREATE TABLE IF NOT EXISTS rates (key TEXT PRIMARY KEY, start REAL, count INTEGER);
        ''')
        # Restart/unload never revives an uncertain notification or old capability.
        # A temporary operator attachment must not invalidate the live owner's flows.
        if clear_pending:
            self.db.execute('DELETE FROM pending')

    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def _prune(self):
        now = self.clock()
        self.db.execute('DELETE FROM pending WHERE created < ? OR created > ?', (now-self.TTL, now))
        self.db.execute('DELETE FROM rates WHERE start < ? OR start > ?', (now-60, now))

    def _rate(self, key, limit):
        row = self.db.execute('SELECT count FROM rates WHERE key=?', (key,)).fetchone()
        if row:
            if row[0] >= limit:
                return False
            self.db.execute('UPDATE rates SET count=count+1 WHERE key=?', (key,))
        else:
            if self.db.execute('SELECT count(*) FROM rates').fetchone()[0] >= 256:
                return False
            self.db.execute('INSERT INTO rates VALUES (?,?,1)', (key, self.clock()))
        return True

    @staticmethod
    def digest(code):
        if not isinstance(code, str) or re.fullmatch(r'[A-Za-z0-9_-]{43}', code) is None:
            return ''
        return hashlib.sha256(code.encode('ascii')).hexdigest()

    def issue(self, origin, policy, *, mode='pair'):
        if mode not in {'pair', 'all'}:
            raise ConnectDenied('Unsupported connection scope')
        code = secrets.token_urlsafe(32)
        denied = False
        with self.transaction():
            self._prune()
            key = origin.key()
            denied = not (self._rate('issue', 20) and self._rate('issue:'+hashlib.sha256(key.encode()).hexdigest(), 3))
            if not denied:
                count = self.db.execute('SELECT count(*) FROM pending').fetchone()[0]
                if count >= self.CAPACITY and not self.db.execute('SELECT 1 FROM pending WHERE origin=?', (key,)).fetchone():
                    denied = True
                else:
                    self.db.execute('DELETE FROM pending WHERE origin=?', (key,))
                    self.db.execute('INSERT INTO pending VALUES (?,?,?,?,?,?,?,?,?)',
                                    (secrets.token_hex(16), key, policy, self.digest(code), self.clock(), 'issued', '', '',
                                     'chat_all' if mode == 'all' else ''))
        if denied:
            raise ConnectDenied('Pairing temporarily unavailable')
        return code

    def claim(self, code, candidate):
        return self.claim_digest(self.digest(code), candidate)

    def claim_digest(self, digest, candidate):
        from .targets import native_id
        try:
            user, chat = native_id(candidate.user), native_id(candidate.chat)
        except ValueError:
            return None
        if candidate.kind not in {'dialog', 'chat'}:
            return None
        with self.transaction():
            self._prune()
            if not (self._rate('claims', 120) and self._rate('claim:'+user, 10)):
                return None
            rows = self.db.execute("SELECT request,origin,digest,kind FROM pending WHERE state='issued'").fetchall()
            match = None
            for request, origin, expected, scope in rows:
                if hmac.compare_digest(digest, expected):
                    match = request, origin, scope
            if match is None:
                return None
            request, origin, scope = match
            # Only issuance selects scope. MAX input cannot upgrade an ordinary code.
            if scope not in {'', 'chat_all'} or (scope == 'chat_all' and candidate.kind != 'chat'):
                return None
            owner = self.db.execute('SELECT user FROM owners WHERE origin=?', (origin,)).fetchone()
            if (owner and owner[0] != user) or (candidate.kind == 'chat' and not owner):
                return None
            self.db.execute("UPDATE pending SET state='claimed',digest='',user=?,chat=?,kind=? WHERE request=?",
                            (user, chat, scope or candidate.kind, request))
            return request

    def pending(self, request):
        row = self.db.execute('SELECT origin,policy,created,state,user,chat,kind FROM pending WHERE request=?', (request,)).fetchone()
        if not row or not self.clock()-self.TTL <= row[2] <= self.clock():
            return None
        return Origin(**json.loads(row[0])), row[1], row[3], Candidate(*row[4:])

    def notice_started(self, request):
        self.db.execute("UPDATE pending SET state='notifying' WHERE request=? AND state='claimed'", (request,))

    def notice_done(self, request):
        self.db.execute("UPDATE pending SET state='ready' WHERE request=? AND state='notifying'", (request,))

    def confirm(self, request, origin, policy):
        with self.transaction():
            self._prune()
            row = self.pending(request)
            if not row or row[:3] != (origin, policy, 'ready'):
                return False
            candidate = row[3]
            owner = self.db.execute('SELECT user FROM owners WHERE origin=?', (origin.key(),)).fetchone()
            if (candidate.kind not in {'dialog', 'chat', 'chat_all'} or
                    (owner and owner[0] != candidate.user) or
                    (candidate.kind in {'chat', 'chat_all'} and not owner)):
                return False
            if self.db.execute('SELECT count(*) FROM grants').fetchone()[0] >= 512:
                return False
            self.db.execute('INSERT OR IGNORE INTO owners VALUES (?,?)', (origin.key(), candidate.user))
            self.db.execute('INSERT OR REPLACE INTO grants VALUES (?,?,?,?,?)',
                            (origin.key(), candidate.user, candidate.chat, candidate.kind, policy))
            self.db.execute('DELETE FROM pending WHERE request=?', (request,))
            return True

    def cancel(self, origin, request=None):
        with self.transaction():
            if request is None:
                self.db.execute('DELETE FROM pending WHERE origin=?', (origin.key(),))
            else:
                self.db.execute('DELETE FROM pending WHERE origin=? AND request=?', (origin.key(), request))

    def revoke(self, origin):
        with self.transaction():
            self.db.execute('DELETE FROM pending WHERE origin=?', (origin.key(),))
            self.db.execute('DELETE FROM grants WHERE origin=?', (origin.key(),))
            self.db.execute('DELETE FROM owners WHERE origin=?', (origin.key(),))

    def discard_stale_policy(self, policy):
        # Observed permission edits revoke durably, not merely hide old grants.
        with self.transaction():
            self.db.execute('DELETE FROM pending WHERE policy != ?', (policy,))
            self.db.execute('DELETE FROM grants WHERE policy != ?', (policy,))
            self.db.execute('DELETE FROM owners WHERE origin NOT IN (SELECT origin FROM grants)')

    def permits(self, user, chat, kind, *, policy=None):
        from .targets import native_id
        try:
            user, chat = native_id(user), native_id(chat)
        except ValueError:
            return False
        if kind not in {'dialog', 'chat', 'channel'}:
            return False
        rows = self.db.execute('SELECT policy FROM grants WHERE chat=? AND '
                               '((user=? AND kind=?) OR (kind=\'chat_all\' AND ?=\'chat\'))',
                               (chat, user, kind, kind)).fetchall()
        return any(policy is None or row[0] == policy for row in rows)

    def group_chats(self, *, policy=None):
        """Exact group targets, never sender IDs or wildcard native permissions."""
        return {row[0] for row in self.db.execute('SELECT DISTINCT chat,policy FROM grants WHERE kind=?', ('chat_all',))
                if policy is None or row[1] == policy}

    def users(self, group=False, *, policy=None):
        kind = 'chat' if group else 'dialog'
        return {row[0] for row in self.db.execute('SELECT DISTINCT user,policy FROM grants WHERE kind=?', (kind,))
                if policy is None or row[1] == policy}

    def close(self):
        self.db.close()

"""Transport-owned SQLite receipts, NOT a Hermes session/execution engine.

Queue(path, max_pending=1000) owns one local database. admit(update) returns True
only after durable admission (including durable duplicates); QueueFull means retry
later, never ACK. admit_batch(updates, marker) commits the entire batch and marker
in ONE transaction; marker is an opaque int/string/None polling cursor.

await deliver(async_handler) drains a snapshot of pending receipts. The handler
must return exactly True only when accepted by the host, exactly False only when
no side effect/acceptance happened (safe to retry). It must not report acceptance
before its own contract permits it. Calls are serialized. Delivery exceptions and
cancellation are uncertain: never automatically replay them, including commands
and callbacks. Any started receipt found at restart is likewise quarantined.
Unstarted pending receipts replay; explicit False is retried at most three times
across restarts, then held failed. These held receipts occupy capacity and require
operator reconciliation; this deliberately favors safety over availability.

Dedupe hashes the full canonical event, not mid: edited revisions remain distinct.
Completed rows retain only digest/state/attempts, clearing the logical payload;
digests are retained indefinitely (no unsafe automatic replay/expiry window).
This is not forensic erasure or encrypted storage: use a private profile directory.
Linux flock enforces one queue owner per database inode until close/process exit.
No exactly-once host/external-side-effect guarantee is possible across this seam.
close() is synchronous/idempotent; cancel/await owned delivery tasks BEFORE close.
"""
import asyncio
import fcntl
import hashlib
import json
import os
import sqlite3
from pathlib import Path


class IngressError(RuntimeError):
    """Safe ingress failure without event content."""


class QueueFull(IngressError):
    """Unresolved receipt limit reached; caller must not acknowledge."""


class Queue:
    def __init__(self, path, max_pending=1000, *, control_scope=''):
        if type(max_pending) is not int or max_pending < 1:
            raise ValueError('invalid pending limit')
        self.max_pending = max_pending
        self.control_scope = control_scope
        self._lock = asyncio.Lock()
        self._closed = False
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise IngressError('ingress already owned') from None
        self._owner_fd = fd
        db = None
        try:
            os.fchmod(fd, 0o600)
            db = sqlite3.connect(path, timeout=1)
            self._db = db
            self._db.execute('PRAGMA journal_mode=DELETE')
            self._db.execute('PRAGMA synchronous=FULL')
            with self._db:
                self._db.execute('CREATE TABLE IF NOT EXISTS receipts (id INTEGER PRIMARY KEY, '
                                 'digest TEXT UNIQUE NOT NULL, payload TEXT NOT NULL, '
                                 "state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0)")
                self._db.execute('CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)')
                self._db.execute("UPDATE receipts SET state='uncertain' WHERE state='started'")
        except BaseException:
            if db is not None:
                db.close()
            os.close(fd)
            raise

    def _check(self):
        if self._closed:
            raise IngressError('ingress closed')

    @staticmethod
    def _encode(update):
        if not isinstance(update, dict) or not isinstance(update.get('update_type'), str) or not update['update_type']:
            raise ValueError('invalid update')
        try:
            payload = json.dumps(update, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
        except (ValueError, TypeError, RecursionError):
            raise ValueError('invalid update') from None
        if len(payload) > 1048576:
            raise ValueError('update too large')
        return hashlib.sha256(payload.encode('ascii')).hexdigest(), payload

    @property
    def marker(self):
        self._check()
        row = self._db.execute('SELECT value FROM cursor WHERE id=1').fetchone()
        return json.loads(row[0]) if row else None

    @property
    def counts(self):
        """Content-free operator status: pending/started/uncertain/failed/done counts."""
        self._check()
        return dict(self._db.execute('SELECT state, COUNT(*) FROM receipts GROUP BY state'))

    def _insert(self, update):
        from .connect_ingress import sanitize_update
        update = sanitize_update(update, self.control_scope)
        digest, payload = self._encode(update)
        if self._db.execute('SELECT 1 FROM receipts WHERE digest=?', (digest,)).fetchone():
            return
        count = self._db.execute("SELECT COUNT(*) FROM receipts WHERE state!='done'").fetchone()[0]
        if count >= self.max_pending:
            raise QueueFull('ingress overloaded')
        self._db.execute('INSERT INTO receipts(digest,payload) VALUES (?,?)', (digest, payload))

    def admit(self, update):
        self._check()
        try:
            with self._db:
                self._db.execute('BEGIN IMMEDIATE')
                self._insert(update)
        except sqlite3.Error:
            raise IngressError('durable admission failed') from None
        return True

    def admit_batch(self, updates, marker):
        self._check()
        if not isinstance(updates, (list, tuple)) or len(updates) > 1000:
            raise ValueError('invalid update batch')
        if marker is not None and type(marker) not in (int, str):
            raise ValueError('invalid marker')
        if isinstance(marker, str) and len(marker) > 1024:
            raise ValueError('invalid marker')
        try:
            with self._db:
                self._db.execute('BEGIN IMMEDIATE')
                for update in updates:
                    self._insert(update)
                self._db.execute('INSERT OR REPLACE INTO cursor(id,value) VALUES (1,?)', (json.dumps(marker),))
        except sqlite3.Error:
            raise IngressError('durable batch admission failed') from None
        return True

    async def deliver(self, handler):
        """Drain current pending snapshot; return number accepted, not attempted."""
        self._check()
        accepted = 0
        async with self._lock:
            self._check()
            rows = self._db.execute("SELECT id,payload FROM receipts WHERE state='pending' ORDER BY id LIMIT ?",
                                    (self.max_pending,)).fetchall()
            for receipt, payload in rows:
                while True:
                    with self._db:
                        changed = self._db.execute("UPDATE receipts SET state='started', attempts=attempts+1 "
                                                   "WHERE id=? AND state='pending'", (receipt,)).rowcount
                    if not changed:
                        break
                    try:
                        result = await handler(json.loads(payload))
                        if type(result) is not bool:
                            raise TypeError('handler must return accepted bool')
                    except BaseException:
                        with self._db:
                            self._db.execute("UPDATE receipts SET state='uncertain' WHERE id=?", (receipt,))
                        raise
                    with self._db:
                        attempts = self._db.execute('SELECT attempts FROM receipts WHERE id=?', (receipt,)).fetchone()[0]
                        state = 'done' if result else ('failed' if attempts >= 3 else 'pending')
                        self._db.execute('UPDATE receipts SET state=?, payload=? WHERE id=?',
                                         (state, '' if result else payload, receipt))
                    if result:
                        accepted += 1
                    if state != 'pending':
                        break
                    await asyncio.sleep(min(2, 0.1 * 2 ** (attempts - 1)))
        return accepted

    def close(self):
        if not self._closed:
            try:
                self._db.close()
            finally:
                os.close(self._owner_fd)
                self._closed = True

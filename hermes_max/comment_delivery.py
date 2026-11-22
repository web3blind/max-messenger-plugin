"""Text-only comment egress; comment routes never become channel publications."""
from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from gateway.platforms.base import SendResult
from .client import APIError
from .targets import Target

_PREFIX = 'max-comment-v1-'
_MID = re.compile(r'(?:mid\.)?[A-Za-z0-9_-]{1,256}')


def is_comment_lane(thread):
    """Detect the reserved namespace, including malformed suffixes for fencing."""
    return isinstance(thread, str) and thread.startswith(_PREFIX)


def _mid(value):
    if not isinstance(value, str) or _MID.fullmatch(value) is None:
        raise ValueError('Invalid comment identifier')
    return value


def _route(adapter, base, thread):
    from .comment_threads import find_comment_post, comment_authorized
    target = Target.parse(base)
    if target.kind != 'chat' or str(target) != base or not is_comment_lane(thread):
        raise ValueError('Invalid comment route')
    _mid(thread[len(_PREFIX):])
    post = find_comment_post(adapter.settings, base, thread)
    if post is None or not any(comment_authorized(adapter, post, actor) for actor in post.allowed_users):
        raise ValueError('Comment route has no authorized owner')
    return post


@contextmanager
def _store(adapter):
    root = Path(adapter.state_dir)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    path = root / 'comment-delivery.sqlite3'
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=1)
    try:
        db.execute('PRAGMA synchronous=FULL')
        db.execute('CREATE TABLE IF NOT EXISTS deliveries ('
                   'comment_id TEXT PRIMARY KEY,channel_id TEXT NOT NULL,'
                   'post_id TEXT NOT NULL,created REAL NOT NULL)')
        with db:
            yield db
    finally:
        db.close()


def _record(db, base, post, mid):
    db.execute('INSERT INTO deliveries VALUES (?,?,?,?)', (mid, base, post, time.time()))
    db.execute('DELETE FROM deliveries WHERE rowid NOT IN '
               '(SELECT rowid FROM deliveries ORDER BY rowid DESC LIMIT 2000)')
    # Persist each chunk before another request can make its outcome uncertain.
    db.commit()


def _failure(ids=(), *, ambiguous=False):
    return SendResult(False, message_id=ids[-1] if ids else None,
                      continuation_message_ids=tuple(ids[:-1]),
                      error='MAX comment delivery failed. Do not replay uncertain sends.',
                      raw_response={'delivered_ids': list(ids), 'partial_overflow': bool(ids),
                                    'max_terminal': True, 'ambiguous': ambiguous}, retryable=False)


def _verify(data, base, post, mid, text=None):
    if not isinstance(data, dict):
        raise ValueError('Invalid comment readback')
    recipient, body = data.get('recipient'), data.get('body')
    if not isinstance(recipient, dict) or not isinstance(body, dict):
        raise ValueError('Invalid comment readback')
    if (str(recipient.get('chat_id')) != base.removeprefix('chat:')
            or recipient.get('post_id') != post or body.get('mid') != mid
            or recipient.get('chat_type') not in ('chat', 'channel')
            or (text is not None and body.get('text') != text)):
        raise ValueError('Comment readback mismatch')
    return data


async def _read(client, base, post, mid, text=None):
    data = await client.request('GET', f'/messages/{post}/comments/{mid}')
    return _verify(data, base, post, mid, text)


def _plain(content, fmt):
    from html import unescape
    from .formatting import _Tokens, markdown_to_html
    if not isinstance(content, str):
        raise ValueError('Invalid comment text')
    if fmt == 'plain':
        return content
    protected = {}
    if fmt == 'markdown':
        # Bare URL underscores must not be interpreted as emphasis; links become
        # visible label/destination text, never an active MAX hyperlink or mention.
        marker = '\ue000URL'
        while marker in content:
            marker += 'X'
        def protect(match):
            value = match.group()
            if value.startswith('['):
                label, url = value[1:-1].split('](', 1)
                value = _plain(label, 'markdown') + ' (' + url + ')'
            key = marker + str(len(protected)) + '\ue001'
            protected[key] = value
            return key
        content = re.sub(r'\[[^\]\n]+\]\((?:[^()\s]|\([^()\s]*\))+\)|(?:https?://|mailto:|max://)[^\s<>]+', protect, content)
        content = markdown_to_html(content)
    elif fmt != 'html':
        raise ValueError('Unsupported comment format')
    parser = _Tokens()
    parser.feed(content)
    parser.close()
    if parser.stack:
        raise ValueError('Unclosed comment HTML')
    out, anchors = [], []
    for kind, value in parser.tokens:
        if kind == 'text':
            out.append(value)
        elif kind == 'open' and value[0] == 'a':
            anchors.append(unescape(value[1][9:-2]))
        elif kind == 'close' and value == 'a':
            out.append(' (' + anchors.pop() + ')')
    result = ''.join(out)
    for key, value in protected.items():
        result = result.replace(key, value)
    return result


async def send_comment(adapter, base, thread, content, attachments, reply_to, metadata) -> SendResult:
    """Send and independently verify each plain chunk, without replay or fallback."""
    ids = []
    uncertain = False
    try:
        post = _route(adapter, base, thread)
        if attachments:
            raise ValueError('Comments require text only')
        metadata = dict(metadata or {})
        if any(key in metadata for key in ('attachments', 'link', 'keyboard', 'buttons', 'markup', 'mentions', 'forward')):
            raise ValueError('Unsupported comment metadata')
        if metadata.get('thread_id', thread) != thread:
            raise ValueError('Conflicting comment route')
        content = _plain(content, metadata.get('format', 'markdown'))
        if not content:
            raise ValueError('Comments require nonempty text')
        chunks = [content[i:i+4000] for i in range(0, len(content), 4000)]
        client = adapter.client
        with _store(adapter) as db:
            if reply_to is not None:
                _mid(reply_to)
                await _read(client, base, post.post_id, reply_to)
            for text in chunks:
                _route(adapter, base, thread)
                body = {'text': text}
                if reply_to is not None:
                    body['link'] = {'type': 'reply', 'mid': reply_to}
                uncertain = True
                response = await client.request('POST', f'/messages/{post.post_id}/comments', json=body)
                mid = _mid(response.get('message', {}).get('body', {}).get('mid'))
                ids.append(mid)
                await _read(client, base, post.post_id, mid, text)
                _record(db, base, post.post_id, mid)
                uncertain = False
        return SendResult(True, message_id=ids[-1], continuation_message_ids=tuple(ids[:-1]))
    except (APIError, ValueError, TypeError, AttributeError, OSError, sqlite3.Error):
        return _failure(ids, ambiguous=uncertain)


async def edit_comment(adapter, chat_id, message_id, content, finalize=False) -> SendResult | None:
    """Edit only durable own-comment receipts; None is not permission to fallback.

    The caller must fence unknown receipts in configured comment channels and
    explicit comment namespaces before considering an ordinary message edit.
    """
    uncertain = False
    try:
        _mid(message_id)
        # Ordinary-message editing must not initialize a comment store.
        if not (Path(adapter.state_dir) / 'comment-delivery.sqlite3').exists():
            return None
        with _store(adapter) as db:
            row = db.execute('SELECT channel_id,post_id,created FROM deliveries WHERE comment_id=?',
                             (message_id,)).fetchone()
            if row is None:
                return None
            base, post_id, created = row
            if chat_id != base or not 0 <= time.time() - created < 26 * 3600:
                raise ValueError('Comment edit scope or age refused')
            post = _route(adapter, base, _PREFIX + post_id)
            if post.post_id != post_id:
                raise ValueError('Comment route changed')
            text = _plain(content, 'markdown')
            if not text or len(text) > 4000:
                raise ValueError('Comment edit size refused')
            client = adapter.client
            uncertain = True
            ack = await client.request('PUT', f'/messages/{post_id}/comments',
                                       params={'comment_id': message_id}, json={'text': text})
            if ack.get('success') is not True:
                raise ValueError('Comment edit refused')
            await _read(client, base, post_id, message_id, text)
        return SendResult(True, message_id=message_id)
    except (APIError, ValueError, TypeError, AttributeError, OSError, sqlite3.Error):
        return _failure(ambiguous=uncertain)

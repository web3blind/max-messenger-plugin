"""Opt-in passive comment receipts. No conversations, commands, media or sends."""
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .ingress import Queue
from .targets import native_id

BASE_EVENTS = ('message_created','message_edited','message_callback','bot_started')
COMMENT_EVENTS = ('comment_created','comment_edited','comment_removed')
_MID = re.compile(r'(?:mid\.)?[A-Za-z0-9_-]{1,256}')


def subscription_events(settings):
    enabled = settings.comment_watch_chats or getattr(settings, 'comment_chats', ())
    return list(BASE_EVENTS) + (list(COMMENT_EVENTS) if enabled else [])


def _snapshot(update, watched):
    kind = update.get('update_type')
    if kind not in COMMENT_EVENTS or not watched:
        return None
    stamp = update.get('timestamp')
    if type(stamp) is not int or not 0 <= stamp <= 9223372036854775807:
        return None
    try:
        if kind == 'comment_removed':
            chat = native_id(update.get('chat_id'))
            post, mid = update.get('post_id'), update.get('message_id')
            actor = update.get('user_id')
            is_bot = None
        else:
            message = update.get('message')
            if not isinstance(message,dict):return None
            recipient, body = message.get('recipient'), message.get('body')
            if not isinstance(recipient,dict) or not isinstance(body,dict):return None
            chat = native_id(recipient.get('chat_id'))
            if recipient.get('chat_type') not in ('chat','channel'):return None
            post, mid = recipient.get('post_id'), body.get('mid')
            sender = message.get('sender')
            if sender is not None and not isinstance(sender,dict):return None
            actor = sender.get('user_id') if sender else None
            is_bot = sender.get('is_bot') if sender else None
            if is_bot is not None and type(is_bot) is not bool:return None
        if chat not in watched:return None
        actor = native_id(actor) if actor is not None else None
        if actor is not None and int(actor) <= 0:return None
    except ValueError:
        return None
    if any(not isinstance(x,str) or _MID.fullmatch(x) is None for x in (post,mid)):
        return None
    digest, _ = Queue._encode(update)
    return digest,kind,chat,post,mid,actor,is_bot,stamp


def observe_comment(update, watched, state_dir):
    """Persist only event identity for explicitly watched channels; never grant access."""
    row = _snapshot(update,watched)
    if row is None:
        return True
    root = Path(state_dir)
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    path = root/'comment-watch.sqlite3'
    fd = os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    os.fchmod(fd,0o600)
    os.close(fd)
    with closing(sqlite3.connect(path,timeout=1)) as db, db:
        db.execute('PRAGMA synchronous=FULL')
        db.execute('CREATE TABLE IF NOT EXISTS observations ('
                   'digest TEXT PRIMARY KEY,kind TEXT NOT NULL,channel_id TEXT NOT NULL,'
                   'post_id TEXT NOT NULL,comment_id TEXT NOT NULL,actor_id TEXT,'
                   'actor_is_bot INTEGER,occurred_ms INTEGER NOT NULL)')
        db.execute('INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?,?,?,?)',row)
        # Observation dedupe is not execution authority; bounded metadata only.
        db.execute('DELETE FROM observations WHERE rowid NOT IN '
                   '(SELECT rowid FROM observations ORDER BY rowid DESC LIMIT 2000)')
    return True

"""Explicit channel-comment lanes; never grant broader native access."""
from dataclasses import dataclass

from .comment_watch import _MID
from .targets import native_id


@dataclass(frozen=True)
class CommentPost:
    chat_id: str
    post_id: str
    name: str
    allowed_users: frozenset[str]
    skills: tuple[str, ...]
    prompt: str

    @property
    def thread_id(self):
        return 'max-comment-v1-' + self.post_id


def _list(value, *, nonempty=False):
    if not isinstance(value, list) or (nonempty and not value):
        raise ValueError('MAX comment policy requires a YAML list')
    return value


def _mapping(value, required, optional=()):
    if (not isinstance(value, dict) or not set(required) <= value.keys()
            or value.keys() - set(required) - set(optional)):
        raise ValueError('Invalid MAX comment policy fields')
    return value


def _text(value):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ValueError('MAX comment policy requires nonempty text')
    return value


def _parse_post(chat, post):
    _mapping(post, ('post_id', 'name', 'allowed_users'), ('skills', 'prompt'))
    mid = post['post_id']
    if not isinstance(mid, str) or _MID.fullmatch(mid) is None:
        raise ValueError('Invalid opaque MAX comment post ID')
    users = [native_id(u) for u in _list(post['allowed_users'], nonempty=True)]
    if any(int(u) <= 0 for u in users) or len(set(users)) != len(users):
        raise ValueError('MAX comment users must be unique positive IDs')
    skills = tuple(_text(s) for s in _list(post.get('skills', [])))
    if len(set(skills)) != len(skills):
        raise ValueError('Duplicate MAX comment skill')
    prompt = post.get('prompt', '')
    if not isinstance(prompt, str) or '\x00' in prompt:
        raise ValueError('MAX comment prompt must be text')
    return CommentPost(chat, mid, _text(post['name']), frozenset(users), skills, prompt)


def parse_comment_chats(value) -> tuple[CommentPost, ...]:
    posts, chats = [], set()
    for entry in _list(value):
        _mapping(entry, ('chat_id', 'posts'))
        chat = native_id(entry['chat_id'])
        if chat in chats:
            raise ValueError('Duplicate MAX comment channel')
        chats.add(chat)
        mids = set()
        for item in _list(entry['posts'], nonempty=True):
            post = _parse_post(chat, item)
            if post.post_id in mids:
                raise ValueError('Duplicate MAX comment post')
            mids.add(post.post_id)
            posts.append(post)
    return tuple(posts)


def comment_authorized(adapter, post, actor):
    """Post ACL intersects independent owner identity and normal native admission."""
    try:
        actor = native_id(actor)
    except ValueError:
        return False
    if int(actor) <= 0 or actor not in post.allowed_users:
        return False
    owner = actor in adapter.settings.allowed_users
    if not owner and adapter.connect_store is not None and adapter.connect_grants_enabled():
        owner = actor in adapter.connect_store.users(False, policy=adapter.connect_policy())
    if not owner:
        return False
    return adapter._is_sender_authorized(
        actor, 'channel', 'chat:' + post.chat_id, thread_id=post.thread_id) is True


def find_comment_post(settings, chat_id, thread_id):
    return next((post for post in settings.comment_chats
                 if 'chat:' + post.chat_id == chat_id and post.thread_id == thread_id), None)


def _comment_input(update):
    if not isinstance(update, dict) or update.get('update_type') != 'comment_created':
        return None
    message = update.get('message')
    if not isinstance(message, dict):
        return None
    sender, recipient, body = (message.get(k) for k in ('sender', 'recipient', 'body'))
    if not all(isinstance(x, dict) for x in (sender, recipient, body)):
        return None
    if sender.get('is_bot') is not False or recipient.get('chat_type') not in ('chat', 'channel'):
        return None
    try:
        actor, chat = native_id(sender.get('user_id')), native_id(recipient.get('chat_id'))
    except ValueError:
        return None
    post, mid = recipient.get('post_id'), body.get('mid')
    if int(actor) <= 0 or any(not isinstance(x, str) or _MID.fullmatch(x) is None for x in (post, mid)):
        return None
    # Text-only: constant-time refusal, no attachment traversal or URL download.
    attachments = body.get('attachments', [])
    if not isinstance(body.get('text'), str) or not isinstance(attachments, list) or attachments:
        return None
    return actor, chat, post, mid, body['text'], sender


async def dispatch_comment(adapter, update):
    """Dispatch genuine human comments through normal native ingress; observer runs first."""
    from gateway.platforms.event import MessageEvent

    parsed = _comment_input(update)
    if parsed is None:
        return True
    actor, chat, post_id, mid, text, sender = parsed
    post = find_comment_post(adapter.settings, 'chat:' + chat, 'max-comment-v1-' + post_id)
    if post is None or actor == adapter._bot_id or not comment_authorized(adapter, post, actor):
        return True
    source = adapter.build_source(
        chat_id='chat:' + chat, chat_type='channel', thread_id=post.thread_id,
        chat_topic=post.name, user_id=actor, user_name=sender.get('name') or sender.get('first_name'),
        message_id=mid, is_bot=False)
    adapter._canonicalize(source)
    event = MessageEvent(text=text, source=source, user_id=actor, user_name=source.user_name,
                         message_id=mid, raw_message=update,
                         auto_skill=list(post.skills), channel_prompt=post.prompt)
    # No NativePrompts.remember: comment inline cards have no verified native binding.
    await adapter.handle_message(event)
    return event._gateway_accepted is True

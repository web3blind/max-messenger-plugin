"""Offline, allowlisted ID extraction. Never fetches updates or prints raw payloads."""
from __future__ import annotations

import json
import sys
from .targets import Target, native_id

MAX_INPUT_BYTES = 1024 * 1024
MAX_RECORDS = 1000
_MESSAGE_EVENTS = frozenset({'message_created', 'message_edited', 'message_callback'})


def _mapping(value: object) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError('Expected a JSON object')
    return value


def _user(out: dict, value: object) -> None:
    user = _mapping(value)
    if user.get('user_id') is not None:
        out['user_id'] = native_id(user['user_id'])
        out['user_target'] = str(Target('user', out['user_id']))
    if 'is_bot' in user:
        if type(user['is_bot']) is not bool:
            raise ValueError('Invalid is_bot field')
        out['sender_is_bot'] = user['is_bot']


def _chat(out: dict, value: object, *, type_key: str) -> None:
    chat = _mapping(value)
    if chat.get('chat_id') is not None:
        out['chat_id'] = native_id(chat['chat_id'])
        out['chat_target'] = str(Target('chat', out['chat_id']))
    kind = chat.get(type_key)
    if kind is not None:
        if kind not in ('dialog', 'chat', 'channel'):
            raise ValueError('Unknown MAX chat type')
        out['chat_type'] = kind


def _event(item: object) -> dict:
    item = _mapping(item)
    kind = item.get('update_type')
    out = {}
    if kind in _MESSAGE_EVENTS:
        out['update_type'] = kind
        message = _mapping(item.get('message'))
        _chat(out, message.get('recipient'), type_key='chat_type')
        # A callback's actor is not the author of its attached bot message.
        if kind == 'message_callback':
            _user(out, _mapping(item.get('callback')).get('user'))
        else:
            _user(out, message.get('sender'))
    elif kind in ('bot_started', 'bot_added'):
        out['update_type'] = kind
        _user(out, item.get('user'))
        _chat(out, {'chat_id': item.get('chat_id')}, type_key='type')
        if kind == 'bot_added':
            if type(item.get('is_channel')) is not bool:
                raise ValueError('Invalid is_channel field')
            out['chat_type'] = 'channel' if item['is_channel'] else 'chat'
    return out


def extract_ids(payload: object) -> list[dict]:
    """Accept an update, Updates envelope, or GET /me response.

    GET /chats is retired and is not an identity-discovery path.

    Only documented identity paths are read. Body/link/attachments are never traversed.
    Output is identifiers, not evidence of authorization or supported media.
    """
    data = _mapping(payload)
    if 'updates' in data:
        items = data['updates']
        if not isinstance(items, list) or len(items) > MAX_RECORDS:
            raise ValueError('Invalid or oversized updates list')
        return [record for item in items if (record := _event(item))]
    if data.get('is_bot') is True and data.get('user_id') is not None and 'update_type' not in data:
        return [{'bot_id': native_id(data['user_id']), 'sender_is_bot': True}]
    record = _event(data)
    return [record] if record else []


def _unique_keys(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def main() -> int:
    if len(sys.argv) != 1:
        print('Usage: python -m hermes_max.ids < saved-event.json. No token arguments.', file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError('Input exceeds 1 MiB')
        data = json.loads(raw, object_pairs_hook=_unique_keys)
        result = extract_ids(data)
        if not result:
            raise ValueError('No supported MAX identity record found')
    except (ValueError, TypeError, RecursionError):
        # JSONDecodeError contains input fragments; never display the original exception.
        print('Cannot extract IDs: invalid, oversized, or unsupported MAX JSON.', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

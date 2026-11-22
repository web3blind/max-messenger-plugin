"""Operator read-only history over Bot API. Not access to a user's other dialogs."""
from .client import APIError
from .targets import Target
from .rich_content import describe


def project_message(message):
    if not isinstance(message, dict) or not isinstance(message.get('body'), dict):
        raise APIError(code='response.invalid')
    body = message['body']
    sender = message.get('sender') or {}
    recipient = message.get('recipient') or {}
    raw_attachments = body.get('attachments') or []
    link = message.get('link') or {}
    if (not all(isinstance(x, dict) for x in (sender, recipient, link))
            or not isinstance(raw_attachments, list)):
        raise APIError(code='response.invalid')
    attachments = []
    for item in raw_attachments[:12]:
        if isinstance(item, dict):
            summary = {'type': item.get('type')}
            if text := describe(item):
                summary['description'] = text
            attachments.append(summary)
    linked = link.get('message') or {}
    if not isinstance(linked, dict) or not isinstance(linked.get('body') or {}, dict):
        raise APIError(code='response.invalid')
    # No raw attachment tokens, signed CDN URLs, VCards or control capabilities.
    return {'message_id': body.get('mid'), 'timestamp': message.get('timestamp'),
            'chat_id': recipient.get('chat_id'), 'sender_id': sender.get('user_id'),
            'sender_name': sender.get('first_name'), 'text': body.get('text') or '',
            'attachments': attachments,
            'linked_message': {'type': link.get('type'), 'message_id': linked.get('mid')
                               or (linked.get('body') or {}).get('mid')} if link else None}


async def read_history(client, chat, *, count=50, before_ms=None, after_ms=None):
    target = Target.parse(chat)
    if target.kind != 'chat' or type(count) is not int or not 1 <= count <= 100:
        raise ValueError('History requires chat:<id> and count 1..100')
    params = {'chat_id': int(target.id), 'count': count}
    for key, value in [('from', before_ms), ('to', after_ms)]:
        if value is not None:
            if type(value) is not int or not 0 <= value < 2**63:
                raise ValueError('Time boundary must be non-negative integer milliseconds')
            params[key] = value
    if before_ms is not None and after_ms is not None and after_ms > before_ms:
        raise ValueError('After boundary exceeds before boundary')
    data = await client.request('GET', '/messages', params=params)
    messages = data.get('messages')
    if not isinstance(messages, list) or len(messages) > count:
        raise APIError(code='response.invalid')
    projected = [project_message(m) for m in messages]
    if any(m['chat_id'] != int(target.id) for m in projected):
        raise APIError(code='response.invalid')
    return {'source': 'MAX Bot API', 'chat': str(target), 'requested_count': count,
            'returned_count': len(projected), 'complete_history': False,
            'page_at_limit': len(projected) == count,
            'content_is_untrusted': True, 'messages': projected}

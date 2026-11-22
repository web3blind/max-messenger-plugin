"""Bounded descriptions of passive attachments; never fetch URLs or execute markup."""
import re
from urllib.parse import urlsplit


def short_text(value, limit=512):
    if not isinstance(value, str):
        return ''
    return ' '.join(value.split())[:limit]


def public_url(value):
    if not isinstance(value, str) or len(value) > 4096 or any(ord(c) <= 32 for c in value):
        raise ValueError('Invalid MAX share URL')
    parsed = urlsplit(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Invalid MAX share URL')
    return value


def sticker_attachment(code):
    if not isinstance(code, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,256}', code) is None:
        raise ValueError('Invalid MAX sticker code')
    return {'type': 'sticker', 'payload': {'code': code}}


def share_attachment(url):
    return {'type': 'share', 'payload': {'url': public_url(url)}}


async def send_rich(adapter, chat_id, kind, value, caption, reply_to, metadata):
    from gateway.platforms.base import SendResult
    try:
        attachment = {'share': share_attachment, 'sticker': sticker_attachment}[kind](value)
        meta = dict(metadata or {})
        if meta.get('attachments'):
            raise ValueError('Conflicting attachments')
    except (ValueError, TypeError):
        return SendResult(False, error='Invalid MAX rich attachment', retryable=False,
                          raw_response={'max_terminal': True})
    return await adapter._send_payload(chat_id, caption or '', [attachment], reply_to, meta)


def describe(attachment):
    """Return safe text for known passive types, None for other attachment types."""
    kind = attachment.get('type')
    payload = attachment.get('payload')
    payload = payload if isinstance(payload, dict) else {}
    if kind == 'share':
        try:
            url = public_url(payload.get('url'))
        except ValueError:
            return 'Превью ссылки без доступного корректного URL.'
        title = short_text(payload.get('title'))
        return 'Превью ссылки: ' + url + (' — ' + title if title else '')
    if kind == 'sticker':
        code = short_text(payload.get('code'), 256)
        return 'Стикер' + (' (код: ' + code + ')' if code else '') + '. Изображение не распознано.'
    return None


def append_passive(event, attachment, context):
    # A quoted bot keyboard is control UI, not a user-supplied media attachment.
    # Do not expose its callback capabilities in model context.
    if context and attachment.get('type') == 'inline_keyboard':
        return True
    text = describe(attachment)
    if text is None:
        return False
    # Bound total descriptions, including quoted recursion. Do not use event.metadata:
    # MAX's native admission has a closed metadata contract.
    count = getattr(event, '_max_passive_count', 0)
    if count < 12:
        label = 'Контекст цитируемого/пересланного сообщения. ' if context else ''
        event.text += '\n[' + label + text + ']'
    elif count == 12:
        event.text += '\n[Дополнительные превью и стикеры опущены: лимит контекста.]'
    event._max_passive_count = count + 1
    return True

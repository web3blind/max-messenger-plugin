"""Privacy boundary shared by Queue.admit/admit_batch and direct MAX ingress.

Sealed controls are process-local receipts, not caller-supplied metadata. A boot
key and transport scope bind them; queued controls at restart are inert. Raw
payloads cannot forge a receipt: admission always discards incoming control types.
"""

import hashlib
import hmac
import json
import re
import secrets
from .connect_store import ConnectStore
from .targets import native_id

_KEY = secrets.token_bytes(32)
_TYPE = '_max_connectmax_control'


def looks_control(text):
    return isinstance(text, str) and text.lstrip().lower().startswith('/connectmax')


def _scrub(value):
    if isinstance(value, str):
        return '[MAX connect command redacted]' if '/connectmax' in value.lower() else value
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if not str(k).startswith('_max_connect')}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _mac(control, scope):
    data = json.dumps([scope, control], sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    return hmac.new(_KEY, data.encode('ascii'), hashlib.sha256).hexdigest()


def sanitize_update(update, scope):
    if not isinstance(update, dict):
        return update
    if str(update.get('update_type', '')).startswith('_max_connect'):
        return {'update_type': '_max_connectmax_invalid'}
    message = update.get('message')
    message = message if isinstance(message, dict) else {}
    body = message.get('body')
    body = body if isinstance(body, dict) else {}
    text = body.get('text')
    if not looks_control(text):
        return _scrub(update)
    # Throw away the WHOLE raw message (including linked/forward/media data).
    fingerprint = hashlib.sha256(json.dumps(update, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    control = {'update_type': _TYPE, 'verb': 'invalid', 'fingerprint': fingerprint}
    try:
        sender, recipient = message['sender'], message['recipient']
        if update.get('update_type') != 'message_created' or sender.get('is_bot') is not False:
            raise ValueError('not a human message')
        user, chat = native_id(sender['user_id']), native_id(recipient['chat_id'])
        if recipient.get('chat_type') not in {'dialog', 'chat'}:
            raise ValueError('invalid control surface')
        parts = str(text).strip().split()
        if parts[0] != '/connectmax':
            raise ValueError('not exact command')
        control.update(user=user, chat=chat, kind=recipient['chat_type'])
        if len(parts) == 1:
            control['verb'] = 'issue'
        elif len(parts) == 2 and ConnectStore.digest(parts[1]):
            control.update(verb='claim', digest=ConnectStore.digest(parts[1]))
        elif len(parts) == 2 and parts[1] in {'cancel', 'revoke'}:
            control['verb'] = parts[1]
        elif len(parts) == 3 and parts[1] in {'confirm', 'cancel'} and re.fullmatch('[a-f0-9]{32}', parts[2]):
            control.update(verb=parts[1], request=parts[2])
    except (KeyError, TypeError, ValueError, AttributeError):
        control = {'update_type': _TYPE, 'verb': 'invalid', 'fingerprint': fingerprint}
    control['seal'] = _mac(control, scope)
    return control


def verify_control(update, scope):
    if not isinstance(update, dict) or update.get('update_type') != _TYPE:
        return None
    control = dict(update)
    seal = control.pop('seal', None)
    if not isinstance(seal, str) or not hmac.compare_digest(seal, _mac(control, scope)):
        return None
    return control

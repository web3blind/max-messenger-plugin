"""Configuration-owned navigator: one persisted MID, never replay an uncertain POST."""
import asyncio
import html
import logging
from .client import APIError
from .project_controls import project_tag

log = logging.getLogger(__name__)


def contents(adapter, chat, *, disabled=False):
    commands = ['/projects', '/project create', '/new']
    lines = ['Навигатор проектов', 'Выбор направления у каждого участника свой.',
             '/projects — список; /project create Название — новый проект;',
             '/new — новая сессия только выбранного направления.']
    if disabled:
        return 'Навигатор проектов отключён.', []
    if adapter.settings.shared_projects_enabled(chat):
        for p in adapter.projects.menu(chat, 'shared', limit=6):
            lines.append(p.name[:160] + project_tag(adapter.settings, p, separator=' '))
            commands.append('/project select ' + p.id)
        lines.append('/projects — остальные направления, если их больше шести.')
    else:
        lines.append('Личные проекты открываются по /projects; их имена здесь не публикуются.')
    keyboard = {'type': 'inline_keyboard', 'payload': {'buttons': [
        [{'type': 'message', 'text': c}] for c in commands]}}
    return '\n'.join(lines), [keyboard]


def pinned_mid(result):
    if not isinstance(result, dict) or 'message' not in result:
        raise ValueError('Missing pin readback')
    message = result['message']
    if message is None:
        return None
    mid = message.get('body', {}).get('mid')
    if not isinstance(mid, str) or not mid:
        raise ValueError('Invalid pin readback')
    return mid


async def verify(adapter, chat, mid, text, attachments):
    result = await adapter.client.request('GET', '/messages/' + mid)
    message = result.get('message', result)
    if (str(message.get('recipient', {}).get('chat_id')) != chat.removeprefix('chat:')
            or message.get('body', {}).get('mid') != mid
            or message['body'].get('text') != html.unescape(text)
            or message['body'].get('attachments', []) != attachments):
        raise ValueError('Navigator message readback mismatch')


async def reconcile(adapter, chat):
    lock = getattr(adapter, '_navigator_lock', None)
    if lock is None:
        lock = adapter._navigator_lock = asyncio.Lock()
    async with lock:
        try:
            await _reconcile(adapter, chat)
        except (APIError, ValueError):
            # Never grant authority or retry an uncertain create on reconciliation failure.
            log.warning('MAX navigator reconciliation needs operator attention')


async def _reconcile(adapter, chat):
    adapter._state()
    store = adapter.projects
    saved = store.navigator(chat)
    enabled = (adapter.settings.projects_enabled(chat)
               and chat.removeprefix('chat:') in adapter.settings.project_navigator_chats)
    if not enabled and saved is None:
        return
    if any('chat:' + p.chat_id == chat for p in adapter.settings.comment_chats):
        return
    info = await adapter.client.request('GET', '/chats/' + chat.removeprefix('chat:'))
    if info.get('type') != 'chat':
        raise ValueError('Navigator requires an ordinary group chat')
    pin_path = '/chats/' + chat.removeprefix('chat:') + '/pin'
    current = pinned_mid(await adapter.client.request('GET', pin_path))
    mid = saved['message_id'] if saved else None
    if current and current != mid and mid is None:
        return  # Do not publish a new navigator beside a foreign pin.
    if saved and saved['state'] == 'creating':
        return  # Crash/uncertain POST: no known MID, no automatic second message.
    text, attachments = contents(adapter, chat, disabled=not enabled)
    text = html.escape(text, quote=False)
    if mid is None:
        if not enabled:
            return
        store.navigator(chat, state='creating')
        result = await adapter._send_payload(chat, text, attachments, metadata={'format': 'html'})
        if not result.success or not result.message_id:
            return
        mid = result.message_id
        store.navigator(chat, state='owned', mid=mid)
    else:
        result = await adapter.client.request('PUT', '/messages', params={'message_id': mid},
            json={'text': text, 'format': 'html', 'attachments': attachments})
        if result.get('success') is False:
            raise ValueError('Navigator edit refused')
    await verify(adapter, chat, mid, text, attachments)
    # Recheck just before mutation; MAX offers no conditional compare-and-pin API.
    current = pinned_mid(await adapter.client.request('GET', pin_path))
    if current and current != mid:
        return
    if enabled and current != mid:
        result = await adapter.client.request('PUT', pin_path, json={'message_id': mid, 'notify': False})
        if result.get('success') is False:
            raise ValueError('Navigator pin refused')
        if pinned_mid(await adapter.client.request('GET', pin_path)) != mid:
            raise ValueError('Navigator pin readback mismatch')
    elif not enabled and current == mid:
        result = await adapter.client.request('DELETE', pin_path)
        if result.get('success') is False or pinned_mid(await adapter.client.request('GET', pin_path)) == mid:
            raise ValueError('Navigator unpin readback mismatch')
    store.navigator(chat, state='owned' if enabled else 'disabled', mid=mid)


async def reconcile_all(adapter):
    adapter._state()
    chats = {'chat:' + c for c in adapter.settings.project_navigator_chats}
    chats.update(r[0] for r in adapter.projects._db.execute('SELECT chat_id FROM navigator_state'))
    for chat in sorted(chats):
        await reconcile(adapter, chat)

"""Authenticated literal project commands; shared namespaces never become actors."""
import shlex
import json
from html import escape
from .project_controls import panel, project_tag
from .client import APIError


async def message_excerpt(adapter, chat, row):
    """Read only an already indexed message, validating exact destination and MID."""
    unavailable = 'Сообщение недоступно.'
    try:
        result = await adapter.client.request('GET', '/messages/' + row['message_id'])
    except APIError:
        return unavailable
    message = result.get('message', result)
    body = message.get('body') or {}
    if (str(message.get('recipient', {}).get('chat_id')) != chat.removeprefix('chat:')
            or body.get('mid') != row['message_id']):
        return unavailable
    text = body.get('text')
    if not isinstance(text, str) or not text:
        return 'Сообщение с вложением.' if body.get('attachments') else unavailable
    return text if len(text) <= 1000 else text[:1000] + '\n[Фрагмент. Полный текст — в исходном сообщении.]'


async def command(adapter, event):
    chat, actor = event.source.chat_id, event.source.user_id
    settings, store = adapter.settings, adapter.projects
    from gateway.slash_access import policy_for_chat_type
    policy = policy_for_chat_type(adapter.config.extra, event.source.chat_type)
    if not policy.can_run(actor, event.get_command()):
        return (await adapter.send(chat, 'У вас нет права выполнять эту команду.',
                                   reply_to=event.message_id, metadata={'format': 'plain'})).success
    if not settings.projects_enabled(chat):
        return (await adapter.send(chat, 'Проекты отключены в этом чате.', reply_to=event.message_id)).success
    scope = settings.project_scope(chat, actor)
    shared = scope == 'shared'
    def target_project(pid):
        p = store.get(chat, scope, pid)
        kind = {'dm': 'dialog', 'group': 'chat', 'channel': 'channel'}[event.source.chat_type]
        if not adapter._authorized(actor, chat.removeprefix('chat:'), kind, thread_id=p.thread_id):
            raise ValueError('Project access denied')
        return p

    def select(pid):
        p = target_project(pid)
        return store.selected_shared(chat, actor, p.id) if shared else store.select(chat, actor, p.id)
    try:
        args = shlex.split(event.get_command_args())
        action = args[0] if args else 'list'
        if action in {'rename', 'cwd', 'context', 'skills', 'copy-response', 'pin', 'unpin'}:
            target_project(args[1])
        if action == 'chat-settings':
            value = json.loads(args[1])
            if not isinstance(value, dict) or set(value) != {'skills', 'context', 'cwd'}:
                raise ValueError('Explicit complete chat settings required')
            store.set_chat_context(chat, scope, **value)
            text = 'Настройки чата обновлены. cwd — только метаданные.'
        elif action == 'create':
            if len(args) == 1:
                text = 'Введите название: /project create Название'
            else:
                p = store.create(chat, scope, ' '.join(args[1:]))
                select(p.id)
                text = f'Проект создан: {p.name}\nID: {p.id}' + project_tag(settings, p, switch=True, separator='\n')
        elif action == 'select':
            p = select(args[1])
            text = 'Выбран проект: ' + p.name + project_tag(settings, p, switch=True, separator='\n')
        elif action in {'rename', 'cwd', 'context', 'skills'}:
            field = 'name' if action == 'rename' else action
            value = args[2:] if action == 'skills' else ' '.join(args[2:])
            p = store.edit(chat, scope, args[1], **{field: value})
            text = 'Проект обновлён: ' + p.name
        elif action == 'copy-response':
            if len(args) != 3 or args[2] not in {'on', 'off'}:
                raise ValueError('Use copy-response ID on|off')
            p = store.set_copy_response(chat, scope, args[1], args[2] == 'on')
            text = 'Копирование ответа: ' + ('включено' if p.copy_response else 'выключено')
        elif action in {'pin', 'unpin'}:
            p = store.pin(chat, scope, args[1], action == 'pin')
            text = 'Порядок проектов обновлён: ' + p.name
        elif action == 'messages':
            p = target_project(args[1]) if len(args) > 1 else adapter._route_project(chat, actor)
            if p is None:
                raise ValueError('Select a direction')
            target_project(p.id)
            offset = int(args[2]) if len(args) > 2 else 0
            rows = store.messages(chat, scope, p.id, offset=offset, limit=11)
            text = f'Сообщения: {p.name}\nЧат: {chat}' + project_tag(settings, p, separator='\n') + '\nИндекс с момента включения; не полный архив.\n'
            entries = []
            for row in rows[:10]:
                excerpt = await message_excerpt(adapter, chat, row)
                entries.append(f'{row["flow"]}: {row["message_id"]} (инициатор user:{row["actor"]})\n{excerpt}')
            text += '\n\n'.join(entries) or 'Пока нет записей.'
            if len(rows) > 10:
                text += f'\n/project messages {p.id} {offset + 10}'
        elif action in {'list'} or action.isdecimal():
            offset = int(action) if action.isdecimal() else (int(args[1]) if len(args) > 1 else 0)
            if settings.project_chats is not None or shared:
                text, attachments = panel(store, chat, scope, offset=offset,
                    selected=adapter._route_project(chat, actor), shared=shared)
                return (await adapter._send_payload(chat, escape(text), attachments, reply_to=event.message_id, metadata={'format': 'html'})).success
            rows = store.menu(chat, scope, offset=offset)
            text = 'Проекты:\n' + '\n'.join(f'{p.name}. ID: {p.id}' for p in rows) + '\n/project create Название\n/project select ID\n/projects 5 — следующая страница.'
        else:
            raise ValueError('Unknown action')
    except (ValueError, KeyError, IndexError, TypeError):
        text = 'Некорректная команда проекта. Используйте /projects.'
    result = await adapter.send(chat, escape(text), reply_to=event.message_id, metadata={'format': 'html'})
    from .project_navigator import reconcile
    await reconcile(adapter, chat)
    return result.success

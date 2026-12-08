"""Explicit, scoped project panel. Message buttons send their literal command text."""

PAGE_SIZE = 5


def project_tag(settings, project, *, switch=False, separator='\n\n'):
    """Generate presentation only; never remove literal response text."""
    mode = settings.tag_mode_for(project.chat_id) if project is not None else 'off'
    if project is not None and (mode == 'messages'
            or switch and mode == 'switch'):
        return separator + project.hashtag
    return ''


def tagged_html(adapter, chat, mid, content):
    """Keep direction provenance on direct native control edits too."""
    project = adapter.projects.delivered(chat, mid) if adapter.projects else None
    if project is not None:
        if not adapter.settings.projects_enabled(chat):
            raise ValueError('Projects disabled')
        adapter._delivery_project(chat, project.thread_id, reply_to=mid)
        content += project_tag(adapter.settings, project)
    if len(content) > 4000:
        raise ValueError('Tagged control edit exceeds MAX limit')
    return content



def panel(store, chat, actor, *, offset=0, selected=None, shared=False):
    rows = store.menu(chat, actor, limit=PAGE_SIZE + 1, offset=offset)
    selected = selected if shared else store.selected(chat, actor)
    lines = ['Проекты', 'Выбран: ' + (selected.name[:160] if selected else 'нет')]
    commands = []
    for project in rows[:PAGE_SIZE]:
        label = project.name.replace('\n', ' ')[:160]
        lines.append(('★ ' if project.pinned else '') + label + '\n/project select ' + project.id)
        commands.append('/project select ' + project.id)
    if not rows:
        lines.append('На этой странице нет проектов.' if offset else 'Пока нет проектов.')
    if offset:
        commands.append('/projects ' + str(max(0, offset - PAGE_SIZE)))
    if len(rows) > PAGE_SIZE:
        commands.append('/projects ' + str(offset + PAGE_SIZE))
    lines.extend([
        'Создать: /project create Название',
        'Изменить: /project rename ID Название; /project context ID Текст',
        'Скиллы: /project skills ID skill1 skill2; закрепить: /project pin ID',
        'cwd — только метаданные: /project cwd ID /путь',
        '/new — новая сессия в выбранном проекте (если он есть).',
        '/help — справка по командам Hermes.',
        'Кнопка отправляет команду от нажавшего. ' + ('Направления и контекст общие; выбор у каждого свой.' if shared else 'Проекты доступны только их владельцу в этом чате.'),
        '/project messages ID — известные сообщения направления.',
        '/project copy-response ID on|off — кнопка чистого текста ответа (до 1024 символов).',
    ])
    commands.extend(['/project create', '/new', '/help'])
    keyboard = {'type': 'inline_keyboard', 'payload': {'buttons': [
        [{'type': 'message', 'text': command}] for command in commands]}}
    return '\n'.join(lines), [keyboard]

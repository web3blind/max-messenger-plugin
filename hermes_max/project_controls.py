"""Explicit, scoped project panel. Message buttons send their literal command text."""

PAGE_SIZE = 5


def panel(store, chat, actor, *, offset=0):
    rows = store.menu(chat, actor, limit=PAGE_SIZE + 1, offset=offset)
    selected = store.selected(chat, actor)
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
        'Кнопка отправляет показанную команду от нажавшего; проекты доступны только их владельцу в этом чате.',
    ])
    commands.extend(['/new', '/help'])
    keyboard = {'type': 'inline_keyboard', 'payload': {'buttons': [
        [{'type': 'message', 'text': command}] for command in commands]}}
    return '\n'.join(lines), [keyboard]

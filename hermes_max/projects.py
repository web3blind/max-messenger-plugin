"""Plugin-owned project metadata. No session keys or core session database access.

Use a dedicated profile-scoped file (e.g. <plugin-state>/projects.sqlite3).
A project lane is a SessionSource.thread_id, not a second session engine.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path

_APPLICATION_ID = 0x4D585052


@dataclass(frozen=True)
class Project:
    id: str
    chat_id: str
    owner_id: str
    name: str
    cwd: str
    skills: tuple[str, ...]
    context: str
    pinned: bool = False
    copy_response: bool = False
    hashtag_slug: str = ''

    @property
    def hashtag(self) -> str:
        return '#' + self.hashtag_slug if self.hashtag_slug else '#maxdir' + self.id

    @property
    def thread_id(self) -> str:
        return 'max-project-' + self.id


def _text(value: str, name: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()) or '\x00' in value:
        raise ValueError('Invalid ' + name)
    return value


def _skills(values) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise ValueError('Skills must be a sequence')
    return tuple(dict.fromkeys(_text(v, 'skill') for v in values))


def _tag_slug(name: str) -> str:
    # Local plain-text policy, not a promise of MAX hashtag recognition/search.
    normalized = unicodedata.normalize('NFKC', name).casefold()
    slug = ''.join(c if c.isalpha() or c.isdecimal() else '_' for c in normalized)
    slug = re.sub('_+', '_', slug).strip('_') or 'направление'
    if not slug[0].isalpha():
        slug = 'направление_' + slug
    return slug[:64].rstrip('_')


class ProjectStore:
    """Synchronous, short SQLite transactions; instances belong to one thread.

    Lookups require chat and storage scope. Numeric scopes are actor-private;
    reserved 'shared' is metadata namespace only, never an identity/ACL principal.
    Shared selections are per real actor/chat; native sessions remain in Hermes.
    Supply canonical IDs consistently.
    """
    def __init__(self, path: str | Path):
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        try:
            app_id = self._db.execute('PRAGMA application_id').fetchone()[0]
            tables = self._db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if app_id != _APPLICATION_ID and (app_id or tables):
                raise ValueError('Not a MAX projects database')
            with self._db:
                self._db.execute(f'PRAGMA application_id={_APPLICATION_ID}')
                self._db.execute('CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, owner_id TEXT NOT NULL, name TEXT NOT NULL, cwd TEXT NOT NULL, skills TEXT NOT NULL, context TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0)')
                columns = {r[1] for r in self._db.execute('PRAGMA table_info(projects)')}
                if 'copy_response' not in columns:
                    self._db.execute('ALTER TABLE projects ADD COLUMN copy_response INTEGER NOT NULL DEFAULT 0')
                if 'hashtag_slug' not in columns:
                    self._db.execute("ALTER TABLE projects ADD COLUMN hashtag_slug TEXT NOT NULL DEFAULT ''")
                self._db.execute("CREATE UNIQUE INDEX IF NOT EXISTS project_hashtag_slug ON projects(chat_id,hashtag_slug) WHERE hashtag_slug != ''")
                self._db.execute('CREATE TABLE IF NOT EXISTS delivery_controls (chat_id TEXT, message_id TEXT, attachments TEXT NOT NULL, PRIMARY KEY(chat_id,message_id))')
                self._db.execute('CREATE TABLE IF NOT EXISTS deliveries (chat_id TEXT, owner_id TEXT, message_id TEXT, project_id TEXT NOT NULL, PRIMARY KEY(chat_id,owner_id,message_id))')
                self._db.execute('CREATE TABLE IF NOT EXISTS selections (chat_id TEXT, owner_id TEXT, project_id TEXT NOT NULL, PRIMARY KEY(chat_id,owner_id))')
                self._db.execute('CREATE TABLE IF NOT EXISTS chat_context (chat_id TEXT, owner_id TEXT, cwd TEXT, skills TEXT, context TEXT, PRIMARY KEY(chat_id,owner_id))')
                self._db.execute('CREATE TABLE IF NOT EXISTS direction_messages (sequence INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, scope TEXT NOT NULL, project_id TEXT NOT NULL, message_id TEXT NOT NULL, actor TEXT NOT NULL, kind TEXT NOT NULL, flow TEXT NOT NULL, UNIQUE(chat_id,message_id))')
                self._db.execute('CREATE TABLE IF NOT EXISTS shared_selections (chat_id TEXT, actor TEXT, project_id TEXT NOT NULL, PRIMARY KEY(chat_id,actor))')
                self._db.execute('CREATE TABLE IF NOT EXISTS navigator_state (chat_id TEXT PRIMARY KEY, message_id TEXT, state TEXT NOT NULL)')
                self._db.execute('CREATE TABLE IF NOT EXISTS activity (sequence INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT UNIQUE NOT NULL)')
        except BaseException:
            self._db.close()
            raise

    def close(self):
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @staticmethod
    def _project(row) -> Project:
        return Project(row['id'], row['chat_id'], row['owner_id'], row['name'],
                       row['cwd'], tuple(json.loads(row['skills'])), row['context'], bool(row['pinned']), bool(row['copy_response']), row['hashtag_slug'])

    def create(self, chat_id: str, owner_id: str, name: str, *, cwd: str = '', skills=(), context: str = '') -> Project:
        project = Project(uuid.uuid4().hex, _text(chat_id, 'chat'), _text(owner_id, 'owner'),
                          _text(name, 'name'), _text(cwd, 'cwd', empty=True), _skills(skills),
                          _text(context, 'context', empty=True))
        with self._db:
            # Allocate across all scopes in the chat under the same writer lock.
            self._db.execute('BEGIN IMMEDIATE')
            base = _tag_slug(project.name)
            used = {r['hashtag_slug'] or 'maxdir' + r['id'] for r in self._db.execute(
                'SELECT id,hashtag_slug FROM projects WHERE chat_id=?', (chat_id,))}
            slug, number = base, 1
            while slug in used:
                number += 1
                suffix = '_' + str(number)
                slug = base[:64 - len(suffix)].rstrip('_') + suffix
            project = replace(project, hashtag_slug=slug)
            self._db.execute('INSERT INTO projects (id,chat_id,owner_id,name,cwd,skills,context,pinned,hashtag_slug) VALUES (?,?,?,?,?,?,?,?,?)',
                             (project.id, project.chat_id, project.owner_id, project.name,
                              project.cwd, json.dumps(project.skills), project.context, 0, project.hashtag_slug))
            self._touch(project.id)
        return project

    def get(self, chat_id: str, owner_id: str, project_id: str) -> Project:
        row = self._db.execute('SELECT * FROM projects WHERE id=? AND chat_id=? AND owner_id=?',
                               (project_id, chat_id, owner_id)).fetchone()
        if row is None:
            raise KeyError('Unknown project in owner/chat scope')
        return self._project(row)

    def delivery_project(self, chat_id: str, project_id: str) -> Project:
        """Resolve an outbound lane; caller must authorize the returned owner before I/O."""
        row = self._db.execute('SELECT * FROM projects WHERE id=? AND chat_id=?',
                               (project_id, chat_id)).fetchone()
        if row is None:
            raise KeyError('Unknown project in target scope')
        return self._project(row)

    def select(self, chat_id: str, owner_id: str, project_id: str) -> Project:
        project = self.get(chat_id, owner_id, project_id)
        with self._db:
            self._db.execute('INSERT OR REPLACE INTO selections VALUES (?,?,?)', (chat_id, owner_id, project_id))
            self._touch(project_id)
        return project

    def selected(self, chat_id: str, owner_id: str) -> Project | None:
        row = self._db.execute('SELECT p.* FROM projects p JOIN selections s ON p.id=s.project_id AND p.chat_id=s.chat_id AND p.owner_id=s.owner_id WHERE s.chat_id=? AND s.owner_id=?', (chat_id, owner_id)).fetchone()
        return self._project(row) if row is not None else None

    def record_delivery(self, chat_id: str, owner_id: str, message_id: str, project_id: str):
        """Record each successfully sent MAX mid. Never guess from last selection."""
        self.get(chat_id, owner_id, project_id)
        _text(message_id, 'message')
        with self._db:
            inserted = self._db.execute('INSERT OR IGNORE INTO deliveries VALUES (?,?,?,?)',
                                        (chat_id, owner_id, message_id, project_id)).rowcount
            actual = self._db.execute('SELECT project_id FROM deliveries WHERE chat_id=? AND owner_id=? AND message_id=?',
                                      (chat_id, owner_id, message_id)).fetchone()[0]
            if actual != project_id:
                raise ValueError('Delivery provenance cannot be reassigned')
            if inserted:
                self._touch(project_id)

    def route(self, chat_id: str, owner_id: str, *, reply_to: str | None = None,
              project_id: str | None = None) -> Project | None:
        """Explicit target > recorded reply > persisted selection. No selection mutation."""
        if project_id is not None:
            return self.get(chat_id, owner_id, project_id)
        if reply_to is not None:
            row = self._db.execute('SELECT project_id FROM deliveries WHERE chat_id=? AND owner_id=? AND message_id=?',
                                   (chat_id, owner_id, reply_to)).fetchone()
            if row:
                return self.get(chat_id, owner_id, row[0])
        return self.selected(chat_id, owner_id)

    def controls(self, chat, mid, attachments=None):
        if attachments is not None:
            with self._db:
                self._db.execute('INSERT OR REPLACE INTO delivery_controls VALUES (?,?,?)', (chat, mid, json.dumps(attachments)))
        row = self._db.execute('SELECT attachments FROM delivery_controls WHERE chat_id=? AND message_id=?', (chat, mid)).fetchone()
        return json.loads(row[0]) if row else None

    def set_copy_response(self, chat, scope, pid, enabled):
        self.get(chat, scope, pid)
        if type(enabled) is not bool:
            raise ValueError('copy_response must be boolean')
        with self._db:
            self._db.execute('UPDATE projects SET copy_response=? WHERE id=? AND chat_id=? AND owner_id=?', (int(enabled), pid, chat, scope))
        return self.get(chat, scope, pid)

    def delivered(self, chat, mid):
        rows = self._db.execute('SELECT DISTINCT project_id FROM deliveries WHERE chat_id=? AND message_id=?', (chat, mid)).fetchall()
        if len(rows) > 1:
            raise ValueError('Ambiguous delivery provenance')
        return self.delivery_project(chat, rows[0][0]) if rows else None

    def record_message(self, chat, scope, project_id, mid, actor, kind, flow):
        self.get(chat, scope, project_id)
        for value in (mid, actor):
            _text(value, 'message identity')
        if (kind not in {'dialog', 'chat'} and not (kind == 'unknown' and flow == 'out')) or flow not in {'in', 'out'}:
            raise ValueError('Invalid direction provenance')
        values = (chat, scope, project_id, mid, actor, kind, flow)
        with self._db:
            row = self.message(chat, mid)
            if row and tuple(row[k] for k in ('chat_id', 'scope', 'project_id', 'message_id', 'actor', 'kind', 'flow')) != values:
                raise ValueError('Message provenance cannot be reassigned')
            self._db.execute('INSERT OR IGNORE INTO direction_messages (chat_id,scope,project_id,message_id,actor,kind,flow) VALUES (?,?,?,?,?,?,?)', values)

    def message(self, chat, mid):
        return self._db.execute('SELECT * FROM direction_messages WHERE chat_id=? AND message_id=?', (chat, mid)).fetchone()

    def messages(self, chat, scope, project_id, *, offset=0, limit=10):
        self.get(chat, scope, project_id)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError('Invalid message page')
        return self._db.execute('SELECT * FROM direction_messages WHERE chat_id=? AND scope=? AND project_id=? ORDER BY sequence DESC LIMIT ? OFFSET ?', (chat, scope, project_id, limit, offset)).fetchall()

    def selected_shared(self, chat, actor, project_id=None):
        if project_id is not None:
            self.get(chat, 'shared', project_id)
            with self._db:
                self._db.execute('INSERT OR REPLACE INTO shared_selections VALUES (?,?,?)', (chat, actor, project_id))
        row = self._db.execute('SELECT project_id FROM shared_selections WHERE chat_id=? AND actor=?', (chat, actor)).fetchone()
        return self.get(chat, 'shared', row[0]) if row else None

    def navigator(self, chat, *, state=None, mid=None):
        if state is not None:
            with self._db:
                self._db.execute('INSERT OR REPLACE INTO navigator_state VALUES (?,?,?)', (chat, mid, state))
        return self._db.execute('SELECT * FROM navigator_state WHERE chat_id=?', (chat,)).fetchone()

    def _touch(self, project_id):
        self._db.execute('INSERT OR REPLACE INTO activity (project_id) VALUES (?)', (project_id,))

    def edit(self, chat_id: str, owner_id: str, project_id: str, **changes) -> Project:
        self.get(chat_id, owner_id, project_id)
        if not changes or not set(changes) <= {'name', 'cwd', 'skills', 'context'}:
            raise ValueError('Unsupported project fields')
        values = {}
        for key, value in changes.items():
            values[key] = json.dumps(_skills(value)) if key == 'skills' else _text(value, key, empty=key != 'name')
        with self._db:
            self._db.execute('UPDATE projects SET ' + ','.join(key + '=?' for key in values) + ' WHERE id=? AND chat_id=? AND owner_id=?',
                             (*values.values(), project_id, chat_id, owner_id))
        return self.get(chat_id, owner_id, project_id)

    def rename(self, chat_id: str, owner_id: str, project_id: str, name: str) -> Project:
        return self.edit(chat_id, owner_id, project_id, name=name)

    def pin(self, chat_id: str, owner_id: str, project_id: str, pinned: bool = True) -> Project:
        self.get(chat_id, owner_id, project_id)
        if type(pinned) is not bool:
            raise ValueError('Pinned must be boolean')
        with self._db:
            self._db.execute('UPDATE projects SET pinned=? WHERE id=? AND chat_id=? AND owner_id=?',
                             (int(pinned), project_id, chat_id, owner_id))
        return self.get(chat_id, owner_id, project_id)

    def set_chat_context(self, chat_id: str, owner_id: str, *, cwd: str = '', skills=(), context: str = ''):
        values = (_text(chat_id, 'chat'), _text(owner_id, 'owner'), _text(cwd, 'cwd', empty=True),
                  json.dumps(_skills(skills)), _text(context, 'context', empty=True))
        with self._db:
            self._db.execute('INSERT OR REPLACE INTO chat_context VALUES (?,?,?,?,?)', values)

    def context_for(self, chat_id: str, owner_id: str, project_id: str | None = None) -> dict:
        project = self.get(chat_id, owner_id, project_id) if project_id is not None else self.selected(chat_id, owner_id)
        row = self._db.execute('SELECT * FROM chat_context WHERE chat_id=? AND owner_id=?', (chat_id, owner_id)).fetchone()
        skills = tuple(json.loads(row['skills'])) if row else ()
        context = row['context'] if row else ''
        cwd = row['cwd'] if row else ''
        if project:
            skills = tuple(dict.fromkeys((*skills, *project.skills)))
            context = '\n\n'.join(v for v in (context, project.context) if v)
            cwd = project.cwd or cwd
        return {'skills': skills, 'context': context, 'cwd': cwd}

    def menu(self, chat_id: str, owner_id: str, *, limit: int = 5, offset: int = 0) -> list[Project]:
        if type(limit) is not int or not 1 <= limit <= 10 or type(offset) is not int or offset < 0:
            raise ValueError('Invalid menu page')
        rows = self._db.execute('SELECT p.* FROM projects p LEFT JOIN activity a ON p.id=a.project_id WHERE p.chat_id=? AND p.owner_id=? ORDER BY p.pinned DESC, COALESCE(a.sequence,0) DESC, p.rowid DESC LIMIT ? OFFSET ?',
                                (chat_id, owner_id, limit, offset)).fetchall()
        return [self._project(row) for row in rows]

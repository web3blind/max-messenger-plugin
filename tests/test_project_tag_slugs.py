"""Readable tags are durable metadata, not renamed routing or a native MAX filter."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from hermes_max.projects import ProjectStore


class ProjectTagSlugs(unittest.TestCase):
    def test_six_approved_category_names_get_readable_tags_without_runtime_special_cases(self):
        names = ('Переводы', 'Поиск и места', 'Еда и покупки', 'Автомобили', 'Расходы', 'Быт и техника')
        expected = ('#переводы', '#поиск_и_места', '#еда_и_покупки', '#автомобили', '#расходы', '#быт_и_техника')
        with ProjectStore(':memory:') as store:
            projects = [store.create('chat:-9', 'shared', name) for name in names]
            self.assertEqual(tuple(p.hashtag for p in projects), expected)
            self.assertEqual({p.id for p in store.menu('chat:-9', 'shared', limit=6)},
                             {p.id for p in projects})

    def test_readable_unicode_normalization_collision_and_rename_are_durable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'projects.sqlite3'
            with ProjectStore(path) as store:
                p = store.create('chat:-9', 'shared', '  ЕДА и напитки! ☕ ')
                q = store.create('chat:-9', '7', 'еда---и_напитки')
                r = store.create('chat:-9', 'shared', 'Еда и напитки')
                self.assertEqual([x.hashtag for x in (p, q, r)],
                    ['#еда_и_напитки', '#еда_и_напитки_2', '#еда_и_напитки_3'])
                store.record_delivery('chat:-9', 'shared', 'old', p.id)
                store.record_message('chat:-9', 'shared', p.id, 'input', '7', 'chat', 'in')
                store.rename('chat:-9', 'shared', p.id, 'Совсем другое название')
                self.assertEqual(store.delivered('chat:-9', 'old').hashtag, p.hashtag)
                self.assertEqual(store.create('chat:-10', 'shared', p.name).hashtag, p.hashtag)
                self.assertEqual(store.create('chat:-9', 'shared', 'ＣＡＦＥ').hashtag, '#cafe')
                self.assertEqual(store.create('chat:-9', 'shared', 'Ёлка').hashtag, '#ёлка')
                self.assertEqual(store.create('chat:-9', 'shared', '!!! ☕').hashtag, '#направление')
                self.assertEqual(store.create('chat:-9', 'shared', '123').hashtag, '#направление_123')
                long = store.create('chat:-9', 'shared', 'я' * 1000)
                self.assertLessEqual(len(long.hashtag), 65)
                self.assertEqual(store.message('chat:-9', 'input')['project_id'], p.id)
            with ProjectStore(path) as store:
                self.assertEqual(store.get('chat:-9', 'shared', p.id).hashtag, p.hashtag)
                self.assertEqual(store.get('chat:-9', '7', q.id).hashtag, q.hashtag)
                self.assertEqual(store.create('chat:-9', 'shared', p.name).hashtag, '#еда_и_напитки_4')

    def test_existing_database_gets_no_reassigned_hashtag_or_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'projects.sqlite3'
            # Exact pre-readable-tag projects schema, including an old delivery.
            with sqlite3.connect(path) as db:
                db.execute('PRAGMA application_id=1297633362')
                db.execute('CREATE TABLE projects (id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, owner_id TEXT NOT NULL, name TEXT NOT NULL, cwd TEXT NOT NULL, skills TEXT NOT NULL, context TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0, copy_response INTEGER NOT NULL DEFAULT 0)')
                db.execute("INSERT INTO projects VALUES ('abc','chat:-9','shared','Еда','','[]','',0,0)")
                db.execute('CREATE TABLE deliveries (chat_id TEXT, owner_id TEXT, message_id TEXT, project_id TEXT NOT NULL, PRIMARY KEY(chat_id,owner_id,message_id))')
                db.execute("INSERT INTO deliveries VALUES ('chat:-9','shared','old-mid','abc')")
            with ProjectStore(path) as store:
                self.assertEqual(store.get('chat:-9', 'shared', 'abc').hashtag, '#maxdirabc')
                store.rename('chat:-9', 'shared', 'abc', 'Другое')
                self.assertEqual(store.delivered('chat:-9', 'old-mid').hashtag, '#maxdirabc')
                self.assertEqual(store.create('chat:-9', 'shared', 'maxdirabc').hashtag, '#maxdirabc_2')
                self.assertEqual(store.create('chat:-9', 'shared', 'Еда').hashtag, '#еда')
            with ProjectStore(path) as store:
                self.assertEqual(store.delivered('chat:-9', 'old-mid').hashtag, '#maxdirabc')

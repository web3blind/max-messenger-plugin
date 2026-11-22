"""Offline project metadata, never Hermes session storage."""
import tempfile
import unittest
from pathlib import Path


class ProjectTests(unittest.TestCase):
    def test_project_selection_survives_restart_with_thread_identity(self):
        from hermes_max.projects import ProjectStore
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'projects.sqlite3'
            with ProjectStore(path) as store:
                project = store.create('chat:1', 'alice', 'Research', cwd='/work/research',
                                       skills=['research', 'notes'], context='Only local data')
                store.select('chat:1', 'alice', project.id)
                self.assertEqual(store.selected('chat:1', 'alice'), project)
                self.assertIsNone(store.selected('chat:1', 'bob'))
            with ProjectStore(path) as store:
                restored = store.selected('chat:1', 'alice')
                self.assertEqual(restored, project)
                self.assertTrue(restored.thread_id.startswith('max-project-'))
                self.assertEqual(restored.cwd, '/work/research')
                self.assertEqual(restored.skills, ('research', 'notes'))
                self.assertEqual(restored.context, 'Only local data')

    def test_reply_provenance_does_not_switch_selected_project(self):
        from hermes_max.projects import ProjectStore
        with ProjectStore(':memory:') as store:
            old = store.create('chat:1', 'alice', 'Old')
            new = store.create('chat:1', 'alice', 'New')
            store.select('chat:1', 'alice', new.id)
            store.record_delivery('chat:1', 'alice', 'mid-old', old.id)
            self.assertEqual(store.route('chat:1', 'alice', reply_to='mid-old'), old)
            self.assertEqual(store.selected('chat:1', 'alice'), new)
            self.assertEqual(store.route('chat:1', 'alice', reply_to='mid-old', project_id=new.id), new)
            self.assertEqual(store.route('chat:1', 'alice', reply_to='unknown'), new)
            self.assertIsNone(store.route('chat:1', 'bob', reply_to='mid-old'))
            with self.assertRaises(ValueError):
                store.record_delivery('chat:1', 'alice', 'mid-old', new.id)
            with self.assertRaises(KeyError):
                store.route('chat:2', 'alice', project_id=old.id)

    def test_edit_context_and_activity_menu_are_scoped_ordered_and_bounded(self):
        from hermes_max.projects import ProjectStore
        with ProjectStore(':memory:') as store:
            one = store.create('chat:1', 'alice', 'One', skills=['shared', 'project'])
            two = store.create('chat:1', 'alice', 'Two')
            store.set_chat_context('chat:1', 'alice', skills=['first', 'shared'], context='Common', cwd='/common')
            store.rename('chat:1', 'alice', one.id, 'Renamed')
            store.edit('chat:1', 'alice', one.id, cwd='/project', context='Specific')
            context = store.context_for('chat:1', 'alice', one.id)
            self.assertEqual(context, {'skills': ('first', 'shared', 'project'), 'context': 'Common\n\nSpecific', 'cwd': '/project'})
            store.select('chat:1', 'alice', one.id)
            self.assertEqual(store.menu('chat:1', 'alice', limit=1)[0].id, one.id)
            store.record_delivery('chat:1', 'alice', 'newest', two.id)
            self.assertEqual(store.menu('chat:1', 'alice', limit=1)[0].id, two.id)
            store.pin('chat:1', 'alice', one.id, True)
            self.assertEqual(store.menu('chat:1', 'alice', limit=1)[0].name, 'Renamed')
            self.assertEqual(store.menu('chat:1', 'bob'), [])
            with self.assertRaises(ValueError):
                store.menu('chat:1', 'alice', limit=100)
            with self.assertRaises(KeyError):
                store.edit('chat:1', 'bob', one.id, context='No')

    def test_unrelated_database_is_rejected_without_modification(self):
        import sqlite3
        from hermes_max.projects import ProjectStore
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'core.sqlite3'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE sessions (secret TEXT)')
                db.execute("INSERT INTO sessions VALUES ('do not touch')")
            db.close()
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                ProjectStore(path)
            self.assertEqual(path.read_bytes(), before)

    def test_project_metadata_context_and_delivery_restore_without_sessions(self):
        from hermes_max.projects import ProjectStore
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'projects.sqlite3'
            with ProjectStore(path) as store:
                store.set_chat_context('c', 'a', skills=['common'], context='Chat', cwd='/base')
                one = store.create('c', 'a', 'One', skills=['common', 'extra'])
                store.record_delivery('c', 'a', 'mid', one.id)
                store.pin('c', 'a', one.id)
            with ProjectStore(path) as store:
                self.assertEqual(store.route('c', 'a', reply_to='mid').id, one.id)
                self.assertEqual(store.context_for('c', 'a', one.id), {'skills': ('common', 'extra'), 'context': 'Chat', 'cwd': '/base'})
                self.assertTrue(store.menu('c', 'a')[0].pinned)
                self.assertFalse(store.pin('c', 'a', one.id, False).pinned)
                self.assertEqual(store.context_for('c', 'bob'), {'skills': (), 'context': '', 'cwd': ''})
                for kwargs in ({'name': ''}, {'name': 'x', 'skills': 'bad'}, {'name': 'x', 'cwd': '\x00'}):
                    with self.assertRaises(ValueError):
                        store.create('c', 'a', **kwargs)
                with self.assertRaises(ValueError):
                    store.edit('c', 'a', one.id, id='other')
                with self.assertRaises(ValueError):
                    store.pin('c', 'a', one.id, 'yes')

    def test_creation_is_activity_but_duplicate_delivery_is_not(self):
        from hermes_max.projects import ProjectStore
        with ProjectStore(':memory:') as store:
            one = store.create('c', 'a', 'One')
            store.record_delivery('c', 'a', 'mid', one.id)
            two = store.create('c', 'a', 'Two')
            self.assertEqual(store.menu('c', 'a')[0].id, two.id)
            store.record_delivery('c', 'a', 'mid', one.id)
            self.assertEqual(store.menu('c', 'a')[0].id, two.id)


if __name__ == '__main__':
    unittest.main()

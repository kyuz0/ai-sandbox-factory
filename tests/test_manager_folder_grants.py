"""Typed folder drafts preserve edits; native review binds actual mount grants."""
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import folders, settings_controls
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class FolderGrants(unittest.TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)
        temporary = tempfile.TemporaryDirectory(prefix='factory-folder-grants-')
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name).resolve()
        self.workspace = self.data / 'project'
        self.workspace.mkdir()
        (self.workspace / 'src').mkdir()
        self.reference = self.data / 'reference'
        self.reference.mkdir(mode=0o775)
        self.reference.chmod(0o775)
        (self.reference / 'keep.txt').write_text('Keep these files.')
        self.config['workspace'] = str(self.workspace)
        write_json(self.state / 'config.json', self.config)

    def form(self, rows):
        return {'section': 'directory', 'values': {'extra_folders': rows}}

    def test_autosave_keeps_incomplete_rows_but_only_declared_public_fields(self):
        with patch.object(folders, 'prepare_rows', side_effect=AssertionError('Draft save attempted folder validation')):
            saved = self.app.save_draft('example', {'id': secrets.token_hex(16), 'instance': fixture.ManagerFixture.generation(self),
                'revision': 0, 'sections': [self.form([{'source': ' unfinished path '}])]})
        self.assertEqual(saved['sections'][0]['values']['extra_folders'], [{'source': ' unfinished path ', 'name': '', 'read_only': True}])
        for row in ({'source': '/synthetic', 'password': 'synthetic-secret'}, {'source': []}, {'name': False}, {'read_only': 'yes'}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.app.save_draft('example', {'id': secrets.token_hex(16), 'instance': saved['instance'], 'revision': 0, 'sections': [self.form([row])]})
        self.assertEqual(len(self.app.store.list('drafts')), 1)
        self.assertNotIn('synthetic-secret', json.dumps(self.app.store.list('drafts')))
        with self.assertRaisesRegex(ValueError, 'Additional folder 1.*unfinished path.*missing'):
            self.app.preview('example', {'instance': saved['instance'], 'sections': saved['sections']}, 'session')
        self.assertEqual(self.app.draft(saved['id']), saved)

    def test_combined_review_contains_canonical_paths_modes_and_all_edits(self):
        grant = {'source': str(self.reference), 'name': '', 'read_only': False}
        instance = fixture.ManagerFixture.generation(self)
        review = self.app.preview('example', {'instance': instance, 'sections': [
            {'section': 'directory', 'values': {'extra_folders': [grant], 'working_directory': 'src'}},
            {'section': 'resources', 'values': {'memory': '8g'}}]}, 'session')
        plan = self.app.store.get('reviews', review['id'])['plan']
        self.assertEqual(plan['changes']['extra_folders'], [{'source': str(self.reference), 'name': 'reference', 'read_only': False}])
        self.assertEqual(plan['changes']['working_directory'], 'src')
        self.assertEqual(plan['changes']['memory'], '8g')
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertIn('/mnt/reference · read and write', json.dumps(review, ensure_ascii=False))
        self.assertEqual((self.reference / 'keep.txt').read_text(), 'Keep these files.')

    def test_removal_and_read_only_changes_remain_actual_reviewed_deltas(self):
        self.config['extra_folders'] = [{'source': str(self.reference), 'name': 'ref', 'read_only': False}]
        write_json(self.state / 'config.json', self.config)
        for rows in ([], [{'source': str(self.reference), 'name': 'ref', 'read_only': True}]):
            with self.subTest(rows=rows):
                review = self.app.preview('example', {'instance': fixture.ManagerFixture.generation(self), 'sections': [self.form(rows)]}, 'session')
                self.assertEqual(self.app.store.get('reviews', review['id'])['plan']['changes']['extra_folders'], rows)
                self.assertIn('/mnt/ref', json.dumps(review))
                self.assertEqual((self.reference / 'keep.txt').read_text(), 'Keep these files.')

    def test_native_validation_names_the_affected_row_and_keeps_no_invalid_review(self):
        for source in (str(self.workspace), str(self.root), str(self.data / 'missing')):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, 'Additional folder 1'):
                self.app.preview('example', {'instance': fixture.ManagerFixture.generation(self), 'sections': [self.form([{'source': source}])]}, 'session')
        self.assertEqual(self.app.store.list('reviews'), [])
        self.assertEqual(self.app.store.list('jobs'), [])
        with self.assertRaisesRegex(ValueError, 'cannot be combined.*overlap'):
            folders.prepare_rows([{'source': str(self.reference)}, {'source': str(self.reference)}], self.workspace, self.root)

    def test_shared_descriptor_has_native_row_defaults_and_scope(self):
        descriptor = next(row for row in settings_controls.describe(self.config, self.state) if row['id'] == 'directory')
        field = next(row for row in descriptor['fields'] if row['key'] == 'extra_folders')
        self.assertEqual(field['row_kind'], 'folders')
        self.assertEqual({row['key']: row['default'] for row in field['columns']}, {'source': '', 'name': '', 'read_only': True})
        self.assertEqual([row['key'] for row in descriptor['fields']], ['working_directory', 'extra_folders'])
        legacy = {**self.config, 'extra_folders':[{'source':str(self.reference), 'name':'existing'}]}
        descriptor = next(row for row in settings_controls.describe(legacy, self.state) if row['id'] == 'directory')
        field = next(row for row in descriptor['fields'] if row['key'] == 'extra_folders')
        self.assertEqual(field['value'], [{'source':str(self.reference), 'name':'existing', 'read_only':True}])

    def test_literal_path_spaces_are_preserved_and_reviewed_targets_cannot_change(self):
        existing = [{'source':str(self.reference), 'name':'existing', 'read_only':True}]
        self.config['extra_folders'] = existing
        write_json(self.state / 'config.json', self.config)
        spaced = self.data / 'reference '
        spaced.mkdir()
        body = {'instance': fixture.ManagerFixture.generation(self), 'sections': [self.form([{'source': str(spaced), 'name':'spaced'}])]}
        review = self.app.preview('example', body, 'session')
        plan = self.app.store.get('reviews', review['id'])['plan']
        self.assertEqual(plan['changes']['extra_folders'][0]['source'], str(spaced))
        self.assertEqual(plan['changes']['expected_extra_folders'], plan['changes']['extra_folders'])
        old = self.data / 'previous-reference'
        spaced.rename(old)
        spaced.symlink_to(self.reference, target_is_directory=True)
        from ai_sandbox_factory import sandbox
        with self.assertRaisesRegex(ValueError, 'Host folder changed location'):
            self.app.apply('example', {'instance': body['instance'], 'review': review['id'], 'invocation': secrets.token_hex(16)}, 'session')
        self.assertEqual(self.app.store.list('jobs'), [])
        for changes in (plan['changes'], {**plan['changes'], 'memory':'8g'}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'Host folder changed location'):
                sandbox.prepare_settings(self.config, self.state, changes)
        self.assertEqual(self.app.service.config('example')['extra_folders'], existing)
        # A fresh, explicit unreviewed request may select an alias. The native
        # form compiles it once, then the reviewed operation keeps that target.
        fresh = settings_controls.prepare(self.config, self.state, 'directory', {'extra_folders':[{'source':str(spaced), 'name':'fresh'}]})
        self.assertEqual(fresh['changes']['extra_folders'][0]['source'], str(self.reference))


if __name__ == '__main__':
    unittest.main()

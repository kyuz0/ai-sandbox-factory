"""Native Skills Library review, source/layout binding and durable global jobs."""
import copy
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import browser_features, frozen_inputs, manager_application, manager_jobs, manager_library, manager_lifecycle, manager_skills, registry, sandbox, skill_library


class Skills(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-manager-skills-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.enterContext(patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(self.root / 'registry')}))
        self.app = manager_application.Application(self.root / 'state')
        self.addCleanup(self.app.close)
        self.source = self.root / 'source'
        self.source.mkdir()
        for name in ('first', 'second'):
            folder = self.source / name
            folder.mkdir()
            (folder / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: Synthetic {name} skill.\n---\nInstructions\n')
            (folder / 'run.sh').write_text('#!/bin/sh\nprintf "synthetic"\n')
            (folder / 'run.sh').chmod(0o644)
        invalid = self.source / 'invalid'
        invalid.mkdir()
        (invalid / 'SKILL.md').write_text('No frontmatter\n')
        self.session = 'synthetic skills browser'

    def values(self, **kwargs):
        return {'kind': 'skill', 'action': 'discover', 'source': str(self.source), 'ref': '',
                'discovery': '', 'selected': [], 'entry': '', 'name': '', **kwargs}

    def review(self, values):
        draft = self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': values})
        review = self.app.library_review({'draft': draft['id'], 'revision': draft['revision']}, self.session)
        body = {'review': review['id'], 'invocation': secrets.token_hex(16), 'confirmation': review['confirmation']}
        return draft, review, body

    def inline(self, store, job, fd):
        manager_library.execute(store.root, job['id'], os.dup(fd))

    def run_values(self, values):
        draft, review, body = self.review(values)
        with patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            job = self.app.library_apply(body, self.session)
        return draft, review, body, job

    def discover(self):
        _, _, _, job = self.run_values(self.values())
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(job['skill_discovery'], job['id'])
        return self.app.skill_discovery(job['id']), job

    def install_values(self, discovery, selected=None):
        return self.values(action='install', source=discovery['source'], ref=discovery['ref'],
            discovery=discovery['id'], selected=selected or [row['id'] for row in discovery['rows'] if not row.get('error')])

    def test_settings_source_uses_the_confirmed_discovery_with_other_settings(self):
        from test_manager import ManagerTests, write_json
        fixture = ManagerTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        state = self.root / 'state/example'
        state.mkdir()
        write_json(state / 'config.json', fixture.config)
        (state / 'allowlist.txt').write_text('example.test:443\n')
        result, job = self.discover()
        candidate = next(row for row in result['rows'] if row['name'] == 'first')
        values = dict(source=str(self.source), discovery=job['id'], selected=[candidate['id']])
        sections = [{'section': 'skills-source', 'values': values},
                    {'section': 'resources', 'values': {'memory': '6g'}}]
        body = {'instance': self.app.instance(state), 'sections': sections}
        draft = self.app.save_draft('example', dict(body, id=secrets.token_hex(16), revision=0))
        self.assertEqual(self.app.draft(draft['id'])['sections'], sections)
        review = self.app.preview('example', body, self.session)
        plan = self.app.store.get('reviews', review['id'])['plan']
        self.assertEqual(plan['changes']['memory'], '6g')
        self.assertEqual(plan['skill_import']['rows'], [candidate])
        cleared = self.app.preview('example', {**body, 'sections': [
            {'section': 'skills-source', 'values': {'source': '', 'ref': ''}}, sections[1]]}, self.session)
        cleared_plan = self.app.store.get('reviews', cleared['id'])['plan']
        self.assertEqual(cleared_plan['changes']['memory'], '6g')
        self.assertFalse(cleared_plan.get('skill_import'))
        self.assertFalse(skill_library.entries())
        for invalid in (dict(source='different'), dict(selected=['a' * 24]),
                        dict(selected=[]), dict(discovery=secrets.token_hex(16))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.app.preview('example', {**body, 'sections': [
                    {'section': 'skills-source', 'values': {**values, **invalid}}]}, self.session)
        with self.assertRaises(ValueError):
            self.app.save_draft('example', dict(body, id=secrets.token_hex(16), revision=0,
                sections=[{'section': 'skills-source', 'values': {'source': 'https://name:secret@example.org/repo'}}]))

    def test_discover_select_install_update_remove_keep_exact_sources_snapshots_and_drafts(self):
        discovery, found = self.discover()
        self.assertEqual(len(discovery['rows']), 3)
        self.assertNotIn('path', discovery['rows'][0])
        self.assertEqual(skill_library.entries(), {})
        _, review, body, installed = self.run_values(self.install_values(discovery))
        self.assertEqual(installed['status'], 'succeeded', installed)
        self.assertEqual(len(review['rows']), 2)
        original = skill_library.entries()
        selected = skill_library.snapshot(list(original), self.root / 'sandbox')
        (self.source / 'first' / 'SKILL.md').write_text('---\nname: first\ndescription: Updated first skill.\n---\n')
        newer, _ = self.discover()
        first = next(row for row in newer['rows'] if row['name'] == 'first')
        _, review, _, updated = self.run_values(self.install_values(newer, [first['id']]))
        self.assertEqual(updated['status'], 'succeeded', updated)
        self.assertEqual(review['before'][first['id']]['digest'], original[first['id']]['digest'])
        second_id = next(key for key, row in original.items() if row['name'] == 'second')
        self.assertEqual(skill_library.entries()[second_id], original[second_id])
        _, _, _, removed = self.run_values(self.values(action='remove', source='', entry=first['id'], name='first'))
        self.assertEqual(removed['status'], 'succeeded', removed)
        self.assertNotIn(first['id'], skill_library.entries())
        for row in selected:
            self.assertEqual(sandbox.tree_digest(Path(row['path'])), row['digest'])
        self.assertEqual(len(self.app.skill_library()['drafts']), 5)
        self.assertEqual(self.app.library()['drafts'], [])
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed a consumed skill install')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], installed['id'])
        self.assertTrue(self.source.is_dir())
        self.assertEqual(self.app.skill_discovery(found['id']), discovery)

    def test_current_native_selection_receives_layout_revision_and_detects_chmod_update(self):
        discovery, _ = self.discover()
        _, _, _, installed = self.run_values(self.install_values(discovery))
        self.assertEqual(installed['status'], 'succeeded')
        entries = skill_library.entries()
        key = next(key for key, row in entries.items() if row['name'] == 'first')
        before = entries[key]
        saved = skill_library.snapshot([key], self.root / 'old-sandbox')
        old_expected = {key: skill_library.selection_revision(before)}
        (self.source / 'first' / 'run.sh').chmod(0o755)
        current, _ = self.discover()
        first = next(row for row in current['rows'] if row['id'] == key)
        self.assertEqual(first['digest'], before['digest'])
        self.assertNotEqual(first['context_digest'], before['context_digest'])
        _, review, _, job = self.run_values(self.install_values(current, [key]))
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertNotEqual(review['before'][key]['context_digest'], first['context_digest'])
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            skill_library.snapshot([key], self.root / 'stale', expected=old_expected)
        newer = skill_library.snapshot([key], self.root / 'new-sandbox')
        self.assertNotEqual(sandbox.package_image_revision(saved[0]), sandbox.package_image_revision(newer[0]))
        self.assertFalse((Path(saved[0]['path']) / 'run.sh').stat().st_mode & 0o111)
        self.assertTrue((Path(newer[0]['path']) / 'run.sh').stat().st_mode & 0o111)
        descriptor = browser_features.skills({'extra_skills': saved, 'profile': {'name': 'base'}})
        self.assertIn('library:' + key, [value for _, value in descriptor['fields'][-1]['choices']])
        chosen = browser_features.prepare_skills({'extra_skills': [], 'profile': {'name': 'base'}},
            {'settings_revision': browser_features.skills({'extra_skills': [], 'profile': {'name': 'base'}})['settings_revision'], 'selected': ['library:' + key]})
        self.assertEqual(chosen['changes']['expected_library_skills'], {key: skill_library.selection_revision(skill_library.entries()[key])})
        frozen_inputs._validate_skill({key: value for key, value in newer[0].items() if key in frozen_inputs.SKILL_FIELDS})

    def test_local_edits_and_source_alias_retarget_refuse_import_before_library_changes(self):
        discovery, _ = self.discover()
        _, _, body = self.review(self.install_values(discovery))
        (self.source / 'first' / 'run.sh').chmod(0o755)
        with patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            failed = self.app.library_apply(body, self.session)
        self.assertEqual(failed['status'], 'failed', failed)
        self.assertIn('changed after review', failed['error'])
        self.assertEqual(skill_library.entries(), {})
        alias = self.root / 'source-alias'
        alias.symlink_to(self.source, target_is_directory=True)
        _, _, _, job = self.run_values(self.values(source=str(alias)))
        discovered = self.app.skill_discovery(job['id'])
        other = self.root / 'other'
        shutil.copytree(self.source, other)
        alias.unlink()
        alias.symlink_to(other, target_is_directory=True)
        _, _, _, failed = self.run_values(self.install_values(discovered))
        self.assertEqual(failed['status'], 'failed', failed)
        self.assertIn('directory targets', failed['error'])
        self.assertEqual(skill_library.entries(), {})

    def test_unrelated_symlink_stays_unfollowed_during_reviewed_local_copy(self):
        (self.source / 'unrelated').symlink_to('/etc')
        discovery, _ = self.discover()
        _, _, _, job = self.run_values(self.install_values(discovery))
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual({row['name'] for row in skill_library.entries().values()}, {'first', 'second'})

    def test_selected_entry_cas_and_registry_alias_retarget_preserve_unrelated_entries(self):
        discovery, _ = self.discover()
        values = self.install_values(discovery)
        self.run_values(values)
        _, _, body = self.review(values)
        entries = skill_library.entries()
        row = next(iter(entries.values()))
        skill_library.remove(row['id'])
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            self.app.library_apply(body, self.session)
        first = self.root / 'registry'
        second = self.root / 'second-registry'
        second.mkdir()
        alias = self.root / 'registry-alias'
        alias.symlink_to(first, target_is_directory=True)
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(alias)):
            _, _, body = self.review(values)
            original = skill_library.import_reviewed
            def retarget(*args, **kwargs):
                alias.unlink()
                alias.symlink_to(second, target_is_directory=True)
                return original(*args, **kwargs)
            with patch.object(skill_library, 'import_reviewed', side_effect=retarget), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
                job = self.app.library_apply(body, self.session)
            self.assertEqual(job['status'], 'failed', job)
            self.assertIn('Library directory changed', job['error'])
        self.assertFalse((second / 'skills.json').exists())
        self.assertEqual(skill_library.entries(), {key: value for key, value in entries.items() if key != row['id']})

    def test_postcommit_skill_write_failure_is_uncertain_and_never_replayed(self):
        discovery, _ = self.discover()
        _, _, body = self.review(self.install_values(discovery))
        original = registry._sync_directory
        base = registry.root().resolve()
        def fail_after(path):
            if Path(path) == base and (base / 'skills.json').exists():
                raise OSError('Synthetic directory sync failure after skills publication')
            return original(path)
        with patch.object(registry, '_sync_directory', side_effect=fail_after), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            job = self.app.library_apply(body, self.session)
        self.assertEqual(job['status'], 'uncertain', job)
        self.assertEqual(len(skill_library.entries()), 2)
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed a committed skill update')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], job['id'])

    def test_discovery_lost_receipt_reply_retains_results_link_without_rediscovery(self):
        _, _, body = self.review(self.values())
        original = self.app.store.__class__.put
        fired = []
        def lost(store, kind, key, value):
            original(store, kind, key, value)
            if kind == 'skill-discoveries':
                fired.append(True)
                raise OSError('Synthetic lost discovery receipt reply')
        with patch.object(self.app.store.__class__, 'put', side_effect=lost, autospec=True), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            job = self.app.library_apply(body, self.session)
        self.assertTrue(fired)
        self.assertEqual(job['status'], 'uncertain', job)
        self.assertEqual(len(self.app.skill_discovery(job['skill_discovery'])['rows']), 3)
        with patch.object(browser_features, 'discover_skills', side_effect=AssertionError('Repeated an uncertain discovery')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], job['id'])

    def test_private_source_incomplete_drafts_forged_selection_and_foreign_receipt(self):
        draft = self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': self.values(source='https://')})
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values']['source'], 'https://')
        for change in ({'action': []}, {'source': True}, {'selected': None}, {'selected': ['not-an-entry']}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': {**self.values(), **change}})
        for source in ('https://user:password@example.test/repo', 'https://example.test/repo?token=secret'):
            with self.assertRaisesRegex(ValueError, 'credentials'):
                self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': self.values(source=source)})
        discovery, job = self.discover()
        invalid = next(row for row in discovery['rows'] if row.get('error'))
        with self.assertRaisesRegex(ValueError, 'valid skill'):
            self.review(self.install_values(discovery, [invalid['id']]))
        altered = copy.deepcopy(discovery)
        altered['root'] = 'f' * 32
        self.app.store.put('skill-discoveries', job['id'], altered)
        with self.assertRaisesRegex(ValueError, 'exact Factory job'):
            self.app.skill_discovery(job['id'])

    def test_invalid_discoveries_keep_healthy_results_jobs_and_original_records(self):
        healthy, healthy_job = self.discover()
        damaged, damaged_job = self.discover()
        variants = [dict(damaged, root='f' * 32), {'id': damaged['id']},
                    dict(damaged, created=None), dict(damaged, rows=[{}])]
        path = self.app.store.path / 'skill-discoveries' / (damaged['id'] + '.json')
        for value in variants + [None]:
            with self.subTest(value=value):
                if value is None:
                    path.write_text('{incomplete json')
                else:
                    self.app.store.put('skill-discoveries', damaged['id'], value)
                retained = path.read_bytes()
                metadata = self.app.skill_library()
                self.assertEqual([row['id'] for row in metadata['discoveries']], [healthy['id']])
                self.assertTrue(metadata['discovery_errors'])
                public = self.app.job(damaged_job['id'])
                self.assertEqual(public['status'], 'succeeded')
                self.assertNotIn('skill_discovery', public)
                self.assertIn('original record', public['skill_discovery_error'])
                self.assertEqual(self.app.job(healthy_job['id'])['skill_discovery'], healthy['id'])
                self.assertEqual(path.read_bytes(), retained)
        self.assertEqual(self.app.skill_discovery(healthy['id']), healthy)

    def test_duplicate_names_remove_exact_id_and_hide_legacy_private_sources(self):
        first, _ = self.discover()
        self.run_values(self.install_values(first, [first['rows'][0]['id']]))
        other = self.root / 'other-source'
        shutil.copytree(self.source, other)
        _, _, _, job = self.run_values(self.values(source=str(other)))
        second = self.app.skill_discovery(job['id'])
        selected = next(row for row in second['rows'] if row['name'] == first['rows'][0]['name'])
        self.run_values(self.install_values(second, [selected['id']]))
        before = skill_library.entries()
        self.assertEqual(len(before), 2)
        self.assertEqual(len({row['name'] for row in before.values()}), 1)
        key = first['rows'][0]['id']
        private = copy.deepcopy(before)
        private[key]['source'] = 'https://user:synthetic-private-token@example.test/repo'
        skill_library._write(registry.root(), private)
        self.assertNotIn('synthetic-private-token', json.dumps(self.app.skill_library()))
        _, review, _, removed = self.run_values(self.values(action='remove', source='', entry=key, name=before[key]['name']))
        self.assertNotIn('synthetic-private-token', json.dumps(review))
        self.assertEqual(removed['status'], 'succeeded', removed)
        self.assertEqual(skill_library.entries(), {selected['id']: before[selected['id']]})

    def test_missing_local_target_cannot_be_reclassified_as_git(self):
        discovery, _ = self.discover()
        other = self.root / 'other-source'
        shutil.copytree(self.source, other)
        shutil.rmtree(self.source)
        self.source.symlink_to(other, target_is_directory=True)
        with patch.object(skill_library, 'discover', side_effect=AssertionError('Fetched a changed local target')):
            with self.assertRaisesRegex(ValueError, 'directory targets'):
                skill_library.import_reviewed(str(self.source), '', [row for row in discovery['rows'] if not row.get('error')])
        self.assertEqual(skill_library.entries(), {})

    def test_snapshot_parent_symlink_preserves_external_data_on_install_and_remove(self):
        discovery, _ = self.discover()
        self.run_values(self.install_values(discovery))
        before = skill_library.entries()
        snapshots = registry.root() / 'skills'
        external = self.root / 'external-snapshots'
        snapshots.rename(external)
        snapshots.symlink_to(external, target_is_directory=True)
        protected = external / ('a' * 16)
        protected.mkdir()
        (protected / 'keep.txt').write_text('User data')
        with self.assertRaisesRegex(ValueError, 'regular directory'):
            skill_library.snapshot(list(before), self.root / 'must-not-copy')
        self.assertFalse((self.root / 'must-not-copy').exists())
        for action in ('install', 'remove'):
            with self.subTest(action=action):
                values = self.install_values(discovery) if action == 'install' else self.values(
                    action='remove', source='', entry=next(iter(before)), name=next(iter(before.values()))['name'])
                _, _, _, job = self.run_values(values)
                self.assertEqual(job['status'], 'failed', job)
                self.assertIn('regular directory', job['error'])
                self.assertEqual(skill_library.entries(), before)
                self.assertEqual((protected / 'keep.txt').read_text(), 'User data')
        snapshots.unlink()
        external.rename(snapshots)
        self.assertEqual(self.run_values(self.install_values(discovery))[-1]['status'], 'succeeded')

    def test_discovery_pins_local_alias_before_review_and_during_copy(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.source, target_is_directory=True)
        other = self.root / 'other'
        shutil.copytree(self.source, other)
        values = self.values(source=str(alias))
        _, _, body = self.review(values)
        alias.unlink()
        alias.symlink_to(other, target_is_directory=True)
        with patch.object(browser_features, 'discover_skills', side_effect=AssertionError('Fetched a changed review')):
            with self.assertRaisesRegex(ValueError, 'changed after review'):
                self.app.library_apply(body, self.session)
        alias.unlink()
        alias.symlink_to(self.source, target_is_directory=True)
        _, _, body = self.review(values)
        discover = skill_library.discover
        def replace(*args, **kwargs):
            self.assertEqual(kwargs['expected_source'], str(self.source))
            alias.unlink()
            alias.symlink_to(other, target_is_directory=True)
            return discover(*args, **kwargs)
        with patch.object(skill_library, 'discover', side_effect=replace), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            job = self.app.library_apply(body, self.session)
        self.assertEqual(job['status'], 'failed', job)
        self.assertIn('directory targets', job['error'])
        self.assertEqual(self.app.store.list('skill-discoveries'), [])

    def test_local_git_alias_and_actual_export_commit_are_checked(self):
        def git(*args):
            return subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
                '-c', 'user.name=Factory Fixture', '-c', 'user.email=fixture@example.test',
                '-C', str(self.source), *args], check=True, capture_output=True, text=True).stdout.strip()
        git('init', '-q', '-b', 'main')
        git('add', '.')
        git('commit', '-qm', 'Synthetic skill source')
        alias = self.root / 'git-alias'
        alias.symlink_to(self.source, target_is_directory=True)
        _, _, _, job = self.run_values(self.values(source=str(alias), ref='main'))
        discovery = self.app.skill_discovery(job['id'])
        rows = [row for row in discovery['rows'] if not row.get('error')]
        other = self.root / 'other-git'
        shutil.copytree(self.source, other)
        alias.unlink()
        alias.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'directory targets'):
            skill_library.import_reviewed(str(alias), 'main', rows)
        alias.unlink()
        alias.symlink_to(self.source, target_is_directory=True)
        original = registry.export
        def wrong_commit(*args, **kwargs):
            original(*args, **kwargs)
            return 'b' * 40
        with patch.object(registry, 'export', side_effect=wrong_commit):
            with self.assertRaisesRegex(ValueError, 'changed after review'):
                skill_library.import_reviewed(str(alias), 'main', rows)
        self.assertEqual(skill_library.entries(), {})
        self.assertEqual(len(skill_library.import_reviewed(str(alias), 'main', rows)), 2)

    def test_review_displays_same_registry_snapshot_as_its_expected_versions(self):
        discovery, _ = self.discover()
        self.run_values(self.install_values(discovery))
        entries = skill_library.entries()
        draft = self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': self.install_values(discovery)})
        with patch.object(skill_library, 'entries', autospec=True, return_value=entries) as read:
            shown = manager_skills.preview(self.app, draft, self.session)
        self.assertEqual(read.call_count, 1)
        saved = self.app.store.get('reviews', shown['id'])
        for key, row in entries.items():
            self.assertEqual(saved['plan']['expected'][key], skill_library.record_revision(row))
            self.assertEqual(shown['before'][key]['digest'], row['digest'])
            self.assertEqual(shown['before'][key]['context_digest'], row['context_digest'])

    def test_unpublished_snapshot_sync_failure_is_retried_before_registration(self):
        rows = skill_library.discover(str(self.source), self.root / 'staging')
        rows = [row for row in rows if not row.get('error')]
        original = registry._sync_directory
        directory = registry.root() / 'skills'
        synced = []
        def fail_once(path):
            if Path(path) == directory and not synced:
                synced.append(path)
                raise OSError('Synthetic snapshot persistence failure')
            return original(path)
        with patch.object(registry, '_sync_directory', side_effect=fail_once):
            with self.assertRaisesRegex(OSError, 'snapshot persistence'):
                skill_library.install(rows)
        self.assertEqual(skill_library.entries(), {})
        self.assertTrue(synced)
        skill_library.install(rows)
        self.assertEqual(len(skill_library.entries()), 2)

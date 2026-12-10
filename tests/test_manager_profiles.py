"""Editable profiles in the browser manager's durable, combined settings review."""
from pathlib import Path
import secrets
import shutil
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import manager_jobs, operations, profile_edit, sandbox, settings_batch, settings_jobs, settings_plan
from ai_sandbox_factory.sandbox_options import write_json
from test_manager import ManagerFixture


class ManagerProfiles(ManagerFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        external = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='manager-profile-')))
        workspace = external / 'project'
        workspace.mkdir()
        self.destination = external / 'editable copy'
        self.config.update(workspace=str(workspace), profile=sandbox.snapshot_profile(
            sandbox.load_profile(str(sandbox.ROOT / 'profiles/base')), self.state))
        write_json(self.state / 'config.json', self.config)
        self.instance = self.generation()
        self.enterContext(patch.object(operations.Service, 'preview_settings', autospec=True,
            side_effect=lambda service, name, changes: {'notes': [], 'runtime_effect': 'replace' if changes else 'none',
                                               'revision': settings_plan.revision(self.state)}))
        self.reader = self.enterContext(patch.object(self.app.service, 'review_profile', autospec=True,
            side_effect=lambda name: profile_edit.review(self.app.service.config(name), self.state)))

    def fields(self, action, **values):
        return {'section': 'profile', 'values': {'operation': action, **values}}

    def preview(self, sections):
        return self.app.preview('example', {'instance': self.instance, 'sections': sections}, 'paired')

    def apply(self, review):
        return self.app.apply('example', {'instance': self.instance, 'review': review['id'],
                                          'invocation': secrets.token_hex(16)}, 'paired')

    def attach(self):
        shutil.copytree(self.config['profile']['path'], self.destination)
        self.config['editable_profile'] = {'path': str(self.destination)}
        write_json(self.state / 'config.json', self.config)

    def test_combined_fork_review_rechecks_destination_before_admission_and_preserves_draft(self):
        form = self.fields('profile-fork', destination=str(self.destination))
        sections = [form, {'section': 'resources', 'values': {'memory': '8g'}}]
        draft = self.app.save_draft('example', self.body(sections))
        review = self.preview(sections)
        native = self.app.store.get('reviews', review['id'])['plan']
        self.assertEqual(native['profile']['destination'], str(self.destination))
        self.assertEqual(native['changes']['memory'], '8g')
        self.assertEqual(native['profile']['operation'], 'profile-fork')
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertFalse(self.destination.exists())
        self.destination.mkdir()
        sentinel = self.destination / 'my file'
        sentinel.write_text('Retain this.')
        with patch.object(settings_jobs, 'start_job', autospec=True) as start, self.assertRaisesRegex(ValueError, 'not an empty folder'):
            self.apply(review)
        start.assert_not_called()
        self.assertEqual(sentinel.read_text(), 'Retain this.')
        self.assertEqual(self.app.draft(draft['id'])['sections'], sections)
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_noop_review_and_real_frozen_change_with_peer_then_stale_edit(self):
        self.attach()
        sections = [self.fields('profile-apply')]
        empty = self.preview(sections)
        self.assertFalse(empty['can_apply'])
        self.assertEqual(empty['runtime_effect'], 'none')
        with self.assertRaisesRegex(ValueError, 'no other changes'):
            self.apply(empty)
        peer = {'section': 'resources', 'values': {'memory': '8g'}}
        self.assertTrue(self.preview([*sections, peer]).get('can_apply', True))
        source = self.destination / 'profile.md'
        source.write_text('Changed instructions.\n')
        unchanged_config = (self.state / 'config.json').read_bytes()
        sections.append(peer)
        draft = self.app.save_draft('example', self.body(sections))
        reviewed = self.preview(sections)
        group = next(row for row in reviewed['review_groups'] if row['id'] == 'profile')
        self.assertIn('Changed: profile.md', group['changes'][0]['after'])
        self.assertIn('+Changed instructions.', group['file_diff'])
        plan = self.app.store.get('reviews', reviewed['id'])['plan']
        self.assertEqual(plan['section_steps'], {'profile': ['configuration'], 'resources': ['configuration']})
        self.assertNotIn('Changed instructions.', str(manager_jobs.executable(plan)))
        source.write_text('Newer unreviewed work.\n')
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            self.apply(reviewed)
        self.assertEqual(self.app.store.list('jobs'), [])
        self.assertEqual(self.app.draft(draft['id'])['sections'], sections)
        self.assertEqual(source.read_text(), 'Newer unreviewed work.\n')
        self.assertEqual((self.state / 'config.json').read_bytes(), unchanged_config)

    def test_failed_fork_job_preserves_the_copy_and_a_later_user_edit_for_retry(self):
        forms = [self.fields('profile-fork', destination=str(self.destination))]
        draft = self.app.save_draft('example', self.body(forms))
        review = self.preview(forms)
        submission = {'instance': self.instance, 'review': review['id'], 'invocation': secrets.token_hex(16)}
        previous = (self.state / 'config.json').read_bytes()
        with patch.object(settings_jobs, 'start_job', autospec=True) as launch:
            self.app.apply('example', submission, 'paired')
            request = {**launch.call_args.args[1], 'manager_job': review['id']}
            with settings_jobs.claim_slot(self.state) as slot, patch.object(
                    settings_batch, '_replace_configuration', autospec=True, side_effect=ValueError('Synthetic build failure')), \
                    self.assertRaisesRegex(ValueError, 'Synthetic build failure'):
                settings_batch.execute(self.state, request, request['revision'], review['id'], slot, manager_job=review['id'])
            receipt = self.app.apply('example', submission, 'paired')
            self.assertEqual(launch.call_count, 1)
        self.assertEqual(receipt['status'], 'failed')
        self.assertEqual(receipt['steps'][0]['status'], 'failed')
        self.assertEqual((self.state / 'config.json').read_bytes(), previous)
        self.assertEqual(self.app.draft(draft['id'])['sections'], forms)
        source = self.destination / 'profile.md'
        source.write_text('User work after the failed build.\n')
        retry = self.preview(forms)
        self.assertNotEqual(review['id'], retry['id'])
        _, pending, path = profile_edit.prepare_fork(self.config, self.state, str(self.destination))
        self.assertTrue(pending.exists())
        self.assertEqual((path / 'profile.md').read_text(), 'User work after the failed build.\n')

    def test_fork_resolves_an_initial_alias_and_refuses_a_redirected_canonical_destination(self):
        parent = self.destination.parent
        alias = parent / 'alias'
        alias.symlink_to(parent, target_is_directory=True)
        forms = [self.fields('profile-fork', destination=str(alias / self.destination.name))]
        draft = self.app.save_draft('example', self.body(forms))
        review = self.preview(forms)
        plan = self.app.store.get('reviews', review['id'])['plan']
        self.assertEqual(plan['profile']['destination'], str(self.destination))
        redirected = parent / 'different destination'
        redirected.mkdir()
        self.destination.symlink_to(redirected, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'destination changed after review'):
            self.apply(review)
        with self.assertRaisesRegex(ValueError, 'destination changed after review'):
            settings_batch.apply_configuration(self.config, self.state, plan)
        self.assertEqual(list(redirected.iterdir()), [])
        self.assertFalse((self.state / 'editable-profile-pending.json').exists())
        self.assertEqual(self.app.draft(draft['id'])['sections'], forms)
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_interrupted_replacement_prevents_recovery_and_review_with_draft_retained(self):
        self.attach()
        forms = [self.fields('profile-apply')]
        draft = self.app.save_draft('example', self.body(forms))
        journal = self.state / 'profile-preparation'
        journal.mkdir()
        with self.assertRaisesRegex(ValueError, 'interrupted profile replacement'):
            self.preview(forms)
        self.reader.assert_not_called()
        self.assertTrue(journal.is_dir())
        self.assertEqual(self.app.draft(draft['id'])['sections'], forms)
        self.assertEqual(self.app.store.list('reviews'), [])

    def test_build_permission_changes_on_a_file_or_profile_root_require_replacement(self):
        self.attach()
        for member, summary in (('profile.md', 'File permissions changed: profile.md'),
                                ('.', 'Directory permissions changed: .')):
            with self.subTest(member=member):
                path = self.destination / member
                original = path.stat().st_mode
                try:
                    path.chmod(original ^ 0o1000)
                    form = self.fields('profile-apply')
                    review = self.preview([form])
                    self.assertEqual(review['runtime_effect'], 'replace')
                    self.assertTrue(review.get('can_apply', True))
                    self.assertIn(summary, review['review_groups'][0]['changes'][0]['after'])
                    combined = self.preview([form, {'section': 'resources', 'values': {'memory': '8g'}}])
                    plan = self.app.store.get('reviews', combined['id'])['plan']
                    self.assertEqual(plan['profile']['runtime_effect'], 'replace')
                    self.assertEqual(plan['section_steps']['profile'], ['configuration'])
                finally:
                    path.chmod(original)

    def test_fork_and_apply_check_the_effective_additional_folders_before_admission(self):
        self.destination.mkdir()
        separate = self.destination.parent / 'project data'
        separate.mkdir()
        def grants(path):
            return {'section': 'directory', 'values': {'extra_folders': [
                {'source': str(path), 'name': 'data', 'read_only': True}]}}
        for action in ('profile-fork', 'profile-apply'):
            with self.subTest(action=action):
                if action == 'profile-apply':
                    self.destination.rmdir()
                    self.attach()
                fields = {'destination': str(self.destination)} if action == 'profile-fork' else {}
                form = self.fields(action, **fields)
                forms = [grants(self.destination), form]
                draft = self.app.save_draft('example', self.body(forms))
                with self.assertRaisesRegex(ValueError, 'overlaps an additional project folder'):
                    self.preview(forms)
                self.assertEqual(self.app.draft(draft['id'])['sections'], forms)
                allowed = self.preview([form, grants(separate)])
                self.assertEqual(self.app.store.get('reviews', allowed['id'])['plan']['changes']['extra_folders'],
                                 grants(separate)['values']['extra_folders'])
        self.assertFalse(self.app.store.list('jobs'))

    def test_draft_and_preview_accept_only_current_profile_action_and_fields(self):
        fork = self.fields('profile-fork', destination=str(self.destination))
        for values in (self.fields('profile-apply'), self.fields('profile-fork'),
                       {**fork, 'values': {**fork['values'], 'profile_revision': 'injected'}},
                       self.fields('profile-fork', destination=False)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.app.save_draft('example', self.body([values]))
        self.attach()
        with self.assertRaises(ValueError):
            self.preview([fork])
        self.assertFalse(self.app.store.list('reviews'))

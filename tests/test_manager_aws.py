"""AWS Library drafts, native save CAS and independently owned target updates."""
import os
import secrets
import unittest
from unittest.mock import patch

import test_manager as fixture
from ai_sandbox_factory import aws_profiles, manager_aws, manager_jobs, manager_library, manager_lifecycle, manager_store, operations, registry, sandbox, settings_plan
from ai_sandbox_factory.sandbox_options import write_json


class AWSLibrary(fixture.ManagerFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.root / 'registry')))
        self.grant = dict(profile='work', role='arn:aws:iam::123456789012:role/Test', region='eu-west-1',
                          grants=[{'Action': ['ec2:DescribeRegions', 'ec2:DescribeInstances'], 'Resource': ['*']}])
        self.original = aws_profiles.save('Research', self.grant)
        self.installation = self.enterContext(patch.object(sandbox, 'aws_installation', autospec=True, return_value=('ready', {})))
        self.session = 'synthetic AWS Library browser'
        for name in ('alpha', 'beta', 'gamma'):
            state = self.root / name
            write_json(state / 'config.json', {**self.config, 'name': name, 'aws_access': self.original})
            (state / 'allowlist.txt').write_text('example.test:443\n')

    def draft(self, values):
        return self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': values})

    def review(self, values):
        draft = self.draft(values)
        review = self.app.library_review({'draft': draft['id'], 'revision': draft['revision']}, self.session)
        return draft, review, {'review': review['id'], 'invocation': secrets.token_hex(16), 'confirmation': ''}

    def inline(self, store, job, fd):
        manager_library.execute(store.root, job['id'], os.dup(fd))

    def apply(self, body):
        with patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            return self.app.library_apply(body, self.session)

    def rollout(self, names=('alpha', 'beta')):
        changed = aws_profiles.save('Updated research', {**self.grant, 'region': 'eu-west-2'}, original=self.original)
        values = manager_aws.values_for(changed['profile_id'], changed)
        draft, review, body = self.review({**values, 'action': 'apply', 'targets': list(names)})
        return changed, draft, review, body

    def write_update(self, owner, name, changes, log, update=None, *, revision=None):
        state = self.root / name
        settings_plan.check(state, revision)
        self.assertEqual(changes['expected_aws_installation'], 'ready')
        current = owner.config(name)
        self.assertEqual(changes['expected_aws_access'], current['aws_access'])
        write_json(state / 'config.json', {**current, 'aws_access': changes['aws_access']})

    def test_save_duplicate_and_edit_use_native_library_and_keep_assignments_and_drafts(self):
        values = manager_aws.values_for(self.original['profile_id'], self.original)
        values = {**values, 'key': '', 'baseline': '', 'name': 'Research copy'}
        draft, review, body = self.review(values)
        result = self.apply(body)
        self.assertEqual(result['status'], 'succeeded', result)
        entries = aws_profiles.entries()
        self.assertEqual(len(entries), 2)
        copy_profile = next(value for value in entries.values() if value['profile_name'] == 'Research copy')
        self.assertNotEqual(copy_profile['profile_id'], self.original['profile_id'])
        self.assertEqual(self.app.service.config('alpha')['aws_access'], self.original)
        self.assertEqual(self.app.draft(draft['id']), draft)
        self.assertEqual(self.app.library()['drafts'], [])
        self.assertEqual(self.app.aws_library()['drafts'][0]['id'], draft['id'])
        edited = {**manager_aws.values_for(copy_profile['profile_id'], copy_profile), 'region': 'eu-west-3'}
        _, _, body = self.review(edited)
        self.assertEqual(self.apply(body)['status'], 'succeeded')
        self.assertEqual(aws_profiles.entries()[copy_profile['profile_id']]['region'], 'eu-west-3')
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed an admitted AWS save')):
            self.assertEqual(self.app.library_apply(body, self.session)['status'], 'succeeded')
        self.assertEqual(self.app.service.config('alpha')['aws_access'], self.original)
        self.assertEqual((registry.root() / aws_profiles.LIBRARY_FILE).stat().st_mode & 0o777, 0o600)

    def test_stale_edit_open_baseline_and_unknown_credentials_preserve_work(self):
        values = manager_aws.values_for(self.original['profile_id'], self.original)
        draft = self.draft({**values, 'name': 'My retained edit'})
        aws_profiles.save('Concurrent edit', self.grant, original=self.original)
        with self.assertRaisesRegex(ValueError, 'changed after you opened'):
            self.app.library_review({'draft': draft['id'], 'revision': draft['revision']}, self.session)
        self.assertEqual(self.app.draft(draft['id']), draft)
        with self.assertRaisesRegex(ValueError, 'Credentials are not accepted'):
            self.draft({**values, 'aws_secret_access_key': 'SYNTHETIC_PRIVATE_KEY'})
        self.assertNotIn('SYNTHETIC_PRIVATE_KEY', ''.join(path.read_text() for path in self.app.store.path.rglob('*.json')))

    def test_changed_registry_target_and_original_after_review_refuse_save(self):
        values = manager_aws.values_for(self.original['profile_id'], self.original)
        _, _, body = self.review({**values, 'name': 'Reviewed edit'})
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.root / 'other-library')):
            with self.assertRaisesRegex(ValueError, 'registry|Library review'):
                self.app.library_apply(body, self.session)
            self.assertFalse((registry.root() / aws_profiles.LIBRARY_FILE).exists())
        aws_profiles.save('Concurrent edit', self.grant, original=self.original)
        with self.assertRaisesRegex(ValueError, 'changed after you opened'):
            self.app.library_apply(body, self.session)

    def test_native_save_expected_root_and_post_publication_uncertainty(self):
        other = self.root / 'other'
        with self.assertRaisesRegex(ValueError, 'directory changed'):
            aws_profiles.save('Wrong root', self.grant, expected_root=str(other))
        self.assertFalse(other.exists())
        actual = registry._sync_directory
        def sync(directory):
            current = aws_profiles.entries(directory)
            if current.get(self.original['profile_id'], {}).get('profile_name') == 'Committed edit':
                raise OSError('Synthetic directory sync failure')
            return actual(directory)
        with patch.object(registry, '_sync_directory', side_effect=sync):
            with self.assertRaises(registry.RegistryUncertain):
                aws_profiles.save('Committed edit', self.grant, original=self.original)
        self.assertEqual(aws_profiles.entries()[self.original['profile_id']]['profile_name'], 'Committed edit')

    def test_selected_rollout_uses_frozen_native_changes_revision_and_keeps_unselected(self):
        changed, draft, review, body = self.rollout()
        with patch.object(operations.Service, 'update_settings', autospec=True, side_effect=self.write_update) as update:
            result = self.apply(body)
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(update.call_count, 2)
        self.assertEqual([step['status'] for step in result['steps']], ['completed'] * 3)
        for name in ('alpha', 'beta'):
            self.assertEqual(self.app.service.config(name)['aws_access'], changed)
        self.assertEqual(self.app.service.config('gamma')['aws_access'], self.original)
        self.assertEqual(aws_profiles.pending(self.root, changed), {'gamma': self.original})
        self.assertEqual(self.app.draft(draft['id']), draft)
        self.assertNotIn('changes', review['targets'][0])
        plan = self.app.store.get('reviews', review['id'])['plan']
        self.assertEqual(plan['targets'][0]['changes']['expected_aws_access'], self.original)

    def test_recreated_or_changed_target_fails_before_call_and_other_target_proceeds(self):
        changed, _, review, body = self.rollout()
        with patch.object(manager_lifecycle, 'launch'):
            admitted = self.app.library_apply(body, self.session)
        manager_store.atomic_json(self.root / 'alpha/.manager-instance', secrets.token_hex(16))
        with patch.object(operations.Service, 'update_settings', autospec=True, side_effect=self.write_update) as update:
            with manager_lifecycle.claim(self.app.store, admitted['id']) as fd:
                manager_library.execute(self.app.store.root, admitted['id'], os.dup(fd))
        result = self.app.job(admitted['id'])
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual([step['status'] for step in result['steps']], ['failed', 'failed', 'completed'])
        self.assertEqual(update.call_count, 1)
        self.assertEqual(update.call_args.args[1], 'beta')
        self.assertEqual(self.app.service.config('alpha')['aws_access'], self.original)
        self.assertEqual(self.app.service.config('beta')['aws_access'], changed)

    def test_uncertain_update_preserves_completed_and_unstarted_targets_and_cannot_replay(self):
        changed, _, _, body = self.rollout(('alpha', 'beta', 'gamma'))
        def update(owner, name, changes, log, update=None, *, revision=None):
            self.write_update(owner, name, changes, log, update, revision=revision)
            if name == 'beta':
                saved = self.app.store.get('jobs', body['review'])
                self.assertEqual([step['status'] for step in saved['steps']], ['running', 'completed', 'running', 'pending'])
                raise RuntimeError('Synthetic lost CLI result after write; Authorization: Bearer SYNTHETIC_PRIVATE_ERROR_KEY')
        with patch.object(operations.Service, 'update_settings', autospec=True, side_effect=update) as called:
            result = self.apply(body)
        self.assertEqual(result['status'], 'uncertain', result)
        self.assertEqual([step['status'] for step in result['steps']], ['uncertain', 'completed', 'uncertain', 'pending'])
        self.assertEqual(called.call_count, 2)
        self.assertNotIn('SYNTHETIC_PRIVATE_ERROR_KEY', str(result))
        self.assertNotIn('SYNTHETIC_PRIVATE_ERROR_KEY', str(self.app.store.get('jobs', result['id'])))
        self.assertEqual(self.app.service.config('gamma')['aws_access'], self.original)
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed uncertain AWS update')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], result['id'])

    def test_library_rollout_cannot_authorize_container_or_gateway_replacement(self):
        changed = aws_profiles.save('Updated research', {**self.grant, 'region': 'eu-west-2'}, original=self.original)
        values = {**manager_aws.values_for(changed['profile_id'], changed), 'action': 'apply', 'targets': ['alpha']}
        for effect in ('gateway', 'restart', 'replace', 'prepare'):
            with self.subTest(effect=effect):
                self.installation.return_value = (effect, {})
                with self.assertRaisesRegex(ValueError, 'changed while AWS|separate AWS setup'):
                    self.review(values)

    def test_recovery_uses_latest_persisted_steps_instead_of_a_stale_reader_snapshot(self):
        _, _, _, body = self.rollout(('alpha', 'beta', 'gamma'))
        with patch.object(manager_lifecycle, 'launch'):
            admitted = self.app.library_apply(body, self.session)
        steps = [{'id': 'library', 'label': 'AWS rollout', 'status': 'running'},
                 {'id': 'aws-alpha', 'label': 'alpha', 'status': 'running'},
                 {'id': 'aws-beta', 'label': 'beta', 'status': 'pending'},
                 {'id': 'aws-gamma', 'label': 'gamma', 'status': 'pending'}]
        manager_jobs.publish(self.app.store, admitted['id'], {'status': 'running', 'steps': steps})
        stale = self.app.store.get('jobs', admitted['id'])
        steps[1]['status'], steps[2]['status'] = 'completed', 'running'
        manager_jobs.publish(self.app.store, admitted['id'], {'status': 'running', 'steps': steps})
        result = manager_library.observe(self.app.store, stale)
        self.assertEqual(result['status'], 'uncertain')
        self.assertEqual([step['status'] for step in result['steps']], ['uncertain', 'completed', 'uncertain', 'pending'])
        self.assertEqual(manager_library.observe(self.app.store, admitted)['steps'], result['steps'])

    def test_changed_settings_revision_before_execution_preserves_that_target(self):
        changed, _, _, body = self.rollout()
        with patch.object(manager_lifecycle, 'launch'):
            admitted = self.app.library_apply(body, self.session)
        (self.root / 'alpha/allowlist.txt').write_text('changed.example.test:443\n')
        with patch.object(operations.Service, 'update_settings', autospec=True, side_effect=self.write_update) as update:
            with manager_lifecycle.claim(self.app.store, admitted['id']) as fd:
                manager_library.execute(self.app.store.root, admitted['id'], os.dup(fd))
        result = self.app.job(admitted['id'])
        self.assertEqual([step['status'] for step in result['steps']], ['failed', 'failed', 'completed'])
        self.assertEqual(update.call_count, 1)
        self.assertEqual(update.call_args.args[1], 'beta')
        self.assertEqual(self.app.service.config('alpha')['aws_access'], self.original)
        self.assertEqual(self.app.service.config('beta')['aws_access'], changed)

    def test_unreadable_sibling_assignments_keep_profiles_drafts_and_healthy_rollout(self):
        changed, draft, _, body = self.rollout()
        write_json(self.root / 'broken/config.json', ['not a sandbox object'])
        write_json(self.root / 'bad-grant/config.json', {'name': 'bad-grant', 'aws_access': ['invalid']})
        data = self.app.aws_library()
        self.assertEqual(len(data['profiles']), 1)
        self.assertEqual({warning['name'] for warning in data['assignment_errors']}, {'broken', 'bad-grant'})
        self.assertEqual(data['drafts'][0]['id'], draft['id'])
        self.assertEqual(set(data['profiles'][0]['pending']), {'alpha', 'beta', 'gamma'})
        with patch.object(operations.Service, 'update_settings', autospec=True, side_effect=self.write_update):
            self.assertEqual(self.apply(body)['status'], 'succeeded')
        self.assertEqual(self.app.service.config('beta')['aws_access'], changed)

    def test_new_profile_lost_native_save_reply_is_uncertain_and_cannot_replay(self):
        values = {**manager_aws.values_for(self.original['profile_id'], self.original), 'key': '', 'baseline': '', 'name': 'New saved profile'}
        _, _, body = self.review(values)
        native_save = aws_profiles.save
        def lost(*args, **kwargs):
            native_save(*args, **kwargs)
            raise RuntimeError('Synthetic lost result after native publication')
        with patch.object(aws_profiles, 'save', side_effect=lost):
            result = self.apply(body)
        self.assertEqual(result['status'], 'uncertain')
        self.assertEqual(len(aws_profiles.entries()), 2)
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed native AWS save')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], result['id'])

    def test_changed_installation_fails_before_handoff_and_healthy_target_proceeds(self):
        changed, _, _, body = self.rollout()
        self.installation.side_effect = lambda config, state, value: ('restart', {}) if config['name'] == 'alpha' else ('ready', {})
        with patch.object(operations.Service, 'update_settings', autospec=True, side_effect=self.write_update) as update:
            result = self.apply(body)
        self.assertEqual([step['status'] for step in result['steps']], ['failed', 'failed', 'completed'])
        self.assertEqual(update.call_count, 1)
        self.assertEqual(self.app.service.config('alpha')['aws_access'], self.original)
        self.assertEqual(self.app.service.config('beta')['aws_access'], changed)

    def test_terminal_write_failure_recovers_latest_completed_targets_without_replay(self):
        _, _, _, body = self.rollout(('alpha', 'beta', 'gamma'))
        with patch.object(manager_lifecycle, 'launch'):
            admitted = self.app.library_apply(body, self.session)
        def update(owner, name, changes, log, update=None, *, revision=None):
            self.write_update(owner, name, changes, log, update, revision=revision)
            if name == 'beta':
                raise RuntimeError('Synthetic lost native result')
        publish = manager_jobs.publish
        failed = []
        def save(store, key, value, **kwargs):
            if value['status'] == 'uncertain' and not failed:
                failed.append(True)
                raise OSError('Synthetic terminal receipt failure')
            return publish(store, key, value, **kwargs)
        with patch.object(operations.Service, 'update_settings', autospec=True, side_effect=update), patch.object(manager_jobs, 'publish', side_effect=save):
            with manager_lifecycle.claim(self.app.store, admitted['id']) as fd:
                with self.assertRaisesRegex(OSError, 'terminal receipt'):
                    manager_library.execute(self.app.store.root, admitted['id'], os.dup(fd))
        result = manager_library.observe(self.app.store, admitted)
        self.assertEqual([step['status'] for step in result['steps']], ['uncertain', 'completed', 'uncertain', 'pending'])
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed after receipt repair')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], result['id'])

    def test_name_created_after_review_is_refused_before_admission(self):
        values = {**manager_aws.values_for(self.original['profile_id'], self.original), 'key': '', 'baseline': '', 'name': '  New profile  '}
        _, review, body = self.review(values)
        self.assertEqual(review['values']['name'], 'New profile')
        aws_profiles.save('New profile', self.grant)
        with patch.object(manager_lifecycle, 'launch') as launch:
            with self.assertRaisesRegex(ValueError, 'now uses the reviewed name'):
                self.app.library_apply(body, self.session)
            launch.assert_not_called()
        self.assertEqual(self.app.store.list('jobs'), [])

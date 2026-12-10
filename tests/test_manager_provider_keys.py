"""Provider-key reviews exercise the native assignment and workstation owners."""
import json
import os
import secrets
import shutil
import unittest
from unittest.mock import patch

from ai_sandbox_factory import inference, manager_connections, manager_jobs, manager_lifecycle, manager_provider_keys, operations, provider_credentials, sandbox
from ai_sandbox_factory.sandbox_options import write_json
from test_manager import ManagerFixture
from test_saved_provider_keys import Vault


class ProviderKeys(ManagerFixture, unittest.TestCase):
    def setUp(self):
        ManagerFixture.setUp(self)
        self.config.update(local_model_ports='18080', model_providers=[{'name': 'fixture-plugin', 'manifest': {'inference': {
            'origin': 'https://models.example.invalid', 'basePath': '/v1', 'auth': {'type': 'bearer'},
            'operations': [{'method': 'GET', 'path': '/v1/models'}, {'method': 'POST', 'path': '/v1/chat/completions'}]}}}])
        package = self.state / 'model-providers' / 'fixture-plugin'
        package.mkdir(parents=True)
        row = self.config['model_providers'][0]
        write_json(package / 'provider.json', row['manifest'])
        row.update(path=str(package), digest=sandbox.tree_digest(package), settings={})
        write_json(self.state / 'config.json', self.config)
        self.vault = Vault()
        self.index = self.root / 'workstation-keys.json'
        self.enterContext(patch.object(provider_credentials, 'index_path', return_value=self.index))
        self.enterContext(patch.object(provider_credentials, 'os_store', return_value=self.vault))
        self.runtime = {}
        self.requests = []
        def companion(config, state, request):
            self.requests.append(request)
            if request.get('status'):
                return {'configured': list(self.runtime), 'assignments': {name: item['assignment'] for name, item in self.runtime.items() if item.get('assignment')}}
            provider = request['id']
            if request.get('remove'):
                self.runtime.pop(provider, None)
                return {'ok': True}
            if request.get('check'):
                return {'status': 'rejected' if request['credentials']['key'] == 'synthetic-rejected' else 'accepted'}
            self.runtime[provider] = {'key': request['credentials']['key'], 'assignment': request.get('assignment')}
            return {'ok': True}
        self.enterContext(patch.object(inference, 'credentials', autospec=True, side_effect=companion))
        self.enterContext(patch.object(operations.Service, 'provider_key_status', autospec=True,
            side_effect=lambda service, name, *, local=False: companion(service.config(name), self.state, {'status': True})))
        self.refresh = self.enterContext(patch.object(operations.Service, 'provider', autospec=True))
        self.generation = self.app.provider_key_metadata('example')['instance']
        self.local_binding = provider_credentials.scope('local', inference.local_route(18080))

    def reviewed(self, action='assign', *, form=None, key='synthetic-local-key'):
        values = {'provider': 'local-18080', 'refresh': 'yes', **(form or {})}
        draft = self.app.provider_key_draft('example', {'id': secrets.token_hex(16), 'instance': self.generation,
            'revision': 0, 'values': values})
        review = self.app.provider_key_review('example', {'instance': self.generation, 'draft': draft['id'],
            'revision': 1, 'action': action, 'credentials': {'key': key}}, 'session')
        return draft, review

    def apply(self, review, *, key='', confirmation=''):
        body = {'review': review['id'], 'instance': review['instance'], 'invocation': secrets.token_hex(16),
                'confirmation': confirmation, 'credentials': {'key': key}}
        def launch(store, job, fd, *, private_input):
            try:
                manager_connections.execute(store.root, job['id'], os.dup(fd), json.loads(private_input))
            except ValueError:
                pass
        with patch.object(manager_lifecycle, 'launch', side_effect=launch):
            result = self.app.provider_key_apply('example', body, 'session')
        return body, result

    def test_metadata_and_scoped_choices_are_offline_and_exclude_hosted_providers(self):
        self.config['hosted_connections'] = {'openrouter': {}}
        write_json(self.state / 'config.json', self.config)
        local = provider_credentials.save(self.local_binding, 'Local', 'synthetic-local-key')
        unrelated = provider_credentials.save({**self.local_binding, 'endpoint': 'http://local-model.internal:18081/v1'}, 'Other port', 'synthetic-other-key')
        with patch.object(operations.Service, 'provider_key_status', side_effect=AssertionError('Metadata started a runtime probe')):
            data = self.app.provider_key_metadata('example')
            choices = self.app.provider_key_choices('example', {'instance': self.generation, 'values': {'provider': 'local-18080'}})
        self.assertEqual([row['id'] for row in data['providers']], ['local-18080', 'fixture-plugin'])
        self.assertEqual(choices['keys'], [{'ref': local, 'label': 'Local'}])
        self.assertEqual({row['ref'] for row in data['workstation_keys']}, {local, unrelated})
        self.assertNotIn('synthetic-local-key', json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'not a configured local server'):
            self.app.provider_key_choices('example', {'instance': self.generation, 'values': {'provider': 'openrouter'}})

    def test_native_local_assignment_remembers_key_and_retries_without_another_write(self):
        draft, review = self.reviewed(form={'label': 'Local work'})
        self.assertEqual(self.app.connection_metadata('example')['drafts'], [])
        self.assertEqual(self.app.settings('example')['drafts'], [])
        body, result = self.apply(review, key='synthetic-local-key')
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(self.runtime['local-18080']['key'], 'synthetic-local-key')
        self.assertEqual(self.runtime['local-18080']['assignment']['label'], 'Local work')
        self.assertEqual(self.refresh.call_args.args[1:4], ('example', 'local', 'refresh'))
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values']['label'], 'Local work')
        count = len(self.requests)
        shutil.rmtree(self.state)
        self.assertEqual(self.app.provider_key_apply('example', {key: value for key, value in body.items() if key != 'credentials'}, 'new session')['id'], result['id'])
        self.assertEqual(len(self.requests), count)
        persistent = json.dumps([self.app.store.list(kind) for kind in ('drafts', 'reviews', 'jobs')])
        self.assertNotIn('synthetic-local-key', persistent)

    def test_native_plugin_saved_key_assignment_and_disconnect_preserve_workstation_copy(self):
        binding = manager_provider_keys.providers(self.config)['fixture-plugin']['binding']
        ref = provider_credentials.save(binding, 'Plugin key', 'synthetic-plugin-key')
        _, review = self.reviewed(form={'provider': 'fixture-plugin', 'ref': ref, 'refresh': 'no'}, key='')
        _, result = self.apply(review)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.refresh.assert_not_called()
        self.assertEqual(self.runtime['fixture-plugin']['assignment']['ref'], ref)
        _, review = self.reviewed('disconnect', form={'provider': 'fixture-plugin'}, key='')
        _, result = self.apply(review, confirmation='fixture-plugin')
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertNotIn('fixture-plugin', self.runtime)
        self.assertEqual(provider_credentials.read(ref, binding), 'synthetic-plugin-key')

    def test_save_only_uses_real_workstation_owner_without_runtime_or_assignment(self):
        with patch.object(operations.Service, 'provider_key_status', side_effect=AssertionError('Save-only started a runtime probe')):
            draft, review = self.reviewed('remember', form={'label': 'Workstation only'})
            _, result = self.apply(review, key='synthetic-local-key')
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(self.runtime, {})
        self.assertEqual(self.requests, [])
        rows = provider_credentials.entries(self.local_binding)
        self.assertEqual([row['label'] for row in rows.values()], ['Workstation only'])
        self.assertEqual(provider_credentials.read(next(iter(rows)), self.local_binding), 'synthetic-local-key')
        self.assertNotIn('synthetic-local-key', self.app.draft(draft['id'])['sections'][0]['values'].values())

    def test_forget_unconfigured_provider_has_exact_confirmation_and_preserves_draft_and_assignment(self):
        binding = {**self.local_binding, 'provider': 'unconfigured-plugin', 'endpoint': 'https://old.example.invalid/v1'}
        ref = provider_credentials.save(binding, 'Old work key', 'synthetic-old-key')
        peer = provider_credentials.save(self.local_binding, 'Old work key', 'synthetic-other-scope-key')
        self.runtime['fixture-plugin'] = {'key': 'synthetic-old-key', 'assignment': {'ref': ref, 'label': 'Old work key'}}
        draft, _ = self.reviewed('remember', form={'label': 'Unsaved form'})
        with patch.object(operations.Service, 'provider_key_status', side_effect=AssertionError('Forget started a runtime probe')):
            review = self.app.provider_key_forget_review('example', {'instance': self.generation, 'ref': ref}, 'session')
            self.assertEqual(review['confirmation'], 'Old work key')
            self.assertEqual(review['provider'], 'unconfigured-plugin')
            self.assertEqual(review['routing']['endpoint'], binding['endpoint'])
            with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'saved-key name exactly'):
                self.apply(review, confirmation=ref)
            body, result = self.apply(review, confirmation='Old work key')
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertNotIn(ref, provider_credentials.entries())
        self.assertEqual(provider_credentials.read(peer, self.local_binding), 'synthetic-other-scope-key')
        self.assertEqual(self.runtime['fixture-plugin']['key'], 'synthetic-old-key')
        self.assertEqual(self.app.draft(draft['id']), draft)
        self.assertEqual(self.app.provider_key_apply('example', body, 'session')['id'], result['id'])

    def test_hosted_and_managed_review_families_cannot_be_substituted(self):
        _, review = self.reviewed()
        request = {'review': review['id'], 'instance': self.generation, 'invocation': secrets.token_hex(16), 'credentials': {'key': 'synthetic-local-key'}}
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'different model-connection controls'):
            self.app.connection_apply('example', request, 'session')
        with self.assertRaisesRegex(ValueError, 'not a configured local server'):
            self.reviewed(form={'provider': 'openrouter'})
        with self.assertRaisesRegex(ValueError, 'Choose Assign'):
            self.reviewed('save')
        self.assertEqual(self.runtime, {})
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_route_assignment_and_saved_metadata_drift_are_refused_before_admission(self):
        _, review = self.reviewed()
        self.runtime['local-18080'] = {'key': 'synthetic-newer-key', 'assignment': None}
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'assigned key changed'):
            self.apply(review, key='synthetic-local-key')
        self.runtime.clear()
        _, review = self.reviewed()
        self.config['local_model_ports'] = '18081'
        write_json(self.state / 'config.json', self.config)
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'changed after review'):
            self.apply(review, key='synthetic-local-key')
        ref = provider_credentials.save(self.local_binding, 'Before', 'synthetic-old-key')
        review = self.app.provider_key_forget_review('example', {'instance': self.generation, 'ref': ref}, 'session')
        rows = provider_credentials.entries()
        rows[ref]['label'] = 'After'
        write_json(self.index, rows)
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'metadata changed'):
            self.apply(review, confirmation='Before')
        self.assertEqual(provider_credentials.entries()[ref]['label'], 'After')
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_replacement_collision_and_partial_keyring_failure_are_never_replayed(self):
        original = provider_credentials.save(self.local_binding, 'Original', 'synthetic-old-key')
        _, review = self.reviewed('remember', form={'label': 'New key', 'replace': original})
        other = provider_credentials.save(self.local_binding, 'New key', 'synthetic-local-key')
        body, result = self.apply(review, key='synthetic-local-key')
        self.assertEqual(result['status'], 'uncertain')
        self.assertIn('already uses this name', result['error'])
        self.assertEqual(set(provider_credentials.entries()), {original, other})
        self.assertEqual(self.app.provider_key_apply('example', body, 'session')['status'], 'uncertain')
        _, review = self.reviewed('remember', form={'label': 'Replacement', 'replace': original})
        with patch.object(self.vault, 'delete_password', side_effect=OSError('synthetic keyring deletion failure')):
            body, result = self.apply(review, key='synthetic-local-key')
        self.assertEqual(result['status'], 'uncertain')
        self.assertIn('replacement was saved', result['error'])
        self.assertNotIn(original, provider_credentials.entries())
        self.assertIn(original, self.vault.items)
        before = dict(self.vault.items)
        self.assertEqual(self.app.provider_key_apply('example', body, 'session')['status'], 'uncertain')
        self.assertEqual(self.vault.items, before)

    def test_unreadable_index_allows_ephemeral_assignment_and_exposes_cause(self):
        self.index.write_text('{ broken synthetic index')
        data = self.app.provider_key_metadata('example')
        self.assertIn('Could not read saved model credentials', data['workstation_error'])
        _, review = self.reviewed(form={'refresh': 'no'})
        _, result = self.apply(review, key='synthetic-local-key')
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(self.runtime['local-18080']['key'], 'synthetic-local-key')
        self.assertEqual(self.index.read_text(), '{ broken synthetic index')

    def test_reviewer_dependency_and_secret_draft_fields_are_rejected(self):
        self.config['options'] = {'approval_model': 'fixture-plugin/model'}
        write_json(self.state / 'config.json', self.config)
        self.runtime['fixture-plugin'] = {'key': 'synthetic-plugin-key', 'assignment': None}
        with self.assertRaisesRegex(ValueError, 'Approvals use this provider'):
            self.reviewed('disconnect', form={'provider': 'fixture-plugin'}, key='')
        with self.assertRaisesRegex(ValueError, 'separate password field'):
            self.app.provider_key_draft('example', {'id': secrets.token_hex(16), 'instance': self.generation,
                'revision': 0, 'values': {'provider': 'local-18080', 'key': 'synthetic-secret'}})
        self.assertEqual(self.runtime['fixture-plugin']['key'], 'synthetic-plugin-key')

    def test_replacement_without_name_cannot_mutate_assignment_or_workstation_key(self):
        ref = provider_credentials.save(self.local_binding, 'Original', 'synthetic-old-key')
        self.runtime['local-18080'] = {'key': 'synthetic-old-key', 'assignment': {'ref': ref, 'label': 'Original'}}
        for label in ('', '   '):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, 'requires a nonblank name'):
                self.reviewed(form={'replace': ref, 'label': label})
        self.assertEqual(provider_credentials.read(ref, self.local_binding), 'synthetic-old-key')
        self.assertEqual(self.runtime['local-18080']['key'], 'synthetic-old-key')
        self.assertEqual(self.requests, [])

    def test_forget_projects_only_named_key_metadata_from_index(self):
        ref = provider_credentials.save(self.local_binding, 'Original', 'synthetic-old-key')
        rows = provider_credentials.entries()
        rows[ref]['private_annotation'] = 'synthetic-private-index-value'
        write_json(self.index, rows)
        review = self.app.provider_key_forget_review('example', {'instance': self.generation, 'ref': ref}, 'session')
        self.assertNotIn('synthetic-private-index-value', json.dumps(review))
        self.assertNotIn('synthetic-private-index-value', json.dumps(self.app.store.list('reviews')))
        _, result = self.apply(review, confirmation='Original')
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertNotIn(ref, provider_credentials.entries())

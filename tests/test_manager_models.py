"""Model reviews preserve choices and bind exact existing selection owners."""
import json
import os
from pathlib import Path
import secrets
import shutil
import threading
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

from ai_sandbox_factory import hosted_models, host_platform, manager_jobs, manager_lifecycle, manager_models, model_providers, operation_locks, operations, sandbox
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class Models(unittest.TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)
        self.config.update(local_model_ports='18080', hosted_connections={'openrouter': {'key': 'synthetic-secret', 'endpoint': 'https://private.invalid'}},
                           model_providers=[])
        write_json(self.state / 'config.json', self.config)
        self.model = {'id': 'synthetic-model', 'provider': 'synthetic-provider', 'name': 'Synthetic model', 'input': ['text', 'image'], 'reasoning': True}
        self.current = {'provider': 'previous-provider', 'model': 'previous-model'}
        self.calls = []
        self.generation = self.app.model_metadata('example')['instance']
        self.values = {'source': 'local', 'provider': self.model['provider'], 'model': self.model['id'], 'deployment': '', 'profile_id': ''}
        self.current_read = self.enterContext(patch.object(operations.Service, 'current_model', autospec=True, side_effect=lambda service, name: dict(self.current)))
        self.catalogue_leaf = self.enterContext(patch.object(operations.Service, 'local_models', autospec=True, return_value={'models': [self.model]}))
        def select(service, name, provider, model, *, expected_selection=None):
            self.assertEqual(expected_selection, self.current)
            self.calls.append((name, provider, model))
            self.current = {'provider': provider, 'model': model}
            if self.fail_after_write:
                raise ValueError('synthetic post-write activity failure')
            return dict(self.current)
        self.fail_after_write = False
        self.enterContext(patch.object(operations.Service, 'local_select', autospec=True, side_effect=select))

    def reviewed(self, values=None, action='select'):
        draft = self.app.model_draft('example', {'id': secrets.token_hex(16), 'instance': self.generation,
            'revision': 0, 'values': self.values if values is None else values})
        review = self.app.model_review('example', {'instance': self.generation, 'draft': draft['id'], 'revision': 1, 'action': action}, 'session')
        body = {'review': review['id'], 'invocation': secrets.token_hex(16), 'instance': self.generation}
        return draft, review, body

    def execute(self, body):
        def launch(store, job, fd):
            try:
                manager_models.execute(store.root, job['id'], os.dup(fd))
            except (ValueError, OSError):
                pass
        with patch.object(manager_lifecycle, 'launch', side_effect=launch):
            return self.app.model_apply('example', body, 'session')

    def test_metadata_projects_connections_without_keys_or_incidental_runtime_calls(self):
        with patch.object(operations.Service, 'hosted_request', side_effect=AssertionError('metadata started a runtime request')):
            result = self.app.model_metadata('example')
        self.assertEqual([source['id'] for source in result['sources']], ['local', 'hosted:openrouter'])
        self.assertNotIn('synthetic-secret', json.dumps(result))
        self.assertNotIn('private.invalid', json.dumps(result))

    def adapter(self):
        self.config['model_providers'] = [{'name': 'custom', 'manifest': {'name': 'Custom adapter'}, 'settings': {}, 'digest': 'synthetic-digest'}]
        write_json(self.state / 'config.json', self.config)
        return {'source': 'plugin:custom', 'provider': '', 'model': '', 'deployment': '', 'profile_id': ''}

    def test_custom_adapter_reaches_native_owner_once_and_retains_draft(self):
        values = self.adapter()
        values.update(provider='retained-provider', model='retained-model', deployment='retained-deployment', profile_id='retained-profile')
        self.assertEqual(self.app.model_metadata('example')['sources'][-1]['kind'], 'adapter')
        draft, review, body = self.reviewed(values, 'configure')
        self.assertNotIn('No inference request', str(review['notes']))
        def engine(args, **kwargs):
            self.assertTrue(operation_locks.in_use('example'))
            self.assertEqual(args[1:3], ['exec', '-i'])
            self.assertEqual(json.loads(kwargs['input']), {'id': 'custom', 'action': 'refresh'})
            self.current = {'provider': 'custom-provider', 'model': 'custom-model'}
            return subprocess.CompletedProcess(args, 0, '{"state":"ready","message":"Custom models configured"}', '')
        with patch.object(sandbox, 'run', side_effect=engine) as run:
            result = self.execute(body)
            self.assertEqual(result['status'], 'succeeded', result.get('error'))
            self.assertEqual(self.app.model_apply('example', body, 'session')['id'], result['id'])
            run.assert_called_once()
        self.assertEqual(self.current['model'], 'custom-model')
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], values)

    def test_custom_adapter_does_not_fall_through_to_catalogue_or_model_selection(self):
        values = self.adapter()
        with patch.object(operations.Service, 'approval_models', side_effect=AssertionError('adapter read approval catalogue')):
            with self.assertRaisesRegex(ValueError, 'manages its own'):
                self.app.model_catalogue('example', {'instance': self.generation, 'source': values['source']})
            for action in ('select', 'approval', 'refresh', 'test'):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, 'supports Configure'):
                    self.reviewed(values, action)
        with self.assertRaisesRegex(ValueError, 'only an enabled custom adapter'):
            self.reviewed(self.values, 'configure')
        self.config['model_providers'].append({'name': 'managed', 'manifest': {'inference': {
            'origin': 'https://models.example.test', 'auth': {'type': 'bearer'}}}})
        write_json(self.state / 'config.json', self.config)
        with patch.object(model_providers, 'configure', side_effect=AssertionError('ran unselected adapter')):
            for provider in ('local', 'missing', 'managed'):
                with self.subTest(provider=provider), self.assertRaisesRegex(ValueError, 'not an enabled custom adapter'):
                    self.app.service.configure_adapter('example', provider, lambda line: None)

    def test_custom_adapter_non_ready_and_bad_replies_preserve_diagnostics_without_replay(self):
        values = self.adapter()
        replies = [(json.dumps({'state': state, 'message': 'Synthetic adapter detail'}), state)
                   for state in ('offline', 'needs-auth', 'error')]
        replies += [('[]', 'unsupported adapter result'), ('{"state":"surprise","message":"bad state"}', 'unsupported adapter result')]
        for reply, diagnostic in replies:
            with self.subTest(reply=reply):
                _, _, body = self.reviewed(values, 'configure')
                with patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 0, reply, '')) as run:
                    result = self.execute(body)
                    self.assertEqual(result['status'], 'uncertain', result)
                    self.assertIn(diagnostic, result['error'])
                    self.assertEqual(self.app.model_apply('example', body, 'session')['id'], result['id'])
                    run.assert_called_once()

    def test_catalogue_requires_listed_source_and_drops_unadvertised_fields(self):
        with patch.object(self.catalogue_leaf, 'return_value', {'models': [{**self.model, 'credential': 'synthetic-secret'}]}), \
                patch.object(self.current_read, 'side_effect', AssertionError('catalogue read unrelated settings')):
            result = self.app.model_catalogue('example', {'instance': self.generation, 'source': 'local'})
        self.assertEqual(result['models'], [self.model])
        with self.assertRaisesRegex(ValueError, 'not configured'):
            self.app.model_catalogue('example', {'instance': self.generation, 'source': 'hosted:together'})

    def test_drafts_remain_separate_and_reject_credentials_and_inference_flags(self):
        draft, review, body = self.reviewed()
        self.assertEqual(self.app.settings('example')['drafts'], [])
        self.assertEqual(self.app.model_metadata('example')['drafts'][0]['id'], draft['id'])
        for extra in ({'test': 'true'}, {'api_key': 'synthetic-secret'}):
            with self.subTest(fields=list(extra)), self.assertRaisesRegex(ValueError, 'Credentials and inference-test'):
                self.app.model_draft('example', {'id': secrets.token_hex(16), 'instance': self.generation, 'revision': 0, 'values': {**self.values, **extra}})
        with self.assertRaisesRegex(ValueError, 'extra flags'):
            self.app.model_apply('example', {**body, 'test': True}, 'session')
        self.assertEqual(self.calls, [])

    def test_invalid_revision_and_corrupt_draft_shape_remain_actionable(self):
        draft, review, body = self.reviewed()
        request = {'instance': self.generation, 'draft': draft['id'], 'revision': True, 'action': 'select'}
        with self.assertRaisesRegex(ValueError, 'Review a saved model choice'):
            self.app.model_review('example', request, 'session')
        self.app.store.put('drafts', draft['id'], {**draft, 'sections': []})
        before = self.catalogue_leaf.call_count
        with self.assertRaisesRegex(ValueError, 'does not contain one model-choice form'):
            self.app.model_review('example', {**request, 'revision': 1}, 'session')
        self.assertEqual(self.catalogue_leaf.call_count, before)
        self.assertEqual(self.app.draft(draft['id'])['sections'], [])

    def test_draft_save_survives_in_flight_catalogue_ownership_and_recreation_is_safe(self):
        entered, release = threading.Event(), threading.Event()
        def catalogue():
            with operation_locks.sandbox('example', 'read a gated catalogue for'):
                entered.set()
                release.wait()
        with ThreadPoolExecutor(max_workers=1) as executor:
            owner = executor.submit(catalogue)
            try:
                self.assertTrue(entered.wait(5), 'catalogue did not acquire lifecycle ownership')
                draft = self.app.model_draft('example', {'id': secrets.token_hex(16), 'instance': self.generation,
                    'revision': 0, 'values': self.values})
                self.assertEqual(draft['revision'], 1)
            finally:
                release.set()
                owner.result(5)
        from ai_sandbox_factory.manager_store import atomic_json
        atomic_json(self.state / '.manager-instance', secrets.token_hex(16))
        with self.assertRaisesRegex(ValueError, 'recreated'):
            self.app.model_draft('example', {'id': draft['id'], 'instance': self.generation, 'revision': 1, 'values': {**self.values, 'model': 'retained edit'}})
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], self.values)

    def test_local_selection_reaches_exact_owner_and_retains_result_after_target_deletion(self):
        draft, review, body = self.reviewed()
        self.assertEqual(review['before'], 'previous-provider/previous-model')
        result = self.execute(body)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(self.calls, [('example', 'synthetic-provider', 'synthetic-model')])
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], self.values)
        shutil.rmtree(self.state)
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('replayed')):
            self.assertEqual(self.app.model_apply('example', body, 'new session')['status'], 'succeeded')

    def test_changed_model_metadata_configuration_and_session_refuse_old_review(self):
        draft, review, body = self.reviewed()
        with self.assertRaisesRegex(ValueError, 'another session'):
            self.app.model_apply('example', body, 'other')
        with patch.object(self.catalogue_leaf, 'return_value', {'models': [{**self.model, 'name': 'Changed capabilities'}]}), self.assertRaisesRegex(ValueError, 'metadata changed'):
            self.app.model_apply('example', body, 'session')
        write_json(self.state / 'config.json', {**self.config, 'local_model_ports': '18081'})
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            self.app.model_apply('example', body, 'session')
        self.assertEqual(self.calls, [])

    def test_retry_rejects_a_receipt_from_another_operation_or_root(self):
        draft, review, body = self.reviewed()
        result = self.execute(body)
        original = self.app.store.get('jobs', result['id'])
        for different in ({'kind': 'lifecycle'}, {'root': 'another-root'}):
            with self.subTest(different=different):
                self.app.store.put('jobs', result['id'], {**original, **different})
                with self.assertRaisesRegex(ValueError, 'another operation or Factory root'):
                    self.app.model_apply('example', body, 'new session')
        self.assertEqual(len(self.calls), 1)

    def test_partial_owner_failure_is_uncertain_and_never_replayed(self):
        draft, review, body = self.reviewed()
        self.fail_after_write = True
        result = self.execute(body)
        self.assertEqual(result['status'], 'uncertain')
        self.assertIn('post-write activity failure', result['error'])
        self.assertEqual(self.current['model'], 'synthetic-model')
        self.assertEqual(self.app.model_apply('example', body, 'session')['status'], 'uncertain')
        self.assertEqual(len(self.calls), 1)

    def test_explicit_pre_write_rejection_and_refresh_warning_are_known_failures(self):
        draft, review, body = self.reviewed()
        with patch.object(operations.Service, 'local_select', side_effect=hosted_models.ModelSelectionRejected('synthetic stale selection rejected before write')):
            result = self.execute(body)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.current['model'], 'previous-model')
        draft, review, body = self.reviewed(action='refresh')
        def catalogue(service, name, *, refresh=False):
            return {'models': [self.model], **({'warning': 'synthetic upstream catalogue HTTP503'} if refresh else {})}
        with patch.object(self.catalogue_leaf, 'side_effect', catalogue):
            result = self.execute(body)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('HTTP503', result['error'])
        self.assertEqual(self.calls, [])

    def test_terminal_receipt_failure_keeps_confirmed_selection_and_prevents_replay(self):
        draft, review, body = self.reviewed()
        record = manager_jobs.atomic_json
        def write(path, value):
            if value.get('status') == 'succeeded':
                raise OSError('synthetic terminal receipt storage failure')
            return record(path, value)
        with patch.object(manager_jobs, 'atomic_json', side_effect=write):
            result = self.execute(body)
        self.assertEqual(result['status'], 'uncertain')
        self.assertEqual(result['steps'][0]['status'], 'completed')
        self.assertIn('terminal receipt storage failure', result['error'])
        self.assertEqual(self.app.model_apply('example', body, 'new session')['status'], 'uncertain')
        self.assertEqual(len(self.calls), 1)

    def test_successful_selection_then_tagged_verification_failure_is_uncertain(self):
        draft, review, body = self.reviewed()
        with patch.object(self.current_read, 'side_effect', hosted_models.ModelSelectionRejected('synthetic saved settings unreadable during verification')):
            result = self.execute(body)
        self.assertEqual(result['status'], 'uncertain')
        self.assertIn('Verify saved model choice', result['error'])
        self.assertNotIn('No model selection was applied', result['error'])
        self.assertEqual(self.current['model'], 'synthetic-model')
        self.assertEqual(self.app.model_apply('example', body, 'new session')['status'], 'uncertain')
        self.assertEqual(len(self.calls), 1)

    def test_persistent_result_storage_failure_preserves_cause_and_prevents_replay(self):
        draft, review, body = self.reviewed()
        self.fail_after_write = True
        record = manager_jobs.atomic_json
        def write(path, value):
            if value.get('status') == 'uncertain':
                raise OSError('synthetic persistent receipt write failure')
            return record(path, value)
        def launch(store, job, fd):
            with self.assertRaisesRegex(ValueError, 'post-write activity failure.*terminal model-operation receipt also failed: synthetic persistent receipt write failure'):
                manager_models.execute(store.root, job['id'], os.dup(fd))
        with patch.object(manager_jobs, 'atomic_json', side_effect=write), patch.object(manager_lifecycle, 'launch', side_effect=launch):
            result = self.app.model_apply('example', body, 'session')
        self.assertEqual(result['status'], 'running')
        self.assertEqual(self.app.job(result['id'])['status'], 'uncertain')
        self.assertEqual(self.app.model_apply('example', body, 'new session')['status'], 'uncertain')
        self.assertEqual(self.app.draft(draft['id'])['revision'], 1)
        self.assertEqual(self.current['model'], 'synthetic-model')
        self.assertEqual(len(self.calls), 1)

    def test_native_agent_and_swapped_hosted_provider_do_not_reach_model_owners(self):
        with self.assertRaisesRegex(ValueError, 'provider cannot be replaced'):
            self.reviewed({**self.values, 'source': 'hosted:openrouter'})
        write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex'})
        with self.assertRaisesRegex(ValueError, 'applies to Pi'):
            self.app.model_metadata('example')
        self.assertEqual(self.calls, [])

    def test_refresh_preserves_selected_model_and_deployment_draft(self):
        draft, review, body = self.reviewed({**self.values, 'deployment': 'retained typed deployment'}, action='refresh')
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values']['deployment'], 'retained typed deployment')
        result = self.execute(body)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(self.current['model'], 'previous-model')
        self.assertEqual(self.calls, [])

    def test_approval_current_uses_existing_owner_and_forbids_invisible_extras(self):
        def select(service, name, model, log):
            config = service.config(name)
            config['options'] = {**config.get('options', {}), 'approval_model': model}
            write_json(self.state / 'config.json', config)
        values = {'source': 'approval', 'provider': '', 'model': 'current', 'deployment': '', 'profile_id': ''}
        with patch.object(operations.Service, 'save_approval_model', autospec=True, side_effect=select) as owner:
            draft, review, body = self.reviewed(values, action='approval')
            result = self.execute(body)
            self.assertEqual(result['status'], 'succeeded', result.get('error'))
            self.assertEqual(owner.call_args.args[1:3], ('example', 'current'))
        with self.assertRaisesRegex(ValueError, 'without a separate provider'):
            self.reviewed({**values, 'provider': 'hidden-provider'}, action='approval')

    def test_hosted_selection_forwards_only_provider_specific_fields_to_existing_owner(self):
        cases = [('azure', {'endpoint': 'https://fixture.services.ai.azure.com/openai/v1'}, 'fixture-deployment', ''),
                 ('amazon-bedrock', {'region': 'eu-west-1', 'method': 'bearer'}, '', 'fixture-profile')]
        for provider, connection, deployment, profile_id in cases:
            with self.subTest(provider=provider):
                self.config['hosted_connections'][provider] = connection
                write_json(self.state / 'config.json', self.config)
                model = {key: value for key, value in self.model.items() if key != 'provider'}
                def catalogue(service, name, action, **fields):
                    self.assertEqual((name, action, fields), ('example', 'catalogue', {'provider': provider}))
                    return {'models': [model]}
                def select(service, name, selected_provider, model, **fields):
                    self.assertEqual((name, selected_provider, model), ('example', provider, self.model['id']))
                    self.assertEqual(fields, {'deployment': deployment, 'profile_id': profile_id, 'expected_selection': self.current})
                    self.current = {'provider': provider, 'model': profile_id or model}
                    return dict(self.current)
                with patch.object(operations.Service, 'hosted_request', autospec=True, side_effect=catalogue), \
                        patch.object(operations.Service, 'hosted_select', autospec=True, side_effect=select):
                    typed = {'source': 'hosted:' + provider, 'provider': provider,
                        'model': self.model['id'], 'deployment': deployment or 'Retained Azure draft',
                        'profile_id': profile_id or 'Retained Bedrock draft'}
                    draft, review, body = self.reviewed(typed)
                    self.assertEqual((review['deployment'], review['profile_id']), (deployment, profile_id))
                    self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], typed)
                    result = self.execute(body)
                self.assertEqual(result['status'], 'succeeded', result.get('error'))
                self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], typed)

    def test_plugin_names_do_not_enable_hosted_routing_fields(self):
        route = {'origin': 'https://models.example.invalid', 'basePath': '/v1', 'auth': {'type': 'bearer'},
                 'operations': [{'method': 'GET', 'path': '/v1/models'}]}
        for provider in ('azure', 'amazon-bedrock'):
            with self.subTest(provider=provider):
                self.config['model_providers'] = [{'name': provider, 'manifest': {'inference': route}}]
                write_json(self.state / 'config.json', self.config)
                model = {**self.model, 'provider': provider}
                def plugin(service, name, action, *, provider, refresh=False, model=None, expected_selection=None):
                    if action == 'catalogue':
                        return {'models': [{**self.model, 'provider': provider}]}
                    self.assertEqual((name, action, model), ('example', 'select', self.model['id']))
                    self.current = {'provider': provider, 'model': model}
                    return dict(self.current)
                typed = {'source': 'plugin:' + provider, 'provider': provider, 'model': model['id'],
                         'deployment': 'Retained Azure draft', 'profile_id': 'Retained Bedrock draft'}
                with patch.object(operations.Service, 'plugin_model', autospec=True, side_effect=plugin):
                    draft, review, body = self.reviewed(typed)
                    self.assertEqual((review['deployment'], review['profile_id']), ('', ''))
                    result = self.execute(body)
                self.assertEqual(result['status'], 'succeeded', result.get('error'))
                self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], typed)

    def test_managed_plugin_uses_its_own_catalogue_and_selection(self):
        route = {'origin': 'https://models.example.invalid', 'basePath': '/v1', 'auth': {'type': 'bearer'},
                 'operations': [{'method': 'GET', 'path': '/v1/models'}]}
        self.config['model_providers'] = [{'name': 'fixture-plugin', 'manifest': {'name': 'Fixture plugin', 'inference': route}}]
        write_json(self.state / 'config.json', self.config)
        def plugin(service, name, action, *, provider, refresh=False, model=None, expected_selection=None):
            self.assertEqual((name, provider), ('example', 'fixture-plugin'))
            if action == 'catalogue':
                return {'models': [{key: value for key, value in self.model.items() if key != 'provider'}]}
            self.assertEqual((action, refresh, expected_selection), ('select', False, self.current))
            self.current = {'provider': provider, 'model': model}
            return dict(self.current)
        with patch.object(operations.Service, 'plugin_model', autospec=True, side_effect=plugin):
            draft, review, body = self.reviewed({**self.values, 'source': 'plugin:fixture-plugin', 'provider': 'fixture-plugin'})
            result = self.execute(body)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))

    def test_explicit_hosted_test_preserves_default_and_draft_and_never_replays(self):
        values = {**self.values, 'source': 'hosted:openrouter', 'provider': 'openrouter'}
        model = {**self.model, 'provider': 'openrouter'}
        with patch.object(operations.Service, 'hosted_request', autospec=True, return_value={'models': [model]}), \
                patch.object(operations.Service, 'hosted_test', autospec=True, return_value={'ok': True}) as owner, \
                patch.object(operations.Service, 'hosted_select', autospec=True, side_effect=AssertionError('A test cannot select a model')):
            draft, review, body = self.reviewed(values, action='test')
            owner.assert_not_called()
            self.assertEqual(review['action'], 'test')
            self.assertIn('provider may charge', ' '.join(review['notes']))
            self.assertIn('45-second', ' '.join(review['notes']))
            self.assertFalse(any('No inference request is sent' in note for note in review['notes']))
            result = self.execute(body)
            self.assertEqual(result['status'], 'succeeded', result.get('error'))
            owner.assert_called_once_with(unittest.mock.ANY, 'example', 'openrouter', model['id'], deployment='', profile_id='')
            self.assertEqual(self.current, {'provider': 'previous-provider', 'model': 'previous-model'})
            self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], values)
            shutil.rmtree(self.state)
            self.assertEqual(self.app.model_apply('example', body, 'repaired browser session')['id'], result['id'])
            self.assertEqual(owner.call_count, 1)

    def test_hosted_test_error_and_unconfirmed_reply_keep_uncertain_receipt(self):
        values = {**self.values, 'source': 'hosted:openrouter', 'provider': 'openrouter'}
        with patch.object(operations.Service, 'hosted_request', autospec=True, return_value={'models': [{**self.model, 'provider': 'openrouter'}]}), \
                patch.object(operations.Service, 'hosted_test', autospec=True) as owner:
            for failure in (ValueError('synthetic provider HTTP429 request-id=fixture-429 rate limit'), None):
                with self.subTest(failure=type(failure).__name__):
                    owner.side_effect = failure
                    owner.return_value = {'ok': False}
                    _, _, body = self.reviewed(values, action='test')
                    result = self.execute(body)
                    self.assertEqual(result['status'], 'uncertain')
                    self.assertIn('HTTP429' if failure else 'did not confirm', result['error'])
                    count = owner.call_count
                    self.assertEqual(self.app.model_apply('example', body, 'session')['status'], 'uncertain')
                    self.assertEqual(owner.call_count, count)
                    self.assertEqual(self.current['model'], 'previous-model')

    def test_test_action_rejects_local_and_approval_sources_and_stale_metadata(self):
        for values in (self.values, {**self.values, 'source': 'approval'}):
            with self.subTest(source=values['source']), self.assertRaisesRegex(ValueError, 'applies to a configured hosted connection'):
                self.reviewed(values, action='test')
        self.config['model_providers'] = [{'name': 'fixture-plugin', 'manifest': {'inference': {
            'origin': 'https://models.example.invalid', 'auth': {'type': 'bearer'},
            'operations': [{'method': 'GET', 'path': '/models'}]}}}]
        write_json(self.state / 'config.json', self.config)
        with self.assertRaisesRegex(ValueError, 'applies to a configured hosted connection'):
            self.reviewed({**self.values, 'source': 'plugin:fixture-plugin', 'provider': 'fixture-plugin'}, action='test')
        values = {**self.values, 'source': 'hosted:openrouter', 'provider': 'openrouter'}
        with patch.object(operations.Service, 'hosted_request', autospec=True, return_value={'models': [{**self.model, 'provider': 'openrouter'}]}) as catalogue, \
                patch.object(operations.Service, 'hosted_test', autospec=True) as owner:
            _, _, body = self.reviewed(values, action='test')
            catalogue.return_value = {'models': []}
            with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'no longer in this source'):
                self.app.model_apply('example', body, 'session')
            owner.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_hosted_test_uses_reviewed_azure_deployment_and_bedrock_profile(self):
        with patch.object(operations.Service, 'hosted_request', autospec=True) as catalogue, \
                patch.object(operations.Service, 'hosted_test', autospec=True, return_value={'ok': True}) as owner:
            for provider, connection, deployment, profile in (
                    ('azure', {'endpoint': 'https://fixture.openai.azure.com/openai/v1'}, 'fixture-deployment', ''),
                    ('amazon-bedrock', {'region': 'eu-west-1', 'method': 'bearer'}, '', 'fixture-profile')):
                with self.subTest(provider=provider):
                    self.config['hosted_connections'][provider] = connection
                    write_json(self.state / 'config.json', self.config)
                    catalogue.return_value = {'models': [{**self.model, 'provider': provider}]}
                    _, _, body = self.reviewed({**self.values, 'source': 'hosted:' + provider, 'provider': provider,
                        'deployment': deployment, 'profile_id': profile}, action='test')
                    result = self.execute(body)
                    self.assertEqual(result['status'], 'succeeded', result.get('error'))
                    self.assertEqual(owner.call_args.args[1:], ('example', provider, self.model['id']))
                    self.assertEqual(owner.call_args.kwargs, {'deployment': deployment, 'profile_id': profile})
                    self.assertEqual(self.current['model'], 'previous-model')

    def test_non_current_reviewer_selection_reaches_saved_configuration(self):
        def save(service, name, model, log):
            config = service.config(name)
            config['options'] = {**config.get('options', {}), 'approval_model': model}
            write_json(self.state / 'config.json', config)
        with patch.object(operations.Service, 'approval_models', autospec=True, return_value=[self.model]), \
                patch.object(operations.Service, 'save_approval_model', autospec=True, side_effect=save):
            draft, review, body = self.reviewed({**self.values, 'source': 'approval'}, action='approval')
            result = self.execute(body)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(self.app.service.config('example')['options']['approval_model'], 'synthetic-provider/synthetic-model')

    def detached_model(self, kill_supervisor):
        draft, review, body = self.reviewed()
        os.mkfifo(self.root / 'engine-release.fifo')
        helper = Path(__file__).with_name('manager_lifecycle_process.py').resolve()
        original, popen = host_platform.python_command, subprocess.Popen
        processes = []
        def command(module, *args):
            return [sys.executable, str(helper), 'models', *args] if module == 'ai_sandbox_factory.manager_models' else original(module, *args)
        def start(*args, **kwargs):
            result = popen(*args, **kwargs)
            processes.append(result)
            return result
        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while not predicate():
                if time.monotonic() >= deadline:
                    log = self.app.store.path / 'jobs' / f'{review["id"]}.log'
                    self.fail(message + ': ' + log.read_text(errors='replace'))
                time.sleep(.02)
        try:
            with patch.object(host_platform, 'python_command', side_effect=command), \
                    patch.object(manager_lifecycle.subprocess, 'Popen', side_effect=start):
                job = self.app.model_apply('example', body, 'session')
            wait_for(lambda: (self.root / 'engine-entered').exists(), 'Model engine RPC never reached its owned gate')
            self.assertTrue(operation_locks.in_use('example'))
            self.assertEqual(self.app.job(job['id'])['status'], 'running')
            if kill_supervisor:
                processes[0].kill()
                processes[0].wait(20)
                self.assertTrue(operation_locks.in_use('example'))
                self.assertEqual(self.app.job(job['id'])['status'], 'running')
            with (self.root / 'engine-release.fifo').open('wb', buffering=0) as gate:
                gate.write(b'1')
            expected = 'uncertain' if kill_supervisor else 'succeeded'
            wait_for(lambda: self.app.job(job['id'])['status'] == expected, 'Model worker result did not settle after engine completion')
            self.assertTrue((self.root / 'native-model-write').exists())
            self.assertEqual(self.app.model_apply('example', body, 'new session')['status'], expected)
            self.assertEqual(self.app.draft(draft['id'])['revision'], 1)
        finally:
            fd = os.open(self.root / 'engine-release.fifo', os.O_RDWR | os.O_NONBLOCK)
            try:
                os.write(fd, b'1')
            finally:
                os.close(fd)
            for process in processes:
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    self.assertTrue(host_platform.stop_process_group(process), 'Owned fixture process group did not stop')
                    process.wait(timeout=20)

    def test_real_detached_model_worker_finishes_through_owned_engine_rpc(self):
        self.detached_model(False)

    def test_model_supervisor_death_keeps_engine_ownership_then_uncertainty(self):
        self.detached_model(True)

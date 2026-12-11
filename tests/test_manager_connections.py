"""Connection forms project routing metadata and keep credentials out of drafts."""
import json
import fcntl
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from ai_sandbox_factory import host_platform, hosted_models, manager_connections, manager_lifecycle, operation_locks, operations, provider_credentials
from ai_sandbox_factory.sandbox_options import write_json
from test_manager import ManagerFixture


class Connections(ManagerFixture, unittest.TestCase):
    def setUp(self):
        ManagerFixture.setUp(self)
        self.actual_companion_probe = manager_connections.companion_running
        self.companion = self.enterContext(patch.object(manager_connections, 'companion_running', return_value=False))

    def reviewed(self, action='save', private=None, values=None):
        draft = manager_connections.save_draft(self.app, 'example', {'id': secrets.token_hex(16),
            'instance': self.generation(), 'revision': 0, 'values': {'provider': 'openrouter'} if values is None else values})
        review = manager_connections.preview(self.app, 'example', {'instance': draft['instance'], 'draft': draft['id'],
            'revision': draft['revision'], 'action': action, 'credentials': private or {}}, 'session')
        return draft, review, self.app.store.get('reviews', review['id'])

    def owners(self, *, fail_after_write=False):
        calls, status = [], {'configured': [], 'assignments': {}}
        self.enterContext(patch.object(operations.Service, 'provider_key_status', autospec=True, side_effect=lambda service, name: status))
        def save(service, name, value):
            calls.append(value)
            config = service.config(name)
            config.setdefault('hosted_connections', {})[value['provider']] = hosted_models.connection(value)
            write_json(self.state / 'config.json', config)
            choice = value.get('credential', {})
            status['configured'] = [value['provider']]
            status['assignments'] = ({value['provider']: {'ref': choice['ref'], 'label': 'Fixture key'}} if choice.get('ref') else
                {value['provider']: {'ref': secrets.token_hex(16), 'label': choice['label']}} if choice.get('label') else {})
            if fail_after_write:
                raise ValueError('Synthetic post-write failure mentioning ' + value['key'])
            return {'provider': value['provider']}
        def remove(service, name, provider):
            calls.append({'removed': provider})
            config = service.config(name)
            config['hosted_connections'].pop(provider)
            write_json(self.state / 'config.json', config)
            status.update(configured=[], assignments={})
        self.save_owner = self.enterContext(patch.object(operations.Service, 'hosted_save', autospec=True, side_effect=save))
        self.remove_owner = self.enterContext(patch.object(operations.Service, 'hosted_remove', autospec=True, side_effect=remove))
        return calls, status

    def apply_review(self, review, private=None, confirmation=''):
        body = {'review': review['id'], 'instance': review['instance'], 'invocation': secrets.token_hex(16),
                'credentials': private or {}, 'confirmation': confirmation}
        def launch(store, job, fd, *, private_input):
            try:
                manager_connections.execute(store.root, job['id'], os.dup(fd), json.loads(private_input))
            except ValueError:
                pass  # The detached worker reports failure without a traceback.
        with patch.object(manager_lifecycle, 'launch', side_effect=launch):
            result = self.app.connection_apply('example', body, 'session')
        return body, result

    def test_metadata_is_offline_safe_and_projects_only_routing_settings(self):
        self.config['hosted_connections'] = {'openrouter': {'key': 'synthetic-secret', 'endpoint': 'https://discard.invalid'}}
        write_json(self.state / 'config.json', self.config)
        with patch.object(self.app.service, 'provider_key_status', side_effect=AssertionError('Started a runtime probe')):
            value = manager_connections.metadata(self.app, 'example')
        self.assertEqual(value['connections'], [{'provider': 'openrouter'}])
        self.assertNotIn('synthetic-secret', json.dumps(value))
        self.assertNotIn('discard.invalid', json.dumps(value))

    def test_safe_draft_survives_and_secret_fields_are_rejected_before_storage(self):
        generation = self.generation()
        body = {'id': secrets.token_hex(16), 'instance': generation, 'revision': 0,
                'values': {'provider': 'azure', 'endpoint': 'https://fixture.openai.azure.com/openai/v1'}}
        saved = manager_connections.save_draft(self.app, 'example', body)
        self.assertEqual(saved['sections'][0]['values'], body['values'])
        for field in ('key', 'access_key', 'secret_key', 'session_token', 'credential'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'separate password fields'):
                manager_connections.save_draft(self.app, 'example', {**body, 'revision': 1,
                    'values': {**body['values'], field: 'synthetic-secret'}})
        self.assertEqual(self.app.draft(body['id']), saved)
        self.assertEqual(self.app.settings('example')['drafts'], [])

    def test_url_password_and_query_tokens_never_enter_durable_drafts(self):
        body = {'id': secrets.token_hex(16), 'instance': self.generation(), 'revision': 0}
        for endpoint in ('https://user:synthetic-secret@fixture.invalid/v1',
                         'https://fixture.invalid/v1?key=synthetic-secret', 'https://', 'http://fixture.invalid'):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, 'cannot be saved yet') as error:
                manager_connections.save_draft(self.app, 'example', {**body, 'values': {'provider': 'azure', 'endpoint': endpoint}})
            self.assertNotIn('synthetic-secret', str(error.exception))
        self.assertEqual(self.app.store.list('drafts'), [])

    def test_saved_key_choices_bind_the_exact_provider_endpoint_and_project_metadata(self):
        ref = secrets.token_hex(16)
        values = {'provider': 'azure', 'endpoint': 'https://fixture.openai.azure.com/openai/v1'}
        binding = hosted_models.credential_scope(values)
        with patch.object(provider_credentials, 'entries', return_value={ref: {'label': 'Fixture key', 'key': 'synthetic-secret'}}) as entries:
            result = manager_connections.key_choices(self.app, 'example', {'instance': self.generation(), 'values': values})
        entries.assert_called_once_with(binding)
        self.assertEqual(result, {'keys': [{'ref': ref, 'label': 'Fixture key'}], 'reusable': True})
        self.assertNotIn('synthetic-secret', json.dumps(result))

    def test_bedrock_authentication_does_not_offer_unscoped_saved_api_keys(self):
        with patch.object(provider_credentials, 'entries', side_effect=AssertionError('Unscoped saved keys exposed')):
            for method in ('iam', 'bearer'):
                result = manager_connections.key_choices(self.app, 'example', {'instance': self.generation(),
                    'values': {'provider': 'amazon-bedrock', 'region': 'eu-west-1', 'method': method}})
                self.assertEqual(result, {'keys': [], 'reusable': False})

    def test_review_commits_to_credentials_without_storing_or_returning_them(self):
        draft, review, saved = self.reviewed(private={'key': 'synthetic-secret'})
        self.assertEqual(manager_connections.check_review(self.app, saved)['action'], 'save')
        self.assertNotIn('synthetic-secret', json.dumps([draft, review, saved]))
        private = manager_connections.credentials({'key': 'synthetic-secret'})
        self.assertEqual(saved['credential_commitment'], manager_connections.commitment(
            manager_connections.verifier(self.app, saved['id']), saved['operation_digest'], private))
        self.assertNotEqual(saved['credential_commitment'], manager_connections.commitment(
            manager_connections.verifier(self.app, saved['id']), saved['operation_digest'],
            manager_connections.credentials({'key': 'different-secret'})))

    def test_cli_assignment_drift_refuses_the_reviewed_removal_and_keeps_new_key(self):
        self.config['hosted_connections'] = {'openrouter': {}}
        write_json(self.state / 'config.json', self.config)
        first, second = secrets.token_hex(16), secrets.token_hex(16)
        status = {'configured': ['openrouter'], 'assignments': {'openrouter': {'ref': first, 'label': 'Key A'}}}
        with patch.object(self.app.service, 'provider_key_status', return_value=status), \
                patch.object(self.app.service, 'hosted_remove', side_effect=AssertionError('Removal must not run')):
            draft, review, saved = self.reviewed(action='remove')
            before = (self.state / 'config.json').read_bytes()
            status['assignments']['openrouter'] = {'ref': second, 'label': 'Key B'}
            with self.assertRaisesRegex(ValueError, 'assigned key changed after review'):
                self.apply_review(review, confirmation='openrouter')
            self.assertEqual((self.state / 'config.json').read_bytes(), before)
            self.assertEqual(status['assignments']['openrouter']['ref'], second)

    def test_new_connection_requires_credentials_and_rejects_mixed_sources(self):
        with self.assertRaisesRegex(ValueError, 'needs its own credentials'):
            self.reviewed()
        with self.assertRaisesRegex(ValueError, 'cannot do both'):
            self.reviewed(private={'key': 'synthetic-secret'}, values={'provider': 'openrouter', 'ref': secrets.token_hex(16)})
        with self.assertRaisesRegex(ValueError, 'only to Bedrock IAM'):
            self.reviewed(private={'access_key': 'synthetic-access', 'secret_key': 'synthetic-secret'})

    def test_permitted_apply_reaches_owner_once_and_retry_needs_no_secret_or_target(self):
        calls, status = self.owners()
        draft, review, saved = self.reviewed(private={'key': 'synthetic-secret'})
        body, result = self.apply_review(review, {'key': 'synthetic-secret'})
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(calls, [{'provider': 'openrouter', 'key': 'synthetic-secret', 'access_key': '', 'secret_key': '', 'session_token': ''}])
        shutil.rmtree(self.state)
        retry = {key: value for key, value in body.items() if key != 'credentials'}
        self.assertEqual(self.app.connection_apply('example', retry, 'new session')['status'], 'succeeded')
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], {'provider': 'openrouter'})
        for kind in ('drafts', 'reviews', 'jobs'):
            self.assertNotIn('synthetic-secret', json.dumps(self.app.store.list(kind)))

    def test_changed_password_and_restarted_controller_refuse_unadmitted_review(self):
        calls, status = self.owners()
        draft, review, saved = self.reviewed(private={'key': 'synthetic-secret'})
        for private in ({'key': 'another-secret'}, {}):
            with self.assertRaisesRegex(ValueError, 'password input changed or Factory restarted'):
                self.apply_review(review, private)
        self.app._credential_review_key = secrets.token_bytes(32)
        with self.assertRaisesRegex(ValueError, 'Factory restarted'):
            self.apply_review(review, {'key': 'synthetic-secret'})
        self.assertEqual(calls, [])
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_post_write_failure_is_redacted_uncertain_and_not_replayed(self):
        calls, status = self.owners(fail_after_write=True)
        draft, review, saved = self.reviewed(private={'key': 'synthetic-secret'})
        body, result = self.apply_review(review, {'key': 'synthetic-secret'})
        self.assertEqual(result['status'], 'uncertain')
        self.assertIn('Synthetic post-write failure', result['error'])
        self.assertNotIn('synthetic-secret', json.dumps(result))
        self.assertEqual(status['configured'], ['openrouter'])
        self.assertEqual(self.app.connection_apply('example', {key: value for key, value in body.items() if key != 'credentials'}, 'new session')['status'], 'uncertain')
        self.assertEqual(len(calls), 1)

    def test_remove_requires_exact_target_confirmation_then_uses_native_owner(self):
        calls, status = self.owners()
        self.config['hosted_connections'] = {'openrouter': {}}
        write_json(self.state / 'config.json', self.config)
        status['configured'] = ['openrouter']
        draft, review, saved = self.reviewed(action='remove')
        with self.assertRaisesRegex(ValueError, 'Type the displayed provider ID'):
            self.apply_review(review, confirmation='together')
        self.assertEqual(calls, [])
        body, result = self.apply_review(review, confirmation='openrouter')
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(calls, [{'removed': 'openrouter'}])

    def test_leftover_companion_credential_is_not_hidden_by_config_removal(self):
        calls, status = self.owners()
        self.config['hosted_connections'] = {'openrouter': {}, 'together': {}}
        write_json(self.state / 'config.json', self.config)
        status['configured'] = ['openrouter', 'together']
        status['assignments'] = {'openrouter': {'ref': secrets.token_hex(16), 'label': 'Residual key'}}
        def remove_only_config(service, name, provider):
            config = service.config(name)
            config['hosted_connections'].pop(provider)
            write_json(self.state / 'config.json', config)
        with patch.object(self.remove_owner, 'side_effect', remove_only_config):
            draft, review, saved = self.reviewed(action='remove')
            body, result = self.apply_review(review, confirmation='openrouter')
        self.assertEqual(result['status'], 'uncertain')
        self.assertIn('provider is still connected', result['error'])
        self.assertIn('openrouter', status['configured'])
        self.assertIn('together', self.app.service.config('example')['hosted_connections'])

    def test_running_last_companion_is_checked_after_last_route_is_removed(self):
        calls, status = self.owners()
        self.config['hosted_connections'] = {'openrouter': {}}
        write_json(self.state / 'config.json', self.config)
        status['configured'] = ['openrouter']
        self.companion.return_value = True
        def remove_only_config(service, name, provider):
            config = service.config(name)
            config['hosted_connections'].pop(provider)
            write_json(self.state / 'config.json', config)
        with patch.object(self.remove_owner, 'side_effect', remove_only_config):
            draft, review, saved = self.reviewed(action='remove')
            body, result = self.apply_review(review, confirmation='openrouter')
        self.assertEqual(result['status'], 'uncertain')
        self.assertIn('provider is still connected', result['error'])

    def test_constructor_failure_is_redacted_without_leaking_context(self):
        from ai_sandbox_factory import cli_support
        value = 'constructor-secret-' + secrets.token_hex(12)
        envelope = {'run': True, 'credentials': {'key': value}, 'verifier': secrets.token_hex(32)}
        with patch('ai_sandbox_factory.manager_application.Application', side_effect=ValueError('Synthetic constructor failure: ' + value)):
            with self.assertRaises(ValueError) as error:
                manager_connections.execute(self.root, secrets.token_hex(16), -1, envelope)
        self.assertIn('Synthetic constructor failure', str(error.exception))
        self.assertNotIn(value, str(error.exception))
        self.assertEqual(cli_support.redact(value), value)

    def test_companion_query_failure_is_not_misreported_as_absence(self):
        from ai_sandbox_factory import inference
        name = inference.names(self.config)[0]
        with patch('ai_sandbox_factory.host_platform.check_engine'), \
                patch.object(manager_connections.subprocess, 'run') as query:
            for output, expected in (('', False), (name + '\trunning\n', True), (name + '\texited\n', False),
                                     (name + '-unrelated\trunning\n', False)):
                query.return_value = subprocess.CompletedProcess([], 0, output, '')
                self.assertIs(self.actual_companion_probe(self.config), expected)
            query.return_value = subprocess.CompletedProcess([], 125, '', 'Synthetic engine connection reset')
            with self.assertRaisesRegex(ValueError, 'exited 125.*Synthetic engine connection reset.*absence was not confirmed'):
                self.actual_companion_probe(self.config)
            query.return_value = subprocess.CompletedProcess([], 0, name + '\tpaused\n', '')
            with self.assertRaisesRegex(ValueError, 'Resolve its container state'):
                self.actual_companion_probe(self.config)

    def test_last_companion_query_failure_after_owner_return_is_uncertain(self):
        calls, status = self.owners()
        self.config['hosted_connections'] = {'openrouter': {}}
        write_json(self.state / 'config.json', self.config)
        status['configured'] = ['openrouter']
        # Saved routing establishes the pre-Apply companion. Only the final
        # no-route probe fails, after the real operation boundary returned.
        self.companion.side_effect = ValueError('Synthetic engine query exited 125; absence was not confirmed')
        draft, review, saved = self.reviewed(action='remove')
        body, result = self.apply_review(review, confirmation='openrouter')
        self.assertEqual(calls, [{'removed': 'openrouter'}])
        self.assertEqual(result['status'], 'uncertain')
        self.assertIn('Verify saved model connection', result['error'])
        self.assertIn('exited 125', result['error'])

    def test_iam_applies_only_its_credentials_and_keeps_inactive_key_draft(self):
        calls, status = self.owners()
        private = {'access_key': 'fixture-access', 'secret_key': 'fixture-secret', 'session_token': 'fixture-session'}
        values = {'provider': 'amazon-bedrock', 'region': 'eu-west-1', 'method': 'iam',
                  'ref': secrets.token_hex(16), 'label': 'Retained API key name'}
        with patch.object(provider_credentials, 'entries', side_effect=AssertionError('IAM must not read an inactive API-key selection')):
            draft, review, saved = self.reviewed(private=private, values=values)
            body, result = self.apply_review(review, private)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(calls, [{'provider': 'amazon-bedrock', 'region': 'eu-west-1', 'method': 'iam', 'key': '', **private}])
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], values)
        self.assertEqual(saved['plan']['choice'], {})

    def test_bedrock_bearer_uses_sandbox_key_without_inactive_workstation_save_fields(self):
        calls, status = self.owners()
        values = {'provider': 'amazon-bedrock', 'region': 'eu-west-1', 'method': 'bearer', 'label': 'Retained key name'}
        with patch.object(provider_credentials, 'entries', side_effect=AssertionError('Bedrock must not read an unscoped key index')):
            draft, review, saved = self.reviewed(private={'key': 'synthetic-bearer'}, values=values)
            body, result = self.apply_review(review, {'key': 'synthetic-bearer'})
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertNotIn('credential', calls[0])
        self.assertEqual(review['saved_key_action'], '')
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], values)

    def test_saved_key_uses_only_the_selected_reference_without_erasing_new_key_metadata(self):
        calls, status = self.owners()
        ref = secrets.token_hex(16)
        values = {'provider': 'openrouter', 'ref': ref, 'label': 'Retained name', 'replace': secrets.token_hex(16)}
        binding = hosted_models.credential_scope(values)
        with patch.object(provider_credentials, 'entries', return_value={ref: {'label': 'Fixture key', 'scope': binding}}):
            draft, review, saved = self.reviewed(values=values)
            body, result = self.apply_review(review)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(calls[0]['credential'], {'ref': ref})
        self.assertEqual(saved['plan']['choice'], {'ref': ref})
        self.assertIn('Fixture key', review['saved_key_action'])
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], values)

    def test_replacing_saved_key_names_old_and_new_key_and_reaches_exact_owner(self):
        calls, status = self.owners()
        old = secrets.token_hex(16)
        values = {'provider': 'openrouter', 'replace': old, 'label': 'New fixture key'}
        binding = hosted_models.credential_scope(values)
        with patch.object(provider_credentials, 'entries', return_value={old: {'label': 'Old fixture key', 'scope': binding}}):
            draft, review, saved = self.reviewed(values=values, private={'key': 'synthetic-new-secret'})
            self.assertIn('Old fixture key', review['saved_key_action'])
            self.assertIn('New fixture key', review['saved_key_action'])
            body, result = self.apply_review(review, {'key': 'synthetic-new-secret'})
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertEqual(calls[0]['credential'], {'key': 'synthetic-new-secret', 'replace': old, 'label': 'New fixture key'})

    def detached(self, *, kill=False, truncated=False):
        draft, review, saved = self.reviewed(private={'key': 'synthetic-pipe-secret'})
        body = {'review': review['id'], 'instance': review['instance'], 'invocation': secrets.token_hex(16),
                'credentials': {'key': 'synthetic-pipe-secret'}}
        os.mkfifo(self.root / 'credential-release.fifo')
        original, popen, launch = host_platform.python_command, subprocess.Popen, manager_lifecycle.launch
        helper = Path(__file__).with_name('manager_lifecycle_process.py').resolve()
        processes = []
        job = None
        def command(module, *args):
            return [sys.executable, str(helper), 'connection', *args] if module == 'ai_sandbox_factory.manager_connections' else original(module, *args)
        def start(*args, **kwargs):
            process = popen(*args, **kwargs)
            processes.append(process)
            return process
        def dispatch(store, job, fd, *, private_input):
            launch(store, job, fd, private_input=private_input[:-10] if truncated else private_input)
        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while not predicate():
                if time.monotonic() >= deadline:
                    path = self.app.store.path / 'jobs' / f'{(job or review)["id"]}.log'
                    detail = path.read_text(errors='replace') if path.exists() else 'No worker log was published.'
                    self.fail(message + ': ' + detail)
                time.sleep(.02)
        try:
            with patch.object(host_platform, 'python_command', side_effect=command), \
                    patch.object(manager_lifecycle.subprocess, 'Popen', side_effect=start), \
                    patch.object(manager_lifecycle, 'launch', side_effect=dispatch):
                job = self.app.connection_apply('example', body, 'session')
            if truncated:
                processes[0].wait(20)
                self.assertEqual(self.app.job(job['id'])['status'], 'uncertain')
                self.assertFalse((self.root / 'credential-entered').exists())
            else:
                wait_for(lambda: (self.root / 'credential-entered').exists(), 'Owned credential RPC never reached its gate')
                self.assertTrue(operation_locks.in_use('example'))
                if kill:
                    processes[0].kill()
                    processes[0].wait(20)
                    self.assertTrue(operation_locks.in_use('example'))
                self.assertEqual(self.app.job(job['id'])['status'], 'running')
                with (self.state / 'inference' / 'credentials.lock').open('a') as credential_lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(credential_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with (self.root / 'credential-release.fifo').open('wb', buffering=0) as gate:
                    gate.write(b'1')
                expected = 'uncertain' if kill else 'succeeded'
                wait_for(lambda: self.app.job(job['id'])['status'] == expected, 'Credential RPC result never settled')
                self.assertTrue((self.root / 'credential-effect').exists())
                with (self.state / 'inference' / 'credentials.lock').open('a') as credential_lock:
                    fcntl.flock(credential_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if not kill:
                    self.assertEqual(processes[0].wait(20), 0)
                self.assertFalse(operation_locks.in_use('example'))
            retry = {key: value for key, value in body.items() if key != 'credentials'}
            with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('A retained credential admission must not be dispatched again')):
                self.assertEqual(self.app.connection_apply('example', retry, 'new session')['id'], job['id'])
            self.assertEqual(self.app.draft(draft['id'])['revision'], 1)
            self.assertNotIn('synthetic-pipe-secret', (self.app.store.path / 'jobs' / f'{job["id"]}.log').read_text())
        finally:
            fd = os.open(self.root / 'credential-release.fifo', os.O_RDWR | os.O_NONBLOCK)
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
            if processes:
                wait_for(lambda: not operation_locks.in_use('example'), 'Killed credential process group retained lifecycle ownership')

    def test_detached_connection_input_reaches_owned_native_credential_rpc(self):
        self.detached()

    def test_worker_death_keeps_both_engine_locks_then_uncertainty(self):
        self.detached(kill=True)

    def test_truncated_private_handoff_does_not_call_credential_owner(self):
        self.detached(truncated=True)


class BrowserInputs(ManagerFixture, unittest.TestCase):
    def test_empty_key_file_is_refused_before_browser_or_resource_creation(self):
        from browser_manager_connections import read_key
        path = self.root / 'synthetic-key.env'
        for text in ('', 'HF_TOKEN=', 'HF_TOKEN=""'):
            path.write_text(text)
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'must contain a Hugging Face token'):
                read_key(path)
        for text in ('hf_synthetic_fixture', 'HF_TOKEN=hf_synthetic_fixture'):
            path.write_text(text)
            self.assertEqual(read_key(path), 'hf_synthetic_fixture')

    def test_failed_probe_is_distinct_from_an_observed_credential_leak(self):
        from browser_manager_connections import check_probe
        key = 'synthetic-probe-secret'
        for code, output, diagnostic in ((125, '', 'Engine could not start'), (2, '{"status":"not-run"}', 'PI_CODING_AGENT_DIR unset')):
            reply = subprocess.CompletedProcess([], code, output, diagnostic + key)
            with self.assertRaisesRegex(AssertionError, 'probe could not complete') as error:
                check_probe(reply, key)
            self.assertNotIn(key, str(error.exception))
        for code, location in ((3, 'configuration'), (4, 'environment')):
            reply = subprocess.CompletedProcess([], code, json.dumps({'status': 'leaked', 'location': location}), '')
            with self.assertRaisesRegex(AssertionError, 'credential reached editor ' + location):
                check_probe(reply, key)
        check_probe(subprocess.CompletedProcess([], 0, '{"status":"passed"}', ''), key)

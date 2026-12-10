"""Private service setup through durable reviews and exact native owner calls."""
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import runpy
import secrets
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_sandbox_factory import (advisor_credentials, manager_application, manager_jobs, manager_lifecycle, manager_service_keys as keys,
                                operation_locks, operations, repositories, repository_access, sandbox, sandbox_ssh)
from ai_sandbox_factory.connectors.companion.repository_store import Store as TokenStore
from ai_sandbox_factory.sandbox_options import write_json
from test_manager import ManagerFixture


class ServiceKeys(ManagerFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.project = repositories.settings([{'url': 'https://gitlab.example/engineering/team/test', 'forge': 'gitlab'}])[0]
        self.project_id = repositories.identifier(self.project)
        self.config.update(repositories=[self.project], advisors={'providers': ['codex']},
                           ssh={'hosts': [{'alias': 'git', 'hostname': 'git.example', 'port': 22,
                                           'user': 'git', 'host_keys': ['ssh-ed25519 AAAA']}]})
        write_json(self.state / 'config.json', self.config)
        self.instance = self.generation()
        self.private_home = self.root / 'synthetic-store'
        self.private_home.mkdir()
        self.tokens = TokenStore(self.private_home / 'repos.json')
        self.enterContext(patch.object(sandbox, 'inspect', autospec=True, return_value={'Id': 'synthetic', 'State': {'Running': True}}))
        self.enterContext(patch.object(repository_access, 'private_exists', autospec=True, return_value=True))
        self.delivery = self.enterContext(patch.object(repository_access, 'deliver', autospec=True,
            side_effect=lambda config, worker, payload: self.tokens.metadata()))
        self.repo = self.enterContext(patch.object(repository_access, 'private_operation', autospec=True,
                                                   side_effect=self.repo_operation))
        self.slack = runpy.run_path(str(sandbox.ROOT / 'containers/dev/communications-config.py'))['update']
        self.enterContext(patch.object(operations.Service, 'communication_status', autospec=True,
                                       side_effect=lambda service, name: self.slack(self.private_home)))
        self.capture = self.enterContext(patch.object(operations.Service, 'capture', autospec=True, side_effect=self.capture_slack))
        self.stamp = 'initial'
        self.native_stamp = keys._file_stamp
        self.enterContext(patch.object(keys, '_file_stamp', autospec=True, side_effect=lambda config, container, relative: self.stamp))
        self.enterContext(patch.object(sandbox_ssh, 'key_state', autospec=True, return_value='missing'))
        self.public_key = 'ssh-ed25519 AAAA'
        self.ssh = self.enterContext(patch.object(operations.Service, 'ssh_key', autospec=True,
                                                   return_value=self.public_key + ' confidential-comment'))
        self.copy = self.enterContext(patch.object(advisor_credentials, 'import_from_host', autospec=True))
        self.input = None
        self.dispatch = self.enterContext(patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=self.launched))

    def repo_operation(self, config, state, payload):
        action = payload['operation']
        if action == 'save-token':
            self.assertEqual(payload['repository'], self.project_id)
            self.tokens.save(self.project, payload['token'])
        elif action == 'forget-token':
            self.tokens.forget(payload['repository'])
        else:
            self.assertEqual(action, 'metadata')
            return self.tokens.metadata()

    def capture_slack(self, service, command, name, *args, payload=None):
        self.assertEqual((command, name, args), ('communication-key', 'example', ('--keys-stdin',)))
        self.slack(self.private_home, json.loads(payload))
        self.stamp = secrets.token_hex(8)
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def launched(self, store, job, lock_fd, *, private_input):
        self.input = json.loads(private_input)

    def prepare(self, action, target, secret=None):
        draft = keys.save_draft(self.app, 'example', {'id': secrets.token_hex(16), 'instance': self.instance, 'revision': 0,
                    'values': {'action': action, 'target': target}})
        private = {'token': secret} if secret is not None else {}
        review = keys.preview(self.app, 'example', {'instance': self.instance, 'draft': draft['id'], 'revision': draft['revision'],
                  'credentials': private}, 'session')
        return draft, {'instance': self.instance, 'review': review['id'], 'invocation': secrets.token_hex(16), 'credentials': private}

    def run_worker(self, body, envelope=None):
        fd = os.open(self.app.store.path / 'jobs' / (body['review'] + '.lock'), os.O_RDWR)
        keys.execute(self.root, body['review'], fd, self.input if envelope is None else envelope)
        return self.app.store.get('jobs', body['review'])

    def assert_private(self, secret):
        for p in self.app.store.path.rglob('*'):
            if p.is_file():
                self.assertNotIn(secret.encode(), p.read_bytes(), p.name)
        if self.input:
            for p in self.app.store.path.rglob('*.json'):
                self.assertNotIn(self.input['verifier'].encode(), p.read_bytes(), p.name)

    def test_slack_save_then_remove_preserves_peer_token_and_exact_lost_reply(self):
        self.slack(self.private_home, {'userToken': 'xoxp-synthetic-sibling'})
        for action, secret in (('slack-set', 'xoxb-synthetic-private'), ('slack-remove', None)):
            draft, body = self.prepare(action, 'botToken', secret)
            keys.apply(self.app, 'example', body, 'session')
            job = self.run_worker(body)
            self.assertEqual(job['status'], 'succeeded', job)
            self.assertEqual(self.slack(self.private_home), {'botToken': bool(secret), 'userToken': True})
            self.assertEqual(self.app.draft(draft['id']), draft)
            # A client may lose the admitted response then restart without its private fields.
            restarted = manager_application.Application(self.root)
            self.addCleanup(restarted.close)
            previous = self.dispatch.call_count
            retry = keys.apply(restarted, 'example', {k: v for k, v in body.items() if k != 'credentials'}, 'other')
            self.assertEqual(retry['id'], job['id'])
            self.assertEqual(previous, self.dispatch.call_count)
            self.assert_private('xoxb-synthetic-private')
        self.assertEqual(self.capture.call_count, 2)

    def test_declared_repository_and_retained_token_use_the_exact_project_owner(self):
        _, body = self.prepare('repository-set', self.project_id, 'synthetic-project-secret')
        keys.apply(self.app, 'example', body, 'session')
        self.assertEqual(self.run_worker(body)['status'], 'succeeded')
        self.assertEqual(self.tokens.records[self.project_id]['url'], self.project['url'])
        self.config['repositories'] = []
        write_json(self.state / 'config.json', self.config)
        status = keys.status(self.app, 'example', {'instance': self.instance, 'service': 'repositories'})
        self.assertEqual(status['tokens'][self.project_id]['forge'], 'gitlab')
        self.assertNotIn('synthetic-project-secret', json.dumps(status))
        _, body = self.prepare('repository-forget', self.project_id)
        keys.apply(self.app, 'example', body, 'session')
        self.assertEqual(self.run_worker(body)['status'], 'succeeded')
        self.assertFalse(self.tokens.records)
        self.assert_private('synthetic-project-secret')

    def test_github_same_second_rotations_reject_previous_apply_and_admitted_worker(self):
        self.project = repositories.settings([{'url': 'https://github.com/Example/Project', 'forge': 'github'}])[0]
        self.project_id = repositories.identifier(self.project)
        self.config['repositories'] = [self.project]
        write_json(self.state / 'config.json', self.config)
        with patch('ai_sandbox_factory.connectors.companion.repository_store.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 2, tzinfo=timezone.utc)
            self.tokens.save(self.project, 'original')
            for admitted in (False, True):
                draft, body = self.prepare('repository-forget', self.project_id)
                if admitted:
                    keys.apply(self.app, 'example', body, 'session')
                self.tokens.save(self.project, 'replacement')
                if admitted:
                    self.assertEqual(self.run_worker(body)['status'], 'failed')
                else:
                    with self.assertRaisesRegex(ValueError, 'assignment changed'):
                        keys.apply(self.app, 'example', body, 'session')
                self.assertEqual(self.tokens.records[self.project_id]['token'], 'replacement')
                self.assertEqual(self.app.draft(draft['id']), draft)
        self.repo.assert_not_called()
        _, body = self.prepare('repository-set', self.project_id, 'permitted-new-token')
        keys.apply(self.app, 'example', body, 'session')
        self.assertEqual(self.run_worker(body)['status'], 'succeeded')
        self.assertEqual(self.tokens.records[self.project_id]['token'], 'permitted-new-token')

    def test_legacy_running_companion_displays_saved_project_and_requires_update_before_rotation(self):
        self.tokens.save(self.project, 'synthetic-old-token')
        self.delivery.side_effect = lambda config, worker, payload: {
            key: {k: v for k, v in row.items() if k != 'revision'} for key, row in self.tokens.metadata().items()}
        status = keys.status(self.app, 'example', {'instance': self.instance, 'service': 'repositories'})
        self.assertIsNone(status['tokens'][self.project_id]['revision'])
        with self.assertRaisesRegex(ValueError, 'Update the repository companion'):
            self.prepare('repository-set', self.project_id, 'new')
        self.repo.assert_not_called()
        self.assert_private('synthetic-old-token')

    def test_same_self_hosted_project_url_binds_each_save_to_its_selected_forge(self):
        url = 'https://git.example/Team/Repo'
        self.config['repositories'] = repositories.settings([{'url': url, 'forge': forge} for forge in ('github', 'gitlab')])
        write_json(self.state / 'config.json', self.config)
        self.assertEqual(repositories.find(self.config, url)['forge'], 'github')
        for project in self.config['repositories']:
            self.project = project
            self.project_id = repositories.identifier(project)
            _, body = self.prepare('repository-set', self.project_id, 'synthetic-' + project['forge'])
            plan = self.app.store.get('reviews', body['review'])['plan']
            self.assertIn(dict((value, label) for label, value in repositories.SERVICES)[project['forge']], plan['destination'])
            keys.apply(self.app, 'example', body, 'session')
            self.assertEqual(self.run_worker(body)['status'], 'succeeded')
        self.assertEqual({row['forge']: row['token'] for row in self.tokens.records.values()},
                         {'github': 'synthetic-github', 'gitlab': 'synthetic-gitlab'})

    def test_existing_token_presence_cannot_confirm_a_rotation_without_a_new_assignment(self):
        self.tokens.save(self.project, 'synthetic-old-token')
        _, body = self.prepare('repository-set', self.project_id, 'synthetic-new-token')
        keys.apply(self.app, 'example', body, 'session')
        self.repo.side_effect = None
        self.repo.return_value = {'saved': self.project_id}
        self.assertEqual(self.run_worker(body)['status'], 'uncertain')
        self.assertEqual(self.tokens.records[self.project_id]['token'], 'synthetic-old-token')
        self.assertEqual(self.run_worker(body)['status'], 'uncertain')
        self.repo.assert_called_once()
        self.slack(self.private_home, {'botToken': 'xoxb-previous'})
        _, body = self.prepare('slack-set', 'botToken', 'xoxb-new')
        keys.apply(self.app, 'example', body, 'session')
        self.capture.side_effect = None
        self.capture.return_value = SimpleNamespace(returncode=0, stdout='', stderr='')
        self.assertEqual(self.run_worker(body)['status'], 'uncertain')
        self.capture.assert_called_once()

    def test_cold_receipt_lookup_requires_existing_admission_even_for_public_actions(self):
        self.tokens.save(self.project, 'synthetic-existing')
        self.slack(self.private_home, {'botToken': 'xoxb-existing'})
        for action, target in (('slack-remove', 'botToken'), ('repository-forget', self.project_id),
                               ('ssh-generate', 'ssh'), ('advisor-copy', 'codex')):
            draft, body = self.prepare(action, target)
            receipt = {key: value for key, value in body.items() if key != 'credentials'}
            with self.subTest(action=action), self.assertRaises(manager_jobs.ReviewRefused):
                self.app.service_setup_apply('example', receipt, 'session')
            self.assertIsNone(self.app.store.get('jobs', body['review']))
            self.assertEqual(self.app.draft(draft['id']), draft)
            job = self.app.service_setup_apply('example', body, 'session')
            self.assertEqual(self.app.service_setup_apply('example', receipt, 'new-session')['id'], job['id'])

    def test_cli_credential_changes_share_lifecycle_ownership_and_slack_status_can_still_read(self):
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(sandbox, 'sandbox_command', autospec=True) as receiver:
            for args in (['communication-key', 'example', '--keys-stdin'], ['advisor-import', 'example', 'codex'],
                         ['advisor-login', 'example', 'codex'], ['communication-key', 'example', '--status']):
                with patch.object(sys, 'argv', ['ai-sandbox-factory', '--state-dir', str(self.root), *args]):
                    with operation_locks.sandbox('example', 'apply a service change to'):
                        if '--status' in args:
                            pool.submit(sandbox.main).result()
                            receiver.assert_called_once()
                        else:
                            with self.assertRaises(operation_locks.LockBusy):
                                pool.submit(sandbox.main).result()
                            receiver.assert_not_called()
                    receiver.reset_mock()
                    pool.submit(sandbox.main).result()
                    receiver.assert_called_once()
                    receiver.reset_mock()

    def test_wrong_token_restart_recreated_assignment_and_untrusted_draft_preserve_saved_input(self):
        draft, body = self.prepare('slack-set', 'botToken', 'xoxb-synthetic-reviewed')
        restarted = manager_application.Application(self.root)
        self.addCleanup(restarted.close)
        for app, merged in ((restarted, body), (self.app, {**body, 'credentials': {'token': 'xoxb-other'}}),
                            (self.app, {**body, 'instance': secrets.token_hex(16)})):
            with self.subTest(fields=sorted(merged)), self.assertRaises(ValueError):
                keys.apply(app, 'example', merged, 'session')
        with self.assertRaisesRegex(ValueError, 'session'):
            keys.apply(self.app, 'example', body, 'another-session')
        for values in ({'action': 'slack-set', 'target': 'bogus'}, {'action': 'advisor-copy', 'target': '/arbitrary/path'},
                       {'action': 'repository-set', 'target': self.project_id, 'token': 'private'}):
            with self.assertRaises(ValueError):
                keys.save_draft(self.app, 'example', {'id': draft['id'], 'instance': self.instance, 'revision': 1, 'values': values})
        self.stamp = 'external same-slot rotation'
        with self.assertRaisesRegex(ValueError, 'assignment changed'):
            keys.apply(self.app, 'example', body, 'session')
        self.assertEqual(self.app.draft(draft['id']), draft)
        self.assertFalse(self.app.store.list('jobs'))
        self.dispatch.assert_not_called()

    def test_config_revision_and_edited_project_review_fail_before_any_write(self):
        _, body = self.prepare('repository-set', self.project_id, 'synthetic-review-token')
        (self.state / 'allowlist.txt').write_text('example.com\n')
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            keys.apply(self.app, 'example', body, 'session')
        draft, body = self.prepare('repository-set', self.project_id, 'synthetic-review-token')
        keys.apply(self.app, 'example', body, 'session')
        saved = self.app.store.get('reviews', body['review'])
        saved['plan']['target'] = '0' * 64
        self.app.store.put('reviews', body['review'], saved)
        self.assertEqual(self.run_worker(body)['status'], 'failed')
        self.assertEqual(self.app.draft(draft['id']), draft)
        self.repo.assert_not_called()

    def test_stamp_probe_observes_private_slot_replacement_and_keyring_changes_without_reading_contents(self):
        run = subprocess.run
        def local_probe(argv, **kwargs):
            self.assertEqual(argv[:5], ['podman', 'exec', 'fixture', 'python3', '-c'])
            self.assertIs(kwargs['stdin'], subprocess.DEVNULL)
            return run([sys.executable, *argv[4:]], env={**os.environ, 'HOME': str(self.private_home)}, **kwargs)
        with patch.object(subprocess, 'run', side_effect=local_probe):
            for target, relative in (('.codex/auth.json', '.codex/auth.json'),
                                     ('.local/share/keyrings/login.keyring', '.local/share/keyrings')):
                path = self.private_home / target
                path.parent.mkdir(parents=True)
                self.assertEqual(self.native_stamp(self.config, 'fixture', relative), '')
                path.write_text('synthetic-private-data')
                before = self.native_stamp(self.config, 'fixture', relative)
                path.with_suffix('.new').write_text('synthetic-rotated')
                path.with_suffix('.new').replace(path)
                after = self.native_stamp(self.config, 'fixture', relative)
                self.assertRegex(after, '^[a-f0-9]{64}$')
                self.assertNotEqual(before, after)

    def test_two_worker_rejections_and_uncertain_error_are_sanitized_without_replay(self):
        secret = 'xoxb-redact-this-token'
        for failure in ('private', 'observed', 'owner'):
            _, body = self.prepare('slack-set', 'botToken', secret)
            keys.apply(self.app, 'example', body, 'session')
            if failure == 'private':
                self.input['credentials'] = {'token': 'xoxb-other'}
            elif failure == 'observed':
                self.stamp = 'changed'
            with patch.object(operations.Service, 'save_communication_keys', autospec=True, side_effect=OSError(secret)) as save:
                job = self.run_worker(body)
                self.assertEqual(job['status'], 'uncertain' if failure == 'owner' else 'failed', job)
                self.assertEqual(save.call_count, int(failure == 'owner'))
                self.assertEqual(self.run_worker(body)['status'], job['status'])
                self.assertEqual(save.call_count, int(failure == 'owner'))
            self.assert_private(secret)

    def test_confirmed_change_survives_terminal_receipt_failure_without_repeating(self):
        _, body = self.prepare('slack-set', 'botToken', 'xoxb-synthetic-confirmed')
        keys.apply(self.app, 'example', body, 'session')
        publish = manager_jobs.publish
        def write(store, key, value, **conditions):
            if value['status'] == 'succeeded':
                raise OSError('synthetic full disk')
            return publish(store, key, value, **conditions)
        with patch.object(manager_jobs, 'publish', autospec=True, side_effect=write):
            job = self.run_worker(body)
            self.assertEqual(job['status'], 'uncertain')
            self.assertEqual(job['steps'][0]['status'], 'completed')
            self.assertIn('confirmed', job['recording_error'])
            self.assertEqual(self.run_worker(body), job)
        self.capture.assert_called_once()

    def test_ssh_generation_only_displays_public_material_and_enabled_advisor_copy_is_explicit(self):
        _, ssh = self.prepare('ssh-generate', 'ssh')
        keys.apply(self.app, 'example', ssh, 'session')
        self.assertEqual(self.run_worker(ssh)['status'], 'succeeded')
        status = keys.status(self.app, 'example', {'instance': self.instance, 'service': 'ssh', 'target': 'show'})
        self.assertEqual(status['public_key'], self.public_key)
        self.assertEqual([c.args[2] for c in self.ssh.call_args_list], [True, False, False])
        self.assert_private('confidential-comment')
        with self.assertRaises(ValueError):
            self.prepare('advisor-copy', 'claude')
        _, advisor = self.prepare('advisor-copy', 'codex')
        self.copy.assert_not_called()
        keys.apply(self.app, 'example', advisor, 'session')
        self.assertEqual(self.run_worker(advisor)['status'], 'succeeded')
        self.copy.assert_called_once_with(self.config, self.state, 'codex')
        self.assertNotIn('.codex', json.dumps(keys.status(self.app, 'example', {
            'instance': self.instance, 'service': 'advisor', 'target': 'codex'})))
        for action, target, args in (('ssh-unlock', 'ssh', ['ssh-unlock', 'example']),
                                    ('advisor-login', 'codex', ['advisor-login', 'example', 'codex'])):
            handoff = keys.handoff(self.app, 'example', {'instance': self.instance, 'action': action, 'target': target})
            self.assertEqual(handoff['argv'][-len(args):], args)
            self.assertEqual(handoff['status_request']['instance'], self.instance)
        with self.assertRaises(ValueError):
            keys.handoff(self.app, 'example', {'instance': self.instance, 'action': 'shell', 'target': 'ssh'})

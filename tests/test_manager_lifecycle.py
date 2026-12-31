"""Lifecycle reviews use real admission/ownership and preserve uncertain work."""
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import time
from unittest import TestCase
from unittest.mock import patch

from ai_sandbox_factory import host_platform, manager_application, manager_jobs, manager_lifecycle, operation_locks, operations
import test_manager as fixture


class Lifecycle(TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)
        self.session = 'synthetic lifecycle session'
        self.runtime = [['synthetic-container', 'example', 'running']]
        probe = patch.object(manager_lifecycle, 'containers', side_effect=lambda config: self.runtime.copy())
        probe.start()
        self.addCleanup(probe.stop)

    def reviewed(self, action='stop'):
        review = self.app.lifecycle_review('example', {'action': action}, self.session)
        return review, {'review': review['id'], 'instance': review['instance'],
                        'invocation': secrets.token_hex(16), 'confirmation': 'example' if action == 'delete' else ''}

    def test_actual_fresh_worker_validates_handoff_and_admission_without_import_order_help(self):
        name = 'fresh-worker-' + secrets.token_hex(6)
        self.state = self.state.rename(self.root / name)
        config = {**self.config, 'name': name}
        original = json.dumps(config)
        (self.state / 'config.json').write_text(original)
        kept = self.state / 'retained-work.txt'
        kept.write_text('Keep this interrupted work.')
        self.runtime = [['synthetic-container', name, 'running']]
        review = self.app.lifecycle_review(name, {'action': 'stop'}, self.session)
        body = {'review': review['id'], 'instance': review['instance'],
                'invocation': secrets.token_hex(16), 'confirmation': ''}
        with patch.object(manager_lifecycle, 'launch') as launch:
            admitted = self.app.lifecycle_apply(name, body, self.session)
        launch.assert_called_once()
        self.assertEqual(admitted['status'], 'admitted')
        foreign = self.root / 'foreign'
        (foreign / 'ai_sandbox_factory').mkdir(parents=True)
        (foreign / 'ai_sandbox_factory/__init__.py').write_text('raise RuntimeError("Wrong worker package")')

        def worker(handoff):
            with manager_lifecycle.claim(self.app.store, admitted['id']) as fd:
                return subprocess.run(host_platform.python_command('ai_sandbox_factory.manager_lifecycle',
                    str(self.root), admitted['id'], str(fd)), input=handoff, text=True, capture_output=True,
                    cwd=foreign, env={**os.environ, 'PYTHONPATH': str(foreign)}, pass_fds=(fd,), timeout=30)

        refused = worker('untrusted\n')
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn('trusted startup handoff', refused.stderr)
        self.assertNotIn('Traceback', refused.stderr)
        self.assertEqual(self.app.store.get('jobs', admitted['id'])['status'], 'admitted')
        # A real inherited descriptor and trusted marker must reach admission
        # validation in a fresh interpreter, before any engine effects.
        (self.state / '.manager-instance').write_text(json.dumps(secrets.token_hex(16)))
        stale = worker('run\n')
        self.assertEqual(stale.returncode, 1, stale.stdout + stale.stderr)
        self.assertIn('lifecycle admission or sandbox instance changed', stale.stderr)
        self.assertNotIn('Traceback', stale.stderr)
        result = self.app.store.get('jobs', admitted['id'])
        self.assertEqual(result['status'], 'failed', result)
        self.assertEqual(result['steps'], [])
        self.assertEqual((self.state / 'config.json').read_text(), original)
        self.assertEqual(kept.read_text(), 'Keep this interrupted work.')

    def test_finite_review_wrong_session_and_changed_container_id_refuse_effects(self):
        with self.assertRaisesRegex(ValueError, 'Choose Start'):
            self.app.lifecycle_review('example', {'action': 'shell'}, self.session)
        review, body = self.reviewed()
        with patch.object(manager_lifecycle, 'launch') as launch:
            with self.assertRaisesRegex(ValueError, 'another session'):
                self.app.lifecycle_apply('example', body, 'another session')
            self.runtime = [['replacement-container', 'example', 'running']]
            with self.assertRaisesRegex(ValueError, 'containers changed'):
                self.app.lifecycle_apply('example', body, self.session)
            launch.assert_not_called()
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_changed_saved_revision_and_recreated_instance_refuse_effects(self):
        review, body = self.reviewed()
        from ai_sandbox_factory.sandbox_options import write_json
        write_json(self.state / 'config.json', {**self.config, 'memory': '16g'})
        with patch.object(manager_lifecycle, 'launch') as launched:
            with self.assertRaisesRegex(ValueError, 'changed'):
                self.app.lifecycle_apply('example', body, self.session)
            (self.state / '.manager-instance').write_text(json.dumps(secrets.token_hex(16)))
            with self.assertRaisesRegex(ValueError, 'recreated'):
                self.app.lifecycle_apply('example', body, self.session)
        launched.assert_not_called()

    def test_failure_diagnostic_survives_retry_and_is_private_bounded_and_redacted(self):
        review, body = self.reviewed()
        with patch.object(manager_lifecycle.subprocess, 'Popen', side_effect=OSError('synthetic engine startup error')):
            result = self.app.lifecycle_apply('example', body, self.session)
        log = self.app.store.path / 'jobs' / f'{result["id"]}.log'
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        log.write_text('x' * 70000 + '\nAuthorization: Bearer synthetic_private_key\nAPT returned 100: synthetic missing repository\n')
        value = self.app.job(result['id'])
        self.assertIn('[Earlier worker output omitted]', value['output'])
        self.assertIn('APT returned 100', value['output'])
        self.assertFalse('synthetic_private_key' in value['output'], 'A synthetic authorization header was not redacted')
        self.assertEqual(self.app.lifecycle_apply('example', body, self.session)['output'], value['output'])
        log.unlink()
        log.symlink_to(self.state / 'config.json')
        value = self.app.job(result['id'])
        self.assertIn('Cannot read the saved lifecycle diagnostic', value['output'])
        self.assertNotIn('model_providers', value['output'])

    def test_new_interrupted_profile_recovery_refuses_an_older_review(self):
        review, body = self.reviewed()
        (self.state / 'profile-preparation').mkdir()
        with patch.object(manager_lifecycle, 'launch') as launched, self.assertRaisesRegex(ValueError, 'interrupted profile'):
            self.app.lifecycle_apply('example', body, self.session)
        launched.assert_not_called()

    def test_terminal_write_failure_retains_confirmed_effect_and_prevents_replay(self):
        review, body = self.reviewed()
        actual = manager_jobs.atomic_json
        def record(path, value):
            if value.get('status') == 'succeeded':
                raise OSError('synthetic terminal storage failure')
            return actual(path, value)
        def launch(store, job, fd):
            with patch.object(operations.Service, 'run', return_value=None) as operation, \
                    patch.object(manager_jobs, 'atomic_json', side_effect=record), \
                    self.assertRaisesRegex(OSError, 'terminal storage'):
                manager_lifecycle.execute(store.root, job['id'], os.dup(fd))
            operation.assert_called_once()
        with patch.object(manager_lifecycle, 'launch', side_effect=launch):
            result = self.app.lifecycle_apply('example', body, self.session)
        self.assertEqual(result['status'], 'uncertain')
        self.assertEqual(result['steps'][0]['status'], 'completed')
        self.assertIn('terminal storage', result['recording_error'])
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Repeated a confirmed effect')):
            self.assertEqual(self.app.lifecycle_apply('example', body, self.session)['status'], 'uncertain')

    def test_unsafe_existing_log_keeps_its_bytes_and_reports_a_known_not_started_failure(self):
        review, body = self.reviewed()
        log = self.app.store.path / 'jobs' / f'{review["id"]}.log'
        log.write_text('Keep existing diagnostic bytes.')
        log.chmod(0o644)
        with patch.object(manager_lifecycle.subprocess, 'Popen') as started:
            result = self.app.lifecycle_apply('example', body, self.session)
        started.assert_not_called()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('private regular file', result['error'])
        self.assertIn('private regular file', result['output'])
        self.assertEqual(log.read_text(), 'Keep existing diagnostic bytes.')

    def test_lifecycle_acquisition_error_records_no_effect_failure_under_job_ownership(self):
        review, body = self.reviewed()
        def launch(store, job, fd):
            with patch.object(operation_locks, 'sandbox', side_effect=ValueError('synthetic unsafe lifecycle directory')), \
                    patch.object(operations.Service, 'run') as effect, \
                    self.assertRaisesRegex(ValueError, 'unsafe lifecycle'):
                manager_lifecycle.execute(store.root, job['id'], os.dup(fd))
            effect.assert_not_called()
        with patch.object(manager_lifecycle, 'launch', side_effect=launch):
            result = self.app.lifecycle_apply('example', body, self.session)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('unsafe lifecycle directory', result['error'])

    def test_activity_review(self):
        original, _ = self.reviewed('delete')
        self.assertIn('permission history', str(original['summary']))
        body = {'action':'delete', 'preserve_activity':True}
        updated = self.app.lifecycle_review('example', body, self.session)
        self.assertNotIn('permission history', str(updated['summary']))
        self.assertIn('permission history', str(updated['kept']))
        for change in ({'action':'stop'}, {'preserve_activity':'true'}):
            with self.assertRaises(ValueError):
                self.app.lifecycle_review('example', {**body, **change}, self.session)
        self.assertNotEqual(manager_lifecycle.digest(body),
                            manager_lifecycle.digest({**body, 'preserve_activity':False}))

        payload = {'review': updated['id'], 'instance': updated['instance'],
                   'invocation': secrets.token_hex(16), 'confirmation': 'example'}
        with patch.object(manager_lifecycle, 'launch'):
            job = self.app.lifecycle_apply('example', payload, self.session)
        self.assertTrue(job['preserve_activity'])
        self.assertIn('Activity saved', job['completion'])

    def test_delete_requires_named_confirmation_and_exact_retry_survives_deleted_state(self):
        review, body = self.reviewed('delete')
        self.assertIn('saved conversations', review['summary'][0])
        with self.assertRaisesRegex(ValueError, 'exact sandbox name'):
            self.app.lifecycle_apply('example', {**body, 'confirmation': ''}, self.session)
        with patch.object(manager_lifecycle, 'launch') as launch:
            first = self.app.lifecycle_apply('example', body, self.session)
            second = self.app.lifecycle_apply('example', body, self.session)
        self.assertEqual(first, second)
        self.assertNotIn('preserve_activity', first)
        self.assertEqual(launch.call_count, 1)
        shutil.rmtree(self.state)
        self.assertEqual(self.app.lifecycle_apply('example', body, 'fresh paired session')['id'], first['id'])
        with self.assertRaisesRegex(ValueError, 'already been submitted'):
            self.app.lifecycle_apply('example', {**body, 'invocation': secrets.token_hex(16)}, self.session)

    def test_prefork_failure_is_recorded_before_ownership_release(self):
        review, body = self.reviewed()
        with patch.object(manager_lifecycle.subprocess, 'Popen', side_effect=OSError('synthetic fork unavailable')):
            result = self.app.lifecycle_apply('example', body, self.session)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('No operation input', result['error'])
        self.assertIn('synthetic fork unavailable', result['error'])
        self.assertEqual(self.app.job(result['id'])['status'], 'failed')

    def test_mutation_and_final_receipt_remain_under_both_owners_and_drafts_survive(self):
        review, body = self.reviewed()
        draft = self.app.store.save_draft(secrets.token_hex(16), name='example', instance=review['instance'],
            revision=0, sections=[{'section': 'resources', 'values': {'memory': '8g'}}])
        actual = manager_jobs.publish
        def publish(store, key, value, **kwargs):
            self.assertTrue(operation_locks.in_use('example'))
            return actual(store, key, value, **kwargs)
        def launch(store, job, fd):
            def run(service, command, log):
                self.assertEqual(command, ['down', 'example'])
                self.assertTrue(operation_locks.in_use('example'))
            with patch.object(operations.Service, 'run', autospec=True, side_effect=run), \
                    patch.object(manager_jobs, 'publish', side_effect=publish):
                manager_lifecycle.execute(store.root, job['id'], os.dup(fd))
        with patch.object(manager_lifecycle, 'launch', side_effect=launch):
            result = self.app.lifecycle_apply('example', body, self.session)
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['steps'][0]['status'], 'completed')
        self.assertFalse(operation_locks.in_use('example'))
        self.assertEqual(self.app.draft(draft['id']), draft)

    def test_worker_rechecks_generation_and_retains_actual_failure(self):
        review, body = self.reviewed()
        def launch(store, job, fd):
            (self.state / '.manager-instance').write_text(json.dumps(secrets.token_hex(16)))
            with self.assertRaisesRegex(ValueError, 'instance changed'):
                manager_lifecycle.execute(store.root, job['id'], os.dup(fd))
        with patch.object(manager_lifecycle, 'launch', side_effect=launch), patch.object(operations.Service, 'run') as operation:
            result = self.app.lifecycle_apply('example', body, self.session)
        operation.assert_not_called()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('instance changed', result['error'])

    def run_detached(self, *, kill_supervisor=False, lose_ack=False):
        review, body = self.reviewed()
        os.mkfifo(self.root / 'release.fifo')
        if kill_supervisor:
            (self.root / 'spawn-leaf').touch()
        helper = Path(__file__).with_name('manager_lifecycle_process.py').resolve()
        original = host_platform.python_command
        processes = []
        popen = subprocess.Popen
        def command(module, *args):
            return [sys.executable, str(helper), *args] if module == 'ai_sandbox_factory.manager_lifecycle' else original(module, *args)
        def launch(*args, **kwargs):
            process = popen(*args, **kwargs)
            processes.append(process)
            if lose_ack:
                class LostAck:
                    def __init__(self, pipe): self.pipe = pipe
                    def write(self, value): return self.pipe.write(value)
                    def close(inner):
                        inner.pipe.close()
                        wait_for(lambda: (self.root / 'entered').exists(), 'Worker did not receive the startup handoff')
                        raise OSError('synthetic lifecycle acknowledgement lost after handoff')
                process.stdin = LostAck(process.stdin)
            return process
        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while not predicate():
                if time.monotonic() >= deadline:
                    self.fail(message + ': ' + (self.app.store.path / 'jobs' / f'{review["id"]}.log').read_text(errors='replace'))
                time.sleep(.02)
        try:
            with patch.object(host_platform, 'python_command', side_effect=command), \
                    patch.object(manager_lifecycle.subprocess, 'Popen', side_effect=launch):
                job = self.app.lifecycle_apply('example', body, self.session)
            if lose_ack:
                self.assertIn('acknowledgement lost', job['dispatch_warning'])
            wait_for(lambda: (self.root / 'entered').exists(), 'Detached worker never reached the controlled effect')
            reopened = manager_application.Application(self.root)
            self.addCleanup(reopened.close)
            self.assertTrue(operation_locks.in_use('example'))
            self.assertEqual(reopened.job(job['id'])['status'], 'running')
            self.assertEqual(reopened.lifecycle_apply('example', body, 'new session')['id'], job['id'])
            if kill_supervisor:
                processes[0].kill()
                processes[0].wait(20)
                self.assertTrue(operation_locks.in_use('example'))
                self.assertEqual(reopened.job(job['id'])['status'], 'running')
            with (self.root / 'release.fifo').open('wb', buffering=0) as gate:
                gate.write(b'1')
            if kill_supervisor:
                wait_for(lambda: reopened.job(job['id'])['status'] == 'uncertain', 'Interrupted operation did not retain uncertainty after the child released ownership')
                self.assertTrue((self.root / 'leaf-completed').exists())
                self.assertEqual(reopened.job(job['id'])['steps'][0]['status'], 'uncertain')
                with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Repeated uncertain work')):
                    self.assertEqual(reopened.lifecycle_apply('example', body, 'new session')['status'], 'uncertain')
            else:
                wait_for(lambda: reopened.job(job['id'])['status'] == 'succeeded', 'Worker did not publish its terminal receipt')
                self.assertEqual(processes[0].wait(20), 0)
                self.assertEqual((self.root / 'mutations').read_text(), 'down\n')
                self.assertNotIn('dispatch_warning', reopened.job(job['id']))
        finally:
            for process in processes:
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    self.assertTrue(host_platform.stop_process_group(process), 'Owned fixture process group did not stop')
                    process.wait(timeout=20)

    def test_actual_detached_worker_keeps_ownership_through_parent_return_and_restart(self):
        self.run_detached()

    def test_supervisor_death_keeps_finite_child_owned_then_retains_uncertain_steps_without_replay(self):
        self.run_detached(kill_supervisor=True)

    def test_post_handoff_acknowledgement_loss_keeps_live_worker_and_one_result(self):
        self.run_detached(lose_ack=True)


class OpenEditor(TestCase):
    setUp = Lifecycle.setUp
    reviewed = Lifecycle.reviewed

    def opened(self, *, ready=True):
        review, body = self.reviewed('open')
        code = secrets.token_urlsafe(32)
        def open_editor(config, state, archive=None, background=False, open_tab=True):
            self.assertTrue(background)
            self.assertFalse(open_tab)
            self.assertTrue(operation_locks.in_use('example'))
            print('Sandbox toolbar: http://127.0.0.1:9876/#pair=' + code)
        def launch(store, job, fd):
            with patch.object(operations.Service, 'start', return_value=None), \
                    patch.object(manager_lifecycle.browser_shell, 'open_editor', side_effect=open_editor), \
                    patch.object(manager_lifecycle.sandbox, 'inspect', return_value={'Id': 'synthetic-editor-container', 'State': {'Running': True}}), \
                    patch.object(manager_lifecycle.browser_editor, 'runtime', return_value={'container': 'synthetic-editor-container'} if ready else None):
                if ready:
                    manager_lifecycle.execute(store.root, job['id'], os.dup(fd))
                else:
                    with self.assertRaisesRegex(ValueError, 'confirm readiness'):
                        manager_lifecycle.execute(store.root, job['id'], os.dup(fd))
        with patch.object(manager_lifecycle, 'launch', side_effect=launch):
            result = self.app.lifecycle_apply('example', body, self.session)
        self.assertFalse(code in json.dumps(self.app.store.list('jobs')), 'An editor pairing code was persisted in job history')
        self.assertNotIn('editor_container', result)
        return result

    def test_ready_editor_uses_existing_owners_and_issues_fresh_unpersisted_links(self):
        job = self.opened()
        self.assertEqual(job['status'], 'succeeded')
        self.assertTrue(job['editor_ready'])
        self.assertTrue(all(step['status'] == 'completed' for step in job['steps']))
        replies = ['http://127.0.0.1:9876/#pair=' + secrets.token_urlsafe(32) for _ in range(2)]
        with patch.object(manager_lifecycle.sandbox, 'inspect', return_value={'Id': 'synthetic-editor-container', 'State': {'Running': True}}), \
                patch.object(manager_lifecycle.browser_editor, 'runtime', return_value={'container': 'synthetic-editor-container'}), \
                patch.object(manager_lifecycle.browser_shell, 'origin', return_value='http://127.0.0.1:9876'), \
                patch.object(manager_lifecycle.browser_shell, 'control', side_effect=replies):
            self.assertNotEqual(self.app.editor_link(job['id'])['url'], self.app.editor_link(job['id'])['url'])
        stored = json.dumps(self.app.store.list('jobs'))
        self.assertFalse(any(value in stored for value in replies), 'A fresh pairing link was persisted')
        self.assertFalse(operation_locks.in_use('example'))

    def test_terminal_preference_and_changed_editor_review_do_not_override_user_choice(self):
        from ai_sandbox_factory.sandbox_options import write_json
        review, body = self.reviewed('open')
        write_json(self.state / 'editor.json', {'mode': 'pi'})
        with patch.object(manager_lifecycle, 'launch') as launched:
            with self.assertRaisesRegex(ValueError, 'preferences changed'):
                self.app.lifecycle_apply('example', body, self.session)
            with self.assertRaisesRegex(ValueError, 'terminal client'):
                self.reviewed('open')
        launched.assert_not_called()

    def test_missing_ready_editor_does_not_claim_success_or_issue_a_link(self):
        result = self.opened(ready=False)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual([step['status'] for step in result['steps']], ['completed', 'failed'])
        with self.assertRaisesRegex(ValueError, 'no ready browser editor'):
            self.app.editor_link(result['id'])

    def test_replaced_container_and_unverified_toolbar_origin_cannot_receive_an_old_link(self):
        result = self.opened()
        with patch.object(manager_lifecycle.sandbox, 'inspect', return_value={'Id': 'new-container', 'State': {'Running': True}}), \
                patch.object(manager_lifecycle.browser_editor, 'runtime', return_value={'container': 'new-container'}), \
                patch.object(manager_lifecycle.browser_shell, 'control') as pair:
            with self.assertRaisesRegex(ValueError, 'no longer ready'):
                self.app.editor_link(result['id'])
            pair.assert_not_called()
        with patch.object(manager_lifecycle.sandbox, 'inspect', return_value={'Id': 'synthetic-editor-container', 'State': {'Running': True}}), \
                patch.object(manager_lifecycle.browser_editor, 'runtime', return_value={'container': 'synthetic-editor-container'}), \
                patch.object(manager_lifecycle.browser_shell, 'origin', return_value='http://127.0.0.1:9876'), \
                patch.object(manager_lifecycle.browser_shell, 'control', return_value='http://unrelated.example/#pair=' + secrets.token_urlsafe(32)):
            with self.assertRaisesRegex(ValueError, 'unexpected pairing address'):
                self.app.editor_link(result['id'])

    def test_link_respects_current_client_choice_and_root_identity(self):
        result = self.opened()
        from ai_sandbox_factory.sandbox_options import write_json
        write_json(self.state / 'editor.json', {'mode': 'pi'})
        with patch.object(manager_lifecycle.browser_shell, 'control') as pair:
            with self.assertRaisesRegex(ValueError, 'now uses a terminal'):
                self.app.editor_link(result['id'])
            job = self.app.store.get('jobs', result['id'])
            job['root'] = secrets.token_hex(16)
            self.app.store.put('jobs', result['id'], job)
            with self.assertRaisesRegex(ValueError, 'another Factory state root'):
                self.app.editor_link(result['id'])
        pair.assert_not_called()

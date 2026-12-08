"""Web admission and source-owned terminal receipts survive transport and parent loss."""
from contextlib import contextmanager, nullcontext
import copy
import json
import os
import signal
import time
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from ai_sandbox_factory import (manager_application, manager_jobs, operation_locks, operations,
                                runtime_context, sandbox, settings_batch, settings_jobs, settings_plan, host_platform)
from ai_sandbox_factory.manager_store import atomic_json
from ai_sandbox_factory.sandbox_options import write_json
from test_manager import ManagerFixture


class ManagerJobs(ManagerFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.session = 'synthetic-private-session'
        self.preview_patch = patch.object(operations.Service, 'preview_settings',
            side_effect=lambda name, changes: {'revision': settings_plan.revision(self.state),
                'notes': ['Save settings'], 'runtime_effect': 'none'})
        self.preview_patch.start()
        self.addCleanup(self.preview_patch.stop)

    def reviewed(self):
        generation = self.generation()
        review = self.app.preview('example', {'instance': generation,
            'sections': [{'section': 'resources', 'values': {'memory': '8g'}}]}, self.session)
        return {'review': review['id'], 'invocation': secrets.token_hex(16), 'instance': generation}

    def admitted(self):
        body = self.reviewed()
        with patch.object(settings_jobs, 'start_job'):
            self.app.apply('example', body, self.session)
        saved = self.app.store.get('reviews', body['review'])
        plan = copy.deepcopy(saved['plan'])
        plan['manager_job'] = body['review']
        return body, saved, plan

    def test_exact_retry_returns_original_during_owned_dispatch_and_after_deletion(self):
        body = self.reviewed()
        entered, release = threading.Event(), threading.Event()
        outcomes = []
        def dispatch(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(10), 'test did not release the owned dispatch gate')
        def submit():
            try:
                outcomes.append(self.app.apply('example', body, self.session))
            except BaseException as error:
                outcomes.append(error)
        with patch.object(settings_jobs, 'start_job', side_effect=dispatch) as launch:
            thread = threading.Thread(target=submit)
            thread.start()
            try:
                self.assertTrue(entered.wait(10), 'admission never reached dispatch')
                duplicate = self.app.apply('example', body, self.session)
                self.assertEqual(duplicate['id'], body['review'])
                with self.assertRaisesRegex(ValueError, 'consumed|submitted'):
                    self.app.apply('example', {**body, 'invocation': secrets.token_hex(16)}, self.session)
            finally:
                release.set()
                thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(launch.call_count, 1)
        self.assertEqual(outcomes[0]['id'], body['review'])
        shutil.rmtree(self.state)
        # Re-pairing may read the existing result; it grants no new execution.
        self.assertEqual(self.app.apply('example', body, 'new-paired-session')['id'], body['review'])
        with self.assertRaises(ValueError):
            self.app.apply('example', {**body, 'instance': secrets.token_hex(16)}, self.session)

    def test_crash_after_admission_is_uncertain_and_never_replayed(self):
        body = self.reviewed()
        before = (self.state / 'config.json').read_bytes()
        with patch.object(settings_jobs, 'start_job', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.app.apply('example', body, self.session)
        interrupted = self.app.job(body['review'])
        self.assertEqual(interrupted['status'], 'uncertain')
        with patch.object(settings_jobs, 'start_job') as launch:
            self.assertEqual(self.app.apply('example', body, self.session)['status'], 'uncertain')
        launch.assert_not_called()
        self.assertEqual((self.state / 'config.json').read_bytes(), before)

    def test_review_session_revision_and_instance_are_enforced_before_admission(self):
        body = self.reviewed()
        with self.assertRaisesRegex(ValueError, 'session'):
            self.app.apply('example', body, 'another-session')
        changed = {**self.config, 'memory': '12g'}
        write_json(self.state / 'config.json', changed)
        with self.assertRaises(ValueError):
            self.app.apply('example', body, self.session)
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_changed_or_downgraded_worker_is_rejected_before_profile_recovery(self):
        body, saved, plan = self.admitted()
        tampered = copy.deepcopy(plan)
        tampered['changes']['memory'] = '64g'
        with patch.object(sandbox, 'recover_profile') as recover:
            with self.assertRaisesRegex(ValueError, 'reviewed operation'):
                settings_batch.execute(self.state, tampered, saved['revision'], body['review'], 0,
                                       manager_job=body['review'])
            with self.assertRaisesRegex(ValueError, 'independently admitted'):
                settings_batch.execute(self.state, plan, saved['revision'], body['review'], 0)
        recover.assert_not_called()

    def execute(self, body, saved, plan):
        def apply(config, state, actual, **kwargs):
            write_json(state / 'config.json', {**config, 'memory': actual['changes']['memory']})
        with settings_jobs.claim_slot(self.state) as slot, \
                patch.object(settings_batch, 'apply_configuration', side_effect=apply), \
                patch.object(runtime_context, 'applied', side_effect=lambda *args, **kwargs: nullcontext()):
            return settings_batch.execute(self.state, plan, saved['revision'], body['review'], slot,
                                          manager_job=body['review'])

    def test_real_batch_owner_publishes_canonical_result_before_release_and_survives_deletion(self):
        body, saved, plan = self.admitted()
        receipt = self.execute(body, saved, plan)
        self.assertEqual(receipt['status'], 'succeeded')
        self.assertEqual(self.app.job(body['review'])['steps'][0]['status'], 'completed')
        self.assertEqual(json.loads((self.state / 'config.json').read_text())['memory'], '8g')
        shutil.rmtree(self.state)
        self.assertEqual(self.app.job(body['review'])['status'], 'succeeded')
        stale = manager_jobs.publish(self.app.store, body['review'], {'status': 'failed', 'error': 'stale parent'})
        self.assertEqual(stale['status'], 'succeeded')

    def test_failed_root_publication_keeps_completed_step_and_never_repeats_it(self):
        body, saved, plan = self.admitted()
        failed = False
        def publish(path, value):
            nonlocal failed
            if not failed and value.get('steps') and value['steps'][0]['status'] == 'completed':
                failed = True
                raise OSError('synthetic receipt write failure')
            atomic_json(path, value)
        with patch.object(manager_jobs, 'atomic_json', side_effect=publish):
            with self.assertRaisesRegex(ValueError, 'completed'):
                self.execute(body, saved, plan)
        outcome = self.app.job(body['review'])
        self.assertEqual(outcome['status'], 'failed')
        self.assertEqual(outcome['steps'][0]['status'], 'completed')
        self.assertEqual(json.loads((self.state / 'config.json').read_text())['memory'], '8g')
        with patch.object(settings_jobs, 'start_job') as launch:
            self.app.apply('example', body, self.session)
        launch.assert_not_called()

    def test_detached_batch_finishes_root_result_when_waiting_parent_is_killed(self):
        body = self.reviewed()
        fifo = self.root / 'release.fifo'
        os.mkfifo(fifo)
        helper = Path(__file__).with_name('manager_job_process.py').resolve()
        original = host_platform.python_command
        def command(module, *args):
            if module == 'ai_sandbox_factory.browser_shell':
                return [sys.executable, str(helper), 'worker', *args]
            return original(module, *args)
        worker = None
        def wait_for(predicate, label):
            deadline = time.monotonic() + 20
            while not predicate():
                if time.monotonic() >= deadline:
                    self.fail(f'{label}: ' + settings_jobs.diagnostic_output(self.state))
                time.sleep(.02)
        try:
            with patch.object(host_platform, 'python_command', side_effect=command):
                self.app.apply('example', body, self.session)
            wait_for(lambda: (self.root / 'worker.pid').exists(), 'worker did not start')
            worker = int((self.root / 'worker.pid').read_text())
            wait_for(lambda: (self.root / 'batch-entered').exists(), 'batch child did not enter its effect')
            running = self.app.job(body['review'])
            self.assertEqual(running['status'], 'running')
            os.kill(worker, signal.SIGKILL)
            # The actual batch child still owns the inherited lifecycle/slot.
            self.assertEqual(self.app.job(body['review'])['status'], 'running')
            with fifo.open('wb', buffering=0) as release:
                release.write(b'1')
            wait_for(lambda: self.app.job(body['review'])['status'] == 'succeeded', 'batch child did not finalize the root result')
            self.assertEqual(self.app.job(body['review'])['steps'][0]['status'], 'completed')
            shutil.rmtree(self.state)
            self.assertEqual(self.app.job(body['review'])['status'], 'succeeded')
        finally:
            if worker:
                try:
                    os.killpg(worker, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_observation_reloads_progress_after_ownership_so_completed_steps_are_retained(self):
        body, saved, plan = self.admitted()
        original = settings_jobs.claim_slot
        @contextmanager
        def slot(state):
            with original(state) as fd:
                manager_jobs.publish(self.app.store, body['review'], {'status': 'running', 'steps': [
                    {'id': 'configuration', 'label': 'Apply settings', 'status': 'completed'},
                    {'id': 'packages', 'label': 'Install packages', 'status': 'running'}]})
                yield fd
        with patch.object(settings_jobs, 'claim_slot', side_effect=slot):
            result = self.app.job(body['review'])
        self.assertEqual(result['status'], 'uncertain')
        self.assertEqual([step['status'] for step in result['steps']], ['completed', 'uncertain'])

    def test_persistent_local_receipt_failure_keeps_completed_effect_in_root_receipt(self):
        body, saved, plan = self.admitted()
        # execute imports its durable writer locally; patch only that owner,
        # never standard library factories or the root receipt writer.
        from ai_sandbox_factory import request_access
        actual = request_access._write
        def write(path, value):
            if Path(path) == settings_batch.receipt_path(self.state, body['review']) and value.get('steps') and value['steps'][0]['status'] == 'completed':
                raise OSError('synthetic persistent local receipt failure')
            actual(path, value)
        with patch.object(request_access, '_write', side_effect=write):
            with self.assertRaisesRegex(ValueError, 'completed|receipt'):
                self.execute(body, saved, plan)
        result = self.app.job(body['review'])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['steps'][0]['status'], 'completed')
        self.assertIn('receipt', result['recording_error'])

    def test_worker_instance_reader_rejects_symlink_and_store_lock_is_reentrant(self):
        body, saved, plan = self.admitted()
        marker = self.state / '.manager-instance'
        target = self.root / 'marker-copy'
        target.write_bytes(marker.read_bytes())
        marker.unlink()
        marker.symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'instance marker'):
            manager_jobs.verify(self.state, body['review'], plan, saved['revision'])
        with self.app.store.locked():
            self.assertEqual(self.app.store.get('jobs', body['review'])['id'], body['review'])

    def test_matching_local_terminal_proof_is_adopted_after_lost_root_write(self):
        body, saved, plan = self.admitted()
        self.execute(body, saved, plan)
        job = self.app.store.get('jobs', body['review'])
        job.update(status='running', steps=[{'id': 'configuration', 'label': 'Apply settings', 'status': 'running'}])
        # Model the crash window after the exact local terminal receipt but
        # before its root replacement; the observer must use that bound proof.
        self.app.store.put('jobs', body['review'], job)
        recovered = self.app.job(body['review'])
        self.assertEqual(recovered['status'], 'succeeded')
        self.assertEqual(recovered['steps'][0]['status'], 'completed')

    def test_old_job_observation_does_not_initialize_same_name_replacement_slot(self):
        body, saved, plan = self.admitted()
        shutil.rmtree(self.state)
        self.state.mkdir()
        write_json(self.state / 'config.json', self.config)
        (self.state / 'allowlist.txt').write_text('new.example:443\n')
        self.assertNotEqual(self.generation(), body['instance'])
        self.assertFalse((self.state / 'browser-controls').exists())
        self.assertEqual(self.app.job(body['review'])['status'], 'uncertain')
        self.assertFalse((self.state / 'browser-controls').exists())

    def test_dispatch_warning_and_stale_parent_cannot_corrupt_success(self):
        body, saved, plan = self.admitted()
        key = body['review']
        manager_jobs.dispatch_error(self.app.store, key, OSError('lost stdin acknowledgement'))
        self.assertIn('dispatch_warning', self.app.store.get('jobs', key))
        manager_jobs.publish(self.app.store, key, {'status': 'running'})
        parent = manager_jobs.publish(self.app.store, key, {'status': 'failed', 'error': 'stale parent'}, expected=('admitted',))
        self.assertEqual(parent['status'], 'running')
        done = manager_jobs.publish(self.app.store, key, {'status': 'succeeded'})
        self.assertNotIn('error', done)
        self.assertNotIn('dispatch_warning', done)

    def test_mixed_authority_is_rejected_without_settling_prepared_agent_request(self):
        from ai_sandbox_factory import settings_requests
        body, saved, plan = self.admitted()
        key = body['review']
        binding = {'id': secrets.token_hex(16), 'job': key, 'instance': secrets.token_hex(16), 'hash': 'synthetic-hash'}
        request_dir = self.state / 'settings-requests'
        request_dir.mkdir()
        receipt = {'binding': binding, 'state': 'prepared', 'revision': saved['revision'], 'intents': [],
                   'operation_digest': settings_requests.operation_digest({'memory': '8g'})}
        write_json(request_dir / 'job.json', receipt)
        path = settings_jobs.directory(self.state)
        request = {'operation': 'update', 'settings_request': binding}
        write_json(path / 'request.json', {**request, 'manager_job': key})
        write_json(path / 'changes.json', {'memory': '8g'})
        slot_job = {'id': key, 'request_id': binding['id'], 'title': 'Synthetic dual input', 'status': 'running'}
        write_json(path / 'job.json', slot_job)
        (path / 'job.log').write_text('')
        before = (request_dir / 'job.json').read_bytes()
        with settings_jobs.claim_slot(self.state) as fd:
            returned = settings_jobs.run_job(self.state, saved['revision'], os.dup(fd), manager_job=key)
        self.assertIsNone(returned)
        self.assertEqual((request_dir / 'job.json').read_bytes(), before)
        # The normal request worker still records its exact prepared result
        # and hands settlement back to its post-lock caller.
        write_json(path / 'request.json', request)
        write_json(path / 'job.json', slot_job)
        with settings_jobs.claim_slot(self.state) as fd, patch.object(settings_jobs.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            returned = settings_jobs.run_job(self.state, saved['revision'], os.dup(fd))
        self.assertEqual(returned, binding)
        self.assertEqual(json.loads((request_dir / 'job.json').read_text())['state'], 'applied')

    def test_parent_adopts_bound_terminal_result_after_batch_dies_between_receipt_writes(self):
        body = self.reviewed()
        (self.root / 'pause-terminal').touch()
        os.mkfifo(self.root / 'release.fifo')
        os.mkfifo(self.root / 'terminal-release.fifo')
        helper = Path(__file__).with_name('manager_job_process.py').resolve()
        original = host_platform.python_command
        def command(module, *args):
            return ([sys.executable, str(helper), 'worker', *args] if module == 'ai_sandbox_factory.browser_shell'
                    else original(module, *args))
        def wait_for(predicate, label):
            deadline = time.monotonic() + 20
            while not predicate():
                if time.monotonic() >= deadline:
                    self.fail(label + ': ' + settings_jobs.diagnostic_output(self.state))
                time.sleep(.02)
        worker = None
        try:
            with patch.object(host_platform, 'python_command', side_effect=command):
                self.app.apply('example', body, self.session)
            wait_for(lambda: (self.root / 'batch-entered').exists(), 'batch did not reach effect')
            worker = int((self.root / 'worker.pid').read_text())
            with (self.root / 'release.fifo').open('wb', buffering=0) as gate:
                gate.write(b'1')
            wait_for(lambda: (self.root / 'terminal-local-ready').exists(), 'child did not save its exact local terminal receipt')
            child = int((self.root / 'terminal-local-ready').read_text())
            os.kill(child, signal.SIGKILL)
            wait_for(lambda: self.app.job(body['review'])['status'] == 'succeeded', 'waiting parent did not adopt verified terminal proof')
            self.assertEqual(self.app.job(body['review'])['steps'][0]['status'], 'completed')
            self.assertEqual(json.loads((self.state / 'config.json').read_text())['memory'], '8g')
        finally:
            if worker:
                try:
                    os.killpg(worker, signal.SIGKILL)
                except ProcessLookupError:
                    pass

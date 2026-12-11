"""Native web decisions use the real receiver and sole request-delivery owner."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import secrets
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from ai_sandbox_factory import (manager_application, manager_jobs, manager_requests,
                                operation_locks, request_access, settings_jobs, settings_requests, host_platform)
from ai_sandbox_factory.sandbox_options import write_json
from ai_sandbox_factory.containers.dev.shared import request_contract as contract
import test_settings_requests as request_fixture


class ManagerRequests(TestCase):
    submit = request_fixture.HostRequests.submit

    def setUp(self):
        request_fixture.HostRequests.setUp(self)
        self.web = manager_application.Application(self.root)
        self.addCleanup(self.web.close)
        self.session = 'synthetic-browser-session'

    def reviewed(self):
        key = self.submit()
        view = self.web.request_review('example', {'id': key}, self.session)
        return key, view, {'review': view['id'], 'invocation': secrets.token_hex(16),
                           'instance': view['instance'], 'decision': 'approve'}

    def test_available_request_confirms_after_release_and_retries_after_state_loss(self):
        self.config['network'] = 'unrestricted'
        write_json(self.state / 'config.json', self.config)
        key, view, decision = self.reviewed()
        draft = self.web.store.save_draft(secrets.token_hex(16), name='example', instance=view['instance'],
                                         revision=0, sections=[{'section': 'resources', 'values': {'memory': '8g'}}])
        actual = settings_requests._settle
        def publish(publication):
            self.assertFalse(operation_locks.in_use('example'))
            self.assertFalse(settings_jobs.locked(settings_jobs.directory(self.state) / 'job.lock'))
            return actual(publication)
        with patch.object(settings_requests, '_settle', side_effect=publish) as finalizer:
            job = self.web.request_decide('example', decision, self.session)
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['delivery'], 'delivered')
        self.assertEqual(job['request_state'], 'already_satisfied')
        self.assertEqual(finalizer.call_count, 1)
        self.assertEqual(self.web.draft(draft['id']), draft)
        self.assertFalse(self.token in json.dumps(view), 'A request review exposed an enrollment credential')
        (self.state / 'config.json').unlink()
        with patch.object(settings_requests.Requests, 'approve', side_effect=AssertionError('A retry re-executed approval')):
            self.assertEqual(self.web.request_decide('example', decision, 'new-paired-session')['id'], job['id'])

    def started(self):
        key, view, decision = self.reviewed()
        def start(state, plan, **values):
            self.assertTrue(operation_locks.in_use('example'))
            self.assertTrue(settings_jobs.locked(settings_jobs.directory(state) / 'job.lock'))
            return {'id': values['identifier'], 'status': 'running'}
        with patch.object(settings_jobs, 'start_job', side_effect=start) as launched:
            job = self.web.request_decide('example', decision, self.session)
        self.assertEqual(job['status'], 'running')
        self.assertNotIn('manager_job', launched.call_args.kwargs)
        return key, decision, job, launched.call_args.kwargs['request_binding']

    def complete(self, job, binding):
        with operation_locks.sandbox('example', 'finish the fixture request for'), settings_jobs.claim_slot(self.state):
            settings_requests.completed(self.state, binding, {'id': job['id'], 'status': 'succeeded',
                'steps': [{'id': 'configuration', 'label': 'Apply settings', 'status': 'completed'}]})

    def test_execution_and_agent_delivery_remain_separate_and_owner_alone_publishes(self):
        key, decision, job, binding = self.started()
        self.complete(job, binding)
        execution = self.web.job(job['id'])
        self.assertEqual(execution['status'], 'succeeded')
        self.assertEqual(execution['delivery'], 'pending')
        self.assertEqual(self.store.get(self.instance)['state'], 'applying')
        settings_requests.finish(self.state, binding, strict=True)
        self.assertEqual(self.store.get(self.instance)['state'], 'applied')
        self.assertEqual(self.web.job(job['id'])['delivery'], 'delivered')

    def test_root_mirror_failure_does_not_block_authoritative_result_or_agent_delivery(self):
        key, decision, job, binding = self.started()
        with patch.object(manager_jobs, 'publish', side_effect=OSError('synthetic root mirror full')):
            self.complete(job, binding)
        receipt = json.loads((self.state / 'settings-requests/job.json').read_text())
        self.assertEqual(receipt['state'], 'applied')
        settings_requests.finish(self.state, binding, strict=True)
        self.assertEqual(self.store.get(self.instance)['state'], 'applied')
        self.assertEqual(self.web.job(job['id'])['status'], 'succeeded')

    def test_delivery_tracking_failure_does_not_misreport_receiver_success_and_status_reconciles(self):
        key, decision, job, binding = self.started()
        self.complete(job, binding)
        with patch.object(manager_requests, 'atomic_json', side_effect=OSError('synthetic delivery record full')):
            settings_requests.finish(self.state, binding, strict=True)
        self.assertEqual(self.store.get(self.instance)['state'], 'applied')
        self.assertEqual(self.web.store.get('jobs', job['id'])['delivery'], 'pending')
        self.assertEqual(self.web.request_status('example', key)['state'], 'applied')
        self.assertEqual(self.web.job(job['id'])['delivery'], 'delivered')

    def test_claim_and_worker_launch_failures_have_retained_deterministic_results(self):
        for phase in ('claim', 'launch'):
            with self.subTest(phase=phase):
                if self.store.get(self.instance) and self.store.get(self.instance)['state'] == 'pending':
                    self.requests.reject('example', self.store.get(self.instance)['id'])
                key, view, decision = self.reviewed()
                original = self.control.side_effect
                def control(config, root, value, **kwargs):
                    if phase == 'claim' and value['operation'] == 'claim':
                        raise ValueError('synthetic claim unavailable')
                    return self.receiver.control(value)
                self.control.side_effect = control
                try:
                    with patch.object(settings_jobs, 'start_job', side_effect=OSError('synthetic launch unavailable')):
                        job = self.web.request_decide('example', decision, self.session)
                finally:
                    self.control.side_effect = original
                self.assertEqual(job['status'], 'failed')
                self.assertIn(phase, job['error'])
                with patch.object(settings_requests.Requests, 'approve', side_effect=AssertionError('Retried a failed decision')):
                    self.assertEqual(self.web.request_decide('example', decision, self.session)['id'], job['id'])

    def test_factory_instance_drift_and_other_session_cannot_decide_review(self):
        key, view, decision = self.reviewed()
        with self.assertRaisesRegex(ValueError, 'session'):
            self.web.request_decide('example', decision, 'another-session')
        (self.state / '.manager-instance').unlink()
        self.web.instance(self.state)
        with self.assertRaisesRegex(ValueError, 'instance changed'):
            self.web.request_decide('example', decision, self.session)
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        self.assertEqual(self.web.store.list('jobs'), [])

    def test_rejection_releases_lifecycle_and_preserves_manual_draft(self):
        key, view, decision = self.reviewed()
        decision['decision'] = 'reject'
        original = self.control.side_effect
        def control(config, root, value, **kwargs):
            if value['operation'] == 'reject':
                self.assertFalse(operation_locks.in_use('example'))
            return self.receiver.control(value)
        self.control.side_effect = control
        try:
            job = self.web.request_decide('example', decision, self.session)
        finally:
            self.control.side_effect = original
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['request_state'], 'rejected')
        self.assertEqual(job['delivery'], 'delivered')
        self.assertEqual(self.store.get(self.instance)['state'], 'rejected')

    def test_delivery_failure_preserves_cause_and_later_owner_recovery_clears_it(self):
        key, decision, job, binding = self.started()
        self.complete(job, binding)
        original = self.control.side_effect
        def control(config, root, frame, **kwargs):
            if frame['operation'] == 'settle':
                raise ValueError('Synthetic receiver connection refused on publication')
            return self.receiver.control(frame)
        self.control.side_effect = control
        try:
            with self.assertRaisesRegex(ValueError, 'connection refused'):
                settings_requests.finish(self.state, binding, strict=True)
        finally:
            self.control.side_effect = original
        current = self.web.job(job['id'])
        self.assertEqual(current['status'], 'succeeded')
        self.assertEqual(current['delivery'], 'unconfirmed')
        self.assertIn('connection refused', current['delivery_error'])
        self.assertEqual(self.web.request_status('example', key)['state'], 'applied')
        delivered = self.web.job(job['id'])
        self.assertEqual(delivered['delivery'], 'delivered')
        self.assertNotIn('delivery_error', delivered)

    def test_live_rejection_is_not_marked_uncertain_during_post_lock_receiver_wait(self):
        key, view, decision = self.reviewed()
        decision['decision'] = 'reject'
        entered, release = Event(), Event()
        outcomes = []
        original = self.control.side_effect
        def control(config, root, frame, **kwargs):
            if frame['operation'] == 'reject':
                entered.set()
                if not release.wait(10):
                    raise AssertionError('test did not release the rejection reply gate')
            return self.receiver.control(frame)
        def reject():
            try:
                outcomes.append(self.web.request_decide('example', decision, self.session))
            except BaseException as error:
                outcomes.append(error)
        self.control.side_effect = control
        thread = Thread(target=reject)
        thread.start()
        try:
            self.assertTrue(entered.wait(10), 'rejection never reached its post-lock receiver call')
            self.assertFalse(operation_locks.in_use('example'))
            self.assertEqual(self.web.jobs()[0]['status'], 'admitted')
        finally:
            release.set()
            thread.join(10)
            self.control.side_effect = original
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes[0]['status'], 'succeeded')
        self.assertEqual(self.web.jobs()[0]['delivery'], 'delivered')

    def test_lost_rejection_reply_is_reconciled_from_exact_receiver_status_without_resend(self):
        key, view, decision = self.reviewed()
        decision['decision'] = 'reject'
        original = self.control.side_effect
        def control(config, root, frame, **kwargs):
            value = self.receiver.control(frame)
            if frame['operation'] == 'reject':
                raise OSError('synthetic reply lost after receiver committed rejection')
            return value
        self.control.side_effect = control
        try:
            admitted = self.web.request_decide('example', decision, self.session)
        finally:
            self.control.side_effect = original
        self.assertEqual(self.store.get(self.instance)['state'], 'rejected')
        self.assertEqual(self.web.job(admitted['id'])['status'], 'uncertain')
        with patch.object(settings_requests.Requests, 'reject', side_effect=AssertionError('repeated rejection')):
            self.assertEqual(self.web.request_status('example', key)['state'], 'rejected')
            result = self.web.request_decide('example', decision, self.session)
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['delivery'], 'delivered')

    def test_post_handoff_ack_loss_keeps_live_approval_and_worker_finishes_once(self):
        request = {'version': 2, 'changes': [self.request['intent'],
                   {'type': contract.SEARCH, 'enabled': False}], 'reason': 'Synthetic startup handoff test.'}
        key = self.submit(request)
        view = self.web.request_review('example', {'id': key}, self.session)
        decision = {'review': view['id'], 'invocation': secrets.token_hex(16),
                    'instance': view['instance'], 'decision': 'approve'}
        os.mkfifo(self.root / 'release.fifo')
        helper = Path(__file__).with_name('manager_job_process.py').resolve()
        actual_command, actual_popen = host_platform.python_command, subprocess.Popen
        processes = []
        def command(module, *args):
            return ([sys.executable, str(helper), 'worker', *args] if module == 'ai_sandbox_factory.browser_shell'
                    else actual_command(module, *args))
        def wait_for(predicate, label):
            deadline = time.monotonic() + 20
            while not predicate():
                if time.monotonic() >= deadline:
                    self.fail(label + ': ' + settings_jobs.diagnostic_output(self.state))
                time.sleep(.02)
        class LostAck:
            def __init__(self, pipe): self.pipe = pipe
            def write(self, value): return self.pipe.write(value)
            def close(inner):
                inner.pipe.close()
                wait_for(lambda: (self.root / 'batch-entered').exists(), 'valid batch child did not reach its controlled effect')
                raise OSError('synthetic startup acknowledgement lost after input EOF')
        def launch(*args, **kwargs):
            process = actual_popen(*args, **kwargs)
            processes.append(process)
            process.stdin = LostAck(process.stdin)
            return process
        try:
            with patch.object(host_platform, 'python_command', side_effect=command), \
                    patch.object(settings_jobs.subprocess, 'Popen', side_effect=launch):
                job = self.web.request_decide('example', decision, self.session)
            self.assertNotEqual(job['status'], 'failed')
            receipt = json.loads((self.state / 'settings-requests/job.json').read_text())
            self.assertEqual(receipt['state'], 'prepared')
            self.assertEqual(self.store.get(self.instance)['state'], 'applying')
            self.assertTrue(settings_jobs.locked(settings_jobs.directory(self.state) / 'job.lock'))
            self.assertEqual(self.requests.show('example', key)['state'], 'applying')
            self.assertEqual(json.loads((self.state / 'settings-requests/job.json').read_text())['state'], 'prepared')
            with (self.root / 'release.fifo').open('wb', buffering=0) as gate:
                gate.write(b'1')
            wait_for(lambda: self.web.job(job['id'])['delivery'] == 'delivered', 'valid worker did not publish after uncertain startup')
            self.assertEqual(self.web.job(job['id'])['status'], 'succeeded')
            self.assertEqual(self.store.get(self.instance)['state'], 'applied')
            self.assertEqual((self.root / 'settle-calls').read_text(), '1\n')
            self.assertEqual(processes[0].wait(20), 0)
        finally:
            for process in processes:
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    self.assertTrue(host_platform.stop_process_group(process), 'Owned fixture process group did not stop')
                    process.wait(timeout=20)

    def test_pre_fork_failure_still_publishes_failed_without_any_worker(self):
        key, view, decision = self.reviewed()
        with patch.object(settings_jobs.subprocess, 'Popen', side_effect=OSError('synthetic failure before fork')):
            result = self.web.request_decide('example', decision, self.session)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['delivery'], 'delivered')
        self.assertIn('before fork', result['error'])
        self.assertEqual(self.store.get(self.instance)['state'], 'failed')

    def test_reaper_setup_failure_withholds_input_and_reaps_child_before_reporting_failure(self):
        key, view, decision = self.reviewed()
        helper = Path(__file__).with_name('manager_job_process.py').resolve()
        actual_command, actual_popen = host_platform.python_command, subprocess.Popen
        processes = []
        def command(module, *args):
            return ([sys.executable, str(helper), 'worker', *args] if module == 'ai_sandbox_factory.browser_shell'
                    else actual_command(module, *args))
        def launch(*args, **kwargs):
            process = actual_popen(*args, **kwargs)
            processes.append(process)
            return process
        with patch.object(host_platform, 'python_command', side_effect=command), \
                patch.object(settings_jobs.subprocess, 'Popen', side_effect=launch), \
                patch.object(host_platform, 'reap_background', side_effect=RuntimeError('synthetic reaper registration unavailable')):
            result = self.web.request_decide('example', decision, self.session)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.store.get(self.instance)['state'], 'failed')
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].returncode)
        self.assertTrue(processes[0].stdin.closed)
        self.assertFalse((self.root / 'batch-entered').exists())

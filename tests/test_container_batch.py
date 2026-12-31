"""Factory-only reviews, interrupted batches and the cutover cancellation boundary."""
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from ai_sandbox_factory import (container_batch as batch, container_update_apply, container_updates,
                                host_platform, manager_jobs, manager_lifecycle, operation_locks, updating)


class BatchTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        service = Mock()
        self.app = batch.Application(root, service=service)
        self.store = self.app.store
        service.inventory.return_value = [dict(name=name, dev='running') for name in ('one','two','three')]
        service.config.side_effect = lambda name: dict(name=name, engine='podman')
        for row in service.inventory.return_value:
            state = root/row['name']
            state.mkdir()
            (state/'allowlist.txt').write_text('')
            (state/'config.json').write_text('{}')
        stack.enter_context(patch.object(host_platform, 'check_engine'))
        stack.enter_context(patch.object(container_updates, 'plan', return_value=dict(
            status='available', profile_id=None, changes=[dict(role='gateway',label='Gateway')], revision='recipe')))
        self.launch = stack.enter_context(patch.object(manager_lifecycle, 'launch'))
        self.update = stack.enter_context(patch.object(container_update_apply, 'apply'))
        preview = batch.preview(self.app, 'test')
        self.key = preview['revision']
        self.body = dict(review=self.key, invocation='f'*32, selected=preview['selected'])

    def start(self):
        return batch.apply(self.app, self.body, 'test')

    def run_job(self):
        batch.execute(self.app, self.key, None)
        return manager_jobs.observe(self.store, self.key)

    def test_parallel_claim_is_retryable_and_lost_worker_never_reports_success(self):
        with manager_lifecycle.claim(self.store, self.key):
            with self.assertRaises(operation_locks.LockBusy):
                self.start()
        self.assertFalse(self.start()['completion'])
        job = manager_jobs.observe(self.store, self.key)
        self.assertEqual(job['status'], 'failed')
        self.assertFalse(job['completion'])
        self.assertEqual(self.start()['status'], 'failed')
        self.launch.assert_called_once()

    def test_review_explains_exclusions_and_has_no_empty_submission(self):
        rows = self.app.service.inventory.return_value
        rows[0]['updates'] = dict(workspace=True)
        rows[1]['inspection_error'] = 'Could not inspect containers'
        rows[2]['creation'] = 'interrupted'
        plan = dict(status='current', profile_id='base', changes=[], reason='Already current')
        with patch.object(container_updates, 'plan', return_value=plan):
            result = batch.preview(self.app, 'test')
        self.assertIsNone(result['revision'])
        self.assertFalse(result['selected'])
        self.assertTrue(all(item['attention'] for item in result['items'][1:]))
        self.assertFalse(result['items'][0]['attention'])
        self.assertTrue(result['items'][0]['workspace_update'])
        self.assertIn('Workspace update', result['items'][0]['notes'][-1])
        self.assertIn('inspect', result['items'][1]['notes'][0])
        self.assertIn('creation', result['items'][2]['notes'][0])

    def test_separate_workspace_update_does_not_flag_an_eligible_sandbox_as_broken(self):
        self.app.service.inventory.return_value[0]['updates'] = dict(workspace=True)
        plan = dict(status='available', profile_id='base', changes=[], revision='recipe')
        with patch.object(container_updates, 'plan', return_value=plan):
            result = batch.preview(self.app, 'test')
        self.assertIn('one', result['selected'])
        item = result['items'][0]
        self.assertFalse(item['attention'])
        self.assertTrue(item['workspace_update'])
        self.assertIn('Workspace update', item['notes'][0])

    def test_preview_text_keeps_selected_scope_and_private_state_directory(self):
        import shlex
        review = batch.preview(self.app, 'cli')
        review['items'][0]['effects'] = ['Network requests may be interrupted.']
        review['items'][1]['effects'] = review['items'][0]['effects']
        review['items'].append(dict(name='unavailable', status='unknown', attention=True, notes=['Check the engine.']))
        review['items'].append(dict(name='no-change', status='current', attention=False))
        root = str(self.store.root / 'test folder')
        message = batch._preview_text(review, root)
        self.assertIn('3 sandboxes', message)
        self.assertIn('Check the engine.', message)
        self.assertNotIn('no-change', message)
        review['items'][-1]['workspace_update'] = True
        separate = batch._preview_text(review, root)
        self.assertIn('list --updates', separate)
        self.assertNotIn('Skipped', separate)
        self.assertEqual(message.count('Network requests'), 1)
        self.assertIn(shlex.quote(root), message)
        self.assertIn(review['revision'], message)
        self.assertIn('--exclude NAME', message)
        empty = batch._preview_text(dict(selected=[], items=[]), root)
        self.assertNotIn('--revision', empty)

    def test_exact_admission_retry_subset_and_late_additions(self):
        with self.assertRaises(ValueError):
            batch.apply(self.app, self.body, 'other')
        for invalid in ([], ['one','one'], ['four'], 'one', [[]]):
            with self.assertRaises(ValueError):
                batch.apply(self.app, dict(self.body, selected=invalid), 'test')
        self.body['selected']=['two']
        self.assertEqual(self.start(),self.start())
        self.launch.assert_called_once()
        with self.assertRaises(ValueError):
            batch.apply(self.app, dict(self.body, selected=['one']), 'test')
        job=self.run_job()
        self.assertEqual(job['status'],'succeeded')
        self.assertEqual([s['id'] for s in job['steps']],['two'])
        self.assertEqual(self.update.call_args.args[2], dict(scope='factory',revision='recipe'))
        self.assertEqual(self.start()['status'],'succeeded')
        self.launch.assert_called_once()

    def test_recreated_and_changed_are_skipped_others_complete(self):
        self.start()
        (self.store.root/'one/.manager-instance').unlink()
        (self.store.root/'two/allowlist.txt').write_text('changed')
        job=self.run_job()
        self.assertEqual(job['status'],'failed')
        self.assertIn('recreated', job['steps'][0]['error'])
        self.assertIn('changed', job['steps'][1]['error'])
        self.assertEqual(job['steps'][2]['status'],'completed')
        self.update.assert_called_once()

    def test_cancel_before_worker(self):
        self.start()
        batch.cancel(self.store,self.key)
        job=self.run_job()
        self.assertEqual(job['status'],'cancelled')
        self.assertTrue(all(step['status']=='cancelled' for step in job['steps']))
        self.update.assert_not_called()

    def test_cancel_during_preparation(self):
        self.start()
        def preparing(*args,apply_gate):
            batch.cancel(self.store,self.key)
            self.assertFalse(updating.begin_apply(apply_gate))
            raise updating.UpdateCancelled()
        self.update.side_effect=preparing
        job=self.run_job()
        self.assertEqual(job['status'],'cancelled')
        self.update.assert_called_once()

    def test_cancel_after_cutover(self):
        self.start()
        def applying(*args,apply_gate):
            self.assertTrue(updating.begin_apply(apply_gate))
            batch.cancel(self.store,self.key)
        self.update.side_effect=applying
        job=self.run_job()
        self.assertEqual([s['status'] for s in job['steps']],['completed','cancelled','cancelled'])
        self.assertFalse(list((self.store.path/'jobs').glob('*.gate')))

    def test_lost_worker_keeps_completed_steps(self):
        self.start()
        self.update.side_effect=[None, SystemExit()]
        with self.assertRaises(SystemExit):
            self.run_job()
        job=manager_jobs.observe(self.store,self.key)
        self.assertEqual([s['status'] for s in job['steps']],['completed','uncertain','cancelled'])
        self.assertEqual(self.start()['status'],'uncertain')
        self.launch.assert_called_once()

    def test_other_batch_busy(self):
        self.start()
        with operation_locks.container_batch(self.store.identity):
            job=self.run_job()
        self.assertEqual(job['status'],'failed')
        self.assertIn('active',job['error'])
        self.update.assert_not_called()

    def test_partial_failure_isolated(self):
        self.start()
        self.update.side_effect=[None, ValueError('rollback complete'), None]
        job=self.run_job()
        self.assertEqual([s['status'] for s in job['steps']],['completed','failed','completed'])
        self.assertIn('rollback complete',job['steps'][1]['error'])

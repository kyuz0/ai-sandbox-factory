"""Prompt snapshots join combined settings without discarding custom drafts."""
import copy
import json
import os
import secrets
import unittest
from unittest.mock import patch

from ai_sandbox_factory import (activity, manager_jobs, prompt_controls, prompt_library,
                                runtime_context, sandbox, settings_batch, settings_jobs, settings_requests)
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class Prompts(unittest.TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)
        self.enterContext(patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.root / 'library')))
        self.key = prompt_library.save('Research', 'Use original sources.\nInclude dates.')
        self.current = prompt_library.entries()[self.key]

    def choice(self):
        return 'library:' + self.key + ':' + prompt_library.revision(self.current)

    def plan(self, values, extra=()):
        return settings_batch.prepare_forms(self.app.service, 'example', [
            {'section': 'prompt', 'values': values}, *extra])

    def execute(self, plan):
        key = secrets.token_hex(16)
        settings_batch.execute(self.state, plan, plan['revision'], key, 0)
        return settings_batch.read_result(self.state, key)

    def test_stopped_prompt_only_uses_reviewed_snapshot_after_library_edit(self):
        with patch.object(sandbox, 'run', side_effect=AssertionError('Prompt-only change contacted an engine')):
            plan = self.plan({'prompt_choice': self.choice(), 'prompt_name': '', 'prompt_text': '\x00unfinished custom buffer'})
            self.assertEqual(plan['runtime_effect'], 'prompt')
            self.assertEqual(plan['changes'], {})
            self.assertEqual(plan['section_steps']['prompt'], ['prompt'])
            prompt_library.save('New Library version', 'Different Library instructions.', self.key)
            receipt = self.execute(plan)
        self.assertEqual(receipt['status'], 'succeeded')
        self.assertEqual([row['id'] for row in receipt['steps']], ['prompt'])
        self.assertEqual(prompt_library.selection(self.state), self.current)
        self.assertEqual(prompt_library.entries()[self.key]['text'], 'Different Library instructions.')

    def test_noop_prompt_and_inactive_custom_buffer_do_not_add_execution_stage(self):
        prompt_library.assign(self.state, self.current)
        values = {**prompt_controls.defaults(self.current), 'prompt_name': '', 'prompt_text': '\x00unfinished custom buffer'}
        plan = self.plan(values)
        self.assertNotIn('prompt', plan)
        self.assertEqual(plan['changes'], {})
        self.assertEqual(plan['groups'], [])
        with patch.object(prompt_library, 'assign', side_effect=AssertionError('Applied an unchanged prompt')):
            receipt = self.execute(plan)
        self.assertEqual(receipt['steps'], [])
        with self.assertRaisesRegex(ValueError, 'custom name and instructions'):
            self.plan({**values, 'prompt_choice': 'custom'})

    def test_stale_library_choice_and_target_copy_fail_before_other_mutations(self):
        stale = self.choice()
        prompt_library.save('New Library version', 'Keep this newer Library text.', self.key)
        with self.assertRaisesRegex(ValueError, 'changed or was removed'):
            self.plan({'prompt_choice': stale})
        self.current = prompt_library.entries()[self.key]
        plan = self.plan({'prompt_choice': self.choice()}, [{'section': 'resources', 'values': {'memory': '12g'}}])
        newer = {'name': 'Other user edit', 'text': 'Keep the current sandbox copy.'}
        prompt_library.assign(self.state, newer)
        with patch.object(settings_batch, 'apply_configuration', side_effect=AssertionError('Applied stale settings')):
            with self.assertRaisesRegex(ValueError, 'changed after review'):
                self.execute(plan)
        self.assertEqual(prompt_library.selection(self.state), newer)
        self.assertEqual(self.app.service.config('example')['memory'], '4g')

    def test_prompt_stage_follows_configuration_and_reads_new_connector_context(self):
        target = {'name': 'Sandbox draft', 'text': 'Custom instructions.\nKeep both lines.'}
        plan = self.plan({'prompt_choice': 'custom', 'prompt_name': target['name'], 'prompt_text': target['text']},
                         [{'section': 'resources', 'values': {'memory': '12g'}}])
        order = []
        assign = prompt_library.assign
        def apply(config, state, changes, *, apply_gate=None):
            order.append('configuration')
            write_json(state / 'config.json', {**config, **changes})
            path = state / 'runtime-config/connectors-prompt.md'
            path.parent.mkdir(exist_ok=True)
            path.write_text('Updated connector guidance.')
        def observed(state, value, *, expected=prompt_library._UNREVIEWED):
            order.append(('prompt', self.app.service.config('example')['memory']))
            return assign(state, value, expected=expected)
        with patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply), patch.object(prompt_library, 'assign', side_effect=observed):
            receipt = self.execute(plan)
        self.assertEqual(order, ['configuration', ('prompt', '12g')])
        self.assertEqual([row['id'] for row in receipt['steps']], ['configuration', 'prompt'])
        self.assertTrue(all(row['status'] == 'completed' for row in receipt['steps']))
        self.assertEqual(prompt_library.selection(self.state), target)
        combined = json.loads((self.state / prompt_library.SANDBOX_FILE).read_text())
        self.assertEqual(combined['text'], target['text'] + '\n\nUpdated connector guidance.')

    def test_prompt_failure_rolls_back_copy_keeps_completed_configuration_and_saved_draft(self):
        sections = [{'section': 'prompt', 'values': {'prompt_choice': 'custom', 'prompt_name': 'Retained custom draft', 'prompt_text': 'Keep all these instructions.'}},
                    {'section': 'resources', 'values': {'memory': '12g'}}]
        instance = self.app.settings('example')['instance']
        draft = self.app.save_draft('example', {'id': secrets.token_hex(16), 'instance': instance, 'revision': 0, 'sections': sections})
        plan = settings_batch.prepare_forms(self.app.service, 'example', sections)
        publish = runtime_context.publish_saved
        def fail_after_prompt_write(state):
            if (state / prompt_library.SANDBOX_FILE).exists():
                raise OSError('Synthetic prompt context publication failure')
            return publish(state)
        def apply(config, state, changes, *, apply_gate=None):
            write_json(state / 'config.json', {**config, **changes})
        key = secrets.token_hex(16)
        with patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply), patch.object(runtime_context, 'publish_saved', side_effect=fail_after_prompt_write):
            with self.assertRaisesRegex(OSError, 'prompt context publication'):
                settings_batch.execute(self.state, plan, plan['revision'], key, 0)
        receipt = settings_batch.read_result(self.state, key)
        self.assertEqual([(row['id'], row['status']) for row in receipt['steps']], [('configuration', 'completed'), ('prompt', 'failed')])
        self.assertEqual(self.app.service.config('example')['memory'], '12g')
        self.assertIsNone(prompt_library.selection(self.state))
        self.assertEqual(self.app.draft(draft['id'])['sections'], sections)

    def test_private_draft_retains_unavailable_selection_and_custom_buffer(self):
        instance = self.app.settings('example')['instance']
        sections = [{'section': 'prompt', 'values': {'prompt_choice': 'library:removed:old-revision', 'prompt_name': 'Keep my draft', 'prompt_text': 'Unfinished\ncustom instructions.'}}]
        draft = self.app.save_draft('example', {'id': secrets.token_hex(16), 'instance': instance, 'revision': 0, 'sections': sections})
        with self.assertRaisesRegex(ValueError, 'changed or was removed'):
            self.app.preview('example', {'instance': instance, 'sections': sections}, 'session')
        self.assertEqual(self.app.draft(draft['id'])['sections'], sections)

    def admit(self, values, extra=()):
        instance = self.app.settings('example')['instance']
        sections = [{'section': 'prompt', 'values': values}, *extra]
        review = self.app.preview('example', {'instance': instance, 'sections': sections}, 'session')
        key = review['id']
        body = {'instance': instance, 'review': key, 'invocation': secrets.token_hex(16)}
        # The test invokes the admitted worker itself at the intended failure boundary.
        with patch.object(settings_jobs, 'start_job', autospec=True) as start:
            job = self.app.apply('example', body, 'session')
        self.assertEqual(job['status'], 'admitted')
        start.assert_called_once()
        self.assertEqual(start.call_args.kwargs['identifier'], key)
        self.assertEqual(start.call_args.kwargs['manager_job'], key)
        return key, {**start.call_args.args[1], 'manager_job': key}

    def test_failed_prompt_restoration_is_uncertain_in_both_receipts_without_replay(self):
        prompt_library.assign(self.state, self.current)
        target = {'name':'New copy', 'text':'New instructions may be active.'}
        key, plan = self.admit({'prompt_choice':'custom', 'prompt_name':target['name'], 'prompt_text':target['text']},
                               [{'section':'resources', 'values':{'memory':'12g'}}])
        durable = prompt_library.durable_json
        def restore_failure(path, value):
            if value == self.current:
                raise OSError('Synthetic previous-copy restoration failure')
            return durable(path, value)
        def apply(config, state, changes, *, apply_gate=None):
            write_json(state / 'config.json', {**config, **changes})
        publish = runtime_context.publish_saved
        def publication_failure(state):
            if prompt_library.selection(state) == target:
                raise OSError('Synthetic new-context publication failure')
            return publish(state)
        with patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply), \
             patch.object(prompt_library, 'durable_json', side_effect=restore_failure), \
             patch.object(runtime_context, 'publish_saved', side_effect=publication_failure):
            with self.assertRaises(prompt_library.AssignmentUncertain):
                settings_batch.execute(self.state, plan, plan['revision'], key, 0, manager_job=key)
        for receipt in (settings_batch.read_result(self.state, key), self.app.job(key)):
            self.assertEqual(receipt['status'], 'uncertain')
            self.assertEqual([(row['id'],row['status']) for row in receipt['steps']],
                             [('configuration','completed'), ('prompt','uncertain')])
            self.assertIn('new-context publication failure', receipt['error'])
            self.assertIn('previous-copy restoration failure', receipt['error'])
        self.assertEqual(prompt_library.selection(self.state), target)
        with patch.object(prompt_library, 'assign', side_effect=AssertionError('Replayed uncertain assignment')):
            with self.assertRaisesRegex(ValueError, 'no longer matches'):
                settings_batch.execute(self.state, plan, plan['revision'], key, 0, manager_job=key)

    def test_activity_failure_keeps_prompt_stage_completed_in_both_receipts(self):
        key, plan = self.admit({'prompt_choice':self.choice()})
        with patch.object(activity, 'record', side_effect=OSError('Synthetic activity timestamp write failure')):
            with self.assertRaisesRegex(ValueError, 'prompt add-on was saved'):
                settings_batch.execute(self.state, plan, plan['revision'], key, 0, manager_job=key)
        self.assertEqual(prompt_library.selection(self.state), self.current)
        for receipt in (settings_batch.read_result(self.state, key), self.app.job(key)):
            self.assertEqual(receipt['status'], 'failed')
            self.assertEqual(receipt['steps'][0]['status'], 'completed')
            self.assertIn('activity timestamp write failure', receipt['recording_error'])

    def test_published_reference_is_restored_or_retains_uncertainty_and_both_causes(self):
        from ai_sandbox_factory.connectors import context
        for persistent in (False, True):
            with self.subTest(persistent=persistent):
                prompt_library.assign(self.state, self.current)
                reference = self.state / 'runtime-config/sandbox-context.md'
                previous = reference.read_text()
                write = runtime_context.write_text
                failed = {'state':False, 'reference':False}
                def fail_publication(path, text):
                    if path.name == 'sandbox-state.json' and (not failed['state'] or persistent):
                        failed['state'] = True
                        raise OSError('Synthetic state publication failure')
                    if path == reference and text == previous and failed['state'] and (not failed['reference'] or persistent):
                        failed['reference'] = True
                        raise OSError('Synthetic reference restoration failure')
                    return write(path, text)
                key, plan = self.admit({'prompt_choice':'custom', 'prompt_name':'Rejected copy',
                                        'prompt_text':'These rejected instructions must not remain.'})
                with patch.object(runtime_context, 'write_text', side_effect=fail_publication), \
                     patch.object(context, 'write_text', side_effect=fail_publication):
                    with self.assertRaisesRegex((ValueError, prompt_library.AssignmentUncertain), 'state publication failure'):
                        settings_batch.execute(self.state, plan, plan['revision'], key, 0, manager_job=key)
                self.assertEqual(prompt_library.selection(self.state), self.current)
                if persistent:
                    self.assertIn('Rejected copy', reference.read_text())
                else:
                    self.assertEqual(reference.read_text(), previous)
                for receipt in (settings_batch.read_result(self.state, key), self.app.job(key)):
                    self.assertEqual(receipt['status'], 'uncertain' if persistent else 'failed')
                    self.assertIn('reference restoration failure', receipt['error'])
                    self.assertIn('state publication failure', receipt['error'])

    def test_root_receipt_retry_cannot_downgrade_an_uncertain_stage(self):
        key, plan = self.admit({'prompt_choice':self.choice()})
        publish = manager_jobs.publish
        failed = []
        def transient(store, identifier, receipt, **kwargs):
            if receipt['status'] == 'uncertain' and not failed:
                failed.append(True)
                raise OSError('Synthetic first terminal root receipt write failure')
            return publish(store, identifier, receipt, **kwargs)
        with patch.object(manager_jobs, 'publish', side_effect=transient):
            with self.assertRaisesRegex(OSError, 'first terminal root receipt'):
                with manager_jobs.execution(self.state, key, plan, plan['revision']) as (record, _):
                    record({'status':'uncertain', 'error':'Original uncertain restoration',
                            'steps':[{'id':'prompt','label':'Save prompt add-on','status':'uncertain'}]})
        result = self.app.job(key)
        self.assertEqual(result['status'], 'uncertain')
        self.assertEqual(result['steps'][0]['status'], 'uncertain')
        self.assertIn('Original uncertain restoration', result['error'])
        self.assertIn('first terminal root receipt write failure', result['error'])
        with self.assertRaisesRegex(ValueError, 'no longer matches'):
            manager_jobs.verify(self.state, key, plan, plan['revision'])

    def test_first_assignment_rollback_sync_failure_is_uncertain_in_both_receipts(self):
        key, plan = self.admit({'prompt_choice':self.choice()})
        sync = os.fsync
        parent = self.state / 'runtime-config'
        parent.mkdir(exist_ok=True)
        target = parent.stat()
        def failed_removal_sync(descriptor):
            info = os.fstat(descriptor)
            if (info.st_dev,info.st_ino) == (target.st_dev,target.st_ino) and not (self.state / prompt_library.SANDBOX_FILE).exists():
                raise OSError('Synthetic removed-prompt directory sync failure')
            return sync(descriptor)
        with patch.object(runtime_context, 'publish_saved', side_effect=OSError('Synthetic initial context failure')), \
             patch.object(os, 'fsync', side_effect=failed_removal_sync):
            with self.assertRaises(prompt_library.AssignmentUncertain):
                settings_batch.execute(self.state, plan, plan['revision'], key, 0, manager_job=key)
        for receipt in (settings_batch.read_result(self.state, key), self.app.job(key)):
            self.assertEqual(receipt['status'], 'uncertain')
            self.assertEqual(receipt['steps'][0]['status'], 'uncertain')
            self.assertIn('initial context failure', receipt['error'])
            self.assertIn('removed-prompt directory sync failure', receipt['error'])

    def test_failure_before_runtime_directory_creation_has_no_uncertain_effect(self):
        key, plan = self.admit({'prompt_choice':self.choice()})
        parent = self.state / 'runtime-config'
        self.assertFalse(parent.exists())
        with patch.object(prompt_library, 'durable_json', side_effect=OSError('Synthetic prompt staging failure before mkdir')):
            with self.assertRaisesRegex(OSError, 'staging failure before mkdir'):
                settings_batch.execute(self.state, plan, plan['revision'], key, 0, manager_job=key)
        self.assertFalse(parent.exists())
        for receipt in (settings_batch.read_result(self.state, key), self.app.job(key)):
            self.assertEqual(receipt['status'], 'failed')
            self.assertEqual(receipt['steps'][0]['status'], 'failed')
            self.assertNotIn('uncertain', receipt['error'])

    def test_prompt_payload_is_bound_to_worker_and_excluded_from_model_requests(self):
        plan = self.plan({'prompt_choice': self.choice()})
        before = manager_jobs.digest(manager_jobs.executable(plan))
        altered = copy.deepcopy(plan)
        altered['prompt']['value']['text'] = 'Forged instructions.'
        self.assertNotEqual(before, manager_jobs.digest(manager_jobs.executable(altered)))
        for changes in ({'prompt': {}}, {'changes': {'system_prompt': self.current}}, {'steps': ['prompt']}, {'steps': [{'id': 'prompt'}]}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'cannot change prompt add-ons'):
                settings_requests.execution({'operation': 'batch', 'changes': {}, 'packages': [], **changes})
        allowed = {'operation': 'batch', 'changes': {'allowlist': 'example.test:443'}, 'packages': []}
        self.assertEqual(settings_requests.execution(allowed), allowed)

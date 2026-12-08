"""Editor secrets join global review without entering saved drafts or receipts."""
import copy
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from argon2 import PasswordHasher

from ai_sandbox_factory import (activity, browser_editor, browser_shell, editor_controls, editor_settings,
                                manager_application, manager_jobs, sandbox,
                                settings_batch, settings_controls, settings_jobs, settings_requests)
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class Editor(unittest.TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)
        self.host = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='factory-editor-host-')))
        self.password = 'synthetic editor password stays private'
        self.state.joinpath('saved-chat.jsonl').write_text('Keep this conversation.')

    def form(self, values):
        return {'section':'editor','values':{'settings_revision':editor_controls.revision(self.state),**values}}

    def plan(self, values, *, private=None, extra=()):
        return settings_batch.prepare_forms(self.app.service,'example',[self.form(values),*extra],editor_private=private)

    def execute(self, plan, private=None, *, manager_job=None):
        key = manager_job or secrets.token_hex(16)
        settings_batch.execute(self.state,plan,plan['revision'],key,0,editor_private=private,manager_job=manager_job)
        return settings_batch.read_result(self.state,key)

    def reviewed(self, values, private=None, extra=()):
        sections=[self.form(values),*extra]
        instance=self.app.settings('example')['instance']
        draft=self.app.save_draft('example',{'id':secrets.token_hex(16),'instance':instance,'revision':0,'sections':sections})
        body={'instance':instance,'sections':sections,**({'editor_private':private} if private is not None else {})}
        review=self.app.preview('example',body,'session')
        apply={'review':review['id'],'invocation':secrets.token_hex(16),'instance':instance,
               **({'editor_private':private} if private is not None else {})}
        return draft,review,apply

    def capture(self):
        captured=[]
        def start(state,plan,*,lock_fd=None,identifier=None,request_binding=None,manager_job=None,editor_private=None):
            self.assertEqual(identifier,manager_job)
            captured.append(({**copy.deepcopy(plan),'manager_job':manager_job},copy.deepcopy(editor_private or {}),manager_job))
            return {'id':identifier,'status':'running'}
        return captured,patch.object(settings_jobs,'start_job',side_effect=start)

    def test_host_descriptors_share_one_snapshot_without_exposing_password_hash(self):
        value=editor_settings.validate({'password_hash':editor_settings.password_hash(self.password)})
        editor_settings.save(self.state,value)
        load=editor_settings.load
        calls=[]
        def changed_after_read(state):
            calls.append(True)
            result=load(state)
            write_json(self.state/'editor.json',{**result,'allow_uploads':True})
            return result
        with patch.object(editor_settings,'load',side_effect=changed_after_read):
            descriptor=editor_controls.describe(self.config,self.state)
        self.assertEqual(len(calls),1)
        self.assertNotIn(value['password_hash'],json.dumps(descriptor))
        self.assertNotIn(self.password,json.dumps(descriptor))
        self.assertFalse(next(field['value'] for field in descriptor['fields'] if field['key']=='allow_uploads'))
        with self.assertRaisesRegex(ValueError,'changed after review'):
            self.plan({'settings_revision':descriptor['settings_revision'],'allow_uploads':True})
        self.assertNotIn('editor',[row['id'] for row in settings_controls.describe(self.config,self.state)])
        self.assertIn('editor',[row['id'] for row in settings_controls.describe_host(self.config,self.state)])

    def test_stopped_editor_only_change_contacts_no_container_and_has_one_stage(self):
        with patch.object(sandbox,'run',side_effect=AssertionError('Editor-only update contacted a container engine')):
            plan=self.plan({'allow_uploads':True})
            self.assertEqual(plan['runtime_effect'],'editor')
            self.assertEqual(plan['changes'],{})
            receipt=self.execute(plan)
        self.assertEqual(receipt['status'],'succeeded')
        self.assertEqual([(row['id'],row['status']) for row in receipt['steps']],[('editor','completed')])
        self.assertTrue(editor_settings.load(self.state)['allow_uploads'])
        self.assertEqual((self.state/'saved-chat.jsonl').read_text(),'Keep this conversation.')

    def test_credential_commitment_and_stdin_are_private_and_exact_retry_survives_restart(self):
        private={'password':self.password}
        draft,review,body=self.reviewed({'password_action':'set','address':'127.0.0.1'},private)
        captured,owner=self.capture()
        with owner:
            admitted=self.app.apply('example',body,'session')
        plan,envelope,key=captured[0]
        self.assertEqual(envelope['password'],self.password)
        self.assertEqual(len(envelope['verifier']),64)
        self.assertNotIn('editor_private',plan)
        self.assertNotIn('password_hash',json.dumps(plan))
        for row in (*self.app.store.list('reviews'),*self.app.store.list('jobs'),draft,review):
            self.assertNotIn(self.password,json.dumps(row))
            self.assertNotIn(envelope['verifier'],json.dumps(row))
        expected=manager_jobs.digest({'name':'example',**{field:body[field] for field in ('review','invocation','instance')}})
        self.assertEqual(self.app.store.get('jobs',key)['fingerprint'],expected)
        receipt=self.execute(plan,envelope,manager_job=key)
        self.assertEqual(receipt['status'],'succeeded')
        self.assertTrue(PasswordHasher().verify(editor_settings.load(self.state)['password_hash'],self.password))
        restarted=manager_application.Application(self.root)
        self.addCleanup(restarted.close)
        with patch.object(settings_jobs,'start_job',side_effect=AssertionError('Redispatched an admitted password change')):
            retried=restarted.apply('example',{**body,'editor_private':{}},'new session')
        self.assertEqual(retried['id'],admitted['id'])

    def test_changed_secret_or_controller_key_refuses_before_admission(self):
        _,_,body=self.reviewed({'password_action':'set'},{'password':self.password})
        with patch.object(settings_jobs,'start_job') as start:
            with self.assertRaisesRegex(ValueError,'password changed or Factory restarted'):
                self.app.apply('example',{**body,'editor_private':{'password':'different editor password'}},'session')
            restarted=manager_application.Application(self.root)
            self.addCleanup(restarted.close)
            with self.assertRaisesRegex(ValueError,'password changed or Factory restarted'):
                restarted.apply('example',body,'session')
        start.assert_not_called()
        self.assertEqual(self.app.store.list('jobs'),[])

    def test_private_worker_mismatch_precedes_recovery_configuration_and_editor_stop(self):
        _,_,body=self.reviewed({'password_action':'set'},{'password':self.password},extra=[{'section':'resources','values':{'memory':'12g'}}])
        captured,owner=self.capture()
        with owner:
            self.app.apply('example',body,'session')
        plan,envelope,key=captured[0]
        with patch.object(sandbox,'recover_profile') as recovery, patch.object(sandbox,'apply_settings') as settings, \
             patch.object(browser_shell,'stop') as toolbar, patch.object(browser_editor,'stop') as editor:
            with self.assertRaisesRegex(ValueError,'handoff does not match'):
                self.execute(plan,{**envelope,'password':'different editor password'},manager_job=key)
        for called in (recovery,settings,toolbar,editor):
            called.assert_not_called()
        self.assertFalse((self.state/'editor.json').exists())
        self.assertEqual(self.app.service.config('example')['memory'],'4g')

    def test_password_resume_validation_and_private_draft_rejection(self):
        values={'password_action':'set','settings_revision':editor_controls.revision(self.state)}
        instance=self.app.settings('example')['instance']
        body={'id':secrets.token_hex(16),'instance':instance,'revision':0,'sections':[{'section':'editor','values':values}]}
        saved=self.app.save_draft('example',body)
        with self.assertRaisesRegex(ValueError,'Enter a new editor password'):
            self.app.preview('example',{'instance':instance,'sections':body['sections']},'session')
        self.assertEqual(self.app.draft(saved['id']),saved)
        with self.assertRaisesRegex(ValueError,'private field'):
            self.app.save_draft('example',{**body,'id':secrets.token_hex(16),
                'sections':[{'section':'editor','values':{**values,'password':self.password}}]})

    def test_environment_memory_editor_share_configuration_and_preserve_secret_values(self):
        env=self.host/'service.env'
        env.write_text('SERVICE_TOKEN=synthetic-service-value\n')
        plan=self.plan({'allow_uploads':True},extra=[{'section':'environment','values':{'env_file':str(env)}},
                      {'section':'resources','values':{'memory':'12g'}}])
        self.assertNotIn('synthetic-service-value',json.dumps(plan))
        def apply(config,state,changes,*,apply_gate=None):
            write_json(state/'config.json',{**config,**changes})
        with patch.object(sandbox,'apply_settings',autospec=True,side_effect=apply) as configuration:
            receipt=self.execute(plan)
        configuration.assert_called_once()
        self.assertEqual([(row['id'],row['status']) for row in receipt['steps']],[('configuration','completed'),('editor','completed')])
        self.assertEqual(self.app.service.config('example')['env_file'],str(env))
        self.assertEqual(env.read_text(),'SERVICE_TOKEN=synthetic-service-value\n')
        self.assertNotIn(str(env),json.dumps(settings_controls.describe(self.app.service.config('example'),self.state)))

    def test_stale_editor_sidecar_refuses_before_other_changes(self):
        plan=self.plan({'allow_uploads':True},extra=[{'section':'resources','values':{'memory':'12g'}}])
        editor_settings.save(self.state,{'port':43210})
        with patch.object(sandbox,'recover_profile') as recovery,patch.object(sandbox,'apply_settings') as configuration:
            with self.assertRaisesRegex(ValueError,'Editor settings changed'):
                self.execute(plan)
        recovery.assert_not_called()
        configuration.assert_not_called()
        self.assertEqual(editor_settings.load(self.state)['port'],43210)

    def test_activity_rollback_keeps_preferences_and_receipt_records_prior_configuration(self):
        editor_settings.save(self.state,editor_settings.DEFAULTS)
        plan=self.plan({'allow_uploads':True},extra=[{'section':'resources','values':{'memory':'12g'}}])
        key=secrets.token_hex(16)
        def apply(config,state,changes,*,apply_gate=None):
            write_json(state/'config.json',{**config,**changes})
        with patch.object(sandbox,'apply_settings',autospec=True,side_effect=apply), \
             patch.object(browser_editor,'active',return_value=True),patch.object(browser_editor,'stop') as stopped, \
             patch.object(activity,'record',side_effect=OSError('Synthetic editor activity recording error')):
            with self.assertRaisesRegex(ValueError,'browser editor stopped'):
                settings_batch.execute(self.state,plan,plan['revision'],key,0)
        stopped.assert_called_once()
        self.assertEqual(editor_settings.load(self.state),editor_settings.DEFAULTS)
        receipt=settings_batch.read_result(self.state,key)
        self.assertEqual([(row['id'],row['status']) for row in receipt['steps']],[('configuration','completed'),('editor','failed')])

    def test_model_requests_cannot_supply_editor_stage_or_credentials(self):
        for value in ({'editor':{}},{'editor_private':{}},{'changes':{'editor':{}}},{'steps':['editor']},{'steps':[{'id':'editor'}]}):
            with self.subTest(value=value),self.assertRaisesRegex(ValueError,'cannot change editor'):
                settings_requests.execution({'operation':'batch','changes':{},'packages':[],**value})
        permitted={'operation':'batch','changes':{'allowlist':'example.test:443'},'packages':[]}
        self.assertEqual(settings_requests.execution(permitted),permitted)

    def test_malformed_private_envelope_is_actionable_before_recovery(self):
        plan=self.plan({'allow_uploads':True})
        with patch.object(sandbox,'recover_profile') as recovery:
            with self.assertRaisesRegex(ValueError,'credential handoff must be a JSON object'):
                self.execute(plan,['not-an-object'])
        recovery.assert_not_called()

    def test_failed_editor_persistence_is_uncertain_and_never_automatically_repeated(self):
        plan=self.plan({'allow_uploads':True})
        native=editor_settings.write_json
        def lost_persistence(path,value):
            native(path,value)
            raise OSError('Synthetic parent directory fsync failure')
        key=secrets.token_hex(16)
        with patch.object(editor_settings,'write_json',side_effect=lost_persistence):
            with self.assertRaisesRegex(editor_settings.EditorSaveUncertain,'may have changed'):
                settings_batch.execute(self.state,plan,plan['revision'],key,0)
        receipt=settings_batch.read_result(self.state,key)
        self.assertEqual(receipt['status'],'uncertain')
        self.assertEqual(receipt['steps'][0]['status'],'uncertain')
        self.assertTrue(editor_settings.load(self.state)['allow_uploads'])
        with patch.object(editor_settings,'save') as saved:
            with self.assertRaisesRegex(ValueError,'changed after review|already has an execution receipt'):
                settings_batch.execute(self.state,plan,plan['revision'],key,0)
        saved.assert_not_called()

    def test_rollback_failure_retains_both_diagnostics_and_saved_conversation(self):
        plan=self.plan({'allow_uploads':True})
        scoped_os=SimpleNamespace(open=os.open,close=os.close,O_RDONLY=os.O_RDONLY,O_DIRECTORY=os.O_DIRECTORY,
                                  fsync=lambda _: (_ for _ in ()).throw(OSError('Synthetic removal persistence failure')))
        with patch.object(activity,'record',side_effect=OSError('Synthetic activity failure')), \
             patch.object(editor_settings,'os',scoped_os):
            with self.assertRaisesRegex(editor_settings.EditorSaveUncertain,'activity failure.*removal persistence failure'):
                self.execute(plan)
        self.assertFalse((self.state/'editor.json').exists())
        self.assertEqual((self.state/'saved-chat.jsonl').read_text(),'Keep this conversation.')

    def test_inactive_connection_edits_stay_out_of_review_and_clear_without_password_is_noop(self):
        prepared=editor_controls.prepare(self.config,self.state,{'password_action':'clear'})
        self.assertIsNone(prepared['editor'])
        self.assertEqual(prepared['summary'],[])
        prepared=editor_controls.prepare(self.config,self.state,{'mode':'pi','allow_uploads':True,
                                                               'password_action':'set','password':self.password})
        self.assertFalse(prepared['editor']['values']['allow_uploads'])
        self.assertEqual(prepared['editor_private'],{})
        self.assertEqual([row['label'] for row in prepared['summary']],['Client'])
        with self.assertRaisesRegex(ValueError,'Editor port'):
            self.plan({'port':True})

    def test_environment_literal_path_and_retargeted_file_are_checked_before_configuration(self):
        env=self.host/'service.env '
        env.write_text('SYNTHETIC_LITERAL_PATH=kept\n')
        (self.host/'service.env').write_text('WRONG_SIBLING=not-selected\n')
        from ai_sandbox_factory import settings_controls
        prepared=settings_controls.prepare_environment(self.config,self.state,{'env_file':str(env)})
        self.assertEqual(prepared['changes']['env_file'],str(env))
        plan=settings_batch.prepare_forms(self.app.service,'example',[{'section':'environment','values':{'env_file':str(env)}}])
        env.unlink()
        env.symlink_to(self.host/'service.env')
        with patch.object(sandbox,'apply_settings') as applied:
            with self.assertRaisesRegex(ValueError,'changed its target'):
                self.execute(plan)
        applied.assert_not_called()
        env.unlink()
        secret=self.state/'synthetic-private.env'
        secret.write_text('SYNTHETIC_PRIVATE_VALUE=never-read\n')
        env.symlink_to(secret)
        with self.assertRaisesRegex(ValueError,'Factory private state'):
            sandbox.validate_env(str(env),state_root=self.root)
        # The ordinary selected file remains supported at runtime.
        sandbox.validate_env(str(self.host/'service.env'),state_root=self.root)
        self.assertEqual(secret.read_text(),'SYNTHETIC_PRIVATE_VALUE=never-read\n')

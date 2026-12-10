"""Retained service data uses native ownership and exact durable lifecycle receipts."""
import copy
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
from unittest import TestCase
from unittest.mock import patch

from ai_sandbox_factory import manager_lifecycle, manager_service_data, operations, profile_services, sandbox, service_data
from ai_sandbox_factory.sandbox_options import write_json
from test_manager import ManagerFixture


class ServiceDataActions(ManagerFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.instance = self.app.instance(self.state)
        self.saved = {'id': secrets.token_hex(16), 'time': '2026-12-01T12:00:00+00:00',
            'reason': 'removed', 'service': 'source-database', 'image': 'localhost/fixture-source',
            'image_id': 'sha256:' + 'a'*64, 'profile_digest': 'a'*64,
            'volumes': {'data': {'volume': 'retained-data', 'target': '/old-data'}}}
        self.config['profile'].update(digest='b'*64, services={
            'target-database': {'image': 'localhost/fixture-target', 'volumes': {'data': '/data'},
                                'environment': {'PASSWORD': 'synthetic-secret-never-publish'}},
            'incompatible': {'image': 'localhost/fixture', 'volumes': {'other': '/other'}}})
        self.config.update(profile_service_recovery=[self.saved], profile_service_retained_volumes=['retained-data'])
        write_json(self.state/'config.json', self.config)
        directory = tempfile.TemporaryDirectory(prefix='factory-service-data-output-')
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.runtime = [['workspace', sandbox.names(self.config)[0], 'running'],
                        ['target-container', profile_services.container(self.config, 'target-database'), 'running']]
        self.enterContext(patch.object(manager_lifecycle, 'containers', autospec=True, side_effect=lambda config: self.runtime.copy()))
        self.enterContext(patch.object(sandbox, 'inspect', autospec=True, return_value={'Id':'target-container','State':{'Running':True}}))
        self.engine = self.enterContext(patch.object(sandbox, 'run', autospec=True, side_effect=self.run_engine))
        self.launch = self.enterContext(patch.object(manager_lifecycle, 'launch', autospec=True))

    def run_engine(self, argv, **kwargs):
        if argv[1:3] == ['volume', 'inspect']:
            return subprocess.CompletedProcess(argv, 0, json.dumps([{'Labels': {
                sandbox.LABEL:'example', profile_services.LABEL_ROLE:'data'}}]), '')
        if argv[1:3] == ['volume', 'export']:
            Path(argv[-1]).write_bytes(b'synthetic retained volume')
            return subprocess.CompletedProcess(argv, 0, '', '')
        raise AssertionError(argv)

    def selection(self, action='service-data-export'):
        return {'action':action, 'saved':self.saved['id'], 'volume':'data', 'service':'target-database',
                'directory':str(self.output), 'filename':'saved database.tar'}

    def review(self, values=None):
        selected = values or self.selection()
        return self.app.lifecycle_review('example', {'instance':self.instance, 'action':selected['action'],
            'values':selected}, 'paired')

    def body(self, review):
        return {'review':review['id'], 'instance':self.instance, 'invocation':secrets.token_hex(16), 'confirmation':''}

    def test_metadata_targets_and_raw_draft_keep_native_order_and_instance(self):
        second = {**copy.deepcopy(self.saved), 'id':secrets.token_hex(16), 'time':'2026-12-02T12:00:00+00:00'}
        self.config['profile_service_recovery'].append(second)
        write_json(self.state/'config.json',self.config)
        result = self.app.saved_service_data('example', {'instance':self.instance})
        self.assertEqual([row['id'] for row in result['entries']], [second['id'],self.saved['id']])
        self.assertEqual(result['entries'][0]['targets'], ['target-database'])
        self.assertNotIn('synthetic-secret',json.dumps(result))
        selected = {**self.selection(), 'directory':'unfinished path', 'filename':''}
        body = {'id':secrets.token_hex(16), 'instance':self.instance, 'revision':0, 'values':selected}
        draft = self.app.save_service_data_draft('example',body)
        self.assertEqual(draft['sections'][0]['values'],selected)
        self.assertEqual(self.app.saved_service_data('example',{'instance':self.instance})['drafts'],[draft])
        with self.assertRaisesRegex(ValueError,'another view'):
            self.app.save_service_data_draft('example',body)
        with self.assertRaises(ValueError):
            self.app.save_service_data_draft('example',{**body,'instance':secrets.token_hex(16)})

    def test_export_entry_reaches_native_leaf_once_and_exact_retry_keeps_result(self):
        review = self.review()
        self.assertEqual(list(self.output.iterdir()),[])
        body = self.body(review)
        job = self.app.lifecycle_apply('example',body,'paired')
        def native(service, args, log, update):
            self.assertEqual(args[:7],['service-data-export','example','--saved',self.saved['id'],
                '--volume','data','--output'])
            self.assertEqual(Path(args[7]).name,'saved database.tar')
            self.assertNotEqual(Path(args[7]).parent,self.output)
            self.assertIsNone(update)
            return service_data.export(service.config('example'), self.state, args[3], args[5], args[7])
        with patch.object(operations.Service,'run_update',autospec=True,side_effect=native) as receiver:
            manager_lifecycle.execute(self.root,job['id'],None)
            self.assertEqual(self.app.lifecycle_apply('example',body,'paired')['status'],'succeeded')
        receiver.assert_called_once()
        self.launch.assert_called_once()
        self.assertEqual((self.output/'saved database.tar').read_bytes(),b'synthetic retained volume')
        self.assertIn(str(self.output/'saved database.tar'),self.app.job(job['id'])['completion'])

    def test_export_no_clobber_and_changed_destination_refuse_admission(self):
        review = self.review()
        (self.output/'saved database.tar').write_text('keep existing')
        with self.assertRaisesRegex(ValueError,'already exists'):
            self.app.lifecycle_apply('example',self.body(review),'paired')
        self.assertEqual((self.output/'saved database.tar').read_text(),'keep existing')
        self.launch.assert_not_called()

    def test_parent_replacement_during_native_export_keeps_archive_in_reviewed_folder(self):
        review = self.review()
        body = self.body(review)
        job = self.app.lifecycle_apply('example',body,'paired')
        moved = self.output.with_name('factory-moved-' + secrets.token_hex(16))
        self.addCleanup(lambda: shutil.rmtree(moved,ignore_errors=True))
        def native(service, args, log, update):
            self.output.rename(moved)
            self.output.mkdir()
            return service_data.export(service.config('example'),self.state,args[3],args[5],args[7])
        with patch.object(operations.Service,'run_update',autospec=True,side_effect=native) as receiver:
            with self.assertRaisesRegex(ValueError,'folder moved'):
                manager_lifecycle.execute(self.root,job['id'],None)
            self.assertEqual(self.app.lifecycle_apply('example',body,'paired')['status'],'failed')
            receiver.assert_called_once()
        self.assertEqual(list(self.output.iterdir()),[])
        self.assertEqual((moved/'saved database.tar').read_bytes(),b'synthetic retained volume')

    def test_restore_review_keeps_current_data_and_dispatches_native_arguments(self):
        review = self.review(self.selection('service-data-restore'))
        self.assertTrue(any('new saved recovery copy' in line for line in review['summary']))
        self.assertTrue(any('saved /old-data → target-database /data' in line for line in review['summary']))
        saved = self.app.store.get('reviews',review['id'])
        self.assertNotIn('synthetic-secret',json.dumps(saved))
        job = self.app.lifecycle_apply('example',self.body(review),'paired')
        with patch.object(operations.Service,'run_update',autospec=True) as receiver:
            manager_lifecycle.execute(self.root,job['id'],None)
        self.assertEqual(receiver.call_args.args[1],['service-data-restore','example','--saved',self.saved['id'],'--service','target-database'])
        self.assertIsNone(receiver.call_args.args[3])
        self.assertEqual(self.app.job(job['id'])['status'],'succeeded')

    def test_failed_restore_and_worker_loss_keep_original_receipt_without_replay(self):
        review = self.review(self.selection('service-data-restore'))
        body = self.body(review)
        job = self.app.lifecycle_apply('example',body,'paired')
        with patch.object(operations.Service,'run_update',autospec=True,side_effect=ValueError('Synthetic native rollback completed')) as receiver:
            with self.assertRaisesRegex(ValueError,'rollback completed'):
                manager_lifecycle.execute(self.root,job['id'],None)
            retry = self.app.lifecycle_apply('example',body,'paired')
            receiver.assert_called_once()
        self.assertEqual(retry['status'],'failed')
        self.assertIn('rollback completed',retry['error'])
        other = self.review(self.selection('service-data-restore'))
        other_body = self.body(other)
        queued = self.app.lifecycle_apply('example',other_body,'paired')
        self.assertEqual(self.app.job(queued['id'])['status'],'uncertain')
        self.assertEqual(self.app.lifecycle_apply('example',other_body,'paired')['status'],'uncertain')
        self.assertEqual(self.launch.call_count,2)

    def test_tampered_review_target_and_invalid_shapes_do_not_admit_work(self):
        for selected in ({**self.selection(),'action':[]}, {**self.selection(),'extra':'field'},
                         {**self.selection('service-data-restore'),'service':'incompatible'}):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                manager_service_data.reviewed(self.app.store,self.config,selected)
        review = self.review()
        saved = self.app.store.get('reviews',review['id'])
        saved['plan']['service_data']['values']['volume'] = 'different'
        self.app.store.put('reviews',review['id'],saved)
        with self.assertRaisesRegex(ValueError,'review changed'):
            self.app.lifecycle_apply('example',self.body(review),'paired')
        self.launch.assert_not_called()

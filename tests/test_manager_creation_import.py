"""A manager settings import creates from the inspected ZIP and explicit local choices."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import creation, manager_creation, operations, sandbox, settings_transfer
import test_manager as fixture
import test_manager_creation as creation_fixture


class ArchiveCreation(unittest.TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        self.host = Path(outside.name)
        self.workspace = self.host / 'project'
        self.workspace.mkdir()
        self.keep = self.workspace / 'user.txt'
        self.keep.write_text('Keep this project.')
        self.reports = self.host / 'reports'
        self.reports.mkdir()
        self.enterContext(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.host / 'home-config')}))
        package = self.state / 'applied-profile'
        package.mkdir()
        (package / 'profile.json').write_text('{"name":"archived-profile","version":1}')
        (package / 'profile.md').write_text('Use the imported project tools.')
        (package / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
        (package / 'empty').mkdir()
        executable = package / 'prepare'
        executable.write_text('#!/bin/sh\nexit 0\n')
        executable.chmod(0o751)
        self.config.update(profile=sandbox.load_profile(str(package)), primary_agent='pi', working_directory='.',
            extra_folders=[{'source': '/sender/reports', 'name': 'reports', 'read_only': True}],
            aws_access={'profile': 'sender-only', 'region': 'eu-west-1', 'role': 'arn:aws:iam::123456789012:role/example',
                        'grants': [{'Action': 's3:GetObject', 'Resource': 'arn:aws:s3:::example/*'}]})
        (self.state / 'config.json').write_text(json.dumps(self.config))
        self.archive = self.host / 'settings.zip'
        settings_transfer.export(self.state, self.archive)
        self.archive.chmod(0o640)
        self.source_bytes = self.archive.read_bytes()
        self.select = {'id': secrets.token_hex(16), 'revision': 0, 'source': str(self.archive)}
        self.enterContext(patch.object(operations.Service, 'check_creation', autospec=True,
            return_value=creation.ResourceConflicts('podman', None, (), ())))
        self.controller_type = creation.Creation

    def prepare(self):
        data = self.app.creation_import(self.select)
        saved = data['draft']
        values = dict(saved['sections'][0]['values'], name='imported-example', workspace=str(self.workspace),
                      extra_folders=[{'name': 'reports', 'source': str(self.reports), 'read_only': True}])
        from ai_sandbox_factory import manager_creation_choices
        control = manager_creation_choices.flatten(data['controls'])['connector:aws']
        sections = [{'section':'connector:aws', 'values':{'access_profile':'custom', 'profile':'local-recipient',
                                                          'settings_revision': control['settings_revision']}}]
        saved = self.app.creation_draft({'id': saved['id'], 'revision': saved['revision'], 'values': values, 'sections': sections})
        return data, saved

    def test_inspect_retry_review_and_worker_keep_the_exact_file_and_recipient(self):
        data, saved = self.prepare()
        self.assertTrue(data['archive']['requirements']['aws_access'])
        self.assertEqual(data['values']['workspace'], '')
        self.assertNotIn('defaults_receipt', data['values'])
        moved = self.archive.rename(self.host / 'moved.zip')
        self.assertEqual(self.app.creation_import(self.select)['draft'], saved)
        with self.assertRaisesRegex(ValueError, 'another source'):
            self.app.creation_import({**self.select, 'source': str(moved)})
        review = self.app.creation_review({'draft': saved['id'], 'revision': saved['revision']}, 'session')
        record = self.app.store.get('reviews', review['id'])
        self.assertNotIn('factory-settings-', json.dumps(record))
        self.assertNotIn('sender-only', json.dumps(review))
        body = {'review': review['id'], 'invocation': secrets.token_hex(16)}
        staged = []
        def leaf(service, draft, keys, token, log):
            path = Path(draft['profile'])
            self.assertTrue((path / 'empty').is_dir())
            self.assertEqual((path / 'prepare').stat().st_mode & 0o777, 0o751)
            self.assertEqual(draft['_frozen_inputs']['profile']['path'], str(path))
            self.assertEqual(draft['aws_access']['profile'], 'local-recipient')
            self.assertEqual(draft['extra_folders'][0]['source'], str(self.reports))
            self.assertFalse(keys)
            staged.append(path)
            creation_fixture.Creation.leaf(self, service, draft, keys, token, log)
        job = creation_fixture.Creation.run_worker(self, body, leaf)
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(len(staged), 1)
        self.assertFalse(staged[0].exists())
        self.assertEqual(self.app.creation_apply({**body,'lookup_only': True}, 'cold-session')['id'], job['id'])
        self.assertEqual(self.keep.read_text(), 'Keep this project.')
        self.assertEqual(moved.read_bytes(), self.source_bytes)

    def test_forks_and_discard_preserve_referenced_and_substituted_archives(self):
        _, saved = self.prepare()
        values = saved['sections'][0]['values']
        clone = self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': values})
        archive = self.app.store.path / 'transfers' / (values['import_id'] + '.zip')
        with self.assertRaisesRegex(ValueError, 'newer'):
            self.app.discard_draft(saved['id'], saved['revision'] - 1)
        self.app.discard_draft(saved['id'], saved['revision'])
        self.assertEqual(archive.read_bytes(), self.source_bytes)
        self.app.discard_draft(clone['id'], clone['revision'])
        self.assertFalse(archive.exists())
        self.assertEqual(self.archive.read_bytes(), self.source_bytes)
        data = self.app.creation_import({**self.select, 'id': secrets.token_hex(16)})
        draft = data['draft']
        stage = self.app.store.path / 'transfers' / (draft['id'] + '.zip')
        stage.unlink()
        stage.write_text('An unrelated replacement')
        stage.chmod(0o400)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.app.discard_draft(draft['id'], draft['revision'])
        self.assertEqual(stage.read_text(), 'An unrelated replacement')
        self.assertEqual(self.app.store.get('drafts', draft['id']), draft)

    def test_receipt_failure_after_replacement_keeps_verified_snapshot_for_exact_retry(self):
        from ai_sandbox_factory import manager_store
        transfers = self.app.store.path / 'transfers'
        key = self.select['id']
        receipt = transfers / (key + '.json')
        original_fsync = os.fsync
        failed = False
        def fsync(fd):
            nonlocal failed
            info = os.fstat(fd)
            if receipt.is_file() and json.loads(receipt.read_text()).get('sha256') and not failed:
                parent = transfers.stat()
                if (info.st_dev, info.st_ino) == (parent.st_dev, parent.st_ino):
                    failed = True
                    raise OSError('Synthetic receipt durability failure after replacement.')
            return original_fsync(fd)
        with patch.object(manager_store.os, 'fsync', side_effect=fsync), self.assertRaisesRegex(OSError, 'receipt durability'):
            self.app.creation_import(self.select)
        self.assertTrue(failed)
        self.assertEqual((transfers / (key + '.zip')).read_bytes(), self.source_bytes)
        moved = self.archive.rename(self.host / 'retained-original.zip')
        recovered = self.app.creation_import(self.select)
        self.assertEqual(recovered['draft']['id'], key)
        self.assertEqual(recovered['archive']['sha256'], self.app.store.get('transfers', key)['sha256'])
        self.assertEqual(moved.read_bytes(), self.source_bytes)

    def interrupt_capture(self, phase):
        code = '''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from ai_sandbox_factory import manager_application, manager_creation_import, manager_store
phase, root, body = sys.argv[2], sys.argv[3], json.loads(sys.argv[4])
if phase == 'complete':
    original = manager_store.Store.put
    def put(self, category, key, value):
        if category == 'transfers' and value.get('sha256'):
            os._exit(91)
        return original(self, category, key, value)
    manager_store.Store.put = put
else:
    def copy(store, selected, destination):
        destination.write(b'An interrupted partial ZIP')
        destination.flush()
        os.fsync(destination.fileno())
        os._exit(91)
    manager_creation_import._copy_source = copy
manager_application.Application(root).creation_import(body)
'''
        result = subprocess.run([sys.executable, '-c', code, str(Path(__file__).resolve().parents[1]),
                                 phase, str(self.root), json.dumps(self.select)],
                                cwd=self.host, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 91, result.stderr)
        pending = self.app.store.get('transfers', self.select['id'])
        self.assertEqual(pending['source'], str(self.archive))
        self.assertNotIn('sha256', pending)
        return self.app.store.path / 'transfers' / (self.select['id'] + '.zip')

    def test_process_death_before_final_receipt_recovers_without_original_source(self):
        stage = self.interrupt_capture('complete')
        moved = self.archive.rename(self.host / 'moved-original.zip')
        with patch('ai_sandbox_factory.manager_creation_import._copy_source', side_effect=AssertionError('Must not repeat the source read')):
            recovered = self.app.creation_import(self.select)
        self.assertEqual(recovered['draft']['id'], self.select['id'])
        self.assertEqual(recovered['values']['archive_path'], str(self.archive))
        self.assertEqual(stage.read_bytes(), self.source_bytes)
        self.assertEqual(moved.read_bytes(), self.source_bytes)

    def test_partial_interrupted_copy_is_kept_and_a_separate_inspection_is_explicit(self):
        stage = self.interrupt_capture('partial')
        partial = stage.read_bytes()
        with patch('ai_sandbox_factory.manager_creation_import._copy_source', side_effect=AssertionError('Must not repeat the source read')):
            with self.assertRaisesRegex(ValueError, 'interrupted settings copy.*kept'):
                self.app.creation_import(self.select)
        self.assertEqual(stage.read_bytes(), partial)
        self.assertNotIn('sha256', self.app.store.get('transfers', self.select['id']))
        fresh = self.app.creation_import({**self.select, 'id': secrets.token_hex(16)})
        self.assertNotEqual(fresh['draft']['id'], self.select['id'])
        self.assertEqual(stage.read_bytes(), partial)
        self.assertEqual(self.archive.read_bytes(), self.source_bytes)

    def test_unrecorded_stage_is_not_associated_with_a_new_source(self):
        stage = self.app.store.path / 'transfers' / (self.select['id'] + '.zip')
        stage.parent.mkdir(mode=0o700, exist_ok=True)
        stage.write_bytes(b'Unknown retained work')
        stage.chmod(0o400)
        with self.assertRaisesRegex(ValueError, 'unrecorded settings copy is retained'):
            self.app.creation_import(self.select)
        self.assertEqual(stage.read_bytes(), b'Unknown retained work')
        self.assertIsNone(self.app.store.get('transfers', self.select['id']))

    def test_stale_inputs_and_failed_jobs_keep_draft_and_source(self):
        _, saved = self.prepare()
        review = self.app.creation_review({'draft': saved['id'], 'revision': saved['revision']}, 'session')
        body = {'review': review['id'], 'invocation': secrets.token_hex(16)}
        def fail(service, draft, keys, token, log):
            raise ValueError('Synthetic import failure.')
        job = creation_fixture.Creation.run_worker(self, body, fail)
        self.assertEqual(job['status'], 'failed', job)
        self.app.discard_draft(saved['id'], saved['revision'])
        stage = self.app.store.path / 'transfers' / (saved['id'] + '.zip')
        self.assertTrue(stage.is_file())
        self.assertEqual(self.app.creation_apply(body, 'recovery')['id'], job['id'])
        self.assertEqual(self.archive.read_bytes(), self.source_bytes)
        self.assertEqual(self.keep.read_text(), 'Keep this project.')

    def test_private_tree_alias_and_forged_or_unresolved_local_bindings(self):
        private = self.app.store.path / 'private.zip'
        shutil.copyfile(self.archive, private)
        alias = self.host / 'alias.zip'
        alias.symlink_to(private)
        with self.assertRaisesRegex(ValueError, 'outside Factory'):
            self.app.creation_import({**self.select, 'source': str(alias)})
        data = self.app.creation_import(self.select)
        values = {**data['values'], 'name': 'recipient', 'workspace': str(self.workspace)}
        with self.assertRaisesRegex(ValueError, 'one creation source'):
            self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': {**values, 'source':'example'}})
        with self.assertRaisesRegex(ValueError, 'another Factory root'):
            self.app.creation_choices({'values': {**values, 'import_id':'f'*32}})
        saved = self.app.creation_draft({'id': data['draft']['id'], 'revision': 1, 'values': {**values, 'extra_folders':[]}})
        with self.assertRaisesRegex(ValueError, 'AWS'):
            self.app.creation_review({'draft':saved['id'], 'revision':saved['revision']}, 'session')
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_host_folder_alias_retargeting_after_review_is_rejected_before_admission(self):
        data, saved = self.prepare()
        alias = self.host / 'selected-reports'
        alias.symlink_to(self.reports, target_is_directory=True)
        values = dict(saved['sections'][0]['values'], extra_folders=[{'name':'reports','source':str(alias),'read_only':True}])
        saved = self.app.creation_draft({'id':saved['id'], 'revision':saved['revision'], 'values':values, 'sections':saved['sections'][1:]})
        review = self.app.creation_review({'draft':saved['id'], 'revision':saved['revision']}, 'session')
        other = self.host / 'other'
        other.mkdir()
        alias.unlink()
        alias.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'local folder'):
            self.app.creation_apply({'review':review['id'], 'invocation':secrets.token_hex(16)}, 'session')
        self.assertEqual(self.app.store.list('jobs'), [])
        self.assertEqual(self.app.store.get('drafts', saved['id']), saved)

    def test_archived_connector_token_is_explicit_route_bound_and_survives_later_creation_failure(self):
        from ai_sandbox_factory import connectors, manager_creation_choices, provider_credentials
        from unittest.mock import Mock
        manifest = {'id':'status', 'version':1, 'title':'Status', 'description':'Review status',
                    'documentation':'Read status.', 'operations':{'latest':'https://archive.fixture.test/latest'}}
        plugin = connectors._parse(manifest, 'status')
        manifests = self.state / 'connector-manifests'
        manifests.mkdir()
        (manifests / 'status.json').write_text(json.dumps(manifest))
        self.config.update(connector_ids=['status'], connector_operations={'status':['latest']})
        (self.state / 'config.json').write_text(json.dumps(self.config))
        self.archive.unlink()
        settings_transfer.export(self.state, self.archive)
        store = Mock(spec=['get_password','set_password'])
        saved_tokens = {}
        store.get_password.side_effect = lambda key, user: saved_tokens.get((key, user))
        store.set_password.side_effect = lambda key, user, value: saved_tokens.update({(key,user):value})
        self.enterContext(patch.object(provider_credentials, 'os_store', autospec=True, return_value=store))
        data, saved = self.prepare()
        revision = manager_creation_choices.flatten(data['controls'])['connector:status']['settings_revision']
        with self.assertRaisesRegex(ValueError, 'token'):
            self.app.creation_review({'draft': saved['id'], 'revision': saved['revision']}, 'session')
        sections = [*saved['sections'][1:], {'section':'connector:status','values':{'write_token':True,'settings_revision':revision}}]
        saved = self.app.creation_draft({'id':saved['id'],'revision':saved['revision'],'values':saved['sections'][0]['values'],
                                        'sections':sections})
        private = {'connector_tokens':{'status':'synthetic-service-token'}}
        review = self.app.creation_review({'draft':saved['id'],'revision':saved['revision'],'credentials':private}, 'session')
        store.set_password.assert_not_called()
        self.assertIn('Save workstation token for status', json.dumps(review))
        self.assertIn('https://archive.fixture.test/latest', json.dumps(review))
        body = {'review':review['id'], 'invocation':secrets.token_hex(16), 'credentials':private}
        with self.assertRaisesRegex(ValueError, 'private|changed'):
            self.app.creation_apply({**body, 'credentials':{'connector_tokens':{'status':'different-token'}}}, 'session')
        store.set_password.assert_not_called()
        def fail(service, draft, keys, token, log):
            self.assertTrue(connectors.has_token(plugin))
            raise ValueError('Synthetic failure after connector setup.')
        job = creation_fixture.Creation.run_worker(self, body, fail)
        self.assertEqual(job['status'], 'failed', job)
        self.assertIn({'id':'connector-token-status','label':'Save workstation token for Status','status':'completed'}, job['steps'])
        self.assertEqual(self.app.creation_apply({k:v for k,v in body.items() if k != 'credentials'}, 'restarted')['id'],job['id'])
        store.set_password.assert_called_once_with(plugin.service, plugin.account, 'synthetic-service-token')
        for kind in ('reviews','drafts','jobs'):
            self.assertNotIn('synthetic-service-token', json.dumps(self.app.store.list(kind)))

    def test_cancelled_archive_creation_keeps_source_and_project(self):
        _, saved = self.prepare()
        review = self.app.creation_review({'draft':saved['id'],'revision':saved['revision']}, 'session')
        body = {'review':review['id'], 'invocation':secrets.token_hex(16)}
        job = creation_fixture.Creation.run_worker(self, body, self.fail, cancel=True)
        self.assertEqual(job['status'], 'cancelled', job)
        self.assertEqual(job['cancel_status'], 'accepted')
        self.assertEqual(self.app.store.get('drafts',saved['id']),saved)
        self.assertEqual(self.keep.read_text(),'Keep this project.')
        self.assertEqual(self.archive.read_bytes(),self.source_bytes)

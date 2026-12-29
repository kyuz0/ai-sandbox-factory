"""Immutable host reviews, shared-job arbitration and trustworthy request outcomes."""
from contextlib import contextmanager, nullcontext, redirect_stdout
import fcntl
import hashlib
import io
import json
from pathlib import Path
import secrets
import os
import signal
import subprocess
import sys
import tempfile
import time
from threading import Event, Thread
import unittest
from unittest.mock import patch

from ai_sandbox_factory import operation_locks, operations, request_access, sandbox, settings_jobs, settings_requests, settings_plan, system_packages
from ai_sandbox_factory import host_platform, scratch, scratch_dispatch, scratch_policy
from ai_sandbox_factory.connectors.companion.request_broker import Receiver
from ai_sandbox_factory.connectors.companion.request_store import Store
from ai_sandbox_factory.containers.dev.shared import request_contract as contract
from ai_sandbox_factory.sandbox_options import write_json


class HostRequests(unittest.TestCase):
    def test_confirmed_unsupported_schema_withdraws_authority_but_probe_failure_preserves_it(self):
        workspace={'State':{'Running':True},'Mounts':[{'Destination':request_access.MOUNT,
                   'Name':request_access.names(self.config,self.root)[1],'RW':False}]}
        manifest=request_access.runtime(self.state,self.config)/'settings-request.json'
        request_access._write(manifest,{'version':1,'token':self.token})
        with patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],125,'','Synthetic engine connection reset')), \
                redirect_stdout(io.StringIO()):
            request_access.prepare(self.config,self.state,workspace,None)
        self.assertEqual(self.store.authenticate(self.token),self.instance)
        self.assertTrue(request_access.enrollment(self.config,self.state).get('committed',True))
        self.assertTrue(manifest.exists())
        with patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],0,'{}','')), \
                patch.object(request_access,'_owned',return_value={'State':{'Running':True}}),redirect_stdout(io.StringIO()):
            request_access.prepare(self.config,self.state,workspace,None)
        self.assertFalse(manifest.exists())
        value=request_access.enrollment(self.config,self.state)
        self.assertTrue(value['disabled'])
        self.assertFalse(value['committed'])
        with self.assertRaises(PermissionError):
            self.store.authenticate(self.token)
        request_access.restore_connection(self.config,self.state,workspace)
        # A later transport failure while restoring a supported helper cannot
        # reuse the candidate's earlier acknowledged withdrawal as readiness.
        with patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],125,'','Original helper probe connection reset')), \
                redirect_stdout(io.StringIO()):
            request_access.prepare(self.config,self.state,workspace,None)
        with self.assertRaisesRegex(ValueError,'Original helper probe connection reset'):
            request_access.restore_connection(self.config,self.state,workspace)

    def test_rollback_without_a_previous_workspace_withdraws_candidate_registration(self):
        manifest=request_access.runtime(self.state,self.config)/'settings-request.json'
        request_access._write(manifest,{'version':1,'token':self.token})
        with patch.object(request_access,'_owned',return_value={'State':{'Running':True}}):
            request_access.restore_connection(self.config,self.state,None)
        self.assertFalse(manifest.exists())
        value=request_access.enrollment(self.config,self.state)
        self.assertTrue(value['disabled'])
        self.assertFalse(value['committed'])
        with self.assertRaises(PermissionError):
            self.store.authenticate(self.token)

    def test_rollback_to_no_helper_disables_candidate_token_and_preserves_peer_and_retry_identity(self):
        peer,token=secrets.token_hex(16),secrets.token_urlsafe(32)
        self.store.register(peer,hashlib.sha256(token.encode()).hexdigest(),list(contract.INTENTS))
        self.assertEqual(self.store.authenticate(self.token),self.instance)
        with patch.object(request_access,'_owned',return_value={'State':{'Running':True}}):
            request_access._withdraw(self.config,self.state)
        value=request_access.enrollment(self.config,self.state)
        self.assertFalse(value['committed'])
        self.assertTrue(value['disabled'])
        with self.assertRaises(PermissionError):
            self.store.authenticate(self.token)
        self.assertEqual(self.store.authenticate(token),peer)
        with self.assertRaisesRegex(ValueError,'not installed'):
            self.requests._context('example')
        with patch.object(request_access,'disable') as disable:
            request_access._withdraw(self.config,self.state)
            disable.assert_not_called()
        self.store.register(self.instance,hashlib.sha256(self.token.encode()).hexdigest(),list(contract.INTENTS))
        self.assertEqual(self.store.authenticate(self.token),self.instance)

    def test_running_rollback_exposes_failed_withdrawal_until_exact_retry_is_confirmed(self):
        record={'State':{'Running':True},'Mounts':[]}
        with patch.object(request_access,'disable',side_effect=OSError('Receiver disable connection reset')):
            with self.assertRaisesRegex(OSError,'Receiver disable'):
                request_access._withdraw(self.config,self.state)
        value=request_access.enrollment(self.config,self.state)
        self.assertFalse(value['committed'])
        self.assertFalse(value.get('disabled',False))
        write_json(request_access.directory(self.state)/'availability.json',{'available':False,'message':'Receiver disable connection reset'})
        with self.assertRaisesRegex(ValueError,'restore.*Receiver disable'):
            request_access.restore_connection(self.config,self.state,record)
        with patch.object(request_access,'_owned',return_value={'State':{'Running':True}}):
            request_access._withdraw(self.config,self.state)
        with redirect_stdout(io.StringIO()):
            request_access.prepare(self.config,self.state,record,None)
        request_access.restore_connection(self.config,self.state,record)
        with self.assertRaises(PermissionError):
            self.store.authenticate(self.token)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'example'
        self.state.mkdir()
        self.locks = self.root / 'locks'
        self.locks.mkdir()
        lock_patch = patch.object(operation_locks, 'private_runtime_dir', return_value=self.locks)
        lock_patch.start()
        self.addCleanup(lock_patch.stop)
        self.config = {'name': 'example', 'engine': 'podman', 'network': 'allowlist', 'options': {}, 'model_providers': []}
        write_json(self.state / 'config.json', self.config)
        (self.state / 'allowlist.txt').write_text('# Keep this comment\nexisting.example:443\n')
        self.instance = secrets.token_hex(16)
        self.token = secrets.token_urlsafe(32)
        request_access._write(request_access.directory(self.state) / 'enrollment.json', {
            'version': 1, 'root': request_access.identity(self.config, self.root), 'name': 'example',
            'instance': self.instance, 'token': self.token})
        self.store = Store(self.root / 'receiver.sqlite')
        self.addCleanup(self.store.close)
        self.store.register(self.instance, hashlib.sha256(self.token.encode()).hexdigest(), list(contract.INTENTS))
        self.receiver = Receiver(self.store)
        self.control = patch.object(request_access, 'control', side_effect=lambda config, root, value, **kw: self.receiver.control(value)).start()
        self.addCleanup(patch.stopall)
        self.requests = settings_requests.Requests(operations.Service(self.root))
        # Ordinary request fixtures already grant their configured repository.
        # The prerequisite-specific cases below deliberately revoke that grant.
        self.repositories = patch.object(system_packages, 'repository_destinations', autospec=True,
            return_value=[{'host': 'existing.example', 'port': 443}]).start()
        self.request = {'version': 1, 'intent': {'type': contract.DESTINATIONS,
            'destinations': [{'host': 'docs.example', 'port': 443}]}, 'reason': 'Read the task documentation.'}

    def submit(self, request=None):
        return self.store.submit(self.instance, request or self.request)['id']

    def packages(self, names=None):
        return {'version': 1, 'intent': {'type': contract.PACKAGES, 'packages': names or ['hello']},
                'reason': 'The task needs this command-line program.'}

    def test_package_prerequisites_share_the_exact_review_and_bound_batch(self):
        self.repositories.return_value = [{'host': 'deb.debian.org', 'port': 80},
                                         {'host': 'security.debian.org', 'port': 443}]
        identifier = self.submit(self.packages(['jq']))
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}):
            review = self.requests.review('example', identifier)
            self.assertTrue(review['ready'])
            self.assertEqual(review['approve_label'], 'Approve changes')
            self.assertEqual([row['label'] for row in review['groups']], ['Allowed destinations', 'Install system packages'])
            self.assertEqual(review['groups'][0]['summary'], ['Allow deb.debian.org:80', 'Allow security.debian.org:443'])
            self.assertIn('before APT runs', ' '.join(review['notes']))
            self.assertEqual((self.state / 'allowlist.txt').read_text(), '# Keep this comment\nexisting.example:443\n')
            with patch.object(settings_jobs, 'start_job', autospec=True, return_value={'status': 'running'}) as launch:
                self.requests.approve('example', review['review_id'])
        plan = launch.call_args.args[1]
        self.assertEqual(plan['operation'], 'batch')
        self.assertEqual(plan['section_steps'], {contract.DESTINATIONS: ['configuration'], contract.PACKAGES: ['packages']})
        self.assertNotIn('network', plan['changes'])
        self.assertIn('# Keep this comment\nexisting.example:443\n', plan['changes']['allowlist'])
        self.assertIn('deb.debian.org:80\n', plan['changes']['allowlist'])
        binding = launch.call_args.kwargs['request_binding']
        settings_requests.verify_worker(self.state, binding, settings_requests.execution(plan), review['revision'])
        changed = {**plan, 'changes': {**plan['changes'], 'allowlist': 'evil.example:443\n'}}
        with self.assertRaisesRegex(ValueError, 'no longer matches'):
            settings_requests.verify_worker(self.state, binding, settings_requests.execution(changed), review['revision'])

    def test_changed_repositories_invalidate_approval_and_keep_request_pending(self):
        self.repositories.return_value = [{'host': 'deb.debian.org', 'port': 80}]
        identifier = self.submit(self.packages())
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}):
            review = self.requests.review('example', identifier)
            self.repositories.return_value = [{'host': 'other.example', 'port': 443}]
            with patch.object(settings_jobs, 'start_job') as launch, self.assertRaisesRegex(ValueError, 'effects changed'):
                self.requests.approve('example', review['review_id'])
            launch.assert_not_called()
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        self.assertNotIn('deb.debian.org', (self.state / 'allowlist.txt').read_text())

    def test_missing_network_capability_blocks_prerequisite_review_without_install(self):
        self.repositories.return_value = [{'host': 'deb.debian.org', 'port': 80}]
        enrolled = request_access.enrollment(self.config, self.state)
        request_access._write(request_access.directory(self.state) / 'enrollment.json',
            {**enrolled, 'capabilities': [contract.PACKAGES]})
        identifier = self.submit(self.packages())
        with patch.object(settings_jobs, 'start_job') as launch:
            review = self.requests.review('example', identifier)
            self.assertFalse(review['ready'])
            self.assertIn('deb.debian.org:80', review['message'])
            self.assertEqual(review['setup_section'], 'network')
            launch.assert_not_called()

    def test_rejection_does_not_apply_derived_repository_grants(self):
        self.repositories.return_value = [{'host': 'deb.debian.org', 'port': 80}]
        identifier = self.submit(self.packages())
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}):
            self.requests.review('example', identifier)
        self.requests.reject('example', identifier)
        self.assertNotIn('deb.debian.org', (self.state / 'allowlist.txt').read_text())

    def test_explicit_destinations_and_apt_prerequisites_form_one_group(self):
        self.repositories.return_value = [{'host': 'deb.debian.org', 'port': 80}]
        identifier = self.submit({'version': 2, 'changes': [self.request['intent'],
            {'type': contract.PACKAGES, 'packages': ['jq']}], 'reason': self.request['reason']})
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}):
            review = self.requests.review('example', identifier)
        self.assertEqual([row['label'] for row in review['groups']], ['Allowed destinations', 'Install system packages'])
        self.assertEqual(review['groups'][0]['summary'], ['Allow deb.debian.org:80', 'Allow docs.example:443'])

    def test_network_capability_revocation_prevents_admission_of_derived_grant(self):
        self.repositories.return_value = [{'host': 'deb.debian.org', 'port': 80}]
        identifier = self.submit(self.packages())
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}):
            review = self.requests.review('example', identifier)
            enrolled = request_access.enrollment(self.config, self.state)
            request_access._write(request_access.directory(self.state) / 'enrollment.json',
                {**enrolled, 'capabilities': [contract.PACKAGES]})
            with patch.object(settings_jobs, 'start_job') as launch, self.assertRaisesRegex(ValueError, 'Network requests are unavailable'):
                self.requests.approve('example', review['review_id'])
            launch.assert_not_called()
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')

    def test_existing_repository_grant_does_not_require_network_request_capability(self):
        enrolled = request_access.enrollment(self.config, self.state)
        request_access._write(request_access.directory(self.state) / 'enrollment.json',
            {**enrolled, 'capabilities': [contract.PACKAGES]})
        identifier = self.submit(self.packages())
        review = self.requests.review('example', identifier)
        self.assertTrue(review['ready'])
        self.assertEqual(review['approve_label'], 'Approve installation')
        self.assertNotIn('groups', review)

    def test_combined_request_reviews_every_area_and_launches_one_bound_job(self):
        bundle = {'version': 2, 'changes': [self.request['intent'],
                  {'type': contract.SEARCH, 'enabled': True}, {'type': contract.PACKAGES, 'packages': ['jq']}],
                  'reason': 'Read documentation and extract the supplied report.'}
        identifier = self.submit(bundle)
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}):
            review = self.requests.review('example', identifier)
            self.assertTrue(review['ready'])
            self.assertEqual([row['label'] for row in review['groups']],
                             ['Allowed destinations', 'Web Search', 'Install system packages'])
            self.assertEqual(review['groups'][2]['summary'], ['jq'])
            self.assertIn('Start a new chat to use Web Search. Your saved chats are kept.', ' '.join(review['notes']))
            with patch.object(settings_jobs, 'start_job', autospec=True, return_value={'status': 'running'}) as launch:
                result = self.requests.approve('example', review['review_id'])
        self.assertEqual(result['state'], 'applying')
        plan = launch.call_args.args[1]
        self.assertEqual(plan['operation'], 'batch')
        self.assertEqual(plan['packages'], ['jq'])
        self.assertTrue(plan['changes']['options']['web_access']['enabled'])
        self.assertIn('# Keep this comment', plan['changes']['allowlist'])
        self.assertIn('docs.example:443', plan['changes']['allowlist'])
        binding = launch.call_args.kwargs['request_binding']
        settings_requests.verify_worker(self.state, binding, settings_requests.execution(plan), review['revision'])
        changed = {**plan, 'packages': ['ripgrep']}
        with self.assertRaisesRegex(ValueError, 'no longer matches'):
            settings_requests.verify_worker(self.state, binding, settings_requests.execution(changed), review['revision'])
        settings_requests.completed(self.state, binding, {'id': binding['job'], 'status': 'failed', 'exit_code': 100,
            'steps': [{'id': 'configuration', 'label': 'Apply settings', 'status': 'completed'},
                      {'id': 'packages', 'label': 'Install system packages', 'status': 'failed'}],
            'error': 'Synthetic package index unavailable.'})
        settings_requests.finish(self.state, binding, strict=True)
        write_json(settings_jobs.directory(self.state) / 'job.json', {'id': secrets.token_hex(16), 'status': 'succeeded'})
        current = self.requests.show('example', identifier)
        self.assertEqual(current['state'], 'failed')
        self.assertEqual([row['status'] for row in current['steps']], ['completed', 'failed'])
        self.assertNotIn('Synthetic package index', self.store.public(self.store.get(self.instance))['message'])

    def test_blocked_search_in_a_bundle_keeps_all_requested_areas_visible(self):
        self.config['options'] = {'web_access': {'providers': {}, 'enabled': False}}
        write_json(self.state / 'config.json', self.config)
        request = {'version': 2, 'changes': [self.request['intent'],
                   {'type': contract.SEARCH, 'enabled': True}, {'type': contract.PACKAGES, 'packages': ['jq']}],
                   'reason': self.request['reason']}
        identifier = self.submit(request)
        review = self.requests.review('example', identifier)
        self.assertFalse(review['ready'])
        self.assertEqual([row['label'] for row in review['groups']],
                         ['Allowed destinations', 'Web Search', 'Install system packages'])
        self.assertIn('jq', review['summary'])
        self.assertIn('no ready provider', review['message'])
        self.assertFalse((self.state / 'settings-requests/review.json').exists())

    def test_package_request_reviews_and_launches_only_the_exact_install(self):
        identifier = self.submit(self.packages(['jq', 'hello', 'jq']))
        with patch.object(system_packages, 'install') as install:
            review = self.requests.review('example', identifier)
            self.assertEqual(review['summary'], ['hello', 'jq'])
            self.assertEqual(review['approve_label'], 'Approve installation')
            self.assertEqual(review['runtime_effect'], 'install')
            self.assertIn('root inside this sandbox', '\n'.join(review['notes']))
            self.assertIn('upgrade existing packages', '\n'.join(review['notes']))
            self.assertIn('failed install', '\n'.join(review['notes']))
            self.assertEqual(review['information'],list(system_packages.INSTALL_NOTES))
            self.assertEqual(self.requests.show('example')['summary'], review['summary'])
            install.assert_not_called()
            with patch.object(settings_jobs, 'start_job', return_value={'status': 'running'}) as launch:
                result = self.requests.approve('example', review['review_id'])
            self.assertEqual(result['state'], 'applying')
            plan = launch.call_args.args[1]
            self.assertEqual(plan['operation'], 'install-system-packages')
            self.assertEqual(plan['packages'], ['hello', 'jq'])
            self.assertNotIn('changes', plan)

    def test_package_rejection_cancellation_and_stale_review_do_not_install(self):
        with patch.object(system_packages, 'install') as install, patch.object(settings_jobs, 'start_job') as launch:
            first = self.submit(self.packages())
            self.requests.review('example', first)
            self.requests.reject('example', first)
            second = self.submit(self.packages())
            review = self.requests.review('example', second)
            self.store.decide(self.instance, second, 'cancelled')
            with self.assertRaisesRegex(ValueError, 'no longer current'):
                self.requests.approve('example', review['review_id'])
            third = self.submit(self.packages())
            review = self.requests.review('example', third)
            (self.state / 'allowlist.txt').write_text('changed.example:443\n')
            with self.assertRaisesRegex(ValueError, 'changed after review'):
                self.requests.approve('example', review['review_id'])
            install.assert_not_called()
            launch.assert_not_called()

    def test_package_worker_rejects_changes_and_other_work_before_any_effect(self):
        from copy import deepcopy
        request_id = self.submit(self.packages())
        review = self.requests.review('example', request_id)
        with patch.object(settings_jobs, 'start_job', return_value={'status':'running'}):
            self.requests.approve('example', review['review_id'])
        receipt_path = self.state / 'settings-requests/job.json'
        original = json.loads(receipt_path.read_text())
        binding = original['binding']
        base = {'operation':'install-system-packages','packages':['hello'],'settings_request':binding}
        mutations = [dict(base, packages=['curl']), dict(base, operation='update'),
                     dict(base, skill_import={'rows':[]}), dict(base, destination='/tmp/unreviewed'),
                     {k:v for k,v in base.items() if k!='settings_request'}]
        for value, keys in [(value,{}) for value in mutations] + [(base,{'provider':'private-fixture'})]:
            with self.subTest(value=value, keys=bool(keys)):
                write_json(receipt_path, original)
                directory = settings_jobs.directory(self.state)
                write_json(directory/'request.json', deepcopy(value))
                write_json(directory/'job.json', {'id':binding['job'],'request_id':request_id,
                           'status':'running','title':'Install requested packages'})
                (directory/'job.log').write_text('Fixture diagnostic from the owned worker.\n')
                with (directory/'job.lock').open('a+') as lock, \
                        patch.object(settings_jobs.subprocess,'run') as run, \
                        patch.object(settings_jobs.browser_features,'import_skills') as skills, \
                        patch.object(settings_jobs,'apply_search') as search:
                    result = settings_jobs.run_job(self.state,review['revision'],os.dup(lock.fileno()),keys=keys)
                run.assert_not_called(); skills.assert_not_called(); search.assert_not_called()
                self.assertEqual(result,binding)
                self.assertEqual(json.loads(receipt_path.read_text())['state'],'failed')
        write_json(receipt_path,original)
        directory = settings_jobs.directory(self.state)
        write_json(directory/'request.json',base)
        write_json(directory/'job.json',{'id':binding['job'],'request_id':request_id,'status':'running'})
        with (directory/'job.lock').open('a+') as lock, \
                patch.object(settings_jobs.subprocess,'run',return_value=subprocess.CompletedProcess([],0)) as run:
            settings_jobs.run_job(self.state,review['revision'],os.dup(lock.fileno()))
        self.assertEqual(run.call_args.args[0][-5:], ['install-system-packages','example','--revision',review['revision'],'hello'])
        self.assertEqual(json.loads(receipt_path.read_text())['state'],'applied')

    def test_missing_or_corrupt_receipt_stops_install_and_preserves_diagnostic(self):
        for content in (None, '{broken', '[]', 'read-denied'):
            with self.subTest(content=content):
                request_id=self.submit(self.packages())
                review=self.requests.review('example',request_id)
                with patch.object(settings_jobs,'start_job',return_value={'status':'running'}):
                    self.requests.approve('example',review['review_id'])
                receipt_path=self.state/'settings-requests/job.json'
                binding=json.loads(receipt_path.read_text())['binding']
                if content is None:
                    receipt_path.unlink()
                elif content != 'read-denied':
                    receipt_path.write_text(content)
                directory=settings_jobs.directory(self.state)
                write_json(directory/'request.json',{'operation':'install-system-packages','packages':['hello'],'settings_request':binding})
                write_json(directory/'job.json',{'id':binding['job'],'request_id':request_id,'status':'running'})
                (directory/'job.log').write_text('Owned package worker diagnostic.\n')
                with (directory/'job.lock').open('a+') as lock, patch.object(settings_jobs.subprocess,'run') as run, \
                        (patch.object(settings_requests,'worker_binding',side_effect=PermissionError('Receipt read denied'))
                         if content=='read-denied' else nullcontext()):
                    settings_jobs.run_job(self.state,review['revision'],os.dup(lock.fileno()))
                run.assert_not_called()
                self.assertEqual(json.loads((directory/'job.json').read_text())['status'],'failed')
                result=self.requests.show('example',request_id)
                self.assertEqual(result['state'],'interrupted')
                self.assertIn('Owned package worker diagnostic',result['host_error'])
                # A corrupt old receipt cannot disable an unrelated ordinary
                # host-authorized install after the requested job is terminal.
                receipt_path.write_text('{broken')
                write_json(directory/'job.json',{'id':secrets.token_hex(16),'status':'running'})
                write_json(directory/'request.json',{'operation':'install-system-packages','packages':['jq']})
                with (directory/'job.lock').open('a+') as lock, \
                        patch.object(settings_jobs.subprocess,'run',return_value=subprocess.CompletedProcess([],0)) as run:
                    settings_jobs.run_job(self.state,review['revision'],os.dup(lock.fileno()))
                self.assertEqual(run.call_args.args[0][-1],'jq')
                self.assertEqual(json.loads((directory/'job.json').read_text())['status'],'succeeded')

    def test_package_failure_keeps_repository_diagnostic_after_job_rotation(self):
        request_id = self.submit(self.packages())
        review = self.requests.review('example', request_id)
        with patch.object(settings_jobs,'start_job',return_value={'status':'running'}):
            self.requests.approve('example',review['review_id'])
        receipt = json.loads((self.state/'settings-requests/job.json').read_text())
        detail = 'APT HTTP 403 from deb.debian.org:80; repository access blocked.'
        settings_requests.completed(self.state,receipt['binding'],{'id':receipt['binding']['job'],
            'status':'failed','exit_code':100,'error':'APT could not install hello (exit 100).','output':detail})
        write_json(settings_jobs.directory(self.state)/'job.json',{'id':secrets.token_hex(16),'status':'succeeded'})
        host = self.requests.show('example',request_id)
        self.assertIn(detail,host['host_error'])
        public = json.dumps(self.store.public(self.store.get(self.instance)))
        self.assertNotIn('deb.debian.org',public)
        self.assertIn('exit 100',public)

    def save_config(self, **changes):
        self.config.update(changes)
        write_json(self.state / 'config.json', self.config)

    def scratch_fixture(self, **policy):
        self.enterContext(patch.object(host_platform, 'require_scratch'))
        self.save_config(scratch_vm=policy)
        value = request_access.enrollment(self.config, self.state)
        value.update(committed=True, capabilities=list(contract.INTENTS), scratch_epoch=secrets.token_hex(16))
        request_access._write(request_access.directory(self.state) / 'enrollment.json', value)
        request_access._write(request_access.directory(self.state) / 'availability.json', {'available': True})
        self.enterContext(patch.object(host_platform, 'private_runtime_dir', return_value=self.locks))
        self.workspace = {'Id': secrets.token_hex(16), 'State': {'Running': True}}
        self.enterContext(patch.object(sandbox, 'inspect', autospec=True, return_value=self.workspace))
        self.launch = self.enterContext(patch.object(settings_jobs, 'start_job', autospec=True,
                                                  return_value={'status': 'running'}))
        self.snapshot = request_access.runtime(self.state, self.config) / 'scratch-status.json'
        with patch.object(host_platform, 'reap_background'), patch.object(subprocess, 'Popen') as spawn:
            scratch_dispatch.ensure(self.config, self.state)
            self.assertEqual(spawn.call_count, int(bool(policy.get('allow') or policy.get('auto_network'))))
            if spawn.called:
                self.assertEqual(len(spawn.call_args.kwargs['pass_fds']), 1)
                self.assertNotIn(self.token, str(spawn.call_args))
        snapshot = json.loads(self.snapshot.read_text())
        self.assertNotIn(self.token, self.snapshot.read_text())
        self.assertNotIn(str(self.root), self.snapshot.read_text())
        self.assertNotIn('ssh', snapshot)
        self.assertEqual(snapshot['state'], 'absent')
        self.assertIn('submit scratch_vm create', snapshot['guidance'])
        self.assertIn('Use defaults for routine tasks', snapshot['guidance'])
        self.assertIn('explain why and ask for the change', snapshot['guidance'])
        self.assertIn('VM access to workspace services only', snapshot['guidance'])
        return snapshot['revision']

    def request_vm(self, revision, kind='scratch_vm', **params):
        request = dict(version=2, reason='Use an isolated guest for the task.',
                       changes=[dict(type=kind, revision=revision, **params)])
        return self.submit(request)

    def test_scratch_status_identifies_the_actual_ssh_boundary(self):
        self.scratch_fixture()
        for inner, mode, detail in [(True, 'automatic', 'bash_escalate directly'),
                                    (False, 'automatic', 'use ssh scratch'),
                                    (True, 'off', 'needs an approval mode')]:
            config = dict(self.config, options={'inner_sandbox': inner, 'approval': mode})
            scratch_dispatch.publish(config, self.state)
            hint = json.loads(self.snapshot.read_text())['guidance']
            self.assertIn(detail, hint)
            self.assertIn('/run/factory-scratch/preview 8080 in the main sandbox', hint)
            self.assertIn('use the site’s VM port', hint)
            self.assertIn('No manual tunnels', hint)
            self.assertIn('Open the returned URL with browser, verify the site', hint)
            self.assertIn('Share only the link from browser_viewer', hint)
            self.assertLess(hint.index('focus the app tab'), hint.index('browser_viewer'))
            self.assertEqual('bash_escalate' in hint, inner and mode != 'off')
        provider = host_platform.ScratchProvider('Example', 'ExampleOS', (), '.example', 'Driver', '', guest='Test OS')
        with patch.object(host_platform, 'scratch_provider', return_value=provider):
            scratch_dispatch.publish(config, self.state)
        hint = json.loads(self.snapshot.read_text())['guidance']
        self.assertIn('ssh scratch (Test OS)', hint)
        self.assertNotIn('Alpine', hint)

    def test_scratch_hermes_uses_native_preview_without_pi_tools(self):
        self.scratch_fixture()
        config = dict(self.config, primary_agent='hermes', options={'browser': False})
        scratch_dispatch.publish(config, self.state)
        hint = json.loads(self.snapshot.read_text())['guidance']
        self.assertIn('/run/factory-scratch/preview', hint)
        self.assertIn('desktop_preview', hint)
        self.assertIn('browser_exec', hint)
        self.assertIn('snapshot', hint)
        self.assertIn('scp -O', hint)
        self.assertNotIn('bash_escalate', hint)
        self.assertNotIn('browser_viewer', hint)

    def test_scratch_owner_approval_is_specific_to_one_action_and_slot(self):
        revision = self.scratch_fixture()
        identifier = self.request_vm(revision, action='create')
        with patch.object(operation_locks, 'sandbox', side_effect=AssertionError('Review must remain available')):
            self.assertIsNone(self.requests.dispatch('example', self.instance, identifier))
        review = self.requests.review('example', identifier)
        self.assertEqual(review['groups'][0]['label'], 'Scratch VM')
        self.assertIn('GiB', ' '.join(review['notes']))
        with self.assertRaisesRegex(ValueError, 'Review ID'):
            self.requests.approve('example', None)
        scratch._store(self.state, {})  # A create/delete cycle also ends in the absent state.
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.requests.approve('example', review['review_id'])
        self.launch.assert_not_called()
        self.store.decide(self.instance, identifier, 'cancelled')
        scratch_dispatch.publish(self.config, self.state)
        revision = json.loads(self.snapshot.read_text())['revision']
        identifier = self.request_vm(revision, action='create')
        review = self.requests.review('example', identifier)
        self.requests.approve('example', review['review_id'])
        plan = self.launch.call_args.args[1]
        self.assertEqual(plan['scratch']['action'], 'create')
        self.assertFalse(plan['scratch']['automatic'])
        binding = self.launch.call_args.kwargs['request_binding']
        forged = dict(plan, scratch=dict(plan['scratch'], action='reset'))
        with self.assertRaisesRegex(ValueError, 'no longer matches'):
            settings_requests.verify_worker(self.state, binding, settings_requests.execution(forged), review['revision'])
        with self.assertRaisesRegex(ValueError, 'cannot grant'):
            settings_requests.execution({'changes': {'scratch_vm': {'allow': ['reset']}}})

    def test_only_the_enrolled_running_workspace_can_use_delegation(self):
        revision = self.scratch_fixture(allow=['create'])
        identifier = self.request_vm(revision, action='create')
        dispatch = self.requests.dispatch
        self.assertIsNone(dispatch('example', secrets.token_hex(16), identifier))
        self.assertIsNone(dispatch('example', self.instance, secrets.token_hex(16)))
        with patch.dict(self.workspace, Id='replacement'):
            self.assertIsNone(dispatch('example', self.instance, identifier))
        with patch.dict(self.workspace['State'], Running=False):
            self.assertIsNone(dispatch('example', self.instance, identifier))
        self.launch.assert_not_called()
        self.assertEqual(dispatch('example', self.instance, identifier)['state'], 'applying')
        self.assertIsNone(dispatch('example', self.instance, identifier))
        self.launch.assert_called_once()
        binding = self.launch.call_args.kwargs['request_binding']
        vm = self.launch.call_args.args[1]['scratch']
        with patch.object(scratch, 'execute', autospec=True) as perform:
            with self.assertRaisesRegex(ValueError, 'no longer claimed'):
                scratch_dispatch.execute(self.state, dict(binding, job=secrets.token_hex(16)), vm)
            scratch_dispatch.pause(self.config, self.state)
            self.assertFalse(self.snapshot.exists())
            with self.assertRaisesRegex(ValueError, 'permissions changed'):
                scratch_dispatch.execute(self.state, binding, vm)
            perform.assert_not_called()

    def test_failed_registration_does_not_restore_scratch_authority_or_block_normal_start(self):
        revision = self.scratch_fixture(allow=['create'])
        identifier = self.request_vm(revision, action='create')
        directory = request_access.directory(self.state)
        request_access._write(directory / 'availability.json', {'available': False, 'message': 'Unconfirmed setup'})
        with patch.object(subprocess, 'Popen', side_effect=AssertionError('No dispatch during failed setup')):
            scratch.started(self.config, self.state)
            self.assertFalse(self.snapshot.exists())
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                self.requests.dispatch('example', self.instance, identifier)
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                self.requests.review('example', identifier)
            self.launch.assert_not_called()
            (directory / 'availability.json').unlink()
            (directory / 'enrollment.json').write_text('{broken')
            scratch.started(self.config, self.state)
            self.assertFalse(self.snapshot.exists())

    def test_scratch_size_and_erase_need_separate_owner_decisions(self):
        initial = self.scratch_fixture(allow=['create', 'start', 'stop'], auto_network=True)
        self.assertIn('request scratch_size before creation', json.loads(self.snapshot.read_text())['guidance'])
        first = self.request_vm(initial, 'scratch_size', cpus=2, memory_gib=2, disk_gib=24)
        self.assertIsNone(self.requests.dispatch('example', self.instance, first))
        notes = ' '.join(self.requests.review('example', first)['notes'])
        self.assertIn('No VM will be created', notes)
        self.assertIn('24 GiB disk', notes)
        self.store.decide(self.instance, first, 'cancelled')
        with patch.object(host_platform, 'scratch_driver') as driver, patch.object(scratch_policy, 'admit'):
            driver.return_value.inspect.return_value = dict(state='stopped', ready=False)
            scratch._store(self.state, dict(generation=secrets.token_hex(16),
                                           size=dict(cpus=1, memory_gib=2, disk_gib=12)))
            scratch_dispatch.publish(self.config, self.state)
            status = json.loads(self.snapshot.read_text())
            self.assertIn('request scratch_size for the stopped VM', status['guidance'])
            self.assertNotIn('submit scratch_vm create', status['guidance'])
            revision = status['revision']
            size = self.request_vm(revision, 'scratch_size', cpus=2, memory_gib=4, disk_gib=16)
            self.assertIsNone(self.requests.dispatch('example', self.instance, size))
            self.assertIn('4 GiB RAM', ' '.join(self.requests.review('example', size)['notes']))
            self.store.decide(self.instance, size, 'cancelled')
            for action in ('reset', 'delete'):
                identifier = self.request_vm(revision, action=action)
                self.assertIsNone(self.requests.dispatch('example', self.instance, identifier))
                self.assertIn('erases', ' '.join(self.requests.review('example', identifier)['notes']))
                self.store.decide(self.instance, identifier, 'cancelled')
            self.launch.assert_not_called()

    def test_scratch_network_delegation_runs_once_within_limits_and_keeps_owner_policy(self):
        revision = self.scratch_fixture(internet=False, ports=[3000], auto_network=True)
        for internet, ports in ((True, [3000]), (False, [4000])):
            identifier = self.request_vm(revision, 'scratch_network', internet=internet, ports=ports)
            with self.assertRaisesRegex(ValueError, 'exceeds the approved network'):
                self.requests.dispatch('example', self.instance, identifier)
            self.store.decide(self.instance, identifier, 'cancelled')
        identifier = self.request_vm(revision, action='create')
        self.assertIsNone(self.requests.dispatch('example', self.instance, identifier))
        self.store.decide(self.instance, identifier, 'cancelled')
        self.launch.assert_not_called()
        identifier = self.request_vm(revision, 'scratch_network', internet=False, ports=[])
        self.requests.dispatch('example', self.instance, identifier)
        plan = self.launch.call_args.args[1]
        binding = self.launch.call_args.kwargs['request_binding']
        directory = settings_jobs.directory(self.state)
        write_json(directory / 'job.json', dict(id=binding['job'], request_id=identifier, status='running'))
        write_json(directory / 'request.json', dict(settings_request=binding, **settings_requests.execution(plan)))
        with settings_jobs.claim_slot(self.state) as fd, patch.object(host_platform, 'scratch_driver') as driver:
            settings_jobs.run_job(self.state, plan['revision'], os.dup(fd))
            driver.return_value.boot.assert_not_called()
        self.assertEqual(self.requests.show('example', identifier)['state'], 'applied')
        snapshot = json.loads(self.snapshot.read_text())
        self.assertEqual(snapshot['ports'], [])
        self.assertEqual(snapshot['policy']['ports'], [3000])
        self.assertNotEqual(snapshot['revision'], revision)
        identifier = self.request_vm(revision, 'scratch_network', internet=False, ports=[3000])
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.requests.dispatch('example', self.instance, identifier)
        self.launch.assert_called_once()

    def route_request(self, *ports):
        return {'version': 2, 'reason': 'Read a local service.', 'changes': [
            {'type': contract.DESTINATIONS, 'destinations': [
                {'host': 'LOCAL-MODEL.internal', 'port': port} for port in ports]}]}

    def reviewed_route(self, *ports):
        identifier = self.submit(self.route_request(*ports))
        with patch.object(settings_requests.host_platform, 'check_model_gateway', autospec=True), \
                patch.object(settings_jobs, 'start_job', autospec=True, return_value={'status': 'running'}) as launch:
            review = self.requests.review('example', identifier)
            self.requests.approve('example', review['review_id'])
        return review, launch.call_args.args[1]['changes']

    def test_host_service_request_only_adds_the_reviewed_host_and_port(self):
        request = {'version': 2, 'reason': 'Check the development server on the host.', 'changes': [
            {'type': contract.DESTINATIONS, 'destinations': [{'host': 'host.docker.internal', 'port': 4280}]}]}
        identifier = self.submit(request)
        review = self.requests.review('example', identifier)
        with patch.object(settings_jobs, 'start_job', autospec=True, return_value={'status': 'running'}) as launch:
            self.requests.approve('example', review['review_id'])
        self.assertEqual(launch.call_args.args[1]['changes'], {
            'allowlist': '# Keep this comment\nexisting.example:443\nhost.docker.internal:4280\n'})

    def test_first_loopback_request_binds_mapping_and_exact_rule_to_review(self):
        review, changes = self.reviewed_route(5003, 5003)
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertRegex(' '.join(review['notes']), 'port 5003 on this computer.*replaces.*interrupt')
        self.assertEqual(changes, {'allowlist': '# Keep this comment\nexisting.example:443\nlocal-model.internal:5003\n',
                                   'local_model_ports': '5003'})
        candidate = dict(self.config)
        sandbox.configure_local_gateway(candidate, changes['local_model_ports'], sandbox.parse_rules(changes['allowlist']))
        self.assertTrue(candidate['local_model_gateway'])

    def test_loopback_request_extends_saved_range_only_once(self):
        self.save_config(local_model_ports='8000-8001', local_model_gateway=True)
        existing = 'local-model.internal:8000\nlocal-model.internal:8001'
        (self.state / 'allowlist.txt').write_text(existing)
        review, changes = self.reviewed_route(8001, 5003, 5003)
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertEqual(changes, {'local_model_ports': '8000-8001,5003',
                                   'allowlist': existing + '\nlocal-model.internal:5003\n'})

    def test_loopback_configured_port_only_needs_live_policy(self):
        self.save_config(local_model_ports='5003', local_model_gateway=True)
        review, changes = self.reviewed_route(5003)
        self.assertEqual(review['runtime_effect'], 'live-network')
        self.assertEqual(list(changes), ['allowlist'])
        self.assertEqual(changes['allowlist'].count('local-model.internal:5003'), 1)

    def test_repeat_loopback_request_is_already_satisfied(self):
        self.save_config(local_model_ports='5003', local_model_gateway=True)
        (self.state / 'allowlist.txt').write_text('local-model.internal:5003\n')
        identifier = self.submit(self.route_request(5003))
        review = self.requests.review('example', identifier)
        self.assertEqual(review['runtime_effect'], 'none')
        with patch.object(settings_jobs, 'start_job', autospec=True) as launch:
            self.assertEqual(self.requests.approve('example', review['review_id'])['state'], 'already_satisfied')
            launch.assert_not_called()

    def test_previous_allowlist_only_grant_can_be_requested_again(self):
        (self.state / 'allowlist.txt').write_text('local-model.internal:5003\n')
        review, changes = self.reviewed_route(5003)
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertEqual(changes, {'local_model_ports': '5003'})

    def test_stale_disabled_gateway_requires_replacement_even_if_port_saved(self):
        self.save_config(local_model_ports='5003', local_model_gateway=False)
        (self.state / 'allowlist.txt').write_text('local-model.internal:5003\n')
        review, changes = self.reviewed_route(5003)
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertEqual(changes, {'local_model_ports': '5003'})

    def test_loopback_review_does_not_activate_unrequested_old_grants(self):
        (self.state / 'allowlist.txt').write_text('local-model.internal:5004\n')
        with self.assertRaisesRegex(ValueError, '5004'):
            self.requests.review('example', self.submit(self.route_request(5003)))

    def test_loopback_review_fails_without_host_support_and_rechecks_before_approval(self):
        identifier = self.submit(self.route_request(5003))
        original = (self.state / 'allowlist.txt').read_bytes()
        self.save_config(network='unrestricted')
        with self.assertRaisesRegex(ValueError, 'Restricted gateway'):
            self.requests.review('example', identifier)
        self.save_config(network='allowlist')
        # Changing the enrolled engine would invalidate the request identity.
        # Exercise translation with the unsupported engine before admission.
        legacy = dict(self.request, intent=self.route_request(5003)['changes'][0])
        with self.assertRaisesRegex(ValueError, 'rootless Podman'):
            settings_requests.translate(dict(self.config, engine='docker'), self.state, legacy)
        with patch.object(settings_requests.host_platform, 'check_model_gateway', autospec=True) as check:
            check.side_effect = ValueError('Upgrade passt for --map-host-loopback')
            with self.assertRaisesRegex(ValueError, 'Upgrade passt'):
                self.requests.review('example', identifier)
            check.side_effect = None
            review = self.requests.review('example', identifier)
            check.side_effect = ValueError('Upgrade passt for --map-host-loopback')
            with self.assertRaisesRegex(ValueError, 'Upgrade passt'):
                self.requests.approve('example', review['review_id'])
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        self.assertEqual((self.state / 'allowlist.txt').read_bytes(), original)

    def test_legacy_destination_request_also_requires_a_mapping(self):
        legacy = dict(self.request, intent=self.route_request(5003)['changes'][0])
        with patch.object(settings_requests.host_platform, 'check_model_gateway', autospec=True):
            review = self.requests.review('example', self.submit(legacy))
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertIn('5003', ' '.join(review['notes']))

    @contextmanager
    def busy_job(self):
        with (settings_jobs.directory(self.state) / 'job.lock').open('a+') as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def test_review_is_additive_and_approval_launches_exact_review_under_both_locks(self):
        request_id = self.submit()
        review = self.requests.review('example', request_id)
        self.assertEqual(review['summary'], ['Allow docs.example:443'])
        self.assertEqual(review['runtime_effect'], 'live-network')
        self.assertNotIn(self.token, json.dumps(review))
        def launch(state, plan, **kw):
            self.assertTrue(operation_locks.in_use('example'))
            self.assertTrue(settings_jobs.locked(settings_jobs.directory(state) / 'job.lock'))
            self.assertEqual(plan['changes'], {'allowlist': '# Keep this comment\nexisting.example:443\ndocs.example:443\n'})
            self.assertEqual(self.store.get(self.instance)['job_id'], kw['identifier'])
            receipt = json.loads((request_access.directory(state) / 'job.json').read_text())
            self.assertEqual(receipt['binding'], kw['request_binding'])
            return {'id': kw['identifier'], 'status': 'running'}
        with patch.object(settings_jobs, 'start_job', side_effect=launch) as launched:
            result = self.requests.approve('example', review['review_id'])
        self.assertEqual(result['state'], 'applying')
        self.assertEqual(launched.call_count, 1)
        self.assertFalse(operation_locks.in_use('example'))
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            self.requests.approve('example', review['review_id'])
        self.assertEqual((self.state / 'allowlist.txt').read_text(), '# Keep this comment\nexisting.example:443\n')

    def test_lifecycle_or_manual_job_contention_never_claims_pending_request(self):
        request_id = self.submit()
        review = self.requests.review('example', request_id)
        for path in (operation_locks._path('sandbox:example'), settings_jobs.directory(self.state) / 'job.lock'):
            with self.subTest(lock=path.name), path.open('a+') as file:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(ValueError, 'already running|another Factory operation'):
                    self.requests.approve('example', review['review_id'])
                self.assertEqual(self.store.get(self.instance)['state'], 'pending')
                self.assertTrue((request_access.directory(self.state) / 'review.json').exists())

    def test_review_drift_supersession_cancel_and_exact_rejection(self):
        request_id = self.submit()
        first = self.requests.review('example', request_id)
        second = self.requests.review('example', request_id)
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            self.requests.approve('example', first['review_id'])
        (self.state / 'allowlist.txt').write_text('changed.example:443\n')
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            self.requests.approve('example', second['review_id'])
        third = self.requests.review('example', request_id)
        with self.assertRaises(ValueError):
            self.requests.reject('example', secrets.token_hex(16))
        self.store.decide(self.instance, request_id, 'cancelled')
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            self.requests.approve('example', third['review_id'])
        fresh = self.submit({**self.request, 'reason': 'A different task.'})
        self.assertEqual(self.requests.reject('example', fresh)['state'], 'rejected')

    def test_receipt_write_failure_prevents_claim_and_leaves_review_usable(self):
        request_id = self.submit()
        review = self.requests.review('example', request_id)
        with patch.object(settings_requests, 'write_json', side_effect=OSError('No space left on device')):
            with self.assertRaisesRegex(OSError, 'No space'):
                self.requests.approve('example', review['review_id'])
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        self.assertTrue((request_access.directory(self.state) / 'review.json').exists())

    def test_spawn_failure_keeps_private_diagnostic_in_host_receipt(self):
        request_id = self.submit()
        review = self.requests.review('example', request_id)
        detail = 'Permission denied opening /home/private-fixture/configuration'
        with patch.object(settings_jobs, 'start_job', side_effect=OSError(detail)):
            with self.assertRaisesRegex(OSError, 'Permission denied'):
                self.requests.approve('example', review['review_id'])
        public = self.store.public(self.store.get(self.instance))
        self.assertEqual(public['state'], 'failed')
        self.assertNotIn('/home/private-fixture', json.dumps(public))
        self.assertIn(detail, self.requests.show('example')['host_error'])

    def test_lost_claim_reply_or_death_after_claim_never_replays_approval(self):
        for fault in ('reply', 'death'):
            with self.subTest(fault=fault):
                request_id = self.submit({**self.request, 'reason': fault})
                review = self.requests.review('example', request_id)
                def control(config, root, value, **kw):
                    result = self.receiver.control(value)
                    if fault == 'reply' and value['operation'] == 'claim':
                        raise OSError('Connection reset after claim')
                    return result
                with patch.object(request_access, 'control', side_effect=control), \
                     patch.object(settings_jobs, 'start_job', side_effect=KeyboardInterrupt) as launch:
                    with self.assertRaises((OSError, KeyboardInterrupt)):
                        self.requests.approve('example', review['review_id'])
                self.assertEqual(self.store.get(self.instance)['state'], 'applying')
                with patch.object(settings_jobs, 'start_job') as retry:
                    status = self.requests.show('example', request_id)
                self.assertEqual(status['state'], 'interrupted')
                retry.assert_not_called()
                self.assertEqual(launch.call_count, int(fault == 'death'))

    def test_trusted_completion_survives_lost_settlement_and_browser_receipt_rotation(self):
        request_id = self.submit()
        current = self.store.get(self.instance)
        binding = settings_requests._binding(self.instance, current, secrets.token_hex(16))
        self.store.claim(self.instance, request_id, current['hash'], binding['job'])
        request_access._write(request_access.directory(self.state) / 'job.json', {'binding': binding, 'state': 'prepared', 'intent': self.request['intent']})
        with patch.object(request_access, 'control', side_effect=OSError('Receiver restarting')), patch('builtins.print'):
            settings_requests.completed(self.state, binding, {'id': binding['job'], 'status': 'succeeded', 'completion': 'Network rules updated.'})
        write_json(settings_jobs.directory(self.state) / 'job.json', {'id': secrets.token_hex(16), 'status': 'succeeded'})
        self.assertEqual(self.requests.show('example', request_id)['state'], 'applied')
        self.assertEqual(self.store.get(self.instance)['message'], 'Network rules updated.')
        with self.assertRaisesRegex(ValueError, 'identity changed'):
            settings_requests.completed(self.state, {**binding, 'job': secrets.token_hex(16)}, {'id': binding['job'], 'status': 'succeeded'})

    def test_status_reader_rechecks_completion_before_writing_interrupted(self):
        request_id = self.submit()
        current = self.store.get(self.instance)
        binding = settings_requests._binding(self.instance, current, secrets.token_hex(16))
        self.store.claim(self.instance, request_id, current['hash'], binding['job'])
        request_access._write(request_access.directory(self.state) / 'job.json',
                             {'binding': binding, 'state': 'prepared', 'intent': self.request['intent']})
        calls = 0
        def finish_between_reads(config, root, value, **kw):
            nonlocal calls
            result = self.receiver.control(value)
            if value['operation'] == 'get':
                calls += 1
                if calls == 1:
                    settings_requests.completed(self.state, binding,
                        {'id': binding['job'], 'status': 'succeeded', 'completion': 'Destinations updated.'})
            return result
        with patch.object(request_access, 'control', side_effect=finish_between_reads):
            status = self.requests.show('example')
        self.assertEqual(status['state'], 'applied')
        self.assertEqual(json.loads((request_access.directory(self.state) / 'job.json').read_text())['state'], 'applied')

    def test_status_adopts_worker_completion_published_while_checking_job_lock(self):
        identifier=self.submit(self.packages())
        review=self.requests.review('example',identifier)
        with patch.object(settings_jobs,'start_job',return_value={'status':'running'}):
            self.requests.approve('example',review['review_id'])
        binding=json.loads((self.state/'settings-requests/job.json').read_text())['binding']
        write_json(settings_jobs.directory(self.state)/'job.json',{'id':binding['job'],'request_id':identifier,'status':'running'})
        def complete_then_unlock(path):
            settings_requests.completed(self.state,binding,{'id':binding['job'],'status':'failed','exit_code':100,
                'error':'APT repository connection reset','output':'Exact APT diagnostic retained.'})
            return False
        with patch.object(settings_jobs,'locked',side_effect=complete_then_unlock):
            result=self.requests.show('example',identifier)
        self.assertEqual(result['state'],'failed')
        self.assertIn('Exact APT diagnostic retained',result['host_error'])

    def test_corrupt_job_recovery_excludes_unrelated_receipt_details(self):
        identifier=self.submit(self.packages())
        review=self.requests.review('example',identifier)
        with patch.object(settings_jobs,'start_job',return_value={'status':'running'}):
            self.requests.approve('example',review['review_id'])
        write_json(self.state/'settings-requests/job.json',{'binding':{'id':'unrelated'},'host_error':'Unrelated prior error'})
        (settings_jobs.directory(self.state)/'job.json').write_text('[]')
        result=self.requests.show('example',identifier)
        self.assertEqual(result['state'],'interrupted')
        self.assertIn('JSON must be an object',result['host_error'])
        self.assertNotIn('Unrelated prior error',result['host_error'])

    def test_same_visible_summary_with_changed_normalized_operation_requires_review(self):
        request_id = self.submit()
        review = self.requests.review('example', request_id)
        original = self.requests.service.preview_settings
        def altered(name, changes):
            plan = original(name, changes)
            return {**plan, 'changes': {**plan['changes'], 'curlie_list': 'different-cached-list'}}
        with patch.object(self.requests.service, 'preview_settings', side_effect=altered), \
             patch.object(settings_jobs, 'start_job') as launch:
            with self.assertRaisesRegex(ValueError, 'effects changed after review'):
                self.requests.approve('example', review['review_id'])
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        launch.assert_not_called()

    def test_worker_rejects_modified_input_and_keeps_host_diagnostics_out_of_agent_status(self):
        request_id = self.submit()
        current = self.store.get(self.instance)
        binding = settings_requests._binding(self.instance, current, secrets.token_hex(16))
        self.store.claim(self.instance, request_id, current['hash'], binding['job'])
        changes = {'allowlist': 'docs.example:443\n'}
        revision = settings_plan.revision(self.state)
        request_access._write(request_access.directory(self.state) / 'job.json', {
            'binding': binding, 'state': 'prepared', 'intent': self.request['intent'],
            'revision': revision, 'operation_digest': settings_requests.operation_digest(changes)})
        settings_requests.verify_worker(self.state, binding, changes, revision)
        with self.assertRaisesRegex(ValueError, 'no longer matches'):
            settings_requests.verify_worker(self.state, binding, {'allowlist': 'unreviewed.example:443'}, revision)
        detail = 'Could not read /home/private-fixture/secret-configuration; upstream exit 23.'
        settings_requests.completed(self.state, binding, {'id': binding['job'], 'status': 'failed', 'exit_code': 23, 'error': detail})
        self.requests.show('example')
        public = self.store.public(self.store.get(self.instance))
        self.assertNotIn('/home/private-fixture', json.dumps(public))
        self.assertIn('exit 23', public['message'])
        self.assertEqual(self.requests.show('example')['host_error'], detail)

    def test_another_running_manual_job_cannot_mask_an_interrupted_request(self):
        request_id = self.submit()
        current = self.store.get(self.instance)
        self.store.claim(self.instance, request_id, current['hash'], secrets.token_hex(16))
        write_json(settings_jobs.directory(self.state) / 'job.json', {'id': secrets.token_hex(16), 'status': 'running'})
        with self.busy_job():
            status = self.requests.show('example', request_id)
        self.assertEqual(status['state'], 'interrupted')

    def test_unrestricted_and_existing_destinations_settle_without_a_worker(self):
        for mode, text in (('unrestricted', ''), ('allowlist', 'docs.example:443\n')):
            with self.subTest(mode=mode):
                self.save_config(network=mode)
                (self.state / 'allowlist.txt').write_text(text)
                request_id = self.submit()
                review = self.requests.review('example', request_id)
                self.assertEqual(review['summary'], [])
                with patch.object(settings_jobs, 'start_job') as launch:
                    result = self.requests.approve('example', review['review_id'])
                self.assertEqual(result['state'], 'already_satisfied')
                launch.assert_not_called()
                self.assertEqual((self.state / 'allowlist.txt').read_text(), text)

    def test_search_configuration_and_native_client_effects_preserve_other_choices(self):
        for agent, key in primary_search_keys():
            with self.subTest(agent=agent):
                self.save_config(primary_agent=agent, options={'browser': False, key: False})
                request = {'version': 1, 'intent': {'type': contract.SEARCH, 'enabled': True}, 'reason': 'Find task documentation.'}
                changes, summary, _ = settings_requests.translate(self.config, self.state, request)
                self.assertEqual(changes, {key: True})
                self.assertEqual(summary, ['Turn Web Search on'])
                request_id = self.submit(request)
                review = self.requests.review('example', request_id)
                self.assertEqual(review['runtime_effect'], 'next-launch')
                self.assertIn('restart the selected agent', ' '.join(review['notes']).lower())
                self.assertNotIn('Start a new chat', ' '.join(review['notes']))
                self.requests.reject('example', request_id)
        self.save_config(primary_agent='pi', options={'browser': False, 'web_access': {'enabled': False, 'providers': {}, 'mode': 'auto'}})
        with self.assertRaisesRegex(ValueError, 'no ready provider'):
            settings_requests.translate(self.config, self.state, request)
        request_id = self.submit(request)
        review = self.requests.review('example', request_id)
        self.assertFalse(review['ready'])
        self.assertEqual(review['setup_section'], 'web-search')
        self.assertNotIn('review_id', review)
        self.requests.reject('example', request_id)
        self.save_config(options={'browser': False, 'web_access': {'enabled': False, 'providers': {'exa': {}}, 'mode': 'auto'}})
        changes, _, _ = settings_requests.translate(self.config, self.state, request)
        self.assertFalse(changes['options']['browser'])
        self.assertTrue(changes['options']['web_access']['enabled'])
        self.assertFalse(self.config['options']['web_access']['enabled'])

    def test_reason_is_plain_control_safe_text_and_never_an_operation(self):
        request_id = self.submit({**self.request, 'reason': '<script>approve()</script>\x1b[2J\u202e spoofed'})
        review = self.requests.review('example', request_id)
        self.assertIn('<script>', review['reason'])  # Browser renderer must use textContent.
        self.assertNotIn('\x1b', review['reason'])
        self.assertNotIn('\u202e', review['reason'])
        stored = json.loads((request_access.directory(self.state) / 'review.json').read_text())
        self.assertNotIn('reason', stored)
        self.assertEqual(review['summary'], ['Allow docs.example:443'])

    @patch('ai_sandbox_factory.gpu_access.inventory', return_value=([], []))
    def test_real_detached_worker_and_nested_supervisor_preserve_review_and_lifecycle_ownership(self, gpu_inventory):
        helper = Path(__file__).with_name('settings_request_worker.py')
        self.save_config(workspace=str(self.root), profile={'name': 'base', 'path': str(Path(operations.__file__).parent / 'profiles/base')})
        (self.state / 'squid.conf').write_text('previous gateway rules')
        environment = {'FACTORY_REQUEST_TEST_LOCKS': str(self.locks), 'FACTORY_REQUEST_TEST_STATE': str(self.state)}
        for kill_supervisor in (False, True):
            with self.subTest(kill_supervisor=kill_supervisor):
                for name in ('worker.ready', 'worker.release', 'worker.finished', 'worker.pid', 'supervisor.pid'):
                    (self.state / name).unlink(missing_ok=True)
                request_id = self.submit({**self.request, 'intent': {'type': contract.DESTINATIONS, 'destinations': [
                    {'host': 'second.example' if kill_supervisor else 'first.example', 'port': 443}]}})
                review = self.requests.review('example', request_id)
                real_command = settings_jobs.host_platform.python_command
                processes = []
                real_spawn = subprocess.Popen
                def spawn(*args, **kw):
                    process = real_spawn(*args, **kw)
                    processes.append(process)
                    return process
                def command(module, *argv):
                    if module == 'ai_sandbox_factory.browser_shell':
                        return [sys.executable, str(helper), 'runner', *argv[1:]]
                    return real_command(module, *argv)
                def milestone(name):
                    deadline = time.monotonic() + 60
                    while not (self.state / name).exists() and time.monotonic() < deadline:
                        if name != 'worker.finished' and processes and processes[0].poll() is not None:
                            break
                        time.sleep(.02)
                    log = settings_jobs.directory(self.state) / 'job.log'
                    self.assertTrue((self.state / name).exists(), f'{name}: ' + (log.read_text() if log.exists() else 'No worker log.'))
                with patch.dict(os.environ, environment), patch.object(settings_jobs.host_platform, 'python_command', side_effect=command), \
                     patch.object(settings_jobs.subprocess, 'Popen', side_effect=spawn):
                    result = self.requests.approve('example', review['review_id'])
                try:
                    milestone('worker.ready')
                    self.assertTrue(operation_locks.in_use('example'))
                    before = (settings_jobs.directory(self.state) / 'changes.json').read_bytes()
                    if kill_supervisor:
                        os.kill(int((self.state / 'supervisor.pid').read_text()), signal.SIGKILL)
                        # The detached worker now waits in its settlement phase
                        # while the surviving gated child owns the lifecycle.
                        self.assertIsNone(processes[0].poll())
                        self.assertTrue(operation_locks.in_use('example'), 'Nested gated child lost lifecycle ownership')
                        self.assertEqual(self.requests.show('example')['state'], 'applying')
                    with self.assertRaisesRegex(ValueError, 'another Factory operation'):
                        settings_jobs.start_job(self.state, {'revision': review['revision'], 'changes': {}, 'runtime_effect': 'none'})
                    self.assertEqual((settings_jobs.directory(self.state) / 'changes.json').read_bytes(), before)
                finally:
                    (self.state / 'worker.release').touch()
                    processes[0].wait(timeout=60)
                milestone('worker.finished')
                deadline = time.monotonic() + 60
                while operation_locks.in_use('example') and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertFalse(operation_locks.in_use('example'))
                outcome = self.requests.show('example', request_id)
                self.assertEqual(outcome['state'], 'interrupted' if kill_supervisor else 'applied')
                self.assertIn('second.example:443' if kill_supervisor else 'first.example:443', (self.state / 'allowlist.txt').read_text())


    def test_terminal_receipts_cannot_execute_or_be_overwritten_by_stale_workers(self):
        request_id = self.submit()
        review = self.requests.review('example', request_id)
        with patch.object(settings_jobs, 'start_job', return_value={'status':'running'}):
            result = self.requests.approve('example', review['review_id'])
        path = self.state / 'settings-requests/job.json'
        receipt = json.loads(path.read_text())
        binding = receipt['binding']
        settings_requests.completed(self.state, binding, {'id':binding['job'],'status':'succeeded','completion':'Applied.'})
        saved = path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'no longer matches'):
            settings_requests.verify_worker(self.state, binding,
                {'allowlist':'# Keep this comment\nexisting.example:443\ndocs.example:443\n'}, review['revision'])
        settings_requests.completed(self.state, binding, {'id':binding['job'],'status':'failed','error':'Stale callback'})
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(self.requests.show('example')['state'], 'applied')

    def _completed_request(self, *, succeeded=True):
        identifier = self.submit(self.packages())
        review = self.requests.review('example', identifier)
        with patch.object(settings_jobs, 'start_job', return_value={'status':'running'}):
            self.requests.approve('example', review['review_id'])
        binding = json.loads((self.state/'settings-requests/job.json').read_text())['binding']
        settings_requests.completed(self.state, binding, {'id':binding['job'],
            'status':'succeeded' if succeeded else 'failed','exit_code':0 if succeeded else 100,
            'completion':'Installed.','error':'APT unavailable' if not succeeded else ''})
        return binding

    def test_completed_workers_keep_public_slot_applying_until_their_locks_close(self):
        for succeeded in (True, False):
            with self.subTest(succeeded=succeeded):
                identifier=self.submit(self.packages())
                review=self.requests.review('example',identifier)
                with patch.object(settings_jobs,'start_job',return_value={'status':'running'}):
                    self.requests.approve('example',review['review_id'])
                binding=json.loads((self.state/'settings-requests/job.json').read_text())['binding']
                with operation_locks.sandbox('example','complete'),settings_jobs.claim_slot(self.state):
                    settings_requests.completed(self.state,binding,{'id':binding['job'],
                        'status':'succeeded' if succeeded else 'failed','exit_code':0 if succeeded else 100})
                    self.assertEqual(self.store.get(self.instance)['state'],'applying')
                settings_requests.finish(self.state,binding)
                self.assertEqual(self.store.get(self.instance)['state'],'applied' if succeeded else 'failed')

    def test_terminal_publishers_release_lifecycle_and_job_ownership_first(self):
        def control(config,root,value,**kw):
            if value['operation'] in ('settle','reject'):
                self.assertFalse(operation_locks.in_use('example'))
                self.assertFalse(settings_jobs.locked(settings_jobs.directory(self.state)/'job.lock'))
            return self.receiver.control(value)
        with patch.object(request_access,'control',side_effect=control):
            for succeeded,publisher in ((True,'finish'),(False,'finish'),(True,'status'),(False,'status')):
                binding=self._completed_request(succeeded=succeeded)
                if publisher=='finish': settings_requests.finish(self.state,binding)
                else: self.requests.show('example',binding['id'])
            identifier=self.submit(); reviewed=self.requests.review('example',identifier)
            with patch.object(settings_jobs,'start_job',side_effect=OSError('Worker executable missing')):
                with self.assertRaisesRegex(OSError,'Worker executable missing'):
                    self.requests.approve('example',reviewed['review_id'])
            self.config['network']='unrestricted';write_json(self.state/'config.json',self.config)
            identifier=self.submit();reviewed=self.requests.review('example',identifier)
            self.assertEqual(self.requests.approve('example',reviewed['review_id'])['state'],'already_satisfied')
            identifier=self.submit();self.requests.review('example',identifier)
            self.assertEqual(self.requests.reject('example',identifier)['state'],'rejected')

    def test_committed_result_does_not_block_next_review_while_rpc_is_returning(self):
        for publisher in ('finish','status'):
            with self.subTest(publisher=publisher):
                binding=self._completed_request(succeeded=False)
                entered,commit,published,release=Event(),Event(),Event(),Event()
                errors=[]
                def control(config,root,value,**kw):
                    if value['operation']=='settle' and value['id']==binding['id']:
                        entered.set()
                        if not commit.wait(10): raise AssertionError('Settlement commit gate was not released')
                        result=self.receiver.control(value)
                        published.set()
                        if not release.wait(10): raise AssertionError('Settlement return gate was not released')
                        return result
                    return self.receiver.control(value)
                def publish():
                    try:
                        if publisher=='finish': settings_requests.finish(self.state,binding,strict=True)
                        else: self.requests.show('example',binding['id'])
                    except BaseException as error: errors.append(error)
                with patch.object(request_access,'control',side_effect=control):
                    contender=None
                    worker=Thread(target=publish);worker.start()
                    try:
                        self.assertTrue(entered.wait(10),errors)
                        self.assertEqual(self.requests.show('example',binding['id'])['state'],'applying')
                        self.assertFalse(operation_locks.in_use('example'))
                        commit.set();self.assertTrue(published.wait(10),errors)
                        fresh=self.submit(self.packages(['jq']))
                        reviewed=self.requests.review('example',fresh)
                        self.assertTrue(reviewed['ready'])
                        # A stale finalizer must not wait for or take lifecycle
                        # while a fresh request is being reviewed.
                        with operation_locks.sandbox('example','keep the new review'):
                            contender=Thread(target=settings_requests.finish,args=(self.state,binding))
                            contender.start();contender.join(10)
                            self.assertFalse(contender.is_alive())
                        review_path=self.state/'settings-requests/review.json'
                        retained=review_path.read_bytes()
                    finally:
                        commit.set();release.set();worker.join(10)
                        if contender is not None: contender.join(10)
                    self.assertFalse(worker.is_alive());self.assertEqual(errors,[])
                    self.assertEqual(review_path.read_bytes(),retained)
                self.requests.reject('example',fresh)

    def test_frozen_settlement_cannot_recreate_deleted_state_or_touch_new_instance(self):
        binding=self._completed_request()
        def control(config,root,value,**kw):
            if value['operation']=='settle':
                self.assertFalse(operation_locks.in_use('example'))
                import shutil
                shutil.rmtree(self.state)
                self.store.revoke(self.instance)
                other=secrets.token_hex(16)
                self.store.register(other,hashlib.sha256(b'other-token').hexdigest(),list(contract.INTENTS))
                fresh=self.store.submit(other,self.request)
                result=self.receiver.control(value)
                self.assertFalse(result['settled'])
                self.assertEqual(self.store.get(other)['id'],fresh['id'])
                return result
            return self.receiver.control(value)
        with patch.object(request_access,'control',side_effect=control):
            settings_requests.finish(self.state,binding,strict=True)
        self.assertFalse(self.state.exists())

    def test_delivery_failure_keeps_both_launch_and_receiver_diagnostics(self):
        identifier=self.submit();reviewed=self.requests.review('example',identifier)
        launched=[False]
        def launch(*args,**kwargs):
            launched[0]=True
            raise OSError('Cannot execute worker: missing executable')
        def control(config,root,value,**kw):
            if launched[0]: raise OSError('Receiver connection reset (ECONNRESET)')
            return self.receiver.control(value)
        with patch.object(settings_jobs,'start_job',side_effect=launch), \
                patch.object(request_access,'control',side_effect=control):
            with self.assertRaises(ValueError) as failed:
                self.requests.approve('example',reviewed['review_id'])
        self.assertIn('missing executable',str(failed.exception))
        self.assertIn('ECONNRESET',str(failed.exception))
        self.assertEqual(self.requests.show('example',identifier)['state'],'failed')

    def test_unrelated_lifecycle_operation_still_refuses_review_without_claiming(self):
        identifier=self.submit()
        path=operation_locks._path('sandbox:example')
        with path.open('a+') as owner:
            fcntl.flock(owner,fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError,'another Factory operation'):
                self.requests.review('example',identifier)
        self.assertEqual(self.store.get(self.instance)['state'],'pending')
        self.assertTrue(self.requests.review('example',identifier)['ready'])

    def test_rejection_cannot_delete_the_next_requests_review(self):
        identifier=self.submit();self.requests.review('example',identifier)
        created=[]
        def control(config,root,value,**kw):
            result=self.receiver.control(value)
            if value['operation']=='reject':
                next_id=self.submit(self.packages())
                created.append(self.requests.review('example',next_id))
            return result
        with patch.object(request_access,'control',side_effect=control):
            self.requests.reject('example',identifier)
        current=json.loads((self.state/'settings-requests/review.json').read_text())
        self.assertEqual(current['review_id'],created[0]['review_id'])

    def test_stale_rejection_preserves_an_already_pending_review(self):
        previous=self.submit();self.requests.reject('example',previous)
        identifier=self.submit(self.packages());self.requests.review('example',identifier)
        path=self.state/'settings-requests/review.json';before=path.read_bytes()
        with self.assertRaises(ValueError): self.requests.reject('example',previous)
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(self.store.get(self.instance)['id'],identifier)

    def test_designated_finisher_waits_for_delivery_without_another_status_read(self):
        binding=self._completed_request(succeeded=False)
        checked=Event();errors=[]
        def control(config,root,value,**kw):
            result=self.receiver.control(value)
            if value['operation']=='get' and value.get('instance')==binding['instance']: checked.set()
            return result
        def finish():
            try: settings_requests.finish(self.state,binding,strict=True)
            except BaseException as error: errors.append(error)
        worker=Thread(target=finish)
        with patch.object(request_access,'control',side_effect=control):
            try:
                # Model a reader that owns delivery but abandons recovery while
                # lifecycle is still owned by the completing command.
                with operation_locks.request_delivery(settings_requests._delivery_key(self.state,binding)) as owned:
                    self.assertTrue(owned)
                    with operation_locks.sandbox('example','complete the child'):
                        worker.start()
                        self.assertTrue(checked.wait(10),errors)
                        self.assertTrue(worker.is_alive())
                        self.assertEqual(self.store.get(self.instance)['state'],'applying')
            finally:
                worker.join(10)
        self.assertFalse(worker.is_alive());self.assertEqual(errors,[])
        self.assertEqual(self.store.get(self.instance)['state'],'failed')

    def test_unsafe_delivery_lock_directory_is_reported_as_an_error(self):
        binding=self._completed_request()
        with patch.object(operation_locks,'private_runtime_dir',side_effect=ValueError('Unsafe runtime directory: unexpected owner')):
            with self.assertRaisesRegex(ValueError,'unexpected owner'): self.requests.show('example')
            with self.assertRaisesRegex(ValueError,'unexpected owner'): settings_requests.finish(self.state,binding,strict=True)
        self.assertEqual(self.store.get(self.instance)['state'],'applying')
        settings_requests.finish(self.state,binding,strict=True)
        self.assertEqual(self.store.get(self.instance)['state'],'applied')

    def test_noop_approval_publishes_its_frozen_result_without_reacquiring_lifecycle(self):
        self.save_config(network='unrestricted')
        identifier=self.submit();review=self.requests.review('example',identifier)
        original=operation_locks.sandbox
        def ownership(name,action,**kwargs):
            self.assertNotIn('record the settings-request result',action)
            return original(name,action,**kwargs)
        with patch.object(operation_locks,'sandbox',side_effect=ownership):
            self.assertEqual(self.requests.approve('example',review['review_id'])['state'],'already_satisfied')

    def test_evicted_terminal_request_needs_no_finalizer_delivery(self):
        previous=self._completed_request();settings_requests.finish(self.state,previous,strict=True)
        current=self._completed_request();settings_requests.finish(self.state,current,strict=True)
        with patch.object(operation_locks,'sandbox',side_effect=AssertionError('Stale finalizer took lifecycle')):
            settings_requests.finish(self.state,previous,strict=True)
        self.assertEqual(self.store.get(self.instance)['id'],current['id'])

    def test_reenrolled_finalizer_does_not_query_an_old_instance_on_the_new_engine(self):
        previous=self._completed_request()
        self.store.revoke(self.instance)
        changed={**self.config,'engine':'docker'}
        write_json(self.state/'config.json',changed)
        other=secrets.token_hex(16);token=secrets.token_urlsafe(32)
        request_access._write(self.state/'settings-requests/enrollment.json',{
            'version':1,'root':request_access.identity(changed,self.root),'name':'example',
            'instance':other,'token':token})
        self.store.register(other,hashlib.sha256(token.encode()).hexdigest(),list(contract.INTENTS))
        fresh=self.store.submit(other,self.request)
        with patch.object(request_access,'control') as control:
            settings_requests.finish(self.state,previous,strict=True)
        control.assert_not_called()
        self.assertEqual(self.store.get(other)['id'],fresh['id'])

    def test_lifecycle_guard_errors_are_not_mistaken_for_contention(self):
        binding=self._completed_request()
        with patch.object(operation_locks,'_inherited_sandbox',side_effect=ValueError('Inherited descriptor identity mismatch')):
            with self.assertRaisesRegex(ValueError,'descriptor identity mismatch'):
                self.requests.show('example')
        calls=[0]
        def runtime():
            calls[0]+=1
            if calls[0]>1: raise ValueError('Unsafe lifecycle runtime directory: unexpected owner')
            return self.locks
        with patch.object(operation_locks,'private_runtime_dir',side_effect=runtime):
            with self.assertRaisesRegex(ValueError,'unexpected owner'):
                self.requests.show('example')
        self.assertEqual(self.store.get(self.instance)['state'],'applying')
        settings_requests.finish(self.state,binding,strict=True)
        self.assertEqual(self.store.get(self.instance)['state'],'applied')

    def test_finish_ignores_prepared_or_deleted_or_reused_sandbox_without_creating_state(self):
        request_id = self.submit()
        reviewed = self.requests.review('example', request_id)
        with patch.object(settings_jobs, 'start_job', return_value={'status':'running'}):
            self.requests.approve('example', reviewed['review_id'])
        binding = json.loads((self.state / 'settings-requests/job.json').read_text())['binding']
        with patch.object(settings_requests, '_settle') as settle:
            settings_requests.finish(self.state, binding)
            settle.assert_not_called()
            import shutil
            shutil.rmtree(self.state)
            settings_requests.finish(self.state, binding)
            settle.assert_not_called()
            self.assertFalse(self.state.exists())

    def test_uncommitted_enrollment_uses_saved_availability_reason(self):
        path = self.state / 'settings-requests/enrollment.json'
        value = json.loads(path.read_text())
        request_access._write(path, {**value, 'committed':False})
        request_access._write(path.with_name('availability.json'), {'available':False,'message':'Receiver startup: missing helper'})
        with self.assertRaisesRegex(ValueError, 'Receiver startup: missing helper'):
            self.requests.show('example')


def primary_search_keys():
    from ai_sandbox_factory.primary_workspace import WEB_SEARCH_OPTIONS
    return WEB_SEARCH_OPTIONS.items()


if __name__ == '__main__':
    unittest.main()

"""Enrollment identity, optional-service failure and pre-teardown revocation."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import request_access, sandbox
from ai_sandbox_factory.containers.dev.shared import request_contract as contract
from ai_sandbox_factory.sandbox_options import write_json


class RequestAccess(unittest.TestCase):
    def test_probe_distinguishes_missing_helper_from_process_failure(self):
        helper=self.root/'probe-helper.py'
        command=[sys.executable,'-I','-c',request_access.HELPER_PROBE,str(helper),'tool-schema']
        missing=subprocess.run(command,text=True,capture_output=True,check=True)
        self.assertEqual(json.loads(missing.stdout),{'factory_helper_unavailable':True})
        helper.write_text('import json,sys\nassert sys.argv[1:]==["tool-schema"]\nprint(json.dumps({"supported":True}))\n')
        found=subprocess.run(command,text=True,capture_output=True,check=True)
        self.assertEqual(json.loads(found.stdout),{'supported':True})
        helper.write_text('import sys\nprint("Synthetic helper startup failure",file=sys.stderr)\nsys.exit(2)\n')
        failed=subprocess.run(command,text=True,capture_output=True)
        self.assertEqual(failed.returncode,2)
        self.assertIn('Synthetic helper startup failure',failed.stderr)

    def test_failed_new_workspace_probe_retains_owned_socket_and_existing_manifest_for_retry(self):
        self.enroll()
        manifest=request_access.runtime(self.state,self.config)/'settings-request.json'
        request_access._write(manifest,{'version':1,'token':'fixture'})
        def failed_probe(argv,**kwargs):
            return subprocess.CompletedProcess(argv,125,'','Synthetic engine connection reset') if 'tool-schema' in argv else self.engine(argv,**kwargs)
        with patch.object(sandbox,'run',side_effect=failed_probe),redirect_stdout(io.StringIO()):
            self.assertEqual(request_access.prepare(self.config,self.state,None,'fixture'),
                             ['-v',self.volume+':'+request_access.MOUNT+':ro'])
        self.assertTrue(manifest.exists())

    def test_disabled_registration_retries_with_same_identity_and_clears_disabled_before_send(self):
        value=self.enroll()
        request_access._write(request_access.directory(self.state)/'enrollment.json',{**value,'committed':False,'disabled':True})
        def register(config,root,frame,**kw):
            pending=request_access.enrollment(config,self.state)
            self.assertFalse(pending['disabled'])
            self.assertTrue(pending['registration_attempted'])
            self.assertEqual(pending['instance'],value['instance'])
        with patch.object(sandbox,'run',side_effect=self.engine),patch.object(request_access,'ensure'), \
                patch.object(request_access,'control',side_effect=register):
            request_access.prepare(self.config,self.state,self.mounted,None)
        current=request_access.enrollment(self.config,self.state)
        self.assertTrue(current['committed'])
        self.assertFalse(current['disabled'])
        self.assertEqual(current['token'],value['token'])

    def test_restored_stopped_connection_reports_registration_failure_and_unsupported_old_image(self):
        workspace={**self.mounted,'State':{'Running':False},'Image':'old-image'}
        with patch.object(request_access,'_prepare',side_effect=ValueError('Receiver register connection reset')),redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError,'restore.*Receiver register connection reset'):
                request_access.restore_connection(self.config,self.state,workspace)
        runtime=request_access.runtime(self.state,self.config)
        request_access._write(runtime/'settings-request.json',{'version':1,'token':'synthetic'})
        with redirect_stdout(io.StringIO()):
            request_access.restore_connection(self.config,self.state,{'State':{'Running':False},'Mounts':[]})
        self.assertFalse((runtime/'settings-request.json').exists())
        self.assertFalse(json.loads((request_access.directory(self.state)/'availability.json').read_text())['available'])
        with patch.object(request_access,'prepare') as prepare:
            request_access.restore_connection(self.config,self.state,None)
            request_access.restore_connection(self.config,self.state,{'State':{'Running':True},'Mounts':[]})
            prepare.assert_not_called()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        locks = self.root / 'locks'
        locks.mkdir()
        self.enterContext(patch.object(request_access.operation_locks, 'private_runtime_dir', return_value=locks))
        self.state = self.root / 'example'
        self.state.mkdir()
        self.config = {'name': 'example', 'engine': 'podman', 'uid': 1000, 'gid': 1000}
        write_json(self.state / 'config.json', self.config)
        self.volume = request_access.names(self.config, self.root)[1]
        self.key = request_access.identity(self.config, self.root)
        self.mounted = {'Mounts': [{'Destination': request_access.MOUNT, 'Name': self.volume, 'RW': False}]}

    def engine(self, argv, **kwargs):
        if 'tool-schema' in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps(contract.tool_schema()), '')
        if argv[1:3] == ['volume', 'inspect']:
            return subprocess.CompletedProcess(argv, 0, json.dumps([{'Labels': {request_access.LABEL: self.key}}]), '')
        raise AssertionError(f'Unexpected engine operation: {argv}')

    def test_first_receiver_failure_retains_owned_mount_and_retry_commits_same_identity(self):
        with patch.object(sandbox, 'run', side_effect=self.engine), \
             patch.object(request_access, 'ensure', side_effect=ValueError('Receiver connection refused')), redirect_stdout(io.StringIO()):
            mounts = request_access.prepare(self.config, self.state, None, 'fixture-image')
        self.assertEqual(mounts, ['-v', self.volume + ':' + request_access.MOUNT + ':ro'])
        pending = request_access.enrollment(self.config, self.state)
        self.assertFalse(pending['committed'])
        self.assertFalse((request_access.runtime(self.state, self.config) / 'settings-request.json').exists())
        with patch.object(sandbox, 'run', side_effect=self.engine), patch.object(request_access, 'ensure'), patch.object(request_access, 'control') as control:
            request_access.prepare(self.config, self.state, self.mounted, None)
        committed = request_access.enrollment(self.config, self.state)
        self.assertEqual(committed['instance'], pending['instance'])
        self.assertEqual(committed['token'], pending['token'])
        self.assertTrue(committed['committed'])
        self.assertEqual(control.call_args.args[2]['operation'], 'register')
        manifest = request_access.runtime(self.state, self.config) / 'settings-request.json'
        self.assertEqual(manifest.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(json.loads(manifest.read_text())), {'version', 'token'})
        self.assertNotIn(pending['token'], json.dumps(json.loads((request_access.directory(self.state) / 'availability.json').read_text())))

    def test_vm_requires_explicit_opt_in_and_registered_host(self):
        with patch.object(sandbox, 'run', side_effect=self.engine), patch.object(request_access, 'ensure'), \
                patch.object(request_access, 'control') as control:
            for policy, supported in ((None, True), ({'enabled': False, 'allow': ['create']}, True),
                                      ({'enabled': True}, False)):
                config = self.config if policy is None else {**self.config, 'scratch_vm': policy}
                with patch.object(request_access.host_platform, 'scratch_supported', return_value=supported):
                    request_access.prepare(config, self.state, self.mounted, None)
                capabilities = control.call_args.args[2]['capabilities']
                self.assertEqual(set(capabilities), set(contract.INTENTS) - set(contract.SCRATCH))
                self.assertNotIn('scratch_epoch', request_access.enrollment(config, self.state))

    def test_scratch_epoch_survives_refresh_but_not_failed_or_replaced_registration(self):
        self.config['scratch_vm'] = {'enabled': True}
        self.enterContext(patch.object(request_access.host_platform, 'scratch_supported', return_value=True))
        running = {**self.mounted, 'State': {'Running': True}}

        def epoch(workspace):
            request_access.prepare(self.config, self.state, workspace, 'fixture-image')
            return request_access.enrollment(self.config, self.state).get('scratch_epoch')

        with patch.object(sandbox, 'run', side_effect=self.engine), patch.object(request_access, 'ensure'), \
                patch.object(request_access, 'control') as register, redirect_stdout(io.StringIO()):
            first = epoch(None)
            self.assertTrue(first)
            self.assertEqual(epoch(running), first)
            register.side_effect = ValueError('Receiver reply lost')
            self.assertIsNone(epoch(running))
            self.assertFalse(request_access.registration_confirmed(self.state))
            register.side_effect = None
            second = epoch(running)
            self.assertTrue(second)
            self.assertNotEqual(second, first)
            self.assertTrue(request_access.registration_confirmed(self.state))
            self.assertNotEqual(epoch(None), second)

    def test_opencode_registers_only_supported_requests_and_exports_the_same_schema(self):
        config = {**self.config, 'primary_agent': 'opencode', 'scratch_vm': {'enabled': True}}
        self.enterContext(patch.object(request_access.host_platform, 'scratch_supported', return_value=True))
        with patch.object(sandbox, 'run', side_effect=self.engine), patch.object(request_access, 'ensure'), \
             patch.object(request_access, 'control') as control:
            request_access.prepare(config, self.state, self.mounted, None)
        expected = [item for item in contract.INTENTS if item != contract.SEARCH]
        self.assertEqual(control.call_args.args[2]['capabilities'], expected)
        self.assertEqual(request_access.capabilities(config, self.state), tuple(expected))
        schema = request_access.runtime(self.state, config) / 'request-schema.json'
        self.assertEqual(json.loads(schema.read_text()), contract.tool_schema(expected))

    def test_existing_older_helper_keeps_its_capabilities_until_updated(self):
        self.config['scratch_vm'] = {'enabled': True}
        self.enterContext(patch.object(request_access.host_platform, 'scratch_supported', return_value=True))
        older = [contract.DESTINATIONS, contract.SEARCH]
        for version, capabilities in ((contract.VERSION, older), (contract.REQUEST_VERSION, older),
                                      (contract.REQUEST_VERSION, list(contract.INTENTS))):
            schema = contract.tool_schema(capabilities, request_version=version)
            with self.subTest(version=version, capabilities=capabilities), \
                    patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([],0,json.dumps(schema),'')) as run, \
                    patch.object(request_access,'ensure'), patch.object(request_access,'control') as control:
                request_access.prepare(self.config,self.state,self.mounted,None)
                self.assertEqual(control.call_args.args[2]['capabilities'],capabilities)
                self.assertEqual(request_access.enrollment(self.config,self.state)['capabilities'],capabilities)
                self.assertEqual(request_access.capabilities(self.config, self.state), tuple(capabilities))
                self.assertEqual(run.call_args.args[0][1], 'exec')
                self.assertEqual('Debian packages' in '\n'.join(request_access.guidance(self.config,self.state)),
                                 contract.PACKAGES in capabilities)

    def test_stopped_helper_is_checked_from_its_image_without_starting_workspace(self):
        workspace={**self.mounted,'State':{'Running':False},'Image':'sha256:fixture-image'}
        with patch.object(sandbox,'run',side_effect=self.engine) as run, \
                patch.object(request_access,'ensure'), patch.object(request_access,'control'):
            request_access.prepare(self.config,self.state,workspace,'newer-image-not-yet-applied')
        command=run.call_args.args[0]
        self.assertEqual(command[1], 'run')
        self.assertIn('--rm', command)
        self.assertIn('sha256:fixture-image', command)
        self.assertNotIn('newer-image-not-yet-applied', command)
        self.assertNotIn('start', command)

    def test_failed_registration_keeps_confirmed_guidance_and_corrupt_enrollment_is_optional(self):
        older = [contract.DESTINATIONS, contract.SEARCH]
        with patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],0,json.dumps(contract.tool_schema(older)),'')), \
                patch.object(request_access,'ensure'), patch.object(request_access,'control'):
            request_access.prepare(self.config,self.state,self.mounted,None)
        with patch.object(sandbox,'run',side_effect=self.engine), patch.object(request_access,'ensure'), \
                patch.object(request_access,'control',side_effect=ValueError('Receiver connection reset')), redirect_stdout(io.StringIO()):
            request_access.prepare(self.config,self.state,self.mounted,None)
        self.assertEqual(request_access.enrollment(self.config,self.state)['capabilities'],older)
        self.assertNotIn('Debian packages','\n'.join(request_access.guidance(self.config,self.state)))
        (request_access.directory(self.state)/'enrollment.json').write_text('{broken')
        self.assertIn('Use sandbox_request','\n'.join(request_access.guidance(self.config,self.state)))
        self.assertNotIn('Debian packages','\n'.join(request_access.guidance(self.config,self.state)))

    def test_guidance_matches_each_supported_capability_subset(self):
        self.enroll()
        manifest=request_access.runtime(self.state,self.config)/'settings-request.json'
        request_access._write(manifest,{'version':1,'token':'fixture'})
        for capabilities in ([contract.PACKAGES],[],[contract.SEARCH]):
            with self.subTest(capabilities=capabilities), patch.object(request_access,'enrollment',return_value={'capabilities':capabilities}):
                text='\n'.join(request_access.guidance(self.config,self.state))
                self.assertEqual('Debian packages' in text,contract.PACKAGES in capabilities)
                self.assertEqual('additional destination' in text,contract.DESTINATIONS in capabilities)
                self.assertEqual('Web Search' in text,contract.SEARCH in capabilities)

    def test_capability_projection_requires_manifest_and_preserves_older_enrollments(self):
        value = self.enroll()
        entry = request_access.directory(self.state) / 'enrollment.json'
        manifest = request_access.runtime(self.state, self.config) / 'settings-request.json'
        request_access._write(entry, {**value, 'capabilities': list(reversed(contract.INTENTS))})
        self.assertEqual(request_access.capabilities(self.config, self.state), ())
        request_access._write(manifest, {'version': contract.VERSION, 'token': value['token']})
        self.assertEqual(request_access.capabilities(self.config, self.state), tuple(contract.INTENTS))
        request_access._write(entry, {**value, 'capabilities': []})
        self.assertEqual(request_access.capabilities(self.config, self.state), ())
        legacy = (contract.DESTINATIONS, contract.SEARCH)
        request_access._write(entry, value)
        self.assertEqual(request_access.capabilities(self.config, self.state), legacy)
        entry.write_text('{broken')
        self.assertEqual(request_access.capabilities(self.config, self.state), legacy)
        entry.unlink()
        self.assertEqual(request_access.capabilities(self.config, self.state), legacy)

    @patch('ai_sandbox_factory.gpu_access.inventory', return_value=([{'id': 'intel:0000:00:02.0:9a60', 'label': 'Synthetic Intel GPU'}], []))
    def test_reference_examples_match_the_advertised_schema_and_submit_receiver(self, inventory):
        self.assertEqual(request_access.examples(()), [])
        for capabilities in [tuple(contract.INTENTS), *((name,) for name in contract.INTENTS)]:
            with self.subTest(capabilities=capabilities):
                text = '\n'.join(request_access.examples(capabilities))
                blocks = re.findall(r'```json\s+(.*?)\s*```', text, re.DOTALL)
                self.assertTrue(blocks)
                instructions = text.split('```', 1)[0]
                self.assertIn('{"action":"schema"}', instructions)
                self.assertIn('installed tool advertises request version 2 with a changes list', instructions)
                self.assertIn('{"action":"status"}', text)
                self.assertIn('applied', text)
                schema = contract.tool_schema(capabilities)['properties']['request']
                declared = schema['properties']['changes']['items']['oneOf']
                offered = {row['properties']['type']['const'] for row in declared}
                seen = []
                for block in blocks:
                    action, request = contract.tool_call(json.loads(block))
                    self.assertEqual(action, 'submit')
                    self.assertEqual(request['version'], schema['properties']['version']['const'])
                    self.assertEqual(set(request), set(schema['required']))
                    change, = contract.intents(request)
                    self.assertIn(change['type'], offered)
                    seen.append(change['type'])
                self.assertCountEqual(seen, capabilities)

    def test_unsupported_image_does_not_enroll_or_mount_even_if_other_sandboxes_use_receiver(self):
        with patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 2, '', 'Missing helper')), \
             patch.object(request_access, 'ensure') as ensure, redirect_stdout(io.StringIO()):
            self.assertEqual(request_access.prepare(self.config, self.state, None, 'custom-image'), [])
        ensure.assert_not_called()
        self.assertIsNone(request_access.enrollment(self.config, self.state))
        availability = json.loads((request_access.directory(self.state) / 'availability.json').read_text())
        self.assertFalse(availability['available'])
        self.assertIn('Missing helper', availability['message'])
        self.assertIn('custom profile', availability['message'])

    def test_old_workspace_is_not_replaced_or_started_to_add_a_mount(self):
        with patch.object(sandbox, 'run') as run, patch.object(request_access, 'ensure') as ensure, redirect_stdout(io.StringIO()):
            self.assertEqual(request_access.prepare(self.config, self.state, {'Mounts': []}, None), [])
        run.assert_not_called()
        ensure.assert_not_called()
        self.assertIn('Container updates', (request_access.directory(self.state) / 'availability.json').read_text())

    def test_mount_must_belong_to_same_root_and_be_read_only(self):
        for mount in ({'Destination': request_access.MOUNT, 'Name': 'another-root', 'RW': False},
                      {'Destination': request_access.MOUNT, 'Name': self.volume, 'RW': True}):
            with self.subTest(mount=mount), patch.object(request_access, 'ensure') as ensure, redirect_stdout(io.StringIO()):
                self.assertEqual(request_access.prepare(self.config, self.state, {'Mounts': [mount]}, None), [])
            ensure.assert_not_called()
            self.assertIn('read-only', (request_access.directory(self.state) / 'availability.json').read_text())

    def enroll(self, *, committed=True):
        value = {'version': 1, 'name': 'example', 'root': self.key, 'instance': secrets.token_hex(16),
                 'token': secrets.token_urlsafe(32), 'committed': committed}
        request_access._write(request_access.directory(self.state) / 'enrollment.json', value)
        return value

    def test_failed_initial_setup_is_deletable_after_positive_absence_check(self):
        for committed in (False, True):
            with self.subTest(committed=committed):
                self.enroll(committed=committed)
                missing = subprocess.CompletedProcess([], 1, '', 'no such volume')
                with patch.object(request_access, '_owned', return_value=None), \
                     patch.object(sandbox, 'run', return_value=missing), patch.object(request_access, 'ensure') as ensure, \
                     patch.object(request_access, 'control') as control:
                    request_access.disable(self.config, self.state)
                    request_access.forget(self.config, self.state)
                ensure.assert_not_called()
                control.assert_not_called()

    def test_missing_receiver_with_retained_ledger_repairs_only_shared_receiver_before_revoke(self):
        value = self.enroll()
        with patch.object(request_access, '_owned', return_value=None), patch.object(request_access, '_ledger_exists', return_value=True), \
             patch.object(request_access, 'ensure', return_value={'Id': 'receiver', 'State': {'Running': True}}) as repair, \
             patch.object(request_access, 'control') as control, patch.object(sandbox, 'run') as run:
            request_access.disable(self.config, self.state)
        repair.assert_called_once_with(self.config, self.root)
        control.assert_called_once_with(self.config, self.root, {'operation': 'disable', 'instance': value['instance']}, starting=True)
        run.assert_not_called()

    def test_cannot_discard_identity_when_ledger_inspection_fails_or_volume_is_unowned(self):
        self.enroll()
        for result in (subprocess.CompletedProcess([], 125, '', 'Connection reset by peer'),
                       subprocess.CompletedProcess([], 0, json.dumps([{'Labels': {}}]), '')):
            with self.subTest(result=result), patch.object(request_access, '_owned', return_value=None), \
                 patch.object(sandbox, 'run', return_value=result):
                with self.assertRaisesRegex(ValueError, 'exit 125|unrelated'):
                    request_access.disable(self.config, self.state)
        self.assertIsNotNone(request_access.enrollment(self.config, self.state))

    def test_identity_is_bound_to_engine_root_and_sandbox_name_and_not_in_guidance(self):
        value = self.enroll()
        self.assertNotEqual(self.key, request_access.identity({**self.config, 'engine': 'docker'}, self.root))
        self.assertNotEqual(self.key, request_access.identity(self.config, self.root / 'demo'))
        self.assertIsNone(request_access.enrollment({**self.config, 'name': 'copy'}, self.state))
        self.assertEqual(request_access.guidance(self.config, self.state), [])
        runtime = request_access.runtime(self.state, self.config)
        request_access._write(runtime / 'settings-request.json', {'version': 1, 'token': value['token']})
        text = '\n'.join(request_access.guidance(self.config, self.state))
        self.assertIn('sandbox_request', text)
        self.assertNotIn(value['token'], text)
        self.assertNotIn(value['instance'], text)

    def test_last_deletion_removes_only_owned_shared_resources(self):
        value = self.enroll()
        receiver = {'Id': 'owned-receiver', 'State': {'Running': True}}
        with patch.object(request_access, '_owned', return_value=receiver), \
             patch.object(request_access, '_find_volume', return_value={'Labels': {request_access.LABEL: self.key}}), \
             patch.object(request_access, 'control') as control, patch.object(sandbox, 'run') as run:
            request_access.forget(self.config, self.state)
        control.assert_not_called()  # Last-owner cleanup needs no running receiver.
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ['podman', 'rm', '-f', 'owned-receiver'],
            ['podman', 'volume', 'rm', self.volume],
            ['podman', 'volume', 'rm', request_access.names(self.config, self.root)[2]]])
        value = self.enroll()
        with patch.object(request_access, '_owned', return_value=receiver), \
             patch.object(request_access, 'inventory', return_value=([value['instance'], 'f' * 32], [])), \
             patch.object(request_access, 'control'), patch.object(sandbox, 'run') as run:
            request_access.forget(self.config, self.state)
        run.assert_not_called()


    def test_unattempted_registration_with_allocated_ledger_is_deletable_but_lost_reply_is_not_skipped(self):
        with patch.object(sandbox, 'run', side_effect=self.engine), \
             patch.object(request_access, 'ensure', side_effect=ValueError('Startup failed')), redirect_stdout(io.StringIO()):
            request_access.prepare(self.config, self.state, None, 'fixture-image')
        self.assertIs(request_access.enrollment(self.config, self.state)['registration_attempted'], False)
        with patch.object(request_access, '_owned', return_value=None), \
             patch.object(request_access, '_ledger_exists', return_value=True), patch.object(request_access, 'ensure') as repair:
            request_access.disable(self.config, self.state)
        repair.assert_not_called()
        with patch.object(sandbox, 'run', side_effect=self.engine), patch.object(request_access, 'ensure'), \
             patch.object(request_access, 'control', side_effect=ValueError('Register reply lost')), redirect_stdout(io.StringIO()):
            request_access.prepare(self.config, self.state, self.mounted, None)
        value = request_access.enrollment(self.config, self.state)
        self.assertFalse(value['committed'])
        self.assertTrue(value['registration_attempted'])
        with patch.object(request_access, '_owned', return_value=None), \
             patch.object(request_access, '_ledger_exists', return_value=True), \
             patch.object(request_access, 'ensure', return_value={'Id':'receiver','State':{'Running':True}}) as repair, \
             patch.object(request_access, 'control') as control:
            request_access.disable(self.config, self.state)
        repair.assert_called_once()
        self.assertEqual(control.call_args.args[2]['operation'], 'disable')

    def test_malformed_peer_preserves_ledger_without_blocking_healthy_service_or_exact_revoke(self):
        value = self.enroll()
        sibling = self.root / 'broken'
        (sibling / 'settings-requests').mkdir(parents=True)
        (sibling / 'settings-requests/enrollment.json').write_text('{}')
        (sibling / 'config.json').write_text('[]')
        with redirect_stdout(io.StringIO()) as feedback:
            instances, uncertain = request_access.inventory(self.config, self.root)
            self.assertEqual(instances, [value['instance']])
            self.assertEqual(uncertain, ['broken'])
            with patch.object(request_access, 'control') as control:
                request_access._ready(self.config, self.root)
            self.assertEqual([call.args[2]['operation'] for call in control.call_args_list], ['list'])
            with patch.object(request_access, '_owned', return_value={'Id':'receiver','State':{'Running':False}}), \
                 patch.object(sandbox, 'run') as run, patch.object(request_access, 'control') as control:
                request_access.forget(self.config, self.state)
            run.assert_called_once_with(['podman','start','receiver'], capture=True)
            self.assertEqual(control.call_args.args[2], {'operation':'revoke','instance':value['instance']})
        self.assertIn('broken', feedback.getvalue())

    def test_private_atomic_write_syncs_before_replacement_and_preserves_previous_on_failure(self):
        path = self.state / 'receipt.json'
        request_access._write(path, {'old': True})
        replace = request_access.os.replace
        def inspect_temporary(temporary, destination):
            self.assertEqual(Path(temporary).stat().st_mode & 0o777, 0o600)
            self.assertTrue(sync.called)
            self.assertEqual(json.loads(path.read_text()), {'old': True})
            return replace(temporary, destination)
        with patch.object(request_access.os, 'fsync', wraps=request_access.os.fsync) as sync, \
             patch.object(request_access.os, 'replace', side_effect=inspect_temporary):
            request_access._write(path, {'new': True})
        self.assertEqual(json.loads(path.read_text()), {'new': True})
        with patch.object(request_access.os, 'fsync', side_effect=OSError('Disk I/O error')):
            with self.assertRaisesRegex(OSError, 'Disk I/O'):
                request_access._write(path, {'uncommitted': True})
        self.assertEqual(json.loads(path.read_text()), {'new': True})
        self.assertEqual(list(self.state.glob('.receipt.json-*')), [])

    def test_bad_schema_or_mount_removes_stale_guidance_and_fallback_failure_stays_optional(self):
        self.enroll()
        manifest = request_access.runtime(self.state, self.config) / 'settings-request.json'
        for output in ('not JSON', '{}'):
            request_access._write(manifest, {'version':1, 'token':'stale'})
            with patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([],0,output,'')), redirect_stdout(io.StringIO()):
                self.assertEqual(request_access.prepare(self.config, self.state, None, 'old-image'), [])
            self.assertFalse(manifest.exists())
        with patch.object(request_access, '_prepare', side_effect=OSError('Connection reset')), \
             patch.object(request_access, '_find_volume', side_effect=OSError('Engine unavailable')), redirect_stdout(io.StringIO()):
            self.assertEqual(request_access.prepare(self.config, self.state, None, 'image'), [])
        self.assertIn('Connection reset', (self.state / 'settings-requests/availability.json').read_text())


    def test_missing_identity_and_unreadable_enrollment_prevent_shared_pruning(self):
        self.enroll()
        peer = self.root / 'peer'
        (peer / 'settings-requests').mkdir(parents=True)
        (peer / 'settings-requests/enrollment.json').write_text('{}')
        for saved in ({'name':'peer'}, {'engine':'podman'}, {'name':'peer','engine':'unknown'}):
            with self.subTest(saved=saved), redirect_stdout(io.StringIO()):
                write_json(peer / 'config.json', saved)
                _, uncertain = request_access.inventory(self.config, self.root)
                self.assertEqual(uncertain, ['peer'])
        original = Path.stat
        def denied(path, *args, **kw):
            if path == peer / 'settings-requests/enrollment.json':
                raise PermissionError('Permission denied reading peer enrollment')
            return original(path, *args, **kw)
        with patch.object(Path, 'stat', denied), redirect_stdout(io.StringIO()) as feedback:
            _, uncertain = request_access.inventory(self.config, self.root)
        self.assertEqual(uncertain, ['peer'])
        self.assertIn('Permission denied', feedback.getvalue())

    def test_last_two_deletions_retire_enrollment_before_saved_state_is_removed(self):
        self.enroll()
        peer = self.root / 'peer'; peer.mkdir()
        peer_config = {**self.config, 'name':'peer'}
        write_json(peer / 'config.json', peer_config)
        request_access._write(request_access.directory(peer) / 'enrollment.json', {
            'version':1, 'name':'peer', 'root':self.key, 'instance':secrets.token_hex(16), 'token':secrets.token_urlsafe(32)})
        with patch.object(request_access, '_owned', return_value={'Id':'receiver','State':{'Running':False}}), \
             patch.object(request_access, '_find_volume', return_value={'Labels':{request_access.LABEL:self.key}}), \
             patch.object(request_access, 'control') as control, patch.object(sandbox, 'run') as run:
            # Deletion A releases the shared lock before removing its state;
            # force deletion B to reach forget in exactly that interval.
            request_access.forget(self.config, self.state)
            self.assertTrue((self.state / 'config.json').exists())
            self.assertIsNone(request_access.enrollment(self.config, self.state))
            self.assertEqual(control.call_args.args[2]['operation'], 'revoke')
            request_access.forget(peer_config, peer)
            operations = [call.args[0] for call in run.call_args_list]
        self.assertEqual(operations, [
            ['podman','start','receiver'], ['podman','rm','-f','receiver'],
            ['podman','volume','rm',self.volume], ['podman','volume','rm',request_access.names(self.config,self.root)[2]]])
        self.assertIsNone(request_access.enrollment(peer_config, peer))


if __name__ == '__main__':
    unittest.main()

"""Scratch is a host option. No real hypervisor, installation or host changes."""
import contextlib
import io
import json
import socket
import subprocess
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_sandbox_factory import cli_scratch, host_platform as host, sandbox, scratch, scratch_linux, simple_setup


class Providers(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.system = self.enterContext(patch.object(host.platform, 'system', return_value='Linux'))
        self.release = self.enterContext(patch.object(host.platform, 'release', return_value='native'))
        self.enterContext(patch.object(host.platform, 'machine', return_value='x86_64'))

    def doctor(self, ready=False):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            args = SimpleNamespace(action='doctor', json=True)
            if ready:
                cli_scratch.run(args)
            else:
                with self.assertRaises(SystemExit) as failure:
                    cli_scratch.run(args)
                self.assertEqual(failure.exception.code, 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result['ready'], ready)
        self.assertIn('docs/scratch-vm.md', result['docs'])
        return result

    def ordinary(self):
        for config in ({}, {'scratch_vm': {'enabled': False, 'allow': ['create']}}):
            self.assertFalse(scratch.policy(config)['enabled'])
            self.assertEqual(scratch.mounts(config, self.state), [])
            scratch.started(config, self.state)
            self.assertFalse(list(self.state.iterdir()))
        hint = simple_setup.scratch_choices()['hint']
        if host.scratch_supported():
            self.assertIn('scratch doctor', hint)
        else:
            self.assertIn('Linux host with KVM', hint)
            self.assertNotIn('scratch doctor', hint)

    def test_cli_shows_action_and_preserves_json_and_state_directory(self):
        import shlex
        args = SimpleNamespace(action='status', name='demo', state_dir=str(self.state / 'state root'), json=False)
        status = dict(state='running', ready=True, error='', internet=False, ports=[], revision='internal',
                      size=dict(cpus=2, memory_gib=2, disk_gib=16))
        with patch.object(scratch, 'status', return_value=status):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                cli_scratch.run(args)
            text = output.getvalue()
            self.assertNotIn('internal', text)
            self.assertIn('Internet off.', text)
            self.assertEqual(shlex.split(text.splitlines()[-1])[-5:],
                             ['--state-dir', args.state_dir, 'scratch', 'ssh', 'demo'])
            args.json = True
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                cli_scratch.run(args)
            self.assertEqual(json.loads(output.getvalue()), status)

    def test_missing_review_and_failed_first_boot_give_actionable_errors(self):
        args = SimpleNamespace(action='apply', name='demo', state_dir=str(self.state), json=False, review='unused')
        with self.assertRaisesRegex(ValueError, 'Preview the operation again'):
            cli_scratch.run(args)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            cli_scratch._show_status(args, dict(state='absent', error='Disk full.'))
        self.assertEqual(output.getvalue().strip(), 'Disk full.')

    def test_missing_capacity_is_not_reported_as_too_little_memory(self):
        with patch.object(host, 'linux_scratch_capacity', return_value=(2, 0, 0)):
            self.assertIn('Cannot read host CPU or memory', ' '.join(self.doctor()['issues']))
            with self.assertRaisesRegex(ValueError, 'Cannot determine host CPU or memory'):
                scratch.rules.admit(self.state, scratch.rules.defaults())

    def test_cli_separates_progress_from_json_including_engine_output(self):
        code = """
import subprocess, sys
from ai_sandbox_factory.cli_scratch import _progress
with _progress():
    print('Preparing')
    subprocess.run([sys.executable, '-c', 'print("Building")'], check=True)
print('{}')
"""
        result = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), {})
        self.assertIn('Preparing', result.stderr)
        self.assertIn('Building', result.stderr)

    def test_no_provider_and_other_hosts(self):
        for system in ('Darwin', 'Windows', 'Linux'):
            self.system.return_value = system
            self.release.return_value = 'microsoft-standard-WSL2'
            self.ordinary()
            self.assertEqual(self.doctor()['status'], 'unsupported')
            with self.assertRaisesRegex(ValueError, 'No Scratch VM provider'):
                host.require_scratch()
        self.release.return_value = 'native'
        with patch.object(host, 'SCRATCH_PROVIDERS', ()):
            self.ordinary()
            self.assertIsNone(self.doctor()['provider'])
            self.assertFalse(scratch.mounts({'scratch_vm': {'enabled': True}}, self.state))

    def test_different_host_dispatches_its_registered_driver_and_capacity(self):
        self.system.return_value = 'ExampleOS'
        provider = host.ScratchProvider('Example', 'ExampleOS', ('x86_64',), '.example', 'Driver', host.SCRATCH_DOCS)
        driver = SimpleNamespace(doctor=lambda *, probe: [], capacity=lambda: (4, 16, 10),
                                 host_addresses=lambda: ['1.1.1.1'], free_disk_bytes=lambda state: 36 * 2**30)
        with patch.object(host, 'SCRATCH_PROVIDERS', (*host.SCRATCH_PROVIDERS, provider)), \
                patch.object(host, 'import_module', return_value=SimpleNamespace(Driver=lambda: driver)):
            self.assertIs(host.scratch_driver(), driver)
            self.assertEqual(host.scratch_capacity(), (4, 16, 10))
            self.assertEqual(self.doctor(True)['provider'], 'Example')
            with patch.object(scratch_linux, '_run', side_effect=AssertionError('unexpected Linux tool')):
                policy = sandbox.network_policy({'scratch_vm': {'enabled': True}}, [('1.1.1.1', 443)])
                self.assertIn('http_access allow ip_0 port_0 !scratch', policy)
                size = scratch.rules.shape(scratch.rules.defaults())
                scratch.rules.admit(self.state, size)
                with self.assertRaisesRegex(ValueError, '37 GiB free'):
                    scratch.rules.admit(self.state, dict(size, disk_gib=17))

    def test_optional_adapter_load_failure_leaves_setup_available(self):
        with patch.object(host, 'import_module', side_effect=ImportError):
            self.ordinary()
            policy = sandbox.network_policy({'scratch_vm': {'enabled': True}}, [('example.org', 443)])
            self.assertIn('example.org', policy)
            self.assertNotIn('name=scratch', policy)
            self.assertEqual(self.doctor()['status'], 'not_ready')
            with self.assertRaisesRegex(ValueError, 'Microsandbox'):
                host.require_scratch()

    def test_ssh_uses_the_current_private_relay_without_a_local_msb(self):
        state = self.state
        client = state / 'scratch-client'
        client.mkdir()
        generation = 'a' * 32
        network = dict(ports=[3000], internet=False)
        workspace = dict(Id='workspace', State=dict(Running=True), Mounts=[
            dict(Source=str(client), Destination='/run/factory-scratch', RW=False)])
        self.enterContext(patch.object(host, 'private_runtime_dir', return_value=state))
        self.enterContext(patch.object(host, 'scratch_cli', side_effect=AssertionError('unexpected msb lookup')))
        self.enterContext(patch.object(sandbox, 'inspect', return_value=workspace))
        relay = self.enterContext(patch.object(scratch_linux.scratch_bridge, 'request', return_value=None))
        def target():
            return host.scratch_driver().ssh_target(state, dict(name='example'), generation, network)
        with self.assertRaisesRegex(ValueError, 'Start the scratch VM'):
            target()
        relay.assert_called_once_with(state / ('scratch-' + generation), 'status')
        relay.return_value = dict(workspace='workspace', **network)
        with self.assertRaisesRegex(ValueError, 'wait for SSH'):
            target()
        listener = self.enterContext(socket.socket(socket.AF_UNIX))
        listener.bind(str(client / 'ssh.sock'))
        self.assertEqual(target(), 'workspace')
        for change in (dict(workspace='other'), dict(internet=True), dict(ports=[])):
            relay.return_value = dict(workspace='workspace', **network) | change
            with self.assertRaisesRegex(ValueError, 'connections have changed'):
                target()
        workspace['State']['Running'] = False
        with self.assertRaisesRegex(ValueError, 'Start the main sandbox'):
            target()

    def test_linux_missing_prerequisites_then_recovery(self):
        with patch.object(host, 'scratch_cli', return_value=str(self.state / 'missing')) as cli, \
                patch.object(scratch_linux.os, 'access', return_value=False) as access, \
                patch.object(scratch_linux.shutil, 'which', return_value=None) as which, \
                patch.object(scratch_linux, '_run', return_value='msb 0.8.6') as run, \
                patch.object(host, 'linux_scratch_capacity', return_value=(4, 16, 12)):
            self.ordinary()
            result = self.doctor()
            self.assertEqual(result['status'], 'not_ready')
            for item in ('/dev/kvm', 'ssh-keygen', 'taskset', 'iproute2', 'microsandbox==0.8.7'):
                self.assertIn(item, ' '.join(result['issues']))
            with patch.object(scratch, 'status', return_value=dict(state='absent', policy=scratch.normalize({}))), \
                    self.assertRaisesRegex(ValueError, 'scratch doctor.*docs/scratch-vm'):
                scratch.plan(self.state, 'create')
            run.assert_not_called()
            self.assertFalse(list(self.state.iterdir()))
            access.return_value = True
            which.return_value = '/example/tool'
            cli.return_value = __file__
            self.assertEqual(simple_setup.scratch_choices()['hint'], '')
            run.assert_not_called()
            self.assertIn('0.8.7', self.doctor()['issues'][0])
            run.side_effect = ValueError('failed')
            self.assertIn('msb --version', self.doctor()['issues'][0])
            run.side_effect = None
            run.return_value = 'msb 0.8.7'
            self.assertEqual(self.doctor(True)['status'], 'ready')
            self.assertTrue(scratch.mounts({'scratch_vm': {'allow': []}}, self.state))

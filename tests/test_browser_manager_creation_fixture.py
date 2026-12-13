"""Creation fixture directories retain failed and interrupted native work."""
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from browser_manager_creation import fixture_directory, fixture_environment


class CreationFixtureTests(unittest.TestCase):
    def test_private_defaults_preserve_the_selected_mac_engine_configuration(self):
        from ai_sandbox_factory import host_platform
        for mac, selected in ((True, None), (True, '/selected/podman.json'), (False, None)):
            with self.subTest(mac=mac, selected=selected), \
                    patch.object(host_platform, 'is_mac', return_value=mac), \
                    patch.dict(os.environ, {'XDG_CONFIG_HOME': '/original/config',
                        **({'PODMAN_CONNECTIONS_CONF': selected} if selected else {})}, clear=True):
                values = fixture_environment(Path('/fixture'))
                self.assertEqual(values['XDG_CONFIG_HOME'], '/fixture/host-config')
                self.assertEqual(values['SANDBOX_REGISTRY_DIR'], '/fixture/library')
                if mac:
                    self.assertEqual(values['PODMAN_CONNECTIONS_CONF'], selected or
                                     '/original/config/containers/podman-connections.json')
                else:
                    self.assertNotIn('PODMAN_CONNECTIONS_CONF', values)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='factory-fixture-retention-')
        self.addCleanup(self.temporary.cleanup)
        self.output = Path(self.temporary.name)

    def test_recovery_identity_is_available_before_native_work(self):
        with fixture_directory(self.output, names=['actual-new-fixture', 'actual-copy-fixture']) as root:
            receipt = json.loads((self.output / 'fixture-recovery.json').read_text())
            self.assertEqual(receipt, {'root': str(root), 'status': 'active',
                                      'names': ['actual-new-fixture', 'actual-copy-fixture'], 'state_root': str(root / 'state'),
                                      'states': [str(root / 'state/actual-new-fixture'), str(root / 'state/actual-copy-fixture')]})
            self.assertFalse((root / 'state').exists())

    def test_failed_work_keeps_root_job_and_workspace(self):
        with self.assertRaisesRegex(RuntimeError, 'still running'):
            with fixture_directory(self.output, names=['retained-fixture', 'retained-copy']) as root:
                (root / 'job.json').write_text('{"status":"running"}')
                (root / 'project.txt').write_text('Keep synthetic work.')
                raise RuntimeError('still running')
        receipt = json.loads((self.output / 'fixture-recovery.json').read_text())
        self.assertEqual(receipt, {'root': str(root), 'status': 'retained', 'names': ['retained-fixture', 'retained-copy'],
                                        'state_root': str(root / 'state'), 'states': [str(root / 'state/retained-fixture'), str(root / 'state/retained-copy')]})
        self.assertEqual((root / 'job.json').read_text(), '{"status":"running"}')
        self.assertEqual((root / 'project.txt').read_text(), 'Keep synthetic work.')
        self.addCleanup(shutil.rmtree, root)

    def test_normal_return_removes_only_its_fixture_directory(self):
        unrelated = self.output / 'unrelated.txt'
        unrelated.write_text('Keep unrelated work.')
        with fixture_directory(self.output, names=['retained-fixture', 'retained-copy']) as root:
            (root / 'project.txt').write_text('Synthetic completed fixture.')
        self.assertFalse(root.exists())
        self.assertEqual(unrelated.read_text(), 'Keep unrelated work.')
        self.assertEqual(json.loads((self.output / 'fixture-recovery.json').read_text()),
                         {'root': str(root), 'status': 'removed', 'names': ['retained-fixture', 'retained-copy'],
                          'state_root': str(root / 'state'), 'states': [str(root / 'state/retained-fixture'), str(root / 'state/retained-copy')]})

    def test_process_interruption_preserves_active_recovery_receipt(self):
        import browser_manager_creation
        module = str(Path(browser_manager_creation.__file__).resolve())
        code = """import importlib.util,os,pathlib,sys
spec=importlib.util.spec_from_file_location('owned_lifecycle_fixture',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
with module.fixture_directory(pathlib.Path(sys.argv[2]), names=['retained-fixture', 'retained-copy']) as root:
 (root/'job.json').write_text('{"status":"running"}')
 os._exit(73)
"""
        child = subprocess.run([sys.executable, '-I', '-c', code, module, str(self.output)],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(child.returncode, 73, child.stderr)
        receipt = json.loads((self.output / 'fixture-recovery.json').read_text())
        self.assertEqual(receipt['status'], 'active')
        self.assertEqual(receipt['names'], ['retained-fixture', 'retained-copy'])
        self.assertEqual([Path(state) for state in receipt['states']],
                         [Path(receipt['state_root']) / name for name in receipt['names']])
        root = Path(receipt['root'])
        self.addCleanup(shutil.rmtree, root)
        self.assertEqual((root / 'job.json').read_text(), '{"status":"running"}')

    def test_failed_browser_phase_keeps_native_state_without_attempting_delete(self):
        from types import ModuleType
        from unittest.mock import Mock, patch
        import browser_manager_creation

        api = ModuleType('playwright.sync_api')
        api.expect = Mock()
        api.sync_playwright = Mock(side_effect=RuntimeError('browser unavailable'))
        geometry = ModuleType('manager_geometry')
        geometry.expand_creation_sections = Mock()

        def start(state_root):
            receipt = json.loads((self.output / 'fixture-recovery.json').read_text())
            for name in receipt['names']:
                (state_root / name).mkdir(parents=True)
            return 'http://127.0.0.1/owned-fixture'

        with patch.dict(sys.modules, {'playwright.sync_api': api, 'manager_geometry': geometry}), \
             patch.object(browser_manager_creation.manager, 'start', autospec=True, side_effect=start), \
             patch.object(browser_manager_creation.manager, 'stop', autospec=True) as stop, \
             patch.object(browser_manager_creation.subprocess, 'run', autospec=True) as command:
            with self.assertRaisesRegex(RuntimeError, 'browser unavailable'):
                browser_manager_creation.check(self.output)
        receipt = json.loads((self.output / 'fixture-recovery.json').read_text())
        root = Path(receipt['root'])
        self.addCleanup(shutil.rmtree, root)
        self.assertEqual(receipt['status'], 'retained')
        self.assertTrue(all(Path(state).is_dir() for state in receipt['states']))
        self.assertEqual((root / 'project/user.txt').read_text(), 'Keep source project.')
        self.assertEqual((root / 'copy-project/user.txt').read_text(), 'Keep copy project.')
        command.assert_not_called()
        stop.assert_called_once_with(Path(receipt['state_root']))

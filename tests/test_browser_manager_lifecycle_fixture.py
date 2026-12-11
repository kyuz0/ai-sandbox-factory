"""Lifecycle fixture directories retain failed and interrupted native work."""
import json
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest

from browser_manager_lifecycle import fixture_directory


class LifecycleFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='factory-fixture-retention-')
        self.addCleanup(self.temporary.cleanup)
        self.output = Path(self.temporary.name)

    def test_recovery_identity_is_available_before_native_work(self):
        with fixture_directory(self.output, name='actual-generated-fixture') as root:
            receipt = json.loads((self.output / 'fixture-recovery.json').read_text())
            self.assertEqual(receipt, {'root': str(root), 'status': 'active',
                                      'name': 'actual-generated-fixture', 'state_root': str(root / 'state'),
                                      'state': str(root / 'state/actual-generated-fixture')})
            self.assertFalse((root / 'state').exists())

    def test_failed_work_keeps_root_job_and_workspace(self):
        with self.assertRaisesRegex(RuntimeError, 'still running'):
            with fixture_directory(self.output, name='retained-fixture') as root:
                (root / 'job.json').write_text('{"status":"running"}')
                (root / 'project.txt').write_text('Keep synthetic work.')
                raise RuntimeError('still running')
        receipt = json.loads((self.output / 'fixture-recovery.json').read_text())
        self.assertEqual(receipt, {'root': str(root), 'status': 'retained', 'name': 'retained-fixture',
                                        'state_root': str(root / 'state'), 'state': str(root / 'state/retained-fixture')})
        self.assertEqual((root / 'job.json').read_text(), '{"status":"running"}')
        self.assertEqual((root / 'project.txt').read_text(), 'Keep synthetic work.')
        self.addCleanup(shutil.rmtree, root)

    def test_normal_return_removes_only_its_fixture_directory(self):
        unrelated = self.output / 'unrelated.txt'
        unrelated.write_text('Keep unrelated work.')
        with fixture_directory(self.output, name='retained-fixture') as root:
            (root / 'project.txt').write_text('Synthetic completed fixture.')
        self.assertFalse(root.exists())
        self.assertEqual(unrelated.read_text(), 'Keep unrelated work.')
        self.assertEqual(json.loads((self.output / 'fixture-recovery.json').read_text()),
                         {'root': str(root), 'status': 'removed', 'name': 'retained-fixture',
                          'state_root': str(root / 'state'), 'state': str(root / 'state/retained-fixture')})

    def test_process_interruption_preserves_active_recovery_receipt(self):
        import browser_manager_lifecycle
        module = str(Path(browser_manager_lifecycle.__file__).resolve())
        code = """import importlib.util,os,pathlib,sys
spec=importlib.util.spec_from_file_location('owned_lifecycle_fixture',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
with module.fixture_directory(pathlib.Path(sys.argv[2]), name='retained-fixture') as root:
 (root/'job.json').write_text('{"status":"running"}')
 os._exit(73)
"""
        child = subprocess.run([sys.executable, '-I', '-c', code, module, str(self.output)],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(child.returncode, 73, child.stderr)
        receipt = json.loads((self.output / 'fixture-recovery.json').read_text())
        self.assertEqual(receipt['status'], 'active')
        self.assertEqual(receipt['name'], 'retained-fixture')
        self.assertEqual(Path(receipt['state']), Path(receipt['state_root']) / receipt['name'])
        root = Path(receipt['root'])
        self.addCleanup(shutil.rmtree, root)
        self.assertEqual((root / 'job.json').read_text(), '{"status":"running"}')

"""Distinct config aliases sharing workstation keys use one transaction owner."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from ai_sandbox_factory import creation_defaults, operation_locks, operations


class DefaultsAliasOwnershipTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        runtime = self.root / 'runtime'
        runtime.mkdir(mode=0o700)
        self.enterContext(patch.object(operation_locks, 'private_runtime_dir', return_value=runtime))
        shared = self.root / 'shared'
        shared.mkdir()
        self.writer = shared / 'writer.json'
        self.reader = shared / 'reader.json'
        for directory, target in [('config', self.writer), ('other-config', self.reader)]:
            alias = self.root / directory / 'ai-sandbox-factory' / 'cockpit.json'
            alias.parent.mkdir(parents=True)
            alias.symlink_to(target)
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'other-config')))
        settings = operations.save_web_defaults({'enabled': True, 'providers': {'brave': {}}},
                                               {'brave': 'synthetic-original'})
        self.web = settings['options']['web_access']
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'config')):
            operations.save_defaults({'memory': '16g'})
        self.original = self.writer.read_bytes(), self.reader.read_bytes(), operations.search_keys_path().read_bytes()
        self.child = [sys.executable, str(Path(__file__).with_name('defaults_save_process.py')), '--root', str(self.root)]

    def test_other_leaf_reader_waits_for_writer_and_recovers_after_its_death(self):
        with subprocess.Popen([*self.child, '--gate'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, cwd=self.root) as writer, ThreadPoolExecutor(2) as pool:
            queued = threading.Event()
            flock = operation_locks.fcntl.flock

            def observe_wait(fd, flags):
                if flags == operation_locks.fcntl.LOCK_EX:
                    queued.set()
                return flock(fd, flags)

            try:
                self.assertEqual(pool.submit(writer.stdout.readline).result(20), 'keys-published\n')
                with patch.object(operation_locks.fcntl, 'flock', side_effect=observe_wait):
                    read = pool.submit(operations.default_search_keys, self.web)
                    self.assertTrue(queued.wait(20), 'the other config leaf bypassed ownership')
                    self.assertFalse(read.done())
                    writer.kill()
                    writer.wait(20)
                    self.assertEqual(read.result(20), {'brave': 'synthetic-original'})
            finally:
                if writer.poll() is None:
                    writer.kill()
                    writer.wait(20)

    def test_other_leaf_recovers_writer_config_and_keys_and_keeps_its_own_config(self):
        result = subprocess.run([*self.child, '--stop-after', 'settings'], cwd=self.root, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 73, result.stderr)
        keys = operations.search_keys_path()
        journal = creation_defaults._journal(creation_defaults._locations())
        self.assertNotEqual(self.writer.read_bytes(), self.original[0])
        self.assertNotEqual(keys.read_bytes(), self.original[2])
        self.assertTrue(journal.is_file())
        self.assertEqual(operations.load_defaults()['memory'], '8g')
        self.assertEqual((self.writer.read_bytes(), self.reader.read_bytes(), keys.read_bytes()), self.original)
        self.assertFalse(journal.exists())

    def test_cross_leaf_recovery_refuses_outside_or_symlinked_record_targets(self):
        result = subprocess.run([*self.child, '--stop-after', 'settings'], cwd=self.root, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 73, result.stderr)
        journal = creation_defaults._journal(creation_defaults._locations())
        record = json.loads(journal.read_bytes())
        keys = operations.search_keys_path()
        before = self.writer.read_bytes(), self.reader.read_bytes(), keys.read_bytes()
        outside = self.root / 'unrelated.json'
        outside.write_bytes(before[0])
        outside.chmod(0o600)
        link = self.writer.with_name('redirect.json')
        link.symlink_to(outside)
        for target in (outside, link, keys, journal):
            with self.subTest(target=target.name):
                creation_defaults._write(journal, {**record, 'paths': [str(target), str(keys)]})
                receipt = journal.read_bytes()
                with self.assertRaisesRegex(ValueError, 'recovery record.*invalid'):
                    operations.load_defaults()
                self.assertEqual((self.writer.read_bytes(), self.reader.read_bytes(), keys.read_bytes()), before)
                self.assertEqual(outside.read_bytes(), before[0])
                self.assertEqual(journal.read_bytes(), receipt)

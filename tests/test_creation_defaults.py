"""Workstation saves preserve reviewed choices and private search credentials."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from ai_sandbox_factory import creation_defaults as owner, operation_locks, operations, web_access


class CreationDefaultsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-defaults-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir(mode=0o700)
        for item in (patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'config')),
                     patch.object(operation_locks, 'private_runtime_dir', return_value=self.runtime)):
            item.start()
            self.addCleanup(item.stop)
        self.path = operations.defaults_path()
        self.keys = operations.search_keys_path()

    def search(self, key='synthetic-original'):
        return operations.save_web_defaults({'enabled': True, 'providers': {'brave': {}}}, {'brave': key})

    def child(self, *arguments):
        return [sys.executable, str(Path(__file__).with_name('defaults_save_process.py')),
                '--root', str(self.root), *arguments]

    def crash(self, boundary, action='save'):
        result = subprocess.run(self.child('--action', action, '--stop-after', boundary),
                                cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 73, f'fault boundary {boundary} did not fire: {result.stderr}')

    def test_process_death_before_commit_recovers_exact_previous_pair_through_native_reader(self):
        self.search()
        before = self.path.read_bytes(), self.keys.read_bytes()
        for boundary in ('journal', 'keys', 'settings', 'before-commit'):
            with self.subTest(boundary=boundary):
                self.crash(boundary)
                journal = owner._journal(owner._locations())
                self.assertTrue(journal.is_file())
                self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
                read = subprocess.run(self.child('--action', 'read'), cwd=self.root,
                    capture_output=True, text=True, timeout=30, check=True)
                self.assertEqual(json.loads(read.stdout), {'memory':'8g', 'keys':{'brave':'synthetic-original'}})
                self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)
                self.assertFalse(journal.exists())

    def test_process_death_after_commit_keeps_the_new_pair(self):
        self.search()
        self.crash('commit')
        self.assertEqual(operations.load_defaults()['memory'], '12g')
        self.assertEqual(operations.default_search_keys(operations.load_defaults()['options']['web_access']),
                         {'brave':'synthetic-replacement'})
        self.assertFalse(owner._journal(owner._locations()).exists())

    def test_first_save_death_and_interrupted_recovery_preserve_absence_and_previous_pair(self):
        unrelated = self.root / 'user.txt'
        unrelated.write_text('Keep this work.')
        self.crash('settings')
        self.assertEqual(operations.load_defaults()['memory'], '8g')
        self.assertFalse(self.path.exists())
        self.assertFalse(self.keys.exists())
        self.search()
        before = self.path.read_bytes(), self.keys.read_bytes()
        self.crash('settings')
        self.crash('keys', action='recover')
        self.assertTrue(owner._journal(owner._locations()).exists())
        operations.load_defaults()
        self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)
        self.assertFalse(owner._journal(owner._locations()).exists())
        self.assertEqual(unrelated.read_text(), 'Keep this work.')

    def test_recovery_preserves_external_edits_and_its_private_record(self):
        self.search()
        for destination in (self.path, self.keys):
            with self.subTest(destination=destination.name):
                self.crash('settings')
                journal = owner._journal(owner._locations())
                transaction = journal.read_bytes()
                original = destination.read_bytes()
                destination.write_bytes(original + b'\n')
                changed = self.path.read_bytes(), self.keys.read_bytes()
                with self.assertRaisesRegex(owner.DefaultsChanged, 'outside the interrupted save'):
                    operations.load_defaults()
                self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), changed)
                self.assertEqual(journal.read_bytes(), transaction)
                # Explicitly restore the fixture's known transaction bytes so
                # the permitted recovery can finish before the next case.
                destination.write_bytes(original)
                operations.load_defaults()

    def test_native_reader_waits_for_independent_writer_without_printing_or_reading_partial_files(self):
        self.search()
        process = subprocess.Popen(self.child('--gate'), cwd=self.root, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        queued = threading.Event()
        released = False
        flock = operation_locks.fcntl.flock
        def observe_wait(fd, flags):
            if flags == operation_locks.fcntl.LOCK_EX:
                queued.set()
            return flock(fd, flags)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                try:
                    milestone = pool.submit(process.stdout.readline)
                    self.assertEqual(milestone.result(20), 'keys-published\n')
                    output = io.StringIO()
                    with redirect_stdout(output), patch.object(operation_locks.fcntl, 'flock', side_effect=observe_wait), \
                            patch.object(owner, '_bytes', wraps=owner._bytes) as read:
                        result = pool.submit(operations.defaults_snapshot)
                        self.assertTrue(queued.wait(20), 'reader never queued behind the writer')
                        self.assertFalse(result.done())
                        read.assert_not_called()
                        process.stdin.write('continue\n')
                        process.stdin.flush()
                        released = True
                        self.assertEqual(result.result(20)['values']['memory'], '12g')
                    self.assertEqual(output.getvalue(), '')
                finally:
                    if process.poll() is None:
                        if not released:
                            try:
                                process.stdin.write('continue\n')
                                process.stdin.flush()
                            except BrokenPipeError:
                                pass
                        try:
                            process.wait(20)
                        except subprocess.TimeoutExpired:
                            process.terminate()
                            process.wait(20)
                            raise
        finally:
            if process.poll() is None:
                process.terminate()
            stdout, stderr = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), 'saved')
        self.assertEqual(operations.default_search_keys(operations.load_defaults()['options']['web_access']),
                         {'brave':'synthetic-replacement'})

    def test_private_file_reader_rejects_fifo_link_and_wide_modes_without_hanging(self):
        probe = self.root / 'probe'
        os.mkfifo(probe, 0o600)
        result = subprocess.run(self.child('--action', 'probe'), cwd=self.root,
            capture_output=True, text=True, timeout=20, check=True)
        self.assertEqual(result.stdout.strip(), 'rejected')
        probe.unlink()
        target = self.root / 'private-target'
        target.write_text('synthetic-private')
        target.chmod(0o600)
        probe.symlink_to(target)
        with self.assertRaises(ValueError):
            owner._bytes(probe)
        self.assertEqual(target.read_text(), 'synthetic-private')
        probe.unlink()
        probe.write_text('synthetic-private')
        probe.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'private') as error:
            owner._bytes(probe)
        self.assertNotIn('synthetic-private', str(error.exception))
        probe.chmod(0o600)
        self.assertEqual(owner._bytes(probe), b'synthetic-private')

    def test_corrupt_key_records_fail_cleanly_before_non_key_save(self):
        self.search()
        config = self.path.read_bytes()
        for value in (b'not-json', b'[]', b'{"brave":true}'):
            self.keys.write_bytes(value)
            for action in (lambda: operations.save_defaults({'memory':'16g'}),
                           lambda: operations.save_web_defaults({'enabled':True, 'providers':{'exa':{}}}, {},
                                                                expected=operations.defaults_snapshot()['receipt']),
                           lambda: operations.default_search_keys(operations.load_defaults()['options']['web_access'])):
                with self.assertRaisesRegex(ValueError, 'Cannot read saved search keys'):
                    action()
                self.assertEqual(self.path.read_bytes(), config)
                self.assertEqual(self.keys.read_bytes(), value)
                self.assertFalse(owner._journal(owner._locations()).exists())

    def test_invalid_recovery_metadata_is_kept_without_overwriting_either_file(self):
        self.search()
        self.crash('keys')
        journal = owner._journal(owner._locations())
        value = json.loads(journal.read_bytes())
        before = self.path.read_bytes(), self.keys.read_bytes()
        for change in ({'version': True}, {'after': ['not-a-digest', None]}, {'paths': ['unrelated', 'files']}):
            with self.subTest(change=change):
                owner._write(journal, {**value, **change})
                record = journal.read_bytes()
                with self.assertRaisesRegex(ValueError, 'recovery record.*invalid'):
                    operations.load_defaults()
                self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)
                self.assertEqual(journal.read_bytes(), record)
        owner._write(journal, value)
        operations.load_defaults()
        self.assertFalse(journal.exists())

    def test_live_save_keeps_external_edits_after_the_recovery_record_is_written(self):
        self.search()
        keys = self.keys.read_bytes()
        journal = owner._journal(owner._locations())
        write = owner._write
        changed = []
        def edit_after_preparation(path, value):
            write(path, value)
            if path == journal:
                settings = json.loads(self.path.read_bytes())
                settings['memory'] = '16g'
                self.path.write_text(json.dumps(settings))
                changed.append(self.path.read_bytes())
        for changes in ({'workspace_parent':str(self.root)}, {'memory':'16g'}):
            operations.save_defaults({'memory':'8g'})
            changed.clear()
            with patch.object(owner, '_write', side_effect=edit_after_preparation):
                with self.assertRaisesRegex(owner.DefaultsChanged, 'changed outside'):
                    operations.save_defaults(changes)
            self.assertEqual(self.path.read_bytes(), changed[0])
            self.assertEqual(self.keys.read_bytes(), keys)
            self.assertFalse(journal.exists())

    def test_recovery_record_cleanup_failure_reports_uncertainty_and_allows_retry(self):
        self.search()
        before = self.path.read_bytes(), self.keys.read_bytes()
        self.crash('settings')
        journal = owner._journal(owner._locations())
        remove = owner._remove
        def fail(path):
            if path == journal:
                raise OSError('synthetic recovery cleanup failure')
            return remove(path)
        with patch.object(owner, '_remove', side_effect=fail):
            with self.assertRaisesRegex(owner.DefaultsUncertain, 'recovery cleanup failure'):
                operations.load_defaults()
        self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)
        self.assertTrue(journal.exists())
        operations.load_defaults()
        self.assertFalse(journal.exists())

    def test_cross_directory_config_alias_uses_the_target_keys_and_receipt(self):
        self.search()
        before = operations.defaults_snapshot()
        alias = self.root / 'alias-config' / 'ai-sandbox-factory'
        alias.mkdir(parents=True)
        selected = alias / 'cockpit.json'
        selected.symlink_to(self.path)
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(alias.parent)):
            self.assertEqual(operations.search_keys_path(), self.keys)
            self.assertEqual(operations.defaults_snapshot(), before)
            result = operations.save_defaults({'memory':'12g'}, expected=before['receipt'])
            self.assertEqual(result['memory'], '12g')
            self.assertEqual(operations.default_search_keys(result['options']['web_access']), {'brave':'synthetic-original'})
        self.assertTrue(selected.is_symlink())
        self.assertFalse((alias / 'web-access-keys.json').exists())
        self.assertEqual(operations.load_defaults()['memory'], '12g')

    def test_config_key_and_journal_roles_cannot_alias_one_file(self):
        self.search()
        before = self.path.read_bytes(), self.keys.read_bytes()
        journal = owner._journal(owner._locations())
        for existing in (self.path, self.keys):
            with self.subTest(existing=existing.name):
                os.link(existing, journal)
                try:
                    with self.assertRaisesRegex(ValueError, 'separate files'):
                        operations.load_defaults()
                    self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)
                finally:
                    journal.unlink()
        alias = self.root / 'role-alias'
        alias.symlink_to(self.keys)
        with patch.object(operations, 'defaults_path', return_value=alias):
            with self.assertRaisesRegex(ValueError, 'separate files'):
                operations.save_defaults({'memory':'16g'})
        self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)

    def test_snapshot_does_not_create_defaults_and_missing_values_are_independent(self):
        first = operations.defaults_snapshot()
        first['values']['editor']['mode'] = 'pi'
        self.assertEqual(operations.defaults_snapshot()['values'], operations.load_defaults())
        self.assertFalse(self.path.exists())

    def test_reading_choices_does_not_open_unused_credentials(self):
        self.search()
        self.keys.chmod(0o644)
        with patch.object(owner, '_bytes', wraps=owner._bytes) as read:
            self.assertEqual(operations.load_defaults()['memory'], '8g')
        self.assertNotIn(self.keys, [call.args[0] for call in read.call_args_list])
        with self.assertRaisesRegex(ValueError, 'private'):
            operations.defaults_snapshot()

    def test_snapshot_receipt_describes_the_values_captured_before_an_external_edit(self):
        self.search()
        read = owner._bytes
        for destination in (self.path, self.keys):
            with self.subTest(destination=destination.name):
                changed = []
                def external_edit(path, **kwargs):
                    raw = read(path, **kwargs)
                    if path == destination and not changed:
                        changed.append(path)
                        value = json.loads(raw)
                        if path == self.path:
                            value['memory'] = '16g'
                        else:
                            value['brave']['key'] = 'synthetic-external'
                        destination.write_text(json.dumps(value))
                    return raw
                capture = operations.defaults_snapshot if destination == self.path else lambda: operations.default_search_snapshot(
                    operations.load_defaults()['options']['web_access'])
                with patch.object(owner, '_bytes', side_effect=external_edit):
                    saved = capture()
                self.assertEqual(changed, [destination])
                if destination == self.path:
                    self.assertEqual(saved['values']['memory'], '8g')
                else:
                    self.assertEqual(saved['keys'], {'brave':'synthetic-original'})
                before = self.path.read_bytes(), self.keys.read_bytes()
                with self.assertRaises(owner.DefaultsChanged):
                    operations.save_defaults({'memory':'8g'}, expected=saved['receipt'])
                self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)
                self.search()
                operations.save_defaults({'memory':'8g'})

    def test_non_key_save_merges_while_preserving_private_and_unedited_fields(self):
        self.search()
        operations.save_defaults({'model_providers': {'fixture': {'hidden': 'synthetic-private', 'public': 'retained'}},
                                  'workspace_parent': str(self.root / 'projects')})
        before = self.keys.read_bytes()
        saved = operations.defaults_snapshot()
        result = operations.save_defaults({'memory': '12g'}, expected=saved['receipt'])
        self.assertEqual(result['memory'], '12g')
        self.assertEqual(result['model_providers'], saved['values']['model_providers'])
        self.assertEqual(result['workspace_parent'], str(self.root / 'projects'))
        self.assertEqual(self.keys.read_bytes(), before)
        self.assertTrue(result['options']['web_access']['providers']['brave']['has_key'])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_stale_config_or_keys_refuse_without_overwriting(self):
        self.search()
        old = operations.defaults_snapshot()
        operations.save_defaults({'memory': '12g'})
        current = self.path.read_bytes()
        with self.assertRaises(owner.DefaultsChanged):
            operations.save_defaults({'memory': '16g'}, expected=old['receipt'])
        self.assertEqual(self.path.read_bytes(), current)
        old = operations.defaults_snapshot()
        self.search('synthetic-replacement')
        current = self.path.read_bytes(), self.keys.read_bytes()
        with self.assertRaises(owner.DefaultsChanged):
            operations.save_defaults({'memory': '16g'}, expected=old['receipt'])
        self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), current)

    def test_changed_root_refuses_and_config_parent_alias_is_supported(self):
        operations.save_defaults({'memory': '12g'})
        before = operations.defaults_snapshot()
        alias = self.root / 'alias'
        alias.symlink_to(self.root / 'config', target_is_directory=True)
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(alias)):
            result = operations.save_defaults({'memory': '16g'}, expected=before['receipt'])
        self.assertEqual(result['memory'], '16g')
        current = operations.defaults_snapshot()
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'other')):
            with self.assertRaises(owner.DefaultsChanged):
                operations.save_defaults({'memory': '24g'}, expected=current['receipt'])
        self.assertFalse((self.root / 'other').exists())

    def test_private_key_symlink_is_rejected_without_reading_its_target(self):
        self.keys.parent.mkdir(parents=True)
        target = self.root / 'target'
        target.write_text('synthetic-unrelated')
        self.keys.symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'regular file'):
            operations.save_defaults({'memory': '12g'})
        self.assertTrue(self.keys.is_symlink())
        self.assertEqual(target.read_text(), 'synthetic-unrelated')
        self.assertFalse(self.path.exists())

    def test_web_only_save_keeps_latest_other_defaults_and_validates_before_write(self):
        operations.save_defaults({'memory': '12g', 'subagents': True})
        self.search()
        value = operations.load_defaults()
        self.assertEqual((value['memory'], value['subagents']), ('12g', True))
        before = self.path.read_bytes(), self.keys.read_bytes()
        with self.assertRaisesRegex(ValueError, 'control characters'):
            self.search('synthetic\ninvalid')
        self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)

    def test_pre_publication_failure_restores_exact_previous_key_bytes(self):
        self.search()
        before = self.path.read_bytes(), self.keys.read_bytes()
        publish = owner._publish
        def fail(path, raw):
            if path == self.path:
                raise OSError('synthetic settings replacement failure')
            return publish(path, raw)
        with patch.object(owner, '_publish', side_effect=fail):
            with self.assertRaisesRegex(OSError, 'settings replacement failure'):
                self.search('synthetic-replacement')
        self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)

    def test_failed_first_defaults_write_removes_only_its_new_key_file(self):
        publish = owner._publish
        def fail(path, raw):
            if path == self.path:
                raise OSError('synthetic settings replacement failure')
            return publish(path, raw)
        unrelated = self.root / 'unrelated'
        unrelated.write_text('keep')
        with patch.object(owner, '_publish', side_effect=fail):
            with self.assertRaises(OSError):
                self.search()
        self.assertFalse(self.path.exists())
        self.assertFalse(self.keys.exists())
        self.assertEqual(unrelated.read_text(), 'keep')

    def test_post_publication_failure_restores_previous_pair_before_acknowledgement(self):
        self.search()
        before = self.path.read_bytes(), self.keys.read_bytes()
        write = owner._write
        def fail_after(path, value):
            if path == self.path:
                with patch.object(owner, '_sync', side_effect=OSError('synthetic directory sync failure')):
                    return write(path, value)
            return write(path, value)
        with patch.object(owner, '_write', side_effect=fail_after):
            with self.assertRaisesRegex(OSError, 'paired files were recovered'):
                self.search('synthetic-replacement')
        saved = operations.load_defaults()
        self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)
        self.assertEqual(web_access.saved_keys(self.keys, saved['options']['web_access']), {'brave': 'synthetic-original'})
        self.assertTrue(saved['options']['web_access']['providers']['brave']['has_key'])

    def test_key_publication_failure_with_successful_restore_is_determinate(self):
        self.search()
        before = self.path.read_bytes(), self.keys.read_bytes()
        publish = owner._publish
        injected = []
        def fail_once(path, raw):
            if path == self.keys and not injected:
                injected.append(path)
                with patch.object(owner, '_sync', side_effect=OSError('synthetic key directory sync failure')):
                    return publish(path, raw)
            return publish(path, raw)
        with patch.object(owner, '_publish', side_effect=fail_once):
            with self.assertRaises(OSError) as error:
                self.search('synthetic-replacement')
        self.assertEqual(injected, [self.keys])
        self.assertNotIsInstance(error.exception, owner.DefaultsUncertain)
        self.assertEqual((self.path.read_bytes(), self.keys.read_bytes()), before)

    def test_rollback_failure_preserves_both_diagnostics_and_uncertainty(self):
        self.search()
        publish = owner._publish
        key_calls = 0
        def fail(path, raw):
            nonlocal key_calls
            if path == self.path:
                raise OSError('synthetic settings failure')
            if path == self.keys:
                key_calls += 1
                if key_calls == 2:
                    raise OSError('synthetic restore failure')
            return publish(path, raw)
        with patch.object(owner, '_publish', side_effect=fail):
            with self.assertRaises(owner.DefaultsUncertain) as error:
                self.search('synthetic-replacement')
        self.assertIn('synthetic settings failure', str(error.exception))
        self.assertIn('synthetic restore failure', str(error.exception))
        self.assertNotIn('synthetic-replacement', str(error.exception))
        self.assertTrue(owner._journal(owner._locations()).exists())
        operations.load_defaults()
        self.assertEqual(operations.default_search_keys(operations.load_defaults()['options']['web_access']), {'brave': 'synthetic-original'})

    def test_lock_is_shared_with_an_independent_native_process(self):
        setup = f'''from pathlib import Path
import sys
sys.path.insert(0, {str(Path(operations.__file__).resolve().parents[1])!r})
from ai_sandbox_factory import operation_locks, operations
operation_locks.private_runtime_dir = lambda: Path({str(self.runtime)!r})
try:
    operations.save_defaults({{'memory':'12g'}})
except operation_locks.LockBusy:
    print('busy')
else:
    raise AssertionError('another process bypassed defaults ownership')
'''
        with operation_locks.defaults(self.path.resolve()):
            result = subprocess.run([sys.executable, '-c', setup], text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.strip(), 'busy')
        self.assertFalse(self.path.exists())
        self.assertEqual(operations.save_defaults({'memory': '16g'})['memory'], '16g')

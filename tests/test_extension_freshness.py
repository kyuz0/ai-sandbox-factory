"""Only actual packaged file changes invalidate a path-scoped extension pin."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('extension_updates', ROOT / 'scripts/update_image_dependencies.py')
updates = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updates)


class ExtensionFreshness(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / 'upstream'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.test')
        (self.repo / 'tools').mkdir()
        (self.repo / 'LICENSE').write_text('Public fixture\n')
        (self.repo / 'tools/name.ts').write_text('public fixture\n')
        self.old = self.commit()
        self.file = self.root / 'ai_sandbox_factory/containers/dev/extensions.lock.json'
        self.file.parent.mkdir(parents=True)
        self.entry = {'repository': 'https://github.com/example/extension.git', 'commit': self.old,
                      'paths': ['LICENSE', 'tools']}
        cache = self.root / 'cache'
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(cache)))
        key = hashlib.sha256(self.entry['repository'].encode()).hexdigest()[:16]
        self.bare = cache / 'ai-sandbox-factory/extensions' / key
        self.bare.parent.mkdir(parents=True)
        subprocess.run(['git', 'clone', '--bare', '-q', str(self.repo), str(self.bare)], check=True)
        subprocess.run(['git', '-C', str(self.bare), 'remote', 'set-url', 'origin', self.entry['repository']], check=True)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, text=True, stderr=subprocess.PIPE).strip()

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'Fixture change', '--allow-empty')
        return self.git('rev-parse', 'HEAD')

    def run_update(self):
        latest = self.commit()
        subprocess.run(['git', '-C', str(self.bare), 'fetch', '-q', str(self.repo), latest], check=True)
        self.file.write_text(json.dumps({'version': 1, 'extensions': {'test': self.entry}}))
        before = self.file.read_bytes()
        def request(url):
            if url.endswith('/commits/main'): return {'sha': latest}
            if '/compare/' in url: return {'status': 'ahead'}
            raise AssertionError(url)
        with patch.object(updates, 'request', side_effect=request):
            result = updates.update(self.root, apply=True, components=['extensions'])['extensions']
        return result, before, latest

    def test_unrelated_commit_preserves_exact_pin_with_real_builder_output(self):
        (self.repo / 'unrelated.md').write_text('Not packaged\n')
        result, before, latest = self.run_update()
        self.assertEqual(result['status'], 'current')
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(result['checked_paths']['test'],
                         {'main': latest, 'paths': self.entry['paths'], 'content_changed': False})

    def test_consumed_content_mode_and_added_file_advance_the_pin(self):
        for change in ('content', 'mode', 'added'):
            with self.subTest(change=change):
                target = self.repo / 'tools/name.ts'
                if change == 'content': target.write_text('different\n')
                elif change == 'mode': target.chmod(0o755)
                else: (self.repo / 'tools/added.ts').write_text('new\n')
                result, _, latest = self.run_update()
                self.assertEqual(result['status'], 'updated')
                self.assertEqual(json.loads(self.file.read_text())['extensions']['test']['commit'], latest)
                self.entry['commit'] = latest

    def test_export_ignore_outside_selected_paths_changes_the_packaged_files(self):
        (self.repo / '.gitattributes').write_text('tools/name.ts export-ignore\n')
        result, _, _ = self.run_update()
        self.assertEqual(result['status'], 'updated')

    def test_export_substitution_is_compared_after_git_archive_expands_it(self):
        (self.repo / '.gitattributes').write_text('tools/name.ts export-subst\n')
        (self.repo / 'tools/name.ts').write_text('$Format:%H$\n')
        self.entry['commit'] = self.commit()
        result, _, _ = self.run_update()
        self.assertEqual(result['status'], 'updated')

    def test_whole_repository_extensions_still_follow_main(self):
        del self.entry['paths']
        with patch.object(updates, 'packaged_extension_identity') as identity:
            result, _, _ = self.run_update()
        self.assertEqual(result['status'], 'updated')
        identity.assert_not_called()

    def test_missing_selected_path_preserves_pin_and_reports_git_cause(self):
        (self.repo / 'LICENSE').unlink()
        result, before, _ = self.run_update()
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.file.read_bytes(), before)
        self.assertIn('exit 1', result['error'])
        self.assertIn('LICENSE', result['error'])
        self.assertIn('pathspec', result['error'])

    def test_nonregular_files_are_rejected_by_the_actual_unpacker(self):
        (self.repo / 'tools/link').symlink_to('name.ts')
        result, before, _ = self.run_update()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('regular files', result['error'])
        self.assertEqual(self.file.read_bytes(), before)

    def test_malformed_main_sha_fails_before_archive_or_git(self):
        self.file.write_text(json.dumps({'version': 1, 'extensions': {'test': self.entry}}))
        with patch.object(updates, 'request', return_value={'sha': '--help'}), \
                patch.object(updates, 'packaged_extension_identity') as identity:
            result = updates.update(self.root, components=['extensions'])['extensions']
        self.assertEqual(result['status'], 'failed')
        self.assertIn('full Git commit ID', result['error'])
        identity.assert_not_called()


if __name__ == '__main__':
    unittest.main()

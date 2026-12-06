"""Check atomic installation and verification of the browser editor's workspace correction."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'ai_sandbox_factory/containers/dev/patch-code-server-workspace.py'
spec = importlib.util.spec_from_file_location('factory_workspace_patch', SCRIPT)
editor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(editor)


class WorkspacePatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = self.root / editor.WORKBENCH
        self.directory.mkdir(parents=True)
        self.upstream = self.directory / 'workbench.js'
        self.entry = self.directory / 'workbench.html'
        self.original = b'\n'.join(before for before, _ in editor.CHANGES)
        self.corrected = b'\n'.join(after for _, after in editor.CHANGES)
        self.original_html = b'<script src="/workbench/workbench.js"></script>'
        self.upstream.write_bytes(self.original)
        self.upstream.chmod(0o644)
        self.entry.write_bytes(self.original_html)
        self.entry.chmod(0o640)
        corrected_digest = hashlib.sha256(self.corrected).hexdigest()
        self.sibling = self.directory / f'workbench.factory-{corrected_digest}.js'
        self.corrected_html = b'<script src="/workbench/' + self.sibling.name.encode() + b'"></script>'
        self.enterContext(patch.multiple(editor, UPSTREAM_JS=hashlib.sha256(self.original).hexdigest(),
                                         FACTORY_JS=corrected_digest,
                                         UPSTREAM_HTML=hashlib.sha256(self.original_html).hexdigest(),
                                         FACTORY_HTML=hashlib.sha256(self.corrected_html).hexdigest()))

    def test_check_install_and_reopen_preserve_original_module_and_file_modes(self):
        editor.prepare(self.root, check=True)
        self.assertEqual(self.entry.read_bytes(), self.original_html)
        self.assertFalse(self.sibling.exists())
        with self.assertRaisesRegex(ValueError, 'writable copy'):
            editor.prepare(self.root, verify_installed=True)
        self.assertEqual(self.entry.read_bytes(), self.original_html)
        self.assertFalse(self.sibling.exists())
        editor.prepare(self.root)
        self.assertEqual(self.upstream.read_bytes(), self.original)
        self.assertEqual(self.sibling.read_bytes(), self.corrected)
        self.assertEqual(self.entry.read_bytes(), self.corrected_html)
        self.assertEqual(self.sibling.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.entry.stat().st_mode & 0o777, 0o640)
        with patch.object(editor, 'publish', side_effect=AssertionError('rewrote a verified installation')):
            editor.prepare(self.root)
            editor.prepare(self.root, verify_installed=True)

    def test_upstream_fixed_build_uses_original_assets_without_factory_copy(self):
        self.upstream.write_bytes(self.corrected + b'\nnew upstream release')
        before = {p.name: p.read_bytes() for p in self.directory.iterdir()}
        with patch.object(editor, 'publish', side_effect=AssertionError('patched an upstream-fixed build')):
            editor.prepare(self.root, check=True)
            editor.prepare(self.root)
            editor.prepare(self.root, verify_installed=True)
        self.assertEqual({p.name: p.read_bytes() for p in self.directory.iterdir()}, before)

    def test_partial_upstream_fix_or_stale_html_cannot_bypass_archive_checks(self):
        for data in (editor.CHANGES[0][1], editor.CHANGES[1][1], self.corrected + editor.REBUILD):
            with self.subTest(data=data):
                self.upstream.write_bytes(data)
                with self.assertRaisesRegex(ValueError, 'SHA-256'):
                    editor.prepare(self.root)
        self.upstream.write_bytes(self.corrected + b'new release')
        self.entry.write_bytes(self.corrected_html)
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            editor.prepare(self.root, verify_installed=True)

    def test_upstream_comma_return_uses_vendor_assets_and_still_requires_the_rebuild(self):
        create = (b'async createMultiFolderWorkspace(e){return await this.workspaceConfiguration.initialize('
                  b'{id:e.id,configPath:e.configPath},this.isWorkspaceTrusted),'
                  b'this.workspaceFromConfiguration(e)}workspaceFromConfiguration(e){')
        self.upstream.write_bytes(create + b'\n' + editor.CHANGES[1][1])
        before = {p.name: p.read_bytes() for p in self.directory.iterdir()}
        with patch.object(editor, 'publish', side_effect=AssertionError('patched an upstream-fixed build')):
            editor.prepare(self.root, check=True)
            editor.prepare(self.root)
            editor.prepare(self.root, verify_installed=True)
        self.assertEqual({p.name: p.read_bytes() for p in self.directory.iterdir()}, before)
        for content in (create, create + editor.REBUILD):
            with self.subTest(content=content):
                self.upstream.write_bytes(content)
                with self.assertRaisesRegex(ValueError, 'SHA-256'):
                    editor.prepare(self.root)

    def test_interrupted_install_preserves_working_entry_point_and_retry_completes(self):
        publish = editor.publish

        def interrupt_at_entry(path, content, mode):
            if path == self.entry:
                raise OSError('read-only test filesystem')
            publish(path, content, mode)
        with patch.object(editor, 'publish', side_effect=interrupt_at_entry), self.assertRaisesRegex(OSError, 'read-only'):
            editor.prepare(self.root)
        self.assertEqual(self.entry.read_bytes(), self.original_html)
        self.assertEqual(self.upstream.read_bytes(), self.original)
        self.assertEqual(self.sibling.read_bytes(), self.corrected)
        editor.prepare(self.root)
        self.assertEqual(self.entry.read_bytes(), self.corrected_html)

    def test_corrected_entry_rechecks_its_module_and_recovers_a_missing_copy(self):
        editor.prepare(self.root)
        self.sibling.write_bytes(b'unknown module')
        editor.prepare(self.root, check=True)
        with self.assertRaisesRegex(ValueError, hashlib.sha256(b'unknown module').hexdigest()):
            editor.prepare(self.root, verify_installed=True)
        self.assertEqual(self.sibling.read_bytes(), b'unknown module')
        editor.prepare(self.root)
        self.assertEqual(self.sibling.read_bytes(), self.corrected)
        self.sibling.unlink()
        with self.assertRaisesRegex(ValueError, 'is missing'):
            editor.prepare(self.root, verify_installed=True)
        self.assertFalse(self.sibling.exists())
        editor.prepare(self.root)
        self.assertEqual(self.sibling.read_bytes(), self.corrected)
        self.assertEqual(self.entry.read_bytes(), self.corrected_html)

    def test_unknown_vendor_assets_report_path_and_actual_digest_before_any_write(self):
        self.sibling.write_bytes(b'corrupt Factory module')
        for path in (self.upstream, self.entry):
            with self.subTest(path=path):
                path.write_bytes(b'unrecognized asset')
                with patch.object(editor, 'publish', side_effect=AssertionError('unexpected write')), \
                        self.assertRaises(ValueError) as caught:
                    editor.prepare(self.root)
                self.assertIn(str(path), str(caught.exception))
                self.assertIn(hashlib.sha256(b'unrecognized asset').hexdigest(), str(caught.exception))
                self.assertIn('expected', str(caught.exception))
                self.assertEqual(self.sibling.read_bytes(), b'corrupt Factory module')
                self.upstream.write_bytes(self.original)
                self.entry.write_bytes(self.original_html)

    def test_failed_sync_leaves_original_entry_point_and_cleans_the_staged_file(self):
        with patch.object(editor.os, 'fsync', side_effect=OSError('out of disk space')), \
                self.assertRaisesRegex(OSError, 'out of disk space'):
            editor.prepare(self.root)
        self.assertEqual(set(self.directory.iterdir()), {self.upstream, self.entry})
        self.assertEqual(self.entry.read_bytes(), self.original_html)

    def test_derived_asset_symlink_cannot_redirect_installation(self):
        other = self.root / 'another-file'
        other.write_bytes(self.corrected)
        self.sibling.symlink_to(other)
        with self.assertRaisesRegex(ValueError, 'regular code-server asset'):
            editor.prepare(self.root)
        self.assertEqual(other.read_bytes(), self.corrected)
        self.assertEqual(self.entry.read_bytes(), self.original_html)

    def test_workbench_directory_cannot_redirect_writes_outside_the_installation(self):
        outside = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'workbench'
        self.directory.rename(outside)
        self.directory.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'resolves outside'):
            editor.prepare(self.root)
        self.assertEqual((outside / 'workbench.html').read_bytes(), self.original_html)
        self.assertFalse((outside / self.sibling.name).exists())

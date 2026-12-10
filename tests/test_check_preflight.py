"""The release gate checks syntax, discovers the suite and runs selected tests."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from check_button_heights import check_syntax


class RunnerOwnership(unittest.TestCase):
    def test_an_empty_shard_is_not_reported_as_successful_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'tests').mkdir()
            runner = root / 'tests/check_button_heights.py'
            shutil.copyfile(Path(__file__).with_name('check_button_heights.py'), runner)
            result = subprocess.run([sys.executable, str(runner), '--shard', '1', '1'], cwd=root,
                                    capture_output=True, text=True, timeout=120)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('selected no tests', result.stdout + result.stderr)
            self.assertIn('Check discovery or reduce the shard count', result.stdout + result.stderr)
            result = subprocess.run([sys.executable, str(runner)], cwd=root,
                                    capture_output=True, text=True, timeout=120)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('Collected no tests', result.stdout + result.stderr)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            result = subprocess.run([sys.executable, str(runner), '--preflight'], cwd=root,
                                    capture_output=True, text=True, timeout=120)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('Collected no tests', result.stderr)

    def test_focused_and_sharded_runs_use_the_owning_checkout_from_another_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve()
            root, caller, shadow = (folder / name for name in ('checkout', 'caller', 'shadow'))
            for parent in (root, shadow):
                (parent / 'ai_sandbox_factory').mkdir(parents=True)
            (root / 'tests').mkdir()
            (caller / 'tests').mkdir(parents=True)
            owner = root / 'ai_sandbox_factory/__init__.py'
            owner.write_text('origin = "owning checkout"\n')
            (shadow / 'ai_sandbox_factory/__init__.py').write_text('raise RuntimeError("stale installed package")\n')
            (shadow / 'test_intended.py').write_text('raise RuntimeError("shadow test module")\n')
            (caller / 'tests/test_decoy.py').write_text('raise RuntimeError("caller test directory")\n')
            runner = root / 'tests/check_button_heights.py'
            shutil.copyfile(Path(__file__).with_name('check_button_heights.py'), runner)
            alias = folder / 'checkout-alias'
            alias.symlink_to(root, target_is_directory=True)
            runner = alias / 'tests/check_button_heights.py'
            result_file = folder / 'result.json'
            (root / 'tests/test_intended.py').write_text(
                'import json, unittest\nfrom pathlib import Path\nimport ai_sandbox_factory\n'
                'class OwnedTarget(unittest.TestCase):\n'
                ' def test_imported_target(self):\n'
                f'  self.assertEqual(Path(ai_sandbox_factory.__file__).resolve(), Path({str(owner)!r}).resolve())\n'
                f'  Path({str(result_file)!r}).write_text(json.dumps('
                '{"test": self.id(), "module": str(Path(ai_sandbox_factory.__file__).resolve())}))\n')
            for arguments in ([], ['test_intended.OwnedTarget.test_imported_target'], ['--shard', '1', '1']):
                with self.subTest(arguments=arguments):
                    result_file.unlink(missing_ok=True)
                    result = subprocess.run([sys.executable, str(runner), *arguments], cwd=caller,
                                            env={**os.environ, 'PYTHONPATH': str(shadow)},
                                            capture_output=True, text=True, timeout=120)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result_file.read_text()), {
                        'test': 'test_intended.OwnedTarget.test_imported_target', 'module': str(owner)})
            result = subprocess.run([sys.executable, str(runner), 'discover', '-s', str(caller / 'tests')],
                                    cwd=caller, capture_output=True, text=True, timeout=120)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('caller test directory', result.stderr)
            result = subprocess.run([sys.executable, str(runner), '--shard', '2', '2'], cwd=caller,
                                    capture_output=True, text=True, timeout=120)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Group 2/2 selected no tests from 1 collected cases', result.stderr)

            # Preflight has fixed production names; give each a synthetic owner check.
            for module, class_name, method in (
                    ('test_tui_layout', 'TUILayoutTests', 'test_create_and_edit_share_category_names_and_order'),
                    ('test_cli_parity', 'Parity', 'test_owner'),
                    ('test_settings_controls', 'Controls', 'test_every_setting_is_exposed_or_has_an_explicit_dedicated_flow')):
                (root / 'tests' / (module + '.py')).write_text(
                    'from test_intended import OwnedTarget as Parent\n'
                    f'class {class_name}(Parent):\n {method} = Parent.test_imported_target\n')
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            result_file.unlink()
            # This unselected test's imports are part of full suite discovery.
            (root / 'tests/test_extra.py').write_text('import fixture_preflight_dependency\n')
            result = subprocess.run([sys.executable, str(runner), '--preflight'], cwd=caller,
                                    env={**os.environ, 'PYTHONPATH': str(shadow)},
                                    capture_output=True, text=True, timeout=120)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("No module named 'fixture_preflight_dependency'", result.stderr)
            self.assertFalse(result_file.exists(), 'The selected test ran despite broken test collection')
            (root / 'fixture_preflight_dependency.py').write_text('available = True\n')
            result = subprocess.run([sys.executable, str(runner), '--preflight'], cwd=caller,
                                    env={**os.environ, 'PYTHONPATH': str(shadow)},
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result_file.read_text())['module'], str(owner))


class PreflightSyntax(unittest.TestCase):
    def test_checks_tracked_and_new_sources_preserving_files_and_ignores(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            (root / 'tests').mkdir()
            tracked = root / 'tests/tracked.py'
            tracked.write_text('raise RuntimeError("must never execute")\n')
            subprocess.run(['git', 'add', 'tests/tracked.py'], cwd=root, check=True)
            (root / '.gitignore').write_text('tests/ignored.py\n')
            (root / 'tests/ignored.py').write_text('intentionally invalid Python\n')
            missing = root / 'tests/deleted.py'
            missing.write_text('pass\n')
            subprocess.run(['git', 'add', 'tests/deleted.py'], cwd=root, check=True)
            missing.unlink()
            bad = root / 'tests/new.py'
            bad.write_text('def broken(:\n')
            before = {path: path.read_bytes() for path in root.glob('tests/*')}
            output, errors = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                self.assertFalse(check_syntax(root))
            self.assertIn('2 files, 1 errors', output.getvalue())
            self.assertIn('tests/new.py:1:', errors.getvalue())
            self.assertIn('invalid syntax', errors.getvalue())
            self.assertEqual(before, {path: path.read_bytes() for path in root.glob('tests/*')})
            bad.write_text('answer = 42\n')
            with redirect_stdout(io.StringIO()):
                self.assertTrue(check_syntax(root))
            self.assertFalse(list(root.rglob('__pycache__')))

    def test_compile_rejects_invalid_module_statements(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            (root / 'scripts').mkdir()
            (root / 'scripts/broken.py').write_text('return 1\n')
            errors = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(errors):
                self.assertFalse(check_syntax(root))
            self.assertIn("'return' outside function", errors.getvalue())

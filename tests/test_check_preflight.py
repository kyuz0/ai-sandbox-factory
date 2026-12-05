"""The cheap release gate checks sources without importing or modifying them."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import subprocess
import tempfile
import unittest

from check_button_heights import check_syntax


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

"""Run the Python suite and fail on oversized buttons in any rendered test screen."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from textual.widgets import Button


# Exceptions require explicit user approval. Key by (screen class, button ID).
APPROVED_HEIGHTS = {}
ROOT = Path(__file__).resolve().parents[1]
# Keep this small and unconditional: producer-path filters can miss a new caller.
PREFLIGHT_TESTS = (
    'test_tui_layout.TUILayoutTests.test_create_and_edit_share_category_names_and_order',
    'test_cli_parity',
    'test_settings_controls.Controls.test_every_setting_is_exposed_or_has_an_explicit_dedicated_flow',
)


def check_syntax(root):
    """Compile maintained sources without executing them or writing bytecode."""
    files = subprocess.check_output(
        ['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=root
    ).decode().split('\0')
    errors = []
    checked = 0
    for name in sorted(set(files)):
        path = root / name
        if (Path(name).parts[:1] not in [('ai_sandbox_factory',), ('scripts',), ('tests',)]
                or path.suffix != '.py' or not path.is_file()):
            continue
        checked += 1
        try:
            compile(path.read_bytes(), str(path), 'exec')
        except (SyntaxError, ValueError) as error:
            errors.append(f'{name}:{getattr(error, "lineno", 0) or 0}: {error}')
    print(f'Python syntax: {checked} files, {len(errors)} errors', flush=True)
    for error in errors:
        print(error, file=sys.stderr)
    return not errors


def test_cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_cases(test)
        else:
            yield test


def check_discovery():
    """Import every discoverable test before any selected check runs."""
    loader = unittest.TestLoader()
    suite = loader.discover(str(ROOT / 'tests'))
    if loader.errors:
        for error in loader.errors:
            print(error, file=sys.stderr)
        return False
    count = suite.countTestCases()
    if not count:
        print('Collected no tests. Check discovery before running preflight.', file=sys.stderr)
        return False
    print(f'Python discovery: {count} tests collected', flush=True)
    return True


def run_tests():
    if sys.argv[1:] == ['--preflight']:
        suite = unittest.defaultTestLoader.loadTestsFromNames(PREFLIGHT_TESTS)
        return unittest.TextTestRunner(verbosity=2).run(suite)
    if sys.argv[1:2] != ['--shard']:
        arguments = sys.argv if sys.argv[1:] else [sys.argv[0], 'discover', '-s', str(ROOT / 'tests')]
        return unittest.main(module=None, argv=arguments, exit=False).result

    index, count = map(int, sys.argv[2:])
    if not 1 <= index <= count:
        raise ValueError('The shard number must be between 1 and the shard count.')
    cases = sorted(test_cases(unittest.defaultTestLoader.discover(str(ROOT / 'tests'))), key=lambda test: test.id())
    selected = cases[index - 1::count]
    if not selected:
        raise ValueError(f'Group {index}/{count} selected no tests from {len(cases)} collected cases. '
                         'Check discovery or reduce the shard count.')
    print(f'Group {index}/{count}: {len(selected)} of {len(cases)} tests', flush=True)
    return unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(selected))


def main():
    sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
    if sys.argv[1:] == ['--preflight'] and not (check_syntax(ROOT) and check_discovery()):
        return False
    resize = Button._size_updated
    violations = set()

    def check_size(button, size, *args, **kwargs):
        declared = button.styles.height
        height = max(size.height, declared.value if declared and declared.is_cells else 0)
        if height > 1:
            screen = type(button.screen).__name__
            if not button.id or APPROVED_HEIGHTS.get((screen, button.id)) != height:
                violations.add(f'{screen}: {button.id or button.label} requests or uses {height:g} rows')
        return resize(button, size, *args, **kwargs)

    # Textual supplies the allocated rectangle here, including borders and padding.
    with patch.object(Button, '_size_updated', check_size):
        result = run_tests()
    for violation in sorted(violations):
        print(f'Button height violation: {violation}', file=sys.stderr)
    if not result.testsRun:
        print('Collected no tests. Check discovery or the selected test names.', file=sys.stderr)
    return not violations and bool(result.testsRun) and result.wasSuccessful()


if __name__ == '__main__':
    sys.exit(0 if main() else 1)

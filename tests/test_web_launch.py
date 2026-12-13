"""The public --web-ui flag uses the existing web owner without touching sandboxes."""
from contextlib import redirect_stdout, redirect_stderr
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import manager, sandbox, host_platform


class WebLaunch(unittest.TestCase):
    def test_flag_and_existing_web_command_share_launch_and_preserve_selected_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for tail in (['--web-ui'], ['web'], ['web', '--no-browser', '--port', '8765']):
                with self.subTest(argv=tail), patch.object(sys, 'argv', ['ai-sandbox-factory', '--state-dir', str(root), *tail]), \
                        patch.object(manager, 'start', autospec=True, return_value='http://127.0.0.1:12345/#pair=synthetic') as start, \
                        patch.object(manager, 'control', autospec=True, return_value={'url': 'http://127.0.0.1:12345/#pair=desktop'}) as pair, \
                        patch.object(host_platform, 'open_url', autospec=True) as open_browser, redirect_stdout(io.StringIO()) as output:
                    sandbox.main()
                    start.assert_called_once_with(root.resolve(), 8765 if '--port' in tail else 0)
                    self.assertEqual(output.getvalue().strip(), start.return_value)
                    if '--no-browser' in tail:
                        pair.assert_not_called()
                        open_browser.assert_not_called()
                    else:
                        pair.assert_called_once_with(root.resolve(), 'pair')
                        open_browser.assert_called_once_with(pair.return_value['url'])

    def test_flag_rejects_conflicting_subcommands_before_launch(self):
        for tail in (['tui'], ['web', 'stop'], ['list']):
            with self.subTest(argv=tail), patch.object(sys, 'argv', ['ai-sandbox-factory', '--web-ui', *tail]), \
                    patch.object(manager, 'start', autospec=True) as start, redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                sandbox.main()
            self.assertEqual(result.exception.code, 2)
            start.assert_not_called()

    def test_default_and_explicit_terminal_startup_are_preserved(self):
        from ai_sandbox_factory import sandbox_tui
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for tail in ([], ['tui']):
                with self.subTest(argv=tail), patch.object(sys, 'argv', ['ai-sandbox-factory', '--state-dir', str(root), *tail]), \
                        patch.object(sandbox_tui, 'launch', autospec=True) as launch, \
                        patch.object(manager, 'start', autospec=True) as start:
                    sandbox.main()
                    launch.assert_called_once_with(root.resolve())
                    start.assert_not_called()


if __name__ == '__main__':
    unittest.main()

"""The public --web-ui flag uses the existing web owner without touching sandboxes."""
from contextlib import redirect_stdout, redirect_stderr
import io
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import cli, manager, manager_http, sandbox, host_platform


class Terminal(io.StringIO):
    def isatty(self):
        return True


class WebLaunch(unittest.TestCase):
    def running_manager(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve() / "Factory's test state"
        root.mkdir()
        manager.start(root)
        self.addCleanup(manager.stop, root)
        return root

    def test_build_change_requires_explicit_restart_and_keeps_separate_links(self):
        root = self.running_manager()
        previous = manager.control(root, 'status')
        with patch.object(manager_http, 'build_identity', return_value='updated'), \
                patch.object(sys, 'argv', ['ai-sandbox-factory', '--state-dir', str(root), '--web-ui']), \
                patch.object(host_platform, 'open_url', autospec=True) as browser:
            for answer in ('', '\n', 'no\n', 'maybe\n'):
                with self.subTest(answer=answer), patch.object(sys, 'stdin', Terminal(answer)), \
                        redirect_stdout(io.StringIO()) as output, redirect_stderr(Terminal()) as error, \
                        self.assertRaises(SystemExit):
                    cli.main()
                self.assertIn('Restart the web manager now? [y/N]', error.getvalue())
                self.assertIn('Sandboxes keep running', error.getvalue())
                self.assertEqual(output.getvalue(), '')
                self.assertEqual(manager.control(root, 'status'), previous)
                browser.assert_not_called()
            with patch.object(sys, 'stdin', Terminal('YES\n')), redirect_stderr(Terminal()), \
                    redirect_stdout(io.StringIO()) as output:
                cli.main()
            browser.assert_called_once()
            printed = output.getvalue().strip()
            desktop = browser.call_args.args[0]
            self.assertNotEqual(printed, desktop)
            self.assertEqual(printed.split('#')[0], desktop.split('#')[0])
            self.assertEqual(manager.control(root, 'status')['root'], previous['root'])

    def test_piped_yes_never_restarts_and_recovery_preserves_options(self):
        root = self.running_manager()
        before = manager.control(root, 'status')
        command = ['ai-sandbox-factory', '--state-dir', str(root)]
        flags = ['web', '--port', '8765', '--no-browser']
        with patch.object(manager_http, 'build_identity', return_value='updated'), \
                patch.object(sys, 'argv', command + flags), patch.object(sys, 'stdin', io.StringIO('yes\n')) as stream, \
                redirect_stderr(Terminal()) as error, self.assertRaises(SystemExit):
            cli.main()
        self.assertEqual(stream.tell(), 0)
        self.assertEqual(shlex.split(error.getvalue().splitlines()[-1]), command + ['web', 'stop', '&&'] + command + flags)
        self.assertEqual(manager.control(root, 'status'), before)

    def test_restart_cannot_stop_a_replacement_or_a_different_root(self):
        root = self.running_manager()
        before = manager.control(root, 'status')
        def replace():
            manager.stop(root)
            manager.start(root)
            return 'y\n'
        with patch.object(sys, 'stdin', Terminal()) as stream, redirect_stderr(Terminal()), \
                patch.object(manager_http, 'build_identity', return_value='updated'):
            with patch.object(manager, 'control', return_value={**before, 'root': 'different'}), \
                    self.assertRaisesRegex(ValueError, 'different state directory'):
                manager.open_for_cli(root, 0, no_browser=True)
            with patch.object(stream, 'readline', side_effect=replace), \
                    self.assertRaisesRegex(ValueError, 'changed while you were deciding'):
                manager.open_for_cli(root, 0, no_browser=True)
        self.assertEqual(manager.control(root, 'status')['root'], before['root'])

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

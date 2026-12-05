import asyncio
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from textual.containers import VerticalScroll
from textual.widgets import Button, Static, TextArea

from ai_sandbox_factory.repository_ui import CreateSSHDialog, SSHAccessHelp, SSHDestinationFields
from ai_sandbox_factory.sandbox_tui import Cockpit, SSHScreen, DEFAULT_SETTINGS, preset
from test_tui import FakeService


class SSHHelpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = asyncio.Runner()

    @classmethod
    def tearDownClass(cls):
        cls.runner.close()

    def _callTestMethod(self, method):
        self.runner.run(method())

    async def test_contextual_help_preserves_settings_and_closes_at_each_size(self):
        for size in ((80, 24), (120, 40), (220, 50)):
            for creating in (True, False):
                with self.subTest(size=size, creating=creating), tempfile.TemporaryDirectory() as directory, \
                        patch('ai_sandbox_factory.updates.available_update', return_value=None), \
                        patch('ai_sandbox_factory.sandbox_tui.load_defaults', return_value=copy.deepcopy(DEFAULT_SETTINGS)):
                    root = Path(directory)
                    draft = preset('base', DEFAULT_SETTINGS)
                    draft.update(name='demo', workspace=str(root / 'project'))
                    record = dict(name='demo', profile='base', engine='podman', dev='running',
                                  proxy='running', workspace=draft['workspace'], config=draft)
                    service = FakeService([record])
                    app = Cockpit(root, service)
                    async with app.run_test(size=size) as pilot:
                        await pilot.pause()
                        await app.workers.wait_for_complete()
                        form = CreateSSHDialog(draft, 'SSH & Git') if creating else SSHScreen(record)
                        await app.push_screen(form)
                        await pilot.pause()
                        destinations = form.query_one('#ssh-hosts', TextArea)
                        form.query_one('#ssh-github', Button).press()
                        await pilot.pause()
                        self.assertEqual(destinations.text, 'github.com git github.com 22')
                        form.query_one('#ssh-github', Button).press()
                        await pilot.pause()
                        self.assertEqual(destinations.text, 'github.com git github.com 22')
                        before = copy.deepcopy(draft)
                        opener = form.query_one('#ssh-access-help', Button)
                        opener.focus()
                        await pilot.press('enter')
                        await pilot.pause()
                        self.assertIsInstance(app.screen, SSHAccessHelp)
                        text = '\n'.join(str(widget.render()) for widget in app.screen.query(Static))
                        self.assertIn('You do not need to add each repository.', text)
                        self.assertIn('Adding a repository URL does not restrict an imported account key.', text)
                        self.assertIn('Choose Add GitHub', text)
                        self.assertIn('not its .pub file', text)
                        self.assertEqual('create and start the sandbox' in text, creating)
                        self.assertEqual('restart the sandbox’s processes' in text, not creating)
                        close = app.screen.query_one('#ssh-help-close', Button)
                        self.assertGreater(close.region.width, 0)
                        self.assertLessEqual(close.region.bottom, size[1])
                        self.assertLessEqual(close.region.right, size[0])
                        body = app.screen.query_one('#ssh-help-body', VerticalScroll)
                        body.scroll_end(animate=False)
                        await pilot.pause()
                        self.assertTrue(body.content_region.overlaps(app.screen.query(Static).last().region))
                        if creating:
                            close.press()
                        else:
                            await pilot.press('escape')
                        await pilot.pause()
                        self.assertIs(app.screen, form)
                        self.assertIs(form.focused, opener)
                        self.assertEqual(destinations.text, 'github.com git github.com 22')
                        self.assertEqual(draft, before)
                        self.assertFalse(service.calls)
                        destinations.load_text('github.com deploy example.test 2222')
                        with patch.object(form.query_one(SSHDestinationFields), 'notify') as notify:
                            form.query_one('#ssh-github', Button).press()
                            await pilot.pause()
                            notify.assert_called_once_with('The github.com alias already points elsewhere. '
                                                           'Edit Destinations to change it.', severity='error')
                        self.assertEqual(destinations.text, 'github.com deploy example.test 2222')
                        await app.pop_screen()

"""Repository choices, token setup and dismissal in the shipped terminal UI."""
import copy
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from textual.widgets import Button, Collapsible, Input, Select
from ai_sandbox_factory import repositories
from ai_sandbox_factory.repositories_ui import RepositoryChoice, RepositoryFields, RepositoryHelp, RepositoryToken
from ai_sandbox_factory.repository_ui import CreateSSHDialog
from ai_sandbox_factory.sandbox_tui import Cockpit, DEFAULT_SETTINGS, SSHScreen, preset
from test_tui import FakeService
from tui_geometry import check_checkbox_alignment, check_dropdown_layout, check_input_layout

SIZES = ((80, 24), (120, 40), (220, 50))


def record():
    config = preset('base', copy.deepcopy(DEFAULT_SETTINGS))
    config.update(name='example', primary_agent='pi', engine='podman', workspace='/home/example/project')
    config['repositories'] = repositories.settings([{'url': 'https://github.com/example/project'}])
    return {'name':'example', 'profile':'base', 'engine':'podman', 'dev':'running', 'proxy':'running',
            'workspace':config['workspace'], 'config':config}


class RepositoryUI(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.update = patch('ai_sandbox_factory.updates.available_update', return_value=None)
        self.update.start()
        self.addCleanup(self.update.stop)

    async def test_creation_focus_help_and_cancel_preserve_the_draft(self):
        for size in SIZES:
            with self.subTest(size=size):
                row = record()
                draft = row['config']
                before = copy.deepcopy(draft)
                app = Cockpit(self.root, FakeService([row]))
                async with app.run_test(size=size) as pilot:
                    await app.workers.wait_for_complete()
                    await app.push_screen(CreateSSHDialog(draft, 'SSH & Git'))
                    await pilot.pause()
                    self.assertEqual(app.focused.id, 'repository-add')
                    screen = app.screen
                    self.assertFalse(screen.query_one(RepositoryFields).query('Command'))
                    screen.query_one('#repository-fields-help', Button).press()
                    await pilot.pause()
                    self.assertIsInstance(app.screen, RepositoryHelp)
                    await pilot.press('escape')
                    await pilot.pause()
                    self.assertIs(app.screen, screen)
                    await pilot.press('escape')
                    self.assertEqual(draft, before)

    async def test_add_edit_cancel_and_remove_are_distinct(self):
        row = record()
        app = Cockpit(self.root, FakeService([row]))
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            await app.push_screen(CreateSSHDialog(row['config'], 'SSH & Git'))
            fields = app.screen.query_one(RepositoryFields)
            before = fields.collect()
            next(button for button in fields.query(Button) if button.name == 'edit:' + repositories.identifier(before[0])).press()
            await pilot.pause()
            self.assertIsInstance(app.screen, RepositoryChoice)
            await pilot.press('escape')
            await pilot.pause()
            self.assertEqual(fields.collect(), before)
            fields.query_one('#repository-add', Button).press()
            await pilot.pause()
            app.screen.query_one('#repository-https-url', Input).value = 'https://gitlab.com/team/second'
            app.screen.query_one('#repository-choice-save', Button).press()
            await pilot.pause()
            self.assertEqual(len(fields.collect()), 2)
            identifier = repositories.identifier(before[0])
            next(button for button in fields.query(Button) if button.name == 'remove:' + identifier).press()
            await pilot.pause()
            await pilot.press('escape')
            await pilot.pause()
            self.assertEqual(len(fields.collect()), 2)

    async def test_service_choice_modes_and_rendered_geometry(self):
        for size in SIZES:
            with self.subTest(size=size):
                app = Cockpit(self.root, FakeService([record()]))
                async with app.run_test(size=size) as pilot:
                    await app.workers.wait_for_complete()
                    await app.push_screen(RepositoryChoice())
                    await pilot.pause()
                    self.assertEqual(app.focused.id, 'repository-https-url')
                    app.screen.query_one('#repository-https-url', Input).value = 'https://github.com/example/project'
                    await pilot.pause()
                    self.assertFalse(app.screen.query_one('#repository-service-setting').display)
                    self.assertEqual(app.screen.query_one('#repository-service', Select).value, 'github')
                    app.screen.query_one('#repository-access', Select).value = 'read'
                    await pilot.pause()
                    self.assertFalse(app.screen.query_one('#repository-issues').display)
                    app.screen.query_one('#repository-https-url', Input).value = 'https://code.example.com/team/project'
                    await pilot.pause()
                    self.assertTrue(app.screen.query_one('#repository-service-setting').display)
                    check_input_layout(app.screen)
                    check_dropdown_layout(app.screen)
                    check_checkbox_alignment(app.screen)
                    for identifier in ('repository-choice-cancel', 'repository-choice-save'):
                        button = app.screen.query_one('#' + identifier, Button)
                        self.assertEqual(button.region.height, 1)
                        self.assertTrue(app.screen.region.contains_region(button.region))
                        self.assertTrue(button.parent.parent.content_region.contains_region(button.region))

    async def test_saved_screen_status_and_token_do_not_enter_settings_drafts(self):
        row = record()
        service = FakeService([row])
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            await app.push_screen(SSHScreen(row))
            await app.workers.wait_for_complete()
            await pilot.pause()
            fields = app.screen.query_one(RepositoryFields)
            self.assertEqual(fields.tokens, {})
            button = next(button for button in fields.query(Button) if button.name and button.name.startswith('token:'))
            button.press()
            await pilot.pause()
            self.assertIsInstance(app.screen, RepositoryToken)
            app.screen.query_one('#repository-token-value', Input).value = 'synthetic-ui-token'
            await pilot.press('escape')
            await pilot.pause()
            self.assertNotIn('synthetic-ui-token', str(fields.collect()))
            self.assertNotIn('synthetic-ui-token', str(row['config']))
            self.assertFalse(service.calls)

    async def test_token_engine_error_is_visible_redacted_and_can_be_retried(self):
        row = record()
        service = FakeService([row])
        attempts = []
        def save(*args, **kwargs):
            attempts.append(args)
            if len(attempts) == 1:
                raise subprocess.CalledProcessError(22,['podman','exec','fixture'],stderr='Fixture disk full; synthetic-ui-secret')
        service.repository_token = save
        app = Cockpit(self.root,service)
        async with app.run_test(size=(80,24)) as pilot:
            await app.workers.wait_for_complete()
            parent = app.screen
            await app.push_screen(RepositoryToken(row['config'],row['config']['repositories'][0]))
            app.screen.query_one('#repository-token-value',Input).value = 'synthetic-ui-secret'
            app.screen.query_one('#repository-token-save',Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            error = app.screen.query_one('#repository-token-error')
            self.assertIn('Fixture disk full',str(error.render()))
            self.assertIn('22',str(error.render()))
            self.assertNotIn('synthetic-ui-secret',str(error.render()))
            self.assertTrue(error.display)
            self.assertTrue(app.screen.query_one('VerticalScroll').content_region.contains_region(error.region))
            self.assertFalse(app.screen.query_one('#repository-token-save',Button).disabled)
            app.screen.query_one('#repository-token-save',Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertIs(app.screen,parent)
            self.assertEqual(len(attempts),2)

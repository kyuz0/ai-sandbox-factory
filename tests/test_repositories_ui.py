"""Repository choices, token setup and dismissal in the shipped terminal UI."""
import asyncio
import copy
import subprocess
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from textual.widgets import Button, Collapsible, Input, Select
from ai_sandbox_factory import repositories
from ai_sandbox_factory.repositories_ui import RepositoryChoice, RepositoryFields, RepositoryHelp, RepositoryToken, SavedRepositoryTokens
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

    async def test_overlapping_row_refreshes_and_dismissal_keep_one_current_view(self):
        row = record()
        app = Cockpit(self.root, FakeService([row]))
        async with app.run_test(size=(80,24)) as pilot:
            await app.workers.wait_for_complete()
            await app.push_screen(SSHScreen(row))
            await app.workers.wait_for_complete()
            fields = app.screen.query_one(RepositoryFields)
            fields.private_volume = True
            listing = fields.query_one('#repository-list')
            original = listing.remove_children
            entered, release = asyncio.Event(), asyncio.Event()
            calls = 0
            async def gated_remove():
                nonlocal calls
                calls += 1
                await original()
                if calls == 1:
                    entered.set()
                    await release.wait()
            with patch.object(listing, 'remove_children', gated_remove):
                first = asyncio.create_task(fields.refresh_entries())
                try:
                    await asyncio.wait_for(entered.wait(),10)
                    fields.rows = repositories.settings([{'url':'https://gitlab.com/team/latest'}])
                    await fields.refresh_entries()
                finally:
                    release.set()
                await first
            self.assertEqual(len(fields.query('.repository-entry')),1)
            self.assertEqual(len(fields.query('#repository-saved-tokens')),1)
            self.assertEqual(fields.collect()[0]['url'],'https://gitlab.com/team/latest')
            entered.clear(); release.clear(); calls = 0
            with patch.object(listing, 'remove_children', gated_remove):
                pending = asyncio.create_task(fields.refresh_entries())
                try:
                    await asyncio.wait_for(entered.wait(),10)
                    await app.pop_screen()
                    await pilot.pause()
                finally:
                    release.set()
                await pending
            self.assertNotIsInstance(app.screen, SSHScreen)

    async def test_slow_saved_token_status_cannot_overwrite_a_new_save_error(self):
        row = record()
        service = FakeService([row])
        entered, release = threading.Event(), threading.Event()
        def tokens(name):
            entered.set(); release.wait()
            raise ValueError('stale token-status failure')
        def save(*args, **kwargs):
            raise ValueError('current token-save failure')
        service.repository_tokens, service.repository_token = tokens, save
        app = Cockpit(self.root,service)
        async with app.run_test(size=(80,24)) as pilot:
            await app.workers.wait_for_complete()
            await app.push_screen(RepositoryToken(row['config'],row['config']['repositories'][0],saved=None))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait,10))
                screen = app.screen
                screen.query_one('#repository-token-value',Input).value = 'synthetic-token'
                screen.query_one('#repository-token-save',Button).press()
                async def error_visible():
                    while 'current token-save failure' not in str(screen.query_one('#repository-token-error').render()):
                        await asyncio.sleep(0)
                await asyncio.wait_for(error_visible(),10)
                self.assertIn('current token-save failure',str(screen.query_one('#repository-token-error').render()))
            finally:
                release.set()
            await app.workers.wait_for_complete()
            self.assertIn('current token-save failure',str(screen.query_one('#repository-token-error').render()))
            self.assertNotIn('stale token-status failure',str(screen.query_one('#repository-token-error').render()))

    async def test_token_save_completion_cannot_dismiss_a_replacement_screen(self):
        for failure in (False,True):
            with self.subTest(failure=failure):
                row = record(); service = FakeService([row])
                entered, release = threading.Event(), threading.Event()
                def save(*args, **kwargs):
                    entered.set(); release.wait()
                    if failure:
                        raise ValueError('late save failure')
                service.repository_token = save
                app = Cockpit(self.root,service)
                async with app.run_test(size=(80,24)) as pilot:
                    await app.workers.wait_for_complete()
                    await app.push_screen(RepositoryToken(row['config'],row['config']['repositories'][0]))
                    app.screen.query_one('#repository-token-value',Input).value = 'synthetic-token'
                    app.screen.query_one('#repository-token-save',Button).press()
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait,10))
                        await pilot.press('escape')
                        replacement = RepositoryHelp()
                        await app.push_screen(replacement)
                    finally:
                        release.set()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertIs(app.screen,replacement)

    async def test_covered_token_save_and_forget_finish_with_usable_controls(self):
        for forget in (False,True):
            with self.subTest(forget=forget):
                row = record(); service = FakeService([row])
                entered, release = threading.Event(), threading.Event()
                def save(*args, **kwargs):
                    entered.set(); release.wait()
                service.repository_token = save
                app = Cockpit(self.root,service)
                async with app.run_test(size=(80,24)) as pilot:
                    await app.workers.wait_for_complete()
                    screen = RepositoryToken(row['config'],row['config']['repositories'][0],saved=True)
                    await app.push_screen(screen)
                    screen.query_one('#repository-token-value',Input).value = 'synthetic-token'
                    worker = screen.store(forget)
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait,10))
                        cover = RepositoryHelp()
                        await app.push_screen(cover)
                    finally:
                        release.set()
                    await worker.wait()
                    self.assertIs(app.screen,cover)
                    await app.pop_screen()
                    await pilot.pause()
                    self.assertIs(app.screen,screen)
                    self.assertFalse(any(button.disabled for button in screen.query(Button)))
                    self.assertEqual(screen.query_one('#repository-token-forget',Button).display,not forget)
                    self.assertEqual(screen.query_one('#repository-token-value',Input).value,'')
                    self.assertIn('forgotten' if forget else 'saved',str(screen.query_one('#repository-token-error').render()))

    async def test_queued_dialog_handlers_cannot_change_a_replacement_screen(self):
        app = Cockpit(self.root,FakeService([record()]))
        async with app.run_test(size=(80,24)) as pilot:
            await app.workers.wait_for_complete()
            old = RepositoryChoice()
            await app.push_screen(old)
            await app.pop_screen()
            replacement = RepositoryHelp()
            await app.push_screen(replacement)
            old.sync(); old.more(); old.save(); old.action_cancel()
            self.assertIs(app.screen,replacement)

    async def test_saved_token_load_failure_can_retry_and_old_buttons_are_ignored(self):
        row = record(); service = FakeService([row]); attempts = []
        def tokens(name):
            attempts.append(name)
            if len(attempts)==1:
                raise ValueError('fixture token volume unavailable')
            return {'fixture-id':{'url':'https://github.com/example/project','saved_at':'2026-12-02'}}
        service.repository_tokens = tokens
        app = Cockpit(self.root,service)
        async with app.run_test(size=(80,24)) as pilot:
            await app.workers.wait_for_complete()
            screen = SavedRepositoryTokens(row['config'])
            await app.push_screen(screen)
            await app.workers.wait_for_complete()
            self.assertTrue(screen.query_one('#saved-repository-retry',Button).display)
            self.assertFalse(screen.query('#saved-repository-loading'))
            screen.query_one('#saved-repository-retry',Button).press()
            async def loaded():
                while 'fixture-id' not in screen.tokens:
                    await asyncio.sleep(0)
            await asyncio.wait_for(loaded(),10)
            await app.workers.wait_for_complete()
            self.assertIn('fixture-id',screen.tokens)
            old = next(button for button in screen.query(Button) if button.name=='fixture-id')
            screen.tokens = {}
            screen.pressed(Button.Pressed(old))
            self.assertIs(app.screen,screen)
            self.assertFalse(screen.query_one('#saved-repository-retry',Button).display)

    async def test_saved_token_forget_failure_preserves_the_row_and_can_retry(self):
        row = record(); service = FakeService([row]); failures = [True]
        tokens = {'fixture-id':{'url':'https://github.com/example/project','saved_at':'2026-12-02'}}
        def saved(name, *, forget=None):
            if forget is not None:
                if failures and failures.pop():
                    raise ValueError('fixture forget failed; check the engine and retry')
                tokens.pop(forget)
            return copy.deepcopy(tokens)
        service.repository_tokens = saved
        app = Cockpit(self.root,service)
        async with app.run_test(size=(80,24)) as pilot:
            await app.workers.wait_for_complete()
            screen = SavedRepositoryTokens(row['config'])
            await app.push_screen(screen)
            await app.workers.wait_for_complete()
            for attempt in (1,2):
                next(button for button in screen.query(Button) if button.name=='fixture-id').press()
                await pilot.pause()
                self.assertEqual(app.focused.id,'cancel')
                app.screen.query_one('#yes',Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertIs(app.screen,screen)
                self.assertFalse(screen.forgetting)
                self.assertFalse(any(button.disabled for button in screen.query(Button)))
                if attempt==1:
                    self.assertIn('fixture-id',screen.tokens)
                    self.assertIn('fixture forget failed',str(screen.query_one('#saved-repository-token-error').render()))
                else:
                    self.assertEqual(screen.tokens,{})
                    self.assertFalse(any(button.name for button in screen.query(Button)))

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
            next(button for button in fields.query(Button) if button.name=='edit:'+identifier).press()
            await pilot.pause()
            app.screen.query_one('#repository-access',Select).value = 'read'
            app.screen.query_one('#repository-choice-save',Button).press()
            await pilot.pause()
            self.assertEqual(fields.collect()[0]['mode'],'read')
            next(button for button in fields.query(Button) if button.name=='remove:'+identifier).press()
            await pilot.pause()
            app.screen.query_one('#yes',Button).press()
            await pilot.pause()
            self.assertEqual([choice['url'] for choice in fields.collect()],['https://gitlab.com/team/second'])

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
                    self.assertIs(app.screen.query_one('#repository-service', Select).value, Select.NULL)
                    self.assertIn('repository-https-url', check_input_layout(app.screen))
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

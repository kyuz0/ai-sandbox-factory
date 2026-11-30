import asyncio
import tempfile
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button, Input, Static

from ai_sandbox_factory import connectors
from ai_sandbox_factory.connector_dialogs import ConnectorToken
from ai_sandbox_factory.sandbox_jobs import Job
from ai_sandbox_factory.sandbox_jobs_ui import JobDetails, JobsMenu
from ai_sandbox_factory.sandbox_tui import Cockpit
from test_tui import FakeService


class SettingsWorkerLifetimes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        self.plugin = SimpleNamespace(title='Fixture connector', routes=(('Read status', 'https://example.test'),))

    async def test_cancelled_token_save_cannot_dismiss_or_update_the_screen_revealed_below_it(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                entered, release = Event(), Event()
                pruning, finish_pruning = asyncio.Event(), asyncio.Event()

                def store(plugin, token):
                    entered.set()
                    release.wait()
                    if fail:
                        raise OSError('Fixture keyring locked')

                app = Cockpit(self.root, FakeService([]))
                previous, dialog, responses = Screen(), ConnectorToken(self.plugin), []
                replace = app._replace_screen

                async def delay_pruning(screen):
                    if screen is dialog:
                        pruning.set()
                        await finish_pruning.wait()
                    return await replace(screen)

                with patch.object(connectors, 'store_token', side_effect=store), \
                     patch.object(app, '_replace_screen', delay_pruning):
                    async with app.run_test() as pilot:
                        await app.workers.wait_for_complete()
                        await app.push_screen(previous)
                        await app.push_screen(dialog, responses.append)
                        try:
                            dialog.query_one('#import-connector-token', Input).value = 'synthetic'
                            dialog.query_one('#import-connector-save', Button).press()
                            self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                            dialog.query_one('#import-connector-cancel', Button).press()
                            await asyncio.wait_for(pruning.wait(), 10)
                            self.assertIs(app.screen, previous)
                            self.assertTrue(dialog.is_attached)
                            release.set()
                            await app.workers.wait_for_complete()
                            self.assertIs(app.screen, previous)
                            self.assertEqual(str(dialog.query_one('#import-connector-error').render()), '')
                            self.assertTrue(dialog.query_one('#import-connector-save', Button).disabled)
                        finally:
                            release.set()
                            finish_pruning.set()
                        await pilot.pause()
                        self.assertEqual(responses, [None])

    async def test_saved_token_returns_once_when_its_dialog_resumes(self):
        entered, release = Event(), Event()
        def store(plugin, token):
            entered.set()
            release.wait()
        app = Cockpit(self.root, FakeService([]))
        responses = []
        with patch.object(connectors, 'store_token', side_effect=store):
            async with app.run_test() as pilot:
                dialog = ConnectorToken(self.plugin)
                await app.push_screen(dialog, responses.append)
                try:
                    dialog.query_one('#import-connector-token', Input).value = 'synthetic'
                    dialog.query_one('#import-connector-save', Button).press()
                    self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                    overlay = Screen()
                    await app.push_screen(overlay)
                finally:
                    release.set()
                await app.workers.wait_for_complete()
                self.assertIs(app.screen, overlay)
                self.assertEqual(responses, [])
                await app.pop_screen()
                await pilot.pause()
                self.assertEqual(responses, [True])
                self.assertIs(app.screen, app.screen_stack[0])

    async def test_open_token_dialog_reports_failure_and_delivers_success_on_retry(self):
        app = Cockpit(self.root, FakeService([]))
        responses = []
        with patch.object(connectors, 'store_token', side_effect=[OSError('Fixture keyring locked'), None]) as store:
            async with app.run_test() as pilot:
                dialog = ConnectorToken(self.plugin)
                await app.push_screen(dialog, responses.append)
                field = dialog.query_one('#import-connector-token', Input)
                field.value = 'synthetic'
                save = dialog.query_one('#import-connector-save', Button)
                save.press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertIn('Fixture keyring locked', str(dialog.query_one('#import-connector-error', Static).render()))
                self.assertFalse(save.disabled)
                save.press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertEqual(responses, [True])
                self.assertEqual(store.call_count, 2)


class JobViewMounts(unittest.IsolatedAsyncioTestCase):
    async def test_opening_a_job_view_just_before_exit_skips_child_setup_and_polling(self):
        with tempfile.TemporaryDirectory() as temporary, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            for view_type in (JobDetails, JobsMenu):
                with self.subTest(view=view_type.__name__):
                    app = Cockpit(Path(temporary), FakeService([]))
                    async with app.run_test():
                        await app.workers.wait_for_complete()
                        job = Job('fixture', 'Read settings', 'Reading')
                        job.result = 'Complete'
                        app.jobs.append(job)
                        if view_type is JobDetails:
                            app.show_job(job)
                        else:
                            app.action_jobs()
                        view = app.screen
                        self.assertIsInstance(view, view_type)
                        poll = self.enterContext(patch.object(view, 'set_interval', wraps=view.set_interval))
                        # Exit before Textual dispatches the queued Mount event.
                    self.assertTrue(view.is_mounted)
                    factory_refresh = view.refresh_job if view_type is JobDetails else view.refresh_jobs
                    self.assertFalse(any(factory_refresh in call.args for call in poll.call_args_list))
                    self.assertTrue(job._log.closed)

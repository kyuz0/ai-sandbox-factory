"""Completed reviewer and SSH key jobs reach their open forms."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button, Static

from ai_sandbox_factory.reviewer_ui import ReviewerFields
from ai_sandbox_factory.sandbox_tui import Cockpit
from ai_sandbox_factory.tui_widgets import Checkbox
from test_sandbox_jobs import wait_for
from test_tui import FakeService


class ReviewerJobLifetimes(unittest.IsolatedAsyncioTestCase):
    async def test_hidden_save_failure_retry_and_old_followups(self):
        service = FakeService([])
        app = Cockpit(Path(self.enterContext(TemporaryDirectory())), service)
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        stored = []

        async with app.run_test() as pilot:
            fields = ReviewerFields('example', 'current', save_on_choice=True)
            await app.screen.mount(fields)
            await pilot.pause()
            owner = fields.screen

            @asynccontextmanager
            async def hidden_save(model, error=None):
                entered, release = Event(), Event()

                def save(name, selected, log):
                    entered.set()
                    if not release.wait(30):
                        raise RuntimeError('Synthetic reviewer save was not released')
                    if error:
                        raise ValueError(error)
                    stored.append(selected)

                with patch.object(service, 'save_approval_model', save, create=True):
                    try:
                        fields.select_model(model)
                        self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                        job = app.jobs[-1]
                        await pilot.pause()
                        details = app.screen
                        self.assertIs(details.job, job)
                        details.query_one('#job-hide', Button).press()
                        await wait_for(pilot, lambda: app.screen is owner and not details.is_attached)
                        yield job
                    finally:
                        release.set()
                        await app.workers.wait_for_complete()
                        await pilot.pause()
                    self.assertIsNotNone(job.followup)

            async with hidden_save('example/first') as first:
                self.assertEqual(fields.selected, 'current')
                cover = Screen()
                await app.push_screen(cover)
            self.assertIs(app.screen, cover)
            self.assertEqual(stored, ['example/first'])
            self.assertEqual(fields.selected, 'example/first')
            self.assertFalse(fields.query_one(Checkbox).value)
            await app.pop_screen()

            error = 'Synthetic provider refused the reviewer selection: HTTP 403.'
            async with hidden_save('example/second', error) as failed:
                pass
            self.assertEqual(failed.result, 'Failed')
            self.assertEqual(fields.selected, 'example/first')
            self.assertEqual(str(fields.query_one('#review-status', Static).render()), error)

            async with hidden_save('current') as retry:
                pass
            self.assertEqual(retry.result, 'Complete')
            self.assertEqual(stored, ['example/first', 'current'])
            self.assertTrue(fields.query_one(Checkbox).value)
            for old in (first, failed):
                app.show_job(old)
                await pilot.pause()
                app.screen.query_one('#job-continue', Button).press()
                await wait_for(pilot, lambda: old.followup is None)
                self.assertIs(app.screen, owner)
                self.assertEqual(fields.selected, 'current')
                self.assertFalse(fields.query_one('#review-status').display)
            catalogue_error = 'Synthetic approval model catalogue connection closed.'
            with patch.object(service, 'approval_models', side_effect=ValueError(catalogue_error), create=True):
                await fields.load().wait()
            app.show_job(retry)
            await pilot.pause()
            app.screen.query_one('#job-continue', Button).press()
            await wait_for(pilot, lambda: retry.followup is None)
            self.assertIs(app.screen, owner)
            self.assertEqual(str(fields.query_one('#review-status', Static).render()), catalogue_error)


class PublicKeyJobLifetimes(unittest.IsolatedAsyncioTestCase):
    async def test_hidden_key_job_updates_owner_and_reopens_only_on_request(self):
        from ai_sandbox_factory.repository_ui import PublicKey
        from textual.widgets import TextArea

        service = FakeService([])
        app = Cockpit(Path(self.enterContext(TemporaryDirectory())), service)
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        public = 'ssh-ed25519 AAAA fixture'
        error = 'Synthetic SSH companion refused key generation.'
        async with app.run_test() as pilot:
            for failure in ('', error):
                with self.subTest(failure=failure):
                    entered, release = Event(), Event()
                    def generate(name, create):
                        self.assertEqual((name, create), ('example', True))
                        entered.set()
                        if not release.wait(30):
                            raise RuntimeError('Synthetic SSH generation was not released')
                        if failure:
                            raise ValueError(failure)
                        return public
                    with patch.object(service, 'ssh_key', side_effect=generate, create=True) as ssh:
                        owner = PublicKey('example', generate=True)
                        try:
                            await app.push_screen(owner)
                            self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                            await pilot.pause()
                            job = app.jobs[-1]
                            details = app.screen
                            details.query_one('#job-hide', Button).press()
                            await wait_for(pilot, lambda: app.screen is owner and not details.is_attached)
                            cover = Screen()
                            await app.push_screen(cover)
                        finally:
                            release.set()
                            await app.workers.wait_for_complete()
                            await pilot.pause()
                        self.assertIs(app.screen, cover)
                        self.assertIsNotNone(job.followup)
                        self.assertEqual(owner.public_key, '' if failure else public)
                        self.assertEqual(owner.query_one('#key-copy', Button).disabled, bool(failure))
                        if failure:
                            self.assertEqual(str(owner.query_one('#key-status', Static).render()), failure)
                        await app.pop_screen()
                        owner.query_one('#key-close', Button).press()
                        await wait_for(pilot, lambda: not owner.is_attached)
                        app.show_job(job)
                        await pilot.pause()
                        app.screen.query_one('#job-continue', Button).press()
                        await wait_for(pilot, lambda: isinstance(app.screen, PublicKey) and not app.screen.busy)
                        self.assertIsNot(app.screen, owner)
                        self.assertEqual(app.screen.query_one(TextArea).text, '' if failure else public)
                        self.assertEqual(app.screen.query_one('#key-copy', Button).disabled, bool(failure))
                        if failure:
                            self.assertEqual(job.error, failure)
                            self.assertEqual(str(app.screen.query_one('#key-status', Static).render()), failure)
                        await pilot.press('escape')
                        ssh.assert_called_once_with('example', True)

"""Curlie download results reach the settings that requested them."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button

from ai_sandbox_factory.sandbox_tui import Cockpit, Confirm, DEFAULT_SETTINGS, SettingsForm, WebsiteGroups, preset
from ai_sandbox_factory.tui_widgets import Checkbox
from test_sandbox_jobs import wait_for
from test_tui import FakeService


class CurlieJobLifetimes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.before = {'revision': 'a' * 32, 'downloaded_at': 1700000000}
        self.after = {'revision': 'b' * 32, 'downloaded_at': 1700000200}
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        self.metadata = self.enterContext(patch('ai_sandbox_factory.curlie_catalog.metadata', return_value=self.before))
        self.enterContext(patch('ai_sandbox_factory.curlie_catalog.check', return_value={'size': '180000000'}))
        self.app = Cockpit(self.root, FakeService([]))

    async def open_settings(self, pilot, *, assigned=True):
        draft = preset('base', DEFAULT_SETTINGS)
        draft.update(name='example', workspace=str(self.root))
        if assigned:
            draft['website_groups'] = {'ut1-press': {'curlie_download': self.before}}
        draft['options']['website_groups'] = ['ut1-press']
        form = SettingsForm(draft, editing=True, setting='network-settings')
        await self.app.push_screen(form)
        await pilot.pause()
        return form.query_one(WebsiteGroups)

    @asynccontextmanager
    async def hidden_download(self, pilot, groups, result):
        """Release the real job only after the test has hidden it and arranged its owner."""
        app, owner = self.app, groups.screen
        started, release = Event(), Event()

        def refresh(*, force, log):
            started.set()
            if not release.wait(30):
                raise RuntimeError('Synthetic Curlie download was not released')
            if isinstance(result, Exception):
                raise result
            return result

        with patch('ai_sandbox_factory.curlie_catalog.refresh', side_effect=refresh):
            try:
                groups.query_one('#refresh-curlie', Button).press()
                # The new screen can be current before its buttons have mounted.
                await wait_for(pilot, lambda: isinstance(app.screen, Confirm)
                               and (yes := app.screen.query_one_optional('#yes', Button)) is not None
                               and yes.is_mounted)
                app.screen.query_one('#yes', Button).press()
                self.assertTrue(await asyncio.to_thread(started.wait, 10))
                await pilot.pause()
                job = app.jobs[-1]
                self.assertIs(app.screen.job, job)
                app.screen.query_one('#job-hide', Button).press()
                await wait_for(pilot, lambda: app.screen is owner)
                yield job
            finally:
                release.set()
                await app.workers.wait_for_complete()
                await pilot.pause()

    async def test_hidden_download_updates_covered_settings_and_followups_preserve_newer_choices(self):
        app = self.app
        async with app.run_test() as pilot:
            groups = await self.open_settings(pilot)
            use_newer = groups.query_one('#use-newer-curlie', Checkbox)
            async with self.hidden_download(pilot, groups, self.after) as first:
                cover = Screen()
                await app.push_screen(cover)
            self.assertEqual(first.result, 'Complete')
            self.assertIsNotNone(first.followup)
            self.assertIs(app.screen, cover)
            self.assertEqual(groups.available_list, self.after)
            self.assertTrue(use_newer.parent.display)
            self.assertFalse(use_newer.value)
            await app.pop_screen()
            use_newer.value = True
            await pilot.pause()
            self.assertEqual(groups.curlie_revision(), self.after['revision'])

            latest = {'revision': 'c' * 32, 'downloaded_at': 1700000400}
            async with self.hidden_download(pilot, groups, latest) as second:
                pass
            self.assertEqual(groups.available_list, latest)
            self.assertFalse(use_newer.value)
            use_newer.value = True
            # Review the current job and then the older job out of order.
            for job in (second, first):
                app.show_job(job)
                await pilot.pause()
                app.screen.query_one('#job-continue', Button).press()
                await wait_for(pilot, lambda: job.followup is None)
                self.assertIs(app.screen, groups.screen)
                self.assertEqual(groups.available_list, latest)
                self.assertEqual(groups.curlie_revision(), latest['revision'])

    async def test_failed_download_keeps_selection_and_retry_may_finish_after_settings_close(self):
        app = self.app
        async with app.run_test() as pilot:
            groups = await self.open_settings(pilot)
            error = 'Synthetic Curlie service returned HTTP 503'
            async with self.hidden_download(pilot, groups, ValueError(error)) as failed:
                pass
            self.assertEqual(failed.result, 'Failed')
            self.assertEqual(failed.error, error)
            self.assertEqual(groups.available_list, self.before)
            self.assertIsNone(groups.curlie_revision())

            with patch.object(groups, 'query_one', wraps=groups.query_one) as query:
                async with self.hidden_download(pilot, groups, self.after) as retry:
                    await app.pop_screen()
                    replacement = Screen()
                    await app.push_screen(replacement)
                    self.assertFalse(groups.is_attached)
                    query.reset_mock()
                query.assert_not_called()
            self.assertEqual(retry.result, 'Complete')
            self.assertEqual(retry.value, self.after)
            self.assertEqual(groups.available_list, self.before)
            self.assertIs(app.screen, replacement)

    async def test_category_mount_and_matching_change_during_partial_removal(self):
        app = self.app
        async with app.run_test() as pilot:
            self.metadata.return_value = None
            groups = await self.open_settings(pilot, assigned=False)
            self.assertTrue(groups.needs_curlie_download())
            form = groups.screen
            checkbox = groups.query_one('#category-dev-github', Checkbox)
            update_notice = form.update_curlie_download_notice
            with patch.object(form, 'update_curlie_download_notice', wraps=update_notice) as notice:
                checkbox.value = True
                await wait_for(pilot, lambda: notice.called)
                self.assertIn('dev-github', groups.selected())
                self.metadata.assert_called()
                self.metadata.reset_mock()
                notice.reset_mock()

                pruning, release = asyncio.Event(), asyncio.Event()
                form_delivered, groups_delivered = asyncio.Event(), asyncio.Event()
                replace = app._replace_screen

                async def hold_replacement(screen):
                    if screen is form:
                        pruning.set()
                        await release.wait()
                    return await replace(screen)

                with patch.object(app, '_replace_screen', hold_replacement):
                    closing = app.pop_screen()
                    try:
                        await asyncio.wait_for(pruning.wait(), 10)
                        # The network notice reads the full category selection.
                        # One member is gone while a sibling can still send a change.
                        await groups.query_one('#category-dev-python', Checkbox).remove()
                        self.assertNotIn(form, app.screen_stack)
                        self.assertTrue(groups.is_attached)
                        self.assertTrue(checkbox.is_attached)
                        with patch.object(form, 'query_one', wraps=form.query_one) as fields:
                            form.call_later(form.on_mount)
                            form.call_later(form.network_changed)
                            form.call_later(update_notice)
                            form.call_later(form_delivered.set)
                            groups.call_later(groups.on_mount)
                            groups.post_message(Checkbox.Changed(checkbox, checkbox.value))
                            groups.call_later(groups_delivered.set)
                            await asyncio.wait_for(asyncio.gather(form_delivered.wait(), groups_delivered.wait()), 10)
                            fields.assert_not_called()
                            self.metadata.assert_not_called()
                            notice.assert_not_called()
                    finally:
                        release.set()
                        await closing

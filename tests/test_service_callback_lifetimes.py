"""A saved-data action belongs to the screen that offered it."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from textual.screen import Screen
from textual.widgets import Button, Input, Select

from ai_sandbox_factory.sandbox_tui import Confirm
from ai_sandbox_factory.service_data_ui import ExportServiceData, RestoreServiceData, SavedServiceData
from test_service_data_ui import recovery_record
from tui_geometry import StyledApp


class ServiceCallbackLifetimes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.row, self.saved = recovery_record()
        self.app = StyledApp()
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.app.state_root = Path(data.name)
        self.app.start_settings_job = Mock()

    async def press_behind_cover(self, pilot, button):
        app = self.app
        stack = list(app.screen_stack)
        button.press()
        cover = Screen()
        app.push_screen(cover)
        await pilot.pause()
        self.assertEqual(app.screen_stack, [*stack, cover], button.id)
        app.start_settings_job.assert_not_called()
        await app.pop_screen()

    async def test_queued_inventory_actions_leave_cover_in_place(self):
        app = self.app
        async with app.run_test() as pilot:
            page = SavedServiceData(self.row)
            await app.push_screen(page)
            await pilot.pause()
            for selector, expected in (('#saved-data-export', ExportServiceData),
                                       ('#saved-data-restore', RestoreServiceData),
                                       ('#saved-data-back', None)):
                button = page.query_one(selector, Button)
                await self.press_behind_cover(pilot, button)
                button.press()
                await pilot.pause()
                if expected is None:
                    self.assertNotIn(page, app.screen_stack)
                else:
                    self.assertIsInstance(app.screen, expected)
                    await app.pop_screen()
                    self.assertIs(app.screen, page)

    async def test_covered_and_repeated_export_and_restore_submit_only_once(self):
        app = self.app
        async with app.run_test() as pilot:
            previous = Screen()
            await app.push_screen(previous)
            for form, prefix in ((ExportServiceData, 'export'), (RestoreServiceData, 'restore')):
                with self.subTest(form=form.__name__):
                    page = SavedServiceData(self.row)
                    await app.push_screen(page)
                    screen = form(self.row, self.saved)
                    await app.push_screen(screen)
                    await pilot.pause()
                    go = screen.query_one(f'#service-{prefix}-go', Button)
                    back = screen.query_one(f'#service-{prefix}-back', Button)
                    await self.press_behind_cover(pilot, back)
                    await self.press_behind_cover(pilot, go)
                    go.press()
                    go.press()
                    await pilot.pause()
                    if form is RestoreServiceData:
                        self.assertIsInstance(app.screen, Confirm)
                        self.assertIs(app.screen_stack[-2], screen)
                        yes = app.screen.query_one('#yes', Button)
                        yes.press()
                        yes.press()
                        await pilot.pause()
                    self.assertIs(app.screen, previous)
                    app.start_settings_job.assert_called_once()
                    app.start_settings_job.reset_mock()

    async def test_mount_and_selection_callbacks_skip_a_popped_but_attached_screen(self):
        app = self.app
        self.saved['volumes']['logs'] = {'target': '/logs', 'volume': 'previous-logs'}
        services = self.row['config']['profile']['services']
        services['database']['volumes']['logs'] = '/logs'
        services['reporting'] = {**services['database'], 'image': 'example/reporting:1'}
        self.row['config']['profile_service_recovery'].append({**self.saved, 'id': 'older', 'image': 'example/older:1'})
        async with app.run_test() as pilot:
            cases = (
                (SavedServiceData(self.row), '#saved-data-set', self.saved['id'], '#saved-data-details', self.saved['image']),
                (ExportServiceData(self.row, self.saved), '#service-export-volume', 'logs', '#service-export-path', '-logs.tar'),
                (RestoreServiceData(self.row, self.saved), '#service-restore-target', 'reporting',
                 '#service-restore-image', 'example/reporting:1'),
            )
            for screen, select_id, choice, detail_id, expected in cases:
                with self.subTest(screen=type(screen).__name__):
                    await app.push_screen(screen)
                    await pilot.pause()
                    select = screen.query_one(select_id, Select)
                    select.value = choice
                    await pilot.pause()
                    detail = screen.query_one(detail_id)
                    content = detail.value if isinstance(detail, Input) else str(detail.render())
                    self.assertIn(expected, content)

                    # Keep the popped screen's message pump alive long enough to
                    # deliver the queued change after one of its targets is gone.
                    release, removing, delivered = asyncio.Event(), asyncio.Event(), asyncio.Event()
                    remove = screen.remove

                    async def hold_remove():
                        removing.set()
                        await release.wait()
                        await remove()

                    with patch.object(screen, 'remove', hold_remove):
                        popped = app.pop_screen()
                        try:
                            await asyncio.wait_for(removing.wait(), 10)
                            await detail.remove()
                            self.assertTrue(select.is_attached)
                            self.assertTrue(screen.is_mounted)
                            self.assertNotIn(screen, app.screen_stack)
                            with patch.object(screen, 'query_one', wraps=screen.query_one) as query:
                                screen.post_message(Select.Changed(select, select.value))
                                screen.call_later(screen.on_mount)
                                screen.call_later(delivered.set)
                                await asyncio.wait_for(delivered.wait(), 10)
                                query.assert_not_called()
                        finally:
                            release.set()
                            await popped

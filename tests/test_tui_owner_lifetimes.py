"""Real owner/control state for queued callbacks, covered actions and partial pruning."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Input

from ai_sandbox_factory.sandbox_tui import Cockpit
from ai_sandbox_factory.tui_widgets import active_ui_owner, live_event_control, live_ui_owner
from test_tui import FakeService


class OwnerScreen(Screen):
    def compose(self):
        yield Input(id='first')
        yield Input(id='second')


class TuiOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_covered_owner_accepts_results_but_not_new_actions_or_removed_controls(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(tmp), FakeService([]))
            async with app.run_test() as pilot:
                owner = OwnerScreen()
                await app.push_screen(owner)
                await pilot.pause()
                field = owner.query_one('#first', Input)
                other = owner.query_one('#second', Input)
                self.assertTrue(live_ui_owner(owner))
                self.assertTrue(active_ui_owner(owner))
                self.assertTrue(live_event_control(owner, field))
                with patch.object(owner, '_running', False):
                    self.assertTrue(field.is_running)
                    self.assertFalse(live_ui_owner(field))
                self.assertFalse(live_event_control(field, other))
                cover = OwnerScreen()
                await app.push_screen(cover)
                self.assertTrue(live_ui_owner(owner))
                self.assertFalse(active_ui_owner(owner))
                self.assertFalse(live_event_control(owner, cover.query_one(Input)))
                await app.pop_screen()
                await field.remove()
                self.assertTrue(live_ui_owner(owner))
                self.assertFalse(live_event_control(owner, field))
                self.assertTrue(live_event_control(owner, other))

    async def test_popped_owner_is_stale_before_its_attached_children_are_pruned(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(tmp), FakeService([]))
            owner = OwnerScreen()
            entered, release = asyncio.Event(), asyncio.Event()
            replace = app._replace_screen

            async def delayed_prune(screen):
                if screen is owner:
                    entered.set()
                    await release.wait()
                return await replace(screen)

            with patch.object(app, '_replace_screen', delayed_prune):
                async with app.run_test() as pilot:
                    await app.push_screen(owner)
                    await pilot.pause()
                    field = owner.query_one(Input)
                    try:
                        app.pop_screen()
                        await asyncio.wait_for(entered.wait(), 10)
                        self.assertTrue(owner.is_attached)
                        self.assertTrue(field.is_attached)
                        self.assertNotIn(owner, app.screen_stack)
                        self.assertFalse(live_ui_owner(owner))
                        self.assertFalse(live_ui_owner(field))
                        self.assertFalse(active_ui_owner(owner))
                        self.assertFalse(live_event_control(owner, field))
                    finally:
                        release.set()
                    await pilot.pause()
                    self.assertFalse(live_ui_owner(owner))
                    self.assertFalse(live_event_control(owner, field))

"""A Quit key queued while opening a screen must let native controls finish mounting."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from textual import events
from textual.screen import Screen
from textual.widget import AwaitMount
from textual.widgets import Select
from textual.widgets._select import SelectCurrent

from ai_sandbox_factory.sandbox_tui import Cockpit
from test_tui import FakeService


class QuitDuringMount(unittest.IsolatedAsyncioTestCase):
    async def test_quit_keys_during_select_mount_exit_cleanly(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        for key in ('q', 'ctrl+q'):
            with self.subTest(key=key):
                app = Cockpit(root, FakeService([]))
                select = Select([('Example model', 'example')], value='example')

                class Form(Screen):
                    def compose(self):
                        yield select

                form = Form()
                face_started, release, mount_or_quit = asyncio.Event(), asyncio.Event(), asyncio.Event()
                quit_invoked = asyncio.Event()
                mount_face = SelectCurrent.mount_composed_widgets
                await_mount = AwaitMount.__await__
                pending_mount = None
                quit_states = []
                quit_app = app.action_quit

                async def hold_label(face, children):
                    if face.parent is select:
                        face_started.set()
                        await release.wait()
                    await mount_face(face, children)

                def observe_mount(request):
                    if request is pending_mount:
                        mount_or_quit.set()
                    yield from await_mount(request)

                def observe_quit():
                    labels = [str(label.render()) for label in select.query('SelectCurrent #label')]
                    quit_states.append((form.is_mounted, labels))
                    mount_or_quit.set()
                    quit_invoked.set()
                    quit_app()

                async def press_during_mount(pilot):
                    nonlocal pending_mount
                    pending_mount = app.push_screen(form)
                    try:
                        await asyncio.wait_for(face_started.wait(), 10)
                        app.post_message(events.Key(key, key if key == 'q' else None))
                        # Release only once the app waits for the mount or dispatches Quit.
                        await asyncio.wait_for(mount_or_quit.wait(), 10)
                    finally:
                        release.set()
                    await asyncio.wait_for(quit_invoked.wait(), 10)

                with patch.object(SelectCurrent, 'mount_composed_widgets', hold_label), \
                     patch.object(AwaitMount, '__await__', observe_mount), \
                     patch.object(app, 'action_quit', observe_quit):
                    await app.run_async(headless=True, auto_pilot=press_during_mount)
                self.assertEqual(quit_states, [(True, ['Example model'])])
                self.assertEqual(app.return_code, 0)

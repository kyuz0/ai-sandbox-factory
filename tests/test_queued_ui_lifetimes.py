"""Deliver queued TUI work after dismissal or partial shutdown, and while its owner survives."""
import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Button, Input, OptionList, RichLog, Select, Static, TextArea

from ai_sandbox_factory import sandbox, settings_archive, skills_ui
from ai_sandbox_factory.document_search_ui import DocumentSearchHelp, fit_dialog_fields
from ai_sandbox_factory.models_ui import HostedProviders
from ai_sandbox_factory.sandbox_jobs import Job
from ai_sandbox_factory.sandbox_jobs_ui import JobDetails, JobsMenu
from ai_sandbox_factory.sandbox_tui import (ApplySettingsReview, Cockpit, Confirm, CreateFromSandbox, CreationRequest, ModelsScreen,
                                            NewSandbox, PackageRow, PackagesScreen, SettingsMenu)
from ai_sandbox_factory.session_transfer_ui import ContinueChat
from ai_sandbox_factory.skills_ui import SkillLibrary, SkillSelection
from ai_sandbox_factory.settings_transfer_ui import imported_draft
from test_settings_transfer_ui import fixture
from test_sandbox_jobs import records, wait_for
from test_tui import FakeService
from tui_geometry import StyledApp


class QueuedScreenUpdates(unittest.IsolatedAsyncioTestCase):
    async def accept_then_cover(self, app, pilot, requester, button):
        """Hold the original caller until the actual dialog button has closed its screen."""
        dialog = app.screen
        blocked, release, dismissed = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def preceding_event():
            blocked.set()
            await release.wait()

        pop_screen = app.pop_screen
        def observe_pop():
            popped = pop_screen()
            if dialog not in app.screen_stack:
                dismissed.set()
            return popped

        requester.call_later(preceding_event)
        cover = Screen()
        try:
            await asyncio.wait_for(blocked.wait(), 10)
            with patch.object(app, 'pop_screen', observe_pop):
                dialog.query_one(button, Button).press()
                await asyncio.wait_for(dismissed.wait(), 10)
            app.push_screen(cover)
        finally:
            release.set()
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        self.assertIs(app.screen, cover)
        self.assertIsInstance(app.screen_stack[-2], JobDetails)
        self.assertEqual([job.result for job in app.jobs], ['Complete'])

    async def test_accepted_sandbox_jobs_keep_newer_screen_and_run_once(self):
        cases = [('rebuild', '#yes', ['recreate', 'alpha', '--profile', 'base']),
                 ('delete', '#yes', ['delete', 'alpha', '--scratch-revision', 'absent']),
                 ('install-system-packages', '#system-packages-install', ['install-system-packages', 'alpha', 'jq'])]
        for action, button, expected in cases:
            with self.subTest(action=action), tempfile.TemporaryDirectory() as tmp, patch(
                    'ai_sandbox_factory.updates.available_update', return_value=None):
                service = FakeService(records())
                service.run_update = lambda args, log, update: service.calls.append(args)
                app = Cockpit(Path(tmp), service)
                async with app.run_test() as pilot:
                    await wait_for(pilot, lambda: bool(app.records))
                    app.perform(action, record=app.records[0])
                    await pilot.pause()
                    if action == 'install-system-packages':
                        app.screen.query_one(Input).value = 'jq'
                    await self.accept_then_cover(app, pilot, app, button)
                    self.assertEqual(service.calls, [expected])

    async def test_accepted_settings_review_submits_before_a_newer_screen_opens(self):
        with tempfile.TemporaryDirectory() as tmp, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            root = Path(tmp)
            items = records()
            items[0]['config'].update(name='alpha', profile=sandbox.load_profile('base'), network='unrestricted',
                                      memory='8g', local_model_ports=None)
            (root / 'alpha').mkdir()
            (root / 'alpha' / 'allowlist.txt').write_text('')
            app = Cockpit(root, FakeService(items))
            async with app.run_test() as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                app.perform('network-settings', record=app.records[0])
                await pilot.pause()
                form = app.screen
                form.query_one('#network', Select).value = 'allowlist'
                await pilot.pause()
                form.query_one('#allowlist', TextArea).load_text('example.test:443')
                form.query_one('#apply', Button).press()
                await pilot.pause()
                self.assertIsInstance(app.screen, ApplySettingsReview)
                await self.accept_then_cover(app, pilot, form, '#yes')
                self.assertEqual(len(app.service.calls), 1)
                operation, name, saved = app.service.calls[0]
                self.assertEqual((operation, name, saved['network']), ('update', 'alpha', 'allowlist'))
                self.assertEqual(saved['allowlist'], 'example.test:443')

    async def test_connector_load_error_belongs_to_its_current_screen(self):
        from threading import Event
        from ai_sandbox_factory.settings_workspace_ui import SettingsWorkspace
        from ai_sandbox_factory.tui_widgets import Feedback
        for dismissed in (True, False):
            with self.subTest(dismissed=dismissed), tempfile.TemporaryDirectory() as tmp, patch(
                    'ai_sandbox_factory.updates.available_update', return_value=None):
                app = Cockpit(Path(tmp), FakeService(records()))
                async with app.run_test() as pilot:
                    await wait_for(pilot, lambda: bool(app.records))
                    started, release, returned = Event(), Event(), Event()
                    def load(_name):
                        started.set()
                        try:
                            if not release.wait(10):
                                raise AssertionError('The test did not release the settings load')
                            raise OSError('Cannot read connector settings')
                        finally:
                            returned.set()
                    view = SettingsWorkspace('alpha', initial='connectors')
                    with patch.object(app.service, 'config', side_effect=load):
                        try:
                            app.push_screen(view)
                            self.assertTrue(await asyncio.to_thread(started.wait, 10))
                            feedback = view.query_one('#settings-message', Feedback)
                            with patch.object(feedback, 'update', wraps=feedback.update) as update:
                                if dismissed:
                                    app.pop_screen()
                                    cover = Screen()
                                    app.push_screen(cover)
                                release.set()
                                self.assertTrue(await asyncio.to_thread(returned.wait, 10))
                                await pilot.pause()
                                if dismissed:
                                    self.assertIs(app.screen, cover)
                                    update.assert_not_called()
                                else:
                                    self.assertIs(app.screen, view)
                                    update.assert_called_once_with('Cannot read connector settings')
                        finally:
                            release.set()

    async def test_dashboard_menu_returns_before_a_newer_dialog_and_starts_an_accepted_job_once(self):
        with tempfile.TemporaryDirectory() as tmp, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            items = records()
            items[0]['dev'] = 'stopped'
            app = Cockpit(Path(tmp), FakeService(items))
            async with app.run_test() as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                for action, choice, destination in [('more', 'settings', SettingsMenu), ('settings', 'models', ModelsScreen),
                                                     ('more', 'start', JobDetails), ('jobs', None, JobDetails)]:
                    with self.subTest(action=action, choice=choice):
                        app.perform(action, record=app.records[0])
                        await pilot.pause()
                        menu = app.screen
                        menu.dismiss(app.jobs[0] if action == 'jobs' else choice)
                        self.assertIsInstance(app.screen, destination)
                        newer = Confirm('Newer choice', 'Continue', confirm_by_default=False)
                        app.push_screen(newer)
                        await pilot.pause()
                        self.assertIs(app.screen, newer)
                        self.assertNotIn(menu, app.screen_stack)
                        await app.pop_screen()
                        await app.pop_screen()
                await app.workers.wait_for_complete()
                self.assertEqual(app.service.calls, [['start', 'alpha']])

    async def test_covered_menu_and_confirmation_ignore_queued_input(self):
        with tempfile.TemporaryDirectory() as tmp, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(tmp), FakeService(records()))
            async with app.run_test() as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                app.show_sandbox_actions('alpha')
                await pilot.pause()
                menu = app.screen
                choices = menu.query_one(OptionList)
                index = next(i for i, (_, action) in enumerate(menu.actions) if action == 'settings')
                menu.post_message(OptionList.OptionSelected(choices, choices.get_option_at_index(index), index))
                confirmation = Confirm('Original confirmation', 'Accept', confirm_by_default=False)
                accepted = []
                app.push_screen(confirmation, accepted.append)
                await pilot.pause()
                self.assertIs(app.screen, confirmation)
                self.assertIs(app.screen_stack[-2], menu)
                confirmation.query_one('#yes', Button).press()
                newer = Confirm('Newer choice', 'Continue', confirm_by_default=False)
                app.push_screen(newer)
                await pilot.pause()
                self.assertIs(app.screen, newer)
                self.assertEqual(accepted, [])
                await app.pop_screen()
                confirmation.query_one('#yes', Button).press()
                await pilot.pause()
                self.assertIs(app.screen, menu)
                self.assertEqual(accepted, [True])
                decision = Confirm('Keep current settings?', 'Accept', confirm_by_default=False, on_choice=accepted.append)
                await app.push_screen(decision)
                await pilot.press('escape')
                self.assertIs(app.screen, menu)
                self.assertEqual(accepted, [True, False])

    async def test_alert_selection_uses_its_current_menu_and_standalone_result_callbacks_work(self):
        with tempfile.TemporaryDirectory() as tmp, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(tmp), FakeService(records()))
            async with app.run_test() as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                row = dict(app.records[0], creation='running')
                app.perform('alerts', record=row)
                await pilot.pause()
                alerts = app.screen
                with patch.object(app, 'action_refresh_inventory') as refresh:
                    alerts.query_one('.sandbox-alert-action', Button).press()
                    cover = Confirm('Newer choice', 'Continue', confirm_by_default=False)
                    app.push_screen(cover)
                    await pilot.pause()
                    self.assertIs(app.screen, cover)
                    refresh.assert_not_called()
                    await app.pop_screen()
                    alerts.dismiss('refresh-creation')
                    refresh.assert_called_once()
                standalone = JobsMenu([])
                delivered = []
                await app.push_screen(standalone, delivered.append)
                standalone.dismiss(None)
                await pilot.pause()
                self.assertEqual(delivered, [None])

    async def test_open_with_ignores_a_covered_selection_and_keeps_an_accepted_editor_job(self):
        with tempfile.TemporaryDirectory() as tmp, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(tmp), FakeService(records()))
            async with app.run_test() as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                app.perform('launch-with', record=app.records[0])
                await pilot.pause()
                menu = app.screen
                choices = menu.query_one(OptionList)
                index = list(menu.modes).index('browser')
                menu.post_message(OptionList.OptionSelected(choices, choices.get_option_at_index(index), index))
                cover = Confirm('Newer choice', 'Continue', confirm_by_default=False)
                app.push_screen(cover)
                await pilot.pause()
                self.assertIs(app.screen, cover)
                self.assertEqual(app.jobs, [])
                await app.pop_screen()
                with patch.object(app, 'open_ready') as open_ready:
                    menu.dismiss('browser')
                    self.assertIsInstance(app.screen, JobDetails)
                    newer = Confirm('Another choice', 'Continue', confirm_by_default=False)
                    app.push_screen(newer)
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertIs(app.screen, newer)
                    open_ready.assert_called_once()
                    name, _, mode = open_ready.call_args.args
                    self.assertEqual((name, mode), ('alpha', 'browser'))

    async def test_confirmation_opened_by_a_menu_delivers_to_the_surviving_caller(self):
        with tempfile.TemporaryDirectory() as tmp, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(tmp), FakeService(records()))
            async with app.run_test() as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                app.show_sandbox_actions('alpha')
                await pilot.pause()
                actions = app.screen
                choices = actions.query_one(OptionList)
                choices.highlighted = next(i for i, (_, action) in enumerate(actions.actions) if action == 'rebuild')
                choices.focus()
                await pilot.press('enter')
                self.assertIsInstance(app.screen, Confirm)
                self.assertNotIn(actions, app.screen_stack)
                with patch.object(app, 'start_rebuild') as rebuild:
                    app.screen.query_one('#yes', Button).press()
                    await pilot.pause()
                    rebuild.assert_called_once()
                    self.assertEqual(rebuild.call_args.args[0], 'alpha')

    async def test_job_timers_update_suspended_screens_and_ignore_partial_shutdown(self):
        app = StyledApp()
        job = Job('demo', 'Copy fixture', 'Copying')
        self.addCleanup(job.close)
        details, menu = JobDetails(job), JobsMenu([job])
        close_all = app._close_all
        calls = []

        async def close():
            self.assertFalse(app.is_running)
            self.assertIn(details, app.screen_stack)
            self.assertIn(menu, app.screen_stack)
            await details.query_one(RichLog).remove()
            await menu.query_one(OptionList).remove()
            self.assertTrue(details.is_attached)
            self.assertTrue(menu.is_attached)
            job.result = 'Failed'
            # Deliver the actual bound callbacks after their targets disappear
            # but before Textual finishes closing the screens and their timers.
            details.refresh_job()
            menu.refresh_jobs()
            calls.append('delivered')
            await close_all()

        with patch.object(app, '_close_all', close):
            async with app.run_test() as pilot:
                await app.push_screen(details)
                await app.push_screen(menu)
                await pilot.pause()
                job.result = 'Complete'
                details.refresh_job()
                menu.refresh_jobs()
                self.assertEqual(str(details.query_one('#operation-status', Static).render()), 'Complete')
                self.assertIn('Complete', menu.labels[0])
        self.assertEqual(calls, ['delivered'])
        self.assertIn('Complete', menu.labels[0])

    async def test_chat_load_waits_for_its_own_screen_and_cannot_start_after_dismissal(self):
        app = StyledApp()
        app.records, app.service = [], Mock()
        app.active_job = Mock(return_value=None)
        app.start_task = Mock()
        chat = ContinueChat('source')
        # Hold exactly the initial request that the mounted screen queues for
        # its first refresh. A different screen can be on top when it arrives.
        queued = []
        async with app.run_test() as pilot:
            with patch.object(chat, 'call_after_refresh', lambda callback, *args: queued.append((callback, args))):
                await app.push_screen(chat)
                await pilot.pause()
            load, args = next(item for item in queued if item[0] == chat.load_chats)
            cover = Screen()
            await app.push_screen(cover)
            load(*args)
            self.assertIs(app.screen, cover)
            app.start_task.assert_not_called()
            await app.pop_screen()
            await wait_for(pilot, lambda: app.start_task.called)
            app.start_task.assert_called_once()
            replacement = Screen()
            await app.push_screen(replacement)
            load(*args)
            chat.restore()
            chat.finish_restore()
            self.assertIs(app.screen, replacement)
            app.start_task.assert_called_once()

    async def test_prepared_sandbox_copy_returns_only_when_its_dialog_is_active(self):
        app = StyledApp()
        record = {'name': 'source', 'dev': 'stopped', 'config': {'profile': sandbox.load_profile('base')}}
        dialog = CreateFromSandbox([record])
        delivered = []
        async with app.run_test() as pilot:
            await app.push_screen(dialog, delivered.append)
            await pilot.pause()
            request = dialog._copy_request = object()
            result = ({'name': 'copied'}, {})
            dialog._ready_copy = result
            covering_dialog = Screen()
            await app.push_screen(covering_dialog)
            dialog.finish_copy(request)
            self.assertIs(app.screen, covering_dialog)
            self.assertEqual(delivered, [])
            await app.pop_screen()
            await wait_for(pilot, lambda: bool(delivered))
            self.assertEqual(delivered, [result])
            self.assertNotIn(dialog, app.screen_stack)
            dialog.finish_copy(request)
            self.assertEqual(delivered, [result])

    async def test_late_layout_and_search_callbacks_leave_the_replacement_untouched(self):
        app = StyledApp()
        help_screen = DocumentSearchHelp()
        search = skills_ui.ImportSkills()
        async with app.run_test() as pilot:
            for owner, callback in ((help_screen, lambda: fit_dialog_fields(help_screen)),
                                    (search, search.show_search_results)):
                await app.push_screen(owner)
                await pilot.pause()
                callback()
                await app.pop_screen()
                replaced_by = Screen()
                await app.push_screen(replaced_by)
                callback()
                self.assertIs(app.screen, replaced_by)
                await app.pop_screen()

    async def test_row_refresh_drops_a_result_after_its_widget_is_removed(self):
        for widget, identifier, refresh in ((HostedProviders(), '#hosted-list', 'render_rows'),
                                           (SkillLibrary(), '#library-list', 'refresh_library'),
                                           (SkillSelection({}), '#skill-choices', 'refresh_choices')):
            with self.subTest(widget=type(widget).__name__):
                app = StyledApp()
                async with app.run_test() as pilot:
                    await app.screen.mount(widget)
                    await pilot.pause()
                    target = widget.query_one(identifier)
                    entered, release = asyncio.Event(), asyncio.Event()
                    async def hold_removal():
                        entered.set()
                        await release.wait()
                    with patch.object(target, 'remove_children', hold_removal), \
                            patch.object(target, 'mount') as mount:
                        task = asyncio.create_task(getattr(widget, refresh)())
                        await entered.wait()
                        await Widget.remove(widget)
                        await app.screen.mount(Static('Replacement', id='replacement'))
                        release.set()
                        await task
                    mount.assert_not_called()
                    self.assertEqual(str(app.screen.query_one('#replacement').render()), 'Replacement')

    async def test_older_skill_results_cannot_replace_a_newer_failure(self):
        app = StyledApp()
        screen = skills_ui.ImportSkills()
        async with app.run_test() as pilot:
            await app.push_screen(screen)
            await pilot.pause()
            target = screen.query_one('#skill-candidates')
            remove = target.remove_children
            entered, release = asyncio.Event(), asyncio.Event()
            async def pause_first_removal():
                await remove()
                if not entered.is_set():
                    entered.set()
                    await release.wait()
            with patch.object(target, 'remove_children', pause_first_removal):
                old = asyncio.create_task(screen.show_candidates([
                    dict(id='old', name='Old', description='Older discovery', folder='.'),
                ]))
                await entered.wait()
                await screen.show_failure('Fixture source was removed.')
                release.set()
                await old
            self.assertEqual(screen.rows, [])
            self.assertEqual(len(target.children), 0)
            self.assertFalse(screen.query_one('#skill-search-setting').display)
            self.assertIn('Fixture source was removed', str(screen.query_one('#skill-import-error').render()))

    async def test_superseded_package_refresh_does_not_read_or_append_stale_rows(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SANDBOX_REGISTRY_DIR=tmp, XDG_CONFIG_HOME=tmp), \
                patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(tmp) / 'state', FakeService([]))
            async with app.run_test() as pilot:
                screen = PackagesScreen(initial='profile')
                await app.push_screen(screen)
                await pilot.pause()
                listing = screen.query_one('#profile-packages')
                remove = listing.remove_children
                entered, release = asyncio.Event(), asyncio.Event()
                async def pause_first_removal():
                    await remove()
                    if not entered.is_set():
                        entered.set()
                        await release.wait()
                with patch.object(listing, 'remove_children', pause_first_removal), \
                        patch('ai_sandbox_factory.registry.choices',
                              side_effect=[{'current': 'Current profile'}, OSError('Abandoned source')]) as choices:
                    old = asyncio.create_task(screen.show_packages())
                    await entered.wait()
                    await screen.show_packages()
                    release.set()
                    await old
                    self.assertEqual([row.package_name for row in listing.query(PackageRow)], ['current'])
                    await app.pop_screen()
                    await screen.on_screen_resume()
                    await screen.show_packages()
                    choices.assert_called_once_with('profile')

    async def test_opening_skill_review_releases_source_if_the_review_is_closed_during_mount(self):
        app = StyledApp()
        app.start_task = Mock()
        origin = skills_ui.ImportSkills()
        async with app.run_test() as pilot:
            await app.push_screen(origin)
            await pilot.pause()
            origin.discover('fixture', None)
            review = app.start_task.call_args.kwargs['on_success']
            await app.pop_screen()
            replacement = Screen()
            await app.push_screen(replacement)
            push = app.push_screen
            async def open_and_close(screen):
                await push(screen)
                await app.pop_screen()
            staging = tempfile.TemporaryDirectory()
            self.addCleanup(staging.cleanup)
            result = skills_ui.SkillDiscovery(staging, [])
            with patch.object(app, 'push_screen', open_and_close):
                await review(result)
            self.assertFalse(Path(staging.name).exists())
            self.assertIsNone(result.staging)
            self.assertIs(app.screen, replacement)

    async def test_import_ownership_passes_to_creation_or_closes_on_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp, patch('ai_sandbox_factory.updates.available_update', return_value=None), \
                patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(Path(tmp) / 'registry')):
            root = Path(tmp)
            archive = fixture(root)
            for shutting_down in (False, True):
                with self.subTest(shutting_down=shutting_down):
                    imported = settings_archive.open_settings(archive)
                    self.addCleanup(imported.close)
                    draft = imported_draft(imported, archive)
                    page = NewSandbox(draft, imported=imported)
                    app = Cockpit(root / 'state', FakeService([]))
                    request = CreationRequest(draft, {}, None, False, imported)
                    close_all = app._close_all
                    async def close():
                        if shutting_down:
                            self.assertFalse(app.is_running)
                            self.assertTrue(page.is_attached)
                            page.start_creation(request)
                        await close_all()
                    with patch.object(app, '_close_all', close), patch.object(app, 'start_creation') as start, \
                            patch.object(imported, 'close', wraps=imported.close) as released:
                        async with app.run_test() as pilot:
                            await app.workers.wait_for_complete()
                            await app.push_screen(page)
                            await pilot.pause()
                            if not shutting_down:
                                page.start_creation(request)
                                # A shutdown may start before another queued callback gets a turn.
                                start.assert_called_once_with(request)
                                self.assertNotIn(page, app.screen_stack)
                        if shutting_down:
                            start.assert_not_called()
                            released.assert_called_once_with()
                        else:
                            released.assert_not_called()

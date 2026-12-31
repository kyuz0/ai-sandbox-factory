import asyncio
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button, Input, Select, Static

from ai_sandbox_factory import creation
from ai_sandbox_factory.connector_dialogs import ConnectorSettings
from ai_sandbox_factory.connector_fields import ConnectorFields
from ai_sandbox_factory.credentials_ui import LocalKeysDialog
from ai_sandbox_factory.sandbox_tui import (
    AppliedProfile, Cockpit, CopyWebAccess, CreateFromSandbox, DEFAULT_SETTINGS, ModelsScreen, NewSandbox,
    PackagesScreen, SettingsForm, WebAccessForm, WebsiteGroups, preset,
)
from ai_sandbox_factory.tui_widgets import Checkbox
from test_profile_edit_ui import record as profile_record
from test_tui import FakeService


class SandboxSettingsLifetimes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))

    async def test_web_copy_waits_for_its_own_dialog_or_discards_cancelled_keys(self):
        source = {'name': 'source', 'dev': 'running', 'config': {'options': {'web_access': {
            'enabled': True, 'providers': {'brave': {'has_key': True}},
        }}}}
        for action in ('resume', 'cancel', 'retry'):
            with self.subTest(action=action):
                service = FakeService([])
                started, release = Event(), Event()
                attempts = []
                def keys(name):
                    attempts.append(name)
                    started.set()
                    release.wait()
                    if action == 'retry' and len(attempts) == 1:
                        raise OSError('Synthetic key store is locked')
                    return {'brave': {'key': 'synthetic'}}
                service.search_keys = keys
                app = Cockpit(self.root, service)
                chosen = []
                async with app.run_test() as pilot:
                    dialog = CopyWebAccess([source])
                    await app.push_screen(dialog, chosen.append)
                    await pilot.pause()
                    dialog.query_one('#copy-web-keys', Checkbox).value = True
                    submit = dialog.query_one('#copy-web-apply', Button)
                    submit.press()
                    try:
                        self.assertTrue(await asyncio.to_thread(started.wait, 10))
                        self.assertTrue(dialog.query_one('#copy-web-source', Select).disabled)
                        if action == 'cancel':
                            dialog.query_one('#copy-web-cancel', Button).press()
                            await pilot.pause()
                        if action == 'resume':
                            dialog.query_one('#copy-web-cancel', Button).press()
                        cover = Screen()
                        await app.push_screen(cover)
                    finally:
                        release.set()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertIs(app.screen, cover)
                    self.assertEqual(chosen, [None] if action == 'cancel' else [])
                    await app.pop_screen()
                    await pilot.pause()
                    if action == 'retry':
                        self.assertIs(app.screen, dialog)
                        self.assertIn('Synthetic key store is locked', str(dialog.query_one('#copy-web-error').render()))
                        self.assertFalse(submit.disabled)
                        submit.press()
                        await pilot.pause()
                        await app.workers.wait_for_complete()
                        await pilot.pause()
                    if action != 'cancel':
                        self.assertEqual(len(chosen), 1)
                        self.assertEqual(chosen[0][1]['brave'], 'synthetic')

    async def test_local_key_lookup_only_opens_or_reports_to_its_active_models_screen(self):
        for fail in (False, True):
            service = FakeService([])
            started, release = Event(), Event()
            def keys(name, local=False):
                started.set()
                release.wait()
                if fail:
                    raise OSError('Synthetic local key lookup failed')
                return {}
            service.provider_key_status = keys
            app = Cockpit(self.root, service)
            async with app.run_test() as pilot:
                origin = ModelsScreen({'name': 'example', 'config': {'model_providers': [], 'local_model_ports': '8000'}})
                await app.push_screen(origin)
                with patch.object(origin, 'notify') as notify:
                    try:
                        origin.query_one('#local-server-keys', Button).press()
                        self.assertTrue(await asyncio.to_thread(started.wait, 10))
                        cover = Screen()
                        await app.push_screen(cover)
                    finally:
                        release.set()
                    await app.workers.wait_for_complete()
                    self.assertIs(app.screen, cover)
                    notify.assert_not_called()
                    await app.pop_screen()
                    origin.query_one('#local-server-keys', Button).press()
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    if fail:
                        notify.assert_called_once_with('Synthetic local key lookup failed', severity='error')
                    else:
                        self.assertIsInstance(app.screen, LocalKeysDialog)

    async def test_new_mode_owns_web_provider_rows_while_key_status_refreshes(self):
        service = FakeService([])
        entered, release = Event(), Event()
        def search_status(name):
            entered.set()
            release.wait()
            return {'brave': True}
        service.search_status = search_status
        app = Cockpit(self.root, service)
        class Editing(Screen):
            editing = True
            draft = {'name': 'example'}
            def compose(self):
                yield WebAccessForm({'enabled': True, 'providers': {'brave': {'has_key': True}}})
        async with app.run_test() as pilot:
            form = Editing()
            await app.push_screen(form)
            await pilot.pause()
            self.assertTrue(await asyncio.to_thread(entered.wait, 10))
            listing = form.query_one('#web-provider-list')
            remove = listing.remove_children
            old_cleared, finish_old = asyncio.Event(), asyncio.Event()
            async def clear():
                await remove()
                if not old_cleared.is_set():
                    old_cleared.set()
                    await finish_old.wait()
            with patch.object(listing, 'remove_children', clear):
                try:
                    release.set()
                    await asyncio.wait_for(old_cleared.wait(), 10)
                    form.query_one('#web-mode', Select).value = 'brave'
                    await pilot.pause()
                    self.assertEqual(len(list(listing.query('#web-edit-brave'))), 1)
                finally:
                    release.set()
                    finish_old.set()
                await app.workers.wait_for_complete()
                self.assertEqual(len(list(listing.query('#web-edit-brave'))), 1)
                self.assertIn('Brave', str(form.query_one('#web-active', Static).render()))

    async def test_creation_result_waits_for_review_and_remains_actionable_on_failure(self):
        for fail in (False, True):
            service = FakeService([])
            started, release = Event(), Event()
            def check(draft, approved):
                started.set()
                release.wait()
                if fail:
                    raise ValueError('Synthetic engine refused the name')
                return creation.ResourceConflicts('podman', None, (), ())
            service.check_creation = check
            app = Cockpit(self.root, service)
            accepted = []
            async with app.run_test() as pilot:
                draft = preset('base', DEFAULT_SETTINGS)
                draft.update(name='example', workspace=str(self.root))
                form = SettingsForm(draft, on_create=accepted.append)
                await app.push_screen(form)
                try:
                    form.begin_creation_check(draft, {})
                    self.assertTrue(await asyncio.to_thread(started.wait, 10))
                    # The pilot now watches the cover. Wait for the queued Back
                    # to reach the original form before allowing it to resume.
                    handled = asyncio.Event()
                    back = form.action_back
                    def observe_back():
                        back()
                        handled.set()
                    with patch.object(form, 'action_back', observe_back):
                        form.query_one('#back', Button).press()
                        cover = Screen()
                        await app.push_screen(cover)
                        await asyncio.wait_for(handled.wait(), 10)
                    self.assertIn(form, app.screen_stack)
                    await pilot.pause()
                finally:
                    release.set()
                await app.workers.wait_for_complete()
                self.assertIs(app.screen, cover)
                self.assertFalse(accepted)
                await app.pop_screen()
                await pilot.pause()
                if fail:
                    self.assertIs(app.screen, form)
                    self.assertFalse(form.query_one('#apply', Button).disabled)
                    self.assertIn('Synthetic engine refused the name', str(form.query_one('#form-error').render()))
                else:
                    self.assertEqual(len(accepted), 1)
                    self.assertEqual(accepted[0].draft['name'], 'example')

    async def test_queued_back_keeps_a_cover_and_only_closes_the_active_form(self):
        row = profile_record()
        service = FakeService([])
        service.config = lambda name: row['config']
        app = Cockpit(self.root, service)
        completed = []
        async with app.run_test() as pilot:
            forms = (
                (CreateFromSandbox([row]), '#copy-cancel'),
                (NewSandbox(), '#cancel'),
                (ModelsScreen(row, finished=lambda: completed.append('models')), '#models-back'),
                (AppliedProfile(row, self.root), '#profile-information-back'),
                (PackagesScreen(initial='profile'), '#packages-back'),
                (ConnectorSettings(row['name'], row['config']), '#connector-settings-back'),
            )
            for form, selector in forms:
                with self.subTest(form=type(form).__name__):
                    await app.push_screen(form)
                    await pilot.pause()
                    button = form.query_one(selector, Button)
                    before = completed.copy()
                    button.press()
                    cover = Screen()
                    app.push_screen(cover)
                    await pilot.pause()
                    self.assertIs(app.screen, cover)
                    self.assertEqual(completed, before)
                    await app.pop_screen()
                    button.press()
                    await pilot.pause()
                    self.assertNotIn(form, app.screen_stack)
            self.assertEqual(completed, ['models'])

    async def test_popping_connector_settings_while_its_fields_recompose_preserves_the_next_screen(self):
        service = FakeService([])
        config = {}
        service.config = lambda name: config.copy()
        app = Cockpit(self.root, service)
        async with app.run_test() as pilot:
            previous = Screen()
            await app.push_screen(previous)
            page = ConnectorSettings('example', config.copy())
            await app.push_screen(page)
            await pilot.pause()
            fields = page.query_one(ConnectorFields)
            mount = fields.mount_all
            removed, pruning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
            prune = app._prune
            def track_prune(*nodes, **kwargs):
                result = prune(*nodes, **kwargs)
                if page in nodes:
                    pruning.set()
                return result
            async def hold(widgets):
                removed.set()
                await release.wait()
                await mount(widgets)
            with patch.object(fields, 'mount_all', hold), patch.object(app, '_prune', track_prune):
                await app.push_screen(Screen())
                config['memory'] = '12g'
                app.pop_screen()
                try:
                    await asyncio.wait_for(removed.wait(), 10)
                    closing = app.pop_screen()
                    await asyncio.wait_for(pruning.wait(), 10)
                finally:
                    release.set()
                await closing
                self.assertIs(app.screen, previous)

    async def test_older_profile_recompose_preserves_newer_refresh_failure(self):
        row = profile_record()
        service = FakeService([])
        updated = {**row['config'], 'memory': '12g'}
        replies = [updated, ValueError('Synthetic profile read failed')]
        def config(name):
            result = replies.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        service.config = config
        app = Cockpit(self.root, service)
        async with app.run_test() as pilot:
            page = AppliedProfile(row, self.root)
            await app.push_screen(page)
            await pilot.pause()
            old_ready, release = asyncio.Event(), asyncio.Event()
            recompose = page.recompose
            async def pause_recompose():
                await recompose()
                old_ready.set()
                await release.wait()
            with patch.object(page, 'recompose', pause_recompose):
                page.return_focus = 'profile-information-back'
                first = page.refresh_saved_config()
                try:
                    await asyncio.wait_for(old_ready.wait(), 10)
                    await page.refresh_saved_config().wait()
                    message = str(page.query_one('#profile-information-error').render())
                    self.assertIn('Synthetic profile read failed', message)
                finally:
                    release.set()
                await first.wait()
                self.assertEqual(str(page.query_one('#profile-information-error').render()), message)

    async def test_removed_category_actions_do_not_start_a_download(self):
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test() as pilot:
            draft = preset('base', DEFAULT_SETTINGS)
            draft.update(name='example', workspace=str(self.root))
            form = SettingsForm(draft, editing=True, setting='network-settings')
            await app.push_screen(form)
            await pilot.pause()
            groups = form.query_one(WebsiteGroups)
            button = groups.query_one('#refresh-curlie', Button)
            await app.pop_screen()
            await pilot.pause()
            underlying = app.screen
            stack = tuple(app.screen_stack)
            with patch.object(app, 'start_task') as start:
                groups.check_curlie(Button.Pressed(button))
                groups.confirm_curlie_download()
                groups.download_curlie()
            start.assert_not_called()
            self.assertIs(app.screen, underlying)
            self.assertEqual(tuple(app.screen_stack), stack)

    async def test_document_search_actions_and_results_keep_their_own_settings_form(self):
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test() as pilot:
            draft = preset('base', DEFAULT_SETTINGS)
            draft.update(name='example', workspace=str(self.root))
            form = SettingsForm(draft, editing=True, setting='document-search')
            await app.push_screen(form)
            await pilot.pause()
            configure = form.query_one('#configure-document-search', Button)
            help_button = form.query_one('#document-search-help', Button)
            form.configure_document_search(Button.Pressed(configure))
            await pilot.pause()
            dialog = app.screen
            dialog.query_one('#knowledge-embedding', Select).value = 'endpoint'
            dialog.query_one('#embedding-provider', Select).value = '@custom'
            await pilot.pause()
            dialog.query_one('#embedding-url', Input).value = 'https://models.example.test/v1'
            dialog.query_one('#embedding-model', Input).value = 'embedding-first'
            await pilot.pause()
            self.assertFalse(dialog.query_one('#save-document-search', Button).disabled)
            dialog.save()
            cover = Screen()
            await app.push_screen(cover)
            await pilot.pause()
            self.assertIs(app.screen, cover)
            self.assertEqual(form.document_search['knowledge_embedding_model'], 'embedding-first')
            self.assertIn('embedding-first', str(form.query_one('#document-search-effect').render()))
            accepted = dict(form.document_search)
            form.configure_document_search(Button.Pressed(configure))
            form.document_search_help(Button.Pressed(help_button))
            self.assertIs(app.screen, cover)
            await app.pop_screen()
            await app.pop_screen()
            await pilot.pause()
            form.document_search_saved({**accepted, 'knowledge_embedding_model': 'embedding-later'})
            self.assertEqual(form.document_search, accepted)

    async def test_curlie_check_does_not_notify_an_unrelated_screen(self):
        started, release = Event(), Event()
        def check():
            started.set()
            release.wait()
            return None
        app = Cockpit(self.root, FakeService([]))
        with patch('ai_sandbox_factory.curlie_catalog.metadata', return_value={'revision': 'a' * 32, 'downloaded_at': 1}), \
             patch('ai_sandbox_factory.curlie_catalog.check', side_effect=check):
            async with app.run_test() as pilot:
                draft = preset('base', DEFAULT_SETTINGS)
                draft.update(name='example', workspace=str(self.root))
                draft['options']['website_groups'] = ['ut1-press']
                form = SettingsForm(draft, editing=True, setting='network-settings')
                await app.push_screen(form)
                groups = form.query_one(WebsiteGroups)
                with patch.object(groups, 'notify') as notify:
                    try:
                        groups.query_one('#refresh-curlie', Button).press()
                        self.assertTrue(await asyncio.to_thread(started.wait, 10))
                        cover = Screen()
                        await app.push_screen(cover)
                    finally:
                        release.set()
                    await app.workers.wait_for_complete()
                    self.assertIs(app.screen, cover)
                    self.assertFalse(groups.query_one('#refresh-curlie', Button).disabled)
                    notify.assert_not_called()
                    await app.pop_screen()
                    groups.query_one('#refresh-curlie', Button).press()
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    notify.assert_called_once_with('You have the latest Curlie list.')

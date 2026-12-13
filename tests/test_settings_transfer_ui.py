"""Imported settings use the ordinary review and own staged packages until completion."""
import asyncio
import copy
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button, Checkbox, Collapsible, Input, Select, Static
from ai_sandbox_factory import cli_recipes, creation, operations, sandbox, settings_archive, settings_transfer, web_access
from ai_sandbox_factory.aws_ui import AWSAccessDialog
from ai_sandbox_factory import connectors
from ai_sandbox_factory.connector_dialogs import ConnectorToken, ExternalConnectorDialog
from ai_sandbox_factory.document_search_ui import DocumentSearchDialog
from ai_sandbox_factory.folders_ui import FolderEditor, FolderFields
from ai_sandbox_factory.sandbox_tui import Cockpit, CreationRequest, NewSandbox, SettingsForm, WebAccessForm
from ai_sandbox_factory.settings_transfer_ui import SettingsTransfer, imported_draft
import test_settings_transfer as transfer_fixture
from test_tui import FakeService
from test_cli_lifecycle import CliCase


def fixture(root, *, legacy_search=False, web_enabled=False, native_supported=False):
    # Reuse the maintained synthetic export fixture, never the host's configuration.
    source = transfer_fixture.SettingsTransferTests()
    source.setUp()
    try:
        if native_supported:
            profile = Path(source.config['profile']['path'])
            manifest = json.loads((profile / 'profile.json').read_text())
            manifest['agents'] = ['pi', 'codex']
            (profile / 'profile.json').write_text(json.dumps(manifest))
            source.config['profile'] = sandbox.load_profile(str(profile))
        source.config['working_directory'] = ''
        source.config['options']['web_access']['enabled'] = web_enabled
        if legacy_search:
            source.config['options']['knowledge_embedding'] = 'local'
        source.save()
        path = root / 'settings.zip'
        settings_transfer.export(source.state, path)
        return path
    finally:
        source.doCleanups()


class SettingsTransferUI(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = fixture(self.root)
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        self.enterContext(patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.root / 'library')))

    async def continue_to_review(self, app, page):
        # Continue queues a screen replacement. Wait for that specific screen's
        # real mount and first refresh, independently of the outgoing page.
        pushed = asyncio.get_running_loop().create_future()
        push = app.push_screen

        def observe(screen, *args, **kwargs):
            mounting = push(screen, *args, **kwargs)
            if isinstance(screen, SettingsForm) and not pushed.done():
                pushed.set_result((screen, mounting))
            return mounting

        with patch.object(app, 'push_screen', side_effect=observe):
            page.query_one('#continue', Button).press()
            review, mounting = await asyncio.wait_for(pushed, timeout=30)
        await mounting
        ready = asyncio.Event()
        review.call_after_refresh(ready.set)
        await asyncio.wait_for(ready.wait(), timeout=30)
        self.assertIs(app.screen, review)
        self.assertTrue(review.is_mounted)
        return review

    async def test_dialog_error_help_and_focus_at_supported_sizes(self):
        for size in ((80, 24), (120, 40), (220, 50)):
            app = Cockpit(self.root / 'state', FakeService([]))
            async with app.run_test(size=size) as pilot:
                await app.workers.wait_for_complete()
                page = SettingsTransfer(path=str(self.root / 'missing.zip'))
                await app.push_screen(page)
                await pilot.pause()
                self.assertEqual(app.focused.id, 'settings-transfer-path')
                self.assertNotIn('credentials you placed', ' '.join(str(x.render()) for x in page.query(Static)))
                await pilot.press('enter')
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertIn('missing.zip', str(page.query_one('#settings-transfer-error').render()))
                for selector in ('#settings-transfer-go', '#settings-transfer-cancel'):
                    widget = page.query_one(selector)
                    self.assertEqual(widget.region.height, 1)
                    self.assertLessEqual(widget.region.bottom, size[1])
                page.query_one('#settings-transfer-help', Button).press()
                await pilot.pause()
                await pilot.press('escape')
                self.assertEqual(page.query_one('#settings-transfer-path', Input).value, str(self.root / 'missing.zip'))
                await pilot.press('escape')

    async def test_import_does_not_consult_default_search_keys(self):
        self.path.unlink()
        self.path = fixture(self.root, web_enabled=True)
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'config')))
        web_access.save_keys(operations.search_keys_path(),
                             {'enabled': True, 'providers': {'brave': {}}},
                             {'brave': 'synthetic-workstation-default'})
        opened = settings_archive.open_settings(self.path)
        self.addCleanup(opened.close)
        draft = imported_draft(opened, self.path)
        draft.update(extra_folders=[], aws_access={})
        service = FakeService([])
        created = []
        service.create = lambda value, keys, log, cancellation: created.append((value, keys))
        app = Cockpit(self.root / 'state', service)
        with patch.object(web_access, 'saved_keys', wraps=web_access.saved_keys) as defaults:
            async with app.run_test(size=(120, 40)) as pilot:
                await app.workers.wait_for_complete()
                page = NewSandbox(draft, imported=opened)
                await app.push_screen(page)
                page.query_one('#workspace', Input).value = str(self.root)
                page.query_one('#name', Input).value = 'isolated-search'
                review = await self.continue_to_review(app, page)
                self.assertTrue(review.query_one(WebAccessForm).is_mounted)
                self.assertEqual(review.query_one('#web-mode', Select).value, 'auto')
                web = review.query_one(WebAccessForm)
                self.assertEqual(web.keys, {})
                self.assertFalse(web.providers['brave']['has_key'])
                defaults.assert_not_called()
                with self.assertRaisesRegex(ValueError, 'Configure a search provider'):
                    review.collect()
                self.assertFalse(created)
                web.query_one('#web-enabled', Checkbox).value = False
                await pilot.pause()
                value, keys = review.collect()
                self.assertEqual(keys, {})
                recipe = cli_recipes.creation(value, app.state_root, web_keys=keys)
                self.assertNotIn('synthetic-workstation-default', recipe.render())
                self.assertNotIn('web_keys', '\n'.join(step.stdin or '' for step in recipe.steps))
                review.begin_creation_check(value, keys)
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertEqual(len(created), 1)
                self.assertEqual(created[0][1], {})

    async def test_legacy_search_import_switches_to_native_and_replays_recipe(self):
        self.path.unlink()
        self.path = fixture(self.root, legacy_search=True, native_supported=True)
        opened = settings_archive.open_settings(self.path)
        self.addCleanup(opened.close)
        draft = imported_draft(opened, self.path)
        draft.update(extra_folders=[], aws_access={})
        service = FakeService([])
        created = []
        service.create = lambda value, keys, log, cancellation: created.append((value, keys))
        app = Cockpit(self.root / 'state', service)
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            page = NewSandbox(draft, imported=opened)
            await app.push_screen(page)
            page.query_one('#primary-agent', Select).value = 'codex'
            await pilot.pause()
            page.query_one('#workspace', Input).value = str(self.root)
            page.query_one('#name', Input).value = 'native-import'
            review = await self.continue_to_review(app, page)
            self.assertTrue(review.native)
            review.query_one('#open-editor', Checkbox).value = False
            value, keys = review.collect()
            self.assertEqual(value['options']['knowledge_embedding'], 'off')
            review.query_one('#settings-cli', Button).press()
            await pilot.pause()
            recipe = app.screen.recipe
            self.assertIn('--from-settings', recipe.render())
            await pilot.press('escape')
            review.begin_creation_check(value, keys)
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(len(created), 1)
            self.assertEqual(created[0][0]['primary_agent'], 'codex')
            self.assertEqual(created[0][0]['options']['knowledge_embedding'], 'off')
        case = CliCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        replayed = []
        with patch.object(sandbox, 'choose_engine', side_effect=lambda engine, **kwargs: engine), \
                patch.object(operations.Service, 'check_creation',
                             return_value=creation.ResourceConflicts('podman', None, (), ())), \
                patch.object(operations.Service, 'create', autospec=True,
                             side_effect=lambda service, value, keys, log, **kwargs: replayed.append((value, keys))):
            for step in recipe.steps:
                self.assertTrue(step.factory)
                code, _, error = case.cli(*step.argv, stdin=step.stdin or '')
                self.assertEqual(code, 0, error)
        self.assertEqual(len(replayed), 1)
        self.assertEqual(replayed[0][0]['primary_agent'], 'codex')
        self.assertEqual(replayed[0][0]['options']['knowledge_embedding'], 'off')

    async def test_added_folder_reserves_unbound_imported_names(self):
        reports, workspace = self.root / 'reports', self.root / 'project'
        reports.mkdir()
        workspace.mkdir()
        rows = [{'name': 'reports', 'source': '', 'read_only': True}]
        values = []
        app = Cockpit(self.root / 'state', FakeService([]))
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            dialog = FolderEditor(None, rows, str(workspace), app.state_root)
            await app.push_screen(dialog, values.append)
            dialog.query_one('#folder-source', Input).value = str(reports)
            await pilot.pause()
            self.assertEqual(dialog.query_one('#folder-name', Input).value, '')
            self.assertIn('/mnt/reports-2', str(dialog.query_one('#folder-preview').render()))
            dialog.query_one('#folder-save', Button).press()
            await pilot.pause()
            self.assertEqual(values[0]['name'], 'reports-2')
            self.assertEqual(rows[0]['name'], 'reports')

    async def test_imported_offline_search_requires_an_explicit_replacement(self):
        self.path.unlink()
        self.path = fixture(self.root, legacy_search=True)
        opened = settings_archive.open_settings(self.path)
        self.addCleanup(opened.close)
        draft = imported_draft(opened, self.path)
        draft.update(extra_folders=[], aws_access={})
        app = Cockpit(self.root / 'state', FakeService([]))
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            page = NewSandbox(draft, imported=opened)
            await app.push_screen(page)
            page.query_one('#workspace', Input).value = str(self.root)
            page.query_one('#name', Input).value = 'search-import'
            page.query_one('#continue', Button).press()
            await pilot.pause()
            review = app.screen
            self.assertIsInstance(review, SettingsForm)
            self.assertEqual(review.document_search['knowledge_embedding'], 'local')
            review.query_one('#configure-document-search', Button).press()
            await pilot.pause()
            dialog = app.screen
            self.assertIsInstance(dialog, DocumentSearchDialog)
            self.assertIs(dialog.query_one('#knowledge-embedding', Select).value, Select.NULL)
            self.assertTrue(dialog.query_one('#save-document-search', Button).disabled)
            self.assertIn('not included', str(dialog.query_one('#knowledge-model-help').render()))
            await pilot.press('escape')
            self.assertEqual(review.document_search['knowledge_embedding'], 'local')
            review.query_one('#configure-document-search', Button).press()
            await pilot.pause()
            app.screen.query_one('#knowledge-embedding', Select).value = 'off'
            await pilot.pause()
            self.assertFalse(app.screen.query_one('#save-document-search', Button).disabled)
            app.screen.query_one('#save-document-search', Button).press()
            await pilot.pause()
            self.assertIs(app.screen, review)
            self.assertEqual(review.collect()[0]['options']['knowledge_embedding'], 'off')

    async def test_review_back_keeps_fields_and_cancel_releases_packages(self):
        opened = settings_archive.open_settings(self.path)
        self.addCleanup(opened.close)
        staged = Path(opened.inputs['profile']['path'])
        draft = imported_draft(opened, self.path)
        workspace, reports = self.root / 'project', self.root / 'reports'
        workspace.mkdir()
        reports.mkdir()
        app = Cockpit(self.root / 'state', FakeService([]))
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            page = NewSandbox(draft, imported=opened)
            await app.push_screen(page)
            await pilot.pause()
            page.query_one('#workspace', Input).value = str(workspace)
            page.query_one('#name', Input).value = 'imported'
            page.query_one('#continue', Button).press()
            await pilot.pause()
            self.assertIsInstance(app.screen, SettingsForm)
            review = app.screen
            software_summary = str(review.query_one('#review-project').render())
            self.assertIn('(saved profile)', software_summary)
            review.query_one('#memory', Input).value = '12g'
            folders = review.query_one(FolderFields)
            with self.assertRaisesRegex(ValueError, 'reports'):
                folders.collect()
            self.assertIn('Choose a local folder for /mnt/reports', ' '.join(str(x.render()) for x in folders.query(Static)))
            await pilot.pause()
            folders.query_one('#folder-edit-0', Button).press()
            await pilot.pause()
            app.screen.query_one('#folder-source', Input).value = str(reports)
            app.screen.query_one('#folder-save', Button).press()
            await pilot.pause()
            self.assertEqual(folders.collect()['extra_folders'], [
                {'name': 'reports', 'source': str(reports), 'read_only': True}])
            await pilot.press('escape')
            self.assertIs(app.screen, page)
            self.assertTrue(staged.exists())
            page.query_one('#continue', Button).press()
            await pilot.pause()
            self.assertIs(app.screen, review)
            self.assertEqual(str(review.query_one('#review-project').render()), software_summary)
            self.assertEqual(review.query_one('#memory', Input).value, '12g')
            self.assertEqual(review.query_one(FolderFields).rows[0]['source'], str(reports))
            await pilot.press('escape')
            await pilot.press('escape')
            await pilot.pause()
            self.assertFalse(staged.exists())

    async def test_covered_import_keeps_its_packages_until_resume_or_exit(self):
        for resume in (False, True):
            with self.subTest(resume=resume):
                opened = settings_archive.open_settings(self.path)
                self.addCleanup(opened.close)
                staged = Path(opened.inputs['profile']['path'])
                entered, release = Event(), Event()
                def delayed(path):
                    entered.set()
                    release.wait()
                    return opened

                app = Cockpit(self.root / 'state', FakeService([]))
                with patch.object(settings_archive, 'open_settings', side_effect=delayed):
                    async with app.run_test() as pilot:
                        page = SettingsTransfer(path=str(self.path))
                        await app.push_screen(page)
                        try:
                            page.query_one('#settings-transfer-go', Button).press()
                            self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                            overlay = Screen()
                            await app.push_screen(overlay)
                        finally:
                            release.set()
                        await app.workers.wait_for_complete()
                        self.assertIs(app.screen, overlay)
                        self.assertTrue(staged.is_dir())
                        if resume:
                            await app.pop_screen()
                            await pilot.pause()
                            self.assertIsInstance(app.screen, NewSandbox)
                            self.assertIs(app.screen.imported, opened)
                self.assertFalse(staged.exists())

    async def test_cancel_inflight_import_closes_late_result(self):
        opened = settings_archive.open_settings(self.path)
        self.addCleanup(opened.close)
        staged = Path(opened.inputs['profile']['path'])
        entered, release = Event(), Event()
        def delayed(path):
            entered.set()
            release.wait()
            return opened
        app = Cockpit(self.root / 'state', FakeService([]))
        with patch('ai_sandbox_factory.settings_transfer_ui.settings_archive.open_settings', side_effect=delayed):
            async with app.run_test(size=(80, 24)) as pilot:
                await app.workers.wait_for_complete()
                page = SettingsTransfer(path=str(self.path))
                await app.push_screen(page)
                page.query_one('#settings-transfer-go', Button).press()
                try:
                    await asyncio.wait_for(asyncio.to_thread(entered.wait), 10)
                    await pilot.press('escape')
                    self.assertNotIsInstance(app.screen, SettingsTransfer)
                finally:
                    release.set()
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertFalse(staged.exists())
                self.assertNotIsInstance(app.screen, NewSandbox)

    async def test_import_aws_binding_does_not_save_a_library_profile(self):
        with settings_archive.open_settings(self.path) as opened:
            current = imported_draft(opened, self.path)['aws_access']
        app = Cockpit(self.root / 'state', FakeService([]))
        values = []
        with patch('ai_sandbox_factory.aws_profiles.save') as save:
            async with app.run_test(size=(80, 24)) as pilot:
                await app.workers.wait_for_complete()
                page = AWSAccessDialog(current, sandbox_only=True)
                await app.push_screen(page, values.append)
                await pilot.pause()
                self.assertEqual(app.focused.id, 'aws-profile')
                page.query_one('#aws-profile', Input).value = 'recipient-work'
                page.query_one('#aws-save', Button).press()
                await pilot.pause()
                self.assertEqual(values[0]['profile'], 'recipient-work')
                self.assertEqual(values[0]['grants'], current['grants'])
                save.assert_not_called()

    async def test_creation_failure_retains_packages_for_retry_and_success_releases_them(self):
        opened = settings_archive.open_settings(self.path)
        self.addCleanup(opened.close)
        staged = Path(opened.inputs['profile']['path'])
        draft = imported_draft(opened, self.path)
        draft.update(name='retry-import', workspace=str(self.root), extra_folders=[], aws_access={},
                     model_providers={}, open_editor=False)
        service = FakeService([])
        attempts = []
        entered, release = Event(), Event()
        def create(value, keys, log, cancellation):
            attempts.append(copy.deepcopy(value))
            self.assertTrue((staged / 'profile.json').exists())
            if len(attempts) == 1:
                entered.set()
                release.wait()
                raise ValueError('Synthetic engine exited with status 1: image setup interrupted. Retry creation.')
        service.create = create
        app = Cockpit(self.root / 'state', service)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            job = app.start_creation(CreationRequest(draft, {}, None, False, opened))
            try:
                await asyncio.wait_for(asyncio.to_thread(entered.wait), 10)
                self.assertTrue(staged.exists())
                self.assertIs(job.imported, opened)
            finally:
                release.set()
            await app.workers.wait_for_complete()
            app.poll_jobs()
            await pilot.pause()
            self.assertEqual(job.result, 'Failed')
            self.assertTrue(staged.exists())
            self.assertIn('status 1', job.error)
            job.retry()
            await app.workers.wait_for_complete()
            app.poll_jobs()
            await pilot.pause()
            self.assertEqual(app.jobs[-1].result, 'Complete')
            self.assertEqual(attempts[0], attempts[1])
            self.assertFalse(staged.exists())

    async def test_failed_creation_edit_transfers_packages_until_review_cancel(self):
        opened = settings_archive.open_settings(self.path)
        self.addCleanup(opened.close)
        staged = Path(opened.inputs['profile']['path'])
        draft = imported_draft(opened, self.path)
        draft.update(name='edit-import', workspace=str(self.root), extra_folders=[], aws_access={},
                     model_providers={}, open_editor=False)
        service = FakeService([])
        def fail(*args, **kwargs):
            raise ValueError('Synthetic image build exited with status 2: missing package. Edit the settings and retry.')
        service.create = fail
        app = Cockpit(self.root / 'state', service)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            job = app.start_creation(CreationRequest(draft, {}, None, False, opened))
            await app.workers.wait_for_complete()
            app.poll_jobs()
            await pilot.pause()
            job.edit()
            await pilot.pause()
            self.assertIsInstance(app.screen, SettingsForm)
            self.assertIsNone(job.imported)
            self.assertTrue(staged.exists())
            await pilot.press('escape')
            await pilot.pause()
            self.assertFalse(staged.exists())

    async def test_back_and_return_ignore_an_old_creation_check(self):
        opened = settings_archive.open_settings(self.path)
        self.addCleanup(opened.close)
        draft = imported_draft(opened, self.path)
        draft.update(extra_folders=[], aws_access={})
        entered, release = Event(), Event()
        service = FakeService([])
        check = service.check_creation
        def delayed(value, approved=None):
            entered.set()
            release.wait()
            return check(value, approved)
        service.check_creation = delayed
        app = Cockpit(self.root / 'state', service)
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            page = NewSandbox(draft, imported=opened)
            await app.push_screen(page)
            page.query_one('#workspace', Input).value = str(self.root)
            page.query_one('#name', Input).value = 'before-back'
            expected_search = draft['options']['web_access']
            review = await self.continue_to_review(app, page)
            self.assertTrue(review.query_one(WebAccessForm).is_mounted)
            self.assertEqual(review.query_one('#web-mode', Select).value, draft['options']['web_access']['mode'])
            value, keys = review.collect()
            self.assertEqual(value['options']['web_access'], expected_search)
            review.begin_creation_check(value, keys)
            try:
                await asyncio.wait_for(asyncio.to_thread(entered.wait), 10)
                await pilot.press('escape')
                page.query_one('#name', Input).value = 'after-back'
                page.query_one('#continue', Button).press()
                await pilot.pause()
                self.assertIs(app.screen, review)
            finally:
                release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertIs(app.screen, review)
            self.assertEqual(review.draft['name'], 'after-back')
            self.assertFalse(app.jobs)
            self.assertFalse(review.query_one('#apply', Button).disabled)

    async def test_included_connector_setup_uses_its_reviewed_routes_without_installing(self):
        raw = json.loads((Path(__file__).resolve().parents[1] / 'examples/connectors/build-status/connector.json').read_text())
        plugin = connectors._parse(raw, raw['id'])
        app = Cockpit(self.root / 'state', FakeService([]))
        with patch.object(connectors, 'has_token', return_value=False), patch.object(connectors, 'store_token') as store:
            async with app.run_test(size=(80, 24)) as pilot:
                await app.workers.wait_for_complete()
                page = ExternalConnectorDialog(plugin, enabled=True, draft=True, imported=True)
                await app.push_screen(page)
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertIn('Set up token', str(page.query_one('#connector-token').render()))
                setup = page.query_one('#connector-token-setup', Button)
                retry = page.query_one('#connector-retry', Button)
                self.assertEqual(setup.styles.padding, retry.styles.padding)
                self.assertEqual(setup.styles.margin, retry.styles.margin)
                page.query_one('#connector-setup', Button).press()
                await pilot.pause()
                instructions = ' '.join(str(item.render()) for item in app.screen.query(Static))
                self.assertIn('Set up token', instructions)
                self.assertNotIn('reinstall', instructions)
                await pilot.press('escape')
                setup.focus()
                await pilot.pause()
                await pilot.wait_for_scheduled_animations()
                await pilot.pause()
                self.assertTrue(await pilot.click('#connector-token-setup'))
                await pilot.pause()
                self.assertIsInstance(app.screen, ConnectorToken)
                self.assertEqual(app.focused.id, 'import-connector-token')
                app.screen.query_one('#import-connector-token', Input).value = 'synthetic-token'
                app.screen.query_one('#import-connector-save', Button).press()
                await app.workers.wait_for_complete()
                await pilot.pause()
                store.assert_called_once_with(plugin, 'synthetic-token')
                self.assertIs(app.screen, page)

    async def test_export_error_returns_to_the_same_filename_then_retries(self):
        service = FakeService([])
        destination = self.root / 'export.zip'
        calls = []
        def export(name, path):
            calls.append((name, path))
            if len(calls) == 1:
                raise ValueError(f'Cannot export settings to {path}: a file already exists. Choose another filename.')
            path.write_bytes(self.path.read_bytes())
            return {'sha256': 'fixture', 'notices': ['Unapplied container profile edits are not included.']}
        service.export_settings = export
        app = Cockpit(self.root / 'state', service)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.workers.wait_for_complete()
            page = SettingsTransfer('example', path=str(destination))
            await app.push_screen(page)
            await pilot.pause()
            await pilot.press('enter')
            await app.workers.wait_for_complete()
            app.poll_jobs()
            await pilot.pause()
            job = app.jobs[-1]
            self.assertEqual(job.result, 'Failed')
            await pilot.pause()
            self.assertIsInstance(app.screen, SettingsTransfer)
            self.assertEqual(app.screen.query_one('#settings-transfer-path', Input).value, str(destination))
            self.assertIn('Choose another filename', str(app.screen.query_one('#settings-transfer-error').render()))
            changed = self.root / 'renamed.zip'
            app.screen.query_one('#settings-transfer-path', Input).value = str(changed)
            app.screen.query_one('#settings-transfer-go', Button).press()
            await app.workers.wait_for_complete()
            app.poll_jobs()
            await pilot.pause()
            self.assertEqual(app.jobs[-1].result, 'Complete')
            self.assertIn('Unapplied container profile edits are not included.', app.jobs[-1].notice)
            self.assertIn('Unapplied container profile edits are not included.',
                          str(app.screen.query_one('#operation-next').render()))
            self.assertTrue(changed.exists())

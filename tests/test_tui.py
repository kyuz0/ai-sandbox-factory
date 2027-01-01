import asyncio
import copy
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_sandbox_factory import creation, sandbox
from ai_sandbox_factory.chat_history_ui import ChatTransfer, DeleteSandbox
from ai_sandbox_factory.connector_fields import connector_summary
from ai_sandbox_factory.sandbox_jobs_ui import JobDetails
from ai_sandbox_factory.sandbox_tui import Cockpit, Confirm, NewSandbox, SettingsForm, CreationRequest, DEFAULT_SETTINGS, Service, SettingsMenu, MoreActions, SandboxTable
from textual.widgets import Input, Button, Collapsible, DataTable, Checkbox, TextArea, OptionList, Static, Label
from textual_fspicker.parts import DirectoryNavigation
from tui_geometry import check_table_layout, settle_capture, settle_scroll

class FakeService:
    def __init__(self,records): self.records=records;self.calls=[]
    def repository_token_status(self, name):
        return {'volume': False, 'tokens': {}}

    def repository_tokens(self, name, **kwargs):
        return {}

    def approval_models(self, name):
        return []

    def save_approval_model(self, name, model, log):
        self.calls.append(['approval-model', name, model])
    def inventory(self):return copy.deepcopy(self.records)
    def gpus(self):return [], []
    def config(self, name):
        return copy.deepcopy(next(record['config'] for record in self.records if record['name'] == name))
    def start(self,name,log):self.calls.append(['start',name]);log('ready')
    def run(self,args,log):
        self.calls.append(args);log('done')
        if args[0]=='delete':self.records=[r for r in self.records if r['name']!=args[1]]
    def create(self,draft,key,log,cancellation=None):self.calls.append(['create',draft]);log('created')
    def check_creation(self, draft, approved=None):
        return creation.ResourceConflicts('podman', None, (), ())
    def update(self,name,draft,key,log,update=None):self.calls.append(['update',name,draft]);log('updated')
    def provider(self,name,provider,mode,key,log):self.calls.append(['provider',name,provider,mode,key]);log('Provider ready')
    def models(self,name,mode,log):self.calls.append(['models',name,mode]);log('Model catalogue')
    def export_chats(self, name, path):
        self.calls.append(['export-chats', name, path])
        if Path(path).name == 'existing.zip':
            raise ValueError('A file already exists there. Choose another name.')
        return Path(path), 3

    def import_chats(self, name, path):
        self.calls.append(['import-chats', name, path])
        return 2, 1

class TUITests(unittest.TestCase):
    async def test_dashboard_resize_updates_layout_and_keeps_actions_clickable(self):
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            for width, height in ((120, 40), (220, 50), (80, 24), (120, 24), (80, 40), (80, 24)):
                await pilot.resize_terminal(width, height)
                await settle_capture(pilot, app.screen)
                self.assertEqual(app.has_class('compact-terminal'), height < 32)
                self.assertEqual(app.has_class('tall-terminal'), height >= 32)
                self.assertEqual(app.has_class('narrow-terminal'), width < 100)
                button = app.screen.query_one('#more', Button)
                self.assertGreater(button.region.width, 0)
                self.assertTrue(app.screen.region.contains_region(button.region))
                self.assertTrue(await pilot.click('#more'), (width, height, button.region))
                await pilot.pause()
                self.assertIsInstance(app.screen, MoreActions)
                await pilot.press('escape')
                await settle_capture(pilot, app.screen)

    async def test_ssh_import_diagnostic_stays_with_the_alias_control(self):
        from ai_sandbox_factory.repository_ui import CreateSSHDialog
        from ai_sandbox_factory.sandbox_tui import preset
        for size in ((80, 24), (120, 40), (220, 50)):
            app = Cockpit(self.root, FakeService(self.records))
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                await app.push_screen(CreateSSHDialog(preset('base', DEFAULT_SETTINGS), 'SSH & Git'))
                await pilot.pause()
                aliases = app.screen.query_one('#ssh-aliases', Input)
                for ancestor in aliases.ancestors:
                    if isinstance(ancestor, Collapsible):
                        ancestor.collapsed = False
                await pilot.pause()
                aliases.value = '~/.ssh/config build* -ci'
                aliases.focus(scroll_visible=False)
                aliases.scroll_visible(animate=False)
                await pilot.pause()
                import_button=app.screen.query_one('#ssh-import-aliases', Button)
                import_button.scroll_visible(animate=False)
                await pilot.wait_for_scheduled_animations()
                self.assertTrue(await pilot.click('#ssh-import-aliases',offset=(import_button.region.width//2,0)),
                                f'Import control is not clickable at {size}: {import_button.region}')
                await pilot.pause()
                feedback = app.screen.query_one('#ssh-aliases-error')
                message = str(feedback.render())
                self.assertIn("'~/.ssh/config'", message)
                self.assertIn("'build*' is an SSH wildcard", message)
                self.assertIn("'-ci' starts with a hyphen", message)
                self.assertIs(app.focused, aliases)
                self.assertEqual(feedback.parent, aliases.parent.parent)
                self.assertEqual(str(app.screen.query_one('#ssh-destinations-error').render()), '')

    async def test_optional_launcher_notice_is_visible_only_when_supplied(self):
        message = 'Opened by a launcher.'
        for notice in (False, True):
            app = Cockpit(self.root, FakeService(self.records), startup_notice=message if notice else '')
            async with app.run_test(size=(80, 24), notifications=True) as pilot:
                await self.ready(app, pilot)
                shown = app.query_one('#startup-notice')
                self.assertEqual(shown.display, notice)
                self.assertEqual(str(shown.render()), message if notice else '')
                self.assertEqual(app.title, 'AI Sandbox Factory')
                self.assertFalse(app.screen.query('Toast'))
                for action in ('#more', '#settings'):
                    self.assertTrue(app.screen.region.contains_region(app.query_one(action).region))

    @classmethod
    def setUpClass(cls):cls.runner=asyncio.Runner()
    @classmethod
    def tearDownClass(cls):cls.runner.close()
    def _callTestMethod(self,method):self.runner.run(method())
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.defaults_path_patch=patch('ai_sandbox_factory.operations.defaults_path', autospec=True, return_value=self.root/'cockpit.json');self.defaults_path_patch.start()
        self.defaults=patch('ai_sandbox_factory.sandbox_tui.load_defaults',side_effect=lambda:copy.deepcopy(DEFAULT_SETTINGS));self.defaults.start()
        self.update_check=patch('ai_sandbox_factory.updates.available_update',return_value=None);self.update_check.start()
        self.records=[]
        for name in ['alpha','beta']:
            state=self.root/name;state.mkdir();(state/'allowlist.txt').write_text('local-model.internal:8000\n')
            c=dict(name=name,engine='podman',network='allowlist',workspace=str(self.root/'files'/name),
                   profile=sandbox.load_profile('base'),local_model_ports='8000',memory='8g',subagents=False)
            self.records.append(dict(name=name,profile='base',engine='podman',dev='running',proxy='running',workspace=c['workspace'],config=c))
    def tearDown(self):self.update_check.stop();self.defaults.stop();self.defaults_path_patch.stop();self.tmp.cleanup()
    async def ready(self,app,pilot):
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()

    async def settings_page(self, app, pilot, action="approval-settings"):
        # These tests exercise focused forms also used by creation, defaults
        # and private setup. Global Settings navigation and combined Apply have
        # rendered integration coverage in test_settings_workspace_ui.
        if action == 'connectors':
            from ai_sandbox_factory.connector_dialogs import ConnectorSettings
            record=app.selected()
            app.push_screen(ConnectorSettings(record['name'],app.service.config(record['name'])))
        else:
            app.perform_action(action)
        await pilot.pause()

    async def test_creation_keeps_voice_collapsed_inside_model_providers(self):
        from ai_sandbox_factory.sandbox_tui import preset
        draft = preset('base', DEFAULT_SETTINGS)
        draft.update(name='voice-demo', workspace=str(self.root))
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            form = SettingsForm(draft)
            await app.push_screen(form)
            await pilot.pause()
            models = form.query_one('#hosted-section', Collapsible)
            voice = form.query_one('#voice-input-section', Collapsible)
            self.assertIn(models, voice.ancestors)
            self.assertTrue(voice.collapsed)
            self.assertEqual(voice.title, 'Voice input · Off')
            models.collapsed = False
            voice.collapsed = False
            await pilot.pause()
            form.query_one('#voice-enabled', Checkbox).value = True
            form.query_one('#voice-model', Input).value = 'speech-demo'
            await pilot.pause()
            self.assertEqual(voice.title, 'Voice input · On')
            voice.collapsed = True
            await pilot.pause()
            voice.collapsed = False
            await settle_scroll(pilot, voice, form.query_one('.form'))
            field = form.query_one('#voice-model', Input)
            field.scroll_visible(animate=False, immediate=True)
            await pilot.pause()
            self.assertEqual(field.value, 'speech-demo')
            self.assertGreater(field.region.width, 15)
            self.assertTrue(field.region.overlaps(app.screen.region))

    async def test_models_menu_keeps_provider_connections_accessible(self):
        from ai_sandbox_factory.sandbox_tui import ModelsScreen
        from ai_sandbox_factory.settings_workspace_ui import SettingsWorkspace
        from test_sandbox_jobs import wait_for
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await pilot.click('#settings')
            await pilot.pause()
            menu = app.screen
            self.assertIsInstance(menu, SettingsMenu)
            self.assertNotIn('voice-input', {action for _, action in menu.actions})
            choices = menu.query_one('#settings-actions', OptionList)
            choices.highlighted = next(index for index, (_, action) in enumerate(menu.actions) if action == 'models')
            choices.focus()
            await pilot.press('enter')
            await wait_for(pilot, lambda:isinstance(app.screen, SettingsWorkspace) and app.screen.current == 'models'
                           and not app.screen._render_owner)
            self.assertTrue(app.screen.query_one('#settings-group-voice-input', Collapsible).collapsed)
            await pilot.click('#settings-dedicated')
            await wait_for(pilot, lambda:isinstance(app.screen, ModelsScreen))
            self.assertEqual(app.screen.record['name'], 'alpha')
            self.assertTrue(app.screen.query_one('#model-sources', Button).is_mounted)

    async def delete_menu(self, app, pilot):
        await self.choose_more_action(app, pilot, 'delete')

    async def choose_more_action(self, app, pilot, action):
        await pilot.click('#more');await pilot.pause()
        menu=app.screen.query_one('#more-actions',OptionList)
        actions = app.screen.actions
        for page, (_, items) in app.screen.pages.items():
            if any(key == action for _, key in items):
                menu.highlighted = next(i for i, (_, key) in enumerate(actions) if key == page)
                await pilot.press('enter')
                actions = items
                break
        menu.highlighted=next(i for i, (_, key) in enumerate(actions) if key == action);menu.focus()
        await pilot.press('enter');await pilot.pause()

    async def test_select_approval_model_across_providers(self):
        from textual.widgets import Select
        from ai_sandbox_factory.reviewer_ui import ReviewerPicker
        service = FakeService(self.records)
        service.approval_models = lambda name: [
            {'provider': 'example', 'id': 'main', 'name': 'Main'},
            {'provider': 'openrouter', 'id': 'openai/gpt-4o-mini', 'name': 'GPT-4o mini'},
        ]
        app = Cockpit(self.root, service)
        async with app.run_test(size=(120, 40)) as pilot:
            await self.ready(app, pilot)
            await self.settings_page(app, pilot)
            await self.ready(app, pilot)
            form = app.screen
            current = form.query_one('#review-current', Checkbox)
            self.assertTrue(current.value)
            self.assertFalse(current.disabled)
            self.assertFalse(form.query_one('#review-selection').display)
            current.focus()
            await pilot.press('space', 'escape')
            self.assertIs(app.screen, form)
            self.assertTrue(current.value)
            await pilot.press('space')
            self.assertIsInstance(app.screen, ReviewerPicker)
            app.screen.query_one(Select).value = 'openrouter'
            await pilot.pause()
            app.screen.query_one(Input).value = 'does not exist'
            await pilot.pause()
            self.assertTrue(app.screen.query_one('#review-use').disabled)
            app.screen.query_one(Input).value = 'mini'
            await pilot.pause()
            await pilot.click('#review-use')
            await pilot.pause()
            self.assertFalse(current.value)
            self.assertIn('OpenRouter · openai/gpt-4o-mini', str(form.query_one('#review-selected').render()))
            await pilot.click('#review-choose')
            await pilot.press('escape')
            self.assertFalse(current.value)
            self.assertEqual(str(form.query_one('#apply', Button).label), 'Apply')
            await pilot.click('#apply')
            await self.ready(app, pilot)
            self.assertEqual(service.calls, [['approval-model', 'alpha', 'openrouter/openai/gpt-4o-mini']])

    async def test_reviewer_controls_without_alternative_and_in_manual_mode(self):
        from textual.widgets import Select
        service = FakeService(self.records)
        service.approval_models = lambda name: [{'provider': 'example', 'id': 'only', 'name': 'Only'}]
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await self.settings_page(app, pilot)
            await self.ready(app, pilot)
            self.assertTrue(app.screen.query_one('#review-current').disabled)
            self.assertTrue(app.screen.query_one('#review-current').value)
            app.screen.query_one('#approval', Select).value = 'manual'
            await pilot.pause()
            self.assertFalse(app.screen.query_one('ReviewerFields').display)

    async def test_banner_and_update_notice_fit_small_and_large_terminals(self):
        for size in ((80,24),(120,40),(220,50)):
            app=Cockpit(self.root,FakeService(self.records))
            async with app.run_test(size=size) as pilot:
                await self.ready(app,pilot)
                self.assertFalse(app.query_one('#application-update').display)
                await pilot.press('f1')
                await pilot.pause()
                self.assertEqual(app.screen.heading, 'Factory release notes')
                self.assertIn('All releases', app.screen.links)
                await pilot.press('escape')
                await pilot.pause()
                with patch('ai_sandbox_factory.updates.pipx_install',return_value=True), patch('ai_sandbox_factory.sandbox_tui.shutil.which',return_value='/bin/pipx'):
                    app.show_update('2099.1.1.1')
                await pilot.pause()
                title=app.query_one('#title-banner')
                if size[1] < 32:
                    self.assertFalse(title.display)
                    self.assertEqual(app.screen.sub_title, f'v{app.version}')
                else:
                    self.assertEqual(title.content_region.height, 9)
                    self.assertEqual(title.styles.padding.top, 1)
                    self.assertIn('AI coding sandboxes', str(title.render()))
                upgrade = app.query_one('#application-update-run', Button)
                self.assertFalse(upgrade.disabled)
                self.assertTrue(upgrade.display)
                self.assertEqual(upgrade.region.height, 1)
                self.assertEqual(app.query_one('#application-update').region.height, 1)
                self.assertFalse(app.query_one('#application-update-help').display)
                notes = app.query_one('#application-notes', Button)
                self.assertLessEqual(notes.region.right, upgrade.region.x)
                self.assertLessEqual(upgrade.region.right, size[0])
                self.assertTrue(await pilot.click('#application-notes'))
                await pilot.pause()
                self.assertEqual(app.screen.message, 'Open on GitHub')
                self.assertIn('Upgrade guide', app.screen.links)
                link = app.screen.query_one('Link')
                self.assertTrue(link.url.endswith('/releases/tag/v2099.1.1.1'))
                with patch.object(app, 'open_url') as opened:
                    link.focus()
                    await pilot.press('enter')
                    opened.assert_called_once_with(link.url)
                await pilot.press('escape')
                await pilot.pause()
                self.assertIs(app.focused, notes)
                app.query_one('#search', Input).focus()
                await pilot.pause()
                normal_background = upgrade.styles.background
                upgrade.focus()
                await pilot.pause()
                self.assertIs(app.focused, upgrade)
                self.assertNotEqual(upgrade.styles.background, normal_background)
                self.assertLess(app.query_one('#new').region.bottom,size[1])
                self.assertLess(app.query_one('#more').region.bottom,size[1])
                self.assertGreaterEqual(app.query_one('#sandboxes').region.height,5)
                self.assertIn('Update available · v2099.1.1.1', str(app.query_one('#application-update-message').render()))
                self.assertTrue(await pilot.click('#settings'))
                await pilot.pause()
                self.assertEqual(type(app.screen).__name__,'SettingsMenu')

    async def test_update_requires_confirmation_and_reports_failure(self):
        from textual.widgets import RichLog
        app=Cockpit(self.root,FakeService([]))
        async with app.run_test(size=(100,36)) as pilot:
            await self.ready(app,pilot)
            with patch('ai_sandbox_factory.updates.pipx_install',return_value=True), patch('ai_sandbox_factory.sandbox_tui.shutil.which',return_value='/bin/pipx'):
                app.show_update('2099.1.1.1')
            await pilot.pause()
            dashboard_positions = {selector: app.query_one(selector).region for selector in ('#search', '#sandboxes', '#new')}
            def failed_upgrade(log):
                log('Could not connect to the repository.')
                raise ValueError('pipx exited with status 1. Run pipx upgrade ai-sandbox-factory to retry.')
            with patch('ai_sandbox_factory.updates.upgrade',side_effect=failed_upgrade) as run:
                await pilot.click('#application-update-run');await pilot.pause()
                self.assertIsInstance(app.screen,Confirm)
                upgrade = app.screen.query_one('#yes', Button)
                cancel = app.screen.query_one('#cancel', Button)
                self.assertIs(app.focused, upgrade)
                self.assertEqual(upgrade.variant, 'primary')
                self.assertEqual(cancel.variant, 'default')
                self.assertNotEqual(upgrade.styles.background, cancel.styles.background)
                await pilot.press('escape');await pilot.pause()
                run.assert_not_called()
                await pilot.click('#application-update-run');await pilot.pause()
                await pilot.press('shift+tab');await pilot.pause()
                self.assertEqual(app.focused.id, 'cancel')
                self.assertNotEqual(app.focused.styles.background, app.screen.query_one('#yes', Button).styles.background)
                await pilot.press('enter');await pilot.pause()
                run.assert_not_called()
                await pilot.click('#application-update-run');await pilot.pause()
                run.assert_not_called()
                await pilot.press('enter');await pilot.pause()
                await app.workers.wait_for_complete()
                await pilot.pause()
                run.assert_called_once()
                self.assertEqual(app.screen.job.title, 'Upgrade Factory')
                self.assertEqual(app.screen.job.result, 'Failed')
                self.assertIn('pipx exited with status 1.', app.screen.job.error)
                self.assertIn('pipx upgrade ai-sandbox-factory', app.screen.job.error)
                self.assertIn('Could not connect to the repository.', '\n'.join(
                    line.text for line in app.screen.query_one(RichLog).lines))
                self.assertEqual(app.focused.id, 'job-hide')
                await pilot.press('escape');await pilot.pause()
                self.assertEqual({selector: app.query_one(selector).region for selector in dashboard_positions}, dashboard_positions)
                self.assertIn('Update available · v2099.1.1.1', str(app.query_one('#application-update-message').render()))
                self.assertFalse(app.query_one('#application-update-run',Button).disabled)

    async def test_startup_reports_missing_dependencies_and_refresh_clears_notice(self):
        from ai_sandbox_factory import host_platform
        records = copy.deepcopy(self.records)
        records[0]['workspace'] = '/work/' + 'nested-project-directory/' * 9
        for size in ((80, 24), (120, 40), (220, 50)):
            app = Cockpit(self.root, FakeService(records))
            with patch.object(host_platform, 'is_mac', return_value=False), \
                    patch.object(host_platform.shutil, 'which', side_effect=lambda name: '/usr/bin/docker' if name == 'docker' else None) as which:
                async with app.run_test(size=size) as pilot:
                    await self.ready(app, pilot)
                    warning = app.query_one('#startup-dependencies')
                    self.assertTrue(warning.display)
                    self.assertIn('Install rootless Podman', str(warning.render()))
                    self.assertNotIn('Install Git', str(warning.render()))
                    self.assertLessEqual(app.query_one('#more').region.bottom, size[1] - 1)
                    self.assertTrue(await pilot.click('#settings'))
                    await pilot.press('escape')
                    app.show_update('2099.1.1.1')
                    await pilot.pause()
                    for identifier in ('settings', 'more', 'jobs'):
                        button = app.query_one('#' + identifier, Button)
                        self.assertLessEqual(button.region.bottom, size[1] - 1)
                        self.assertIs(app.screen.get_widget_at(button.region.x, button.region.y)[0], button)
                    self.assertTrue(await pilot.click('#settings'))
                    await pilot.press('escape')
                    self.assertTrue(await pilot.click('#new'))
                    await pilot.pause()
                    self.assertIsInstance(app.screen, NewSandbox)
                    await pilot.press('escape')
                    self.assertTrue(await pilot.click('#import-settings'))
                    from ai_sandbox_factory.settings_transfer_ui import SettingsTransfer
                    self.assertIsInstance(app.screen, SettingsTransfer)
                    await pilot.press('escape')
                    with patch.object(host_platform, 'check_local_engine', autospec=True):
                        which.side_effect = lambda name: None if name == 'git' else '/usr/bin/dependency'
                        app.action_refresh_inventory()
                        await app.workers.wait_for_complete()
                        self.assertIn('Install Git', str(warning.render()))
                        which.side_effect = None
                        which.return_value = '/usr/bin/dependency'
                        app.action_refresh_inventory()
                        await app.workers.wait_for_complete()
                        self.assertFalse(warning.display)

    async def test_mac_startup_shows_setup_commands_and_refresh_checks_again(self):
        from ai_sandbox_factory import host_platform
        messages = [
            'Podman was not found. Install Homebrew from https://brew.sh, then run: brew install podman. '
            'Then run podman machine init --cpus 4 --memory 8192 --disk-size 60 and podman machine start.',
            'Git was not found. Run: brew install git.',
        ]
        for size in ((80, 24), (120, 40), (220, 50)):
            app = Cockpit(self.root, FakeService(self.records))
            with patch.object(host_platform, 'is_mac', return_value=True), \
                    patch.object(host_platform, 'setup_issues', return_value=messages.copy()) as check:
                async with app.run_test(size=size) as pilot:
                    await self.ready(app, pilot)
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    warning = app.query_one('#startup-dependencies')
                    self.assertIn('brew install podman', str(warning.render()))
                    for identifier in ('new', 'settings', 'more', 'jobs'):
                        control = app.query_one('#' + identifier, Button)
                        self.assertLessEqual(control.region.bottom, size[1] - 1)
                        self.assertGreater(control.region.width, 0)
                    self.assertTrue(await pilot.click('#settings'))
                    await pilot.press('escape')
                    check.return_value = []
                    app.action_refresh_inventory()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertFalse(warning.display)

    async def test_successful_update_relaunches_and_source_install_disables_button(self):
        from threading import Event
        from ai_sandbox_factory import updates
        app=Cockpit(self.root,FakeService([]))
        async with app.run_test(size=(100,36)) as pilot:
            await self.ready(app,pilot)
            with patch('ai_sandbox_factory.updates.pipx_install',return_value=False):
                app.show_update('2099.1.1.1')
            self.assertTrue(app.query_one('#application-update-run',Button).disabled)
            self.assertFalse(app.query_one('#application-update-run',Button).display)
            await pilot.pause()
            self.assertTrue(await pilot.click('#application-update-help'));await pilot.pause()
            self.assertEqual(app.screen.heading, 'Update Factory manually')
            self.assertIn('git pull --ff-only', app.screen.message)
            self.assertIn('python -m pip install --upgrade', app.screen.message)
            await pilot.click('#close-update-details');await pilot.pause()
            release = Event()
            with patch('ai_sandbox_factory.updates.upgrade', side_effect=lambda log: release.wait()), \
                    patch.object(app,'exit') as finish:
                try:
                    app.upgrade(True)
                    await pilot.pause()
                    await pilot.press('escape')
                    self.assertIs(app.screen, app.screen_stack[0])
                    release.set()
                    await app.workers.wait_for_complete()
                    await pilot.pause(0.2)
                    finish.assert_not_called()
                    await pilot.press('j', 'enter')
                    await pilot.click('#job-continue')
                finally:
                    release.set()
                finish.assert_called_once_with(result=updates.RELAUNCH)

    async def test_new_shortcut_works_while_search_has_focus(self):
        for records in ([], self.records):
            with self.subTest(empty=not records):
                # Search includes workspace paths; random temporary names can contain 'n'.
                records = copy.deepcopy(records)
                for record in records:
                    record['workspace'] = '/work/' + record['name']
                app = Cockpit(self.root, FakeService(records))
                async with app.run_test(size=(80,24)) as pilot:
                    await self.ready(app, pilot)
                    search = app.query_one('#search', Input)
                    search.focus()
                    await pilot.press('n')
                    self.assertEqual(search.value, 'n')
                    details = str(app.query_one('#details').render())
                    self.assertIn('F2', details)
                    self.assertIn('No matching' if records else 'No sandboxes yet', details)
                    await pilot.press('f2')
                    await pilot.pause()
                    self.assertIsInstance(app.screen, NewSandbox)
                    screen = app.screen
                    await pilot.press('f2')
                    self.assertIs(app.screen, screen)
                    await pilot.press('escape')
                    await pilot.pause()
                    self.assertEqual(app.query_one('#search', Input).value, 'n')
                    await pilot.click('#new')
                    await pilot.pause()
                    self.assertIsInstance(app.screen, NewSandbox)

    async def test_advisors_live_in_settings_and_allow_initial_setup(self):
        from ai_sandbox_factory.sandbox_tui import AdvisorsScreen
        service=FakeService(self.records)
        service.advisors=lambda name,settings,log,update=None:service.calls.append(['advisors',name,settings])
        app=Cockpit(self.root,service)
        async with app.run_test(size=(100,36)) as pilot:
            await self.ready(app,pilot)
            await self.settings_page(app,pilot,action="advisors")
            self.assertIsInstance(app.screen,AdvisorsScreen)
            self.assertTrue(app.screen.query_one('#advisor-login-codex',Button).disabled)
            self.assertLess(app.screen.query_one('#advisor-login-codex',Button).region.bottom, 34)
            self.assertEqual(str(app.screen.query_one('#advisor-login-help').render()),
                             'Apply to add the advisor, then reopen Settings → Advisors (Codex/Claude/Antigravity) to sign in.')
            app.screen.query_one('#advisor-codex',Checkbox).value=True
            await pilot.pause()
            self.assertTrue(app.screen.query_one('#advisor-login-codex',Button).disabled)
            app.screen.query_one('#advisor-codex',Checkbox).value=False
            app.screen.query_one('#advisor-agy',Checkbox).value=True
            await pilot.click('#advisor-apply');await pilot.pause()
            self.assertIsInstance(app.screen,Confirm)
            await pilot.press('enter');await self.ready(app,pilot)
            self.assertEqual(service.calls[0][0:2],['advisors','alpha'])
            self.assertEqual(service.calls[0][2]['providers'],['agy'])
            self.assertEqual(service.calls[0][2]['agy_model'],'')
            await pilot.press('q')

    async def test_advisor_worker_can_start_after_settings_screen_closes(self):
        from ai_sandbox_factory.sandbox_tui import AdvisorsScreen
        service = FakeService(self.records)
        service.advisors = lambda name, settings, log, update=None: service.calls.append(['advisors', name])
        app = Cockpit(self.root, service)
        async with app.run_test(size=(100, 36)) as pilot:
            await self.ready(app, pilot)
            screen = AdvisorsScreen(self.records[0])
            await app.push_screen(screen)
            await pilot.pause()
            screen.query_one('#advisor-codex', Checkbox).value = True
            await pilot.click('#advisor-apply')
            await pilot.pause()
            await pilot.click('#yes')
            await self.ready(app, pilot)
            self.assertIsNone(screen.parent)
            self.assertIsInstance(app.screen, JobDetails)
            self.assertTrue(app.screen.succeeded)
            self.assertEqual(service.calls, [['advisors', 'alpha']])

    async def test_models_without_provider_plugins(self):
        from ai_sandbox_factory.sandbox_tui import ModelsScreen
        self.records[0]['config']['model_providers'] = []
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await app.push_screen(ModelsScreen(self.records[0]))
            await pilot.pause()
            self.assertFalse(app.screen.query('#model-provider'))
            self.assertTrue(app.screen.query_one('#no-model-providers').display)
            self.assertEqual(str(app.screen.query_one('#model-sources', Button).label), 'Local models & provider plugins…')
            self.assertEqual(service.calls, [])
            await pilot.press('escape')
            self.assertNotIsInstance(app.screen, ModelsScreen)

    async def test_models_refresh_selected_provider(self):
        from ai_sandbox_factory.sandbox_tui import ModelsScreen
        from textual.widgets import Select
        self.records[0]['config']['model_providers'] = [
            {'name': 'local', 'manifest': {'description': 'Local models'}},
            {'name': 'company', 'manifest': {'description': 'Company models'}}]
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(120, 40)) as pilot:
            await self.ready(app, pilot)
            await app.push_screen(ModelsScreen(self.records[0]))
            await pilot.pause()
            self.assertEqual(app.screen.query_one('#model-provider', Select).value, 'company')
            local = app.screen.query_one('#live-local-provider', Collapsible)
            local.query_one('CollapsibleTitle').focus()
            await pilot.press('enter')
            await pilot.pause()
            await pilot.click('#local-refresh')
            await self.ready(app, pilot)
            self.assertEqual(service.calls, [['provider', 'alpha', 'local', 'refresh', None]])

    async def test_saved_codex_advisor_enables_login(self):
        self.records[0]['config']['advisors'] = {'providers': ['codex']}
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(100,36)) as pilot:
            await self.ready(app, pilot)
            await self.settings_page(app, pilot, action="advisors")
            self.assertFalse(app.screen.query_one('#advisor-login-codex', Button).disabled)
            self.assertTrue(app.screen.query_one('#advisor-login-agy', Button).disabled)
            self.assertTrue(app.screen.query_one('#advisor-login-claude', Button).disabled)
            await pilot.press('q')

    async def test_claude_login_and_settings_at_small_terminal(self):
        from textual.widgets import Select
        self.records[0]['config']['advisors'] = {'providers':['claude']}
        service=FakeService(self.records)
        service.advisors=lambda name,settings,log,update=None:service.calls.append(['advisors',name,settings])
        app=Cockpit(self.root,service)
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot)
            await self.settings_page(app,pilot,action="advisors")
            self.assertFalse(app.screen.query_one('#advisor-login-claude',Button).disabled)
            self.assertTrue(app.screen.query_one('#advisor-login-codex',Button).disabled)
            app.screen.query_one('#advisor-claude-model',Input).value='claude-sonnet-test'
            app.screen.query_one('#advisor-claude-effort',Select).value='high'
            await pilot.click('#advisor-apply');await pilot.pause()
            await pilot.click('#yes');await self.ready(app,pilot)
            self.assertEqual(service.calls[0][2]['providers'],['claude'])
            self.assertEqual(service.calls[0][2]['claude_model'],'claude-sonnet-test')
            self.assertEqual(service.calls[0][2]['claude_effort'],'high')
            await pilot.press('q')

    async def test_repository_setup_and_key_display(self):
        from test_sandbox_jobs import wait_for
        from ai_sandbox_factory.sandbox_tui import SSHScreen
        from ai_sandbox_factory.repository_ui import RepositorySetup, PublicKey, SSHDestinationFields
        from textual.widgets import Collapsible
        for size in ((80, 24), (120, 40), (220, 50)):
            service = FakeService(self.records)
            app = Cockpit(self.root, service)
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                await app.push_screen(SSHScreen(self.records[0]))
                self.assertTrue(app.screen.query_one('#ssh-generate-key', Button).disabled)
                repository = app.screen.query_one('#ssh-repository', Button)
                for ancestor in repository.ancestors:
                    if isinstance(ancestor, Collapsible):
                        ancestor.collapsed = False
                await pilot.pause()
                repository.scroll_visible(animate=False)
                await pilot.wait_for_scheduled_animations()
                self.assertTrue(await pilot.click('#ssh-repository'),f'SSH repository control is not clickable at {size}: {repository.region}')
                await wait_for(pilot,lambda:isinstance(app.screen,RepositorySetup) and
                               bool(app.screen.query('#repository-url')) and
                               app.screen.query_one('#repository-url',Input).region.height>0)
                self.assertIsInstance(app.screen, RepositorySetup)
                app.screen.query_one('#repository-url', Input).value = 'https://github.com/team/project'
                await pilot.pause()
                button = app.screen.query_one('#repository-add', Button)
                self.assertGreaterEqual(button.region.x, 0)
                self.assertLess(button.region.bottom, size[1])
                await pilot.click('#repository-add');await pilot.pause()
                self.assertEqual(app.screen.query_one('#ssh-hosts', TextArea).text, 'repository git github.com 22')
                # Existing aliases must not silently switch hosts.
                app.screen.query_one(SSHDestinationFields).add_repository({'line': 'repository git gitlab.com 22'})
                self.assertEqual(app.screen.query_one('#ssh-hosts', TextArea).text, 'repository git github.com 22')
                with patch.object(service, 'ssh_key', create=True, return_value='ssh-ed25519 AAAA fixture'):
                    await app.push_screen(PublicKey('alpha', generate=True))
                    await pilot.pause();await app.workers.wait_for_complete();await pilot.pause()
                    self.assertEqual(app.screen.query_one('#key-public', TextArea).text, 'ssh-ed25519 AAAA fixture')
                    self.assertFalse(app.screen.query_one('#key-copy', Button).disabled)
                    self.assertLess(app.screen.query_one('#key-copy').region.bottom, size[1])
                    with patch.object(app, 'copy_to_clipboard') as copy_key:
                        await pilot.press('enter')
                        copy_key.assert_called_once_with('ssh-ed25519 AAAA fixture')
                    await pilot.press('escape')
                with patch.object(service, 'ssh_key', create=True, side_effect=ValueError('Unlock first')):
                    await app.push_screen(PublicKey('alpha'))
                    await pilot.pause();await app.workers.wait_for_complete();await pilot.pause()
                    self.assertTrue(app.screen.query_one('#key-copy', Button).disabled)
                    self.assertIn('Unlock first', str(app.screen.query_one('#key-status').render()))
                    self.assertEqual(app.focused.id, 'key-close')
                    await pilot.press('enter')
                await pilot.press('escape')

    async def test_public_key_read_can_finish_after_screen_is_removed(self):
        from ai_sandbox_factory.repository_ui import PublicKey
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        started, release, delivered = Event(), Event(), Event()

        def read_key(*args):
            started.set()
            release.wait(10)
            return 'ssh-ed25519 AAAA fixture'

        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            dialog = PublicKey('alpha')
            loaded = dialog.loaded

            def finish(*args):
                loaded(*args)
                delivered.set()

            with patch.object(service, 'ssh_key', create=True, side_effect=read_key), \
                 patch.object(dialog, 'loaded', side_effect=finish):
                try:
                    await app.push_screen(dialog)
                    self.assertTrue(await asyncio.to_thread(started.wait, 10))
                    await app.pop_screen()
                    release.set()
                    self.assertTrue(await asyncio.to_thread(delivered.wait, 10))
                    self.assertIs(app.screen, app.screen_stack[0])
                    self.assertFalse(dialog.public_key)
                finally:
                    release.set()

    async def test_ssh_settings_keep_key_import_separate(self):
        from ai_sandbox_factory.sandbox_tui import SSHScreen
        service=FakeService(self.records);app=Cockpit(self.root,service)
        async with app.run_test(size=(100,36)) as pilot:
            await self.ready(app,pilot);await self.settings_page(app,pilot,action="connectors")
            await pilot.click('#connector-ssh')
            await pilot.pause()
            self.assertIsInstance(app.screen,SSHScreen)
            self.assertTrue(app.screen.query_one('#ssh-import-key',Button).disabled)
            self.assertEqual(app.screen.query_one('#ssh-key-file',Input).value,'')
            await pilot.press('escape');await pilot.pause()
            self.assertEqual(app.focused.id, 'connector-ssh')
            await pilot.press('escape')
            self.assertIs(app.screen, app.screen_stack[0])
            self.assertFalse(service.calls)
            await pilot.press('q')

    async def test_connector_settings_review_grants_and_can_revoke_an_uninstalled_connector(self):
        from ai_sandbox_factory import connectors
        from ai_sandbox_factory.connector_dialogs import ConnectorSettings, ConnectorSetup, ExternalConnectorDialog
        from ai_sandbox_factory.aws_ui import AWSProfilePicker

        record = self.records[0]
        service = FakeService([record])
        changes = []
        token = self.enterContext(patch.object(connectors, "has_token", return_value=False))

        def apply(name, update, log, _operation):
            self.assertEqual(name, record['name'])
            changes.append(update)
            connectors.snapshot(update['connector_ids'], self.root / name)
            record['config']['connector_ids'] = update['connector_ids']
            record['config']['connector_operations'] = update['connector_operations']

        service.update_settings = apply
        route = 'https://api.example.test/releases/' + 'long-path-' * 8 + 'status'
        with patch.dict('os.environ', XDG_CONFIG_HOME=str(self.root / 'config'),
                        SANDBOX_REGISTRY_DIR=str(self.root / 'library')):
            path = connectors.directory() / 'release' / 'connector.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'version': 1, 'id': 'release', 'title': 'Release status',
                                        'description': 'Read the release status.',
                                        'documentation': 'Use status to read the current release.',
                                        'agent_instructions': 'Read the build service response.',
                                        'operations': {'details': 'https://api.example.test/details', 'status': {'url': route, 'instructions': 'Report the current release.'}}}))
            app = Cockpit(self.root, service)
            async with app.run_test(size=(80, 24)) as pilot:
                await self.ready(app, pilot)
                await self.settings_page(app, pilot, action='connectors')
                menu = app.screen
                self.assertIsInstance(menu, ConnectorSettings)
                self.assertEqual(app.focused.id, 'connector-ssh')
                self.assertFalse(menu.query('#connector-azure, #connector-gcp'))
                await pilot.click('#connector-aws')
                await pilot.pause()
                self.assertIsInstance(app.screen, AWSProfilePicker)
                await pilot.press('escape')
                self.assertEqual(app.focused.id, 'connector-aws')
                plugin_button = menu.query_one('#connector-release', Button)
                plugin_button.focus()
                await pilot.press('enter')
                self.assertIsInstance(app.screen, ExternalConnectorDialog)
                endpoint = next(s for s in app.screen.query('Static') if str(s.render()) == 'GET ' + route)
                self.assertGreater(endpoint.content_region.height, 1)
                self.assertEqual(app.focused.name, 'details')
                self.assertTrue(app.screen.query_one('#connector-confirm', Button).disabled)
                self.assertIn('connector-login release', str(app.screen.query_one('#connector-token').render()))
                self.assertNotIn('Report the current release.', str(app.screen.query_one('#connector-agent-text').render()))
                app.screen.query(Checkbox)[1].value = True
                await pilot.pause()
                self.assertTrue(app.screen.query_one('#connector-confirm', Button).disabled)
                self.assertIn('Report the current release.', str(app.screen.query_one('#connector-agent-text').render()))
                token.return_value = True
                app.screen.query_one('#connector-retry', Button).press()
                await pilot.pause()
                self.assertFalse(app.screen.query_one('#connector-confirm', Button).disabled)
                app.screen.query_one('#connector-setup', Button).press()
                await pilot.pause()
                self.assertIsInstance(app.screen, ConnectorSetup)
                self.assertIn('connector-login release', str(app.screen.query_one('.connector-command').render()))
                await pilot.press('escape')
                await pilot.press('escape')
                self.assertEqual(changes, [])
                await pilot.press('enter')
                app.screen.query(Checkbox)[1].value = True
                await pilot.pause()
                app.screen.query_one('#connector-confirm', Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertEqual(changes, [{'connector_ids': ['release'], 'expected_connector_ids': [],
                                             'connector_operations': {'release': ['status']}, 'expected_connector_operations': {},
                                             'expected_connector_instructions': {'release': {'service': 'Read the build service response.', 'operations': {'status': 'Report the current release.'}}},
                                             'expected_connector_routes': {'release': {'details': 'https://api.example.test/details', 'status': route}}}])
                path.unlink()
                await pilot.press('escape')
                await pilot.pause()
                self.assertIs(app.screen, menu)
                self.assertIn('1 of 2', str(menu.query_one('#connector-status-release').render()))
                await pilot.press('escape')
                self.assertEqual(connector_summary(service.config(record['name']), self.root / record['name']), 'Release status')
                await self.settings_page(app, pilot, action='connectors')
                menu = app.screen
                menu.query_one('#connector-release', Button).focus()
                await pilot.press('enter')
                self.assertIsInstance(app.screen, ExternalConnectorDialog)
                app.screen.query_one('#connector-setup', Button).press()
                await pilot.pause()
                self.assertIn('connector-login release --sandbox ' + record['name'],
                              str(app.screen.query_one('.connector-command').render()))
                await pilot.press('escape')
                with patch.object(connectors, 'store_token') as save:
                    app.screen.query_one('#connector-token-setup', Button).press()
                    await pilot.pause()
                    field = app.screen.query_one('#import-connector-token', Input)
                    self.assertTrue(field.password)
                    self.assertIn('Sandboxes with the same connector ID, operation names and service URLs share this token.',
                                  str(app.screen.query_one('#connector-token-sharing', Static).render()))
                    field.value = 'synthetic-replacement'
                    app.screen.query_one('#import-connector-save', Button).press()
                    await self.ready(app, pilot)
                    self.assertEqual(dict(save.call_args.args[0].routes)['status'], route)
                    self.assertEqual(save.call_args.args[1], 'synthetic-replacement')
                    status = app.screen.query_one('#connector-token', Static)
                    self.assertTrue(status.display)
                    self.assertFalse(status.has_class('error'))
                    self.assertIn('next time it starts', str(status.render()))
                checks = app.screen.query(Checkbox)
                self.assertEqual([(box.name, box.value) for box in checks], [('details', False), ('status', True)])
                self.assertTrue(app.screen.query_one('#connector-confirm', Button).disabled)
                checks[0].value = True
                await pilot.pause()
                app.screen.query_one('#connector-confirm', Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertEqual(changes[-1]['connector_operations'], {'release': ['details', 'status']})
                self.assertEqual(changes[-1]['expected_connector_operations'], {'release': ['status']})
                await pilot.press('escape')
                await pilot.pause()
                await pilot.press('enter')
                app.screen.query_one('#connector-disconnect', Button).press()
                await pilot.pause()
                self.assertIsInstance(app.screen, Confirm)
                self.assertEqual(app.focused.id, 'cancel')
                await pilot.press('enter')
                self.assertIsInstance(app.screen, ExternalConnectorDialog)
                app.screen.query_one('#connector-disconnect', Button).press()
                await pilot.pause()
                app.screen.query_one('#yes', Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertEqual(changes[-1], {'connector_ids': [], 'expected_connector_ids': ['release'],
                                               'connector_operations': {}, 'expected_connector_operations': {'release': ['details', 'status']}})
                await pilot.press('escape')
                await pilot.pause()
                self.assertFalse(menu.query('#connector-release'))
                await pilot.press('escape')
                self.assertNotIsInstance(app.screen, ConnectorSettings)
                # A lost local manifest must still leave the user a way to revoke access.
                record['config']['connector_ids'] = ['release']
                record['config']['connector_operations'] = {'release': ['status']}
                (self.root / record['name'] / 'connector-manifests/release.json').write_text('{')
                await self.settings_page(app, pilot, action='connectors')
                app.screen.query_one('#connector-release', Button).press()
                await pilot.pause()
                self.assertIsInstance(app.screen, ExternalConnectorDialog)
                self.assertFalse(app.screen.query('#connector-setup'))
                self.assertEqual(app.focused.id, 'connector-cancel')
                app.screen.query_one('#connector-disconnect', Button).press()
                await pilot.pause()
                self.assertEqual(app.focused.id, 'cancel')
                app.screen.query_one('#yes', Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertEqual(changes[-1]['connector_ids'], [])

    async def test_ssh_unlock_and_unchanged_apply_leave_the_sandbox_running(self):
        from ai_sandbox_factory.sandbox_tui import SSHScreen
        self.records[0]['config']['ssh'] = {'hosts': [{
            'alias': 'repository', 'hostname': 'git.example.test', 'user': 'git', 'port': 22,
            'host_keys': ['ssh-ed25519 AAAA'],
        }]}
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(120, 40)) as pilot:
            await self.ready(app, pilot)
            await app.push_screen(SSHScreen(self.records[0]))
            unlock = app.screen.query_one('#ssh-unlock', Button)
            self.assertFalse(unlock.disabled)
            with (patch.object(app, 'suspend', return_value=nullcontext()),
                  patch.object(service, 'command', create=True, side_effect=lambda *args: list(args)),
                  patch('ai_sandbox_factory.sandbox_tui.subprocess.run',
                        side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=1)]) as run,
                  patch.object(app.screen, 'notify') as notify):
                field = app.screen.query_one('#ssh-duration', Input)
                self.assertEqual(field.value, '8h')
                field.value = '0h'
                unlock.press()
                await pilot.pause()
                run.assert_not_called()
                self.assertIn('positive unlock duration', str(app.screen.query_one('#ssh-duration-error').render()))
                field.value = '2d'
                unlock.press()
                await pilot.pause()
                run.assert_called_once_with(['ssh-unlock', 'alpha', '--duration', '2d'], check=False)
                feedback = app.screen.query_one('#ssh-key-feedback')
                self.assertEqual(str(feedback.render()), 'SSH key unlocked for 2d. Git can use it now.')
                self.assertTrue(feedback.display)
                unlock.press()
                await pilot.pause()
                self.assertTrue(feedback.has_class('error'))
                self.assertIn('Could not unlock the SSH key', str(feedback.render()))
                app.screen.query_one('#ssh-apply', Button).press()
                await pilot.pause()
                notify.assert_called_with('No SSH or Git settings changed.')
                self.assertIsInstance(app.screen, SSHScreen)
                self.assertEqual(service.calls, [])

    async def test_git_identity_is_optional_validated_and_saved_with_ssh_settings(self):
        from ai_sandbox_factory.sandbox_tui import SSHScreen, preset
        from ai_sandbox_factory.repository_ui import CreateSSHDialog
        from test_sandbox_jobs import wait_for
        from ai_sandbox_factory.repository_ui import GitIdentityFields
        from textual.widgets import Collapsible
        for size in ((80, 24), (120, 40), (220, 50)):
            service = FakeService(self.records)
            service.update_settings = lambda name, changes, log, update=None: service.calls.append(['ssh-git', changes['options']['git_identity']])
            app = Cockpit(self.root, service)
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                await app.push_screen(SSHScreen(self.records[0]))
                section = app.screen.query_one('#git-identity-section', Collapsible)
                section.collapsed = False
                await pilot.pause()
                self.assertTrue(app.screen.query_one('#git-author-name', Input).disabled)
                app.screen.query_one('#git-identity-enabled', Checkbox).value = True
                await pilot.pause()
                fields = app.screen.query_one(GitIdentityFields)
                self.assertFalse(app.screen.query_one('#git-author-name', Input).disabled)
                section.collapsed = True
                with self.assertRaises(ValueError):
                    fields.collect()
                self.assertFalse(section.collapsed)
                self.assertTrue(app.screen.query_one('#git-identity-error').display)
                app.screen.query_one('#git-author-name', Input).value = 'Fixture Author'
                app.screen.query_one('#git-author-email', Input).value = 'fixture@example.test'
                self.assertEqual(fields.collect(), {'name': 'Fixture Author', 'email': 'fixture@example.test'})
                self.assertLess(app.screen.query_one('#ssh-apply', Button).region.bottom, size[1])
                await pilot.click('#ssh-apply')
                self.assertIsInstance(app.screen, Confirm)
                await pilot.press('enter'); await self.ready(app, pilot)
                self.assertEqual(service.calls, [['ssh-git', {'name': 'Fixture Author', 'email': 'fixture@example.test'}]])
                await app.pop_screen()
                draft = preset('base', copy.deepcopy(DEFAULT_SETTINGS))
                draft.update(name='demo', workspace=str(self.root), options={**draft['options'], 'git_identity': {'name': 'Fixture Author', 'email': 'fixture@example.test'}})
                await app.push_screen(SettingsForm(draft))
                review = app.screen
                self.assertEqual(review.collect()[0]['options']['git_identity']['email'], 'fixture@example.test')
                group = review.query_one('#connectors-section', Collapsible)
                group.collapsed = False
                await settle_scroll(pilot, group, review.query_one('.form'))
                review.query_one('#connector-ssh', Button).press()
                await wait_for(pilot, lambda: isinstance(app.screen, CreateSSHDialog)
                               and app.screen.is_mounted
                               and app.screen.focused is app.screen.query_one('#repository-add', Button))
                await settle_scroll(pilot, app.screen, app.screen.query_one('VerticalScroll'))
                self.assertEqual(app.screen.focused.id, 'repository-add')
                self.assertEqual(app.screen.query_one(GitIdentityFields).collect()['name'], 'Fixture Author')
                app.screen.query_one('#git-identity-enabled', Checkbox).value = False
                app.screen.query_one('#create-ssh-save', Button).press()
                await wait_for(pilot, lambda: app.screen is review)
                self.assertIs(app.screen, review)
                self.assertIsNone(review.collect()[0]['options']['git_identity'])

    async def test_browser_vault_option_follows_browser_selection_and_is_saved(self):
        from ai_sandbox_factory.sandbox_tui import preset
        from textual.widgets import Collapsible, Select, Static
        for size in ((80, 24), (120, 40), (220, 50)):
            app = Cockpit(self.root, FakeService(self.records))
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                draft = preset('base', copy.deepcopy(DEFAULT_SETTINGS))
                draft.update(name='demo', workspace=str(self.root))
                await app.push_screen(SettingsForm(draft))
                app.screen.query_one('#skills-section', Collapsible).collapsed = False
                await pilot.pause()
                protection = app.screen.query_one('#protect-browser-credentials', Checkbox)
                self.assertTrue(protection.value)
                self.assertFalse(protection.disabled)
                app.screen.query_one('#browser', Checkbox).value = False
                await pilot.pause()
                self.assertTrue(protection.disabled)
                app.screen.query_one('#browser', Checkbox).value = True
                await pilot.pause()
                self.assertFalse(protection.disabled)
                self.assertTrue(app.screen.collect()[0]['options']['protect_browser_credentials'])
                protection.value = False
                await pilot.pause()
                self.assertFalse(app.screen.collect()[0]['options']['protect_browser_credentials'])
                app.screen.query_one('#inner-sandbox', Checkbox).value = False
                app.screen.query_one('#approval', Select).value = 'off'
                await pilot.pause()
                self.assertFalse(app.screen.query('#browser-vault-shell-help'))
                self.assertNotIn('Bash', str(app.screen.query_one('#browser-vault-summary', Static).render()))
                app.screen.query_one('#browser', Checkbox).value = False
                await pilot.pause()
                self.assertTrue(protection.disabled)
                self.assertFalse(protection.value)

    async def test_browser_vault_explanation_preserves_drafts_and_stable_checkbox_copy(self):
        from ai_sandbox_factory.sandbox_tui import BrowserVaultHelp, preset
        from textual.containers import VerticalScroll
        for size in ((80, 24), (120, 40), (220, 50)):
            for editing in (False, True):
                with self.subTest(size=size, editing=editing):
                    service = FakeService(self.records)
                    app = Cockpit(self.root, service)
                    async with app.run_test(size=size) as pilot:
                        await self.ready(app, pilot)
                        draft = preset('base', copy.deepcopy(DEFAULT_SETTINGS))
                        draft.update(name='demo', workspace=str(self.root))
                        await app.push_screen(SettingsForm(draft, editing=editing, setting='agent-tools' if editing else None))
                        form = app.screen
                        form.query_one('#skills-section', Collapsible).collapsed = False
                        form.query_one('#memory', Input).value = '6g'
                        protection = form.query_one('#protect-browser-credentials', Checkbox)
                        label = str(protection.label)
                        summary = form.query_one('#browser-vault-summary', Static)
                        for enabled, protected in ((True, True), (False, False)):
                            form.query_one('#browser', Checkbox).value = enabled
                            protection.value = protected
                            await pilot.pause()
                            self.assertEqual(str(protection.label), label)
                            self.assertEqual(str(summary.render()), BrowserVaultHelp.SUMMARY)
                            self.assertFalse(form.query('#browser-vault-help-fields'))
                            self.assertFalse(form.query('#browser-vault-shell-help'))
                            before = form.collect()
                            explain = form.query_one('#explain-browser-vault', Button)
                            self.assertFalse(explain.disabled)
                            explain.focus()
                            explain.scroll_visible(animate=False)
                            await pilot.pause()
                            self.assertEqual(explain.region.height, 1)
                            self.assertEqual(explain.region.y, protection.region.y)
                            self.assertGreaterEqual(explain.region.x, protection.region.right + 2)
                            self.assertTrue(form.region.contains_region(explain.region))
                            await pilot.press('enter')
                            await pilot.pause()
                            self.assertIsInstance(app.screen, BrowserVaultHelp)
                            fields = app.screen.query_one('#browser-vault-help-fields', VerticalScroll)
                            self.assertEqual([str(x.render()) for x in fields.query(Label)],
                                             [title for title, _ in BrowserVaultHelp.SECTIONS])
                            content = '\n'.join(str(x.render()) for x in fields.query(Static))
                            for phrase in ('saved account details', 'same service’s signed-in browser session',
                                           'credential policy for your task', 'Bash can read the vault',
                                           'VS Code and Pi extensions', 'active signed-in sessions'):
                                self.assertIn(phrase, content)
                            fields.focus()
                            await pilot.press('end')
                            await pilot.pause()
                            self.assertLessEqual(list(fields.query(Static))[-1].region.bottom, fields.content_region.bottom)
                            close = app.screen.query_one('#close-browser-vault-help', Button)
                            self.assertTrue(app.screen.region.contains_region(close.region))
                            self.assertIs(app.screen.get_widget_at(close.region.x, close.region.y)[0], close)
                            if enabled:
                                close.focus()
                                await pilot.press('enter')
                            else:
                                await pilot.press('escape')
                            await pilot.pause()
                            self.assertIs(app.screen, form)
                            self.assertIs(app.focused, explain)
                            self.assertEqual(form.collect(), before)
                            self.assertEqual(service.calls, [])

    async def test_activity_filters_and_preservation(self):
        from textual.widgets import Select
        from ai_sandbox_factory import activity_archive
        from ai_sandbox_factory.activity_ui import RecentActivity
        for record in self.records:
            state = self.root / record['name']
            (state / 'config.json').write_text(json.dumps(record['config']))
            directory = state / 'activity/network'
            directory.mkdir(parents=True, mode=0o700)
            current = directory / 'current'
            current.touch(mode=0o600)
            current.write_bytes(b'1798623051.499 GET site.example 443 TCP_MISS 200\n' * 26)
        activity_archive.save(self.root / 'alpha')
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app,pilot)
            self.assertTrue(await pilot.click('#all-activity'))
            await self.ready(app,pilot)
            screen = app.screen
            self.assertIsInstance(screen, RecentActivity)
            self.assertEqual(len(screen.rows), 25)
            for button in screen.query(Button):
                self.assertTrue(screen.region.contains_region(button.region), button.id)
            await pilot.click('#activity-next')
            await self.ready(app,pilot)
            self.assertEqual(screen.number, 2)
            for widget in screen.query('Select, Input'):
                self.assertTrue(widget.parent.region.contains_region(widget.region), (widget.id, widget.region))
            await pilot.click('#activity-sandbox', offset=(3, 0))
            self.assertTrue(screen.query_one('#activity-sandbox', Select).expanded)
            await pilot.press('down','enter')
            await self.ready(app,pilot)
            self.assertEqual(screen.number, 1)
            self.assertEqual({row['sandbox'] for row in screen.rows}, {'alpha'})
            screen.query_one('#activity-outcome', Select).value = 'allowed'
            screen.query_one('#activity-type', Select).value = 'permission'
            await self.ready(app,pilot)
            self.assertEqual(screen.query_one('#activity-outcome', Select).value, '')
            self.assertFalse(screen.rows)
            await pilot.click('#activity-clear')
            await self.ready(app,pilot)
            self.assertEqual(len(screen.rows), 25)
            await pilot.click('#activity-saved')
            await self.ready(app,pilot)
            self.assertEqual(len(app.screen.rows), 1)
            await pilot.click('#activity-details')
            await self.ready(app,pilot)
            self.assertEqual(app.screen.copy['name'], 'alpha')
            await pilot.click('#activity-delete')
            await pilot.press('escape')
            self.assertEqual(activity_archive.listing(self.root)['total'], 1)
            await pilot.click('#activity-delete')
            await pilot.click('#yes')
            await self.ready(app,pilot)
            self.assertEqual(activity_archive.listing(self.root)['total'], 0)
            await pilot.press('escape', 'escape')
            await self.ready(app,pilot)
            await self.choose_more_action(app,pilot,'activity')
            await self.ready(app,pilot)
            self.assertEqual(app.screen.selection, 'alpha')
            await pilot.press('escape')
            await self.delete_menu(app,pilot)
            self.assertFalse(app.screen.query_one('#preserve-activity',Checkbox).value)
            self.assertTrue(await pilot.click('#preserve-activity'))
            await pilot.click('#yes')
            await self.ready(app,pilot)
            self.assertEqual(service.calls, [['delete','alpha','--scratch-revision','absent','--preserve-activity']])

    async def test_selection_delete_cancel_and_preserved_other_entry(self):
        service=FakeService(self.records);app=Cockpit(self.root,service)
        async with app.run_test(size=(100,32)) as pilot:
            await self.ready(app,pilot)
            table=app.query_one(DataTable);self.assertEqual(table.row_count,2)
            table.move_cursor(row=1);await pilot.pause()
            await self.delete_menu(app,pilot)
            self.assertIsInstance(app.screen, DeleteSandbox)
            self.assertEqual(app.screen.sandbox_name, 'beta')
            await pilot.press('enter');await pilot.pause();self.assertFalse(service.calls)
            await self.delete_menu(app,pilot);await pilot.click('#yes');await self.ready(app,pilot)
            self.assertEqual(service.calls,[['delete','beta','--scratch-revision','absent']])
            await pilot.click('#job-hide');await self.ready(app,pilot)
            self.assertEqual([r['name'] for r in app.records],['alpha'])
            await pilot.press('q')

    async def test_delete_warning_and_backup_action_match_selected_agent(self):
        for agent in ('pi', 'codex', 'claude', 'agy'):
            for size in ((80, 24), (120, 40), (220, 50)):
                with self.subTest(agent=agent, size=size):
                    records = copy.deepcopy(self.records)
                    records[0]['config']['primary_agent'] = agent
                    service = FakeService(records)
                    app = Cockpit(self.root, service)
                    async with app.run_test(size=size) as pilot:
                        await self.ready(app, pilot)
                        await self.delete_menu(app, pilot)
                        self.assertIsInstance(app.screen, DeleteSandbox)
                        text = ' '.join(str(widget.render()) for widget in app.screen.query(Static))
                        self.assertIn('permanently deleted', text)
                        label = 'Pi and FrostPi' if agent == 'pi' else sandbox.primary_workspace.AGENTS[agent]
                        self.assertIn(f'Saved {label} chats', text)
                        self.assertIn('workspace files stay', text)
                        self.assertIn('This sandbox’s saved sign-ins, keys, settings and editor data will be deleted.', text)
                        self.assertIn('Original sign-ins and keys outside this sandbox are kept.', text)
                        self.assertNotIn('private credentials', text)
                        self.assertTrue(app.screen.query('#delete-export-chats'))
                        self.assertEqual('Pi and FrostPi' in text, agent == 'pi')
                        self.assertIn('Export chat history', text)
                        for button in app.screen.query(Button):
                            self.assertTrue(app.screen.region.contains_region(button.region))
                        self.assertEqual(app.focused.id, 'cancel')
                        await pilot.press('enter')
                        await pilot.pause()
                        self.assertFalse(service.calls)

    async def test_backup_from_delete_stays_separate_and_recovers_from_error(self):
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await self.delete_menu(app, pilot)
            self.assertEqual(app.focused.id, 'cancel')
            self.assertTrue(any('permanently deleted' in str(widget.render()) for widget in app.screen.query(Static)))
            await pilot.press('tab', 'enter')
            self.assertIsInstance(app.screen, ChatTransfer)
            await pilot.press('escape')
            self.assertIsInstance(app.screen, DeleteSandbox)
            self.assertEqual(app.focused.id, 'cancel')
            self.assertFalse(service.calls)
            await pilot.click('#delete-export-chats')
            field = app.screen.query_one('#chat-transfer-path', Input)
            field.value = str(self.root / 'existing.zip')
            await pilot.click('#chat-transfer-apply')
            await self.ready(app, pilot)
            self.assertIn('already exists', str(app.screen.query_one('#chat-transfer-error').render()))
            self.assertEqual(app.focused.id, field.id)
            field = app.screen.query_one('#chat-transfer-path', Input)
            field.value = str(self.root / 'saved.zip')
            await pilot.press('enter')
            await self.ready(app, pilot)
            self.assertIsInstance(app.screen, DeleteSandbox)
            self.assertEqual(app.focused.id, 'cancel')
            self.assertIn('saved.zip', str(app.screen.query_one('#chat-backup-status').render()))
            self.assertEqual([call[0] for call in service.calls], ['export-chats', 'export-chats'])
            await pilot.press('enter')
            self.assertEqual(len(service.calls), 2)

    async def test_import_targets_selected_stopped_sandbox_and_shows_resume_path(self):
        self.records[1]['dev'] = 'exited'
        backup = self.root / 'saved.zip'
        backup.touch()
        (self.root / 'do-not-show.txt').touch()
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            app.query_one(DataTable).move_cursor(row=1)
            await pilot.pause()
            with patch('ai_sandbox_factory.chat_history.backup_folder', return_value=self.root):
                await self.choose_more_action(app, pilot, 'import-chats')
                self.assertEqual(app.screen.sandbox_name, 'beta')
                await pilot.click('#chat-transfer-browse')
                await pilot.pause()
            await self.ready(app, pilot)
            files = app.screen.query_one(DirectoryNavigation)
            locations = [files.get_option_at_index(index).location for index in range(files.option_count)]
            self.assertNotIn(self.root / 'do-not-show.txt', locations)
            files.highlighted = locations.index(backup)
            await pilot.pause()
            self.assertFalse(app.screen.query_one('#folder-use', Button).disabled)
            await pilot.click('#folder-use')
            await pilot.pause()
            self.assertEqual(app.screen.query_one('#chat-transfer-path', Input).value, str(backup))
            await pilot.click('#chat-transfer-apply')
            await self.ready(app, pilot)
            result = str(app.screen.query_one('#chat-transfer-result').render())
            self.assertIn('Imported 2 chats', result)
            self.assertIn('Skipped 1 chat', result)
            self.assertIn('Resume session', result)
            self.assertEqual(app.focused.id, 'chat-transfer-cancel')
            self.assertEqual(service.calls, [['import-chats', 'beta', str(backup)]])

    async def test_native_import_uses_the_selected_agent_and_native_history(self):
        self.records[0]['config']['primary_agent'] = 'codex'
        self.records[0]['dev'] = 'exited'
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await self.choose_more_action(app, pilot, 'import-chats')
            self.assertEqual(app.screen.agent, 'codex')
            self.assertIn('Codex backup', str(app.screen.query_one('#chat-transfer-help').render()))
            path = self.root / 'codex.zip'
            app.screen.query_one('#chat-transfer-path', Input).value = str(path)
            await pilot.pause()
            self.assertIn('codex.zip', str(app.screen.query_one('#chat-transfer-filename').render()))
            await pilot.click('#chat-transfer-apply')
            await self.ready(app, pilot)
            self.assertEqual(service.calls, [['import-chats', 'alpha', str(path)]])
            self.assertIn('Restored chat history', str(app.screen.query_one('#chat-transfer-result').render()))
            self.assertFalse(app.screen.query_one('#chat-transfer-help').display)

    async def test_workspace_browser_navigates_and_returns_the_selected_folder(self):
        project = self.root / 'my-project'
        project.mkdir()
        (self.root / '.hidden-project').mkdir()
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await app.push_screen(NewSandbox())
            await pilot.pause()
            app.screen.query_one('#workspace', Input).value = str(self.root)
            await pilot.click('#browse')
            await self.ready(app, pilot)
            listing = app.screen.query_one(DirectoryNavigation)

            def filenames():
                return [listing.get_option_at_index(index).location.name for index in range(listing.option_count)]

            self.assertNotIn('.hidden-project', filenames())
            await pilot.click('#folder-hidden')
            self.assertIn('.hidden-project', filenames())
            await pilot.press('ctrl+l')
            field = app.screen.query_one('#folder-path', Input)
            self.assertEqual(app.focused.id, field.id)
            field.value = project.name
            await pilot.press('enter')
            await self.ready(app, pilot)
            self.assertEqual(listing.location, project)
            await pilot.click('#folder-use')
            await pilot.pause()
            self.assertEqual(app.screen.query_one('#workspace', Input).value, str(project))
            self.assertEqual(app.screen.query_one('#name', Input).value, 'my-project')

    async def test_file_picker_labels_and_actions_align_at_all_sizes(self):
        from ai_sandbox_factory.file_browser import FolderPicker
        for size in ((80, 24), (120, 40), (220, 50)):
            with self.subTest(size=size):
                app = Cockpit(self.root, FakeService(self.records))
                async with app.run_test(size=size) as pilot:
                    await self.ready(app, pilot)
                    await app.push_screen(FolderPicker(self.root, mode='save', filename='backup.zip'))
                    await self.ready(app, pilot)
                    dialog = app.screen
                    for label, field in zip(dialog.query('.folder-input-label'), dialog.query(Input), strict=True):
                        self.assertEqual(field.region.height, 1)
                        self.assertEqual(field.region.y - label.region.bottom, 1)
                        self.assertEqual(field.region.x, label.region.x)
                    use = dialog.query_one('#folder-use')
                    self.assertIs(dialog.get_widget_at(use.region.x, use.region.y)[0], use)
                    self.assertGreater(dialog.query_one(DirectoryNavigation).region.height, 0)

    async def test_export_browser_chooses_a_new_filename_without_saving_it(self):
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await self.choose_more_action(app, pilot, 'export-chats')
            app.screen.query_one('#chat-transfer-path', Input).value = str(self.root / 'backup.zip')
            await pilot.click('#chat-transfer-browse')
            await self.ready(app, pilot)
            filename = app.screen.query_one('#folder-filename', Input)
            self.assertEqual(filename.value, 'backup.zip')
            filename.value = 'chats.zip'
            await pilot.click('#folder-use')
            await pilot.pause()
            self.assertEqual(app.screen.query_one('#chat-transfer-path', Input).value, str(self.root / 'chats.zip'))
            self.assertFalse(service.calls)

    async def test_create_from_is_visible_and_copies_settings_without_credentials(self):
        from ai_sandbox_factory.sandbox_tui import CreateFromSandbox, WebAccessForm
        from textual.widgets import Select
        record = self.records[0]
        record['config'].update(
            memory='16g', subagents=True, env_file='/private/keys.env', pi_config='/private/pi',
            options={'browser': True, 'goals': False, 'website_groups': ['dev-python'],
                     'web_access': {'enabled': True, 'providers': {'exa': {'has_key': True}}}},
            advisors={'providers': ['claude'], 'claude_model': 'opus', 'claude_effort': 'high'})
        original = copy.deepcopy(record)
        service = FakeService(self.records)
        service.search_keys = lambda name: self.fail('Keys must require explicit selection')
        workspace = self.root / 'new-project'
        workspace.mkdir()
        app = Cockpit(self.root, service)
        with patch('ai_sandbox_factory.web_access.saved_keys', return_value={'exa': 'workstation-key'}) as defaults:
            async with app.run_test(size=(80,24)) as pilot:
                await self.ready(app,pilot)
                button = app.query_one('#create-from', Button)
                self.assertFalse(button.disabled)
                self.assertLessEqual(button.region.right,80)
                self.assertTrue(await pilot.click('#create-from'))
                await pilot.pause()
                self.assertIsInstance(app.screen,CreateFromSandbox)
                source = app.screen.query_one('#copy-source', Select)
                self.assertEqual(source.value, 'alpha')
                self.assertIs(app.focused, source)
                await pilot.press('enter')
                self.assertTrue(source.expanded)
                await pilot.press('escape')
                self.assertFalse(app.screen.query_one('#copy-keys',Checkbox).value)
                self.assertTrue(await pilot.click('#copy-continue'))
                await pilot.pause()
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertIsInstance(app.screen,NewSandbox)
                self.assertFalse(app.screen.query_one('#profile-summary', Static).display)
                self.assertEqual(app.screen.query_one('#workspace',Input).value, record['config']['workspace'])
                self.assertEqual(app.screen.query_one('#name',Input).value, 'alpha')
                app.screen.query_one('#workspace',Input).value=str(workspace)
                await pilot.pause()
                app.screen.query_one('#name',Input).value='copied-agent'
                await pilot.click('#continue'); await pilot.pause()
                self.assertIsInstance(app.screen,SettingsForm, str(app.screen.query_one('#new-error').render()) if isinstance(app.screen,NewSandbox) else '')
                self.assertEqual(app.screen.query_one(WebAccessForm).keys,{})
                defaults.assert_not_called()
                self.assertTrue(app.screen.query_one('#web-enabled',Checkbox).value)
                self.assertTrue(app.screen.query_one('#browser',Checkbox).value)
                self.assertEqual(app.screen.query_one('#env-file',Input).value,'')
                self.assertEqual(app.screen.query_one('#pi-config',Input).value,'')
                with patch('ai_sandbox_factory.sandbox.choose_engine',return_value='podman'):
                    await pilot.click('#apply'); await self.ready(app,pilot)
                draft = service.calls[0][1]
                self.assertEqual(draft['reuse_from'],'alpha')
                self.assertEqual(draft['name'],'copied-agent')
                self.assertEqual(draft['memory'],'16g')
                self.assertEqual(draft['advisors']['claude_model'],'opus')
                self.assertEqual(draft['options']['website_groups'],['dev-python'])
                self.assertEqual(record,original)

    async def test_create_from_copies_keys_only_when_selected_and_handles_stopped_source(self):
        from ai_sandbox_factory.sandbox_tui import WebAccessForm
        from textual.widgets import Select
        self.records[0]['config']['options']={'web_access':{'enabled':True,'providers':{'exa':{'has_key':True}}}}
        self.records[1]['dev']='exited'
        self.records[1]['config']['options']=copy.deepcopy(self.records[0]['config']['options'])
        service=FakeService(self.records)
        from unittest.mock import Mock
        service.search_keys=Mock(return_value={'exa':{'endpoint':'','key':'synthetic'},
            'model-provider':{'key':'NOT_A_SEARCH_KEY'},'advisor':{'key':'NOT_AN_ADVISOR_EXPORT'}})
        app=Cockpit(self.root,service)
        async with app.run_test(size=(100,36)) as pilot:
            await self.ready(app,pilot)
            await pilot.click('#create-from');await pilot.pause()
            app.screen.query_one('#copy-source',Select).value='beta';await pilot.pause()
            self.assertTrue(app.screen.query_one('#copy-keys',Checkbox).disabled)
            help_text = app.screen.query_one('#copy-keys-help', Static)
            self.assertTrue(help_text.display)
            self.assertIn('Start the source sandbox to copy its Web Search API keys, or continue without them.', str(help_text.render()))
            app.screen.query_one('#copy-source',Select).value='alpha';await pilot.pause()
            self.assertFalse(help_text.display)
            app.screen.query_one('#copy-keys',Checkbox).value=True
            await pilot.click('#copy-continue');await pilot.pause()
            await app.workers.wait_for_complete();await pilot.pause()
            service.search_keys.assert_called_once_with('alpha')
            self.assertEqual(app.screen.search_keys,{'exa':'synthetic'})
            await pilot.press('escape');await pilot.pause()
            self.assertFalse(service.calls)

    async def test_create_from_disabled_for_empty_inventory(self):
        app=Cockpit(self.root,FakeService([]))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot)
            self.assertTrue(app.query_one('#create-from',Button).disabled)

    async def test_create_uses_user_name_workspace_and_ports(self):
        service=FakeService([]);app=Cockpit(self.root,service)
        workspace=self.root/'my-files';workspace.mkdir()
        async with app.run_test(size=(100,42)) as pilot:
            await self.ready(app,pilot);await pilot.click('#new');await pilot.pause()
            await pilot.click('#setup-mode')
            await pilot.pause()
            self.assertIsInstance(app.screen,NewSandbox)
            app.screen.query_one('#workspace',Input).value=str(workspace);await pilot.pause()
            app.screen.query_one('#name',Input).value='my-agent'
            await pilot.click('#continue');await pilot.pause()
            self.assertIsInstance(app.screen,SettingsForm)
            self.assertFalse(app.screen.query('#pip-preset, #npm-preset, #github-preset'))
            for category in ('dev-python', 'dev-npmjs', 'dev-github'):
                app.screen.query_one('#category-'+category,Checkbox).value=True
            local = app.screen.query_one('#local-models', Checkbox)
            self.assertFalse(local.value)
            self.assertEqual(app.screen.query_one('#allowlist', TextArea).text, '')
            local.value = True
            app.screen.query_one('#model-ports',Input).value='8002-8003'
            app.screen.query_one('#new-advisor-codex',Checkbox).value=True
            app.screen.query_one('#new-advisor-agy',Checkbox).value=True
            app.screen.query_one('#new-advisor-claude',Checkbox).value=True
            with patch('ai_sandbox_factory.sandbox.choose_engine',return_value='podman'):
                await pilot.click('#apply');await self.ready(app,pilot)
            self.assertIsInstance(app.screen,JobDetails)
            draft=service.calls[0][1]
            self.assertEqual(draft['name'],'my-agent');self.assertEqual(draft['workspace'],str(workspace))
            self.assertEqual(draft['allowlist'],'local-model.internal:8002\nlocal-model.internal:8003')
            self.assertEqual(draft['local_model_ports'],'8002-8003')
            self.assertEqual(draft['options']['website_groups'],['dev-python','dev-npmjs','dev-github'])
            self.assertEqual(draft['advisors']['providers'], ['codex', 'claude', 'agy'])
            await pilot.press('q')

    async def test_creation_failure_preserves_configuration_and_can_retry(self):
        from textual.widgets import Footer, RichLog
        service = FakeService([])
        attempts = []
        def create(draft, key, log, cancellation):
            attempts.append((copy.deepcopy(draft), key, cancellation))
            if len(attempts) < 3:
                raise ValueError('Podman was not found. Install rootless Podman.')
        service.create = create
        app = Cockpit(self.root, service)
        workspace = self.root / 'project'
        workspace.mkdir()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await pilot.click('#new')
            await pilot.pause()
            await pilot.click('#setup-mode')
            await pilot.pause()
            new = app.screen
            new.query_one('#workspace', Input).value = str(workspace)
            await pilot.pause()
            new.query_one('#name', Input).value = 'retry-fixture'
            await pilot.click('#continue')
            await pilot.pause()
            form = app.screen
            self.assertIsInstance(form, SettingsForm)
            form.query_one('#local-models', Checkbox).value = True
            form.query_one('#model-ports', Input).value = '8002-8003'
            form.query_one('#open-editor', Checkbox).value = False

            await pilot.click('#apply')
            await self.ready(app, pilot)
            operation = app.screen
            self.assertEqual(operation.job.result, 'Failed')
            self.assertIn('Install rootless Podman',
                          '\n'.join(line.text for line in operation.query_one(RichLog).lines))
            edit = operation.query_one('#job-edit', Button)
            retry = operation.query_one('#job-retry', Button)
            self.assertEqual(str(edit.label), 'Edit configuration')
            self.assertEqual(str(retry.label), 'Retry creation')
            self.assertLessEqual(retry.region.bottom, operation.query_one(Footer).region.y)
            await pilot.click('#job-edit')
            await pilot.pause()
            form = app.screen
            self.assertIsInstance(form, SettingsForm)
            self.assertEqual(form.query_one('#model-ports', Input).value, '8002-8003')
            self.assertEqual(form.draft['workspace'], str(workspace))
            form.query_one('#model-ports', Input).value = '8004'

            await pilot.click('#apply')
            await self.ready(app, pilot)
            self.assertTrue(await pilot.click('#job-retry'))
            await self.ready(app, pilot)
            self.assertEqual(attempts[1][:2], attempts[2][:2])
            self.assertEqual(attempts[2][0]['local_model_ports'], '8004')
            self.assertIsNot(attempts[1][2], attempts[2][2])
            self.assertTrue(app.screen.succeeded)
            self.assertEqual(str(app.screen.query_one('#job-hide', Button).label), 'Back')
            self.assertEqual(app.screen.active_bindings['escape'].binding.description, 'Back')
            self.assertFalse(app.screen.query_one('#job-retry', Button).display)
            await pilot.click('#job-hide')
            await self.ready(app, pilot)
            self.assertEqual(len(app.screen_stack), 1)

    async def test_settings_and_models_follow_selection(self):
        service=FakeService(self.records);app=Cockpit(self.root,service)
        async with app.run_test(size=(100,42)) as pilot:
            await self.ready(app,pilot);app.query_one(DataTable).move_cursor(row=1);await pilot.pause()
            await self.settings_page(app,pilot,action='models')
            await pilot.click('#model-sources');await pilot.pause()
            form=app.screen;self.assertIsInstance(form,SettingsForm)
            form.query_one('#model-ports',Input).value='8080'
            with patch('ai_sandbox_factory.sandbox.choose_engine',return_value='podman'):
                await pilot.click('#apply');await pilot.pause()
            self.assertIsInstance(app.screen,Confirm);await pilot.press('enter');await self.ready(app,pilot)
            self.assertEqual(service.calls[0][0:2],['update','beta'])
            self.assertEqual(service.calls[0][2]['local_model_ports'],'8080')
            self.assertEqual(app.screen.job.title, 'Update settings · beta')
            self.assertIn('Resume your saved conversation', app.screen.job.notice)
            self.assertNotIn('Start a new chat', app.screen.job.notice)
            self.assertEqual(str(app.screen.query_one('#job-hide', Button).label), 'Back')
            await pilot.click('#job-hide');await self.ready(app,pilot)
            app.query_one(DataTable).move_cursor(row=1);await pilot.pause()
            await self.settings_page(app,pilot,action="models")
            local = app.screen.query_one('#live-local-provider', Collapsible)
            local.query_one('CollapsibleTitle').focus()
            await pilot.press('enter')
            await pilot.pause()
            await pilot.click('#local-preview');await self.ready(app,pilot)
            self.assertEqual(service.calls[-1],['provider','beta','local','preview',None])
            await pilot.press('q')

    async def test_home_controls_fit_and_theme_is_gold(self):
        app=Cockpit(self.root,FakeService(self.records))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot);self.assertEqual(app.theme,'cockpit-gold')
            for name in ['settings','new','create-from','import-settings','more','packages','scratch-list','all-activity','jobs','factory-review']:
                b=app.query_one('#'+name,Button)
                self.assertLessEqual(b.region.right,80,name);self.assertLessEqual(b.region.bottom,23,name)
            self.assertEqual(sum(button.display for button in app.query('#home Button')), 11)
            app.save_screenshot(filename='sandbox-home-declutter.svg',path='/tmp')
            await self.settings_page(app,pilot,action="network-settings")
            self.assertLessEqual(app.screen.query_one('#apply',Button).region.bottom,23)
            app.save_screenshot(filename='sandbox-network-declutter.svg',path='/tmp')
            await pilot.press('escape');await pilot.pause()
            await pilot.press('q')

    async def test_network_mode_recreates_from_grouped_settings(self):
        from textual.widgets import Collapsible, Select
        self.records[0]['config'].update(network='unrestricted', local_model_ports=None, options={
            'web_access': {'enabled': True, 'mode': 'brave', 'providers': {'brave': {'has_key': True}}},
        })
        service = FakeService(self.records)
        service.search_status = lambda name: {'brave': False}
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await self.settings_page(app, pilot, action='network-settings')
            form = app.screen
            self.assertIsInstance(form, SettingsForm)
            await self.ready(app, pilot)
            self.assertEqual(str(form.query_one('.focused-settings-title').render()), 'Network and Web Search · alpha')
            form.query_one('#network-section', Collapsible).collapsed = False
            mode = form.query_one('#network', Select)
            self.assertEqual(mode.value, 'unrestricted')
            self.assertFalse(form.query_one('#network-rules-setting').display)
            mode.value = 'allowlist'
            await pilot.pause()
            self.assertTrue(form.query_one('#network-rules-setting').display)
            form.query_one('#allowlist', TextArea).load_text('example.test:443')
            form.query_one('#apply', Button).press()
            await pilot.pause()
            self.assertIsInstance(app.screen, Confirm)
            self.assertIn('Replaces the main agent sandbox', app.screen.message)
            app.screen.query_one('#yes', Button).press()
            await self.ready(app, pilot)
            self.assertEqual(service.calls[0][0:2], ['update', 'alpha'])
            updated = service.calls[0][2]
            self.assertEqual(updated['network'], 'allowlist')
            self.assertEqual(updated['options']['web_access']['mode'], 'brave')
            self.assertTrue(updated['options']['web_access']['providers']['brave']['has_key'])

    async def test_search_changes_use_recreation_and_keep_network_edits(self):
        from unittest.mock import create_autospec

        handoff = 'Start a new chat to use Web Search. Your saved chats are kept.'
        owner = Service(self.root)
        for edit_rules in (False, True):
            service = FakeService(self.records)
            service.update = create_autospec(owner.update, side_effect=service.update)
            service.run = create_autospec(owner.run, side_effect=service.run)
            app = Cockpit(self.root, service)
            async with app.run_test(size=(120, 40)) as pilot:
                await self.ready(app, pilot)
                await self.settings_page(app, pilot, action='network-settings')
                form = app.screen
                form.query_one('#web-section', Collapsible).collapsed = False
                search = form.query_one('#web-enabled', Checkbox)
                self.assertFalse(search.value)
                search.value = True
                reopen = form.query_one('#open-editor', Checkbox)
                self.assertFalse(reopen.value)
                reopen.value = edit_rules
                if edit_rules:
                    form.query_one('#allowlist', TextArea).load_text('example.test:443')
                await pilot.pause()
                with patch('ai_sandbox_factory.sandbox.choose_engine', return_value='podman'):
                    form.query_one('#apply', Button).press()
                    await pilot.pause()
                self.assertIsInstance(app.screen, Confirm)
                self.assertIn('• Web Search', app.screen.message)
                self.assertIn(handoff, app.screen.message)
                service.update.assert_not_called()
                service.run.assert_not_called()
                self.assertEqual('• Network\n' in app.screen.message, edit_rules)
                app.screen.query_one('#yes', Button).press()
                await self.ready(app, pilot)
                self.assertEqual(service.calls[0][0:2], ['update', 'alpha'])
                updated = service.calls[0][2]
                self.assertTrue(updated['options']['web_access']['enabled'])
                self.assertEqual('example.test:443' in updated['allowlist'], edit_rules)
                service.update.assert_called_once()
                change_job = app.jobs[0]
                self.assertEqual(change_job.result, 'Complete')
                if edit_rules:
                    # The selected Open action is queued after the settings job completes.
                    # Its separate completion callback updates the original job's notice.
                    async with asyncio.timeout(30):
                        while change_job.notice != '• ' + handoff:
                            await pilot.pause()
                    service.run.assert_called_once()
                    self.assertEqual(service.run.call_args.args[0], ['open', 'alpha'])
                    self.assertEqual([call[0] for call in service.calls], ['update', 'open'])
                    app.show_job(change_job)
                    await pilot.pause()
                else:
                    service.run.assert_not_called()
                    self.assertEqual([call[0] for call in service.calls], ['update'])
                    self.assertIn('Refresh your browser tab', change_job.notice)
                self.assertIs(app.screen.job, change_job)
                notice = str(app.screen.query_one('#operation-next', Static).render())
                self.assertIn(handoff, notice)
                self.assertNotIn('Resume your saved conversation', notice)

    async def test_open_with_pi_uses_terminal_and_returns_to_manager(self):
        from contextlib import nullcontext
        import subprocess
        service=FakeService(self.records)
        service.command=Service(self.root).command
        app=Cockpit(self.root,service)
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot)
            app.query_one(DataTable).move_cursor(row=1)
            with patch.object(app,'suspend',return_value=nullcontext()) as suspend, \
                 patch('ai_sandbox_factory.sandbox_tui.subprocess.run',return_value=subprocess.CompletedProcess([],0)) as run:
                await self.choose_more_action(app, pilot, 'launch-with')
                choices=app.screen.query_one('#editor-choices',OptionList)
                choices.highlighted=1;choices.focus()
                await pilot.press('enter');await self.ready(app,pilot)
                suspend.assert_called_once()
                run.assert_called_once_with(service.command('pi','beta'),check=False)
            self.assertEqual(len(app.screen_stack),1)
            self.assertEqual(app.selected_name(),'beta')
            table = app.query_one(DataTable)
            table.focus()
            open_cell = table.get_cell_coordinate('beta', 'open')
            table.move_cursor(row=open_cell.row, column=open_cell.column)
            await pilot.press('enter');await self.ready(app,pilot)
            self.assertEqual(service.calls,[['start','beta'],['open','beta','--editor','browser']])

    async def test_creation_cancel_distinguishes_cleanup_failure_at_all_sizes(self):
        import threading
        from ai_sandbox_factory.creation import Cancelled
        from textual.widgets import Footer, RichLog

        for size in ((80, 24), (120, 40), (220, 50)):
            for failure in (False, True):
                service = FakeService(self.records)
                app = Cockpit(self.root, service)
                release = threading.Event()
                def create(draft, keys, log, cancellation):
                    for step in range(35):
                        log(f'Step {step}: building fixture image with a long message to exercise wrapping in narrow terminals…')
                    release.wait()
                    if failure:
                        cancellation.retry_blocked = True
                        raise ValueError('Creation stopped, but cleanup failed. Container engine unavailable.')
                    raise Cancelled('Creation cancelled. Containers removed; workspace preserved.')
                service.create = create
                async with app.run_test(size=size) as pilot:
                    await self.ready(app, pilot)
                    job = app.start_creation(CreationRequest({'name': 'fixture', 'workspace': str(self.root)}, {}, None, False))
                    try:
                        await pilot.pause()
                        details = app.screen
                        button = details.query_one('#job-cancel', Button)
                        self.assertFalse(button.disabled)
                        self.assertEqual(str(button.label), 'Cancel creation')
                        self.assertLessEqual(button.region.bottom, details.query_one(Footer).region.y)
                        await pilot.click('#job-cancel')
                        self.assertEqual(str(app.focused.label), 'Keep creating')
                        details.timer.pause()
                        await pilot.click('#yes')
                        self.assertTrue(job.creation.requested.is_set())
                        self.assertTrue(button.disabled)
                        self.assertIn('Cancelling', str(details.query_one('#operation-status', Static).render()))
                    finally:
                        release.set()
                        await self.ready(app, pilot)
                    self.assertEqual(job.result, 'Failed' if failure else 'Cancelled')
                    self.assertIsNone(job.followup)
                    self.assertFalse(button.display)
                    if failure:
                        self.assertIn('Delete sandbox…', job.notice)
                        self.assertIn('Container engine unavailable.', job.error)
                    else:
                        self.assertIn('workspace preserved', '\n'.join(job.read(0)[0]))
                    output = details.query_one(RichLog)
                    self.assertLessEqual(output.virtual_size.width, output.scrollable_content_region.width)
                    await pilot.press('escape')
                    self.assertIs(app.screen, app.screen_stack[0])

    async def test_missing_model_is_completed_with_warning(self):
        app=Cockpit(self.root,FakeService(self.records))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot)
            app.start_task('alpha', 'Open editor', lambda log: log('Model status: Not connected. The sandbox is ready.'))
            await pilot.pause();await self.ready(app,pilot)
            self.assertTrue(app.screen.finished)
            self.assertTrue(app.screen.succeeded)
            self.assertTrue(app.screen.job.model_disconnected)
            self.assertIn('Model not connected', str(app.screen.query_one('#operation-status').render()))
            await pilot.press('escape');await self.ready(app,pilot)
            self.assertEqual(len(app.screen_stack),1)
            await pilot.press('q')


    async def test_network_action_applies_to_selected_sandbox(self):
        service=FakeService(self.records);app=Cockpit(self.root,service)
        self.records[1]['config']['options'] = {
            'web_access': {'enabled': True, 'mode': 'brave', 'providers': {'brave': {'has_key': True}}},
        }
        service.search_status = lambda name: {'brave': False}
        async with app.run_test(size=(100,42)) as pilot:
            await self.ready(app,pilot)
            app.query_one(DataTable).move_cursor(row=1)
            await self.settings_page(app,pilot,action="network-settings")
            await self.ready(app, pilot)
            field=app.screen.query_one('#allowlist',TextArea)
            legacy='local-model.internal:8000\npypi.org:443\nregistry.npmjs.org:443\ngithub.com:443'
            field.load_text(legacy)
            for category in ('dev-python', 'dev-npmjs', 'dev-github'):
                app.screen.query_one('#category-'+category,Checkbox).value=True
            await pilot.pause()
            self.assertEqual(field.text,legacy)
            self.assertFalse(app.screen.query('#pip-preset, #npm-preset, #github-preset'))
            await pilot.click('#apply');await self.ready(app,pilot)
            self.assertEqual(service.calls[0][:2],['network','beta'])
            self.assertEqual(service.calls[0][-4:],['--website-groups','dev-python','dev-npmjs','dev-github'])
            self.assertIsInstance(app.screen,JobDetails)

    async def test_context_menu_keeps_the_clicked_identity_when_selection_changes(self):
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            table = app.query_one(SandboxTable)
            table.move_cursor(row=table.get_row_index('alpha'))
            cell = table._get_cell_region(table.get_cell_coordinate('beta', 'name'))
            for y in (0, 1, cell.y + 1):
                await pilot.click('#sandboxes', offset=(3, y), button=3)
                self.assertIs(app.screen, app.screen_stack[0])
            await pilot.click('#sandboxes', offset=(3, cell.y), button=3)
            self.assertEqual(str(app.screen.query_one(Label).render()), 'Actions · beta')
            self.assertEqual(app.selected_name(), 'alpha')
            choices = app.screen.query_one(OptionList)
            index = next(i for i, (_, action) in enumerate(app.screen.actions) if action == 'diagnostics')
            choices.highlighted = index
            await pilot.press('enter')
            self.assertEqual(str(app.screen.query_one(Label).render()), 'Troubleshooting · beta')
            await pilot.press('escape')
            self.assertEqual(str(app.screen.query_one(Label).render()), 'Actions · beta')
            self.assertEqual(choices.highlighted, index)
            await pilot.press('enter')
            self.assertEqual(str(choices.get_option_at_index(0).prompt), 'Containers…')
            await pilot.press('enter')
            self.assertEqual(app.screen.record['name'], 'beta')

    async def test_diagnose_and_repair_from_troubleshooting(self):
        service = FakeService(self.records)
        calls = []

        def diagnose(name, *, repair=False):
            calls.append((name, repair))
            return {'issues': [] if repair else ['The network gateway is stopped.'],
                    'repair': [] if repair else ['gateway'], 'checks': ['The workspace is running.']}

        service.diagnose = diagnose
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            name = app.selected_name()
            app.show_sandbox_actions(name)
            await pilot.pause()
            for action in ('diagnostics', 'diagnose'):
                menu = app.screen
                choices = menu.pages[menu.page][1] if menu.page else menu.actions
                menu.query_one(OptionList).highlighted = next(i for i, (_, value) in enumerate(choices) if value == action)
                await pilot.press('enter')
            for repair in (False, True):
                for _ in range(100):
                    await pilot.pause(0.05)
                    if isinstance(app.screen, Confirm) and bool(calls[-1][1]) == repair:
                        break
                self.assertIsInstance(app.screen, Confirm)
                self.assertEqual(calls[-1], (name, repair))
                self.assertEqual(app.screen.action, 'Check again' if repair else 'Repair connections')
                await settle_capture(pilot, app.screen)
                self.assertTrue(app.screen.region.contains_region(app.screen.query_one('#yes').region))
                await pilot.press('escape' if repair else 'enter')
            self.assertEqual(calls, [(name, False), (name, True)])

    async def test_keyboard_menu_refreshes_if_the_sandbox_changes_state(self):
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            app.query_one(SandboxTable).focus()
            await pilot.press('shift+f10')
            menu = app.screen
            self.assertIsInstance(menu, MoreActions)
            self.assertEqual(menu.actions[:3], [('Open', 'open'), ('Open with…', 'launch-with'), ('Settings', 'settings')])
            app.selected()['dev'] = 'exited'
            menu.query_one(OptionList).highlighted = next(i for i, (_, key) in enumerate(menu.actions) if key == 'stop')
            await pilot.press('enter')
            await pilot.pause()
            self.assertIsNot(app.screen, menu)
            self.assertIsInstance(app.screen, MoreActions)
            self.assertIn(('Start sandbox', 'start'), app.screen.actions)
            self.assertFalse(service.calls)


    async def test_contextual_actions_and_empty_selection(self):
        self.records[1]['dev']='exited'
        app=Cockpit(self.root,FakeService(self.records))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot)
            await pilot.click('#more');await pilot.pause()
            self.assertIn(('Stop sandbox','stop'), app.screen.actions)
            await pilot.press('escape');await pilot.pause()
            app.query_one(DataTable).move_cursor(row=1)
            await pilot.click('#more');await pilot.pause()
            self.assertIn(('Start sandbox','start'), app.screen.actions)
            await pilot.press('escape');await pilot.pause()
            app.query_one('#search',Input).value='no-match';await pilot.pause()
            for name in ('settings','more'):
                self.assertTrue(app.query_one('#'+name,Button).disabled)
            self.assertFalse(app.query_one('#new',Button).disabled)

    async def test_containers_action_opens_selected_sandbox_and_scrolls(self):
        from textual.widgets import Static
        record = self.records[1]
        prefix = 'pi-sandbox-factory-' + record['name']
        names = [prefix, *(prefix + '-' + kind for kind in ('proxy', 'inference', 'ssh', 'advisor', 'advisor-proxy'))]
        record['containers'] = sandbox.describe_containers(record['config'], dict.fromkeys(names, 'exited'))
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            app.query_one(DataTable).move_cursor(row=1)
            await self.choose_more_action(app, pilot, 'containers')
            listing = app.screen.query_one('#container-list')
            back = app.screen.query_one('#containers-back')
            self.assertIs(app.focused, back)
            await pilot.press('tab')
            self.assertIs(app.focused, listing)
            strings = [str(widget.render()) for widget in listing.query(Static)]
            heading = app.screen.query_one('.title')
            self.assertEqual(str(heading.render()), 'Containers · beta')
            self.assertIn('Main agent sandbox · Stopped', strings)
            self.assertIn(prefix + '-advisor-proxy', strings)
            self.assertIn('Runs shell commands, the editor backend and development tools. Your project files are available here.', strings)
            await pilot.press('end')
            await pilot.pause()
            self.assertGreater(listing.scroll_y, 0)
            self.assertLess(heading.region.bottom, listing.region.bottom)
            self.assertLess(back.region.bottom, app.size.height)
            await pilot.click('#containers-back')
            self.assertIs(app.screen, app.screen_stack[0])
            self.assertEqual(service.calls, [])

    async def test_dashboard_row_clicks_and_enter_select_without_opening(self):
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            table = app.query_one('#sandboxes', DataTable)
            with patch.object(app, 'launch_client') as launch:
                name_cell = table.get_cell_coordinate('beta', 'name')
                name_region = table._get_cell_region(name_cell)
                await pilot.click('#sandboxes', offset=(3, name_region.y))
                self.assertEqual(app.selected_name(), 'beta')
                await pilot.click('#sandboxes', offset=(3, name_region.y), times=2)
                table.focus()
                await pilot.press('enter')
                launch.assert_not_called()
                self.assertEqual(app.selected_name(), 'beta')
                self.assertEqual(table.get_cell('beta', 'alerts'), '')
                table.move_cursor(row=0, column=0)
                cell = table.get_cell_coordinate('beta', 'open')
                region = table._get_cell_region(cell)
                first = table._get_cell_region(table.get_cell_coordinate('alpha', 'open'))
                self.assertIn('Name', table.render_line(0).text)
                self.assertEqual(first.y, 2)
                self.assertEqual(table.render_line(1), table.render_line(first.y + 1))
                self.assertEqual(region.y - first.y, 2)
                self.assertIn('alpha', table.render_line(first.y).text)
                self.assertIn('Running', table.render_line(first.y).text)
                action_line = table.render_line(first.y).crop(first.x, first.right)
                self.assertTrue(any(segment.style and segment.style.meta.get('sandbox_action')
                                    for segment in action_line))
                # The gap belongs to neither sandbox, including on double-click.
                table.move_cursor(row=cell.row, column=cell.column, animate=False)
                gap = table.render_line(first.y + 1)
                self.assertFalse(gap.text.strip())
                self.assertTrue(all(segment.style == table.rich_style for segment in gap))
                for offset in ((3, 1), (first.x + 3, first.y + 1)):
                    await pilot.click('#sandboxes', offset=offset, times=2)
                    self.assertEqual(app.selected_name(), 'beta')
                    self.assertEqual(app.sort_field, 'started')
                    launch.assert_not_called()
                await pilot.click('#sandboxes', offset=(region.x + 3, region.y), button=3)
                launch.assert_not_called()
                self.assertEqual(app.screen.sandbox_name, 'beta')
                await pilot.press('escape')
                await pilot.click('#sandboxes', offset=(region.x + 3, region.y), times=2)
                launch.assert_called_once_with('beta', 'browser')
                launch.reset_mock()
                table.move_cursor(row=cell.row, column=cell.column)
                await pilot.press('enter')
                launch.assert_called_once_with('beta', 'browser')

    async def test_dashboard_rows_remain_reachable_by_keyboard(self):
        records = [dict(self.records[0], name=f'sandbox-{i}') for i in range(9)]
        app = Cockpit(self.root, FakeService(records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            table = app.query_one(DataTable)
            table.focus()
            with patch.object(app, 'launch_client') as launch:
                for row in range(1, len(records)):
                    await pilot.press('down')
                    self.assertEqual(app.selected_name(), records[row]['name'])
                self.assertGreater(table.scroll_y, 0)
                self.assertIn('Name', table.render_line(0).text)
                self.assertFalse(table.render_line(1).text.strip())
                self.assertTrue(all(segment.style == table.rich_style for segment in table.render_line(1)))
                await pilot.press('right', 'enter')
                launch.assert_called_once_with(records[-1]['name'], 'browser')

    async def test_sandbox_alerts_follow_selection_and_open_existing_actions(self):
        from ai_sandbox_factory.sandbox_tui import SSHScreen, SandboxAlerts
        from test_sandbox_jobs import wait_for
        old = self.records[0]
        common = self.root / 'legacy-common'
        common.mkdir()
        (common / 'Dockerfile').write_text(
            'ARG PI_VERSION=1.4.0\nARG PENDANT_VERSION=0.94.2\nRUN curl cdervis.vscode-pi-${PENDANT_VERSION}.vsix\n')
        old.update(chat_editor='pendant', ssh_key_state='locked')
        old['config']['common'] = {'path': str(common)}
        old['config']['ssh'] = {'hosts': [{
            'alias': 'repository', 'hostname': 'git.example.test', 'user': 'git', 'port': 22,
            'host_keys': ['ssh-ed25519 AAAA'],
        }]}
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            table = app.query_one(DataTable)
            self.assertEqual(str(table.get_cell('alpha', 'alerts')).strip(), 'Alerts (2)')
            self.assertEqual(table.get_cell('beta', 'alerts'), '')
            cell = table.get_cell_coordinate('alpha', 'alerts')
            region = table._get_cell_region(cell)
            self.assertLess(table.region.x + region.right, app.size.width)
            # A screen can be selected before its widgets mount and queue focus.
            async def click_while_mounting(target, selector, **kwargs):
                composing, release = asyncio.Event(), asyncio.Event()
                compose = target._compose

                async def delayed_compose(screen):
                    composing.set()
                    await release.wait()
                    await compose(screen)

                with patch.object(target, '_compose', delayed_compose):
                    click = asyncio.create_task(pilot.click(selector, **kwargs))
                    try:
                        await asyncio.wait_for(composing.wait(), timeout=12)
                        self.assertIsInstance(app.screen, target)
                        self.assertIsNone(app.focused)
                    finally:
                        release.set()
                        self.assertTrue(await click)

            def alerts_focused():
                return isinstance(app.screen, SandboxAlerts) and app.focused is not None

            await click_while_mounting(SandboxAlerts, '#sandboxes', offset=(region.x + 3, region.y))
            await wait_for(pilot, alerts_focused)
            self.assertIsInstance(app.screen, SandboxAlerts)
            self.assertEqual(len(app.screen.query('.sandbox-alert')), 2)
            descriptions = [str(widget.render()) for widget in app.screen.query('.sandbox-alert-description')]
            self.assertIn('Git over SSH is unavailable', descriptions[0])
            self.assertIn('Switching to FrostPi restarts the sandbox', descriptions[1])
            self.assertIn('workspace and saved chats', descriptions[1])
            self.assertEqual(app.focused.id, 'sandbox-alert-ssh-key-alert')
            await pilot.press('tab')
            self.assertEqual(app.focused.id, 'sandbox-alert-rebuild')
            await pilot.press('tab')
            self.assertEqual(app.focused.id, 'close-alerts')
            await click_while_mounting(SSHScreen, '#sandbox-alert-ssh-key-alert')
            await wait_for(pilot, lambda: app.focused is not None and app.focused.id == 'ssh-unlock')
            self.assertIs(app.focused, app.screen.query_one('#ssh-unlock', Button))
            await pilot.press('escape')
            await self.ready(app, pilot)
            table.move_cursor(row=cell.row, column=cell.column)
            table.focus()
            await pilot.press('enter')
            await wait_for(pilot, alerts_focused)
            upgrade = app.screen.query_one('#sandbox-alert-rebuild', Button)
            self.assertEqual(str(upgrade.label), 'Update to FrostPi…')
            await pilot.press('tab')
            self.assertIs(app.focused, upgrade)
            await pilot.press('enter')
            self.assertIn('Update alpha to FrostPi?', app.screen.message)
            self.assertEqual(app.focused.id, 'yes')
            await pilot.press('escape')
            table.move_cursor(row=1)
            await pilot.pause()
            self.assertEqual(table.get_cell('beta', 'alerts'), '')
            service.records[0]['ssh_key_state'] = 'loaded'
            app.poll_ssh_status()
            await self.ready(app, pilot)
            self.assertEqual(str(table.get_cell('alpha', 'alerts')).strip(), 'Alerts (1)')
            self.assertEqual(app.selected_name(), 'beta')
            self.assertEqual(service.calls, [])


    async def test_automatic_approval_default_and_human_fallback_selection(self):
        from textual.widgets import Select, Static, Collapsible
        from ai_sandbox_factory import settings_effects
        from unittest.mock import Mock
        service=FakeService(self.records);app=Cockpit(self.root,service)
        self.records[0]['config']['options'] = {
            'web_access': {'enabled': True, 'mode': 'brave', 'providers': {'brave': {'has_key': True}}},
        }
        service.search_status = Mock(return_value={'brave': False})
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            await pilot.click('#settings')
            menu = app.screen.query_one('#settings-actions', OptionList)
            labels = [str(menu.get_option_at_index(i).prompt).split(' · ', 1)[0]
                      for i in range(menu.option_count)]
            self.assertIn('Approvals & sandbox', labels)
            self.assertEqual(labels.count('Network and Web Search'), 1)
            self.assertNotIn('Web Search', labels)
            self.assertNotIn('Network mode', labels)
            self.assertNotIn('Configuration', labels)
            close = app.screen.query_one('#settings-back', Button)
            self.assertEqual(str(close.label), 'Close')
            self.assertIs(app.screen.get_widget_at(close.region.x, close.region.y)[0], close)
            menu.highlighted = labels.index('Approvals & sandbox')
            await pilot.press('enter')
            await pilot.pause()
            form = app.screen
            # The menu now opens the global workspace. Retain this detailed
            # approval-help regression on the focused form used by setup.
            from ai_sandbox_factory.settings_workspace_ui import SettingsWorkspace
            self.assertIsInstance(form, SettingsWorkspace)
            await app.pop_screen()
            await app.pop_screen()
            app.perform_action('approval-settings')
            await pilot.pause()
            form = app.screen
            choice=form.query_one('#approval',Select)
            self.assertIs(app.focused, form.query_one('#inner-sandbox', Checkbox))
            self.assertFalse(form.query_one('#agent-section', Collapsible).collapsed)
            self.assertFalse(form.query_one('#hosted-section', Collapsible).display)
            self.assertFalse(form.query_one('#network-search-section', Collapsible).display)
            self.assertEqual(choice.value,'automatic')
            self.assertEqual(len(form.query('#approval-help')), 0)
            self.assertIn('without asking you', str(form.query_one('#selected-approval-help', Static).render()))
            choice.value='assisted';await pilot.pause()
            self.assertIn('You can approve an action the reviewer rejects or leaves open',
                          str(form.query_one('#selected-approval-help', Static).render()))
            form.query_one('#explain-approval').scroll_visible(animate=False)
            await pilot.pause()
            await pilot.click('#explain-approval')
            await pilot.pause()
            help_box = app.screen.query_one('#approval-help')
            rows = list(help_box.query('.approval-mode-help'))
            self.assertEqual(len(rows), 4)
            self.assertIn('If the reviewer rejects an action',
                          str(rows[1].query_one('.approval-mode-description', Static).render()))
            help_box.focus()
            await pilot.press('end')
            await pilot.pause(0.35)
            self.assertLessEqual(list(help_box.query(Static))[-1].region.bottom, help_box.content_region.bottom)
            self.assertIn('Reopen Pi to use a new approval model.',
                          str(list(help_box.query(Static))[-1].render()))
            close = app.screen.query_one('#close-approval-help', Button)
            self.assertLess(close.region.bottom, app.size.height)
            self.assertIs(app.screen.get_widget_at(close.region.x, close.region.y)[0], close)
            await pilot.press('escape')
            await pilot.pause()
            self.assertIs(app.screen, form)
            self.assertEqual(choice.value, 'assisted')
            with patch('ai_sandbox_factory.sandbox.choose_engine', return_value='podman'):
                await pilot.click('#apply');await pilot.pause()
            self.assertIsInstance(app.screen, Confirm)
            await pilot.click('#yes')
            await self.ready(app, pilot)
            self.assertEqual(settings_effects.configuration_changes(form.draft, service.calls[0][2]),
                             ['Approvals & sandbox'])
            service.search_status.assert_not_called()
            self.assertEqual(app.screen.active_bindings['escape'].binding.description, 'Back')
            await pilot.press('escape')
            self.assertEqual(len(app.screen_stack), 1)


    async def test_recall_selection_is_saved_at_small_terminal(self):
        from textual.widgets import Select, Collapsible
        service=FakeService(self.records);app=Cockpit(self.root,service)
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot);await self.settings_page(app,pilot,action='agent-tools')
            form=app.screen
            form.query_one('#skills-section',Collapsible).collapsed=False
            choice=form.query_one('#compaction-recall',Select)
            self.assertEqual(choice.value,'lite')
            await pilot.pause();choice.focus();choice.scroll_visible(animate=False);await pilot.pause()
            await pilot.press('enter','down','enter');await pilot.pause()
            self.assertEqual(choice.value,'full')
            with patch('ai_sandbox_factory.sandbox.choose_engine',return_value='podman'):
                draft,_=form.collect()
            self.assertEqual(draft['options']['compaction_recall'],'full')
            choice.value='off'
            with patch('ai_sandbox_factory.sandbox.choose_engine',return_value='podman'):
                draft,_=form.collect()
            self.assertEqual(draft['options']['compaction_recall'],'off')

    async def test_package_install_at_small_terminal(self):
        service=FakeService(self.records);app=Cockpit(self.root,service)
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot);await pilot.click('#packages');await pilot.pause()
            await pilot.click('#package-install');await pilot.pause()
            app.screen.query_one('#package-name',Input).value='reporting'
            app.screen.query_one('#package-source',Input).value=str(self.root)
            app.screen.query_one('#package-subdir',Input).value='profiles/reporting'
            button=app.screen.query_one('#package-add',Button)
            button.scroll_visible(animate=False);await pilot.pause()
            self.assertTrue(await pilot.click('#package-add'))
            await self.ready(app,pilot)
            self.assertEqual(service.calls[-1],['profile','add','reporting',str(self.root),'--subdir','profiles/reporting'])
            self.assertIsInstance(app.screen,JobDetails)

    async def test_saved_unregistered_provider_remains_in_configuration(self):
        from ai_sandbox_factory import registry
        provider={'name':'company','settings':{'endpoint':'https://models.example.com/v1'},
                  'manifest':{'description':'Company models','settings':{'endpoint':{'type':'text','network':True},'key':{'type':'secret'}}}}
        self.records[0]['config']['model_providers']=[provider]
        service=FakeService(self.records);app=Cockpit(self.root,service)
        with patch.object(registry,'choices',side_effect=lambda kind:{'base':'Generic tools'} if kind=='profile' else {'local':'Local models'}):
            async with app.run_test(size=(80,24)) as pilot:
                await self.ready(app,pilot);await self.settings_page(app,pilot,action='models')
                await pilot.click('#model-sources');await pilot.pause()
                form=app.screen
                self.assertTrue(form.query_one('#source-company',Checkbox).value)
                self.assertEqual(form.query_one('#source-company-endpoint',Input).value,'https://models.example.com/v1')
                self.assertEqual(len(form.query('#source-company-key')),0)
                with patch('ai_sandbox_factory.sandbox.choose_engine',return_value='podman'):
                    draft,_=form.collect()
                self.assertEqual(draft['model_providers']['company'],provider['settings'])
                self.assertIn('models.example.com:443',draft['allowlist'])


    async def test_creation_provider_credentials_are_masked_and_separate_from_settings(self):
        from ai_sandbox_factory import registry
        from ai_sandbox_factory.sandbox_tui import preset
        info = {'description': 'Company models', 'network': ['models.example.com:443'],
                'settings': {'key': {'type': 'secret', 'label': 'Company API key'}},
                'inference': {'origin': 'https://models.example.com', 'auth': {'type': 'bearer'}}}
        resolve = registry.resolve
        for size in ((80, 24), (120, 40), (220, 50)):
            app = Cockpit(self.root, FakeService([]))
            with patch.object(registry, 'choices', side_effect=lambda kind: {'base': 'Generic tools'} if kind == 'profile' else {'company': 'Company models'}), \
                 patch.object(registry, 'manifest', return_value=info), \
                 patch.object(registry, 'resolve', side_effect=lambda kind, name: self.root if kind == 'provider' else resolve(kind, name)):
                async with app.run_test(size=size) as pilot:
                    await self.ready(app, pilot)
                    draft = preset('base', copy.deepcopy(DEFAULT_SETTINGS))
                    draft.update(name='new-project', workspace=str(self.root), model_providers={})
                    await app.push_screen(SettingsForm(draft))
                    await pilot.pause()
                    form = app.screen
                    field = form.query_one('#source-company-key', Input)
                    details = form.query_one('#source-details-company')
                    checkbox = form.query_one('#source-company', Checkbox)
                    label = str(checkbox.label)
                    self.assertTrue(field.password)
                    self.assertTrue(field.disabled)
                    self.assertFalse(details.display)
                    checkbox.value = True
                    await pilot.pause()
                    self.assertFalse(field.disabled)
                    self.assertTrue(details.display)
                    self.assertEqual(str(checkbox.label), label)
                    field.value = 'synthetic-secret'
                    field.focus(); field.scroll_visible(animate=False)
                    await pilot.pause()
                    with patch('ai_sandbox_factory.sandbox.choose_engine', return_value='podman'):
                        selected, _ = form.collect()
                    self.assertEqual(selected['_provider_keys'], {'company': 'synthetic-secret'})
                    self.assertNotIn('synthetic-secret', json.dumps(selected['model_providers']))
                    self.assertNotIn('synthetic-secret', json.dumps(selected['options']))
                    field.value = 'synthetic\0secret'
                    await pilot.pause()
                    with self.assertRaisesRegex(ValueError, 'single-line'):
                        form.collect()
                    await pilot.pause()
                    self.assertIs(app.focused, field)
                    self.assertTrue(form.query_one('#source-company-key-error').display)
                    self.assertLessEqual(form.query_one('#source-company-key-error').region.bottom,
                                         form.query_one('.wizard-actions').region.y)
                    checkbox.value = False
                    await pilot.pause()
                    self.assertTrue(field.disabled)
                    self.assertFalse(details.display)
                    self.assertEqual(str(checkbox.label), label)
                    self.assertFalse(form.query_one('#source-company-key-error').display)
                    with patch('ai_sandbox_factory.sandbox.choose_engine', return_value='podman'):
                        selected, _ = form.collect()
                    self.assertEqual(selected['_provider_keys'], {})
                    await app.pop_screen()
                    await app.push_screen(SettingsForm(draft, defaults=True))
                    await pilot.pause()
                    self.assertFalse(app.screen.query('#source-company-key'))


class WebAccessUITests(unittest.TestCase):
    setUpClass = classmethod(TUITests.setUpClass.__func__)
    tearDownClass = classmethod(TUITests.tearDownClass.__func__)
    _callTestMethod = TUITests._callTestMethod
    setUp = TUITests.setUp
    tearDown = TUITests.tearDown
    ready = TUITests.ready

    async def test_full_defaults_entry_rejects_stale_save_and_keeps_the_form(self):
        from ai_sandbox_factory import operations
        from ai_sandbox_factory.sandbox_tui import WebAccessForm
        from tui_geometry import settle_capture
        operations.save_defaults({'memory':'12g'})
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            app.perform_action('defaults')
            await self.ready(app, pilot)
            form = app.screen
            self.assertIsInstance(form, SettingsForm)
            self.assertTrue(form.defaults_mode)
            self.assertEqual(form.query_one('#memory', Input).value, '12g')
            form.query_one('#memory', Input).value = '16g'
            operations.save_defaults({'memory':'24g'})
            before = operations.defaults_path().read_bytes()
            await settle_capture(pilot, form)
            self.assertTrue(await pilot.click('#apply'))
            await pilot.pause()
            self.assertIn('changed after review', str(form.query_one('#form-error').render()))
            self.assertIs(app.screen, form)
            self.assertEqual(form.query_one('#memory', Input).value, '16g')
            self.assertEqual(operations.defaults_path().read_bytes(), before)
            # A fresh form saves through the same public entry point.
            await app.pop_screen()
            app.perform_action('defaults')
            await self.ready(app, pilot)
            fresh = app.screen
            self.assertEqual(fresh.query_one('#memory', Input).value, '24g')
            fresh.query_one('#memory', Input).value = '16g'
            await settle_capture(pilot, fresh)
            with patch.object(app, 'check_dependencies', autospec=True):
                self.assertTrue(await pilot.click('#apply'))
                await pilot.pause()
            self.assertNotIn(fresh, app.screen_stack)
            self.assertEqual(operations.load_defaults()['memory'], '16g')

    async def test_web_settings_keep_key_out_of_saved_options(self):
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, SearchProviderDialog, preset
        from textual.widgets import Select
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            draft = preset('base', DEFAULT_SETTINGS)
            draft.update(name='web', workspace=str(self.root), local_model_ports=None)
            app.push_screen(SettingsForm(draft))
            await pilot.pause()
            form = app.screen
            web = form.query_one(WebAccessForm)
            web.query_one('#web-enabled', Checkbox).value = True
            web.query_one('#web-add', Button).press()
            await pilot.pause()
            self.assertIsInstance(app.screen, SearchProviderDialog)
            app.screen.query_one('#search-provider-name', Select).value = 'brave'
            await pilot.pause()
            app.screen.query_one('#search-key', Input).value = 'synthetic-test-key'
            app.screen.query_one('#search-save', Button).press()
            await pilot.pause()
            value, keys = form.collect()
            self.assertEqual(keys, {'brave': 'synthetic-test-key'})
            self.assertNotIn('synthetic-test-key', json.dumps(value))
            self.assertEqual(value['options']['web_access']['mode'], 'auto')
            self.assertTrue(value['options']['web_access']['providers']['brave']['has_key'])
            web.query_one('#web-mode', Select).value = 'brave'
            await pilot.pause()
            web.query_one('#web-edit-brave', Button).press()
            await pilot.pause()
            app.screen.query_one('#search-remove', Button).press()
            await pilot.pause()
            self.assertIsInstance(app.screen, SearchProviderDialog)
            self.assertIn('Choose another search mode', str(app.screen.query_one('#search-provider-error').render()))
            # Remove a key explicitly; an inactive selected provider cannot be applied.
            app.screen.query_one('#search-remove-key', Checkbox).value = True
            app.screen.query_one('#search-save', Button).press()
            await pilot.pause()
            with self.assertRaisesRegex(ValueError, 'Configure a search provider'):
                form.collect()
            web.query_one('#web-mode', Select).value = 'auto'
            await pilot.pause()
            value, keys = form.collect()
            self.assertEqual(keys, {'brave': ''})
            self.assertFalse(value['options']['web_access']['providers']['brave']['has_key'])
            web.query_one('#web-add', Button).press()
            await pilot.pause()
            app.screen.query_one('#search-provider-name', Select).value = 'searxng'
            await pilot.pause()
            self.assertFalse(app.screen.query_one('#search-key-field').display)
            app.screen.query_one('#search-endpoint', Input).value = 'https://search.example.net'
            app.screen.query_one('#search-save', Button).press()
            await pilot.pause()
            value, _ = form.collect()
            self.assertEqual(value['options']['web_access']['providers']['searxng']['endpoint'], 'https://search.example.net')

    async def test_save_web_defaults_preserves_other_defaults_and_keys_stay_private(self):
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, preset
        from textual.widgets import Select
        app = Cockpit(self.root, FakeService([]))
        with patch('ai_sandbox_factory.operations.defaults_path', return_value=self.root / 'cockpit.json'):
            async with app.run_test(size=(80,24)) as pilot:
                await self.ready(app, pilot)
                draft = preset('base', DEFAULT_SETTINGS)
                draft.update(name='web', workspace=str(self.root), local_model_ports=None)
                app.push_screen(SettingsForm(draft))
                await pilot.pause()
                web = app.screen.query_one(WebAccessForm)
                web.query_one('#web-enabled', Checkbox).value = True
                await web.provider_saved(('brave', {'endpoint': '', 'model': '', 'has_key': True}, 'test-default-brave'))
                web.query_one('#web-save-defaults', Button).press()
                await pilot.pause()
                saved = json.loads((self.root / 'cockpit.json').read_text())
                self.assertEqual(saved['memory'], DEFAULT_SETTINGS['memory'])
                self.assertNotIn('test-default-brave', json.dumps(saved))
                keyfile = self.root / 'web-access-keys.json'
                self.assertEqual(keyfile.stat().st_mode & 0o777, 0o600)
                self.assertEqual(json.loads(keyfile.read_text())['brave']['key'], 'test-default-brave')
                self.assertTrue(app.defaults['options']['web_access']['providers']['brave']['has_key'])

    async def test_web_defaults_repeated_saves_bind_the_mounted_baseline_and_keep_a_stale_draft(self):
        from ai_sandbox_factory import operations
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, preset
        from textual.widgets import Select
        from tui_geometry import settle_capture
        operations.save_web_defaults({'enabled':True, 'providers':{'brave':{}}}, {'brave':'synthetic-initial'})
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            draft = preset('base', operations.load_defaults())
            draft.update(name='web', workspace=str(self.root), local_model_ports=None)
            await app.push_screen(SettingsForm(draft))
            await self.ready(app, pilot)
            web = app.screen.query_one(WebAccessForm)
            button = web.query_one('#web-save-defaults', Button)
            for ancestor in button.ancestors:
                if isinstance(ancestor, Collapsible):
                    ancestor.collapsed = False
            await settle_capture(pilot, app.screen)
            for mode in ('brave', 'auto'):
                self.assertNotEqual(web.query_one('#web-mode', Select).value, mode)
                web.query_one('#web-mode', Select).value = mode
                await settle_capture(pilot, app.screen)
                button.scroll_visible(animate=False, immediate=True)
                await settle_scroll(pilot, button, app.screen.query_one('.form'))
                with patch.object(app, 'notify', wraps=app.notify) as notice:
                    self.assertTrue(await pilot.click('#web-save-defaults'))
                    await pilot.pause()
                    self.assertTrue(any('defaults saved' in str(call.args[0]) for call in notice.call_args_list))
                self.assertEqual(operations.load_defaults()['options']['web_access']['mode'], mode)
                self.assertEqual(web._default_search_receipt, operations.defaults_snapshot()['receipt'])
            mounted = web._default_search_receipt.copy()
            operations.save_web_defaults({'enabled':True, 'providers':{'brave':{}}}, {'brave':'synthetic-rotated'})
            current = operations.defaults_path().read_bytes(), operations.search_keys_path().read_bytes()
            web.query_one('#web-mode', Select).value = 'brave'
            await settle_capture(pilot, app.screen)
            button.scroll_visible(animate=False, immediate=True)
            await settle_scroll(pilot, button, app.screen.query_one('.form'))
            with patch.object(app, 'notify', wraps=app.notify) as notice:
                self.assertTrue(await pilot.click('#web-save-defaults'))
                await pilot.pause()
                self.assertTrue(any('changed after review' in str(call.args[0]) for call in notice.call_args_list))
            self.assertEqual((operations.defaults_path().read_bytes(), operations.search_keys_path().read_bytes()), current)
            self.assertEqual(web._default_search_receipt, mounted)
            self.assertEqual(web.keys['brave'], 'synthetic-initial')
            self.assertEqual(web.query_one('#web-mode', Select).value, 'brave')

    async def test_web_defaults_queued_action_cannot_save_from_covered_or_popped_form(self):
        from textual.screen import Screen
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, preset
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            draft = preset('base', DEFAULT_SETTINGS)
            draft.update(name='web', workspace=str(self.root), local_model_ports=None)
            form = SettingsForm(draft)
            await app.push_screen(form)
            await self.ready(app, pilot)
            web = form.query_one(WebAccessForm)
            button = web.query_one('#web-save-defaults', Button)
            await app.push_screen(Screen())
            await pilot.pause()
            with patch('ai_sandbox_factory.sandbox_tui.save_web_defaults', autospec=True) as save:
                await web.edit_provider(Button.Pressed(button))
                save.assert_not_called()
            await app.pop_screen()
            removed = app.pop_screen()
            self.assertNotIn(form, app.screen_stack)
            self.assertTrue(button.is_attached, 'fixture missed delivery before child removal')
            with patch('ai_sandbox_factory.sandbox_tui.save_web_defaults', autospec=True) as save:
                await web.edit_provider(Button.Pressed(button))
                save.assert_not_called()
            await removed

    async def test_unused_workstation_keys_do_not_break_editing_or_copied_forms(self):
        from ai_sandbox_factory import operations
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, preset
        from tui_geometry import settle_capture
        keyfile = operations.search_keys_path()
        keyfile.write_text('malformed synthetic key file')
        for editing, permissions in ((True, 0o600), (False, 0o600), (True, 0o644), (False, 0o644)):
            with self.subTest(editing=editing, permissions=permissions):
                keyfile.write_text('malformed synthetic key file')
                keyfile.chmod(permissions)
                app = Cockpit(self.root, FakeService([]))
                async with app.run_test(size=(80,24)) as pilot:
                    await self.ready(app, pilot)
                    draft = preset('base', DEFAULT_SETTINGS)
                    draft.update(name='web', workspace=str(self.root), local_model_ports=None)
                    draft['options']['web_access'] = {'enabled':True, 'providers':{'exa':{}}}
                    form = SettingsForm(draft, editing=editing, search_keys={} if not editing else None)
                    await app.push_screen(form)
                    await self.ready(app, pilot)
                    web = form.query_one(WebAccessForm)
                    self.assertEqual(web.keys, {})
                    self.assertIn('exa', web.providers)
                    button = web.query_one('#web-save-defaults', Button)
                    for ancestor in button.ancestors:
                        if isinstance(ancestor, Collapsible):
                            ancestor.collapsed = False
                    await settle_capture(pilot, form)
                    button.scroll_visible(animate=False, immediate=True)
                    await settle_scroll(pilot, button, form.query_one('.form'))
                    with patch.object(app, 'notify', wraps=app.notify) as notice:
                        self.assertTrue(await pilot.click('#web-save-defaults'))
                        await pilot.pause()
                    self.assertTrue(any(call.kwargs.get('severity') == 'error' for call in notice.call_args_list))
                    self.assertEqual(keyfile.read_text(), 'malformed synthetic key file')
                    self.assertIn(form, app.screen_stack)
                    self.assertIn('exa', web.providers)

    async def test_defaults_save_rechecks_ownership_after_private_key_lookup(self):
        from textual.screen import Screen
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, preset
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            for removed in (False, True):
                draft = preset('base', DEFAULT_SETTINGS)
                draft.update(name='web', workspace=str(self.root), local_model_ports=None)
                form = SettingsForm(draft)
                await app.push_screen(form)
                await self.ready(app, pilot)
                web = form.query_one(WebAccessForm)
                button = web.query_one('#web-save-defaults', Button)
                entered, release = asyncio.Event(), asyncio.Event()
                async def selection():
                    entered.set()
                    await release.wait()
                    return web.value, {}
                with patch.object(web, 'defaults_selection', side_effect=selection), \
                        patch('ai_sandbox_factory.sandbox_tui.save_web_defaults', autospec=True) as save:
                    task = asyncio.create_task(web.edit_provider(Button.Pressed(button)))
                    try:
                        await asyncio.wait_for(entered.wait(), 10)
                        if removed:
                            await app.pop_screen()
                        else:
                            await app.push_screen(Screen())
                        release.set()
                        await asyncio.wait_for(task, 10)
                        save.assert_not_called()
                    finally:
                        release.set()
                        await task
                if not removed:
                    await app.pop_screen()
                    await app.pop_screen()

    async def test_copy_search_settings_without_keys_does_not_use_default_keys(self):
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, CopyWebAccess, preset
        from ai_sandbox_factory import web_access
        source = self.records[0]
        source['config']['options'] = {'web_access': {'enabled': True, 'mode': 'auto',
            'providers': {'exa': {}, 'brave': {'has_key': True}}}}
        defaults = web_access.settings(source['config']['options']['web_access'])
        web_access.save_keys(self.root/'web-access-keys.json', defaults, {'brave': 'default-key'})
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            draft = preset('base', DEFAULT_SETTINGS)
            draft['options']['web_access'] = defaults
            draft.update(name='new', workspace=str(self.root), local_model_ports=None)
            app.push_screen(SettingsForm(draft))
            await pilot.pause()
            form = app.screen
            web = form.query_one(WebAccessForm)
            self.assertEqual(web.keys['brave'], 'default-key')
            web.query_one('#web-copy', Button).press()
            await pilot.pause()
            self.assertIsInstance(app.screen, CopyWebAccess)
            app.screen.query_one('#copy-web-keys', Checkbox).value = False
            app.screen.query_one('#copy-web-apply', Button).press()
            await pilot.pause()
            value, keys = form.collect()
            self.assertEqual(keys['brave'], '')
            self.assertFalse(value['options']['web_access']['providers']['brave']['has_key'])
            self.assertNotIn('default-key', str(keys))
            self.assertTrue(source['config']['options']['web_access']['providers']['brave']['has_key'])
            source['dev'] = 'exited'
            web.query_one('#web-copy', Button).press()
            await pilot.pause()
            # Inventory is a snapshot; use its displayed state when selecting the source.
            app.screen.records['alpha']['dev'] = 'exited'
            app.screen.source_changed()
            self.assertTrue(app.screen.query_one('#copy-web-keys', Checkbox).disabled)
            self.assertFalse(app.screen.query_one('#copy-web-keys', Checkbox).value)

    async def test_edit_copy_without_keys_keeps_matching_target_key(self):
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, preset
        from ai_sandbox_factory import web_access
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            draft = preset('base', DEFAULT_SETTINGS)
            draft.update(name='alpha', workspace=str(self.root), local_model_ports=None)
            draft['options']['web_access'] = {'enabled': True, 'mode': 'auto', 'providers': {'exa': {}, 'brave': {'has_key': True}}}
            app.push_screen(SettingsForm(draft, editing=True))
            await pilot.pause()
            web = app.screen.query_one(WebAccessForm)
            copied = web_access.settings({'enabled': True, 'providers': {'exa': {}, 'brave': {}}})
            await web.copied((copied, None))
            value, keys = app.screen.collect()
            self.assertTrue(value['options']['web_access']['providers']['brave']['has_key'])
            self.assertNotIn('brave', keys)  # No key replacement or deletion queued.

    async def test_missing_runtime_key_is_not_displayed_as_configured(self):
        from ai_sandbox_factory.sandbox_tui import WebAccessForm, preset
        service = FakeService(self.records)
        service.search_status = lambda name: {'exa': False, 'brave': False}
        app = Cockpit(self.root, service)
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app, pilot)
            draft = preset('base', DEFAULT_SETTINGS)
            draft.update(name='alpha', workspace=str(self.root), local_model_ports=None)
            draft['options']['web_access'] = {'enabled': True, 'providers': {'exa': {}, 'brave': {'has_key': True}}}
            app.push_screen(SettingsForm(draft, editing=True))
            await pilot.pause(); await app.workers.wait_for_complete(); await pilot.pause()
            web = app.screen.query_one(WebAccessForm)
            self.assertFalse(web.providers['brave']['has_key'])

    async def test_bundled_curlie_selection_reaches_cli_without_download(self):
        from ai_sandbox_factory import curlie_catalog
        app = Cockpit(self.root, FakeService(self.records))
        with patch.object(curlie_catalog, 'cached_metadata', return_value=None):
            async with app.run_test(size=(80, 24)) as pilot:
                await self.ready(app, pilot)
                app.perform_action('network-settings')
                await pilot.pause()
                app.screen.query_one('#category-curlie-health', Checkbox).value = True
                await pilot.pause()
                self.assertIn('No download is needed', app.screen.query_one('#curlie-status', Static).render().plain)
                self.assertIn('CC BY 3.0', app.screen.query_one('#curlie-credit', Static).render().plain)
                self.assertFalse(app.screen.query_one('#curlie-download-notice').display)
                app.screen.query_one('#apply', Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertEqual(app.service.calls[-1][-2:], ['--curlie-list', curlie_catalog.metadata()['revision']])

    async def test_network_category_selection_reaches_cli(self):
        app = Cockpit(self.root, FakeService(self.records))
        with patch('ai_sandbox_factory.curlie_catalog.metadata', return_value=None):
            async with app.run_test(size=(80,24)) as pilot:
                await self.ready(app, pilot)
                app.perform_action('network-settings')
                await pilot.pause()
                app.screen.query_one('#category-ut1-press', Checkbox).value = True
                app.screen.query_one('#category-curlie-health', Checkbox).value = True
                await pilot.pause()
                sources = app.screen.query_one('#website-category-sources', Static).render().plain
                self.assertIn('V2Fly, UT1 Toulouse and Curlie with lists curated by Factory', sources)
                topics = app.screen.query_one('#website-topic-sources', Static).render().plain
                self.assertIn('News and press combines UT1 Toulouse and Curlie.', topics)
                self.assertIn('The other topics use Curlie.', topics)
                self.assertIn('downloads when you apply these settings',
                              app.screen.query_one('#curlie-status', Static).render().plain)
                self.assertIn('about 180 MB', app.screen.query_one('#curlie-download-notice').render().plain)
                actions = app.screen.query_one('.settings-actions').content_region
                self.assertTrue(actions.contains_region(app.screen.query_one('#apply').region))
                app.screen.query_one('#apply', Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertEqual(app.service.calls[-1][-3:], ['--website-groups', 'ut1-press', 'curlie-health'])

    async def test_curlie_refresh_and_apply_are_separate_choices(self):
        from ai_sandbox_factory.sandbox_tui import Confirm, WebsiteGroups
        old = {'revision': 'a' * 32, 'downloaded_at': 1700000000}
        latest = {'revision': 'b' * 32, 'downloaded_at': 1700000100}
        self.records[0]['config']['options'] = {'website_groups': ['ut1-press']}
        self.records[0]['config']['website_groups'] = {'ut1-press': {'curlie_download': old}}
        app = Cockpit(self.root, FakeService(self.records))
        started, release = Event(), Event()

        def check():
            started.set()
            release.wait(10)
            return {'size': '179000000'}

        with patch('ai_sandbox_factory.curlie_catalog.metadata', return_value=old), \
             patch('ai_sandbox_factory.curlie_catalog.check', side_effect=check) as lookup, \
             patch('ai_sandbox_factory.curlie_catalog.refresh', return_value=latest) as refresh:
            async with app.run_test(size=(80,24)) as pilot:
                await self.ready(app, pilot)
                app.perform_action('network-settings')
                await pilot.pause()
                form = app.screen.query_one(WebsiteGroups)
                self.assertIsNone(form.curlie_revision())
                button = form.query_one('#refresh-curlie', Button)
                button.post_message(Button.Pressed(button))
                button.post_message(Button.Pressed(button))
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 10))
                    await pilot.pause()
                    self.assertTrue(button.disabled)
                    self.assertEqual(str(button.label), 'Checking…')
                    lookup.assert_called_once_with()
                finally:
                    release.set()
                await app.workers.wait_for_complete()
                self.assertIsInstance(app.screen, Confirm)
                lookup.assert_called_once_with()
                self.assertIn('179 MB', app.screen.message)
                refresh.assert_not_called()
                app.screen.query_one('#yes', Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                refresh.assert_called_once()
                self.assertIsNone(form.curlie_revision())
                self.assertTrue(form.query_one('#use-newer-curlie-setting').display)
                form.query_one('#use-newer-curlie', Checkbox).value = True
                await pilot.pause()
                app.screen.query_one('#apply', Button).press()
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertEqual(app.service.calls[-1][-2:], ['--curlie-list', latest['revision']])

    async def test_allow_all_is_scoped_and_saves_explicit_categories(self):
        from ai_sandbox_factory.sandbox_tui import WebsiteGroups, network_groups
        from textual.widgets import Label
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            record = copy.deepcopy(self.records[0])
            record['config']['options'] = {'website_groups': ['dev-python']}
            app.perform_action('network-settings', record=record)
            await pilot.pause()
            app.screen.query_one('#network-section', Collapsible).collapsed = False
            groups = app.screen.query_one(WebsiteGroups)
            groups.query_one(Collapsible).collapsed = False
            await pilot.pause()

            async def toggle(control):
                control.focus()
                await pilot.press('space')
                await pilot.pause()

            developers = groups.query_one('#category-all-dev', Checkbox)
            marketplace = groups.query_one('#category-dev-vscode-extensions', Checkbox)
            label = developers.label
            self.assertEqual(label.plain, 'Allow all')
            self.assertEqual([heading.query_one(Label).render().plain
                              for heading in groups.query('.website-category-heading')],
                             ['Developer services', 'Hermes', 'Authentication', 'Topics'])
            self.assertEqual([item.label.plain for item in
                              groups.query('#website-category-auth .website-category-member')],
                             ['Microsoft Entra / Microsoft 365', 'Google sign-in', 'Gmail',
                              'GitHub sign-in', 'Facebook and Meta sign-in'])
            for heading in groups.query('.website-category-heading'):
                title = heading.query_one(Label)
                control = heading.query_one(Checkbox)
                self.assertEqual(title.region.y, control.region.y)
                self.assertGreaterEqual(control.region.x - title.region.x - len(title.render().plain), 2)
                self.assertLessEqual(control.region.right, heading.region.right)
            developer_names = [name for name in network_groups.catalog() if name.startswith('dev-')]
            self.assertFalse(developers.value)
            self.assertEqual(groups.selected(), ['dev-python'])
            await toggle(developers)
            self.assertTrue(developers.value)
            self.assertEqual(developers.label, label)
            self.assertEqual(groups.selected(), developer_names)
            await toggle(marketplace)
            self.assertFalse(developers.value)
            self.assertEqual(groups.selected(), [name for name in developer_names if name != 'dev-vscode-extensions'])
            await toggle(marketplace)
            self.assertTrue(developers.value)

            for prefix, sources in [('hermes', ('hermes-',)), ('auth', ('auth-',)), ('ut1', ('ut1-', 'curlie-'))]:
                control = groups.query_one(f'#category-all-{prefix}', Checkbox)
                names = [name for name in network_groups.catalog() if name.startswith(sources)]
                await toggle(control)
                self.assertEqual(set(groups.selected()), set(developer_names + names))
                await toggle(control)
                self.assertEqual(groups.selected(), developer_names)

            await toggle(developers)
            self.assertEqual(groups.selected(), [])
            hermes = groups.query_one('#category-hermes-marketplace', Checkbox)
            clawhub = groups.query_one('#category-hermes-clawhub', Checkbox)
            await toggle(hermes)
            self.assertEqual(groups.selected(), ['hermes-marketplace'])
            self.assertFalse(clawhub.value)
            await toggle(clawhub)
            self.assertTrue(groups.query_one('#category-all-hermes', Checkbox).value)
            await toggle(groups.query_one('#category-all-hermes', Checkbox))
            self.assertEqual(groups.selected(), [])
            await toggle(marketplace)
            await toggle(groups.query_one('#category-auth-google', Checkbox))
            self.assertFalse(groups.query_one('#category-auth-gmail', Checkbox).value)
            self.assertFalse(groups.query_one('#category-all-auth', Checkbox).value)
            rules = app.screen.query_one('#allowlist', TextArea)
            rules.load_text('bad-host')
            await pilot.pause()
            app.screen.query_one('#apply', Button).press()
            await pilot.pause()
            self.assertTrue(rules.has_class('-invalid'))
            self.assertIn('Line 1:', app.screen.query_one('#network-error').render().plain)
            rules.load_text('example.com:443')
            await pilot.pause()
            self.assertFalse(rules.has_class('-invalid'))
            self.assertFalse(app.screen.query_one('#network-error').display)
            app.screen.query_one('#apply', Button).press()
            await pilot.pause()
            await app.workers.wait_for_complete()
            self.assertEqual(app.service.calls[-1][-3:], ['--website-groups', 'auth-google', 'dev-vscode-extensions'])

    async def test_microsoft_auth_category_can_be_selected_and_removed(self):
        for initial in (False, True):
            app = Cockpit(self.root, FakeService(self.records))
            async with app.run_test(size=(80,24)) as pilot:
                await self.ready(app, pilot)
                record = copy.deepcopy(self.records[0])
                record['config']['options'] = {'website_groups': ['auth-microsoft'] if initial else []}
                app.perform_action('network-settings', record=record)
                await pilot.pause()
                checkbox = app.screen.query_one('#category-auth-microsoft', Checkbox)
                self.assertEqual(checkbox.value, initial)
                checkbox.value = not initial
                app.screen.query_one('#apply', Button).press()
                await pilot.pause();await app.workers.wait_for_complete()
                expected = ['--website-groups'] + ([] if initial else ['auth-microsoft'])
                self.assertEqual(app.service.calls[-1][-len(expected):], expected)

if __name__ == '__main__':
    unittest.main()

class DashboardActivityTests(unittest.TestCase):
    setUpClass = classmethod(TUITests.setUpClass.__func__)
    tearDownClass = classmethod(TUITests.tearDownClass.__func__)
    _callTestMethod = TUITests._callTestMethod
    setUp = TUITests.setUp
    tearDown = TUITests.tearDown
    ready = TUITests.ready

    async def test_actions_ignore_selection_from_previous_menu_page(self):
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            chosen = []
            menu = MoreActions(self.records[0])
            await app.push_screen(menu, chosen.append)
            options = menu.query_one(OptionList)
            for index in (next(i for i, (_, action) in enumerate(menu.actions) if action == 'diagnostics'),
                          len(menu.actions) - 1):
                menu.post_message(OptionList.OptionSelected(options, options.get_option_at_index(index), index))
            await pilot.pause()
            self.assertIs(app.screen, menu)
            self.assertEqual(menu.page, 'diagnostics')
            self.assertEqual(chosen, [])
            await pilot.press('enter')
            self.assertEqual(chosen, ['containers'])

    async def test_superseded_inventory_failure_cannot_overwrite_current_state(self):
        service = FakeService(self.records)
        app = Cockpit(self.root, service)
        old_started, release_old, old_finished = Event(), Event(), Event()

        def fail_old():
            old_started.set()
            release_old.wait(10)
            raise ValueError('Obsolete inventory error')

        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            feedback = app.query_one('#home-error')
            finish_inventory = app.finish_inventory
            responses = iter((fail_old, lambda: self.records[:1],
                              lambda: self.records[:1]))

            def inventory():
                return next(responses)()

            def finish(*args, **kwargs):
                finish_inventory(*args, **kwargs)
                if kwargs.get('error') == 'Obsolete inventory error':
                    old_finished.set()

            with patch.object(service, 'inventory', side_effect=inventory), \
                 patch.object(app, 'finish_inventory', side_effect=finish):
                try:
                    app.refresh_inventory()
                    self.assertTrue(await asyncio.to_thread(old_started.wait, 10))
                    await app.refresh_inventory().wait()
                    release_old.set()
                    self.assertTrue(await asyncio.to_thread(old_finished.wait, 10))
                    self.assertEqual(app.records, self.records[:1])
                    self.assertFalse(feedback.display)
                    with patch.object(service, 'inventory', side_effect=ValueError('Current inventory error')):
                        await app.refresh_inventory().wait()
                    self.assertIn('Current inventory error', str(feedback.render()))
                    await app.refresh_inventory(only_if_changed=True).wait()
                    self.assertFalse(feedback.display)
                finally:
                    release_old.set()

    async def test_dashboard_ignores_highlight_from_removed_table(self):
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            table = app.query_one(SandboxTable)
            coordinate = table.cursor_coordinate
            event = table.CellHighlighted(table, table.get_cell_at(coordinate),
                                          coordinate, table.coordinate_to_cell_key(coordinate))
            await table.remove()
            app.post_message(event)
            await pilot.pause()
            await app.query_one('#application-update').remove()
            app.show_update('2099.1.1.1')
            self.assertIsNone(app.available_version)

    async def test_dashboard_focus_cues_are_distinct_from_action_fill(self):
        app = Cockpit(self.root, FakeService(self.records))
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            table = app.query_one(SandboxTable)

            def cell_style(name, column, label):
                region = table._get_cell_region(table.get_cell_coordinate(name, column))
                line = table.render_line(region.y).crop(region.x, region.right)
                return next(segment.style for segment in line if segment.text.strip() == label)

            selected = app.selected_name()
            unfocused_name = cell_style(selected, 'name', selected)
            self.assertTrue(unfocused_name.bold)
            self.assertFalse(unfocused_name.underline)

            table.focus()
            await pilot.pause()
            name = cell_style(selected, 'name', selected)
            action = cell_style(selected, 'open', 'Open')
            self.assertNotEqual(name.bgcolor, action.bgcolor)
            self.assertNotEqual(unfocused_name.bgcolor, action.bgcolor)
            self.assertTrue(name.underline)
            self.assertFalse(action.underline)

            await pilot.press('right')
            focused_action = cell_style(selected, 'open', 'Open')
            self.assertEqual(focused_action.bgcolor, action.bgcolor)
            self.assertTrue(focused_action.underline)
            self.assertTrue(focused_action.meta['sandbox_action'])

            other = 'beta' if selected == 'alpha' else 'alpha'
            resting = cell_style(other, 'name', other)
            region = table._get_cell_region(table.get_cell_coordinate(other, 'name'))
            await pilot.hover(table, offset=(region.x + 2, region.y))
            hovered = cell_style(other, 'name', other)
            self.assertNotEqual(hovered.bgcolor, resting.bgcolor)
            self.assertFalse(hovered.underline)
            self.assertEqual(app.selected_name(), selected)

    async def test_dashboard_filters_share_a_single_control_row(self):
        from textual.widgets import Select
        for size in ((80, 24), (120, 40), (220, 50)):
            app = Cockpit(self.root, FakeService(self.records))
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                search = app.query_one('#search', Input)
                check_table_layout(app.screen)
                table = app.query_one(DataTable)
                row_backgrounds = {
                    segment.style.bgcolor
                    for name in ('alpha', 'beta')
                    for segment in table.render_line(table._get_row_region(table.get_row_index(name)).y)
                    if segment.text.strip() == 'Running'
                }
                self.assertEqual(len(row_backgrounds), 1)
                self.assertNotIn(table.rich_style.bgcolor, row_backgrounds)
                field = app.query_one('#sort-field', Select)
                direction = app.query_one('#sort-direction', Button)
                self.assertEqual(search.region.y - app.query_one('#dashboard-search Label').region.bottom, 1)
                self.assertEqual(field.region.y - app.query_one('#sandbox-sort Label').region.bottom, 1)
                self.assertEqual({widget.region.height for widget in (search, field, direction)}, {1})
                self.assertEqual({widget.region.y for widget in (search, field, direction)}, {search.region.y})
                self.assertEqual(field.region.x - search.region.right, 2)
                self.assertEqual(direction.region.x - field.region.right, 2)
                self.assertEqual(direction.region.right, app.query_one('#packages', Button).region.right)
                current = field.query_one('SelectCurrent')
                normal_background = current.styles.background
                field.focus()
                await pilot.pause()
                self.assertNotEqual(current.styles.background, normal_background)
                await pilot.click('#sort-field')
                self.assertTrue(field.expanded)
                await pilot.press('escape')
                self.assertFalse(field.expanded)

    async def test_timestamp_sorting_search_and_selection(self):
        self.records[0]['activity']={'created':'2026-11-13T12:00:00+00:00','started':'2026-11-14T10:00:00+00:00','edited':None}
        self.records[1]['activity']={'created':'2026-11-14T12:00:00+00:00','started':'2026-11-14T11:00:00+00:00','edited':'2026-11-14T12:30:00+00:00'}
        app=Cockpit(self.root,FakeService(self.records))
        from textual.widgets import Select
        async with app.run_test(size=(80,24)) as pilot:
            await self.ready(app,pilot)
            table=app.query_one('#sandboxes',DataTable)
            self.assertEqual(str(table.get_row_at(0)[0]).strip(),'beta')
            selected=app.selected_name()
            await pilot.click('#sort-direction');await pilot.pause()
            self.assertEqual(str(table.get_row_at(0)[0]).strip(),'alpha')
            self.assertEqual(app.selected_name(),selected)
            app.query_one('#sort-field',Select).value='edited';await pilot.pause()
            self.assertEqual(str(table.get_row_at(0)[0]).strip(),'beta')
            await pilot.click('#sort-direction');await pilot.pause()
            self.assertEqual(str(table.get_row_at(0)[0]).strip(),'beta') # unknown stays last
            app.query_one('#search',Input).value='alpha';await pilot.pause()
            self.assertEqual(table.row_count,1);self.assertEqual(str(table.get_row_at(0)[0]).strip(),'alpha')
            self.assertLess(app.query_one('#more').region.bottom,24)

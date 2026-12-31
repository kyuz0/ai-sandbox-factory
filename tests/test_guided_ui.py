"""Rendered New sandbox flows. The real engine path is tests/tui_lifecycle.py --guided."""
from contextlib import asynccontextmanager
import asyncio
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from textual.widgets import Button, Input, OptionList, Select

from ai_sandbox_factory import registry, simple_setup
from ai_sandbox_factory.models_ui import ModelDialog, ProviderDialog
from ai_sandbox_factory.sandbox_tui import Cockpit, Confirm, DEFAULT_SETTINGS, NewSandbox, SettingsForm
from ai_sandbox_factory.tui_widgets import Checkbox
from test_sandbox_jobs import wait_for
from test_tui import FakeService
from tui_geometry import check_checkbox_alignment, check_dropdown_layout, check_input_layout, settle_scroll


NEWS = {'ut1-press', 'curlie-reference', 'curlie-science'}
DEVELOPER = {'dev-github', 'dev-python', 'dev-npmjs', 'dev-rust', 'dev-readthedocs', 'dev-docker'}


class GuidedUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = asyncio.Runner()
        cls.addClassCleanup(cls.runner.close)

    def _callTestMethod(self, method):
        self.runner.run(method())

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='factory-simple-')))
        self.state = self.home / 'state'
        self.name = 'simple-' + uuid4().hex[:8]
        self.enterContext(patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.home/'registry')))
        self.service = FakeService([])
        defaults = copy.deepcopy(DEFAULT_SETTINGS)
        defaults.update(local_model_ports='1234', network='unrestricted', subagents=True)
        self.enterContext(patch('ai_sandbox_factory.sandbox_tui.load_defaults', return_value=defaults))
        self.enterContext(patch('ai_sandbox_factory.host_platform.setup_issues', return_value=[]))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        self.enterContext(patch.object(simple_setup, 'workspace_root', return_value=str(self.home/'Sandboxes')))
        self.discover = self.enterContext(patch('ai_sandbox_factory.local_chat.discover', return_value={
            'models': [{'id': f'chat/{i}', 'name': f'Chat {i}', 'port': 8008} for i in range(6)],
            'errors': [{'message': 'Port 9000 refused the connection.', 'needs_key': False}]}))

    @asynccontextmanager
    async def open_new(self, size=(80, 24)):
        self.app = Cockpit(self.state, self.service)
        async with self.app.run_test(size=size) as self.pilot:
            await self.app.workers.wait_for_complete()
            await self.click('#new')
            self.assertIsInstance(self.app.screen, NewSandbox)
            self.assertFalse(self.widget('#profile-setting').display)
            self.widget('#name', Input).value = self.name
            await self.pilot.pause()
            self.assertEqual(self.widget('#workspace', Input).value, str(self.home/'Sandboxes'/self.name))
            yield

    def widget(self, selector, cls=None):
        return self.app.screen.query_one(selector, cls) if cls else self.app.screen.query_one(selector)

    async def click(self, selector):
        await self.pilot.pause()
        self.assertTrue(await self.pilot.click(selector), selector)
        await self.pilot.pause()

    async def continue_to_model(self, action='Choose access'):
        await self.click('#continue')
        # After mount or resume, the first refresh applies saved values and the next action together.
        await wait_for(self.pilot, lambda: isinstance(self.app.screen, SettingsForm)
                       and self.app.screen.is_mounted and str(self.widget('#apply', Button).label) == action)

    async def check_step(self, expected):
        page = self.app.screen
        self.assertIsInstance(page, SettingsForm)
        await settle_scroll(self.pilot, page.guidance, page.query_one('.form'))
        self.assertEqual(page.guidance.step, expected, str(page.query_one('#form-error').render()))
        check_dropdown_layout(page)
        check_input_layout(page)
        check_checkbox_alignment(page)
        for key in ('back', 'switch-mode', 'apply'):
            button = page.query_one('#' + key, Button)
            self.assertEqual(button.region.height, 1)
            self.assertIs(page.get_widget_at(button.region.x, button.region.y)[0], button)

    async def select_local(self):
        await self.check_step('model')
        self.widget('#guided-ports', Input).value = '8008,9000'
        await self.click('#guided-find')
        await wait_for(self.pilot, lambda: self.app.screen.guidance.models)
        self.discover.assert_called_with({'ports': '8008,9000'})
        self.widget('#guided-model-result', Select).value = 1
        await self.pilot.pause()
        self.widget('#guided-filter', Input).value = 'chat/3'
        await self.pilot.pause()
        self.assertEqual(self.app.screen.guidance.selected['id'], 'chat/1')

    def check_groups(self, news, developer):
        boxes = [self.widget('#guided-' + key, Checkbox) for key in ('news', 'developer')]
        self.assertEqual([box.value for box in boxes], [news, developer])
        self.assertEqual(boxes[0].region.y, boxes[1].region.y)
        self.assertLess(boxes[0].region.right, boxes[1].region.x)
        for box in boxes:
            self.assertIs(self.app.screen.get_widget_at(box.region.x, box.region.y)[0], box)
        self.assertEqual(self.widget('#guided-sites').display, news or developer)
        self.assertEqual(self.widget('#guided-search', Checkbox).disabled, not (news or developer))

    async def test_scratch_permissions_follow_the_draft_through_expert_and_review(self):
        from ai_sandbox_factory.scratch_ui import ScratchFields
        async with self.open_new():
            await self.continue_to_model()
            await self.select_local()
            await self.click('#apply')
            await self.check_step('access')
            vm = self.widget('#guided-vm')
            self.assertTrue(vm.collapsed)
            vm.query_one('CollapsibleTitle').focus()
            await self.pilot.press('enter')
            await self.pilot.pause()
            self.assertFalse(vm.collapsed)
            self.assertEqual(vm.title, 'Scratch VM · Off')
            for key, initial in [('enabled', False), ('auto', False), ('web', True)]:
                box = self.widget('#guided-vm-' + key, Checkbox)
                self.assertEqual(box.value, initial)
                box.focus()
                await self.pilot.press('space')
            await self.check_step('access')
            await self.click('#apply')
            await self.check_step('review')
            policy = self.app.screen.guidance.reviewed[0]['scratch_vm']
            self.assertEqual(policy['allow'], ['create', 'start', 'stop'])
            self.assertFalse(policy['internet'] or policy['auto_network'] or policy['ports'])
            self.assertIn('Agent may create, start and stop', str(self.widget('#guided-summary').render()))
            await self.click('#edit-access')
            await self.click('#switch-mode')
            fields = self.app.screen.query_one(ScratchFields)
            self.assertEqual(fields.policy, policy)
            fields.update_policy(dict(policy, allow=['reset'], ports=[3000], auto_network=True))
            await self.click('#switch-mode')
            await self.check_step('access')
            self.assertFalse(self.widget('#guided-vm-auto').display)
            await self.click('#apply')
            await self.check_step('review')
            self.assertEqual(self.app.screen.guidance.reviewed[0]['scratch_vm'], fields.policy)
            self.assertIn('erase VM files', str(self.widget('#guided-summary').render()))

    async def test_public_web_preserves_presets_through_review(self):
        async with self.open_new():
            await self.click('#continue')
            await self.select_local()
            await self.click('#apply')
            await self.check_step('access')
            self.check_groups(True, False)
            await self.click('#guided-public')
            self.assertFalse(self.widget('#guided-groups').display)
            self.assertFalse(self.widget('#guided-search', Checkbox).disabled)
            await self.click('#apply')
            await self.check_step('review')
            self.assertEqual(self.app.screen.guidance.reviewed[0]['network'], 'public-web')
            self.assertIn('All public websites', str(self.widget('#guided-summary').render()))
            await self.click('#back')
            await self.click('#guided-public')
            self.check_groups(True, False)

    async def test_independent_website_groups_review_and_restore(self):
        async with self.open_new():
            await self.click('#continue')
            await self.select_local()
            await self.click('#apply')
            await self.check_step('access')
            for toggle, label, groups in [
                (None, 'News & reference', NEWS),
                ('developer', 'News & reference + Developer sites', NEWS | DEVELOPER),
                ('news', 'Developer sites', DEVELOPER),
                ('developer', 'Model connections only', set()),
            ]:
                if toggle:
                    await self.click('#guided-' + toggle)
                self.check_groups(NEWS <= groups, DEVELOPER <= groups)
                if groups == DEVELOPER:
                    await self.click('#guided-sites')
                    self.assertEqual(set(self.app.screen.groups), DEVELOPER)
                    await self.click('#site-close')
                    await self.click('#guided-search')
                    await self.click('#guided-unrestricted')
                    await self.click('#yes')
                    await self.click('#apply')
                    await self.check_step('review')
                    self.assertIn('Unrestricted', str(self.widget('#guided-summary').render()))
                    await self.click('#back')
                    self.assertEqual(str(self.widget('#guided-unrestricted', Button).label), 'Restore restrictions')
                    await self.click('#guided-unrestricted')
                    self.check_groups(False, True)
                    self.assertTrue(self.widget('#guided-search', Checkbox).value)
                await self.click('#apply')
                await self.check_step('review')
                draft = self.app.screen.guidance.reviewed[0]
                self.assertEqual(draft['network'], 'allowlist')
                self.assertCountEqual(draft['options']['website_groups'], groups)
                self.assertIn(label + ' · ', str(self.widget('#guided-summary').render()))
                await self.click('#back')
                await self.check_step('access')
                self.check_groups(NEWS <= groups, DEVELOPER <= groups)
            self.assertFalse(self.widget('#guided-search', Checkbox).value)

    async def test_name_and_folder_collisions_preserve_draft_and_require_a_choice(self):
        (self.state / self.name).mkdir(parents=True)
        candidate = self.name + '-2'
        folder = self.home / 'Sandboxes' / candidate
        folder.mkdir(parents=True)
        async with self.open_new():
            await self.click('#continue')
            self.assertIn(candidate, str(self.widget('#new-error').render()))
            self.assertEqual(self.widget('#name', Input).value, self.name)
            self.widget('#name', Input).value = candidate
            await self.click('#continue')
            self.assertIsInstance(self.app.screen, Confirm)
            self.assertEqual(self.app.screen.focused.id, 'cancel')
            self.assertEqual(str(self.widget('#yes', Button).label), 'Use existing folder')
            self.assertIn('original files', self.app.screen.message)
            await self.click('#cancel')
            self.assertEqual(self.widget('#workspace', Input).value, str(folder))
            self.assertTrue(self.widget('#mkdir', Checkbox).value)
            await self.click('#continue')
            await self.click('#yes')
            await self.check_step('model')
            self.assertFalse(self.app.screen.draft['mkdir'])
            await self.click('#back')
            self.assertFalse(self.widget('#mkdir', Checkbox).value)
            await self.click('#continue')
            await self.check_step('model')
            self.assertFalse(self.service.calls)

    async def test_real_new_filtered_selection_access_review_edit_and_submission(self):
        async with self.open_new():
            await self.click('#continue')
            self.discover.assert_not_called()
            self.assertFalse(self.widget('#guided-ports', Input).value)
            await self.click('#apply')
            self.assertIn('Find models', str(self.widget('#form-error').render()))
            await self.select_local()
            await self.click('#apply')
            await self.check_step('access')
            self.check_groups(True, False)
            self.assertFalse(self.widget('#guided-search', Checkbox).value)
            await self.click('#guided-sites')
            self.widget('#site-group', Select).value = 'curlie-reference'
            await self.pilot.pause()
            await self.app.workers.wait_for_complete()
            self.assertTrue(str(self.widget('#site-list').render()).strip())
            check_input_layout(self.app.screen)
            check_dropdown_layout(self.app.screen)
            await self.click('#site-next')
            await self.app.workers.wait_for_complete()
            self.assertIn('Page 2', str(self.widget('#site-count').render()))
            self.widget('#site-query', Input).value = 'unlikely.invalid'
            await self.click('#site-search')
            await self.app.workers.wait_for_complete()
            self.assertIn('No matching', str(self.widget('#site-count').render()))
            await self.pilot.press('escape')
            await self.click('#guided-unrestricted')
            self.assertIsInstance(self.app.screen, Confirm)
            await self.pilot.press('escape')
            self.check_groups(True, False)
            await self.click('#guided-developer')
            await self.click('#guided-news')
            self.widget('#guided-search', Checkbox).value = True
            await self.click('#apply')
            await self.check_step('review')
            summary = str(self.widget('#guided-summary').render())
            self.assertIn('Search via Exa', summary)
            self.assertIn('Developer sites', summary)
            self.assertIn('chat/1', summary)
            self.assertNotIn('Advisors', summary)
            self.assertFalse(self.service.calls)
            await self.click('#edit-workspace')
            self.widget('#name', Input).value = self.name + '-new'
            await self.click('#continue')
            await self.check_step('review')
            self.assertIn(self.name + '-new', str(self.widget('#guided-summary').render()))
            await self.click('#edit-access')
            await self.click('#guided-developer')
            self.assertFalse(self.widget('#guided-search', Checkbox).value)
            self.assertTrue(self.widget('#guided-search', Checkbox).disabled)
            await self.click('#apply')
            await self.check_step('review')
            self.widget('#open-editor', Checkbox).value = False
            await self.click('#apply')
            await wait_for(self.pilot, lambda: self.service.calls)
            request, draft = self.service.calls[0]
            self.assertEqual(request, 'create')
            self.assertTrue(draft['_guided'])
            self.assertEqual(draft['local_model_ports'], '8008')
            self.assertEqual(draft['_local_selection'], {'id': 'chat/1', 'port': 8008})
            self.assertEqual(draft['allowlist'], 'local-model.internal:8008')
            self.assertEqual(draft['options']['website_groups'], [])
            self.assertFalse(draft['options']['web_access']['enabled'])
            self.assertFalse(draft['subagents'])
            self.assertFalse(draft.get('_hosted_changes'))
            self.assertTrue(Path(draft['workspace']).is_dir())

    async def test_saved_setup_preserves_draft_across_modes_and_agent_switches(self):
        prior = self.state / 'previous'
        prior.mkdir(parents=True)
        (prior/'config.json').write_text(json.dumps({
            'name': prior.name, 'primary_agent': 'hermes', 'local_model_ports': '8008',
            'workspace': '/never/copied', 'allowlist': 'other.invalid:443',
            'options': {'website_groups': sorted(NEWS | DEVELOPER)}}))
        async with self.open_new((120, 40)):
            await self.click('#saved-setup')
            await self.click('#saved-use')
            self.assertEqual(self.widget('#primary-agent', Select).value, 'hermes')
            await self.continue_to_model('Review')
            self.assertEqual(self.widget('#guided-ports', Input).value, '8008')
            self.discover.assert_not_called()
            await self.select_local()
            await self.click('#apply')
            await self.check_step('review')
            self.assertIn('News & reference + Developer sites', str(self.widget('#guided-summary').render()))
            self.assertCountEqual(self.app.screen.guidance.reviewed[0]['options']['website_groups'], NEWS | DEVELOPER)
            await self.click('#back')
            await self.check_step('model')
            await self.click('#back')
            self.widget('#primary-agent', Select).value = 'opencode'
            await self.continue_to_model()
            self.assertFalse(self.widget('#guided-ports', Input).value)
            await self.click('#back')
            self.widget('#primary-agent', Select).value = 'hermes'
            await self.continue_to_model()
            self.assertEqual(self.widget('#guided-ports', Input).value, '8008,9000')
            self.assertEqual(self.app.screen.guidance.selected['id'], 'chat/1')
            await self.click('#apply')
            await self.check_step('access')
            self.check_groups(True, True)
            await self.click('#apply')
            await self.check_step('review')
            self.assertNotIn('other.invalid', str(self.widget('#guided-summary').render()))
            await self.click('#switch-mode')
            self.assertTrue(self.widget('#hosted-section').display)
            self.assertEqual(self.widget('#model-ports', Input).value, '8008')
            self.widget('#category-dev-python', Checkbox).value = False
            await self.click('#switch-mode')
            await self.check_step('review')
            self.assertNotIn('Developer sites', str(self.widget('#guided-summary').render()))
            self.assertNotIn('dev-python', self.app.screen.guidance.reviewed[0]['options']['website_groups'])
            await self.click('#edit-access')
            self.assertFalse(self.widget('#guided-groups').display)
            self.assertIn('Custom sites', str(self.widget('#guided-access-help').render()))
            await self.click('#apply')
            self.assertCountEqual(self.app.screen.guidance.reviewed[0]['options']['website_groups'],
                                  (NEWS | DEVELOPER) - {'dev-python'})
            self.assertFalse(self.service.calls)

    async def test_opencode_hosted_switch_preserves_inactive_port_and_excludes_secrets(self):
        async with self.open_new((220, 50)):
            self.widget('#primary-agent', Select).value = 'opencode'
            await self.click('#continue')
            self.widget('#guided-ports', Input).value = '8008'
            await self.click('#back')
            await self.click('#continue')
            self.assertEqual(self.widget('#guided-ports', Input).value, '8008')
            self.widget('#guided-source', Select).value = 'hosted'
            await self.click('#guided-connect')
            self.assertIsInstance(self.app.screen, ProviderDialog)
            self.assertNotIn('amazon-bedrock', self.app.screen.providers)
            self.widget('#hosted-provider', Select).value = 'openrouter'
            self.widget('#hosted-key', Input).value = 'synthetic-only'
            await self.click('#hosted-save')
            await self.click('#apply')
            await self.check_step('access')
            self.assertFalse(self.app.screen.query('#guided-search'))
            await self.click('#apply')
            await self.check_step('review')
            summary = str(self.widget('#guided-summary').render())
            self.assertIn('OpenRouter', summary)
            self.assertNotIn('synthetic-only', summary)
            self.assertNotIn('8008', summary)
            draft = self.app.screen.guidance.reviewed[0]
            self.assertFalse(draft['local_model_ports'])
            self.assertEqual(list(draft['_hosted_changes']), ['openrouter'])

    async def test_installed_plugin_settings_survive_review_and_expert(self):
        plugin = Path(__file__).resolve().parents[1] / 'examples' / 'provider'
        registry.add('provider', 'company', str(plugin))
        async with self.open_new():
            self.widget('#primary-agent', Select).value = 'hermes'
            await self.click('#continue')
            self.widget('#guided-source', Select).value = 'plugin'
            await self.click('#source-company')
            self.widget('#source-company-model', Input).value = 'sample-chat'
            await self.click('#apply')
            await self.check_step('access')
            await self.click('#apply')
            await self.check_step('review')
            self.assertIn('Plugin · company', str(self.widget('#guided-summary').render()))
            await self.click('#switch-mode')
            self.assertEqual(self.widget('#source-company-model', Input).value, 'sample-chat')
            await self.click('#switch-mode')
            await self.check_step('review')
            draft = self.app.screen.guidance.reviewed[0]
            self.assertEqual(draft['model_providers'], {'company': {'model': 'sample-chat'}})
            self.assertFalse(draft['local_model_ports'])

    async def test_reopened_dashboard_offers_managed_plugin_without_a_creation_job(self):
        route = {'origin': 'https://synthetic.invalid', 'auth': {'type': 'bearer'}, 'basePath': '/v1',
                 'operations': [{'method': 'GET', 'path': '/v1/models'}, {'method': 'POST', 'path': '/v1/chat/completions'}]}
        config = {'name': self.name, 'engine': 'podman', 'primary_agent': 'hermes',
                  'model_providers': [{'name': 'synthetic', 'manifest': {'inference': route}}]}
        self.service.records = [{'name': self.name, 'config': config, 'dev': 'running', 'proxy': 'running',
                                 'profile': 'base', 'engine': 'podman', 'workspace': str(self.home), 'choose_model': True}]
        self.service.plugin_model = Mock(return_value={'models': [
            {'id': 'chat', 'name': 'Chat', 'input': ['text'], 'provider': 'synthetic',
             'contextWindow': 32768, 'maxTokens': 4096, 'reasoning': False}]})
        self.app = Cockpit(self.state, self.service)
        async with self.app.run_test(size=(80, 24)) as self.pilot:
            await self.app.workers.wait_for_complete()
            table = self.widget('#sandboxes')
            await wait_for(self.pilot, lambda: self.name in table.rows)
            # The first layout initializes the cursor to the name column.
            await self.pilot.pause()
            column = next(i for i, key in enumerate(table.columns) if key.value == 'open')
            table.move_cursor(row=0, column=column)
            table.focus()
            await wait_for(self.pilot, lambda: table.has_focus and table.cursor_column == column)
            await self.pilot.press('enter')
            await wait_for(self.pilot, lambda: isinstance(self.app.screen, ModelDialog) and self.app.screen.is_mounted)
            await wait_for(self.pilot, lambda: isinstance(self.app.screen, ModelDialog) and self.app.screen.models)
            self.assertEqual(self.app.screen.provider, 'synthetic')
            self.assertFalse(self.service.calls)
            await self.pilot.press('escape')
            self.assertFalse(self.service.calls)

    async def test_protected_local_server_routes_to_post_start_model_selection(self):
        self.discover.return_value = {'models': [], 'errors': [
            {'port': 8008, 'needs_key': True, 'message': 'Authentication required'}]}
        self.service.local_models = Mock(return_value={'models': [
            {'id': 'chat', 'name': 'Chat', 'input': ['text'], 'provider': 'local-fixture',
             'contextWindow': 32768, 'maxTokens': 4096, 'reasoning': False}]})
        self.service.local_select = Mock()
        async with self.open_new():
            await self.click('#continue')
            self.widget('#guided-ports', Input).value = '8008'
            await self.click('#guided-find')
            await wait_for(self.pilot, lambda: self.app.screen.guidance.models)
            self.widget('#guided-model-result', Select).value = 0
            await self.click('#guided-key')
            await self.click('#local-key-choose')
            self.widget('#managed-key', Input).value = 'synthetic-only'
            await self.click('#credential-apply')
            await self.click('#local-key-done')
            await self.click('#apply')
            await self.click('#apply')
            await self.check_step('review')
            self.assertNotIn('synthetic-only', str(self.widget('#guided-summary').render()))
            self.assertIn('Choose model after starting', str(self.widget('#guided-summary').render()))
            self.widget('#open-editor', Checkbox).value = False
            await self.click('#apply')
            await wait_for(self.pilot, lambda: isinstance(self.app.screen, ModelDialog) and self.app.screen.models)
            self.widget('#model-results', OptionList).highlighted = 0
            await self.click('#model-save')
            await wait_for(self.pilot, lambda: self.service.local_select.called)
            self.service.local_select.assert_called_once_with(self.name, 'local-fixture', 'chat')

    async def test_expert_uses_workstation_defaults_and_explicit_native_sign_in(self):
        async with self.open_new():
            self.app.defaults['profile'] = 'developer-postgres'
            await self.click('#setup-mode')
            self.assertEqual(self.widget('#profile', Select).value, 'developer-postgres')
            await self.click('#continue')
            self.assertTrue(self.widget('#local-models', Checkbox).value)
            self.assertEqual(self.widget('#model-ports', Input).value, '1234')
            self.assertEqual(self.widget('#network', Select).value, 'unrestricted')
            self.assertTrue(self.widget('#subagents', Checkbox).value)
            await self.click('#back')
            with patch('ai_sandbox_factory.sandbox_tui.can_copy_primary_sign_in', return_value=True):
                self.widget('#primary-agent', Select).value = 'codex'
                await self.click('#continue')
                self.assertEqual(self.widget('#primary-auth', Select).value, 'copy')
                await self.click('#switch-mode')
                await self.check_step('model')
                await self.click('#apply')
                await self.check_step('access')
                await self.click('#apply')
                await self.check_step('review')
                summary = str(self.widget('#guided-summary').render())
                self.assertIn('Copy this computer', summary)
                self.assertIn('Unrestricted', summary)
                self.assertIn('developer-postgres', summary)

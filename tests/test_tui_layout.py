"""Layout and navigation contracts for the terminal forms."""
import asyncio
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Button, Collapsible, Input, Label, OptionList, Select, Static, RichLog
from ai_sandbox_factory import sandbox
from ai_sandbox_factory.sandbox_options import APPROVAL_MODES
from ai_sandbox_factory.sandbox_jobs_ui import JobDetails
from ai_sandbox_factory.sandbox_tui import (
    Cockpit, Confirm, DEFAULT_SETTINGS, FolderPicker, NewSandbox, SettingsForm,
    SettingsMenu, WebAccessForm, preset,
)
from ai_sandbox_factory.folders_ui import FolderEditor
from ai_sandbox_factory.tui_widgets import Checkbox, Command, Details
from test_tui import FakeService
from tui_geometry import check_checkbox_alignment, check_dropdown_layout, settle_scroll


class TUILayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.runner = asyncio.Runner()
    @classmethod
    def tearDownClass(cls): cls.runner.close()
    def _callTestMethod(self, method): self.runner.run(method())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'project'
        self.workspace.mkdir()
        state = self.root / 'demo'
        state.mkdir()
        (state / 'allowlist.txt').write_text('local-model.internal:8000\n')
        config = dict(name='demo', engine='podman', network='allowlist',
                      workspace=str(self.workspace), profile=sandbox.load_profile('base'),
                      local_model_ports='8000', memory='8g', subagents=False)
        self.record = dict(name='demo', profile='base', engine='podman', dev='running',
                           proxy='running', workspace=str(self.workspace), config=config)
        for target, kwargs in [
            ('ai_sandbox_factory.sandbox_tui.load_defaults', dict(side_effect=lambda: copy.deepcopy(DEFAULT_SETTINGS))),
            ('ai_sandbox_factory.operations.defaults_path', dict(return_value=self.root/'cockpit.json')),
            ('ai_sandbox_factory.updates.available_update', dict(return_value=None)),
        ]:
            mock = patch(target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)

    def app(self): return Cockpit(self.root, FakeService([self.record]))
    def draft(self):
        value = preset('base', copy.deepcopy(DEFAULT_SETTINGS))
        value.update(name='demo', workspace=str(self.workspace))
        return value

    async def ready(self, app, pilot):
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()

    async def test_hermes_voice_output_settings(self):
        from ai_sandbox_factory import voice_output
        from textual.widgets import Checkbox, Select, Input
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            draft = self.draft()
            draft.update(primary_agent='hermes', subagents=False)
            form = SettingsForm(draft)
            await app.push_screen(form)
            await pilot.pause()
            form.query_one('#output-enabled', Checkbox).scroll_visible(animate=False)
            form.query_one('#voice-output-section', Collapsible).collapsed = False
            enabled = form.query_one('#output-enabled', Checkbox)
            enabled.value = True
            form.query_one('#output-port', Input).value = '8092'
            await pilot.pause()
            with patch.object(voice_output, 'discover', side_effect=[{'models':['synth']},{'models':['sample']}]):
                for field, selected in [('model','synth'), ('voice','sample')]:
                    button = form.query_one('#find-' + field)
                    button.scroll_visible(animate=False)
                    await pilot.pause()
                    self.assertTrue(button.region.overlaps(form.region))
                    button.focus()
                    await pilot.press('enter')
                    await self.ready(app, pilot)
                    picker = form.query_one('#pick-' + field, Select)
                    self.assertTrue(picker.display)
                    picker.value = selected
                    await pilot.pause()
            saved = form.collect()[0]['options']
            self.assertEqual((saved['voice_output_model'], saved['voice_output_voice']), ('synth','sample'))
            self.assertTrue(saved['voice_output'])
            form.query_one('#output-model', Input).value = 'qwen3-tts'
            await pilot.pause()
            language = form.query_one('#pick-voice', Select)
            self.assertTrue(language.display)
            self.assertFalse(form.query_one('#find-voice').display)
            self.assertFalse(form.query_one('#output-voice').display)
            self.assertIs(language.value, Select.NULL)
            language.value = 'it'
            await pilot.pause()
            self.assertEqual(form.collect()[0]['options']['voice_output_voice'], 'it')
            form.query_one('#output-model', Input).value = 'kokoro'
            await pilot.pause()
            self.assertTrue(form.query_one('#find-voice').display)
            self.assertFalse(language.display)

            self.assertFalse(saved['voice_input'])

    async def test_text_roles_distinguish_headings_labels_values_and_commands(self):
        from ai_sandbox_factory.sandbox_tui import AppliedProfile
        for mono in (False,True):
            environment={'NO_COLOR':'1'} if mono else {}
            with patch.dict('os.environ',environment,clear=False):
                if not mono:
                    os.environ.pop('NO_COLOR',None)
                for size in ((80,24),(120,40),(220,50)):
                    with self.subTest(monochrome=mono,size=size):
                        app=self.app()
                        async with app.run_test(size=size) as pilot:
                            await self.ready(app,pilot)
                            await app.push_screen(NewSandbox())
                            await pilot.pause()
                            label=next(widget for widget in app.screen.query(Label) if str(widget.render())=='Workspace')
                            self.assertTrue(label.styles.text_style.bold)
                            self.assertFalse(app.screen.query_one('#workspace',Input).styles.text_style.bold)
                            if mono:
                                error=app.screen.query_one('#new-error')
                                self.assertTrue(error.styles.text_style.bold)
                                self.assertEqual(error.styles.color.rgb,(255,255,255))
                            await app.pop_screen()
                            record=copy.deepcopy(self.record)
                            record['config']['profile']=sandbox.load_profile('developer-postgres')
                            with patch('ai_sandbox_factory.profile_services.status',return_value=[{'name':'database','running':True}]):
                                await app.push_screen(AppliedProfile(record,self.root/'demo'))
                                await app.workers.wait_for_complete()
                                await pilot.pause()
                                headings=list(app.screen.query('.section-heading'))
                                self.assertEqual([str(heading.render()) for heading in headings],['Profile','Services'])
                                for heading in headings:
                                    self.assertTrue(heading.styles.text_style.bold)
                                    self.assertTrue(heading.styles.text_style.underline)
                                self.assertTrue(app.screen.query_one('#profile-service-database',Label).styles.text_style.bold)
                                self.assertFalse(app.screen.query_one(Details).styles.text_style.bold)
                                self.assertGreater(app.screen.query_one(Command).styles.padding.left,0)
                                for name in ('profile-information-back','profile-information-edit'):
                                    self.assertTrue(app.screen.region.contains_region(app.screen.query_one('#'+name,Button).region))
    async def test_workspace_controls_align_and_remain_reachable(self):
        wide_form_width = None
        for size in ((80, 24), (120, 40), (220, 50)):
            app = self.app()
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                await pilot.press('f2')
                await pilot.pause()
                field = app.screen.query_one('#workspace', Input)
                browse = app.screen.query_one('#browse', Button)
                checkbox = app.screen.query_one('#mkdir', Checkbox)
                check_checkbox_alignment(app.screen)
                self.assertEqual(browse.region.y, field.region.y)
                self.assertEqual(browse.region.height, field.region.height)
                self.assertEqual(field.region.height, 1)
                self.assertEqual(checkbox.region.y, field.region.bottom + 1)
                self.assertEqual(checkbox.region.x, field.region.x)
                self.assertEqual(checkbox.region.x, app.screen.query_one('#name').region.x)
                agent = app.screen.query_one('#primary-agent', Select)
                profile = app.screen.query_one('#profile', Select)
                form = app.screen.query_one('.form')
                self.assertGreaterEqual(profile.region.y, agent.region.bottom)
                self.assertEqual(agent.region.x, profile.region.x)
                self.assertEqual(profile.region.x, field.region.x)
                self.assertLess(agent.region.width, field.region.width)
                self.assertLess(profile.region.width, field.region.width)
                self.assertLessEqual(app.screen.query_one('#name').region.bottom, form.content_region.bottom)
                if size[0] > 80:
                    self.assertLess(form.region.width, size[0])
                    if wide_form_width is not None:
                        self.assertEqual(form.region.width, wide_form_width)
                    wide_form_width = form.region.width
                primary = app.screen.query_one('#continue', Button)
                actions = app.screen.query_one('.wizard-actions')
                self.assertEqual(actions.region.right, form.region.right)
                self.assertEqual(primary.region.right, actions.content_region.right)
                self.assertEqual(primary.region.height, 1)
                self.assertLess(primary.region.bottom, app.screen.query_one('Footer').region.y)
                app.screen.query_one('#name', Input).focus()
                await pilot.pause()
                self.assertLessEqual(app.screen.query_one('#name').region.bottom,
                                     app.screen.query_one('.wizard-actions').region.y)
                await pilot.press('escape')
                await pilot.press('q')

    async def test_profile_and_provider_dropdowns_open_from_a_single_row(self):
        from ai_sandbox_factory.models_ui import ProviderDialog
        for size in ((80, 24), (120, 40), (220, 50)):
            app = self.app()
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                for form, selector in ((NewSandbox(), '#profile'), (ProviderDialog(), '#hosted-provider')):
                    await app.push_screen(form)
                    await pilot.pause()
                    field = form.query_one(selector, Select)
                    before = field.value
                    check_dropdown_layout(form)
                    field.focus()
                    await pilot.pause()
                    check_dropdown_layout(form)
                    await pilot.press('enter')
                    await pilot.pause()
                    overlay = field.query_one('SelectOverlay')
                    self.assertTrue(field.expanded)
                    self.assertGreater(overlay.content_region.height, 1)
                    self.assertIs(form.get_widget_at(overlay.content_region.x, overlay.content_region.y)[0], overlay)
                    await pilot.press('down', 'enter')
                    await pilot.pause()
                    self.assertFalse(field.expanded)
                    self.assertNotEqual(field.value, before)
                    check_dropdown_layout(form)
                    await app.pop_screen()

    async def test_review_keeps_form_and_actions_together_with_padded_edges(self):
        for size in ((80, 24), (120, 40), (220, 50)):
            app = self.app()
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                await app.push_screen(SettingsForm(self.draft()))
                app.screen.query_one('#folders-section', Collapsible).collapsed = False
                await pilot.pause()
                form = app.screen.query_one('.form')
                actions = app.screen.query_one('.wizard-actions')
                primary = actions.query_one('Button.-primary', Button)
                self.assertEqual(form.region.width, min(size[0], 100))
                self.assertEqual(actions.region.width, form.region.width)
                self.assertEqual(actions.content_region.x, form.region.x + 3)
                self.assertEqual(primary.region.right, form.region.right - 3)
                self.assertLess(primary.region.bottom,
                                app.screen.query_one('Footer').region.y)
                await pilot.press('escape')
                await pilot.press('q')

    async def test_advisor_labels_order_and_explicit_copy_controls(self):
        from ai_sandbox_factory.advisors_ui import AdvisorChoices
        from ai_sandbox_factory.advisor_credentials import LABELS
        from ai_sandbox_factory.sandbox_tui import AdvisorsScreen
        for creation in (True, False):
            app = self.app()
            async with app.run_test(size=(120, 40)) as pilot:
                await self.ready(app, pilot)
                await app.push_screen(SettingsForm(self.draft()) if creation else AdvisorsScreen(self.record))
                if creation:
                    section = app.screen.query_one('#new-advisors-section', Collapsible)
                    self.assertEqual(section.title, 'Advisors (Codex/Claude/Antigravity)')
                    section.collapsed = False
                else:
                    self.assertEqual(app.screen.query_one('.title', Label).render().plain,
                                     'Advisors (Codex/Claude/Antigravity) · demo')
                await pilot.pause()
                choices = app.screen.query_one(AdvisorChoices)
                prefix = 'new-advisor-' if creation else 'advisor-'
                fields = [choices.query_one('#' + prefix + p, Checkbox) for p in LABELS]
                self.assertEqual([str(field.label) for field in fields], list(LABELS.values()))
                self.assertEqual([field.region.y for field in fields], sorted(field.region.y for field in fields))
                copy = choices.query_one('#' + prefix + 'copy-claude', Checkbox)
                self.assertFalse(copy.value)
                self.assertFalse(copy.display)
                choices.query_one('#' + prefix + 'claude', Checkbox).value = True
                await pilot.pause()
                self.assertTrue(copy.display)
                self.assertFalse(copy.disabled)
                check_checkbox_alignment(app.screen)
                parent = choices.query_one('#' + prefix + 'claude', Checkbox)
                self.assertEqual(copy.region.x, parent.region.x)
                self.assertEqual(copy.region.y, parent.region.bottom + 1)
                copy.value = True
                self.assertEqual(choices.imports(), ['claude'])
                if not creation:
                    self.assertFalse(app.screen.query_one('#advisor-claude-model').disabled)
                    self.assertTrue(app.screen.query_one('#advisor-model').disabled)
                    calls = []
                    app.service.advisors = lambda name, settings, log, update=None: calls.append(('save', settings['providers']))
                    app.service.run = lambda args, log: calls.append(args)
                    await pilot.click('#advisor-apply')
                    await pilot.pause()
                    await pilot.click('#yes')
                    await self.ready(app, pilot)
                    self.assertEqual(calls, [('save', ['claude']), ['advisor-import', 'demo', 'claude']])
                else:
                    choices.query_one('#' + prefix + 'claude', Checkbox).value = False
                    await pilot.pause()
                    self.assertFalse(copy.value)
                    self.assertEqual(choices.imports(), [])
                await pilot.press('q')

    async def test_folder_and_confirmation_dialogs_cancel_with_escape(self):
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            result = []
            await app.push_screen(Confirm('Recreate this sandbox?', 'Recreate', confirm_by_default=True), result.append)
            await pilot.press('escape')
            self.assertEqual(result, [False])
            await app.push_screen(FolderPicker(str(self.workspace)), result.append)
            await pilot.press('escape')
            self.assertIsNone(result[-1])
            await app.push_screen(FolderEditor(None, [], str(self.workspace), self.root))
            await pilot.pause()
            self.assertIsInstance(app.screen.query_one('#folder-read-only'), Checkbox)
            self.assertLess(app.screen.query_one('#folder-cancel').region.x,
                            app.screen.query_one('#folder-save').region.x)
            app.screen.query_one('#folder-error', Static).update('Cannot use this folder. ' * 12)
            await pilot.pause()
            save = app.screen.query_one('#folder-save', Button)
            self.assertLess(save.region.bottom, 24)
            self.assertIs(app.screen.get_widget_at(save.region.x, save.region.y)[0], save)
            await pilot.click('#folder-cancel')
            self.assertIs(app.screen, app.screen_stack[0])
            await pilot.press('q')

    async def test_web_access_is_discoverable_and_opens_its_controls(self):
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            await pilot.click('#settings')
            menu = app.screen.query_one('#settings-actions', OptionList)
            menu.highlighted = next(i for i, (_, action) in enumerate(SettingsMenu.ACTIONS) if action == 'network-settings')
            menu.focus()
            await pilot.press('enter')
            await pilot.pause()
            form = app.screen
            from ai_sandbox_factory.settings_workspace_ui import SettingsWorkspace
            self.assertIsInstance(form, SettingsWorkspace)
            await app.pop_screen()
            app.perform_action('network-settings')
            await pilot.pause()
            form = app.screen
            self.assertIsInstance(form, SettingsForm)
            self.assertTrue(form.editing)
            group = form.query_one('#network-search-section', Collapsible)
            self.assertFalse(group.collapsed)
            network = form.query_one('#network-section', Collapsible)
            self.assertIs(app.focused, network.query_one('CollapsibleTitle'))
            section = form.query_one('#web-section', Collapsible)
            self.assertLess(network.region.y, section.region.y)
            self.assertEqual(section.title, 'Web Search · Off')
            await pilot.press('tab', 'enter')
            await pilot.pause()
            self.assertFalse(section.collapsed)
            control = form.query_one('#web-enabled', Checkbox)
            self.assertGreaterEqual(control.region.y, 1)
            self.assertLess(control.region.bottom, form.query_one('.wizard-actions').region.y)
            control.value = True
            await pilot.pause()
            self.assertIn('Automatic fallback', section.title)
            enable_group = form.query_one('#web-enable-setting')
            mode_group = form.query_one('#web-mode', Select).parent
            self.assertEqual(mode_group.region.y, enable_group.region.bottom + 1)
            web = form.query_one(WebAccessForm)
            self.assertTrue(web.collect()[0]['enabled'])
            await pilot.press('escape')
            await pilot.press('q')

    async def test_voice_section_is_separate_from_provider_library_help(self):
        for size in ((80, 24), (120, 40), (220, 50)):
            with self.subTest(size=size):
                app = self.app()
                async with app.run_test(size=size) as pilot:
                    await self.ready(app, pilot)
                    await app.push_screen(SettingsForm(self.draft(), section='hosted-section'))
                    await pilot.pause()
                    hint = app.screen.query_one('#provider-library-help', Static)
                    voice = app.screen.query_one('#voice-input-section', Collapsible)
                    title = voice.query_one('CollapsibleTitle')
                    form = app.screen.query_one('.form')
                    for collapsed in (True, False):
                        with self.subTest(collapsed=collapsed):
                            voice.collapsed = collapsed
                            await settle_scroll(pilot, voice, form)
                            hint.scroll_visible(top=True, animate=False, immediate=True)
                            await pilot.pause()
                            self.assertTrue(form.content_region.contains_region(hint.region),
                                            f'form={form.content_region}, hint={hint.region}, scroll={form.scroll_y}')
                            self.assertTrue(form.content_region.contains_region(title.region),
                                            f'form={form.content_region}, title={title.region}, scroll={form.scroll_y}')
                            self.assertEqual(title.region.y - hint.region.bottom, 1)

    async def test_scroll_settling_waits_for_a_delayed_section_reveal_and_its_form_scroll(self):
        for delayed in ('section', 'form'):
            with self.subTest(delayed=delayed):
                app = self.app()
                async with app.run_test(size=(80, 24)) as pilot:
                    await self.ready(app, pilot)
                    await app.push_screen(SettingsForm(self.draft(), section='hosted-section'))
                    await pilot.pause()
                    screen = app.screen
                    form = screen.query_one('.form')
                    voice = screen.query_one('#voice-input-section', Collapsible)
                    await settle_scroll(pilot, voice, form)
                    form.scroll_to(y=0, animate=False, immediate=True)
                    held, barrier_queued = [], asyncio.Event()
                    owner = voice if delayed == 'section' else form
                    post = owner.call_after_refresh

                    def hold(callback, *args, **kwargs):
                        held.append((callback, args, kwargs))
                        if ((delayed == 'section' and callback == form.call_after_refresh)
                                or (delayed == 'form' and isinstance(getattr(callback, '__self__', None), asyncio.Event))):
                            barrier_queued.set()
                        return True

                    with patch.object(owner, 'call_after_refresh', side_effect=hold):
                        voice.collapsed = False
                        settling = asyncio.create_task(settle_scroll(pilot, voice, form))
                        try:
                            await asyncio.wait_for(barrier_queued.wait(), timeout=12)
                            self.assertFalse(settling.done())
                            if delayed == 'form':
                                self.assertTrue(any(getattr(callback, '__name__', '') == '_scroll_to'
                                                    for callback, _, _ in held), held)
                        finally:
                            for callback, args, kwargs in held:
                                post(callback, *args, **kwargs)
                            await settling
                    self.assertFalse(app.animator.is_being_animated(form, 'scroll_y'))
                    self.assertEqual(form.scroll_y, form.scroll_target_y)
                    self.assertGreater(form.scroll_y, 0)
                    hint = screen.query_one('#provider-library-help', Static)
                    title = voice.query_one('CollapsibleTitle')
                    hint.scroll_visible(top=True, animate=False, immediate=True)
                    await pilot.pause()
                    self.assertTrue(form.content_region.contains_region(hint.region))
                    self.assertTrue(form.content_region.contains_region(title.region))
                    self.assertEqual(title.region.y - hint.region.bottom, 1)

    async def test_create_and_edit_share_category_names_and_order(self):
        from ai_sandbox_factory.settings_catalog import CATEGORIES
        expected_order = ['Model Providers', 'Editor', 'Folders', 'Network and Web Search', 'Approvals & sandbox',
                          'Pi features', 'Custom system prompt add-on', 'Advisors (Codex/Claude/Antigravity)', 'Communications',
                          'Skills', 'Connectors', 'Document search', 'Resources & environment']
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            draft = self.draft()
            draft['local_model_ports'] = self.record['config']['local_model_ports']
            await app.push_screen(SettingsForm(draft))
            await pilot.pause()
            sections = {v.section for v in CATEGORIES.values()}
            category_widgets = [section for section in app.screen.query('*') if section.id in sections]
            titles = {section.id: (section.title if isinstance(section, Collapsible) else
                                   str(section.query_one('#document-search-summary').render())) for section in category_widgets}
            creation = [title.split(' · ', 1)[0] for title in titles.values()]
            self.assertIn(app.screen.query_one('#connectors-section'), app.screen.query_one('#connector-aws').ancestors)
            models = app.screen.query_one('#hosted-section', Collapsible)
            self.assertFalse(models.collapsed)
            voice = app.screen.query_one('#voice-input-section', Collapsible)
            self.assertIn(models, voice.ancestors)
            self.assertTrue(voice.collapsed)
            self.assertEqual(voice.title, 'Voice input · Off')
            for before, after in zip(category_widgets, category_widgets[1:]):
                self.assertEqual(after.region.y - before.region.bottom, 1, (before.id, after.id))
            self.assertIs(app.focused, models.query_one('CollapsibleTitle'))
            form = app.screen.query_one('.form')
            primary = app.screen.query_one('#apply', Button)
            primary_region = primary.region
            category_widgets[-1].scroll_visible(animate=False)
            await pilot.pause()
            self.assertLessEqual(category_widgets[-1].region.bottom, form.region.bottom)
            self.assertEqual(primary.region, primary_region)
            self.assertLess(primary.region.bottom, app.screen.query_one('Footer').region.y)
            await app.pop_screen()
            await pilot.click('#settings')
            menu = app.screen.query_one('#settings-actions', OptionList)
            prompts = [str(menu.get_option_at_index(i).prompt) for i in range(menu.option_count)]
            editing = [prompt.split(' · ', 1)[0] for prompt in prompts]
            self.assertEqual(creation, expected_order)
            self.assertEqual(editing, ['Container profile', *expected_order])
            for action in ('models', 'editor-settings', 'connectors', 'network-settings', 'approval-settings',
                           'agent-tools', 'advisors', 'communications'):
                index = next(i for i, (_, key) in enumerate(SettingsMenu.ACTIONS) if key == action)
                self.assertEqual(prompts[index], titles[CATEGORIES[action].section])
            self.assertIn('Model Providers · Local models on · 1 enabled', prompts)
            self.assertIn('Pi features · Subagents off · Question forms on · Scheduled prompts on · '
                          'Recall Lite · Browser on · Goals on', prompts)
            self.assertIn('Skills · 0 saved', prompts)

    async def test_settings_menu_reads_updated_saved_options(self):
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            app.service.records[0]['config'].update(
                local_model_ports=None, network='unrestricted', subagents=True,
                hosted_connections={'openrouter': {}},
                extra_skills=[{'name': 'fixture-skill'}],
                options={'browser': True, 'goals': False, 'compaction_recall': 'full',
                         'question_forms': False, 'scheduling': False,
                         'approval': 'manual', 'inner_sandbox': False,
                         'web_access': {'enabled': True}, 'communications': {'slack': True}},
            )
            await pilot.click('#settings')
            menu = app.screen.query_one('#settings-actions', OptionList)
            prompts = [str(menu.get_option_at_index(i).prompt) for i in range(menu.option_count)]
            self.assertIn('Model Providers · Local models off · 1 enabled', prompts)
            self.assertIn('Pi features · Subagents on · Question forms off · Scheduled prompts off · '
                          'Recall Full · Browser on · Goals off', prompts)
            self.assertIn('Approvals & sandbox · Manual approval (ask me) · Inner sandbox off', prompts)
            self.assertIn('Network and Web Search · Unrestricted · Web Search on', prompts)
            self.assertIn('Communications · Slack', prompts)
            self.assertIn('Skills · 1 saved', prompts)
            self.assertLessEqual(menu.virtual_size.height, menu.scrollable_content_region.height)
            self.assertLess(menu.region.bottom, app.screen.query_one('#settings-back').region.y)
            await pilot.press('escape')
            self.assertIs(app.screen, app.screen_stack[0])

    async def test_model_settings_are_grouped_and_bad_ports_are_visible(self):
        for size in ((80,24),(120,40),(220,50)):
            for context in ('create','defaults','existing'):
                app=self.app()
                async with app.run_test(size=size) as pilot:
                    await self.ready(app,pilot)
                    form=SettingsForm(self.draft(),editing=context=='existing',defaults=context=='defaults')
                    await app.push_screen(form)
                    await pilot.pause()
                    section=form.query_one('#hosted-section',Collapsible)
                    local=form.query_one('#local-provider',Collapsible)
                    self.assertEqual(section.collapsed, context != 'create')
                    self.assertTrue(local.collapsed)
                    self.assertEqual(local.title, 'Local models · Off')
                    control=form.query_one('#local-models',Checkbox)
                    control.value = True
                    await pilot.pause()
                    help_text = control.parent.query_one('.checkbox-help', Static)
                    copy=(str(control.label), str(help_text.render()))
                    field=form.query_one('#model-ports',Input)
                    self.assertIn(field,section.query(Input))
                    for invalid in ('bad',''):
                        field.value=invalid
                        await pilot.pause()
                        with self.assertRaises(ValueError):form.collect()
                        await pilot.pause()
                        self.assertFalse(section.collapsed)
                        self.assertFalse(local.collapsed)
                        error=form.query_one('#model-ports-error')
                        self.assertTrue(error.display)
                        self.assertGreaterEqual(error.region.y,1)
                        self.assertLessEqual(error.region.bottom,form.query_one('.wizard-actions').region.y)
                    form.query_one('#local-models',Checkbox).value=False
                    await pilot.pause()
                    self.assertTrue(field.disabled)
                    self.assertFalse(form.query_one('#local-model-details').display)
                    self.assertFalse(form.query_one('#model-ports-error').display)
                    self.assertEqual(local.title, 'Local models · Off')
                    self.assertEqual((str(control.label), str(help_text.render())), copy)
                    field.value='8000'
                    form.query_one('#local-models',Checkbox).value=True
                    await pilot.pause()
                    self.assertFalse(field.disabled)
                    self.assertTrue(form.query_one('#local-model-details').display)

    async def test_focused_settings_align_and_count_field_gaps_once(self):
        for size in ((80, 24), (120, 40), (220, 50)):
            app = self.app()
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                for setting, field_id in (('agent-tools', 'compaction-recall'),
                                          ('approval-settings', 'approval'), ('resources', 'memory')):
                    form = SettingsForm(self.draft(), editing=True, setting=setting)
                    await app.push_screen(form)
                    await pilot.pause()
                    field = form.query_one('#' + field_id)
                    group = field.parent
                    self.assertEqual(field.region.x, form.query_one('.wizard-actions').content_region.x)
                    self.assertEqual(field.region.y - group.children[0].region.bottom, 1)
                    if field_id == 'memory':
                        next_label = form.query_one('#env-file').parent.parent.query_one(Label)
                        self.assertEqual(field.region.height, 1)
                        self.assertEqual(next_label.region.y - field.region.bottom, 1)
                        env_file = form.query_one('#env-file-field')
                        browse = env_file.query_one(Button)
                        seed_label = form.query_one('#pi-config-field').parent.query_one(Label)
                        self.assertEqual(browse.region.height, 1)
                        self.assertEqual(browse.region.y, env_file.query_one(Input).region.y)
                        self.assertEqual(seed_label.region.y - env_file.region.bottom, 1)
                    else:
                        self.assertEqual(group.query_one('.setting-help').region.y - field.region.bottom, 1)
                        self.assertEqual(field.region.height, 1)
                    await app.pop_screen()

    async def test_pi_features_summary_tracks_visible_controls(self):
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            form = SettingsForm(self.draft())
            await app.push_screen(form)
            await pilot.pause()
            section = form.query_one('#skills-section', Collapsible)
            self.assertTrue(section.collapsed)
            self.assertTrue(section.title.startswith('Pi features · '))
            scheduling = form.query_one('#scheduling', Checkbox)
            self.assertEqual(str(scheduling.label), 'Scheduled prompts')
            self.assertEqual(str(scheduling.parent.query_one('.checkbox-help').render()),
                             'Run scheduled prompts while this chat is open.')
            for key, label in (('subagents', 'Subagents'), ('question-forms', 'Question forms'),
                               ('scheduling', 'Scheduled prompts')):
                control = form.query_one('#' + key, Checkbox)
                for enabled in (False, True):
                    control.value = enabled
                    await pilot.pause()
                    self.assertIn(label + (' on' if enabled else ' off'), section.title)
            form.query_one('#browser', Checkbox).value = True
            form.query_one('#goals', Checkbox).value = False
            form.query_one('#compaction-recall', Select).value = 'full'
            await pilot.pause()
            self.assertIn('Browser on', section.title)
            self.assertIn('Recall Full', section.title)
            self.assertIn('Goals off', section.title)
            self.assertFalse(form.query('#knowledge-embedding, #embedding-url, #embedding-model'))

    async def test_local_knowledge_has_visible_document_search_and_contextual_help_at_each_size(self):
        for size in ((80, 24), (120, 40), (220, 50)):
            app = self.app()
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                draft = preset('local-knowledge', copy.deepcopy(DEFAULT_SETTINGS))
                draft.update(name='demo', workspace=str(self.workspace))
                form = SettingsForm(draft)
                await app.push_screen(form)
                await pilot.pause()
                section = form.query_one('#document-search-section', Collapsible)
                configure = form.query_one('#configure-document-search', Button)
                self.assertTrue(section.collapsed)
                self.assertFalse(form.query_one('#hosted-section', Collapsible).collapsed)
                self.assertNotIn(form.query_one('#skills-section'), section.ancestors)
                section.collapsed = False
                await settle_scroll(pilot, section, form.query_one('.form'))
                configure.focus()
                await pilot.wait_for_scheduled_animations()
                self.assertEqual(section.title, 'Document search · Keyword search')
                effect = str(form.query_one('#document-search-effect', Static).render())
                self.assertIn('Keyword search is selected', effect)
                self.assertIn('Configure', effect)
                self.assertIs(app.focused, configure)
                self.assertTrue(form.query_one('.form').region.contains_region(configure.region))
                self.assertLess(form.query_one('#apply').region.bottom, form.query_one('Footer').region.y)
                form.query_one('#document-search-help', Button).focus()
                await pilot.press('enter')
                await pilot.pause()
                self.assertEqual(app.screen.__class__.__name__, 'DocumentSearchHelp')
                close = app.screen.query_one('#close-document-search-help', Button)
                self.assertTrue(app.screen.query_one('#confirm-box').region.contains_region(close.region))
                viewport = app.screen.query_one('#document-search-help-fields')
                self.assertEqual(viewport.vertical_scrollbar.region.x, close.region.right)
                if size == (220, 50):
                    self.assertEqual(viewport.max_scroll_y, 0)
                content = ' '.join(str(item.render()) for item in app.screen.query(Static))
                for phrase in ('Folders', 'Read-only', 'Keyword search', 'Semantic search', 'Index the documents', 'refresh', 'private home', 'embedding provider', 'chat model'):
                    self.assertIn(phrase, content)
                await pilot.press('escape')
                self.assertIs(app.screen, form)
                self.assertEqual(form.document_search['knowledge_embedding'], 'off')

    async def test_document_search_dialog_cancel_validation_and_save_draft(self):
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            draft = self.draft()
            form = SettingsForm(draft)
            await app.push_screen(form)
            await pilot.pause()
            form.query_one('#document-search-section', Collapsible).collapsed = False
            await pilot.pause()
            configure = form.query_one('#configure-document-search', Button)
            configure.focus()
            await pilot.pause()
            await pilot.press('enter')
            await pilot.pause()
            dialog = app.screen
            self.assertFalse(dialog.query_one('#embedding-server-fields').display)
            dialog.query_one('#knowledge-embedding', Select).value = 'endpoint'
            await pilot.pause()
            self.assertTrue(dialog.query_one('#embedding-server-fields').display)
            self.assertTrue(dialog.query_one('#save-document-search', Button).disabled)
            dialog.query_one('#embedding-url', Input).value = 'bad'
            await pilot.pause()
            self.assertTrue(dialog.query_one('#embedding-url-error').display)
            dialog.query_one('#embedding-url', Input).value = 'https://vectors.example/v1'
            await pilot.pause()
            dialog.query_one('#embedding-model', Input).focus()
            dialog.query_one('#embedding-model', Input).value = ''
            await pilot.press('tab')
            await pilot.pause()
            self.assertTrue(dialog.query_one('#embedding-model-error').display)
            dialog.query_one('#embedding-model', Input).value = 'test-embedding'
            await pilot.press('escape')
            self.assertEqual(form.document_search['knowledge_embedding'], 'off')
            await pilot.click('#configure-document-search')
            await pilot.pause()
            dialog = app.screen
            self.assertEqual(dialog.query_one('#knowledge-embedding', Select).value, 'off')
            dialog.query_one('#knowledge-embedding', Select).value = 'endpoint'
            await pilot.pause()
            dialog.query_one('#embedding-url', Input).value = 'https://vectors.example/v1'
            dialog.query_one('#embedding-model', Input).value = 'test-embedding'
            await pilot.pause()
            await pilot.click('#save-document-search')
            await pilot.pause()
            self.assertIs(app.screen, form)
            self.assertIn('Semantic search', form.query_one('#document-search-section', Collapsible).title)
            effect = str(form.query_one('#document-search-effect', Static).render())
            self.assertIn('Selected embedding model', effect)
            self.assertIn('test-embedding', effect)
            self.assertIn('Configure', effect)
            self.assertEqual(form.collect()[0]['options']['knowledge_embedding_model'], 'test-embedding')
            self.assertEqual(draft['options'].get('knowledge_embedding', 'off'), 'off')

    async def test_existing_offline_search_can_be_kept_only_on_its_saved_sandbox(self):
        app = self.app()
        draft = self.draft()
        draft['options']['knowledge_embedding'] = 'local'
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            for editing in (True, False):
                form = SettingsForm(draft, editing=editing, setting='document-search' if editing else None)
                await app.push_screen(form)
                await pilot.pause()
                if not editing:
                    form.query_one('#document-search-section', Collapsible).collapsed = False
                    await pilot.pause()
                form.query_one('#configure-document-search').focus()
                await pilot.press('enter')
                await pilot.pause()
                dialog = app.screen
                choice = dialog.query_one('#knowledge-embedding', Select)
                self.assertEqual(choice.value, 'local' if editing else 'off')
                if not editing:
                    from textual.widgets._select import InvalidSelectValueError
                    with self.assertRaises(InvalidSelectValueError):
                        choice.value = 'local'
                await pilot.click('#save-document-search')
                await pilot.pause()
                self.assertEqual(form.document_search['knowledge_embedding'], 'local' if editing else 'off')
                await app.pop_screen()

    async def test_document_search_is_independent_of_agent_tools_and_menu_shortcut_opens_it(self):
        self.record['config']['options'] = {'knowledge_embedding': 'endpoint',
            'knowledge_embedding_url': 'https://vectors.example/v1', 'knowledge_embedding_model': 'test-embedding'}
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            for action in ('agent-tools', 'document-search'):
                await pilot.click('#settings')
                menu = app.screen.query_one('#settings-actions', OptionList)
                index = next(i for i, (_, key) in enumerate(SettingsMenu.ACTIONS) if key == action)
                prompt = str(menu.get_option_at_index(index).prompt)
                menu.highlighted = index
                menu.focus()
                await pilot.press('enter')
                await pilot.pause()
                form = app.screen
                self.assertFalse(form.query('#embedding-url, #embedding-model, #knowledge-embedding'))
                if action == 'agent-tools':
                    from ai_sandbox_factory.settings_workspace_ui import SettingsWorkspace
                    self.assertIsInstance(form, SettingsWorkspace)
                    self.assertEqual(form.current, 'features')
                    self.assertFalse(form.query('#document-search-section'))
                    self.assertNotIn('search', prompt.lower())
                    self.assertTrue(any(row['id'] == 'skills' for row, _ in form.rows()))
                else:
                    self.assertEqual(prompt, 'Document search · Semantic search')
                    self.assertEqual(app.focused.id, 'configure-document-search')
                    await pilot.press('enter')
                    await pilot.pause()
                    self.assertEqual(app.screen.query_one('#embedding-model', Input).value, 'test-embedding')
                    await pilot.press('escape')
                await pilot.press('escape')
                await pilot.pause()
                if isinstance(app.screen, SettingsMenu):
                    await pilot.press('escape')
                    await pilot.pause()

    async def test_research_profile_picker_explains_the_sources_and_keeps_actions_visible(self):
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            screen = NewSandbox()
            await app.push_screen(screen)
            helper = screen.query_one('#profile-summary', Static)
            picker = screen.query_one('#profile', Select)
            guide = screen.query_one('#new-profile-guide', Button)
            self.assertFalse(guide.display)
            picker.value = 'deep-research'
            await pilot.pause()
            self.assertIn('Web Search and subagents start on', str(helper.render()))
            self.assertTrue(guide.display)
            await pilot.click('#new-profile-guide')
            await pilot.pause()
            self.assertIn('Compare Python', app.screen.guide)
            self.assertLess(app.screen.query_one('#close-profile-guide', Button).region.bottom, 24)
            await pilot.press('escape')
            picker.value = 'local-knowledge'
            await pilot.pause()
            self.assertIn('Web Search starts off', str(helper.render()))
            self.assertLessEqual(helper.region.height, 2)
            self.assertLess(screen.query_one('#continue', Button).region.bottom, 24)
            await pilot.click('#continue')
            await pilot.pause()
            self.assertIn('for the sandbox name', str(screen.query_one('#new-error', Static).render()))
            self.assertLessEqual(screen.query_one('#new-title').region.bottom, screen.query_one('.form').region.y)
            profile = sandbox.load_profile('deep-research')
            draft = preset('deep-research', DEFAULT_SETTINGS, profile['defaults'])
            draft.update(name='research', workspace=str(self.workspace))
            form = SettingsForm(draft)
            await app.push_screen(form)
            await pilot.pause()
            title = form.query_one('.title', Label)
            self.assertEqual(str(title.render()), 'Review sandbox · 2 of 2')
            self.assertGreaterEqual(title.region.y, form.query_one('Header').region.bottom)
            viewport = form.query_one('.form')
            self.assertLessEqual(title.region.bottom, viewport.region.y)
            self.assertGreaterEqual(form.query_one('#review-project').region.y, viewport.region.y)

    async def test_form_groups_and_disabled_fields_follow_selections(self):
        app = self.app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.ready(app, pilot)
            draft = self.draft()
            draft['local_model_ports'] = '8000'
            await app.push_screen(SettingsForm(draft))
            form = app.screen
            ports = form.query_one('#model-port-setting')
            section = form.query_one('#hosted-section', Collapsible)
            self.assertIn(ports, section.query('#model-port-setting'))
            self.assertIn(form.query_one('#local-models'), section.query('#local-models'))
            section.collapsed = False
            await pilot.pause()
            self.assertIn('1 enabled', section.title)
            form.query_one('#network-search-section', Collapsible).collapsed = False
            form.query_one('#network-section', Collapsible).collapsed = False
            await pilot.pause()
            categories = form.query_one('WebsiteGroups')
            destinations = next(label for label in form.query('Label') if str(label.render()).startswith('Additional allowed destinations'))
            self.assertGreaterEqual(destinations.region.y, categories.region.bottom)
            form.query_one('#local-models', Checkbox).value = False
            await pilot.pause()
            self.assertTrue(form.query_one('#model-ports', Input).disabled)
            form.query_one('#network', Select).value = 'unrestricted'
            await pilot.pause()
            self.assertFalse(form.query_one('#network-rules-setting').display)
            form.query_one('#network', Select).value = 'allowlist'
            await pilot.pause()
            self.assertTrue(form.query_one('#network-rules-setting').display)
            form.query_one('#skills-section', Collapsible).collapsed = False
            await pilot.pause()
            recall = form.query_one('#compaction-recall', Select)
            help_text = recall.parent.query_one('.setting-help')
            self.assertEqual(help_text.region.y, recall.region.bottom + 1)
            await pilot.press('escape')
            draft = self.draft()
            draft['options']['web_access']['enabled'] = True
            await app.push_screen(SettingsForm(draft, defaults=True))
            await pilot.pause()
            self.assertFalse(app.screen.query_one('#web-defaults-setting').display)
            await pilot.press('escape')
            await pilot.press('q')

    async def test_create_launches_editor_only_when_selected(self):
        for open_editor in (True, False):
            app = self.app()
            async with app.run_test(size=(80, 24)) as pilot:
                await self.ready(app, pilot)
                draft = self.draft()
                draft['open_editor'] = open_editor
                await app.push_screen(SettingsForm(draft))
                app.screen.submit(draft, {})
                await self.ready(app, pilot)
                self.assertEqual(app.service.calls[0][0], 'create')
                self.assertEqual(['open', 'demo'] in app.service.calls, open_editor)
                self.assertTrue(app.screen.finished)
                self.assertTrue(app.screen.succeeded)
                await pilot.press('escape')
                await self.ready(app, pilot)
                await pilot.press('q')

    async def test_update_completion_reports_whether_editor_reopened(self):
        for fails in (False, True):
            app = self.app()
            async with app.run_test(size=(80, 24)) as pilot:
                await self.ready(app, pilot)
                draft = self.draft()
                draft['open_editor'] = True
                await app.push_screen(SettingsForm(draft, editing=True))
                with patch.object(app.service, 'run', side_effect=ValueError('Cannot open') if fails else None):
                    app.screen.submit(draft, {})
                    await self.ready(app, pilot)
                update, editor = app.jobs
                self.assertEqual(update.result, 'Complete')
                self.assertEqual(editor.result, 'Failed' if fails else 'Complete')
                self.assertIn('Open in browser' if fails else 'reopened client', update.notice)
                self.assertNotIn('Slack', update.notice)
                self.assertNotIn('SSH', update.notice)

    async def test_create_with_pi_opens_the_terminal_after_success(self):
        app = self.app()
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            draft = self.draft()
            draft['editor']['mode'] = 'pi'
            draft['open_editor'] = True
            await app.push_screen(SettingsForm(draft))
            with patch.object(app, 'interactive') as launch:
                app.screen.submit(draft, {})
                await self.ready(app, pilot)
                launch.assert_called_once_with('pi', 'demo')
            self.assertEqual([call[0] for call in app.service.calls], ['create'])
            self.assertEqual(app.jobs[0].result, 'Complete')
            self.assertIs(app.screen, app.screen_stack[0])

    async def test_editor_choice_stays_with_final_action(self):
        for size in ((80, 24), (120, 40)):
            for editing in (False, True):
                app = self.app()
                async with app.run_test(size=size) as pilot:
                    await self.ready(app, pilot)
                    await app.push_screen(SettingsForm(self.draft(), editing=editing))
                    await pilot.pause()
                    form = app.screen
                    choice = form.query_one('#open-editor', Checkbox)
                    actions = form.query_one('.wizard-actions')
                    apply = form.query_one('#apply', Button)
                    self.assertIs(choice.parent, actions)
                    self.assertEqual(apply.region.right, actions.content_region.right)
                    self.assertEqual(apply.region.height, 1)
                    self.assertEqual(choice.region.x, form.query_one('.form').content_region.x)
                    self.assertEqual(choice.region.x, form.query_one('#back').region.x)
                    self.assertEqual(choice.value, not editing)
                    self.assertGreaterEqual(choice.region.y, actions.region.y)
                    self.assertLess(choice.region.bottom, apply.region.y)
                    self.assertLess(apply.region.bottom, form.query_one('Footer').region.y)
                    self.assertGreater(choice.region.y, actions.region.y)
                    form.query_one('#network-search-section', Collapsible).collapsed = False
                    form.query_one('#web-section', Collapsible).collapsed = False
                    form.query_one('#web-section').scroll_visible(top=True, animate=False)
                    await pilot.pause()
                    self.assertGreaterEqual(choice.region.y, actions.region.y)
                    await pilot.press('escape')
                    await pilot.press('q')

    async def test_editor_failure_preserves_successful_creation(self):
        app = self.app()
        def fail_open(args, log):
            raise OSError('VS Code is not installed')
        app.service.run = fail_open
        async with app.run_test(size=(80, 24)) as pilot:
            await self.ready(app, pilot)
            draft = self.draft()
            draft['open_editor'] = True
            await app.push_screen(SettingsForm(draft))
            app.screen.submit(draft, {})
            await self.ready(app, pilot)
            self.assertEqual(app.service.calls[0][0], 'create')
            self.assertTrue(app.screen.finished)
            self.assertEqual(app.screen.job.result, 'Failed')
            self.assertTrue(app.screen.job.title.startswith('Open editor'))
            self.assertFalse(app.screen.job.can_cancel)
            output = '\n'.join(line.text for line in app.screen.query_one(RichLog).lines)
            self.assertIn('VS Code is not installed', output)
            # Opening is separate: a late Cancel cannot delete a completed sandbox.
            await pilot.press('escape')
            await self.ready(app, pilot)
            self.assertEqual(app.jobs[0].result, 'Complete')
            self.assertIs(app.screen, app.screen_stack[0])
            await pilot.press('q')


    async def test_context_actions_and_modal_actions_have_padding(self):
        from ai_sandbox_factory.repository_ui import RepositorySetup
        from ai_sandbox_factory.sandbox_tui import SSHScreen
        for size in ((80, 24), (120, 40), (220, 50)):
            app = self.app()
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                await app.push_screen(SSHScreen(self.record))
                await pilot.pause()
                button = app.screen.query_one('#ssh-repository', Button)
                for ancestor in button.ancestors:
                    if isinstance(ancestor, Collapsible):
                        ancestor.collapsed = False
                button.scroll_visible(animate=False)
                await pilot.pause()
                self.assertGreaterEqual(button.styles.padding.left + button.styles.line_pad, 2)
                self.assertGreaterEqual(button.styles.padding.right + button.styles.line_pad, 2)
                self.assertGreater(button.region.y, app.screen.query_one('#ssh-hosts').region.bottom)
                self.assertEqual(app.screen.query_one('#ssh-hosts').region.height, 5)
                await app.push_screen(RepositorySetup())
                await pilot.pause()
                actions = app.screen.query_one('.dialog-actions')
                save = app.screen.query_one('#repository-add', Button)
                cancel = app.screen.query_one('#repository-cancel', Button)
                self.assertEqual(save.region.right, actions.content_region.right)
                self.assertEqual(save.region.height, 1)
                self.assertEqual(cancel.region.height, save.region.height)
                self.assertGreater(cancel.region.x, actions.content_region.x)
                self.assertGreater(actions.region.y, app.screen.query_one('VerticalScroll').region.bottom)
                self.assertLess(save.region.bottom, size[1] - 1)
                self.assertNotEqual(cancel.styles.background, cancel.parent.parent.styles.background)

    async def test_permission_controls_and_subagents_are_in_their_sections(self):
        app = self.app()
        async with app.run_test(size=(120, 40)) as pilot:
            await self.ready(app, pilot)
            await app.push_screen(SettingsForm(self.draft()))
            app.screen.query_one('#agent-section', Collapsible).collapsed = False
            await pilot.pause()
            approval = app.screen.query_one('#approval', Select)
            explanation = app.screen.query_one('#explain-approval', Button)
            subagents = app.screen.query_one('#subagents', Checkbox)
            inner = app.screen.query_one('#inner-sandbox', Checkbox)
            credentials = app.screen.query_one('#protect-credentials', Checkbox)
            self.assertLess(inner.region.y, credentials.region.y)
            self.assertLess(credentials.region.y, approval.region.y)
            checkbox_copy = {}
            for checkbox in (inner, credentials):
                help_text = app.screen.query_one('#' + checkbox.id + '-help', Static)
                self.assertIs(help_text.parent, checkbox.parent)
                self.assertEqual(help_text.region.y, checkbox.region.bottom)
                self.assertTrue(str(help_text.render()))
                checkbox_copy[checkbox.id] = (str(checkbox.label), str(help_text.render()))
            self.assertIs(approval.parent, explanation.parent.parent)
            self.assertEqual(approval.region.y, explanation.region.bottom + 1)
            explanation.scroll_visible(animate=False)
            await pilot.pause()
            await pilot.click('#explain-approval')
            await pilot.pause()
            help_box = app.screen.query_one('#approval-help')
            rows = list(help_box.query('.approval-mode-help'))
            self.assertEqual(len(rows), len(APPROVAL_MODES))
            for row, (label, _, description) in zip(rows, APPROVAL_MODES.values()):
                self.assertEqual(str(row.query_one(Label).render()), '•')
                self.assertEqual(str(row.query_one('.approval-mode-description', Static).render()),
                                 f'{label} {description}')
            self.assertIn('Settings → Approvals & sandbox.', str(list(help_box.query(Static))[-1].render()))
            close = app.screen.query_one('#close-approval-help', Button)
            self.assertEqual(close.region.height, 1)
            for y in range(close.region.y, close.region.bottom):
                self.assertIs(app.screen.get_widget_at(close.region.x + 1, y)[0], close)
            await pilot.click('#close-approval-help')
            await pilot.pause()
            self.assertIn(app.screen.query_one('#skills-section', Collapsible), subagents.ancestors)
            questions = app.screen.query_one('#question-forms', Checkbox)
            self.assertTrue(questions.value)
            self.assertIn(app.screen.query_one('#skills-section', Collapsible), questions.ancestors)
            questions.value = False
            self.assertFalse(app.screen.collect()[0]['options']['question_forms'])
            credentials = app.screen.query_one('#protect-credentials', Checkbox)
            self.assertTrue(credentials.value)
            self.assertIn(app.screen.query_one('#agent-section', Collapsible), credentials.ancestors)
            inner.value = credentials.value = False
            await pilot.pause()
            for checkbox in (inner, credentials):
                help_text = app.screen.query_one('#' + checkbox.id + '-help', Static)
                self.assertEqual((str(checkbox.label), str(help_text.render())), checkbox_copy[checkbox.id])
            self.assertFalse(app.screen.collect()[0]['options']['protect_credentials'])
            self.assertFalse(app.screen.collect()[0]['options']['inner_sandbox'])
            self.assertTrue(str(app.screen.query_one('#agent-section', Collapsible).title).startswith('Approvals & sandbox'))

    async def test_labels_controls_and_feedback_do_not_create_empty_rows(self):
        from ai_sandbox_factory.sandbox_tui import CreateFromSandbox
        from ai_sandbox_factory.models_ui import ProviderDialog
        for size in ((80, 24), (120, 40)):
            app = self.app()
            async with app.run_test(size=size) as pilot:
                await self.ready(app, pilot)
                await app.push_screen(NewSandbox())
                await pilot.pause()
                for field_id in ('primary-agent', 'profile'):
                    field = app.screen.query_one('#' + field_id)
                    field_label = app.screen.query_one('#' + field_id + '-label', Label)
                    self.assertEqual(field.region.y, field_label.region.bottom + 1)
                    self.assertEqual(field.region.x, field_label.region.x)
                workspace = app.screen.query_one('#workspace')
                label = next(x for x in app.screen.query(Label) if str(x.render()) == 'Workspace')
                self.assertEqual(workspace.region.y, label.region.bottom + 1)
                self.assertLessEqual(app.screen.query_one('#name').region.bottom,
                                     app.screen.query_one('.wizard-actions').region.y)
                await app.pop_screen()
                await app.push_screen(CreateFromSandbox([self.record]))
                await pilot.pause()
                self.assertEqual(app.screen.query_one('#copy-source').region.height, 1)
                await app.pop_screen()
                await app.push_screen(ProviderDialog())
                feedback = app.screen.query_one('#hosted-error', Static)
                self.assertFalse(feedback.display)
                feedback.update('Enter an API key.')
                await pilot.pause()
                self.assertTrue(feedback.display)
                self.assertTrue(feedback.has_class('error'))
                self.assertLess(app.screen.query_one('#hosted-save').region.bottom, size[1])
                feedback.update('')
                self.assertFalse(feedback.display)
                await app.pop_screen()
                app.start_task('demo', 'Start sandbox', lambda log: log('Ready.'))
                await self.ready(app, pilot)
                button = app.screen.query_one('#job-hide')
                bar = app.screen.query_one('.wizard-actions')
                self.assertIs(button.parent, bar)
                self.assertIs(app.focused, button)
                self.assertGreaterEqual(button.content_region.width, len(str(button.label)))
                self.assertEqual(button.region.x, 3)
                self.assertGreater(button.region.y, bar.region.y)
                self.assertLess(button.region.bottom, app.screen.query_one('Footer').region.y)

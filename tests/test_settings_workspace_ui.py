"""Global TUI drafts, grouped review and completion ownership."""
import asyncio
import copy
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from textual.widgets import Button, Checkbox, Input, OptionList, Select, Static, TextArea

from ai_sandbox_factory import settings_controls, settings_draft
from ai_sandbox_factory.settings_workspace_ui import Review, SettingsWorkspace
from test_sandbox_jobs import wait_for
from tui_geometry import StyledApp


def descriptors():
    return [dict(id='resources', label='Resources', fields=[dict(key='memory', label='Memory limit',
        type='text', value='8g')]), dict(id='directory', label='Starting directory', fields=[
        dict(key='working_directory', label='Starting directory', type='text', value='.')]),
        dict(id='destinations', label='Allowed destinations', fields=[dict(key='website_groups',
            label='Website categories', type='multi', value=['one'], choices=[('One','one'),('Two','two'),('Three','three')],
            groups=[dict(id='first',label='Developer services',values=['one','two']),
                    dict(id='second',label='Authentication',values=['three'])])]),
        dict(id='connectors',label='Connectors',fields=[],children=[dict(id='connector:ssh',label='SSH & Git',
            fields=[dict(key='hosts', label='Destinations',type='rows',value=[],columns=[
                dict(key='hostname',label='Hostname',type='text'),dict(key='port',label='Port',type='number',default=22)])])])]


class DraftTests(unittest.TestCase):
    def test_partial_result_preserves_newer_edit_and_only_remaining_key(self):
        provider = dict(id='search-provider:brave', fields=[dict(key='api_key',value=''),
            dict(key='included',value=True)], settings_revision='before')
        draft = settings_draft.Draft([*descriptors(),provider])
        draft.change('resources', {'memory':'12g'})
        draft.change('search-provider:brave', {'api_key':'synthetic-key','included':True,'settings_revision':'before'})
        draft.launched({'id':'job','status':'running'}, {'section_steps':{'resources':['configuration'],
            'search-provider:brave':['configuration','save-keys']}})
        draft.change('resources', {'memory':'16g'})
        current = descriptors()
        current[0]['fields'][0]['value'] = '12g'
        current.append({**provider,'settings_revision':'after'})
        self.assertFalse(draft.reconcile(current, {'id':'other','status':'succeeded','steps':[]}))
        self.assertEqual(draft.values('resources')['memory'],'16g')
        self.assertTrue(draft.reconcile(current, {'id':'job','status':'failed','steps':[
            dict(id='configuration',status='completed'),dict(id='save-keys',status='failed')]}))
        self.assertEqual(draft.edits['resources'], {'memory':'16g'})
        self.assertEqual(draft.edits['search-provider:brave']['settings_revision'],'after')
        self.assertEqual(draft.edits['search-provider:brave']['api_key'],'synthetic-key')

    def test_successful_key_save_is_not_retained_when_packages_fail(self):
        descriptor = dict(id='provider', fields=[dict(key='api_key',value='')],settings_revision='a')
        draft = settings_draft.Draft([descriptor])
        draft.change('provider', {'api_key':'synthetic-key','settings_revision':'a'})
        draft.launched({'id':'job','status':'running'},{'section_steps':{'provider':['configuration','save-keys']}})
        draft.reconcile([{**descriptor,'settings_revision':'b'}], {'id':'job','status':'failed','steps':[
            dict(id='configuration',status='completed'),dict(id='save-keys',status='completed'),
            dict(id='packages',status='failed')]})
        self.assertEqual(draft.edits,{})

    def test_typing_the_previous_value_during_apply_is_a_new_edit(self):
        draft=settings_draft.Draft(descriptors())
        draft.change('resources',{'memory':'12g'})
        draft.launched({'id':'job','status':'running'},{'section_steps':{'resources':['configuration']}})
        draft.change('resources',{'memory':'8g'})
        current=descriptors()
        current[0]['fields'][0]['value']='12g'
        draft.reconcile(current,{'id':'job','status':'succeeded','steps':[dict(id='configuration',status='completed')]})
        self.assertEqual(draft.edits['resources'],{'memory':'8g'})

    def test_forms_submit_only_intentional_changes_and_keep_guard(self):
        draft=settings_draft.Draft([dict(id='features',fields=[dict(key='first',value=True),dict(key='second',value=False)],
                                       settings_revision='shown')])
        draft.change('features',{'first':False,'second':False,'settings_revision':'shown'})
        self.assertEqual(draft.forms(),[{'section':'features','values':{'first':False,'settings_revision':'shown'}}])

    def test_delayed_key_cannot_move_to_a_peer_endpoint(self):
        descriptor=dict(id='search-provider:openai',fields=[dict(key='endpoint',value='https://a.example/v1/responses'),
            dict(key='api_key',value='')],settings_revision='a')
        draft=settings_draft.Draft([descriptor])
        draft.change(descriptor['id'],{'endpoint':'https://a.example/v1/responses','api_key':'synthetic-key','settings_revision':'a'})
        draft.launched({'id':'job','status':'running'},{'section_steps':{descriptor['id']:['configuration','save-keys']}})
        current=copy.deepcopy(descriptor)
        current['fields'][0]['value']='https://b.example/v1/responses'
        current['settings_revision']='b'
        draft.reconcile([current],{'id':'job','status':'failed','steps':[
            dict(id='configuration',status='completed'),dict(id='save-keys',status='failed')]})
        self.assertNotIn('synthetic-key',str(draft.edits))
        self.assertIn('Re-enter',draft.warning)

    def test_discovery_survives_failure_and_clears_after_confirmed_import(self):
        descriptor=dict(id='skills-candidates:one',label='Choose skills',fields=[dict(key='selected',value=[])])
        root=dict(id='skills',label='Skills',fields=[],children=[descriptor])
        draft=settings_draft.Draft([root])
        draft.discovery={'descriptor':descriptor}
        draft.change(descriptor['id'],{'selected':['one']})
        plan={'section_steps':{descriptor['id']:['configuration']}}
        draft.launched({'id':'first','status':'running'},plan)
        draft.reconcile([dict(id='skills',label='Skills',fields=[],children=[])],
            {'id':'first','status':'failed','steps':[dict(id='configuration',status='failed')]})
        self.assertEqual(draft.descriptors[0]['children'],[descriptor])
        self.assertIn(descriptor['id'],draft.edits)
        draft.launched({'id':'second','status':'running'},plan)
        draft.reconcile([dict(id='skills',label='Skills',fields=[],children=[])],
            {'id':'second','status':'succeeded','steps':[dict(id='configuration',status='completed')]})
        self.assertNotIn(descriptor['id'],draft.edits)
        self.assertIsNone(draft.discovery)

    def test_dirty_add_provider_keeps_explicit_include_on_stage_and_review(self):
        descriptor=dict(id='search-provider:openai',action='add-search-provider',fields=[
            dict(key='included',value=True),dict(key='api_key',value='')],settings_revision='a')
        draft=settings_draft.Draft([descriptor])
        values={'included':True,'api_key':'synthetic-key','settings_revision':'a'}
        draft.change(descriptor['id'],values)
        draft.change(descriptor['id'],values,stage=True)
        self.assertIn(descriptor['id'],draft.staged)
        self.assertEqual(draft.forms(),[{'section':descriptor['id'],'values':values}])

    def test_newly_reentered_key_keeps_its_intended_endpoint(self):
        descriptor=dict(id='search-provider:openai',fields=[dict(key='endpoint',value='https://a.example/v1/responses'),
            dict(key='api_key',value='')],settings_revision='a')
        draft=settings_draft.Draft([descriptor])
        first={'endpoint':'https://a.example/v1/responses','api_key':'synthetic-a','settings_revision':'a'}
        draft.change(descriptor['id'],first)
        draft.launched({'id':'job','status':'running'},{'section_steps':{descriptor['id']:['configuration','save-keys']}})
        draft.change(descriptor['id'],{**first,'endpoint':'https://b.example/v1/responses'})
        self.assertEqual(draft.values(descriptor['id'])['api_key'],'')
        draft.change(descriptor['id'],{**first,'endpoint':'https://b.example/v1/responses','api_key':'synthetic-b'})
        draft.reconcile([descriptor],{'id':'job','status':'succeeded','steps':[
            dict(id='configuration',status='completed'),dict(id='save-keys',status='completed')]})
        self.assertEqual(draft.edits[descriptor['id']]['api_key'],'synthetic-b')
        self.assertEqual(draft.edits[descriptor['id']]['endpoint'],'https://b.example/v1/responses')

    def test_failed_removal_cannot_be_rebound_to_another_endpoint(self):
        descriptor=dict(id='search-provider:openai',fields=[dict(key='endpoint',value='https://a.example/v1/responses'),
            dict(key='remove_key',value=False)],settings_revision='a')
        draft=settings_draft.Draft([descriptor])
        draft.change(descriptor['id'],{'endpoint':'https://a.example/v1/responses','remove_key':True,'settings_revision':'a'})
        draft.launched({'id':'job','status':'running'},{'section_steps':{descriptor['id']:['configuration','save-keys']}})
        current=copy.deepcopy(descriptor)
        current['fields'][0]['value']='https://b.example/v1/responses'
        current['settings_revision']='b'
        draft.reconcile([current],{'id':'job','status':'failed','steps':[
            dict(id='configuration',status='completed'),dict(id='save-keys',status='failed')]})
        self.assertFalse(draft.values(descriptor['id']).get('remove_key'))


class WorkspaceApp(StyledApp):
    def __init__(self, root):
        super().__init__()
        self.state_root = root
        self.service = type('Service',(),{'config':lambda _,name: {'name':name}})()

    def on_mount(self):
        self.push_screen(SettingsWorkspace('demo'))


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.real_describe = settings_controls.describe
        self.describe = patch.object(settings_controls,'describe',side_effect=lambda *args:copy.deepcopy(descriptors()))
        self.described = self.describe.start()
        self.addCleanup(self.describe.stop)

    async def ready(self, app, pilot):
        await wait_for(pilot,lambda:isinstance(app.screen,SettingsWorkspace) and app.screen.current=='resources'
                       and app.screen.is_mounted and not app.screen._render_owner)
        return app.screen

    async def test_advisor_groups_preserve_selection_and_limit_at_80_columns(self):
        from ai_sandbox_factory.tui_widgets import WrappingCollapsible
        app=WorkspaceApp(self.root)
        async with app.run_test(size=(80,24)) as pilot:
            screen=await self.ready(app,pilot)
            await screen.show_section('advisors')
            providers=next(field for field in screen.fields if field.descriptor['key']=='providers')
            next(choice for choice in providers.query(Checkbox) if choice.choice_key=='codex').value=True
            screen.query_one('#settings-group-advisor-limits',WrappingCollapsible).collapsed=False
            limit=next(field for field in screen.fields if field.descriptor['key']=='max_calls')
            limit.query_one(Input).value='3'
            await pilot.pause()
            await screen.show_section('resources')
            await screen.show_section('advisors')
            await pilot.pause()
            providers=next(field for field in screen.fields if field.descriptor['key']=='providers')
            self.assertTrue(next(choice for choice in providers.query(Checkbox) if choice.choice_key=='codex').value)
            self.assertEqual(next(field for field in screen.fields if field.descriptor['key']=='max_calls').query_one(Input).value,'3')
            self.assertFalse(screen.query_one('#settings-group-advisor-limits',WrappingCollapsible).collapsed)
            self.assertEqual(screen.model.forms()[0]['section'],'advisors')
            self.assertFalse(screen.query_one('#settings-review',Button).disabled)

    async def test_editor_password_group_and_environment_form_preserve_tui_draft_at_80_columns(self):
        from ai_sandbox_factory.tui_widgets import WrappingCollapsible
        app=WorkspaceApp(self.root)
        async with app.run_test(size=(80,24)) as pilot:
            screen=await self.ready(app,pilot)
            await screen.show_section('editor')
            fold=screen.query_one('#settings-group-browser-connection',WrappingCollapsible)
            self.assertTrue(fold.collapsed)
            fold.collapsed=False
            field=lambda key: next(row for row in screen.fields if row.descriptor['key']==key)
            field('password_action').query_one(Select).value='set'
            await pilot.pause()
            private=field('password').query_one(Input)
            self.assertTrue(private.password)
            private.value='synthetic private editor password'
            await pilot.pause()
            await screen.show_section('environment')
            environment=screen.fields[0].query_one(Input)
            environment.value='/synthetic/selected.env'
            await pilot.pause()
            await screen.show_section('editor')
            await pilot.pause()
            self.assertFalse(screen.query_one('#settings-group-browser-connection',WrappingCollapsible).collapsed)
            self.assertEqual(field('password').query_one(Input).value,'synthetic private editor password')
            forms={row['section']:row['values'] for row in screen.model.forms()}
            self.assertEqual(forms['environment']['env_file'],'/synthetic/selected.env')
            self.assertEqual(forms['editor']['password_action'],'set')
            self.assertEqual(forms['editor']['password'],'synthetic private editor password')
            review=screen.query_one('#settings-review',Button)
            self.assertFalse(review.disabled)
            self.assertTrue(review.region.overlaps(screen.region))

    async def test_background_refresh_cannot_replace_new_navigation_or_its_draft(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                app = WorkspaceApp(self.root)
                async with app.run_test(size=(80,24)) as pilot:
                    screen = await self.ready(app, pilot)
                    entered, released = Event(), Event()
                    def delayed(*args):
                        entered.set()
                        if not released.wait(15):
                            raise AssertionError('The delayed settings refresh was not released')
                        if fail:
                            raise ValueError('Obsolete settings refresh failure')
                        return copy.deepcopy(descriptors())
                    self.described.side_effect = delayed
                    worker = screen.refresh_saved()
                    try:
                        await wait_for(pilot, entered.is_set)
                        await screen.show_section('directory')
                        await wait_for(pilot, lambda:screen.fields[0].is_mounted)
                        screen.fields[0].query_one(Input).value = 'keep-this-draft'
                        chosen_field = screen.fields[0]
                        await pilot.pause()
                    finally:
                        released.set()
                        await worker.wait()
                        self.described.side_effect = lambda *args:copy.deepcopy(descriptors())
                    self.assertEqual(screen.current, 'directory')
                    self.assertIs(screen.fields[0], chosen_field)
                    self.assertEqual(screen.fields[0].value(), 'keep-this-draft')
                    self.assertNotIn('Obsolete settings refresh failure', str(screen.query_one('#settings-message').render()))
                    fresh = screen.refresh_saved()
                    await fresh.wait()
                    self.assertEqual(screen.current, 'directory')
                    self.assertEqual(screen.fields[0].value(), 'keep-this-draft')

    async def test_refresh_does_not_claim_a_section_while_navigation_mounts(self):
        app = WorkspaceApp(self.root)
        async with app.run_test(size=(80,24)) as pilot:
            screen = await self.ready(app, pilot)
            target = screen.query_one('#settings-fields')
            remove = target.remove_children
            entered, released = asyncio.Event(), asyncio.Event()
            async def delayed_remove():
                entered.set()
                await released.wait()
                return await remove()
            with patch.object(target, 'remove_children', side_effect=delayed_remove):
                navigation = asyncio.create_task(screen.show_section('directory'))
                worker = None
                try:
                    await entered.wait()
                    self.described.reset_mock()
                    worker = screen.refresh_saved()
                    await wait_for(pilot, lambda:worker.is_finished)
                    await worker.wait()
                    self.described.assert_not_called()
                finally:
                    released.set()
                    await navigation
                    if worker is not None:
                        await worker.wait()
            self.assertEqual(screen.current, 'directory')
            await wait_for(pilot, lambda:bool(screen.fields) and screen.fields[0].is_mounted)
            self.assertEqual(screen.fields[0].descriptor['key'], 'working_directory')

    async def test_navigation_retains_multiple_edits_and_review_on_unchanged_section(self):
        app = WorkspaceApp(self.root)
        with patch('ai_sandbox_factory.settings_workspace_ui.settings_batch.prepare_forms') as prepare:
            prepare.return_value = dict(operation='batch',runtime_effect='live',groups=[
                dict(id='resources',label='Resources',changes=[dict(label='Memory limit',type='text',before='8g',after='12g')]),
                dict(id='directory',label='Starting directory',changes=[dict(label='Starting directory',type='text',before='.',after='src')])],
                notes=['The sandbox stays running.'])
            async with app.run_test(size=(80,24)) as pilot:
                screen = await self.ready(app,pilot)
                screen.fields[0].query_one(Input).value = '12g'
                await pilot.pause()
                await screen.show_section('directory')
                screen.fields[0].query_one(Input).value = 'src'
                await pilot.pause()
                await screen.show_section('connectors')
                self.assertEqual(set(screen.model.edits),{'resources','directory'})
                review = screen.query_one('#settings-review',Button)
                self.assertFalse(review.disabled)
                self.assertGreater(review.region.width,0)
                self.assertGreater(review.region.height,0)
                await pilot.click('#settings-review')
                await wait_for(pilot,lambda:isinstance(app.screen,Review) and app.screen.is_mounted)
                self.assertEqual([row['section'] for row in prepare.call_args.args[2]],['resources','directory'])
                text=' '.join(str(item.render()) for item in app.screen.query(Static))
                self.assertIn('Resources',text)
                self.assertIn('Starting directory',text)
                await pilot.click('#review-back')
                await wait_for(pilot,lambda:app.screen is screen)
                await screen.show_section('directory')
                await pilot.click('#settings-discard')
                self.assertEqual(set(screen.model.edits),{'resources'})
                screen.action_back()
                await pilot.pause()
                app.push_screen(SettingsWorkspace('demo'))
                await self.ready(app,pilot)
                self.assertEqual(app.screen.fields[0].query_one(Input).value,'12g')

    async def test_network_comparison_and_inactive_choices_at_80_columns(self):
        from ai_sandbox_factory import settings_catalog
        from ai_sandbox_factory.tui_widgets import WrappingCollapsible
        state = self.root / 'demo'
        state.mkdir()
        (state / 'allowlist.txt').write_text('example.test:443')
        config = {'name':'demo', 'primary_agent':'pi', 'network':'allowlist', 'options':{}}
        self.described.side_effect = lambda *_: self.real_describe(config, state)
        app = WorkspaceApp(self.root)
        async with app.run_test(size=(80,24)) as pilot:
            await wait_for(pilot, lambda:isinstance(app.screen, SettingsWorkspace) and app.screen.current
                           and not app.screen._render_owner)
            screen = app.screen
            await screen.show_section('destinations')
            choice = screen.query_one(Checkbox)
            choice.value = True
            key = choice.choice_key
            await pilot.pause()
            for mode in ('public-web', 'unrestricted', 'allowlist'):
                await screen.show_section('network')
                screen.query_one('#field-value').value = mode
                await pilot.pause()
                fold = screen.query_one('.network-comparison', WrappingCollapsible)
                self.assertEqual(str(fold.title), 'Compare network modes')
                self.assertIn(settings_catalog.NETWORK_HELP[mode], str(screen.query_one('#mode-description').render()))
                fold.collapsed = False
                await pilot.pause()
                self.assertLessEqual(fold.region.right, 80)
                self.assertIn('website_groups', screen.model.values('destinations'))
                await screen.show_section('destinations')
                self.assertEqual(bool(screen.query(Checkbox)), mode == 'allowlist')
                self.assertIn(key, screen.model.values('destinations')['website_groups'])
                self.assertEqual(screen.model.values('destinations')['allowlist'].strip(), 'example.test:443')
                if mode == 'allowlist':
                    self.assertTrue(next(c for c in screen.query(Checkbox) if c.choice_key == key).value)
                self.assertEqual(bool(screen.fields), mode != 'unrestricted')

    async def test_hermes_voice_discovery_survives_navigation(self):
        state = self.root / 'demo'
        state.mkdir()
        (state / 'allowlist.txt').write_text('')
        config = {'name':'demo','primary_agent':'hermes','network':'allowlist','options':{}}
        self.described.side_effect = lambda *_: self.real_describe(config, state)
        app = WorkspaceApp(self.root)
        async with app.run_test(size=(80,24)) as pilot:
            await wait_for(pilot, lambda:isinstance(app.screen, SettingsWorkspace) and bool(app.screen.current)
                           and not app.screen._render_owner)
            screen = app.screen
            await screen.show_section('models')
            await pilot.pause()
            fold = screen.query_one('#settings-group-voice-output')
            fold.collapsed = False
            def field(key):
                return next(f for f in screen.fields if f.descriptor['key'] == 'voice_output' + key).query_one('#field-value')
            field('').value = True
            field('_port').value = '8092'
            await pilot.pause()
            with patch('ai_sandbox_factory.voice_output.discover',side_effect=[{'models':['synth']},{'models':['sample']}] ):
                for key, value in [('model','synth'),('voice','sample')]:
                    button = screen.query_one('#find-' + key, Button)
                    button.scroll_visible(animate=False)
                    await pilot.pause()
                    self.assertTrue(button.region.overlaps(screen.region))
                    button.focus()
                    await pilot.press('enter')
                    picker = screen.query_one('#pick-' + key)
                    await wait_for(pilot,lambda:picker.display)
                    picker.value = value
                    await pilot.pause()
                    self.assertEqual(field('_'+key).value, value)
            await screen.show_section('resources')
            await screen.show_section('models')
            await pilot.pause()
            self.assertEqual(field('_voice').value, 'sample')
            field('_model').value = 'qwen3-tts'
            await pilot.pause()
            language = screen.query_one('#pick-voice')
            self.assertTrue(language.display)
            self.assertFalse(screen.query_one('#find-voice').display)
            language.value = 'en'
            await pilot.pause()
            await screen.show_section('resources')
            await screen.show_section('models')
            await pilot.pause()
            self.assertEqual(screen.query_one('#pick-voice').value, 'en')
            self.assertEqual(field('_voice').value, 'en')


    async def test_voice_is_collapsed_under_models_and_edits_survive_navigation(self):
        from ai_sandbox_factory.tui_widgets import WrappingCollapsible
        state = self.root / 'demo'
        state.mkdir()
        (state / 'allowlist.txt').write_text('')
        config = {'name':'demo', 'primary_agent':'pi', 'network':'allowlist', 'options':{}}
        self.described.side_effect = lambda *_: self.real_describe(config, state)
        app = WorkspaceApp(self.root)
        async with app.run_test(size=(80, 24)) as pilot:
            await wait_for(pilot, lambda:isinstance(app.screen, SettingsWorkspace) and bool(app.screen.current)
                           and not app.screen._render_owner)
            screen = app.screen
            await screen.show_section('models')
            await pilot.pause()
            fold = screen.query_one('#settings-group-voice-input', WrappingCollapsible)
            self.assertTrue(fold.collapsed)
            self.assertEqual(fold.title, 'Voice input · Off')
            self.assertNotIn('voice-input', {row['id'] for row, _ in screen.rows()})
            manage = screen.query_one('#settings-dedicated', Button)
            self.assertEqual(str(manage.label), 'Manage provider connections…')
            self.assertTrue(manage.region.overlaps(app.screen.region))
            fold.collapsed = False
            await pilot.pause()
            enabled = next(field for field in screen.fields if field.descriptor['key'] == 'voice_input')
            enabled.query_one(Checkbox).value = True
            model = next(field for field in screen.fields if field.descriptor['key'] == 'voice_input_model')
            model.query_one(Input).value = 'speech-demo'
            await pilot.pause()
            self.assertEqual(fold.title, 'Voice input · On')
            await screen.show_section('resources')
            await screen.show_section('models')
            await pilot.pause()
            self.assertFalse(screen.query_one('#settings-group-voice-input', WrappingCollapsible).collapsed)
            model = next(field for field in screen.fields if field.descriptor['key'] == 'voice_input_model')
            self.assertEqual(model.query_one(Input).value, 'speech-demo')
            self.assertFalse(screen.query_one('#settings-review', Button).disabled)
            self.assertEqual(screen.model.forms()[0]['section'], 'models')

    async def test_prompt_sources_keep_custom_buffer_across_navigation(self):
        from ai_sandbox_factory import prompt_controls, prompt_library, registry
        with patch.object(registry, 'root', return_value=self.root / 'library'):
            key = prompt_library.save('Research', 'Use primary sources.')
            descriptor = prompt_controls.describe(None)
            choice = 'library:' + key + ':' + prompt_library.revision(prompt_library.entries()[key])
            self.described.side_effect = lambda *_: copy.deepcopy([*descriptors(), descriptor])
            app = WorkspaceApp(self.root)
            async with app.run_test(size=(80, 24)) as pilot:
                screen = await self.ready(app, pilot)
                await screen.show_section('prompt')
                await wait_for(pilot, lambda:bool(screen.fields) and all(field.is_mounted for field in screen.fields))
                fields = {field.descriptor['key']:field for field in screen.fields}
                fields['prompt_choice'].query_one(Select).value = 'custom'
                await pilot.pause()
                self.assertTrue(fields['prompt_text'].display)
                fields['prompt_name'].query_one(Input).value = 'Keep this draft'
                fields['prompt_text'].query_one(TextArea).load_text('First line.\nSecond line.')
                await pilot.pause()
                for selected in (choice, 'none', 'custom'):
                    fields['prompt_choice'].query_one(Select).value = selected
                    await pilot.pause()
                    self.assertEqual(fields['prompt_text'].value(), 'First line.\nSecond line.')
                    self.assertEqual(fields['prompt_text'].display, selected == 'custom')
                await screen.show_section('resources')
                await screen.show_section('prompt')
                await wait_for(pilot, lambda:bool(screen.fields) and all(field.is_mounted for field in screen.fields))
                values = {field.descriptor['key']:field.value() for field in screen.fields}
                self.assertEqual(values, {'prompt_choice':'custom', 'prompt_name':'Keep this draft',
                                          'prompt_text':'First line.\nSecond line.'})
                self.assertFalse(screen.query_one('#settings-review', Button).disabled)

    async def test_unavailable_prompt_source_keeps_its_exact_selection(self):
        descriptor = dict(id='prompt', label='Custom system prompt add-on', fields=[dict(
            key='prompt_choice', label='Prompt add-on', type='select', value='library:removed:revision',
            choices=[('No add-on', 'none'), ('Custom instructions', 'custom')])])
        self.described.side_effect = lambda *_: copy.deepcopy([*descriptors(), descriptor])
        app = WorkspaceApp(self.root)
        async with app.run_test(size=(80, 24)) as pilot:
            screen = await self.ready(app, pilot)
            await screen.show_section('prompt')
            await wait_for(pilot, lambda:bool(screen.fields) and screen.fields[0].is_mounted)
            self.assertEqual(screen.fields[0].query_one(Select).value, 'library:removed:revision')

    async def test_group_selection_filtering_and_rows_keep_hierarchy(self):
        app=WorkspaceApp(self.root)
        async with app.run_test(size=(100,32)) as pilot:
            screen=await self.ready(app,pilot)
            await screen.show_section('destinations')
            field=screen.fields[0]
            groups=list(field.query('.field-choices'))
            self.assertEqual(len(groups),2)
            field.query_one('#field-filter',Input).value='Two'
            await pilot.pause()
            next(button for button in groups[0].query(Button) if button.name == 'select-all').press()
            await pilot.pause()
            self.assertEqual(set(field.value()),{'one','two'})
            await screen.show_section('connector:ssh')
            field=screen.fields[0]
            field.query_one('#field-add',Button).press()
            await wait_for(pilot,lambda:bool(field._rows))
            await pilot.pause()
            row=field._rows[0]
            inputs=list(row.query(Input))
            inputs[0].value='host.example'
            await pilot.pause()
            self.assertEqual(field.value(),[{'hostname':'host.example','port':22}])
            next(button for button in row.query(Button) if button.name == 'remove-row').press()
            await wait_for(pilot,lambda:not field._rows)
            self.assertEqual(field.value(),[])

    async def test_real_folder_rows_keep_edits_and_review_mount_modes_at_80_columns(self):
        from ai_sandbox_factory import operations
        from ai_sandbox_factory.sandbox_options import write_json
        self.describe.stop()
        with tempfile.TemporaryDirectory(prefix='factory-tui-folder-data-') as data:
            project, reference = Path(data) / 'project', Path(data) / 'reference'
            project.mkdir(); reference.mkdir()
            state = self.root / 'demo'; state.mkdir()
            (state / 'allowlist.txt').write_text('')
            write_json(state / 'config.json', {'name':'demo', 'engine':'podman', 'network':'allowlist',
                'model_providers':[], 'options':{}, 'workspace':str(project), 'memory':'8g', 'subagents':False})
            locks = self.root / 'locks'; locks.mkdir()
            app = WorkspaceApp(self.root)
            app.service = operations.Service(self.root)
            self.addCleanup(app.service.close)
            with patch('ai_sandbox_factory.operation_locks.private_runtime_dir', return_value=locks):
                async with app.run_test(size=(80,24)) as pilot:
                    await wait_for(pilot, lambda:isinstance(app.screen,SettingsWorkspace) and app.screen.is_mounted and bool(app.screen.current) and not app.screen._render_owner)
                    screen = app.screen
                    await screen.show_section('directory')
                    field = next(item for item in screen.fields if item.descriptor['key'] == 'extra_folders')
                    await wait_for(pilot, lambda:field.is_mounted and bool(field.query('#field-add')))
                    field.query_one('#field-add', Button).press()
                    await wait_for(pilot, lambda:len(field._rows) == 1)
                    row = field._rows[0]
                    self.assertTrue(row.query_one(Checkbox).value)
                    inputs = list(row.query(Input))
                    inputs[0].value = str(reference)
                    inputs[1].value = 'reference'
                    row.query_one(Checkbox).value = False
                    await pilot.pause()
                    expected = [{'source':str(reference), 'name':'reference', 'read_only':False}]
                    self.assertEqual(field.value(), expected)
                    await screen.show_section('resources')
                    await screen.show_section('directory')
                    field = next(item for item in screen.fields if item.descriptor['key'] == 'extra_folders')
                    self.assertEqual(field.value(), expected)
                    screen.query_one('#settings-review', Button).press()
                    await wait_for(pilot, lambda:isinstance(app.screen,Review) and app.screen.is_mounted)
                    await pilot.pause()
                    rendered = '\n'.join(str(widget.render()) for widget in app.screen.query(Static))
                    self.assertIn('/mnt/reference', rendered)
                    self.assertIn('read and write', rendered)
                    button = app.screen.query_one('#review-apply', Button)
                    self.assertGreater(button.region.width, 0)
                    self.assertLessEqual(button.region.right, 80)
                    self.assertLessEqual(button.region.bottom, 24)

    async def test_real_descriptors_render_every_shared_section_at_80_columns(self):
        self.describe.stop()
        config = {'name':'demo','engine':'podman','network':'allowlist','model_providers':[],
                  'options':{},'workspace':str(self.root),'memory':'8g','subagents':False}
        state=self.root/'demo'
        state.mkdir()
        (state/'allowlist.txt').write_text('example.test:443\n')
        app=WorkspaceApp(self.root)
        app.service.config=lambda name:copy.deepcopy(config)
        async with app.run_test(size=(80,24)) as pilot:
            await wait_for(pilot,lambda:isinstance(app.screen,SettingsWorkspace) and app.screen.is_mounted and bool(app.screen.current)
                           and not app.screen._render_owner)
            screen=app.screen
            checked=[]
            for descriptor, _ in screen.rows():
                await screen.show_section(descriptor['id'])
                await pilot.pause()
                self.assertEqual(len(screen.fields),len(descriptor['fields']),descriptor['id'])
                for field in screen.fields:
                    self.assertIsNotNone(field.value(),(descriptor['id'],field.descriptor['key']))
                for identifier in ('settings-close','settings-discard','settings-review'):
                    button=screen.query_one('#'+identifier,Button)
                    self.assertGreater(button.region.width,0,identifier)
                    self.assertGreater(button.region.height,0,identifier)
                    self.assertLessEqual(button.region.right,80,identifier)
                    self.assertLessEqual(button.region.bottom,24,identifier)
                checked.append(descriptor['id'])
            self.assertIn('connector:ssh',checked)
            self.assertIn('connector:aws',checked)
            self.assertGreater(len(checked),10)

    async def test_actual_cockpit_keeps_actions_visible_at_all_required_sizes(self):
        from ai_sandbox_factory.sandbox_tui import Cockpit
        from test_tui import FakeService
        config={'engine':'podman','workspace':str(self.root),'options':{},'profile':{'name':'base'}}
        record={'name':'demo','engine':'podman','config':config,'workspace':str(self.root),
                'profile':'base','dev':'running','proxy':'running'}
        for size in ((80,24),(120,40),(220,50)):
            app=Cockpit(self.root,FakeService([record]))
            async with app.run_test(size=size) as pilot:
                app.push_screen(SettingsWorkspace('demo'))
                screen=await self.ready(app,pilot)
                screen.fields[0].query_one(Input).value='12g'
                await pilot.pause()
                for identifier in ('settings-close','settings-discard','settings-review'):
                    button=screen.query_one('#'+identifier,Button)
                    self.assertGreater(button.region.width,0,identifier)
                    self.assertEqual(button.region.height,1,identifier)
                    self.assertLessEqual(button.region.right,size[0],identifier)
                    self.assertLessEqual(button.region.bottom,size[1],identifier)

    async def test_completion_after_close_and_slot_rotation_uses_exact_receipt(self):
        from ai_sandbox_factory.sandbox_tui import Cockpit
        from ai_sandbox_factory.sandbox_jobs_ui import JobDetails
        from test_tui import FakeService
        config={'engine':'podman','workspace':str(self.root),'options':{},'profile':{'name':'base'}}
        record={'name':'demo','engine':'podman','config':config,'workspace':str(self.root),
                'profile':'base','dev':'running','proxy':'running'}
        app=Cockpit(self.root,FakeService([record]))
        job={'id':'exact-job','status':'running'}
        receipt={'id':'exact-job','status':'succeeded','steps':[dict(id='configuration',label='Apply settings',status='completed')]}
        finished=Event()
        removing, release_remove = asyncio.Event(), asyncio.Event()
        async def hold_details_removal(details):
            removing.set()
            await release_remove.wait()
        current=descriptors()
        self.described.side_effect=lambda *args:copy.deepcopy(current)
        plan=dict(operation='batch',runtime_effect='live',groups=[dict(id='resources',label='Resources',changes=[
            dict(label='Memory limit',type='text',before='8g',after='12g')])],
            notes=['The sandbox stays running.'],section_steps={'resources':['configuration']})
        def status(state):
            return {'id':'unrelated-job','status':'running'} if finished.is_set() else job
        with patch('ai_sandbox_factory.settings_workspace_ui.settings_batch.prepare_forms',return_value=plan), \
             patch('ai_sandbox_factory.settings_workspace_ui.settings_jobs.start_job',return_value=job), \
             patch('ai_sandbox_factory.settings_workspace_ui.settings_jobs.job_status',side_effect=status), \
             patch('ai_sandbox_factory.settings_workspace_ui.settings_batch.read_result',return_value=receipt):
            async with app.run_test(size=(80,24)) as pilot:
                app.push_screen(SettingsWorkspace('demo'))
                screen=await self.ready(app,pilot)
                screen.fields[0].query_one(Input).value='12g'
                await pilot.pause()
                screen.query_one('#settings-review',Button).press()
                await wait_for(pilot,lambda:isinstance(app.screen,Review) and app.screen.is_mounted)
                app.screen.query_one('#review-apply',Button).press()
                await wait_for(pilot,lambda:isinstance(app.screen,JobDetails) and app.screen.is_mounted)
                model=screen.model
                with patch.object(JobDetails,'on_unmount',hold_details_removal,create=True):
                    removal=asyncio.ensure_future(app.pop_screen())
                    try:
                        await asyncio.wait_for(removing.wait(),12)
                        # Stack identity changes before the old view finishes removal.
                        self.assertIs(app.screen,screen)
                        self.assertFalse(removal.done())
                    finally:
                        release_remove.set()
                        await removal
                self.assertIs(app.screen,screen)
                screen.action_back()
                await pilot.pause()
                self.assertNotIn(screen,app.screen_stack)
                current[0]['fields'][0]['value']='12g'
                finished.set()
                await wait_for(pilot,lambda:model.submitted is None)
                self.assertEqual(model.result['id'],'exact-job')
                self.assertEqual(model.edits,{})
                app.push_screen(SettingsWorkspace('demo'))
                reopened=await self.ready(app,pilot)
                self.assertIs(reopened.model,model)
                self.assertEqual(reopened.fields[0].query_one(Input).value,'12g')

    async def test_actual_settings_menu_opens_shared_workspace_with_the_selected_category(self):
        from ai_sandbox_factory.sandbox_tui import Cockpit, SettingsMenu
        from test_tui import FakeService
        config={'engine':'podman','workspace':str(self.root),'options':{},'profile':{'name':'base'}}
        record={'name':'demo','engine':'podman','config':config,'workspace':str(self.root),
                'profile':'base','dev':'running','proxy':'running'}
        app=Cockpit(self.root,FakeService([record]))
        async with app.run_test(size=(80,24)) as pilot:
            await wait_for(pilot,lambda:bool(app.records))
            app.perform_action('settings',record=record)
            await wait_for(pilot,lambda:isinstance(app.screen,SettingsMenu) and bool(app.screen.query(OptionList)))
            menu=app.screen
            choices=menu.query_one(OptionList)
            choices.highlighted=next(index for index,(_,action) in enumerate(menu.actions) if action=='resources')
            choices.focus()
            await pilot.press('enter')
            screen=await self.ready(app,pilot)
            self.assertIn(menu,app.screen_stack)
            screen.fields[0].query_one(Input).value='12g'
            await pilot.pause()
            self.assertEqual(screen.model.forms(),[{'section':'resources','values':{'memory':'12g'}}])


if __name__=='__main__':
    unittest.main()

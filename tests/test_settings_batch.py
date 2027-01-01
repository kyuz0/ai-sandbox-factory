"""A combined review retains independent edits from the real form adapters."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import (browser_features, operations, runtime_context, sandbox,
                                settings_batch, settings_controls, settings_jobs, settings_plan, web_access)
from ai_sandbox_factory.sandbox_options import options, write_json


class CombinedSettings(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-settings-batch-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'demo'
        self.state.mkdir()
        (self.state / 'allowlist.txt').write_text('old.example:443\n')
        self.config = {'name': 'demo', 'engine': 'podman', 'network': 'allowlist', 'workspace': str(self.root),
                       'options': {}, 'memory': '8g', 'subagents': False}
        write_json(self.state / 'config.json', self.config)
        locks = self.root / 'locks'
        locks.mkdir()
        locking = patch('ai_sandbox_factory.operation_locks.private_runtime_dir', return_value=locks)
        locking.start()
        self.addCleanup(locking.stop)

    def prepare(self, section, values):
        return section, settings_controls.prepare(self.config, self.state, section, values)

    def test_real_forms_keep_three_sections_and_all_option_edits_in_either_order(self):
        sections = [self.prepare('features', {'subagents': True, 'browser': False}),
                    self.prepare('approvals', {'protect_credentials': False}),
                    self.prepare('resources', {'memory': '12g'})]
        original = copy.deepcopy(self.config)
        forward = settings_batch.compose(self.config, self.state, sections)
        reverse = settings_batch.compose(self.config, self.state, reversed(sections))
        self.assertEqual(forward['changes'], reverse['changes'])
        self.assertEqual(forward['sections'], ['features', 'approvals', 'resources'])
        self.assertEqual([row['label'] for row in forward['groups']],
                         ['Pi features', 'Approvals & sandbox', 'Resources'])
        self.assertFalse(forward['changes']['options']['browser'])
        self.assertFalse(forward['changes']['options']['protect_credentials'])
        self.assertTrue(forward['changes']['subagents'])
        self.assertEqual(forward['changes']['memory'], '12g')
        self.assertEqual(self.config, original)

    def test_local_ports_merge_final_destinations_and_keep_other_provider_settings(self):
        self.config['model_providers'] = [{'name': 'fixture-plugin', 'settings': {'region': 'fixture-region'},
            'manifest': {'settings': {'region': {'type': 'text'}}, 'network': []}}]
        sections = [self.prepare('models', {'local_model_ports': '18080-18081'}),
                    self.prepare('destinations', {'allowlist': 'new.example:443'}),
                    self.prepare('resources', {'memory': '12g'})]
        for selected in (sections, list(reversed(sections))):
            with self.subTest(order=[key for key, _ in selected]):
                plan = settings_batch.compose(self.config, self.state, selected)
                self.assertEqual(plan['changes']['model_providers'], {'fixture-plugin': {'region': 'fixture-region'}, 'local': {}})
                self.assertEqual(set(sandbox.parse_rules(plan['changes']['allowlist'])),
                    {('new.example', 443), ('local-model.internal', 18080), ('local-model.internal', 18081)})
                self.assertNotIn('old.example', plan['changes']['allowlist'])
                self.assertEqual(plan['changes']['memory'], '12g')
                self.assertEqual(plan['section_steps']['models'], ['configuration'])
        self.assertEqual((self.state / 'allowlist.txt').read_text(), 'old.example:443\n')

    def test_hermes_voice_output_review_with_input_and_chat(self):
        self.config.update(primary_agent='hermes', options={})
        changes = {'voice_input':True, 'voice_input_model':'asr', 'voice_input_port':'8091',
                   'voice_output':True, 'voice_output_model':'tts', 'voice_output_port':'8092',
                   'voice_output_voice':'sample', 'local_model_ports':'8000'}
        plan = settings_batch.compose(self.config, self.state, [self.prepare('models', changes)])
        self.assertIn('Voice ID', str(settings_batch.grouped_review(plan['groups'])))
        self.assertEqual(set(sandbox.parse_rules(plan['changes']['allowlist'])), {
            ('old.example',443), ('local-model.internal',8000), ('local-model.internal',8091),
            ('local-model.internal',8092)})

    def test_turning_off_ports_keeps_voice_and_existing_network_rules(self):
        self.config.update(local_model_ports='18080', model_providers=[{'name': 'local', 'settings': {}},
            {'name': 'fixture-plugin', 'settings': {'region': 'fixture-region'},
             'manifest': {'settings': {'region': {'type': 'text'}}, 'network': []}}],
            options={'voice_input': True, 'voice_input_source': 'local', 'voice_input_port': '18080', 'voice_input_model': 'fixture-asr'})
        (self.state / 'allowlist.txt').write_text('old.example:443\nlocal-model.internal:18080\n')
        plan = settings_batch.compose(self.config, self.state, [self.prepare('models', {'local_model_ports': ''})])
        self.assertIsNone(plan['changes']['local_model_ports'])
        self.assertEqual(plan['changes']['model_providers'], {'fixture-plugin': {'region': 'fixture-region'}})
        self.assertNotIn('options', plan['changes'])
        self.assertNotIn('allowlist', plan['changes'])
        self.assertTrue(options(self.config['options'])['voice_input'])

    def test_local_chat_and_voice_ports_share_the_final_gateway_configuration(self):
        for prior_voice, selected_voice in ((None, '18081'), ('18082', '18081'), ('18082', None)):
            with self.subTest(prior=prior_voice, selected=selected_voice):
                self.config['options'] = {'voice_input': bool(prior_voice), 'voice_input_source': 'local',
                    'voice_input_port': prior_voice or '', 'voice_input_model': 'fixture-asr'}
                (self.state / 'allowlist.txt').write_text('old.example:443\n' +
                    (f'local-model.internal:{prior_voice}\n' if prior_voice else ''))
                write_json(self.state / 'config.json', self.config)
                plan = settings_batch.compose(self.config, self.state, [self.prepare('models', {
                    'local_model_ports': '18080', 'voice_input': bool(selected_voice),
                    'voice_input_source': 'local', 'voice_input_port': selected_voice or '',
                    'voice_input_model': 'fixture-asr'})])
                expected = {('old.example', 443), ('local-model.internal', 18080)}
                if selected_voice:
                    expected.add(('local-model.internal', int(selected_voice)))
                self.assertEqual(set(sandbox.parse_rules(plan['changes']['allowlist'])), expected)
                self.assertEqual(settings_batch.preview(operations.Service(self.root), 'demo', plan)['runtime_effect'], 'replace')

    def test_local_port_form_rejects_invalid_values_and_native_clients_without_mutation(self):
        for value in ('70000', '18081-18080', 'bad-port'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Host-local model ports .*cannot be used'):
                settings_batch.compose(self.config, self.state, [self.prepare('models', {'local_model_ports': value})])
        native = {**self.config, 'primary_agent': 'codex'}
        with self.assertRaisesRegex(ValueError, 'not available'):
            settings_controls.prepare(native, self.state, 'models', {'local_model_ports': '18080'})
        self.assertEqual((self.state / 'allowlist.txt').read_text(), 'old.example:443\n')

    def test_disabling_ports_and_switching_to_unrestricted_uses_the_combined_choice(self):
        self.config.update(local_model_ports='18080', model_providers=[{'name': 'local', 'settings': {}}])
        plan = settings_batch.compose(self.config, self.state, [self.prepare('models', {'local_model_ports': ''}),
            self.prepare('network', {'network': 'unrestricted'})])
        self.assertIsNone(plan['changes']['local_model_ports'])
        self.assertEqual(plan['changes']['model_providers'], {})
        self.assertEqual(plan['changes']['allowlist'], '')
        self.assertEqual(plan['changes']['network'], 'unrestricted')
        write_json(self.state / 'config.json', self.config)
        review = settings_batch.preview(operations.Service(self.root), 'demo', plan)
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertTrue(any('Unrestricted networking has no active allowlist.' in note for note in review['notes']))

    def test_local_port_review_uses_native_preview_and_keeps_raw_update_validation(self):
        plan = settings_batch.compose(self.config, self.state, [self.prepare('models', {'local_model_ports': '18080'})])
        service = operations.Service(self.root)
        review = settings_batch.preview(service, 'demo', plan)
        self.assertEqual(review['runtime_effect'], 'replace')
        self.assertTrue(any('adds their required destinations' in note for note in review['notes']))
        # Raw CLI/API callers supply their intended rules explicitly. The form
        # compiler adds destinations only for the reviewed form operation.
        with self.assertRaisesRegex(ValueError, 'Add local-model.internal:18080 to the allowlist'):
            service.preview_settings('demo', {'local_model_ports': '18080'})

    def test_local_ports_use_native_engine_and_network_restrictions_and_trim_outer_space(self):
        plan = settings_batch.compose(self.config, self.state, [self.prepare('models', {'local_model_ports': ' 18080 '})])
        self.assertEqual(plan['changes']['local_model_ports'], '18080')
        self.assertEqual(self.prepare('models', {'local_model_ports': '   '})[1]['changes'], {})
        docker = {**self.config, 'engine': 'docker'}
        with self.assertRaisesRegex(ValueError, 'Host-local models require rootless Podman'):
            settings_batch.compose(docker, self.state, [self.prepare('models', {'local_model_ports': '18080'})])
        models = self.prepare('models', {'local_model_ports': '18080'})
        plan = settings_batch.compose({**self.config, 'network': 'unrestricted'}, self.state, [models])
        self.assertEqual(plan['changes']['local_model_ports'], '18080')
        self.assertFalse(plan['changes'].get('allowlist'))
        plan = settings_batch.compose(self.config, self.state, [models, self.prepare('network', {'network': 'unrestricted'})])
        self.assertEqual(plan['changes']['local_model_ports'], '18080')
        self.assertEqual(plan['changes']['allowlist'], '')

    def test_add_and_choose_provider_in_same_review(self):
        self.config['options'] = options()
        revision = browser_features.web_search(self.config)['settings_revision']
        edits = [('web-search', {'enabled': True, 'search_mode': 'searxng,exa'}),
                 ('search-provider:searxng', {'included': True, 'endpoint': 'https://search.example.org'})]
        prepared = [(key, browser_features.prepare_search(self.config, key,
                     {**fields, 'settings_revision': revision}, batch=True)) for key, fields in edits]
        for sections in (prepared, prepared[::-1]):
            plan = settings_batch.compose(self.config, self.state, sections)
            self.assertEqual(list(web_access.active(plan['changes']['options']['web_access'])), ['searxng', 'exa'])
        with self.assertRaises(ValueError):
            settings_batch.compose(self.config, self.state, prepared[:1])

    def test_search_provider_edits_merge_with_mode_and_other_options(self):
        providers = {name: web_access.provider_settings(name, {'has_key': True})
                     for name in ('brave', 'tavily')}
        self.config['options'] = options({'web_access': {'enabled': False, 'mode': 'auto', 'providers': providers}})
        revision = browser_features.web_search(self.config)['settings_revision']
        sections = [self.prepare('web-search', {'enabled': True, 'settings_revision': revision}),
                    self.prepare('search-provider:brave', {'included': False, 'settings_revision': revision}),
                    self.prepare('search-provider:openai', {'included': True, 'api_key': 'synthetic-search-key',
                                                          'settings_revision': revision}),
                    self.prepare('features', {'browser': False})]
        plan = settings_batch.compose(self.config, self.state, sections)
        value = plan['changes']['options']['web_access']
        self.assertTrue(value['enabled'])
        self.assertNotIn('brave', value['providers'])
        self.assertIn('tavily', value['providers'])
        self.assertIn('openai', value['providers'])
        self.assertFalse(value['providers']['openai']['has_key'])
        self.assertFalse(plan['changes']['options']['browser'])
        self.assertEqual(plan['web_keys'], {'openai': 'synthetic-search-key'})
        self.assertEqual(plan['clear_keys'], ['brave'])
        self.assertNotIn('synthetic-search-key', str(plan['groups']))
        self.assertNotIn('synthetic-search-key', str(plan['changes']))

    def test_connector_membership_and_operation_removals_do_not_restore_another_form(self):
        self.config.update(connector_ids=['one', 'two'], connector_operations={'one': ['read'], 'two': ['read']})
        sections = [('connector:one', {'title': 'First service', 'changes': {
            'connector_ids': ['two'], 'connector_operations': {'two': ['read']},
            'expected_connector_ids': ['one', 'two'],
            'expected_connector_operations': self.config['connector_operations']}}),
                    ('connector:three', {'title': 'Third service', 'changes': {
                        'connector_ids': ['one', 'two', 'three'],
                        'connector_operations': {'one': ['read'], 'two': ['read'], 'three': ['list']},
                        'expected_connector_ids': ['one', 'two'],
                        'expected_connector_operations': self.config['connector_operations'],
                        'expected_connector_routes': {'three': {'list': 'https://api.example/list'}}}})]
        changes = settings_batch.compose(self.config, self.state, sections)['changes']
        self.assertEqual(changes['connector_ids'], ['three', 'two'])
        self.assertEqual(changes['connector_operations'], {'two': ['read'], 'three': ['list']})
        self.assertEqual(changes['expected_connector_ids'], ['one', 'two'])
        self.assertEqual(changes['expected_connector_routes'], {'three': {'list': 'https://api.example/list'}})

    def test_operation_only_edit_keeps_explicit_connector_membership(self):
        self.config.update(connector_ids=['one'], connector_operations={'one': ['read']})
        plan = settings_batch.compose(self.config, self.state, [('connector:one', {'title': 'First service', 'changes': {
            'connector_ids': ['one'], 'connector_operations': {'one': ['write']},
            'expected_connector_ids': ['one'], 'expected_connector_operations': {'one': ['read']}}})])
        self.assertEqual(plan['changes']['connector_ids'], ['one'])
        from ai_sandbox_factory import connector_settings
        candidate = connector_settings.proposed_settings(self.config, plan['changes'])
        self.assertEqual(candidate['connector_operations'], {'one': ['write']})

    def test_native_approval_and_search_are_merged_into_options_with_other_sections(self):
        self.config['primary_agent'] = 'codex'
        plan = settings_batch.compose(self.config, self.state, [
            self.prepare('approvals', {'native_approval': 'manual'}),
            self.prepare('web-search', {'codex_web_search': True}),
            self.prepare('resources', {'memory': '16g'})])
        self.assertNotIn('native_approval', plan['changes'])
        self.assertEqual(plan['changes']['options']['native_approval'], 'manual')
        self.assertTrue(plan['changes']['options']['codex_web_search'])
        self.assertEqual(plan['changes']['memory'], '16g')

    def test_native_approval_and_search_together_save_without_replacing_workspace(self):
        from ai_sandbox_factory import primary_workspace
        for agent in ('codex','claude','agy'):
            with self.subTest(agent=agent):
                key=primary_workspace.WEB_SEARCH_OPTIONS[agent]
                self.config.update(primary_agent=agent,options={'native_approval':'automatic',key:False})
                write_json(self.state/'config.json',self.config)
                plan=settings_batch.prepare_forms(operations.Service(self.root),'demo',[
                    {'section':'approvals','values':{'native_approval':'manual'}},
                    {'section':'web-search','values':{key:True}}])
                self.assertEqual(plan['runtime_effect'],'restart')
                with patch('ai_sandbox_factory.primary_agents.prepare_workspace',autospec=True) as prepare, \
                     patch('ai_sandbox_factory.primary_agents.write_context',autospec=True), \
                     patch('ai_sandbox_factory.primary_agents.refresh_workspace_settings',autospec=True), \
                     patch.object(sandbox,'build',side_effect=AssertionError('Preference changes must not rebuild')), \
                     patch.object(sandbox,'run',side_effect=AssertionError('Preference changes must not stop or replace containers')):
                    settings_batch.apply_configuration(self.config,self.state,plan)
                saved=json.loads((self.state/'config.json').read_text())
                self.assertEqual(saved['options']['native_approval'],'manual')
                self.assertTrue(saved['options'][key])
                prepare.assert_called_once()

    def test_review_keeps_provider_and_connector_parents_and_names(self):
        groups=[{'id':'web-search','label':'Web Search','changes':[]},
                {'id':'resources','label':'Resources','changes':[]},
                {'id':'search-provider:openai','label':'Web Search','changes':[]},
                {'id':'search-provider:brave','label':'Web Search','changes':[]},
                {'id':'connector:ssh','label':'SSH & Git','changes':[]},
                {'id':'connector:aws','label':'AWS','changes':[]}]
        review=settings_batch.grouped_review(groups)
        self.assertEqual([row['label'] for row in review],['Web Search','Resources','Connectors'])
        self.assertEqual([row['label'] for row in review[0]['children']],
                         ['Search settings',web_access.SERVICES['openai'][0],web_access.SERVICES['brave'][0]])
        self.assertEqual([row['label'] for row in review[2]['children']],['SSH & Git','AWS'])
        self.assertEqual(groups[2]['label'],'Web Search')

    def test_import_without_other_edits_reviews_replacement_before_library_changes(self):
        source=self.root/'skill-source'
        source.mkdir()
        (source/'SKILL.md').write_text('---\nname: batch-example\ndescription: A synthetic skill\n---\nRead the example.\n')
        rows=browser_features.discover_skills(str(source))
        identifier='skills-candidates:example'
        discovered={'descriptor':{'id':identifier},'rows':rows,'source':str(source),'ref':''}
        prepared=browser_features.prepare_import(self.config,discovered,
            {'section':identifier,'values':{'selected':[rows[0]['id']]}})
        plan=settings_batch.compose(self.config,self.state,[(identifier,prepared)])
        with patch('ai_sandbox_factory.skill_library.install') as install:
            review=settings_batch.preview(operations.Service(self.root),'demo',plan)
        install.assert_not_called()
        self.assertEqual(review['runtime_effect'],'replace')
        self.assertTrue(any('stopping work' in line for line in review['notes']))
        self.assertTrue(any('manually installed' in line for line in review['notes']))

    def test_import_with_save_only_edits_reviews_the_actual_replacement(self):
        source = self.root / 'skill-source'
        source.mkdir()
        (source / 'SKILL.md').write_text('---\nname: batch-example\ndescription: A synthetic skill\n---\nRead the example.\n')
        rows = browser_features.discover_skills(str(source))
        identifier = 'skills-candidates:example'
        discovered = {'descriptor': {'id': identifier}, 'rows': rows, 'source': str(source), 'ref': ''}
        imported = browser_features.prepare_import(self.config, discovered,
            {'section': identifier, 'values': {'selected': [rows[0]['id']]}})
        (self.root / 'notes').mkdir()
        for agent, section, values in (
                ('pi', 'directory', {'working_directory': 'notes'}),
                ('codex', 'web-search', {'codex_web_search': True}),
                ('pi', 'reviewer', None)):
            with self.subTest(agent=agent, section=section):
                self.config['primary_agent'] = agent
                write_json(self.state / 'config.json', self.config)
                selected = self.prepare(section, values) if values is not None else (
                    section, {'title': 'Reviewer model', 'changes': {'approval_model': 'synthetic/model'}})
                plan = settings_batch.compose(self.config, self.state, [selected, (identifier, imported)])
                if values is None:
                    self.assertEqual(plan['changes']['options']['approval_model'], 'synthetic/model')
                self.assertNotIn('codex_web_search', plan['changes'])
                with patch('ai_sandbox_factory.skill_library.install') as install:
                    review = settings_batch.preview(operations.Service(self.root), 'demo', plan)
                install.assert_not_called()
                self.assertEqual(review['runtime_effect'], 'replace')
                self.assertTrue(any('manually installed' in line for line in review['notes']))

    def test_mixed_connector_update_uses_one_journaled_replacement_and_honors_cancellation(self):
        from ai_sandbox_factory import profile_replacement
        self.config.update(profile=sandbox.load_profile('base'), uid=1000, gid=1000, connector_ids=['removed'],
                           connector_operations={'removed': ['read']})
        original = copy.deepcopy(self.config)
        manifest = self.state / 'connector-manifests' / 'removed.json'
        manifest.parent.mkdir()
        manifest.write_text('synthetic previous snapshot')
        changes = {'connector_ids': [], 'memory': '2g'}
        final = {**self.config, 'connector_ids': [], 'connector_operations': {}, 'memory': '2g'}
        for cancelled in (True, False):
            with self.subTest(cancelled=cancelled):
                write_json(self.state / 'config.json', original)
                manifest.write_text('synthetic previous snapshot')
                gate = self.root / ('cancelled' if cancelled else 'accepted')
                if cancelled:
                    gate.mkdir()
                with patch.object(sandbox, 'inspect', return_value=None), \
                        patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 1, '', '')), \
                        patch.object(sandbox, 'prepare_settings', return_value=(copy.deepcopy(final), 'rules')), \
                        patch.object(sandbox, 'build') as build, \
                        patch.object(profile_replacement, 'apply', side_effect=lambda _old, new, state, **_kw: write_json(state / 'config.json', new)) as replace, \
                        patch.object(runtime_context, 'publish_saved'):
                    sandbox.apply_settings(original, self.state, changes, apply_gate=gate,
                                           revision=settings_plan.revision(self.state))
                build.assert_called_once()
                self.assertEqual(replace.call_count, 0 if cancelled else 1)
                self.assertEqual(operations.Service(self.root).config('demo')['memory'], '8g' if cancelled else '2g')
                self.assertEqual(manifest.exists(), cancelled)
                self.assertFalse((self.state / 'profile-preparation').exists())

    def test_mixed_connector_update_rejects_invalid_input_and_stale_review_before_preparation(self):
        for changes, reason, revision in (
                ({'connector_ids': [], 'unknown': True}, 'unknown', None),
                ({'connector_ids': [], 'memory': '2g', 'connector_operations': {'other': ['read']}}, 'other', None),
                ({'connector_ids': [], 'memory': '2g'}, 'changed after review', 'stale')):
            with self.subTest(changes=changes), patch.object(sandbox, 'prepare_settings') as prepare:
                with self.assertRaisesRegex(ValueError, reason):
                    sandbox.apply_settings(self.config, self.state, changes, revision=revision)
                prepare.assert_not_called()

    def test_network_mode_clears_rules_in_a_composite_edit_and_preserves_other_edits(self):
        plan = settings_batch.compose(self.config, self.state, [
            self.prepare('destinations', {'allowlist': 'new.example:443\n'}),
            self.prepare('network', {'network': 'unrestricted'}),
            self.prepare('resources', {'memory': '16g'})])
        self.assertEqual(plan['changes'], {'network': 'unrestricted', 'allowlist': '', 'memory': '16g'})

    def test_unrestricted_ignores_unfinished_rules_in_either_form_order(self):
        sections = [self.prepare('destinations', {'allowlist': 'unfinished:'}),
                    self.prepare('network', {'network': 'unrestricted'})]
        for forms in (sections, reversed(sections)):
            plan = settings_batch.compose(self.config, self.state, forms)
            self.assertEqual(plan['changes'], {'network': 'unrestricted', 'allowlist': ''})
            self.assertNotIn('destinations', plan['sections'])
        unrestricted = {**self.config, 'network': 'unrestricted'}
        for changes in ({}, {'network': 'unrestricted'}):
            result = settings_plan.normalize(unrestricted, self.state,
                {**changes, 'allowlist': 'unfinished:', 'memory': '4g'})
            self.assertEqual(result, {'memory': '4g'})
        with self.assertRaises(ValueError):
            settings_plan.normalize(unrestricted, self.state, {'network': 'allowlist', 'allowlist': 'unfinished:'})

    def test_stale_search_form_is_checked_against_the_saved_config(self):
        revision = browser_features.web_search(self.config)['settings_revision']
        self.prepare('web-search', {'enabled': False, 'settings_revision': revision})
        with self.assertRaisesRegex(ValueError, 'Web Search changed'):
            self.prepare('search-provider:openai', {'included': True, 'settings_revision': 'stale'})

    def test_packages_are_separate_from_configuration_and_grouped_without_repeated_install(self):
        plan = settings_batch.compose(self.config, self.state, [
            self.prepare('packages', {'packages': 'jq poppler-utils'}),
            self.prepare('resources', {'memory': '16g'})])
        self.assertEqual(plan['packages'], ['jq', 'poppler-utils'])
        self.assertEqual(plan['changes'], {'memory': '16g'})
        self.assertEqual(plan['groups'][0]['changes'][0]['after'], ['jq', 'poppler-utils'])

    def test_conflicting_edits_are_reported_before_execution(self):
        with self.assertRaisesRegex(ValueError, 'memory.*disagree'):
            settings_batch.compose(self.config, self.state, [
                ('first', {'title': 'First', 'changes': {'memory': '12g'}}),
                ('second', {'title': 'Second', 'changes': {'memory': '16g'}})])
        with self.assertRaisesRegex(ValueError, 'more than once'):
            settings_batch.compose(self.config, self.state, [
                self.prepare('resources', {'memory': '12g'}),
                self.prepare('resources', {'memory': '12g'})])

    def test_echoed_unchanged_values_neither_override_edits_nor_create_a_replacement(self):
        before = options(self.config.get('options'))
        plan = settings_batch.compose(self.config, self.state, [
            ('echo', {'title': 'Echo', 'changes': {'memory': '8g', 'options': before}}),
            self.prepare('resources', {'memory': '12g'})])
        self.assertEqual(plan['changes'], {'memory': '12g'})
        credentials = settings_batch.compose(self.config, self.state, [
            ('key', {'title': 'Key', 'changes': {'options': before}, 'web_keys': {'openai': 'synthetic'}})])
        self.assertEqual(credentials['changes'], {})

    def test_real_apply_settings_call_saves_a_starting_directory_without_replacement(self):
        (self.root / 'notes').mkdir()
        with patch.object(runtime_context, 'publish_saved'), patch.object(sandbox, 'build') as build:
            settings_batch.apply_configuration(self.config, self.state, {'changes': {'working_directory': 'notes'}})
        self.assertEqual(operations.Service(self.root).config('demo')['working_directory'], 'notes')
        build.assert_not_called()

    def test_batch_entry_point_preserves_the_failure_diagnostic_with_null_keys(self):
        script = '''
import sys
from pathlib import Path
from ai_sandbox_factory import operation_locks, settings_batch
state=Path(sys.argv[1])
operation_locks.private_runtime_dir=lambda: state.parent/'locks'
sys.argv=['settings_batch',str(state),sys.argv[2],'6'*32,'0']
raise SystemExit(settings_batch.main())
'''
        result = subprocess.run([sys.executable, '-B', '-c', script, str(self.state), settings_plan.revision(self.state)],
            input=json.dumps({'plan': {'changes': {'unrecognized_field': 'synthetic'}}, 'keys': None}),
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('Unknown editable sandbox settings: unrecognized_field', result.stderr)
        self.assertNotIn('AttributeError', result.stderr)

    def test_stopped_workspace_rejects_all_changes_before_a_package_install(self):
        plan = settings_batch.compose(self.config, self.state, [
            self.prepare('resources', {'memory': '12g'}),
            self.prepare('packages', {'packages': 'jq'})])
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': False}}), \
                patch.object(settings_batch, 'apply_configuration') as apply:
            with self.assertRaisesRegex(ValueError, 'Start this sandbox'):
                settings_batch.execute(self.state, plan, settings_plan.revision(self.state), '1' * 32, 0)
        apply.assert_not_called()
        self.assertEqual(operations.Service(self.root).config('demo')['memory'], '8g')
        self.assertFalse(settings_batch.receipt_path(self.state, '1' * 32).exists())

    def test_configuration_and_final_container_are_used_before_install_and_partial_failure_is_durable(self):
        plan = settings_batch.compose(self.config, self.state, [
            self.prepare('resources', {'memory': '12g'}),
            self.prepare('packages', {'packages': 'jq'})])
        observed = []

        def apply(config, state, changes, *, apply_gate=None):
            observed.append('configuration')
            write_json(state / 'config.json', {**config, **changes, 'applied_container': 'replacement'})

        def install(config, packages, gate, *, state, pass_fds=()):
            self.assertEqual(state, self.state)
            self.assertGreaterEqual(len(pass_fds), 2)
            observed.append(('install', config['memory'], config['applied_container'], packages))
            raise ValueError('Synthetic APT failure (exit 100): package index unavailable. Retry after checking the repository.')

        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
                patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply), \
                patch.object(runtime_context, 'publish_saved') as publish, \
                patch.object(settings_batch.system_packages, 'install', side_effect=install):
            with self.assertRaisesRegex(ValueError, 'exit 100'):
                settings_batch.execute(self.state, plan, settings_plan.revision(self.state), '2' * 32, 0)
        self.assertEqual(observed, ['configuration', ('install', '12g', 'replacement', ['jq'])])
        publish.assert_called_once_with(self.state)
        receipt = json.loads(settings_batch.receipt_path(self.state, '2' * 32).read_text())
        self.assertEqual([row['status'] for row in receipt['steps']], ['completed', 'failed'])
        self.assertIn('exit 100', receipt['steps'][1]['error'])
        self.assertEqual(operations.Service(self.root).config('demo')['memory'], '12g')

    def test_result_write_failure_does_not_relabel_a_confirmed_effect_as_failed(self):
        import errno
        from ai_sandbox_factory import request_access
        plan = settings_batch.compose(self.config, self.state, [self.prepare('resources', {'memory': '12g'})])
        durable = request_access._write
        writes = 0

        def record(path, value):
            nonlocal writes
            writes += 1
            if writes == 3:
                raise OSError(errno.ENOSPC, 'Synthetic receipt storage is full')
            return durable(path, value)

        def apply(config, state, changes, *, apply_gate=None):
            receipt = json.loads(settings_batch.receipt_path(state, '5' * 32).read_text())
            self.assertEqual(receipt['steps'][0]['status'], 'running')
            write_json(state / 'config.json', {**config, **changes})

        with patch.object(request_access, '_write', side_effect=record), \
                patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply) as effect, \
                patch.object(runtime_context, 'publish_saved'):
            with self.assertRaisesRegex(ValueError, 'completed, but Factory could not record'):
                settings_batch.execute(self.state, plan, settings_plan.revision(self.state), '5' * 32, 0)
        self.assertEqual(effect.call_count, 1)
        receipt = json.loads(settings_batch.receipt_path(self.state, '5' * 32).read_text())
        self.assertEqual(receipt['steps'][0]['status'], 'completed')
        self.assertIn('Synthetic receipt storage is full', receipt['recording_error'])
        self.assertEqual(operations.Service(self.root).config('demo')['memory'], '12g')

    def test_worker_death_keeps_completed_and_uncertain_steps_without_replaying(self):
        identifier = '3' * 32
        write_json(settings_jobs.directory(self.state) / 'job.json',
                   {'id': identifier, 'operation': 'batch', 'status': 'running'})
        script = '''
import json, os, signal, sys
from pathlib import Path
from ai_sandbox_factory import operation_locks, runtime_context, sandbox, settings_batch, settings_plan
from ai_sandbox_factory.sandbox_options import write_json
state=Path(sys.argv[1])
operation_locks.private_runtime_dir=lambda: state.parent/'locks'
sandbox.inspect=lambda *_: {'State': {'Running': True}}
runtime_context.publish_saved=lambda *_: None
def apply(config,state,changes,*,apply_gate=None): write_json(state/'config.json',{**config,**changes})
sandbox.apply_settings=apply
def terminate(*_,**kwargs): os.kill(os.getpid(),signal.SIGKILL)
settings_batch.system_packages.install=terminate
plan={'operation':'batch','changes':{'memory':'12g'},'packages':['jq']}
settings_batch.execute(state,plan,settings_plan.revision(state),'3'*32,0)
'''
        result = subprocess.run([sys.executable, '-B', '-c', script, str(self.state)], capture_output=True, text=True)
        self.assertEqual(result.returncode, -9, result.stderr)
        job = settings_jobs.job_status(self.state)
        self.assertEqual(job['status'], 'interrupted')
        self.assertEqual([row['status'] for row in job['steps']], ['completed', 'uncertain'])
        self.assertEqual(operations.Service(self.root).config('demo')['memory'], '12g')
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
                patch.object(settings_batch.system_packages, 'install') as install:
            with self.assertRaisesRegex(ValueError, 'already has an execution receipt'):
                settings_batch.execute(self.state, {'changes': {}, 'packages': ['jq']},
                                       settings_plan.revision(self.state), identifier, 0)
        install.assert_not_called()

    def test_profile_and_settings_share_the_final_preparation_and_one_replacement(self):
        from contextlib import nullcontext
        from ai_sandbox_factory import profile_edit, profile_replacement, profile_runtime, profile_services
        original = self.config
        profile = {'operation': 'profile-apply', 'profile_revision': '1' * 16, 'runtime_effect': 'replace'}
        changed_profile = {**original, 'profile': {'name': 'edited', 'digest': 'synthetic'}}
        final = {**changed_profile, 'memory': '12g'}
        with patch.object(profile_edit, 'prepare_apply', return_value=(changed_profile, {})), \
                patch.object(sandbox, 'prepare_settings', return_value=(final, 'rules')) as prepare, \
                patch.object(sandbox, 'image_graph', return_value=nullcontext()), \
                patch.object(sandbox, 'build') as build, \
                patch.object(profile_replacement, 'prepared_services', return_value=nullcontext(lambda: None)), \
                patch.object(profile_replacement, 'apply') as replace, \
                patch.object(profile_runtime, 'select'), patch.object(profile_services, 'validate_update'), \
                patch.object(profile_services, 'up'), patch.object(profile_services, 'ready'):
            settings_batch.apply_configuration(original, self.state,
                {'changes': {'memory': '12g'}, 'profile': profile})
        prepare.assert_called_once_with(changed_profile, self.state, {'memory': '12g'})
        build.assert_called_once_with(final, self.state)
        replace.assert_called_once_with(original, final, self.state, text='rules',
                                        allow_service_changes=True, retain_previous=True)

    def test_key_failure_after_configuration_keeps_new_settings_and_never_restores_an_old_key_to_a_new_endpoint(self):
        self.check_key_failure(after_configuration=True, fail_save=True)

    def test_configuration_failure_restores_a_key_only_when_its_original_endpoint_remains(self):
        self.check_key_failure(after_configuration=False, fail_save=False)

    def test_failed_configuration_at_a_new_endpoint_does_not_receive_the_old_key(self):
        self.check_key_failure(after_configuration=True, fail_save=False)

    def check_key_failure(self, *, after_configuration, fail_save):
        old_secret, new_secret = 'synthetic-old-search-key', 'synthetic-new-search-key'
        row = web_access.provider_settings('openai', {'endpoint': 'https://old.example/v1/responses', 'has_key': True})
        self.config['options'] = options({'web_access': {'enabled': True, 'mode': 'openai', 'providers': {'openai': row}}})
        write_json(self.state / 'config.json', self.config)
        revision = browser_features.web_search(self.config)['settings_revision']
        plan = settings_batch.compose(self.config, self.state, [
            self.prepare('search-provider:openai', {'included': True, 'endpoint': 'https://new.example/v1/responses',
                'api_key': new_secret, 'settings_revision': revision}),
            self.prepare('resources', {'memory': '12g'})])
        supplied = []

        def run(argv, **kwargs):
            if '--bindings' in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({'version': 1, 'expected_endpoints': True,
                    'providers': {'openai': row['endpoint']}}), stderr='')
            if '--export-keys' in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({'openai': {
                    'endpoint': row['endpoint'], 'key': old_secret}}), stderr='')
            self.assertIn('--keys-stdin', argv)
            expected = json.loads(argv[argv.index('--expected-endpoints') + 1])
            self.assertEqual(set(expected), {'openai'})
            value = json.loads(kwargs['input'])
            supplied.append(value)
            if value == {'openai': new_secret}:
                self.assertEqual(operations.Service(self.root).config('demo')['memory'], '12g')
                return subprocess.CompletedProcess(argv, 7, stdout='', stderr=f'Synthetic key store error: {new_secret}')
            return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')

        def apply(config, state, changes, *, apply_gate=None):
            if after_configuration:
                write_json(state / 'config.json', {**config, **changes})
            if not fail_save:
                raise ValueError(f'Synthetic replacement error: {old_secret}')

        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
                patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply), \
                patch.object(runtime_context, 'publish_saved'), \
                patch.object(settings_batch.subprocess, 'run', side_effect=run):
            with self.assertRaises(ValueError) as caught:
                settings_batch.execute(self.state, plan, settings_plan.revision(self.state), '4' * 32, 0, plan['web_keys'])
        self.assertNotIn(old_secret, str(caught.exception))
        self.assertNotIn(new_secret, str(caught.exception))
        receipt = json.loads(settings_batch.receipt_path(self.state, '4' * 32).read_text())
        self.assertNotIn(old_secret, json.dumps(receipt))
        self.assertNotIn(new_secret, json.dumps(receipt))
        self.assertEqual(supplied[0], {'openai': ''})
        if not after_configuration:
            self.assertEqual(supplied, [{'openai': ''}, {'openai': old_secret}])
            self.assertEqual(receipt['steps'][0]['status'], 'restored')
        else:
            self.assertFalse(any(row.get('openai') == old_secret for row in supplied))
        if fail_save:
            self.assertEqual([row['status'] for row in receipt['steps']], ['completed', 'completed', 'failed'])
            current = options(operations.Service(self.root).config('demo')['options'])['web_access']
            self.assertFalse(current['providers']['openai']['has_key'])
            self.assertFalse(web_access.active(current))
        else:
            self.assertEqual(receipt['steps'][1]['status'], 'failed')


if __name__ == '__main__':
    unittest.main()

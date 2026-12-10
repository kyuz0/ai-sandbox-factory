"""Reviewed search credentials and immutable skill imports through browser controls."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import settings_jobs, browser_features as features, browser_shell, settings_controls, skill_library
from ai_sandbox_factory.sandbox_options import options, write_json


class Features(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.root / 'registry')))
        self.config = dict(name='example', primary_agent='pi', options=options(), extra_skills=[])
        (self.root / 'allowlist.txt').write_text('example.test:443')

    def search(self, name, values):
        return features.prepare_search(self.config, 'search-provider:' + name,
                                       dict(settings_revision=features.revision(self.config['options']['web_access']), **values))

    def source(self, name='example-skill'):
        source = self.root / name
        source.mkdir(exist_ok=True)
        (source / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: Example skill\n---\nUse this skill.\n')
        return source

    def test_pi_and_native_browser_controls_have_search_and_skills(self):
        for agent in ('pi','codex','claude','agy'):
            with self.subTest(agent=agent):
                controls = settings_controls.describe({**self.config, 'primary_agent':agent}, self.root)
                self.assertIn('skills', [row['id'] for row in controls])
                search = next(row for row in controls if row['id'] == 'web-search')
                self.assertEqual(bool(search.get('children')), agent == 'pi')
                order = [row['id'] for row in controls]
                self.assertLess(order.index('skills'),order.index('resources'))
                if agent == 'pi':
                    self.assertLess(order.index('web-search'),order.index('approvals'))

    def test_provider_settings_and_key_are_separate_and_no_secret_is_rendered(self):
        plan = self.search('brave', dict(included=True,api_key='synthetic-browser-secret'))
        self.assertEqual(plan['web_keys'], {'brave':'synthetic-browser-secret'})
        self.assertTrue(plan['changes']['options']['web_access']['providers']['brave']['has_key'])
        self.assertNotIn('synthetic-browser-secret', json.dumps(plan['changes']))
        self.assertNotIn('synthetic-browser-secret', json.dumps(plan['summary']))
        self.config['options'] = plan['changes']['options']
        self.assertNotIn('synthetic-browser-secret', json.dumps(features.web_search(self.config)))
        retained = self.search('brave', dict(api_key=''))
        self.assertEqual(retained['web_keys'], {})
        self.assertEqual(retained['changes'], {})
        replaced = self.search('brave', dict(api_key='replacement-secret'))
        self.assertEqual(replaced['changes'], {})
        self.assertEqual(replaced['web_keys'], {'brave':'replacement-secret'})

    def test_key_review_names_the_effective_destination_for_new_and_existing_providers(self):
        endpoint = 'https://search.example.test/v1/responses'
        added = self.search('openai', dict(included=True, endpoint=endpoint, api_key='synthetic-destination-key'))
        destination = [row for row in added['summary'] if row['label'] == 'Credential destination']
        self.assertEqual([row['after'] for row in destination], [endpoint])
        self.assertEqual([row['after'] for row in added['summary'] if row['label'] == 'API key'], ['Save'])
        self.assertNotIn('synthetic-destination-key', json.dumps(added['summary']))
        self.config['options'] = added['changes']['options']
        rotated = self.search('openai', dict(api_key='synthetic-rotation'))
        self.assertEqual([row['after'] for row in rotated['summary'] if row['label'] == 'Credential destination'], [endpoint])
        self.assertEqual([row['after'] for row in rotated['summary'] if row['label'] == 'API key'], ['Replace'])
        standard = self.search('brave', dict(included=True, api_key='synthetic-standard'))
        self.assertEqual([row['after'] for row in standard['summary'] if row['label'] == 'Credential destination'], ['api.search.brave.com'])

    def test_endpoint_changes_clear_the_old_key_and_explicit_removal_is_supported(self):
        self.config['options']['web_access'] = features.web_access.settings(dict(enabled=True,mode='openai',providers={
            'openai':dict(endpoint='https://old.example/responses',has_key=True)}))
        changed = self.search('openai', dict(endpoint='https://new.example/responses'))
        row = changed['changes']['options']['web_access']['providers']['openai']
        self.assertFalse(row['has_key'])
        self.assertEqual(changed['web_keys'], {'openai':''})
        self.assertEqual(changed['clear_keys'],['openai'])
        removed = self.search('openai', dict(remove_key=True))
        self.assertEqual(removed['changes'],{})
        self.assertEqual(removed['web_keys'],{'openai':''})
        removed = self.search('openai', dict(included=False))
        self.assertEqual(removed['changes']['options']['web_access']['mode'], 'auto')
        self.assertNotIn('openai', removed['changes']['options']['web_access']['providers'])

    def test_search_refuses_stale_values_bad_endpoints_and_conflicting_key_actions(self):
        for name, values in (('openai',dict(endpoint='https://user:password@example.test')),
                             ('brave',dict(api_key='secret',remove_key=True)),
                             ('searxng',dict(included=True)), ('exa',dict(included='yes')),
                             ('brave',dict(unknown='value'))):
            with self.subTest(name=name,values=values), self.assertRaises(ValueError):
                self.search(name, values)
        with self.assertRaisesRegex(ValueError,'changed'):
            features.prepare_search(self.config,'web-search',dict(settings_revision='old',enabled=True))
        plan = features.prepare_search(self.config,'web-search',dict(
            settings_revision=features.revision(self.config['options']['web_access']),enabled=True))
        self.assertTrue(plan['changes']['options']['web_access']['enabled'])

    def test_local_discovery_import_and_per_sandbox_selection_use_real_library(self):
        source = self.source()
        rows = features.discover_skills(str(source))
        self.assertEqual(rows[0]['name'],'example-skill')
        self.assertNotIn('path',rows[0])
        identifiers = features.import_skills(dict(source=str(source),ref='',rows=rows))
        descriptor = features.skills(self.config)
        plan = features.prepare_skills(self.config,dict(settings_revision=descriptor['settings_revision'],
            selected=['library:' + identifiers[0]]))
        self.assertEqual(plan['changes']['library_skills'],identifiers)
        snapshots = skill_library.snapshot(identifiers,self.root / 'sandbox')
        self.config['extra_skills'] = snapshots
        descriptor = features.skills(self.config)
        self.assertEqual(descriptor['fields'][0]['value'],['saved:example-skill'])
        plan = features.prepare_skills(self.config,dict(settings_revision=descriptor['settings_revision'],selected=[]))
        self.assertEqual(plan['changes']['remove_skills'],['example-skill'])
        self.assertEqual(len(skill_library.entries()),1)

    def test_import_detects_local_edits_before_changing_the_library(self):
        source = self.source()
        rows = features.discover_skills(str(source))
        (source / 'SKILL.md').write_text((source / 'SKILL.md').read_text() + 'Changed.\n')
        with self.assertRaisesRegex(ValueError,'changed after review'):
            features.import_skills(dict(source=str(source),ref='',rows=rows))
        self.assertEqual(skill_library.entries(),{})

    def test_git_source_is_imported_at_the_reviewed_commit(self):
        source = self.source()
        def git(*args):
            return subprocess.run(['git','-c','core.hooksPath=/dev/null','-c','commit.gpgsign=false',
                '-c','user.name=Factory Fixture','-c','user.email=fixture@example.test','-C',str(source),*args],
                check=True,capture_output=True,text=True)
        git('init','-q');git('add','SKILL.md');git('commit','-qm','First fixture skill')
        rows = features.discover_skills(str(source))
        reviewed = rows[0]['commit']
        (source / 'SKILL.md').write_text((source / 'SKILL.md').read_text() + 'Unreviewed change.\n')
        git('add','SKILL.md');git('commit','-qm','New fixture skill')
        identifiers = features.import_skills(dict(source=str(source),ref='',rows=rows))
        installed = skill_library.selections(identifiers)[0]
        self.assertEqual(installed['commit'],reviewed)
        self.assertNotIn('Unreviewed change.',(Path(installed['path']) / 'SKILL.md').read_text())

    def test_reviewed_library_digest_is_checked_inside_snapshot(self):
        source = self.source()
        rows = features.discover_skills(str(source))
        identifiers = features.import_skills(dict(source=str(source),ref='',rows=rows))
        expected = {row['id']:skill_library.selection_revision(row) for row in rows}
        self.assertEqual(len(skill_library.snapshot(identifiers, self.root / 'sandbox', expected=expected)), 1)
        (source / 'SKILL.md').write_text((source / 'SKILL.md').read_text() + 'Changed.\n')
        features.import_skills(dict(source=str(source),ref='',rows=features.discover_skills(str(source))))
        with self.assertRaisesRegex(ValueError,'changed after review'):
            skill_library.snapshot(identifiers,self.root / 'sandbox',expected=expected)

    def test_builtin_skill_changes_have_visible_controls_and_stale_review_detection(self):
        from ai_sandbox_factory import sandbox_options
        self.config['profile'] = {'name':'example'}
        with patch.object(sandbox_options,'SKILLS',{'example-builtin':('Example built-in','description')}), \
                patch.object(sandbox_options,'PROFILE_SKILLS',{'example':['example-builtin']}):
            before = features.skills(self.config)
            field = next(row for row in before['fields'] if row['key']=='builtins')
            self.assertEqual(field['value'],['example-builtin'])
            plan = features.prepare_skills(self.config,dict(settings_revision=before['settings_revision'],builtins=[]))
            self.assertEqual(plan['changes']['options']['disabled_skills'],['example-builtin'])
            self.config['options'] = plan['changes']['options']
            with self.assertRaisesRegex(ValueError,'changed'):
                features.prepare_skills(self.config,dict(settings_revision=before['settings_revision'],builtins=[]))

    def test_searxng_endpoint_changes_are_configuration_not_key_operations(self):
        self.config['options']['web_access'] = features.web_access.settings(dict(providers={'searxng':{'endpoint':'https://old.example'}}))
        plan = self.search('searxng',dict(endpoint='https://new.example'))
        self.assertEqual(plan['web_keys'],{})
        self.assertEqual(plan['clear_keys'],[])
        self.assertEqual(plan['summary'][0]['after'],'https://new.example')

    def test_skill_library_drift_and_name_conflicts_are_rejected_before_apply(self):
        source = self.source()
        rows = features.discover_skills(str(source))
        identifiers = features.import_skills(dict(source=str(source),ref='',rows=rows))
        old = features.skills(self.config)
        self.config['extra_skills'] = skill_library.snapshot(identifiers,self.root / 'sandbox')
        with self.assertRaisesRegex(ValueError,'changed'):
            features.prepare_skills(self.config,dict(settings_revision=old['settings_revision'],selected=[]))
        (source / 'SKILL.md').write_text((source / 'SKILL.md').read_text() + 'New version.\n')
        features.import_skills(dict(source=str(source),ref='',rows=features.discover_skills(str(source))))
        current = features.skills(self.config)
        with self.assertRaisesRegex(ValueError,'Deselect the saved copy'):
            features.prepare_skills(self.config,dict(settings_revision=current['settings_revision'],
                selected=['saved:example-skill','library:' + identifiers[0]]))
        plan = features.prepare_skills(self.config,dict(settings_revision=current['settings_revision'],
            selected=['library:' + identifiers[0]]))
        self.assertEqual(plan['changes']['remove_skills'],['example-skill'])

    def test_credential_worker_uses_stdin_redacts_errors_and_never_writes_a_key_file(self):
        state = self.root / 'sandbox'
        state.mkdir()
        path = browser_shell.directory(state)
        write_json(path / 'request.json',{'operation':'update'})
        write_json(path / 'changes.json',{})
        write_json(path / 'job.json',{'id':'job','title':'Web Search','status':'running'})
        with (path / 'job.lock').open('a+') as lock, \
                patch.object(settings_jobs,'apply_search',return_value=subprocess.CompletedProcess([],7,'','upstream rejected synthetic-sensitive-key')) as run, \
                patch('builtins.print') as printed:
            browser_shell.run_job(state,'revision',os.dup(lock.fileno()),{'brave':'synthetic-sensitive-key'})
        self.assertEqual(run.call_args.args[2],{'brave':'synthetic-sensitive-key'})
        self.assertNotIn('synthetic-sensitive-key',str(printed.call_args_list))
        self.assertFalse((path / 'search-secrets.json').exists())
        self.assertEqual(json.loads((path / 'job.json').read_text())['status'],'failed')

    def test_key_only_failure_restores_keys_without_running_a_container_update(self):
        state = self.root / 'example'; state.mkdir()
        self.config['options']['web_access']['providers']['exa']['has_key'] = True
        write_json(state / 'config.json',self.config)
        (state / 'allowlist.txt').write_text('')
        locks = self.root / 'locks'; locks.mkdir()
        from ai_sandbox_factory import settings_plan
        responses = [subprocess.CompletedProcess([],0,'{"exa":{"endpoint":"","key":"old-secret"}}',''),
                     subprocess.CompletedProcess([],7,'','upstream 503 rejected new-secret\ntransport closed\n'),
                     subprocess.CompletedProcess([],0,'keys restored','')]
        with patch.object(browser_shell.operation_locks,'private_runtime_dir',return_value=locks), \
                patch.object(settings_jobs,'command',side_effect=lambda state,*argv:list(argv)), \
                patch.object(browser_shell.subprocess,'run',side_effect=responses) as run:
            result = browser_shell.apply_search(state,[],{'exa':'new-secret'},settings_plan.revision(state),123,{})
        self.assertEqual(result.returncode,7)
        self.assertIn('Previous Web Search settings and keys were restored',result.stderr)
        self.assertIn('upstream 503 rejected [redacted] transport closed',result.stderr)
        self.assertNotIn('\n',result.stderr)
        self.assertNotIn('new-secret',result.stderr)
        self.assertNotIn('old-secret',result.stderr)
        self.assertEqual([call.args[0][0] for call in run.call_args_list],['web-key']*3)
        self.assertEqual(json.loads(run.call_args_list[-1].kwargs['input']),{'exa':'old-secret'})

    def test_pinned_github_folder_refetch_retains_the_resolved_root(self):
        source = self.source()
        rows = features.discover_skills(str(source))
        row = rows[0]
        row.update(repository='https://github.com/example/skills.git',source_root='skills/demo',commit='a'*40)
        with patch.object(features.skill_library,'discover',return_value=[{**row,'path':str(source),'source':str(source)}]) as discover, \
                patch.object(features.skill_library,'install'):
            features.import_skills(dict(source='https://github.com/example/skills/tree/main/skills/demo',ref='',rows=rows))
        self.assertEqual(discover.call_args.kwargs['resolved'],('https://github.com/example/skills.git','a'*40,'skills/demo'))


if __name__ == '__main__':
    unittest.main()

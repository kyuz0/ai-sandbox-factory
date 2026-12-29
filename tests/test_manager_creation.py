"""Creation reviews preserve drafts and use the existing reservation owner."""
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time
import tempfile
import threading
import unittest
from unittest.mock import patch

from ai_sandbox_factory import creation, creation_defaults, host_platform, manager_creation, manager_lifecycle, manager_store, operation_locks, operations, prompt_controls, prompt_library, registry, sandbox, settings_catalog, web_access
from ai_sandbox_factory.manager_store import sandbox_instance
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class Creation(unittest.TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)
        self.enterContext(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.root / 'host-config')}))
        self.controller_type = creation.Creation
        temporary = tempfile.TemporaryDirectory(prefix='factory-manager-project-')
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        (self.workspace / 'user.txt').write_text('Keep this work.')
        self.values = {'name': 'new-example', 'workspace': str(self.workspace), 'profile': 'base',
                       'primary_agent': 'pi', 'primary_auth': 'login', 'network': 'allowlist',
                       'memory': '4g', 'engine': 'podman', 'image_source': 'prebuilt',
                       'editor': 'browser', 'local_model_ports': '', 'browser': False,
                       'source': '', 'source_instance': '', 'source_revision': ''}
        self.refresh_baseline()
        probe = patch.object(operations.Service, 'check_creation',
                             return_value=creation.ResourceConflicts('podman', None, (), ()))
        probe.start()
        self.addCleanup(probe.stop)

    def refresh_baseline(self):
        self.values['defaults_receipt'] = self.app.creation_metadata()['values']['defaults_receipt']

    def test_creation_probes_gpus_once_per_request_for_both_modes(self):
        with patch.object(manager_creation.gpu_access, 'inventory', side_effect=[([], ['First scan']), ([], ['Second scan'])]) as scan:
            for expected in ('First scan', 'Second scan'):
                data = self.app.creation_metadata()
                for mode in (data, data['simple']):
                    gpu = next(group for group in mode['controls'] if group['id'] == 'gpu-access')
                    self.assertIn(expected, gpu['fields'][0]['help'])
            self.assertEqual(scan.call_count, 2)

    def reviewed(self, values=None):
        saved = self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0,
                                         'values': self.values if values is None else values})
        review = self.app.creation_review({'draft': saved['id'], 'revision': saved['revision']}, 'session')
        return saved, review, {'review': review['id'], 'invocation': secrets.token_hex(16)}

    def choice_draft(self, values, fields):
        from ai_sandbox_factory import manager_creation_choices
        forms = manager_creation_choices.flatten(self.app.creation_choices({'values': values})['controls'])
        sections = [{'section': section, 'values': {**changes,
                     **({'settings_revision': forms[section]['settings_revision']} if 'settings_revision' in forms[section] else {})}}
                    for section, changes in fields.items()]
        return self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': values, 'sections': sections})

    def guided_values(self, **edits):
        clean = self.app.creation_metadata()['simple']['values']
        return {**clean, 'name': 'draft-example', 'workspace': str(self.workspace / 'created'),
                'local_model_ports': '8112', 'local_chat_model': 'example-chat', 'local_chat_port': '8112', **edits}

    def test_guided_review_uses_effective_model_and_clean_baseline(self):
        operations.save_defaults({'network': 'unrestricted', 'local_model_ports': '8991', 'memory': '13g'})
        self.search_defaults()
        for agent in ('pi', 'opencode', 'hermes', 'codex', 'claude', 'agy'):
            with self.subTest(agent=agent):
                values = self.guided_values(primary_agent=agent)
                _, result, _ = self.reviewed(values)
                plan = self.app.store.get('reviews', result['id'])['plan']['draft']
                self.assertEqual(len(result['simple']), 5, result['simple'])
                self.assertEqual(plan['network'], 'allowlist')
                self.assertFalse(plan['options']['web_access']['enabled'])
                self.assertNotIn('search.fixture.test', json.dumps(plan))
                self.assertNotIn('synthetic-search-credential', json.dumps(result))
                self.assertNotIn('8991', plan['allowlist'])
                self.assertIn('New folder', result['simple'][1]['value'])
                self.assertFalse(Path(plan['workspace']).exists())
                if agent in ('pi', 'opencode', 'hermes'):
                    self.assertEqual(plan['_local_selection'], {'id':'example-chat', 'port':8112})
                    self.assertEqual(plan['allowlist'], 'local-model.internal:8112')
                    self.assertIn('example-chat', result['simple'][2]['value'])
                else:
                    self.assertNotIn('_local_selection', plan)
                    self.assertFalse(plan.get('local_model_ports'))
                    self.assertEqual(result['simple'][2]['label'], 'Sign-in')

    def test_guided_website_inspection_is_paged_and_never_refreshes_or_pins(self):
        cache = self.workspace / 'empty-cache'
        with patch.dict(os.environ, XDG_CACHE_HOME=str(cache)), \
                patch('ai_sandbox_factory.network_groups.fetch', side_effect=AssertionError), \
                patch('ai_sandbox_factory.curlie_catalog.refresh', side_effect=AssertionError):
            for group in ('curlie-science', 'ut1-press', 'dev-github'):
                first = self.app.creation_sites({'group':group, 'query':'', 'page':1})
                self.assertEqual(len(first['domains']), 8)
                second = self.app.creation_sites({'group':group, 'query':'', 'page':2})
                self.assertTrue(set(first['domains']).isdisjoint(second['domains']))
                domain = first['domains'][0]
                match = self.app.creation_sites({'group':group, 'query':domain.upper(), 'page':1})
                self.assertIn(domain, match['domains'])
            self.assertFalse(cache.exists())
            with self.assertRaisesRegex(ValueError, 'category'):
                self.app.creation_sites({'group':'../private', 'query':'', 'page':1})

    def test_guided_existing_project_and_collision_require_explicit_choice(self):
        for name in ('example', 'example-2'):
            (self.app.store.root / name).mkdir(exist_ok=True)
        target = str(self.workspace)
        result = self.app.creation_workspace({'workspace':target, 'name':'example'})
        self.assertEqual(result, {'exists':True, 'path':target, 'suggestion':'example-3'})
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.reviewed(self.guided_values(workspace=target))
        _, result, _ = self.reviewed(self.guided_values(workspace=target, mkdir=False))
        self.assertIn('Edits change the originals', result['simple'][1]['value'])

    def test_guided_stale_model_or_hidden_service_cannot_reach_review(self):
        with self.assertRaisesRegex(ValueError, 'server'):
            self.reviewed(self.guided_values(local_model_ports='8666'))
        with self.assertRaisesRegex(ValueError, 'model source|source changed'):
            self.reviewed(self.guided_values(simple_source='plugin'))
        with self.assertRaisesRegex(ValueError, 'local server'):
            self.reviewed(self.guided_values(local_model_ports='', local_chat_port='', local_chat_model=''))
        fields = {'destinations':{'website_groups':[]}, 'web-search':{'enabled':True}}
        request = self.choice_draft(self.guided_values(), fields)
        with self.assertRaisesRegex(ValueError,'Web search needs'):
            self.app.creation_review({'draft':request['id'], 'revision':request['revision']}, 'session')
        fields['web-search']['enabled'] = False
        request = self.choice_draft(self.guided_values(), fields)
        review = self.app.creation_review({'draft':request['id'], 'revision':request['revision']}, 'session')
        self.assertIn('Model connections only', review['simple'][3]['value'])

    def test_simple_access_matches_review_and_saved_grants(self):
        from ai_sandbox_factory import simple_setup
        news = ['ut1-press', 'curlie-reference', 'curlie-science']
        developer = ['dev-github', 'dev-python', 'dev-npmjs', 'dev-rust', 'dev-readthedocs', 'dev-docker']
        cases = {
            'model': ([], 'Model connections only'),
            'news': (news, 'News & reference'),
            'developer': (developer, 'Developer sites'),
            'both': (news + developer, 'News & reference + Developer sites'),
        }
        self.assertEqual(simple_setup.defaults()['options']['website_groups'], news)
        choices = {row['id']: row['groups'] for row in self.app.creation_metadata()['simple']['presets']}
        for key, (groups, label) in cases.items():
            with self.subTest(key=key):
                self.assertCountEqual(choices[key], groups)
                request = self.choice_draft(self.guided_values(), {'destinations': {'website_groups': choices[key]}})
                review = self.app.creation_review({'draft': request['id'], 'revision': request['revision']}, 'session')
                draft = self.app.store.get('reviews', review['id'])['plan']['draft']
                self.assertEqual(draft['network'], 'allowlist')
                self.assertCountEqual(draft['options']['website_groups'], groups)
                self.assertFalse(draft['options']['web_access']['enabled'])
                access = next(row['value'] for row in review['simple'] if row['label'] == 'Web access')
                self.assertEqual(access.split(' · ')[0], label)
                # The earlier Developer choice stored all eight groups. Order can
                # also differ after an edit in Expert.
                folder = self.workspace / key
                folder.mkdir()
                write_json(folder / 'config.json', {'name': key, 'primary_agent': 'pi',
                           'options': {'website_groups': list(reversed(groups))}})
        remembered = simple_setup.saved(self.workspace)
        self.assertEqual({row['name']: choices[row['preset']] for row in remembered},
                         {key: groups for key, (groups, _) in cases.items()})

    def test_simple_scratch_review_matches_the_creation_plan(self):
        from ai_sandbox_factory import scratch_policy, simple_setup
        for changes in (dict(allow=simple_setup.VM_ACTIONS, internet=False),
                        dict(allow=['reset'], ports=[3000], auto_network=True, disk_gib=24)):
            vm = scratch_policy.normalize(changes)
            request = self.choice_draft(self.guided_values(), {'scratch-vm': {'scratch_vm': vm}})
            review = self.app.creation_review({'draft': request['id'], 'revision': request['revision']}, 'session')
            plan = self.app.store.get('reviews', review['id'])['plan']['draft']
            self.assertEqual(plan['scratch_vm'], vm)
            row, = [r for r in review['simple'] if r['label'] == 'Scratch VM']
            self.assertEqual(row['step'], 'access')
            if vm['ports']:
                for text in ('erase VM files', '3000', '24 GiB disk', 'change connections'):
                    self.assertIn(text, row['value'])
            else:
                self.assertIn('Agent may create, start and stop · Web off', row['value'])
                self.assertNotIn('erase', row['value'])

    def test_only_safe_fields_are_suggested_from_a_saved_setup(self):
        from ai_sandbox_factory import simple_setup
        config = dict(simple_setup.defaults(), name='reusable', local_model_ports='8123',
                      scratch_vm={'allow':['delete'], 'ports':[3000], 'auto_network':True},
                      workspace='/fixture/project', extra_folders=[{'source':'/fixture/data'}],
                      allowlist='fixture.test:443', system_prompt='Private instructions')
        for name, changes in [('reusable', {}), ('too-wide', {'network':'unrestricted'}),
                              ('no-checks', {'options':dict(config['options'], approval='off')})]:
            state = self.workspace / name
            state.mkdir()
            write_json(state/'config.json', {**config, 'name':name, **changes})
        self.assertEqual(simple_setup.saved(self.workspace),
                         [{'name':'reusable','agent':'pi','approval':'automatic','preset':'news','ports':'8123'}])

    def test_guided_followup_for_an_unconfirmed_selection_never_opens_the_client(self):
        from ai_sandbox_factory import manager_creation_followups as followups
        for changes in ({}, {'_local_selection': {'id':'example-chat', 'port':8112}, '_choose_model': True}):
            actions = followups.available({'_guided':True, 'open_editor':True, **changes},
                                          {'primary_agent':'pi'}, self.workspace)
            self.assertEqual(set(actions), {'models'})

    def test_review_keeps_registered_alias_and_pins_its_content(self):
        self.enterContext(patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.root / 'private-library')))
        package = Path(__file__).resolve().parents[1] / 'examples' / 'profile'
        row = registry.add('profile', 'shared-tools', str(package))
        saved = self.choice_draft({**self.values, 'profile': 'shared-tools'}, {})
        review = self.app.creation_review({'draft': saved['id'], 'revision': 1}, 'session')
        draft = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertEqual(draft['profile'], 'shared-tools')
        self.assertEqual(draft['_profile_digest'], row['digest'])
        self.assertTrue(draft['_reviewed_inputs']['profile']['context'])

    def test_hermes_reuses_only_supported_search_keys_from_defaults(self):
        from ai_sandbox_factory import manager_creation_choices
        for provider in ('openai', 'exa', 'tavily'):
            with self.subTest(provider=provider):
                search = {'enabled': True, 'mode': provider, 'providers': {provider: {'has_key': True}}}
                operations.save_defaults_with_search(operations.load_defaults(), search, {provider: 'synthetic-key'})
                self.refresh_baseline()
                values = dict(self.values, primary_agent='hermes', local_model_ports='8000')
                form = manager_creation_choices.flatten(self.app.creation_choices({'values': values})['controls'])['web-search']
                self.assertEqual(form['fields'][0]['value'], provider != 'openai')
                sections = [{'section': 'web-search', 'values': {
                    'enabled': True, 'settings_revision': form['settings_revision']}}]
                draft, _, keys = manager_creation.compile_draft(self.app, values, sections)
                expected = {} if provider == 'openai' else {provider: 'synthetic-key'}
                self.assertEqual(draft['options']['web_access'], web_access.settings(
                    {'enabled': True} if not expected else search))
                self.assertEqual(keys, expected)
                self.assertEqual(manager_creation.search_keys(draft, self.app), expected)
                self.assertNotIn('synthetic-key', json.dumps(form))
                self.assertEqual(operations.default_search_keys(web_access.settings(search)), {provider: 'synthetic-key'})

    def test_hermes_creation_review_with_local_model_and_web(self):
        values = dict(self.values, primary_agent='hermes', local_model_ports='8000')
        saved = self.choice_draft(values, {
            'image-generation': {'image_generation': True, 'image_port': '9123', 'image_model': 'fixture-image'},
            'hermes-connectors': {'hermes_hosted_connectors': True},
            'web-search': {'enabled': True, 'hermes_read_pages': True},
            'voice-input': {'voice_input': True, 'voice_input_port': '8081',
                            'voice_input_model': 'synthetic-asr', 'voice_input_language': 'en'}})
        review = self.app.creation_review({'draft': saved['id'], 'revision': saved['revision']}, 'session')
        self.assertIn('Hermes', json.dumps(review))
        self.assertIn('8000', json.dumps(review))
        self.assertIn('synthetic-asr', json.dumps(review))
        self.assertIn('Allow Nous-hosted connectors', json.dumps(review))
        self.assertIn('fixture-image', json.dumps(review))

    def test_creation_choice_sections_review_apply_and_cold_key_recovery(self):
        self.search_defaults()
        fields = {'destinations': {'allowlist': 'docs.fixture.test:443', 'website_groups': ['auth-microsoft']},
                  'approval-settings': {'approval':'manual', 'inner_sandbox':False},
                  'features': {'scheduling': False, 'subagents': True},
                  'web-search': {'enabled': True, 'search_mode': 'brave'},
                  'search-provider:openai': {'remove_key': True},
                  'search-provider:brave': {'included': True, 'replace_key': True}}
        saved = self.choice_draft(self.values, fields)
        request = {'draft':saved['id'], 'revision':saved['revision']}
        entered = {'brave':'synthetic-entered-web-key'}
        with self.assertRaisesRegex(ValueError, 'Reenter'):
            self.app.creation_review(request, 'session')
        review = self.app.creation_review({**request, 'search_private':entered}, 'session')
        body = {'review':review['id'], 'invocation':secrets.token_hex(16)}
        with self.assertRaisesRegex(ValueError, 'not admitted'):
            self.app.creation_apply({**body,'lookup_only':True}, 'session')
        for credentials in ({}, {'brave':'synthetic-different'}):
            with self.assertRaises(ValueError):
                self.app.creation_apply({**body,'search_private':credentials}, 'session')
        self.assertFalse(self.app.store.list('jobs'))
        operations.save_defaults({'memory':'16g'})
        def leaf(service, candidate, keys, token, log):
            self.assertEqual(keys, entered)
            self.assertTrue(candidate['subagents'])
            self.assertFalse(candidate['options']['scheduling'])
            self.assertEqual(candidate['options']['approval'], 'manual')
            self.assertEqual(candidate['allowlist'], 'docs.fixture.test:443')
            self.assertEqual(candidate['options']['website_groups'], ['auth-microsoft'])
            search = candidate['options']['web_access']
            self.assertEqual(search['mode'], 'brave')
            self.assertTrue(search['providers']['brave']['has_key'])
            self.assertFalse(search['providers']['openai']['has_key'])
            self.leaf(service, candidate, keys, token, log)
        job = self.run_worker({**body,'search_private':entered}, leaf)
        self.assertEqual(job['status'], 'succeeded', job.get('error'))
        self.assertEqual(self.app.creation_apply({**body, 'lookup_only':True}, 'new session')['id'], job['id'])
        for directory in ('drafts','reviews','jobs'):
            self.assertNotIn(entered['brave'], json.dumps(self.app.store.list(directory)))

    def test_private_creation_setup_survives_review_retry_without_persisting_inputs(self):
        from argon2 import PasswordHasher
        fields = {'hosted:openrouter': {'enabled': True},
                  'editor-connection': {'set_password': True}}
        values = {**self.values, 'open_editor': True}
        saved = self.choice_draft(values, fields)
        request = {'draft': saved['id'], 'revision': saved['revision']}
        credentials = {'hosted': {'openrouter': 'synthetic-private-hosted-key'},
                       'editor': {'password': 'synthetic-only-editor-password'}}
        with self.assertRaises(ValueError):
            self.app.creation_review(request, 'session')
        reviewed = self.app.creation_review({**request, 'credentials': credentials}, 'session')
        review_text = json.dumps(reviewed['groups'])
        self.assertIn('OpenRouter', review_text)
        self.assertIn('Set the entered password', review_text)
        submit = {'review': reviewed['id'], 'invocation': secrets.token_hex(16)}
        with self.assertRaisesRegex(ValueError, 'credentials changed'):
            self.app.creation_apply({**submit, 'credentials': {**credentials, 'hosted': {
                'openrouter': 'synthetic-unreviewed-value'}}}, 'session')
        self.assertEqual(self.app.store.list('jobs'), [])
        def leaf(service, draft, keys, token, log):
            connection = draft['_hosted_changes']['openrouter']
            self.assertEqual(connection['credential']['key'], credentials['hosted']['openrouter'])
            self.assertTrue(PasswordHasher().verify(draft['editor']['password_hash'], credentials['editor']['password']))
            self.leaf(service, draft, keys, token, log)
        job = self.run_worker({**submit, 'credentials': credentials}, leaf)
        self.assertEqual(job['status'], 'succeeded', job.get('error'))
        self.assertEqual(job['creation_followups'], ['models', 'open'])
        self.assertEqual(job['creation_client'], 'browser')
        self.assertEqual(self.app.creation_apply({**submit, 'lookup_only': True}, 'cold-session')['id'], job['id'])
        for table in ('reviews', 'jobs', 'drafts'):
            records = json.dumps(self.app.store.list(table))
            for secret in (credentials['hosted']['openrouter'], credentials['editor']['password'], '$argon2'):
                self.assertNotIn(secret, records)

    def test_setup_worker_requires_the_separate_admission_commitment(self):
        credentials = {'editor': {'password': 'synthetic-only-editor-password'}}
        saved = self.choice_draft(self.values, {'editor-connection': {'set_password': True}})
        review = self.app.creation_review({'draft': saved['id'], 'revision': saved['revision'],
                                           'credentials': credentials}, 'session')
        def drop_receipt(store, job, fd, *, private_input=None):
            job.pop('creation_credentials')
            store.put('jobs', job['id'], job)
            with self.assertRaisesRegex(ValueError, 'changed after admission'):
                manager_creation.execute(store.root, job['id'], os.dup(fd), json.loads(private_input))
        with patch.object(manager_lifecycle, 'launch', side_effect=drop_receipt):
            job = self.app.creation_apply({'review': review['id'], 'invocation': secrets.token_hex(16),
                                           'credentials': credentials}, 'session')
        self.assertEqual(job['status'], 'failed')
        self.assertFalse((self.root / self.values['name']).exists())
        self.assertEqual(self.app.draft(saved['id'])['revision'], saved['revision'])

    def test_followups_recheck_instance_and_current_saved_setup_before_navigation(self):
        from ai_sandbox_factory import manager_creation_followups
        key = secrets.token_hex(16)
        with self.app.sandbox('example') as (state, instance, config):
            draft = {'_ssh_key': 'import', '_hosted_changes': {'openrouter': {}}, 'open_editor': True}
            choices = manager_creation_followups.available(draft, config, state)
        self.assertEqual(list(choices), ['ssh-import', 'models', 'open'])
        job = {'id': key, 'root': self.app.store.identity, 'instance': instance,
               'name': 'example', 'kind': 'creation', 'status': 'succeeded', 'setup_choices': choices}
        self.app.store.put('jobs', key, job)
        self.assertEqual(self.app.creation_followup({'job': key, 'action': 'open'}),
                         {'name': 'example', 'instance': instance, 'action': 'open', 'client': 'browser'})
        self.assertIn('command', self.app.creation_followup({'job': key, 'action': 'ssh-import'}))
        write_json(self.state / 'config.json', {**self.config, 'local_model_ports': '8123'})
        with self.assertRaisesRegex(ValueError, 'setup changed'):
            self.app.creation_followup({'job': key, 'action': 'models'})
        self.app.store.put('jobs', key, {**job, 'interactive_setup': {'ssh-import': 'started'}})
        with self.assertRaisesRegex(ValueError, 'already started'):
            self.app.creation_followup({'job': key, 'action': 'ssh-import'})
        manager_store.atomic_json(self.state / '.manager-instance', secrets.token_hex(16))
        with self.assertRaisesRegex(ValueError, 'recreated'):
            self.app.creation_followup({'job': key, 'action': 'open'})

    def test_native_sign_in_is_an_explicit_activated_terminal_followup(self):
        from ai_sandbox_factory import manager_creation_followups
        key = secrets.token_hex(16)
        write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex', 'primary_auth': 'login'})
        with self.app.sandbox('example') as (state, instance, config):
            choices = manager_creation_followups.available({'open_editor': True}, config, state)
        self.assertEqual(list(choices), ['primary-login', 'open'])
        job = {'id': key, 'root': self.app.store.identity, 'instance': instance,
               'name': 'example', 'kind': 'creation', 'status': 'succeeded', 'setup_choices': choices}
        self.app.store.put('jobs', key, job)
        with patch.object(manager_creation_followups, 'subprocess', autospec=True) as child:
            command = child.run
            reply = self.app.creation_followup({'job': key, 'action': 'primary-login'})
            self.assertIn('primary-login', reply['command'])
            command.assert_not_called()
            with patch.object(sys.stdin, 'isatty', return_value=True):
                command.return_value.returncode = 7
                with self.assertRaisesRegex(ValueError, 'status 7'):
                    manager_creation_followups.terminal(self.app, key, 'primary-login')
                with self.assertRaisesRegex(ValueError, 'already started'):
                    manager_creation_followups.terminal(self.app, key, 'primary-login')
            command.assert_called_once()
            self.assertEqual(command.call_args.args[0][-2:], ['primary-login', 'example'])
            self.assertEqual(self.app.store.get('jobs', key)['interactive_setup'], {'primary-login': 'started'})

    def test_hermes_copy_reuses_search_keys_only_when_requested(self):
        providers = {name: {'has_key': True} for name in ('exa', 'tavily')}
        stored = {name: {'endpoint': '', 'key': 'synthetic-' + name} for name in providers}
        operations.save_defaults_with_search(operations.load_defaults(), {'providers': providers},
                                             {name: 'different-default' for name in providers})
        config = {**self.config, 'profile': sandbox.load_profile('base'), 'workspace': str(self.workspace),
                  'primary_agent': 'hermes', 'local_model_ports': '8000',
                  'options': {'web_access': {'enabled': True, 'providers': providers}}}
        write_json(self.state / 'config.json', config)
        root = {**self.app.creation_template({'source': 'example'})['values'],
                'name': 'copy-example', 'workspace': str(self.workspace)}
        with patch.object(operations.Service, 'search_keys', autospec=True, return_value=stored) as read:
            draft, _, keys = manager_creation.compile_draft(self.app, root)
            self.assertEqual(keys, {})
            self.assertFalse(any(row['has_key'] for row in draft['options']['web_access']['providers'].values()))
            read.assert_not_called()
            explicit = self.choice_draft(root, {'copy-search': {'include_source_search_keys': True}})
            review = self.app.creation_review({'draft': explicit['id'], 'revision': 1}, 'session')
            plan = self.app.store.get('reviews', review['id'])['plan']['draft']
            self.assertEqual(manager_creation.search_keys(plan, self.app),
                             {name: entry['key'] for name, entry in stored.items()})

    def test_copy_opt_in_binds_source_endpoints_and_rotated_keys(self):
        self.search_defaults()
        config = {**self.config, 'profile':sandbox.load_profile('base'), 'workspace':str(self.workspace),
                  'options':{'web_access':{'providers':{'openai':{'endpoint':'https://copy.fixture.test/v1','has_key':True},
                                                        'brave':{'has_key':True}}}}}
        write_json(self.state / 'config.json', config)
        root = {**self.app.creation_template({'source':'example'})['values'], 'name':'copy-example','workspace':str(self.workspace)}
        source_keys = {'openai':{'endpoint':'https://copy.fixture.test/v1','key':'synthetic-source-openai'},
                       'brave':{'endpoint':'','key':'synthetic-source-brave'}}
        fields = {'copy-search':{'include_source_search_keys':True},
                  'search-provider:openai':{'endpoint':'https://different.fixture.test/v1'}}
        saved = self.choice_draft(root, fields)
        inactive = self.app.creation_draft({'id':secrets.token_hex(16),'revision':0,'values':{**root,'primary_agent':'codex'},
            'sections':saved['sections'][1:]})
        with patch.object(operations.Service,'search_keys',side_effect=AssertionError('Read inactive Pi keys')):
            reviewed = self.app.creation_review({'draft':inactive['id'],'revision':1},'session')
            self.assertNotIn('credential_commitment',self.app.store.get('reviews',reviewed['id']))
        with patch.object(operations.Service, 'search_keys', autospec=True, return_value=source_keys) as read:
            _, _, no_keys = manager_creation.compile_draft(self.app, root)
            self.assertEqual(no_keys, {})
            read.assert_not_called()
            explicit = self.choice_draft(root, {'copy-search':{'include_source_search_keys':True},
                'search-provider:openai':{'included':True,'replace_key':True,'endpoint':'https://different.fixture.test/v1'},
                'search-provider:brave':{'remove_key':True}})
            _, _, resolved = manager_creation.compile_draft(self.app, root, explicit['sections'][1:],
                {'openai':'synthetic-explicit-openai'})
            self.assertEqual(resolved, {'openai':'synthetic-explicit-openai'})
            # The receiver exports endpoint-bound records even before the form changes endpoints.
            read.return_value = {**source_keys,'brave':{'endpoint':'https://elsewhere.fixture.test','key':'wrong-destination'}}
            _, _, mismatched = manager_creation.compile_draft(self.app, root, saved['sections'][1:])
            self.assertEqual(mismatched, {})
            read.return_value = source_keys
            read.reset_mock()
            review = self.app.creation_review({'draft':saved['id'], 'revision':1}, 'session')
            body = {'review':review['id'], 'invocation':secrets.token_hex(16)}
            read.assert_called_once_with(self.app.service, 'example')
            plan = self.app.store.get('reviews',review['id'])['plan']['draft']
            self.assertFalse(plan['options']['web_access']['providers']['openai']['has_key'])
            self.assertTrue(plan['options']['web_access']['providers']['brave']['has_key'])
            read.return_value = {**source_keys, 'brave':{'endpoint':'','key':'synthetic-rotated'}}
            with self.assertRaisesRegex(ValueError, 'keys changed'):
                self.app.creation_apply(body, 'session')
            read.return_value = source_keys
            def leaf(service, candidate, keys, token, log):
                self.assertEqual(keys, {'brave': source_keys['brave']['key']})
                self.leaf(service, candidate, keys, token, log)
            self.assertEqual(self.run_worker(body, leaf)['status'],'succeeded')

    def test_network_edits_follow_enabled_mode_and_keep_required_speech_destination(self):
        defaults = operations.load_defaults()
        defaults['options'].update(voice_input=True,voice_input_source='local',voice_input_port='8021',voice_input_model='fixture')
        write_json(operations.defaults_path(),defaults)
        self.refresh_baseline()
        for mode, text, expected in (('allowlist','docs.fixture.test:443',{('docs.fixture.test',443),('local-model.internal',8021)}),
                                     ('unrestricted','incomplete host:',set())):
            root = {**self.values,'network':mode}
            saved = self.choice_draft(root,{'destinations':{'allowlist':text}})
            compiled, _, _ = manager_creation.compile_draft(self.app,root,saved['sections'][1:])
            self.assertTrue(compiled['options']['voice_input'])
            self.assertEqual(set(sandbox.parse_rules(compiled['allowlist'])), expected)

    def test_copy_uses_the_native_portable_profile_context_including_archive_only_members(self):
        import shutil
        path = self.state/'profiles'/'imported'
        shutil.copytree(sandbox.load_profile('base')['path'],path)
        hidden = path/'__pycache__'
        hidden.mkdir(exist_ok=True)
        member = hidden/'portable-member'
        member.write_text('Retained from the settings archive.')
        applied = {**sandbox.load_profile(str(path)),'imported_setup':True,'portable_files':True}
        write_json(self.state/'config.json',{**self.config,'profile':applied,'workspace':str(self.workspace)})
        root = {**self.app.creation_template({'source':'example'})['values'],'name':'copy-portable','workspace':str(self.workspace)}
        _, review, body = self.reviewed(root)
        expected = self.app.store.get('reviews',review['id'])['plan']['draft']['_reviewed_inputs']['profile']['context']
        self.assertEqual(expected,sandbox.build_context_digest(path,portable=True,all_permissions=True))
        member.write_text('Changed after review.')
        with self.assertRaisesRegex(ValueError,'changed'):
            self.app.creation_apply(body,'session')
        self.assertFalse(self.app.store.list('jobs'))

    def test_missing_library_default_can_be_removed_from_creation_only(self):
        defaults = operations.load_defaults()
        defaults['library_skills'] = ['missing-fixture']
        write_json(operations.defaults_path(),defaults)
        self.refresh_baseline()
        forms = self.app.creation_choices({'values':self.values})['controls']
        field = next(f for row in forms if row['id']=='skills' for f in row['fields'] if f['key']=='selected')
        self.assertIn('library:missing-fixture',field['value'])
        self.assertIn(('Missing Library skill · missing-fixture','library:missing-fixture'),field['choices'])
        saved = self.choice_draft(self.values,{'skills':{'selected':[]}})
        compiled, _, _ = manager_creation.compile_draft(self.app,self.values,saved['sections'][1:])
        self.assertEqual(compiled['library_skills'],[])
        self.assertEqual(operations.load_defaults()['library_skills'],['missing-fixture'])

    def test_public_choice_drafts_reject_private_fields_and_hidden_provider_input(self):
        for section, values in (('search-provider:openai', {'api_key':'synthetic-secret'}),
                                ('search-provider:openai', {'endpoint':'https://u:password@fixture.test'}),
                                ('features', {'browser':True}), ('features', {'subagents':'yes'})):
            with self.subTest(section=section, values=values), self.assertRaises(ValueError):
                self.app.creation_draft({'id':secrets.token_hex(16),'revision':0,'values':self.values,
                    'sections':[{'section':section,'values':values}]})
        native = {**self.values, 'primary_agent':'codex'}
        saved = self.choice_draft(native, {'codex-search':{'codex_web_search':False},
                                           'primary-approvals':{'native_approval':'manual'}})
        request = {'draft':saved['id'],'revision':1}
        with self.assertRaises(ValueError):
            self.app.creation_review({**request,'search_private':{'brave':'synthetic-secret'}}, 'session')
        review = self.app.creation_review(request, 'session')
        compiled = self.app.store.get('reviews',review['id'])['plan']['draft']
        self.assertEqual(compiled['options']['native_approval'], 'manual')
        self.assertFalse(compiled['options']['codex_web_search'])

    def test_reviewed_profile_directory_mode_and_library_drift_refuse_before_launch(self):
        from ai_sandbox_factory import skill_library
        import shutil
        profile = self.workspace / 'profile'
        shutil.copytree(sandbox.load_profile('base')['path'], profile)
        selected = {**self.values,'profile':str(profile)}
        skill = self.workspace / 'skill'
        skill.mkdir()
        (skill / 'SKILL.md').write_text('---\nname: synthetic-skill\ndescription: A synthetic skill.\n---\n')
        rows = skill_library.discover(str(skill), self.workspace / 'fetched')
        skill_library.install(rows)
        key = rows[0]['id']
        saved = self.choice_draft(selected, {'skills':{'selected':['library:'+key]}})
        review = self.app.creation_review({'draft':saved['id'],'revision':1}, 'session')
        body = {'review':review['id'], 'invocation':secrets.token_hex(16)}
        reviewed = self.app.store.get('reviews',review['id'])['plan']['draft']['_reviewed_inputs']
        self.assertEqual(reviewed['library'],{key: skill_library.selection_revision(skill_library.entries()[key])})
        mode = profile.stat().st_mode
        profile.chmod(mode ^ 0o020)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.app.creation_apply(body,'session')
        profile.chmod(mode)
        skill_library.remove(key)
        with self.assertRaisesRegex(ValueError, 'no longer'):
            self.app.creation_apply(body,'session')
        self.assertFalse(self.app.store.list('jobs'))
        self.assertEqual(self.app.draft(saved['id'])['revision'],1)

    def test_partial_edits_are_saved_but_invalid_review_cannot_create(self):
        value = {**self.values, 'workspace': '', 'name': 'not a valid name'}
        saved = self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': value})
        with self.assertRaises(ValueError), patch.object(manager_lifecycle, 'launch') as launched:
            self.app.creation_review({'draft': saved['id'], 'revision': 1}, 'session')
        launched.assert_not_called()
        self.assertEqual(self.app.draft(saved['id'])['sections'][0]['values'], value)
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_stale_and_legacy_forms_keep_original_baseline_through_autosave_and_clone(self):
        legacy = dict(self.values)
        del legacy['defaults_receipt']
        operations.save_defaults({'memory': '12g'})
        current = self.app.creation_metadata()['values']['defaults_receipt']
        self.assertNotEqual(current, self.values['defaults_receipt'])
        for old in (self.values, legacy):
            saved = self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': old})
            edited = {**old, 'name': 'retained-edit'}
            self.app.creation_draft({'id': saved['id'], 'revision': 1, 'values': edited})
            with self.assertRaises(creation_defaults.DefaultsChanged):
                self.app.creation_review({'draft': saved['id'], 'revision': 2}, 'session')
            rebased = {**edited, 'defaults_receipt': current}
            with self.assertRaisesRegex(ValueError, 'saved creation baseline'):
                self.app.creation_draft({'id': saved['id'], 'revision': 2, 'values': rebased})
            clone, _, _ = self.reviewed(rebased)
            self.assertNotEqual(saved['id'], clone['id'])
            self.assertEqual(self.app.draft(saved['id'])['sections'][0]['values'], edited)

    def test_only_the_canonical_native_receipt_is_valid_and_copy_never_accepts_it(self):
        receipt = json.loads(self.values['defaults_receipt'])
        for bad in (receipt, '', '{}', manager_creation.receipt_text({**receipt, 'revision': 'invalid'}),
                    manager_creation.receipt_text({**receipt, 'path': 'relative'}),
                    manager_creation.receipt_text({**receipt, 'key': 'surplus'})):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'defaults receipt'):
                manager_creation.safe_values({**self.values, 'defaults_receipt': bad})
        with self.assertRaisesRegex(ValueError, 'defaults receipt'):
            manager_creation.safe_values({**self.values, 'source': 'example'})

    def test_preview_uses_keys_and_values_from_the_same_snapshot_when_host_changes(self):
        search = self.search_defaults()
        original = creation_defaults.snapshot
        def rotated(**options):
            baseline = original(**options)
            web_access.save_keys(operations.search_keys_path(), search, {'openai': 'synthetic-later'})
            return baseline
        with patch.object(creation_defaults, 'snapshot', autospec=True, side_effect=rotated) as capture, \
                patch.object(creation_defaults, 'search_snapshot', side_effect=AssertionError('Read changed keys during review')):
            _, review, body = self.reviewed()
        capture.assert_called_once_with(include_search_keys=True)
        saved = self.app.store.get('reviews', review['id'])
        self.assertIn('credential_commitment', saved)
        with self.assertRaisesRegex(ValueError, 'keys changed'):
            self.app.creation_apply(body, 'session')
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_credentials_and_non_text_fields_never_enter_creation_drafts(self):
        for extra in ({'api_key': 'synthetic-secret'}, {'browser': 'yes'}, {'memory': 8}):
            with self.subTest(fields=list(extra)), self.assertRaises(ValueError):
                self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0,
                                         'values': {**self.values, **extra}})
        self.assertEqual(self.app.store.list('drafts'), [])

    def test_review_contains_actual_compiled_choices_and_session_binding(self):
        saved, review, body = self.reviewed()
        self.assertIn('Workspace', [row['label'] for group in review['groups'] for row in group['rows']])
        private = self.app.store.get('reviews', review['id'])
        self.assertEqual(private['plan']['draft']['workspace'], str(self.workspace))
        self.assertEqual(private['plan']['draft']['_profile_digest'], sandbox.load_profile('base')['digest'])
        self.assertNotIn('session', json.dumps(review))
        with patch.object(manager_lifecycle, 'launch') as launched, self.assertRaisesRegex(ValueError, 'another session'):
            self.app.creation_apply(body, 'other')
        launched.assert_not_called()
        self.assertEqual(self.app.draft(saved['id'])['revision'], 1)

    def test_creation_review_retains_rows_in_the_terminal_category_order(self):
        _, review, _ = self.reviewed()
        labels = [group['label'] for group in review['groups']]
        expected = [category.label for category in settings_catalog.CATEGORIES.values()]
        self.assertEqual(labels, ['Sandbox', *[label for label in expected if label in labels]])
        self.assertEqual(len(labels), len(set(labels)))
        rows = [row for group in review['groups'] for row in group['rows']]
        self.assertIn({'label':'Workspace', 'value':str(self.workspace)}, rows)
        self.assertIn({'label':'Memory limit', 'value':'4g'}, rows)
        editor = next(group for group in review['groups'] if group['label'] == settings_catalog.CATEGORIES['editor-settings'].label)
        self.assertIn({'label':'Editor', 'value':'Browser editor'}, editor['rows'])

    def test_new_inherits_workstation_choices_and_worker_keeps_the_reviewed_snapshot(self):
        defaults = operations.load_defaults()
        defaults['options'].update(approval='manual', scheduling=False)
        write_json(operations.defaults_path(), defaults)
        self.refresh_baseline()
        _, review, body = self.reviewed()
        draft = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertEqual(draft['options']['approval'], 'manual')
        self.assertFalse(draft['options']['scheduling'])
        self.assertIn('manual', json.dumps(review))
        defaults['options']['approval'] = 'automatic'
        write_json(operations.defaults_path(), defaults)

        def leaf(service, candidate, key, token, log):
            self.assertEqual(candidate['options']['approval'], 'manual')
            self.assertFalse(candidate['options']['scheduling'])
            self.leaf(service, candidate, key, token, log)

        result = self.run_worker(body, leaf)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))

    def test_copy_uses_source_choices_instead_of_workstation_defaults(self):
        defaults = operations.load_defaults()
        defaults['options']['approval'] = 'manual'
        write_json(operations.defaults_path(), defaults)
        self.refresh_baseline()
        config = {**self.config, 'profile': sandbox.load_profile('base'),
                  'workspace': str(self.workspace), 'options': {'approval': 'automatic'}}
        write_json(self.state / 'config.json', config)
        values = self.app.creation_template({'source': 'example'})['values']
        values.update(name='copied', workspace=str(self.workspace))
        _, review, _ = self.reviewed(values)
        self.assertEqual(self.app.store.get('reviews', review['id'])['plan']['draft']['options']['approval'], 'automatic')

    def test_new_can_clear_default_paths_and_local_models_before_validation(self):
        defaults = operations.load_defaults()
        defaults.update(local_model_ports='18080', model_providers={'local': {}},
                        env_file=str(self.root / 'removed.env'), pi_config=str(self.root / 'removed-seed'))
        write_json(operations.defaults_path(), defaults)
        self.refresh_baseline()
        for network in ('allowlist', 'unrestricted'):
            with self.subTest(network=network):
                _, review, _ = self.reviewed({**self.values, 'network': network, 'env_file': '', 'pi_config': ''})
                draft = self.app.store.get('reviews', review['id'])['plan']['draft']
                self.assertFalse(draft['env_file'])
                self.assertFalse(draft['pi_config'])
                self.assertFalse(draft['local_model_ports'])
                self.assertNotIn('local', draft['model_providers'])
                self.assertNotIn('local-model.internal', draft['allowlist'])

    def test_native_agent_new_omits_pi_only_workstation_choices(self):
        from ai_sandbox_factory import model_providers
        defaults = operations.load_defaults()
        defaults.update(subagents=True, local_model_ports='18080', model_providers={'local': {}})
        write_json(operations.defaults_path(), defaults)
        self.refresh_baseline()
        _, review, _ = self.reviewed({**self.values, 'primary_agent': 'codex'})
        draft = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertFalse(draft['subagents'])
        self.assertFalse(draft['model_providers'])
        self.assertFalse(draft['local_model_ports'])
        config = {**self.config, 'profile': sandbox.load_profile('base'), 'workspace': str(self.workspace),
                  'local_model_ports': '18080', 'model_providers': model_providers.prepare({'local': {}}, self.state)}
        write_json(self.state / 'config.json', config)
        (self.state / 'allowlist.txt').write_text('local-model.internal:18080\n')
        for source, values in [('new', self.app.creation_metadata()['values']),
                               ('copy', self.app.creation_template({'source': 'example'})['values'])]:
            with self.subTest(source=source):
                self.assertEqual(values['local_model_ports'], '18080')
                values = {**values, 'primary_agent': 'codex', 'name': source + '-codex', 'workspace': str(self.workspace)}
                saved, _, body = self.reviewed(values)
                def leaf(service, candidate, key, token, log):
                    self.assertEqual(candidate['primary_agent'], 'codex')
                    self.assertFalse(candidate['local_model_ports'])
                    self.assertFalse(candidate['model_providers'])
                    self.assertNotIn('local-model.internal', candidate['allowlist'])
                    self.leaf(service, candidate, key, token, log)
                job = self.run_worker(body, leaf)
                self.assertEqual(job['status'], 'succeeded', job.get('error'))
                retained = self.app.draft(saved['id'])
                self.assertEqual(retained, saved)
                resumed = self.app.creation_draft({'id': saved['id'], 'revision': retained['revision'],
                    'values': {**retained['sections'][0]['values'], 'primary_agent': 'pi', 'name': source + '-pi'}})
                review = self.app.creation_review({'draft': resumed['id'], 'revision': resumed['revision']}, 'session')
                restored = self.app.store.get('reviews', review['id'])['plan']['draft']
                self.assertEqual(restored['local_model_ports'], '18080')
                self.assertIn(('local-model.internal', 18080), sandbox.parse_rules(restored['allowlist']))

    def search_defaults(self):
        defaults = operations.load_defaults()
        search = {'enabled': False, 'mode': 'openai', 'providers': {
            'openai': {'endpoint': 'https://search.fixture.test/v1', 'has_key': True}}}
        operations.save_defaults_with_search(defaults, search, {'openai': 'synthetic-search-credential'})
        self.refresh_baseline()
        return search

    def test_search_key_rotation_requires_review_before_admission_and_keeps_draft(self):
        search = self.search_defaults()
        saved, review, body = self.reviewed()
        web_access.save_keys(operations.search_keys_path(), search, {'openai': 'synthetic-rotated-credential'})
        with patch.object(manager_lifecycle, 'launch') as launch, self.assertRaisesRegex(ValueError, 'keys changed'):
            self.app.creation_apply(body, 'session')
        launch.assert_not_called()
        self.assertEqual(self.app.store.list('jobs'), [])
        self.assertEqual(self.app.draft(saved['id'])['revision'], 1)
        self.assertFalse((self.root / self.values['name']).exists())

    def test_search_key_endpoint_mismatch_clears_readiness_without_private_handoff(self):
        self.search_defaults()
        write_json(operations.search_keys_path(), {'openai': {'endpoint': 'https://other.fixture.test/v1', 'key': 'synthetic-search-credential'}})
        self.refresh_baseline()
        _, review, _ = self.reviewed()
        saved = self.app.store.get('reviews', review['id'])
        self.assertFalse(saved['plan']['draft']['options']['web_access']['providers']['openai']['has_key'])
        self.assertNotIn('credential_commitment', saved)

    def test_private_search_key_reaches_creation_and_stays_out_of_manager_records(self):
        self.search_defaults()
        _, review, body = self.reviewed()
        private = self.app.store.get('reviews', review['id'])
        self.assertTrue(private['plan']['draft']['options']['web_access']['providers']['openai']['has_key'])

        def leaf(service, candidate, key, token, log):
            self.assertEqual(key, {'openai': 'synthetic-search-credential'})
            self.leaf(service, candidate, key, token, log)

        result = self.run_worker(body, leaf)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        for path in self.app.store.path.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'synthetic-search-credential', path.read_bytes(), str(path))
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Repeated creation')):
            self.app._credential_review_key = b'x' * 32
            self.assertEqual(self.app.creation_apply(body, 'session')['status'], 'succeeded')

    def test_copy_and_native_agent_do_not_read_workstation_search_keys(self):
        self.search_defaults()
        config = {**self.config, 'profile': sandbox.load_profile('base'), 'workspace': str(self.workspace)}
        write_json(self.state / 'config.json', config)
        with patch.object(creation_defaults, '_decode_keys', side_effect=AssertionError('Decoded workstation keys outside Pi New')):
            values = self.app.creation_template({'source': 'example'})['values']
            self.assertNotIn('defaults_receipt', values)
            values.update(name='copied', workspace=str(self.workspace))
            for candidate in (values, {**self.values, 'primary_agent': 'codex'}):
                self.reviewed(candidate)

    def test_new_keeps_the_independent_local_speech_gateway_rule(self):
        defaults = operations.load_defaults()
        defaults['options'].update(voice_input=True, voice_input_source='local',
                                   voice_input_port='8021', voice_input_model='synthetic-speech')
        write_json(operations.defaults_path(), defaults)
        self.refresh_baseline()
        for ports in ('', '18080'):
            with self.subTest(chat_ports=ports):
                _, review, _ = self.reviewed({**self.values, 'local_model_ports': ports})
                draft = self.app.store.get('reviews', review['id'])['plan']['draft']
                rules = sandbox.parse_rules(draft['allowlist'])
                self.assertIn(('local-model.internal', 8021), rules)
                if ports:
                    self.assertIn(('local-model.internal', 18080), rules)

    def test_new_and_copy_keep_a_selected_local_provider_with_its_chat_port(self):
        from ai_sandbox_factory import model_providers
        defaults = operations.load_defaults()
        defaults.update(local_model_ports='18080', model_providers={'local': {}})
        write_json(operations.defaults_path(), defaults)
        self.refresh_baseline()
        _, review, _ = self.reviewed({**self.values, 'local_model_ports': '18080'})
        draft = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertIn('local', draft['model_providers'])
        config = {**self.config, 'profile': sandbox.load_profile('base'), 'workspace': str(self.workspace),
                  'local_model_ports': '18080', 'model_providers': model_providers.prepare({'local': {}}, self.state)}
        write_json(self.state / 'config.json', config)
        (self.state / 'allowlist.txt').write_text('local-model.internal:18080\n')
        values = self.app.creation_template({'source': 'example'})['values']
        values.update(name='copied', workspace=str(self.workspace))
        _, review, _ = self.reviewed(values)
        draft = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertIn('local', draft['model_providers'])
        self.assertIn(('local-model.internal', 18080), sandbox.parse_rules(draft['allowlist']))

    def test_private_defaults_are_rejected_before_review_storage_without_echo(self):
        with patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(self.root / 'library')}):
            source = self.root / 'provider-source'
            source.mkdir()
            (source / 'adapter.mjs').write_text('export default () => ({models: []});\n')
            write_json(source / 'provider.json', {'name': 'fixture', 'entry': 'adapter.mjs', 'settings': {
                'key': {'type': 'secret'}, 'endpoint': {'type': 'text', 'network': True}}})
            registry.add('provider', 'fixture', str(source))
            baseline = operations.load_defaults()
            for inherited in ({'model_providers': {'fixture': {'key': 'synthetic-private-value'}}},
                              {'model_providers': {'fixture': {'endpoint': 'https://user:synthetic-private-value@fixture.test'}}},
                              {'skill_repo': 'https://user:synthetic-private-value@fixture.test/repo'}):
                defaults = json.loads(json.dumps(baseline))
                defaults.update(inherited)
                write_json(operations.defaults_path(), defaults)
                self.refresh_baseline()
                with self.subTest(field=next(iter(inherited))), self.assertRaises(ValueError) as raised:
                    self.reviewed()
                self.assertNotIn('synthetic-private-value', str(raised.exception))
                self.assertEqual(self.app.store.list('reviews'), [])
                for path in self.app.store.path.rglob('*.json'):
                    self.assertNotIn(b'synthetic-private-value', path.read_bytes(), str(path))
            permitted = json.loads(json.dumps(baseline))
            permitted['model_providers'] = {'fixture': {'endpoint': 'https://models.fixture.test/v1'}}
            write_json(operations.defaults_path(), permitted)
            self.refresh_baseline()
            _, review, _ = self.reviewed()
            draft = self.app.store.get('reviews', review['id'])['plan']['draft']
            self.assertIn(('models.fixture.test', 443), sandbox.parse_rules(draft['allowlist']))
            self.assertIn('models.fixture.test:443', json.dumps(review))

    def test_private_search_keys_obey_the_actual_search_receiver_validation(self):
        for secret in ('synthetic\tkey', '\x1fsynthetic', 'synthetic\x7f'):
            with self.subTest(control=repr(secret)), self.assertRaisesRegex(ValueError, 'without control characters'):
                manager_creation.private_keys({'openai': secret})

    def test_non_object_startup_input_is_rejected_before_creating_state(self):
        for raw in (b'null', b'[]', b'true'):
            state = self.root / 'invalid-startup'
            result = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory.manager_creation',
                str(state), secrets.token_hex(16), '0'], input=raw, capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn(b'trusted startup object', result.stderr)
            self.assertFalse(state.exists())

    def test_offering_open_does_not_defer_model_discovery(self):
        _, _, body = self.reviewed({**self.values, 'open_editor': True, 'local_model_ports': '18080'})

        def leaf(service, draft, keys, token, log):
            self.assertFalse(draft['open_editor'])
            self.assertEqual(draft['local_model_ports'], '18080')
            self.leaf(service, draft, keys, token, log)

        job = self.run_worker(body, leaf)
        self.assertEqual(job['status'], 'succeeded', job.get('error'))
        self.assertIn('open', job['creation_followups'])

    def test_unrestricted_review_ignores_an_unfinished_restricted_draft(self):
        saved = self.choice_draft({**self.values, 'network': 'unrestricted'},
                                  {'destinations': {'allowlist': 'unfinished:'}})
        review = self.app.creation_review({'draft': saved['id'], 'revision': saved['revision']}, 'session')
        draft = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertEqual(draft['network'], 'unrestricted')
        self.assertEqual(draft['allowlist'], '')
        self.assertNotIn('unfinished:', str(review))

    def test_incomplete_port_does_not_prevent_saving_voice_edits(self):
        values = {**self.values, 'local_model_ports': '8000,'}
        voice = {'section': 'voice-input', 'values': {'voice_input_language': 'it'}}
        body = {'id': secrets.token_hex(16), 'revision': 0, 'values': values, 'sections': [voice]}
        saved = self.app.creation_draft(body)
        self.assertEqual(saved['sections'][0]['values']['local_model_ports'], '8000,')
        self.assertEqual(saved['sections'][1], voice)
        with self.assertRaisesRegex(ValueError, 'port range'):
            manager_creation.compile_draft(self.app, values, [voice])
        key = {'section': 'local-key:8000', 'values': {'credential': 'enter'}}
        with self.assertRaisesRegex(ValueError, 'port range'):
            self.app.creation_draft({**body, 'revision': saved['revision'], 'sections': [voice, key]})

    def test_unrestricted_network_keeps_local_models_without_active_destinations(self):
        values = {**self.values, 'network': 'unrestricted', 'local_model_ports': '18080'}
        _, review, _ = self.reviewed(values)
        draft = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertEqual(draft['network'], 'unrestricted')
        self.assertFalse(draft['allowlist'])
        self.assertEqual(draft['local_model_ports'], '18080')
        self.assertIn('local', draft['model_providers'])

    def test_local_model_ports_compile_the_required_provider_and_reviewed_destinations(self):
        saved, review, body = self.reviewed({**self.values, 'local_model_ports': '18080,18081'})
        draft = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertIn('local', draft['model_providers'])
        self.assertEqual(sandbox.parse_rules(draft['allowlist']), [('local-model.internal', 18080), ('local-model.internal', 18081)])
        self.assertIn('local-model.internal:18080', json.dumps(review))
        self.assertEqual(self.app.draft(saved['id'])['revision'], 1)

    def test_creation_prompt_choice_materializes_a_snapshot_and_keeps_custom_buffer(self):
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.root / 'library')):
            key = prompt_library.save('Research', 'Use primary sources.\nKeep dates.')
            selected = prompt_library.entries()[key]
            choice = 'library:' + key + ':' + prompt_library.revision(selected)
            value = {**self.values, 'prompt_choice': choice, 'prompt_name': 'Keep this custom buffer', 'prompt_text': 'Unfinished\ncustom instructions.'}
            saved, review, body = self.reviewed(value)
            plan = self.app.store.get('reviews', review['id'])
            self.assertEqual(plan['plan']['draft']['system_prompt'], selected)
            self.assertIn('Use primary sources.', json.dumps(review))
            self.assertEqual(self.app.draft(saved['id'])['sections'][0]['values'], value)
            prompt_library.save('New Library version', 'New instructions.', key)
            manager_creation.check_inputs(self.app, plan)
            self.assertEqual(plan['plan']['draft']['system_prompt'], selected)
            with self.assertRaisesRegex(ValueError, 'changed or was removed'):
                self.reviewed(value)

    def test_creation_environment_seed_folder_and_uploads_are_reviewed_without_contents(self):
        seed=Path(self.enterContext(tempfile.TemporaryDirectory(prefix='factory-pi-seed-')))
        (seed/'settings.json').write_text('{}')
        (seed/'models.json').write_text('{"providers":{}}')
        (seed/'private-preference.txt').write_text('Do not show seed-folder contents.')
        env=self.workspace/'service.env'
        env.write_text('SERVICE_TOKEN=synthetic-private-service-value\n')
        value={**self.values,'env_file':str(env),'pi_config':str(seed),'allow_uploads':True}
        saved,review,_=self.reviewed(value)
        draft=self.app.store.get('reviews',review['id'])['plan']['draft']
        self.assertEqual(draft['env_file'],str(env))
        self.assertEqual(draft['pi_config'],str(seed))
        self.assertTrue(draft['editor']['allow_uploads'])
        self.assertEqual(self.app.draft(saved['id'])['sections'][0]['values'],value)
        self.assertNotIn('synthetic-private-service-value',json.dumps(review))
        self.assertNotIn('Do not show seed-folder contents.',json.dumps(review))
        labels=[group['label'] for group in review['groups']]
        self.assertEqual(len(labels),len(set(labels)))
        _,foreign,_=self.reviewed({**value,'primary_agent':'codex','pi_config':'/unavailable/inactive-Pi-buffer'})
        self.assertFalse(self.app.store.get('reviews',foreign['id'])['plan']['draft'].get('pi_config'))

    def test_retargeted_reviewed_environment_refuses_before_creation_resource_probe(self):
        env=self.workspace/'selected.env'
        env.write_text('SYNTHETIC_ENV=original\n')
        _,review,body=self.reviewed({**self.values,'env_file':str(env)})
        other=self.workspace/'other.env'
        other.write_text('SYNTHETIC_ENV=other\n')
        env.unlink()
        env.symlink_to(other)
        with patch.object(operations.Service,'check_creation') as probe, \
             patch.object(manager_lifecycle,'launch') as launch:
            with self.assertRaisesRegex(ValueError,'changed its target'):
                self.app.creation_apply(body,'session')
        probe.assert_not_called()
        launch.assert_not_called()
        self.assertEqual(self.app.store.list('jobs'),[])
        self.assertEqual(self.app.store.get('reviews',review['id'])['plan']['draft']['env_file'],str(env))

    def test_creation_missing_seed_models_is_rejected_during_review_and_draft_is_kept(self):
        seed=Path(self.enterContext(tempfile.TemporaryDirectory(prefix='factory-pi-seed-')))
        values={**self.values,'primary_agent':'pi','network':'allowlist','pi_config':str(seed)}
        saved=self.app.creation_draft({'id':secrets.token_hex(16),'revision':0,'values':values})
        with self.assertRaisesRegex(ValueError,'Missing .*models.json'):
            self.app.creation_review({'draft':saved['id'],'revision':saved['revision']},'session')
        self.assertEqual(self.app.draft(saved['id'])['sections'][0]['values'],values)
        self.assertEqual(self.app.store.list('jobs'),[])

    def test_copy_never_inherits_private_environment_or_seed_paths(self):
        from ai_sandbox_factory import editor_settings
        config={**self.config,'profile':sandbox.load_profile('base'),'workspace':str(self.workspace),
                'env_file':'/private/source.env','pi_config':'/private/pi-home'}
        write_json(self.state/'config.json',config)
        editor_settings.save(self.state,{'allow_uploads':True})
        template=self.app.creation_template({'source':'example'})['values']
        self.assertEqual(template['env_file'],'')
        self.assertEqual(template['pi_config'],'')
        self.assertTrue(template['allow_uploads'])

    def test_creation_custom_prompt_validation_is_deferred_and_saved_choice_needs_a_source(self):
        value = {**self.values, 'prompt_choice': 'custom', 'prompt_name': '', 'prompt_text': 'Keep this incomplete draft.'}
        draft = self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': value})
        with self.assertRaisesRegex(ValueError, 'custom name and instructions'):
            self.app.creation_review({'draft': draft['id'], 'revision': 1}, 'session')
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values'], value)
        with self.assertRaisesRegex(ValueError, 'changed or was removed'):
            self.reviewed({**self.values, 'prompt_choice': 'saved:' + prompt_library.revision({'name': 'Forged', 'text': 'Forged'})})

    def test_copy_prompt_can_be_kept_changed_or_cleared_without_modifying_source(self):
        source = {'name': 'Source instructions', 'text': 'Keep this source copy.'}
        write_json(self.state / 'config.json', {**self.config, 'profile': sandbox.load_profile('base'), 'workspace': str(self.workspace)})
        prompt_library.assign(self.state, source)
        value = self.app.creation_template({'source': 'example'})['values']
        self.assertEqual(value['prompt_choice'], prompt_controls.defaults(source)['prompt_choice'])
        value.update(name='copied', workspace=str(self.workspace))
        for changes, expected in (({}, source), ({'prompt_choice': 'none'}, None),
                                  ({'prompt_choice': 'custom', 'prompt_name': 'New copy', 'prompt_text': 'New instructions.'}, {'name': 'New copy', 'text': 'New instructions.'})):
            with self.subTest(changes=changes):
                _, review, _ = self.reviewed({**value, **changes})
                self.assertEqual(self.app.store.get('reviews', review['id'])['plan']['draft']['system_prompt'], expected)
                self.assertEqual(prompt_library.selection(self.state), source)

    def test_folder_drafts_keep_incomplete_rows_and_review_compiles_canonical_grants(self):
        incomplete = {**self.values, 'extra_folders': [{'source': ''}], 'working_directory': '.'}
        saved = self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': incomplete})
        self.assertEqual(self.app.draft(saved['id'])['sections'][0]['values']['extra_folders'], [{'source': '', 'name': '', 'read_only': True}])
        with self.assertRaisesRegex(ValueError, 'Choose a host folder'):
            self.app.creation_review({'draft': saved['id'], 'revision': saved['revision']}, 'session')
        self.assertEqual(self.app.store.list('jobs'), [])
        (self.workspace / 'start').mkdir()
        with tempfile.TemporaryDirectory(prefix='factory-extra-data-') as data:
            path = Path(data).resolve() / 'shared-data'
            path.mkdir()
            path.chmod(0o775)
            value = {**self.values, 'extra_folders': [{'source': str(path), 'name': '', 'read_only': False}], 'working_directory': 'start'}
            _, review, _ = self.reviewed(value)
            actual = self.app.store.get('reviews', review['id'])['plan']['draft']
            self.assertEqual(actual['extra_folders'], [{'source': str(path), 'name': path.name, 'read_only': False}])
            self.assertEqual(actual['working_directory'], 'start')
            self.assertIn('read and write', json.dumps(review))

    def test_creation_folder_drafts_reject_nested_private_or_wrong_types(self):
        for row in ({'source': '/synthetic', 'token': 'synthetic-secret'}, {'source': False}, {'read_only': 'yes'}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.app.creation_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': {**self.values, 'extra_folders': [row]}})
        self.assertEqual(self.app.store.list('drafts'), [])

    def test_reviewed_creation_rejects_a_replaced_mount_and_keeps_literal_starting_path(self):
        (self.workspace / 'start ').mkdir()
        with tempfile.TemporaryDirectory(prefix='factory-create-reviewed-mount-') as data:
            root = Path(data).resolve()
            chosen, replacement = root / 'chosen ', root / 'replacement'
            chosen.mkdir(); replacement.mkdir()
            saved, review, body = self.reviewed({**self.values, 'working_directory':'start ',
                'extra_folders':[{'source':str(chosen), 'name':'reference', 'read_only':False}]})
            draft = self.app.store.get('reviews', review['id'])['plan']['draft']
            self.assertEqual(draft['working_directory'], 'start ')
            self.assertEqual(draft['extra_folders'][0]['source'], str(chosen))
            chosen.rename(root / 'previous')
            chosen.symlink_to(replacement, target_is_directory=True)
            with patch.object(manager_lifecycle, 'launch') as launch, self.assertRaisesRegex(ValueError, 'Host folder changed location'):
                self.app.creation_apply(body, 'session')
            launch.assert_not_called()
            self.assertEqual(self.app.store.list('jobs'), [])
            self.assertEqual(self.app.draft(saved['id'])['revision'], 1)
            self.assertFalse((self.root / self.values['name']).exists())

    def test_changed_draft_and_image_sources_require_a_new_review(self):
        saved, review, body = self.reviewed()
        self.app.creation_draft({'id': saved['id'], 'revision': 1, 'values': {**self.values, 'memory': '8g'}})
        with patch.object(manager_lifecycle, 'launch') as launched, self.assertRaisesRegex(ValueError, 'draft changed'):
            self.app.creation_apply(body, 'session')
        launched.assert_not_called()
        saved, review, body = self.reviewed()
        common = sandbox.common_profile()
        with patch.object(sandbox, 'common_profile', return_value={**common, 'digest': 'changed'}), \
                self.assertRaisesRegex(ValueError, 'image sources changed'):
            self.app.creation_apply(body, 'session')

    def test_conflicts_are_reported_without_deleting_any_resources(self):
        saved, review, body = self.reviewed()
        conflict = creation.ResourceConflicts('podman', None, (('exact-existing-container', 'id'),), ())
        with patch.object(operations.Service, 'check_creation', return_value=conflict), \
                patch.object(operations.Service, 'run') as run, self.assertRaisesRegex(ValueError, 'exact-existing-container'):
            self.app.creation_apply(body, 'session')
        run.assert_not_called()
        self.assertEqual((self.workspace / 'user.txt').read_text(), 'Keep this work.')

    def run_worker(self, body, leaf, *, cancel=False):
        def launch(store, job, fd, *, private_input=None):
            if cancel:
                self.app.cancel_creation(job['id'])
            with patch.object(self.controller_type, '_worker', side_effect=leaf):
                try:
                    manager_creation.execute(store.root, job['id'], os.dup(fd), json.loads(private_input) if private_input else None)
                except (ValueError, OSError, creation.Cancelled, creation.StopFailed):
                    pass
        with patch.object(manager_lifecycle, 'launch', side_effect=launch):
            return self.app.creation_apply(body, 'session')

    def leaf(self, service, draft, key, token, log):
        state = service.state / draft['name']
        # A manager marker here would invalidate the actual CLI reservation.
        creation.reserved(state, token)
        write_json(state / 'config.json', {'name': draft['name'], 'workspace': draft['workspace']})
        (state / creation.READY).write_text(token)

    def test_actual_reservation_and_terminal_receipt_survive_retry_and_draft_retained(self):
        saved, review, body = self.reviewed()
        result = self.run_worker(body, self.leaf)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        private = self.app.store.get('jobs', result['id'])
        self.assertEqual(sandbox_instance(self.root / self.values['name']), private['instance'])
        self.assertFalse((self.root / self.values['name'] / creation.MARKER).exists())
        self.assertEqual(self.app.draft(saved['id'])['revision'], 1)
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('replayed')):
            self.assertEqual(self.app.creation_apply(body, 'new session')['status'], 'succeeded')

    def test_cancel_before_reservation_keeps_draft_workspace_and_canonical_receipt(self):
        saved, review, body = self.reviewed()
        result = self.run_worker(body, lambda *args: self.fail('cancelled creation reached child'), cancel=True)
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(result['cancel_status'], 'accepted')
        self.assertFalse((self.root / self.values['name']).exists())
        self.assertEqual(self.app.draft(saved['id'])['revision'], 1)
        self.assertEqual((self.workspace / 'user.txt').read_text(), 'Keep this work.')

    def test_cancel_during_work_uses_existing_cleanup_and_does_not_delete_workspace(self):
        saved, review, body = self.reviewed()
        def leaf(service, draft, key, token, log):
            creation.reserved(service.state / draft['name'], token)
            self.app.cancel_creation(review['id'])
            controller = active[0]
            self.assertTrue(controller.requested.wait(5), 'creation owner did not receive cancellation')
        actual = creation.Creation
        active = []
        def controller():
            item = actual()
            active.append(item)
            return item
        with patch.object(creation, 'Creation', side_effect=controller), patch.object(actual, '_worker', side_effect=leaf):
            def launch(store, job, fd):
                with self.assertRaises(creation.Cancelled):
                    manager_creation.execute(store.root, job['id'], os.dup(fd))
            with patch.object(manager_lifecycle, 'launch', side_effect=launch):
                result = self.app.creation_apply(body, 'session')
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(result['cancel_status'], 'accepted')
        self.assertFalse((self.root / self.values['name']).exists())
        self.assertTrue((self.workspace / 'user.txt').exists())

    def test_copy_folder_grants_can_be_kept_or_explicitly_removed(self):
        with tempfile.TemporaryDirectory(prefix='factory-copy-extra-') as data:
            grant = {'source': str(Path(data).resolve()), 'name': 'reference', 'read_only': True}
            config = {**self.config, 'profile': sandbox.load_profile('base'), 'workspace': str(self.workspace), 'extra_folders': [grant]}
            write_json(self.state / 'config.json', config)
            value = self.app.creation_template({'source': 'example'})['values']
            self.assertEqual(value['extra_folders'], [grant])
            value.update(name='copied', workspace=str(self.workspace))
            for overrides, expected in (({}, [grant]), ({'extra_folders': []}, [])):
                with self.subTest(clear=bool(overrides)):
                    _, review, _ = self.reviewed({**value, **overrides})
                    self.assertEqual(self.app.store.get('reviews', review['id'])['plan']['draft']['extra_folders'], expected)

    def test_copy_uses_applied_profile_and_refuses_changed_or_recreated_source(self):
        profile = sandbox.load_profile('base')
        config = {**self.config, 'profile': profile, 'workspace': str(self.workspace)}
        write_json(self.state / 'config.json', config)
        value = self.app.creation_template({'source': 'example'})['values']
        self.assertEqual((value['name'], value['workspace']), ('', ''))
        value.update(name='copied', workspace=str(self.workspace))
        saved, review, body = self.reviewed(value)
        plan = self.app.store.get('reviews', review['id'])['plan']['draft']
        self.assertIsInstance(plan['model_providers'], dict)
        self.assertEqual(plan['reuse_from'], 'example')
        self.assertEqual(plan['_reuse_instance'], value['source_instance'])
        write_json(self.state / 'config.json', {**config, 'memory': '16g'})
        with self.assertRaisesRegex(ValueError, 'source sandbox settings changed'):
            self.app.creation_apply(body, 'session')
        write_json(self.state / 'config.json', config)
        (self.state / '.manager-instance').unlink()
        with self.assertRaisesRegex(ValueError, 'recreated'):
            self.app.creation_apply(body, 'session')

    def test_copy_sidecar_edits_are_stale_and_retained_choices_are_reviewed(self):
        skill = self.state / 'skills' / 'synthetic-skill'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: synthetic-skill\ndescription: A saved skill.\n---\n')
        config = {**self.config, 'profile': sandbox.load_profile('base'), 'workspace': str(self.workspace),
                  'extra_skills': [{'name': 'synthetic-skill', 'path': str(skill), 'digest': sandbox.tree_digest(skill)}],
                  'options': {'voice_input_language': 'it', 'codex_web_search': True}}
        write_json(self.state / 'config.json', config)
        from ai_sandbox_factory import editor_settings
        editor_settings.save(self.state, {'mode': 'browser', 'allow_uploads': True})
        value = self.app.creation_template({'source': 'example'})['values']
        value.update(name='copied', workspace=str(self.workspace))
        saved, review, body = self.reviewed(value)
        text = json.dumps(review)
        self.assertIn('synthetic-skill', text)
        self.assertIn('Speech language', text)
        self.assertIn('Codex Web Search', text)
        self.assertEqual(self.app.store.get('reviews', review['id'])['plan']['draft']['editor']['allow_uploads'], True)
        (self.state / 'allowlist.txt').write_text('changed.test:443\n')
        with self.assertRaisesRegex(ValueError, 'source sandbox settings changed'):
            self.app.creation_apply(body, 'session')

    def test_stop_and_cleanup_failure_retain_uncertainty_and_diagnostics(self):
        for failure in (creation.StopFailed('synthetic process cannot stop'), ValueError('synthetic cleanup failure')):
            saved, review, body = self.reviewed()
            def leaf(service, draft, key, token, log):
                self.leaf(service, draft, key, token, log)
                if isinstance(failure, creation.StopFailed):
                    raise failure
                raise ValueError('synthetic engine failure')
            with patch.object(operations.Service, 'run', side_effect=failure):
                result = self.run_worker(body, leaf)
            self.assertEqual(result['status'], 'uncertain', result.get('error'))
            self.assertIn(str(failure), result['error'])
            self.assertTrue((self.root / self.values['name'] / creation.MARKER).exists())
            self.assertEqual(self.app.draft(saved['id'])['revision'], 1)
            # Explicit fixture cleanup, never product recovery of an uncertain job.
            import shutil
            shutil.rmtree(self.root / self.values['name'])

    def test_custom_state_root_cannot_become_a_pi_workspace(self):
        for path in (self.app.store.path, self.state, self.root):
            with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, 'entire Factory state root'):
                self.reviewed({**self.values, 'workspace': str(path)})
        saved, review, body = self.reviewed()
        self.assertTrue(review['groups'])
        self.assertEqual(self.app.draft(saved['id'])['revision'], 1)

    def test_late_cancel_between_marker_and_terminal_receipt_is_acknowledged(self):
        saved, review, body = self.reviewed()
        actual = manager_creation.atomic_json
        def write(path, value):
            actual(path, value)
            if path.name == '.manager-instance':
                self.app.cancel_creation(review['id'])
        with patch.object(manager_creation, 'atomic_json', side_effect=write):
            result = self.run_worker(body, self.leaf)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertTrue(result['cancel_requested'])
        self.assertEqual(result['cancel_status'], 'too_late')

    def test_monitor_and_cleanup_errors_are_both_preserved(self):
        saved, review, body = self.reviewed()
        started = threading.Event()
        actual_get = manager_store.Store.get
        actual_controller = creation.Creation
        active = []
        def controller():
            result = actual_controller()
            active.append(result)
            return result
        def read(store, kind, key):
            if threading.current_thread().name == 'factory-web-create-cancel' and started.is_set():
                raise OSError('synthetic cancellation storage unreadable')
            return actual_get(store, kind, key)
        def leaf(service, draft, key, token, log):
            self.leaf(service, draft, key, token, log)
            started.set()
            self.assertTrue(active[0].requested.wait(5), 'monitor did not request controlled cancellation')
            raise ValueError('synthetic build stopped')
        with patch.object(creation, 'Creation', side_effect=controller), \
                patch.object(manager_store.Store, 'get', autospec=True, side_effect=read), \
                patch.object(operations.Service, 'run', side_effect=ValueError('synthetic cleanup unavailable')):
            result = self.run_worker(body, leaf)
        self.assertEqual(result['status'], 'uncertain')
        for reason in ('cancellation storage unreadable', 'cleanup unavailable', 'build stopped'):
            self.assertIn(reason, result['error'])
        self.assertTrue((self.root / self.values['name'] / creation.MARKER).exists())

    def test_completed_creation_keeps_success_after_late_monitor_error(self):
        saved, review, body = self.reviewed()
        entered, finished = threading.Event(), threading.Event()
        actual_get, actual_create = manager_store.Store.get, operations.Service.create
        def read(store, kind, key):
            if threading.current_thread().name == 'factory-web-create-cancel':
                entered.set()
                if not finished.wait(5):
                    raise OSError('fixture creation never finished')
                raise OSError('synthetic late monitoring error')
            return actual_get(store, kind, key)
        def create(service, draft, key, log, cancellation=None, *, creation_token=None):
            result = actual_create(service, draft, key, log, cancellation=cancellation, creation_token=creation_token)
            finished.set()
            return result
        def leaf(*args):
            self.leaf(*args)
            self.assertTrue(entered.wait(5), 'monitor never entered its delayed read')
        with patch.object(manager_store.Store, 'get', autospec=True, side_effect=read), \
                patch.object(operations.Service, 'create', autospec=True, side_effect=create):
            result = self.run_worker(body, leaf)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))
        self.assertIn('late monitoring error', result['recording_error'])
        self.assertEqual(sandbox_instance(self.root / self.values['name']), self.app.store.get('jobs', review['id'])['instance'])

    def detached(self, mode):
        if mode == 'keys':
            self.search_defaults()
        saved, review, body = self.reviewed()
        os.mkfifo(self.root / 'release.fifo')
        helper = Path(__file__).with_name('manager_creation_process.py').resolve()
        original, popen = host_platform.python_command, subprocess.Popen
        processes = []
        def command(module, *args):
            return [sys.executable, str(helper), 'manager', *args] if module == 'ai_sandbox_factory.manager_creation' else original(module, *args)
        def launch(*args, **kwargs):
            process = popen(*args, **kwargs)
            processes.append(process)
            return process
        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while not predicate():
                if time.monotonic() >= deadline:
                    log = self.app.store.path / 'jobs' / f'{review["id"]}.log'
                    self.fail(message + ': ' + log.read_text(errors='replace'))
                time.sleep(.02)
        released = False
        try:
            with patch.object(host_platform, 'python_command', side_effect=command), \
                    patch.object(manager_lifecycle.subprocess, 'Popen', side_effect=launch):
                job = self.app.creation_apply(body, 'session')
            wait_for(lambda: (self.root / 'entered').exists(), 'Creation leaf did not reach its gate')
            self.assertTrue(operation_locks.in_use(self.values['name']))
            self.assertEqual(self.app.job(job['id'])['status'], 'running')
            self.assertFalse((self.root / self.values['name'] / '.manager-instance').exists())
            if mode == 'cancel':
                self.app.cancel_creation(job['id'])
                wait_for(lambda: self.app.job(job['id'])['status'] == 'cancelled', 'Creation cancellation did not finish cleanup')
                self.assertEqual(self.app.job(job['id'])['cancel_status'], 'accepted')
                self.assertFalse((self.root / self.values['name']).exists())
            else:
                if mode == 'kill':
                    processes[0].kill()
                    processes[0].wait(20)
                    self.assertTrue(operation_locks.in_use(self.values['name']))
                    self.assertEqual(self.app.job(job['id'])['status'], 'running')
                with (self.root / 'release.fifo').open('wb', buffering=0) as gate:
                    gate.write(b'1')
                released = True
                expected = 'uncertain' if mode == 'kill' else 'succeeded'
                wait_for(lambda: self.app.job(job['id'])['status'] == expected, 'Creation did not publish the expected terminal result')
                self.assertTrue((self.root / 'leaf-completed').exists())
                if mode == 'keys':
                    self.assertTrue((self.root / 'search-key-received').exists())
                if mode == 'kill':
                    self.assertIn('exact partial creation', self.app.job(job['id'])['error'])
                else:
                    self.assertEqual(sandbox_instance(self.root / self.values['name']), self.app.store.get('jobs', job['id'])['instance'])
            self.assertEqual(self.app.draft(saved['id'])['revision'], 1)
            self.assertTrue((self.workspace / 'user.txt').exists())
            with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('replayed creation')):
                self.assertEqual(self.app.creation_apply(body, 'new session')['id'], job['id'])
        finally:
            for process in processes:
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    self.assertTrue(host_platform.stop_process_group(process), 'Owned fixture process group did not stop')
                    process.wait(timeout=20)
            if not released and mode != 'cancel' and (self.root / 'leaf-pid').exists():
                try:
                    os.kill(int((self.root / 'leaf-pid').read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_real_detached_creation_worker_and_owned_child_publish_success(self):
        self.detached('success')

    def test_real_detached_search_keys_pass_through_both_owned_stdin_handoffs(self):
        self.detached('keys')

    def test_real_detached_creation_cancellation_stops_child_and_cleans_owned_resources(self):
        self.detached('cancel')

    def test_creation_supervisor_death_preserves_child_ownership_and_uncertain_result(self):
        self.detached('kill')

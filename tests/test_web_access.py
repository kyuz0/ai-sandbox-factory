import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import network_groups as groups, web_access, sandbox
from ai_sandbox_factory.sandbox_options import options


def project_search(root, selection, changes=None):
    import runpy
    configure = runpy.run_path(str(Path(__file__).resolve().parents[1] /
        'ai_sandbox_factory/containers/dev/web-access-config.py'))['configure']
    agent = Path(root) / 'agent'
    runtime = Path(root) / 'runtime'
    agent.mkdir(exist_ok=True)
    runtime.mkdir(exist_ok=True)
    (runtime / 'web-providers.json').write_text(json.dumps(selection))
    (runtime / 'web-search.json').write_text(json.dumps(web_access.extension_config(selection)))
    statuses = configure(agent, runtime, changes)
    return statuses, json.loads((agent / 'web-search.json').read_text())


class WebAccessTests(unittest.TestCase):
    def test_explicit_order_survives_serialization_and_missing_keys(self):
        chosen = web_access.settings({'enabled': True, 'mode': 'searxng,brave,exa',
            'providers': {'brave': {'has_key': True}, 'exa': {}, 'openai': {'has_key': True},
                          'searxng': {'endpoint': 'https://search.example.org/sub/search/'}}})
        chosen = json.loads(json.dumps(chosen, sort_keys=True))
        self.assertEqual(list(web_access.active(chosen)), ['searxng', 'brave', 'exa'])
        self.assertEqual(list(web_access.active(web_access.hermes_settings(chosen))), ['searxng', 'brave', 'exa'])
        with tempfile.TemporaryDirectory() as root:
            _, config = project_search(root, chosen)
            self.assertNotIn('provider', config)
            self.assertEqual(config['searxngBaseUrl'], 'https://search.example.org/sub')
            self.assertEqual(config['searchRouting']['providers'], ['searxng', 'exa'])
            self.assertEqual(config['webSearch']['allowedProviders'], ['searxng', 'exa'])
            self.assertFalse(config['searchRouting']['useCurrentModel'])
            _, config = project_search(root, chosen, {'brave': 'synthetic'})
            self.assertEqual(config['searchRouting']['providers'], ['searxng', 'brave', 'exa'])
            chosen['enabled'] = False
            _, config = project_search(root, chosen)
            self.assertFalse(config['webSearch']['enabled'])
            self.assertNotIn('searchRouting', config)
            self.assertNotIn('braveApiKey', config)
            chosen.update(enabled=True, mode='brave,searxng')
            chosen['providers']['searxng']['endpoint'] = ''
            _, config = project_search(root, chosen, {'brave': ''})
            self.assertFalse(config['webSearch']['enabled'])
            self.assertNotIn('searchRouting', config)

    def test_explicit_order_never_expands_on_removal(self):
        for invalid in ['exa,exa', 'exa,', 'auto,exa', 'exa,missing', 'exa,brave', ['exa']]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                web_access.settings({'mode': invalid})
        search = {'mode': 'searxng,brave', 'providers': {'exa': {}, 'brave': {'has_key': True}}, 'enabled': True}
        web_access.reconcile_removal(search)
        self.assertEqual(search['mode'], 'brave')
        del search['providers']['brave']
        web_access.reconcile_removal(search)
        self.assertFalse(search['enabled'])
        self.assertFalse(web_access.destinations(search))

    def test_opencode_endpoint_is_optional_and_scoped(self):
        self.assertFalse(web_access.destinations(web_access.opencode_search('')))
        for endpoint in ['http://search', 'http://search/', 'http://search/search/']:
            self.assertEqual(options({'opencode_searxng_url': endpoint})['opencode_searxng_url'], 'http://search')
        self.assertEqual(web_access.destinations(web_access.opencode_search('https://sx.example.org:8888')),
                         [('sx.example.org', 8888)])
        for url in ['https://username@sx.example.org', 'http://sx.example.org?q=secret', 'file:///example']:
            with self.assertRaises(ValueError):
                options({'opencode_searxng_url': url})

    def test_reviewed_endpoint_is_checked_by_the_actual_helper_before_any_credential_write(self):
        import runpy
        helper = runpy.run_path(str(Path(__file__).resolve().parents[1] /
            'ai_sandbox_factory/containers/dev/web-access-config.py'))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            selected = web_access.settings({'enabled': True, 'providers': {
                'openai': {'endpoint': 'https://old.example/v1/responses', 'has_key': True}}})
            project_search(root, selected, {'openai': 'synthetic-old-key'})
            agent, runtime = root / 'agent', root / 'runtime'
            files = {path: path.read_bytes() for path in agent.iterdir()}
            selected['providers']['openai']['endpoint'] = 'https://new.example/v1/responses'
            (runtime / 'web-providers.json').write_text(json.dumps(selected))
            self.assertEqual(helper['bindings'](runtime)['providers'],
                             {'openai': 'https://new.example/v1/responses'})
            with self.assertRaisesRegex(ValueError, 'running endpoint differs'):
                helper['configure'](agent, runtime, {'openai': 'synthetic-old-key'},
                                    expected_endpoints={'openai': 'https://old.example/v1/responses'})
            self.assertEqual({path: path.read_bytes() for path in agent.iterdir()}, files)
            statuses = helper['configure'](agent, runtime, {'openai': 'synthetic-new-key'},
                expected_endpoints={'openai': 'https://new.example/v1/responses'})
            self.assertTrue(statuses['openai'])
            self.assertEqual(helper['configure'](agent, runtime, export_keys=True)['openai'],
                {'endpoint': 'https://new.example/v1/responses', 'key': 'synthetic-new-key'})

    def test_service_permissions_follow_selection(self):
        exa = {'enabled': True}
        self.assertEqual(web_access.destinations(exa), [('mcp.exa.ai', 443), ('api.exa.ai', 443)])
        self.assertEqual(web_access.destinations({'enabled': True, 'service': 'exa-api'}), web_access.destinations(exa))
        config = web_access.extension_config(exa)
        self.assertEqual(config['webSearch']['allowedProviders'], ['exa'])
        self.assertEqual(config['fetchRouting']['providers'], ['http'])
        self.assertFalse(config['fetchRouting']['allowRemoteHostedProviders'])
        self.assertTrue(config['lockProxy'])
        self.assertEqual(config['proxy'], 'http://127.0.0.1:3128')
        self.assertNotIn('proxy', web_access.extension_config(exa, False))
        self.assertEqual(web_access.destinations({'enabled': False}), [])
        self.assertEqual(web_access.destinations({'enabled': True, 'service': 'searxng', 'endpoint': 'https://search.example.net:8443'}), [('search.example.net', 8443)])

    def test_auto_default_and_legacy_single_provider_migration(self):
        self.assertEqual(web_access.settings({'enabled': True})['mode'], 'auto')
        for name in ('exa', 'exa-api', 'openai', 'brave', 'tavily'):
            value = web_access.settings({'enabled': True, 'service': name})
            expected = 'exa' if name == 'exa-api' else name
            self.assertEqual(value['mode'], expected)
            self.assertEqual(list(value['providers']), [expected])
        with self.assertRaises(ValueError):
            web_access.settings({'mode': 'brave', 'providers': {'exa': {}}})

    def test_only_and_auto_project_eligible_providers_and_endpoints(self):
        value = {'enabled': True, 'mode': 'auto', 'providers': {
            'exa': {}, 'brave': {'has_key': True}, 'tavily': {},
            'openai': {'has_key': True, 'endpoint': 'https://search.example.com/v1/responses', 'model': 'search-model'},
            'searxng': {'endpoint': 'https://searx.example.com'}}}
        config = web_access.extension_config(value)
        self.assertEqual(config['provider'], 'auto')
        self.assertEqual(config['webSearch']['allowedProviders'], ['exa', 'brave', 'openai', 'searxng'])
        self.assertNotIn('searchRouting', config)
        self.assertEqual(config['openaiSearchModel'], 'search-model')
        self.assertNotIn(('api.tavily.com', 443), web_access.destinations(value))
        value['mode'] = 'brave'
        config = web_access.extension_config(value)
        self.assertEqual(config['webSearch']['allowedProviders'], ['brave'])
        self.assertNotIn('openaiResponsesUrl', config)
        self.assertEqual(web_access.destinations(value), [('api.search.brave.com', 443)])

    def test_private_keys_migrate_and_project_only_active_credentials(self):
        import runpy
        runtime_code = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'ai_sandbox_factory/containers/dev/web-access-config.py'))
        configure, identity = runtime_code['configure'], runtime_code['identity']
        with tempfile.TemporaryDirectory() as temp:
            agent = Path(temp) / 'agent'; agent.mkdir()
            runtime = Path(temp) / 'runtime'; runtime.mkdir()
            value = web_access.settings({'enabled': True, 'providers': {'exa': {'has_key': True}, 'brave': {'has_key': True},
                'openai': {'endpoint': 'https://search.example.com/v1/responses', 'has_key': True}}})
            def save():
                (runtime / 'web-providers.json').write_text(json.dumps(value))
                (runtime / 'web-search.json').write_text(json.dumps(web_access.extension_config(value)))
            save()
            # Existing keyed Exa survives the merged Exa option and old marker format.
            (agent / 'sandbox-web-keys.json').write_text(json.dumps({identity('exa-api', {}): 'old-exa'}))
            (agent / 'sandbox-web-config.json').write_text('old-fingerprint')
            statuses = configure(agent, runtime, {'brave': '!literal-key', 'openai': 'openai-test-key'})
            self.assertTrue(all(statuses.values()))
            config = json.loads((agent / 'web-search.json').read_text())
            self.assertEqual(config['exaApiKey'], 'old-exa')
            self.assertEqual(config['braveApiKey'], '$!literal-key')
            self.assertEqual(config['webSearch']['allowedProviders'], ['exa', 'brave', 'openai'])
            self.assertEqual((agent / 'sandbox-web-keys.json').stat().st_mode & 0o777, 0o600)
            value['mode'] = 'brave'; save(); configure(agent, runtime)
            config = json.loads((agent / 'web-search.json').read_text())
            self.assertEqual(config['webSearch']['allowedProviders'], ['brave'])
            self.assertNotIn('exaApiKey', config)
            self.assertNotIn('openaiApiKey', config)
            value['mode'] = 'auto'; save()
            configure(agent, runtime, {'brave': ''})
            config = json.loads((agent / 'web-search.json').read_text())
            self.assertEqual(config['webSearch']['allowedProviders'], ['exa', 'openai'])
            # A key for one custom endpoint must not be sent to its replacement.
            value['providers']['openai']['endpoint'] = 'https://other.example.com/v1/responses'
            save(); configure(agent, runtime)
            config = json.loads((agent / 'web-search.json').read_text())
            self.assertEqual(config['webSearch']['allowedProviders'], ['exa'])
            self.assertNotIn('openaiApiKey', config)
            value['enabled'] = False; save()
            configure(agent, runtime, {'brave': 'saved-for-later'})
            config = json.loads((agent / 'web-search.json').read_text())
            self.assertEqual(config['webSearch'], {'enabled': False})
            self.assertEqual(config['commands']['websearch'], {'enabled': False})
            self.assertFalse({'braveApiKey', 'exaApiKey', 'openaiApiKey'} & config.keys())
            self.assertTrue(configure(agent, runtime, status_only=True)['brave'])
            self.assertEqual(web_access.guidance(value), '')
            value['enabled'] = True; save(); configure(agent, runtime)
            config = json.loads((agent / 'web-search.json').read_text())
            self.assertEqual(config['webSearch'], {'allowedProviders': ['exa', 'brave']})
            self.assertEqual(config['braveApiKey'], 'saved-for-later')
            self.assertNotIn('commands', config)
            with self.assertRaises(ValueError):
                configure(agent, runtime, {'unknown': 'key'})

    def test_no_ready_provider_disables_search_without_enabling_fallback(self):
        values = [
            {'enabled': True, 'mode': 'brave', 'providers': {'exa': {}, 'brave': {}}},
            {'enabled': True, 'providers': {'brave': {}, 'tavily': {}}},
            {'enabled': True, 'providers': {}},
            {'enabled': False, 'providers': {'exa': {}}},
        ]
        for value in values:
            with self.subTest(value=value):
                config = web_access.extension_config(value)
                self.assertEqual(config['webSearch'], {'enabled': False})
                self.assertEqual(config['commands']['websearch'], {'enabled': False})
                self.assertEqual(config['fetchRouting']['providers'], ['http'])
                self.assertEqual(web_access.destinations(value), [])
        guidance = web_access.guidance(values[0])
        self.assertIn('Web Search has no ready provider.', guidance)
        self.assertNotIn('Use web_search', guidance)
        self.assertIn('Use fetch_content', guidance)

    def test_only_provider_key_removal_and_restore_keep_valid_runtime_configuration(self):
        import runpy
        configure = runpy.run_path(str(Path(__file__).resolve().parents[1] /
            'ai_sandbox_factory/containers/dev/web-access-config.py'))['configure']
        with tempfile.TemporaryDirectory() as temp:
            agent = Path(temp) / 'agent'; agent.mkdir()
            runtime = Path(temp) / 'runtime'; runtime.mkdir()
            value = web_access.settings({'enabled': True, 'mode': 'brave', 'providers': {
                'exa': {}, 'brave': {'has_key': True}}})
            def save():
                (runtime / 'web-providers.json').write_text(json.dumps(value))
                (runtime / 'web-search.json').write_text(json.dumps(web_access.extension_config(value)))
            def config():
                return json.loads((agent / 'web-search.json').read_text())
            save(); configure(agent, runtime, {'brave': 'synthetic-brave'})
            self.assertEqual(config()['webSearch'], {'allowedProviders': ['brave']})
            configure(agent, runtime, {'brave': ''})
            self.assertEqual(config()['webSearch'], {'enabled': False})
            self.assertEqual(config()['commands']['websearch'], {'enabled': False})
            self.assertNotIn('braveApiKey', config())
            # Key insertion first runs against the previous public has_key=false;
            # that intermediate state must also be valid and must not enable Exa.
            value['providers']['brave']['has_key'] = False
            save(); statuses = configure(agent, runtime, {'brave': 'synthetic-restored'})
            self.assertEqual(config()['webSearch'], {'enabled': False})
            value = web_access.update_key_status(value, statuses, {'brave': 'synthetic-restored'})
            save(); configure(agent, runtime)
            self.assertEqual(value['mode'], 'brave')
            self.assertEqual(config()['webSearch'], {'allowedProviders': ['brave']})
            self.assertNotIn('commands', config())
            self.assertEqual(config()['braveApiKey'], 'synthetic-restored')
            self.assertNotIn('exaApiKey', config())

    def test_auto_keeps_remaining_provider_until_last_private_key_is_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            value = web_access.settings({'enabled': True, 'mode': 'auto', 'providers': {
                'brave': {'has_key': True}, 'tavily': {'has_key': True}}})
            def remove_key(name):
                nonlocal value
                changes = {name: ''}
                statuses, immediate = project_search(temp, value, changes)
                value = web_access.update_key_status(value, statuses, changes)
                _, settled = project_search(temp, value)
                self.assertEqual(settled, immediate)
                return settled

            _, both = project_search(temp, value, {'brave': 'synthetic-brave', 'tavily': 'synthetic-tavily'})
            self.assertEqual(both['webSearch'], {'allowedProviders': ['brave', 'tavily']})
            partial = remove_key('brave')
            self.assertEqual(partial['webSearch'], {'allowedProviders': ['tavily']})
            self.assertNotIn('commands', partial)
            self.assertNotIn('braveApiKey', partial)
            self.assertEqual(partial['tavilyApiKey'], 'synthetic-tavily')
            empty = remove_key('tavily')
            self.assertEqual(empty['provider'], 'auto')
            self.assertEqual(empty['webSearch'], {'enabled': False})
            self.assertEqual(empty['commands']['websearch'], {'enabled': False})
            self.assertNotIn('tavilyApiKey', empty)

    def test_saved_only_searxng_becomes_ready_when_its_endpoint_is_set(self):
        with tempfile.TemporaryDirectory() as temp:
            value = web_access.settings({'enabled': True, 'mode': 'searxng',
                                         'providers': {'exa': {}, 'searxng': {}}})
            _, missing = project_search(temp, value)
            self.assertEqual(missing, web_access.extension_config(value))
            self.assertEqual(missing['provider'], 'searxng')
            self.assertEqual(missing['webSearch'], {'enabled': False})
            self.assertEqual(missing['commands']['websearch'], {'enabled': False})
            self.assertNotIn('searxngBaseUrl', missing)
            self.assertEqual(web_access.destinations(value), [])
            value['providers']['searxng']['endpoint'] = 'https://search.example.org'
            _, ready = project_search(temp, value)
            self.assertEqual(ready, web_access.extension_config(value))
            self.assertEqual(ready['webSearch'], {'allowedProviders': ['searxng']})
            self.assertEqual(ready['searxngBaseUrl'], 'https://search.example.org')
            self.assertNotIn('commands', ready)
            self.assertEqual(web_access.destinations(value), [('search.example.org', 443)])

    def test_ready_provider_keeps_previous_fingerprint_and_manual_settings(self):
        import hashlib
        import runpy
        configure = runpy.run_path(str(Path(__file__).resolve().parents[1] /
            'ai_sandbox_factory/containers/dev/web-access-config.py'))['configure']
        with tempfile.TemporaryDirectory() as temp:
            agent = Path(temp) / 'agent'; agent.mkdir()
            runtime = Path(temp) / 'runtime'; runtime.mkdir()
            value = web_access.settings({'enabled': True})
            previous = {'provider': 'auto', 'webSearch': {'allowedProviders': ['exa']},
                'workflow': 'none', 'allowBrowserCookies': False,
                'fetchRouting': {'providers': ['http'], 'allowRemoteHostedProviders': False},
                'proxy': 'http://127.0.0.1:3128', 'lockProxy': True, 'ssrf': {'trustEnvProxy': True}}
            self.assertEqual(web_access.extension_config(value), previous)
            (runtime / 'web-providers.json').write_text(json.dumps(value))
            (runtime / 'web-search.json').write_text(json.dumps(previous))
            fingerprint = hashlib.sha256(json.dumps(previous, sort_keys=True).encode()).hexdigest()
            (agent / 'sandbox-web-config.json').write_text(json.dumps(fingerprint))
            customized = json.dumps({**previous, 'maxTokens': 1234, 'commands': {'websearch': {'enabled': False}}})
            (agent / 'web-search.json').write_text(customized)
            configure(agent, runtime)
            self.assertEqual((agent / 'web-search.json').read_text(), customized)

    def test_reusable_keys_are_private_and_bound_to_endpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'web-access-keys.json'
            value = {'enabled': True, 'mode': 'auto', 'providers': {'exa': {}, 'brave': {},
                'openai': {'endpoint': 'https://search.example.com/responses'}}}
            value = web_access.save_keys(path, value, {'exa': 'fake-exa', 'brave': 'fake-brave', 'openai': 'fake-openai'})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn('fake-exa', json.dumps(value))
            self.assertEqual(web_access.saved_keys(path, value), {'exa': 'fake-exa', 'brave': 'fake-brave', 'openai': 'fake-openai'})
            value['providers']['openai']['endpoint'] = 'https://different.example.com/responses'
            self.assertNotIn('openai', web_access.saved_keys(path, value))
            value = web_access.save_keys(path, value, {'exa': 'replacement-exa'})
            self.assertFalse(value['providers']['brave']['has_key'])
            self.assertEqual(web_access.saved_keys(path, value), {'exa': 'replacement-exa'})

    def test_default_settings_failure_restores_saved_keys(self):
        from ai_sandbox_factory import operations as sandbox_tui
        from ai_sandbox_factory import creation_defaults
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'cockpit.json'
            keyfile = path.with_name('web-access-keys.json')
            old = web_access.save_keys(keyfile, {'providers': {'exa': {}}}, {'exa': 'old-key'})
            original = keyfile.read_bytes()
            write = creation_defaults._write
            def fail_settings(target, value):
                if target == path:
                    raise OSError('Settings write failed')
                write(target, value)
            with patch.object(sandbox_tui, 'defaults_path', return_value=path), patch.object(creation_defaults, '_write', side_effect=fail_settings):
                with self.assertRaises(OSError):
                    sandbox_tui.save_defaults_with_search(dict(sandbox_tui.DEFAULT_SETTINGS), old, {'exa': 'new-key'})
            self.assertEqual(keyfile.read_bytes(), original)
            keyfile.chmod(0o644)
            with self.assertRaises(ValueError):
                web_access.saved_keys(keyfile, old)

    def test_reusable_key_validation_before_replacing_private_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'web-access-keys.json'
            value = {'providers': {'brave': {}, 'searxng': {}}}
            boundary = 'a' * 16384
            saved = web_access.save_keys(path, value, {'brave': boundary})
            self.assertEqual(web_access.saved_keys(path, saved), {'brave': boundary})
            before = path.read_bytes()
            for name, key, message in [('tavily', 'synthetic', 'add the provider'),
                                       ('searxng', '', 'does not use an API key'),
                                       ('brave', None, 'single line')]:
                with self.subTest(provider=name):
                    with self.assertRaisesRegex(ValueError, message):
                        web_access.save_keys(path, value, {name: key})
                    self.assertEqual(path.read_bytes(), before)
            cleared = web_access.save_keys(path, saved, {'brave': ''})
            self.assertFalse(cleared['providers']['brave']['has_key'])
            self.assertEqual(json.loads(path.read_text()), {})

    def test_credential_helper_reads_escaped_json_and_validates_decoded_keys(self):
        import builtins
        import io
        import os
        import runpy
        import sys
        from types import SimpleNamespace
        from contextlib import redirect_stdout
        helper = Path(__file__).resolve().parents[1] / 'ai_sandbox_factory/containers/dev/web-access-config.py'
        with tempfile.TemporaryDirectory() as temp:
            agent = Path(temp) / 'agent'; agent.mkdir()
            runtime = Path(temp) / 'runtime'; runtime.mkdir()
            selection = web_access.settings({'enabled': True, 'providers': {'brave': {'has_key': True}}})
            (runtime / 'web-providers.json').write_text(json.dumps(selection))
            (runtime / 'web-search.json').write_text(json.dumps(web_access.extension_config(selection)))
            paths = {'/home/node/.pi/agent': agent, '/opt/pi-security/config': runtime}
            def helper_import(name, globals=None, locals=None, fromlist=(), level=0):
                if name == 'pathlib' and fromlist == ('Path',):
                    return SimpleNamespace(Path=paths.__getitem__)
                return builtins.__import__(name, globals, locals, fromlist, level)

            def invoke(payload):
                previous_umask = os.umask(0o077)
                try:
                    with patch.object(sys, 'argv', [str(helper), '--keys-stdin']), \
                         patch.object(sys, 'stdin', io.StringIO(payload)), redirect_stdout(io.StringIO()) as output:
                        runpy.run_path(str(helper), run_name='__main__', init_globals={
                            '__builtins__': {**vars(builtins), '__import__': helper_import}})
                        return json.loads(output.getvalue())
                finally:
                    os.umask(previous_umask)

            key = chr(0x1f511) * 8400
            payload = json.dumps({'brave': key})
            self.assertGreater(len(payload), 100000)
            self.assertEqual(invoke(payload), {'brave': True})
            config_path = agent / 'web-search.json'
            self.assertEqual(json.loads(config_path.read_text())['braveApiKey'], key)
            saved = (agent / 'sandbox-web-keys.json').read_bytes()
            with self.assertRaisesRegex(ValueError, 'Invalid API key'):
                invoke(json.dumps({'brave': 'x' * 16385}))
            self.assertEqual((agent / 'sandbox-web-keys.json').read_bytes(), saved)
            self.assertEqual(json.loads(config_path.read_text())['braveApiKey'], key)

    def test_key_update_does_not_reactivate_a_stored_unused_key(self):
        value = {'enabled': True, 'providers': {'exa': {}, 'brave': {}, 'tavily': {'has_key': True}}}
        updated = web_access.update_key_status(value, {'exa': True, 'brave': True, 'tavily': False}, {'brave': 'new-key'})
        self.assertFalse(updated['providers']['exa']['has_key'])
        self.assertTrue(updated['providers']['brave']['has_key'])
        self.assertFalse(updated['providers']['tavily']['has_key'])

    def test_search_and_fetch_have_separate_permission_rules(self):
        policy = json.loads((Path(__file__).resolve().parents[1] /
            'ai_sandbox_factory/containers/dev/security/config/permissions.json').read_text())['permission']
        self.assertEqual(policy['web_search'], 'allow')
        self.assertEqual(policy['get_search_content'], 'allow')
        self.assertEqual(policy['fetch_content'], 'ask')
        self.assertEqual(policy['*'], 'ask')

    def test_reject_invalid_service_settings(self):
        for setting in ({'enabled': 'yes'}, {'service': 'invalid'}, {'providers': {'unknown': {}}},
                        {'endpoint': 'https://u:p@example.com'}, {'endpoint': 'https://example.com?a=1'},
                        {'service': 'openai', 'endpoint': 'https://example.com:99999'}):
            with self.assertRaises(ValueError):
                web_access.settings(setting)

    def test_category_selection_defaults_and_validation(self):
        self.assertFalse(options()['web_access']['enabled'])
        self.assertEqual(options()['website_groups'], [])
        self.assertEqual(options({'website_groups': ['dev-huggingface']})['website_groups'],
                         ['dev-huggingface'])
        self.assertEqual(groups.catalog()['dev-huggingface']['domains'],
                         ['.hf.co', '.hf.space', '.huggingface.co'])
        with self.assertRaises(ValueError):
            options({'website_groups': ['unknown']})
        with self.assertRaises(ValueError):
            options({'website_groups': ['dev-python', 'dev-python']})

    def test_docker_hub_is_an_opt_in_https_developer_service(self):
        self.assertNotIn('dev-docker', options()['website_groups'])
        with patch.object(groups, 'fetch', side_effect=AssertionError('Expected bundled rules')):
            rules = groups.snapshots(['dev-docker'])
        self.assertCountEqual(rules['dev-docker']['domains'], [
            'auth.docker.io', 'registry-1.docker.io', 'production.cloudflare.docker.com',
            'production.cloudfront.docker.com'])
        policy = sandbox.squid_config([], rules)
        self.assertLess(policy.index('http_access deny docker_hub !docker_tls'),
                        policy.index('http_access allow category_hosts'))
        self.assertIn('http_access deny category_hosts category_private', policy)

    def test_hermes_marketplaces_are_independent_bundled_host_lists(self):
        marketplace = 'hermes-marketplace'
        clawhub = 'hermes-clawhub'
        hosts = {'hermes-agent.nousresearch.com', 'nousresearch.github.io', 'github.com',
                 'api.github.com', 'raw.githubusercontent.com'}
        self.assertTrue({marketplace, clawhub}.isdisjoint(options()['website_groups']))
        with patch.object(groups, 'fetch', side_effect=AssertionError('Expected bundled rules')):
            for names, expected in [([marketplace], hosts), ([clawhub], {'clawhub.ai'}),
                                    ([marketplace, clawhub], hosts | {'clawhub.ai'})]:
                with self.subTest(names=names):
                    selected = options({'website_groups': names})['website_groups']
                    rules = groups.snapshots(selected)
                    self.assertEqual(set(rules), set(names))
                    policy = sandbox.squid_config([], rules)
                    allowed = [host for line in policy.splitlines() if line.startswith('acl category_hosts ')
                               for host in line.split()[4:]]
                    self.assertCountEqual(allowed, expected)
                    self.assertIn('http_access deny category_hosts category_private', policy)

    def test_extension_marketplaces_are_an_opt_in_bundled_category(self):
        name = 'dev-vscode-extensions'
        self.assertNotIn(name, options()['website_groups'])
        with patch.object(groups, 'fetch', side_effect=AssertionError('Bundled extension routes must stay offline')):
            selected = groups.snapshots([name])
        domains = selected[name]['domains']
        self.assertEqual(set(domains), {
            'open-vsx.org', 'openvsx.eclipsecontent.org', 'marketplace.visualstudio.com',
            '.gallery.vsassets.io', '.gallerycdn.vsassets.io',
        })
        restricted = sandbox.squid_config([])
        with_extensions = sandbox.squid_config([], selected)
        for domain in domains:
            self.assertIn(domain, with_extensions)
            self.assertNotIn(domain, restricted)
        self.assertIn('http_access deny category_hosts category_private', with_extensions)

    def test_new_authentication_categories_bundle_only_selected_hosts(self):
        expected = {
            'auth-google': {'accounts.google.com', 'www.gstatic.com'},
            'auth-gmail': {'gmail.com', 'mail.google.com', 'mail-attachment.google.com',
                          'mail-attachment.googleusercontent.com', 'accounts.google.com'},
            'auth-github': {'github.com', 'github.githubassets.com'},
            'auth-meta': {'auth.meta.com', 'www.facebook.com', 'static.xx.fbcdn.net',
                          'connect.facebook.net'},
        }
        catalog = groups.catalog()
        google_domains = set(catalog['auth-google']['domains'])
        self.assertLess(google_domains, set(catalog['auth-gmail']['domains']))
        self.assertTrue(expected.keys().isdisjoint(options()['website_groups']))
        self.assertNotIn('acl category_hosts', sandbox.squid_config([]))
        with patch.object(groups, 'fetch', side_effect=AssertionError('Bundled categories must stay offline')):
            for name, required in expected.items():
                with self.subTest(category=name):
                    selected = groups.snapshots(options({'website_groups': [name]})['website_groups'])
                    self.assertEqual(list(selected), [name])
                    policy = sandbox.squid_config([], selected)
                    domains = next(line.split()[4:] for line in policy.splitlines()
                                   if line.startswith('acl category_hosts '))
                    self.assertTrue(required.issubset(domains))
                    self.assertTrue(all(not domain.startswith('.') for domain in domains))
                    other_hosts = set().union(*(hosts for key, hosts in expected.items() if key != name))
                    if name in ('auth-google', 'auth-gmail'):
                        other_hosts -= google_domains
                    self.assertTrue(other_hosts.isdisjoint(domains))
                    self.assertTrue({
                        'drive.google.com', 'calendar.google.com', 'raw.githubusercontent.com',
                        'api.github.com', 'graph.facebook.com', 'www.instagram.com',
                    }.isdisjoint(domains))
                    self.assertIn('http_access deny category_hosts category_private', policy)

    def test_microsoft_auth_is_opt_in_and_keeps_login_rules_focused(self):
        self.assertNotIn('auth-microsoft', options()['website_groups'])
        self.assertEqual(options({'website_groups': ['auth-microsoft']})['website_groups'], ['auth-microsoft'])
        rules = groups.catalog()['auth-microsoft']['domains']
        def allowed(host):
            return any(host == rule or (rule.startswith('.') and
                (host == rule[1:] or host.endswith(rule))) for rule in rules)
        for host in ('aadcdn.msftauth.net', 'aadcdn.msauth.net', 'aadcdn.msftauthimages.net',
                     'aadcdn.msauthimages.net', 'login.live.com', 'login.microsoftonline.com',
                     'login.microsoft.com', 'ccs.login.microsoftonline.com',
                     'device.login.microsoftonline.com', 'autologon.microsoftazuread-sso.com',
                     'login.auth.microsoft.com', 'login.msftidentity.com', 'login.phonefactor.net'):
            self.assertTrue(allowed(host), host)
        for host in ('graph.microsoft.com', 'outlook.office.com', 'tenant.sharepoint.com',
                     'login.microsoftonline.com.evil.invalid', 'evilmsauth.net',
                     'login.live.com.evil.invalid', 'company-adfs.example.com'):
            self.assertFalse(allowed(host), host)

    def test_bundled_auth_list_never_fetches_or_inherits_stale_remote_rules(self):
        with tempfile.TemporaryDirectory() as temp:
            stale = {'auth-microsoft': {'domains': ['.unrelated.invalid']}}
            (Path(temp)/'auth-microsoft.json').write_text(json.dumps({'checked_at': 99999999999,
                'group': stale['auth-microsoft']}))
            with patch.object(groups, 'fetch', side_effect=AssertionError('Bundled authentication list must stay offline')):
                current = groups.snapshots(['auth-microsoft'], saved=stale, cache=temp)
            self.assertEqual(current['auth-microsoft'], groups.catalog()['auth-microsoft'])
            current['auth-microsoft']['domains'].append('.mutated.invalid')
            self.assertNotIn('.mutated.invalid', groups.catalog()['auth-microsoft']['domains'])
            with patch.object(groups, 'fetch', return_value='full:docs.example.net') as fetch:
                mixed = groups.snapshots(['auth-microsoft', 'dev-python'], cache=temp)
            fetch.assert_called_once_with('https://raw.githubusercontent.com/v2fly/domain-list-community/master/data/python')
            self.assertEqual(mixed['dev-python']['domains'], ['docs.example.net'])
            policy = sandbox.squid_config([('local-model.internal', 8000)], mixed)
            self.assertIn('login.microsoftonline.com', policy)
            self.assertIn('http_access deny category_hosts category_private', policy)
            self.assertTrue(policy.endswith('http_access deny all\n'))
            self.assertNotIn('login.microsoftonline.com', sandbox.squid_config([]))

    def test_updates_automatically_and_falls_back_offline(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(groups, 'fetch', return_value='python.org\nfull:docs.example.net\n'), patch.object(groups.time, 'time', return_value=100000):
                first = groups.snapshots(['dev-python'], cache=temp)
            self.assertEqual(first['dev-python']['domains'], ['.python.org', 'docs.example.net'])
            with patch.object(groups, 'fetch', side_effect=AssertionError('daily cache ignored')), patch.object(groups.time, 'time', return_value=100001):
                self.assertEqual(groups.snapshots(['dev-python'], cache=temp), first)
            with patch.object(groups, 'fetch', return_value='python.org\nnew.example.org\n'), patch.object(groups.time, 'time', return_value=200000):
                second = groups.snapshots(['dev-python'], cache=temp)
            self.assertIn('.new.example.org', second['dev-python']['domains'])
            warnings = []
            with patch.object(groups, 'fetch', side_effect=OSError('offline')), patch.object(groups.time, 'time', return_value=300000):
                self.assertEqual(groups.snapshots(['dev-python'], cache=temp, warn=warnings.append), second)
            self.assertIn('using the last available list', warnings[0])
            self.assertEqual(groups.snapshots([], cache=temp), {})

    def test_category_refresh_avoids_restart_when_membership_is_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            old = {'dev-python': {'domains': ['.python.org'], 'checked_at': 1}}
            new = {'dev-python': {'domains': ['.python.org'], 'checked_at': 2}}
            config = {'name': 'test', 'engine': 'podman', 'network': 'allowlist',
                      'options': {'website_groups': ['dev-python']}, 'website_groups': old}
            (state / 'allowlist.txt').write_text('')
            policy = sandbox.network_policy(config, [])
            (state / 'squid.conf').write_text(policy)
            with patch.object(groups, 'snapshots', return_value=new), \
                 patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
                 patch.object(sandbox, 'restart_existing') as restart:
                updated = sandbox.update_network(config, state, '')
                restart.assert_not_called()
                self.assertEqual(updated['website_groups'], new)
                self.assertEqual((state / 'squid.conf').read_text(), policy)

    def test_category_refresh_rolls_back_when_gateway_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            old = {'dev-python': {'domains': ['.python.org']}}
            new = {'dev-python': {'domains': ['.python.org', '.example.org']}}
            config = {'name': 'test', 'engine': 'podman', 'network': 'allowlist',
                      'options': {'website_groups': ['dev-python']}, 'website_groups': old}
            (state / 'allowlist.txt').write_text('')
            policy = sandbox.network_policy(config, [])
            (state / 'squid.conf').write_text(policy)
            sandbox.write_json(state / 'config.json', config)
            with patch.object(groups, 'snapshots', return_value=new), \
                 patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
                 patch.object(sandbox, 'restart_existing') as restart, \
                 patch.object(sandbox, 'ensure_gateway', side_effect=[RuntimeError('gateway failed'), None]):
                with self.assertRaisesRegex(RuntimeError, 'gateway failed'):
                    sandbox.update_network(config, state, '')
                self.assertEqual(restart.call_count, 2)
            self.assertEqual((state / 'squid.conf').read_text(), policy)
            self.assertEqual(json.loads((state / 'config.json').read_text()), config)

    def test_unwritable_cache_keeps_downloaded_or_saved_categories_usable(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / 'file'
            cache.write_text('not a directory')
            warnings = []
            with patch.object(groups, 'fetch', return_value='new.example.org'):
                downloaded = groups.snapshots(['dev-python'], cache=cache, warn=warnings.append)
            self.assertEqual(downloaded['dev-python']['domains'], ['.new.example.org'])
            self.assertIn('Could not cache', warnings[0])
            with patch.object(groups, 'fetch', side_effect=OSError('offline')):
                saved = groups.snapshots(['dev-python'], downloaded, cache=cache, warn=warnings.append)
            self.assertEqual(saved, downloaded)

    def test_recursive_v2fly_and_exact_hosts(self):
        source = {'python': 'include:shared\nfull:exact.example.org\nexample.net @ads\n', 'shared': 'domain:python.org\n'}
        self.assertEqual(groups.expand_v2fly('python', source.__getitem__), ['.python.org', 'exact.example.org', '.example.net'])
        for text in ('include:python', 'regexp:.*', 'include:shared @foo'):
            with self.assertRaises(ValueError):
                groups.expand_v2fly('python', lambda _: text)

    def test_policy_preserves_explicit_ports_and_does_not_grant_unknown_sites(self):
        category = {'python': {'domains': ['.python.org', '.docs.python.org', 'python.org']}}
        policy = sandbox.squid_config([('local-model.internal', 8000)], category)
        self.assertEqual(groups.collapse(category), ['.python.org'])
        self.assertIn('http_access deny !sandbox_hosts !category_hosts', policy)
        self.assertLess(policy.index('http_access allow host_0 port_0'), policy.index('http_access deny category_hosts category_private'))
        self.assertIn('http_access allow category_hosts category_https category_connect', policy)
        self.assertTrue(policy.endswith('http_access deny all\n'))
        self.assertNotIn('category_hosts', sandbox.squid_config([('local-model.internal', 8000)]))
        for invalid in ('.127.0.0.1', '.com', 'a\nallow all', '.bad..org'):
            with self.assertRaises(ValueError):
                groups.domain(invalid)

    def test_search_grants_are_derived_and_removable(self):
        config = {'options': {'web_access': {'enabled': True}}}
        self.assertIn('mcp.exa.ai', sandbox.network_policy(config, []))
        config['options']['web_access']['enabled'] = False
        self.assertNotIn('mcp.exa.ai', sandbox.network_policy(config, []))


if __name__ == '__main__':
    unittest.main()

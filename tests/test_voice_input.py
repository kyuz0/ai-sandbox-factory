"""Dictation reuses the existing inference and network boundaries."""
from pathlib import Path
import tempfile
import unittest

from ai_sandbox_factory import inference, sandbox, settings_catalog, settings_controls, settings_plan, voice_input
from ai_sandbox_factory.sandbox_options import options


class VoiceInput(unittest.TestCase):
    def config(self, **changes):
        return {'engine': 'podman', 'network': 'allowlist', 'primary_agent': 'pi',
                'options': options({'voice_input': True, 'voice_input_port': '8081',
                                    'voice_input_model': 'synthetic-asr'}), **changes}

    def test_selected_voice_only_port_has_no_chat_or_discovery_operations(self):
        config = self.config()
        routes = inference.routes(config)
        self.assertEqual(routes['local-8081']['operations'], [{'method': 'POST', 'path': '/v1/audio/transcriptions', 'streamUpload': True}])
        self.assertTrue(routes['local-8081']['local'])
        self.assertEqual(voice_input.editor_settings(config), {
            'frostpi.voiceInput.provider': 'custom',
            'frostpi.voiceInput.endpoint': 'http://127.0.0.1:19431/r/local-8081/v1',
            'frostpi.voiceInput.model': 'synthetic-asr', 'frostpi.voiceInput.language': ''})
        self.assertNotIn('local_model_ports', config)

    def test_hermes_transcription_uses_only_the_selected_companion_route(self):
        config = self.config(primary_agent='hermes', local_model_ports='8000')
        self.assertEqual(voice_input.companion_endpoint(config), 'http://127.0.0.1:19431/r/local-8081/v1')
        operation = {'method': 'POST', 'path': '/v1/audio/transcriptions', 'streamUpload': True}
        routes = inference.routes(config)
        self.assertEqual(routes['local-8081']['operations'], [operation])
        self.assertNotIn(operation, routes['local-8000']['operations'])
        config['options']['voice_input'] = False
        self.assertEqual(voice_input.companion_endpoint(config), '')
        self.assertNotIn('local-8081', inference.routes(config))

    def test_chat_and_voice_can_share_a_connection_without_broadening_other_connections(self):
        routes = inference.routes(self.config(local_model_ports='8000,8081'))
        self.assertIn({'method': 'POST', 'path': '/v1/chat/completions'}, routes['local-8081']['operations'])
        self.assertNotIn({'method': 'POST', 'path': '/v1/audio/transcriptions', 'streamUpload': True}, routes['local-8000']['operations'])

    def test_voice_only_uses_the_existing_local_model_gateway_and_saved_allowlist(self):
        config = self.config()
        text = voice_input.allowlist(config, 'example.test:443\n')
        self.assertEqual(voice_input.allowlist(config, text), text)
        rules = sandbox.parse_rules(text)
        sandbox.configure_local_gateway(config, None, rules)
        self.assertTrue(config['local_model_gateway'])
        self.assertIsNone(config['local_model_ports'])
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory); (state / 'allowlist.txt').write_text('example.test:443\n')
            normalized = settings_plan.normalize({'options': {}, 'network': 'allowlist'}, state, {'options': config['options']})
            self.assertIn('local-model.internal:8081', normalized['allowlist'])

    def test_switching_or_disabling_reconciles_managed_local_rules_and_preserves_chat(self):
        before = self.config()
        original = 'example.test:443\nlocal-model.internal:8081\n'
        after = self.config(options=options({'voice_input': True, 'voice_input_port': '9001', 'voice_input_model': 'asr'}))
        updated = voice_input.allowlist(after, original, before)
        self.assertNotIn('local-model.internal:8081', updated)
        self.assertIn('local-model.internal:9001', updated)
        after['options']['voice_input'] = False
        self.assertNotIn('local-model.internal:', voice_input.allowlist(after, original, before))
        after['local_model_ports'] = '8081'
        self.assertIn('local-model.internal:8081', voice_input.allowlist(after, original, before))
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder); (state / 'allowlist.txt').write_text(original)
            after.pop('local_model_ports')
            normalized = settings_plan.normalize({**before, 'network': 'allowlist'}, state, {'options': after['options']})
            self.assertNotIn('local-model.internal:8081', normalized['allowlist'])

    def test_copy_notice_is_removed_when_choosing_an_agent_without_voice_input(self):
        from ai_sandbox_factory import operations
        draft = {'primary_agent': 'pi', 'options': {}, '_voice_copy_notice': 'Synthetic Pi voice setup requirement.'}
        converted = operations.copy_for_agent(draft, 'codex')
        self.assertNotIn('_voice_copy_notice', converted)
        self.assertFalse(converted['options']['voice_input'])

    def test_disabling_removes_the_route_and_clears_generated_frostpi_settings(self):
        config = self.config(options=options({'voice_input': False}))
        self.assertNotIn('local-8081', inference.routes(config))
        self.assertEqual(voice_input.editor_settings(config)['frostpi.voiceInput.provider'], 'custom')
        self.assertTrue(all(value == '' for key, value in voice_input.editor_settings(config).items() if not key.endswith('.provider')))
        self.assertNotIn('local-8081', inference.routes(self.config(primary_agent='codex')))

    def test_invalid_choices_name_the_failed_constraint(self):
        for value in ('0', '65536', 'not-a-port'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'server port from 1 to 65535'):
                options({'voice_input': True, 'voice_input_port': value, 'voice_input_model': 'model'})
        with self.assertRaisesRegex(ValueError, 'speech-to-text model ID'):
            options({'voice_input': True, 'voice_input_port': '8081'})

    def test_unrestricted_gateway_only_proxies_the_selected_local_services(self):
        config = self.config(network='unrestricted')
        sandbox.configure_local_gateway(config, None, [])
        self.assertTrue(sandbox.needs_gateway(config))
        self.assertEqual(sandbox.local_gateway_rules(config), [('local-model.internal', 8081)])
        sandbox.configure_local_gateway(config, '8081,8000', [])
        self.assertEqual(sandbox.network_policy(config, [('ignored.example', 443)]),
                         sandbox.squid_config([('local-model.internal', 8000), ('local-model.internal', 8081)]))
        config['options']['voice_input'] = False
        sandbox.configure_local_gateway(config, None, [])
        self.assertFalse(sandbox.needs_gateway(config))

    def test_both_user_interfaces_expose_the_same_voice_choices(self):
        fields = settings_controls.groups(self.config())['models'][1]
        self.assertEqual({field.key for field in fields}, {'local_model_ports', *voice_input.DEFAULTS})
        self.assertNotIn('models', settings_controls.groups(self.config(primary_agent='claude')))
        self.assertNotIn('voice-input', settings_catalog.CATEGORIES)
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / 'allowlist.txt').write_text('')
            for enabled in (False, True):
                config = self.config()
                config['options']['voice_input'] = enabled
                controls = settings_controls.describe(config, state)
                self.assertNotIn('voice-input', {row['id'] for row in controls})
                models = next(row for row in controls if row['id'] == 'models')
                self.assertEqual(models['groups'], [{'id':'local-models', 'label':'Local models', 'collapsed':False},
                    {'id':'voice-input', 'label':'Voice input',
                    'state_field':'voice_input', 'collapsed':True}])
                self.assertEqual({field['key'] for field in models['fields'] if field['group'] == 'voice-input'}, set(voice_input.DEFAULTS))
                self.assertEqual({field['key'] for field in models['fields'] if field['group'] == 'local-models'}, {'local_model_ports'})
                prepared = settings_controls.prepare(config, state, 'models', {'voice_input':not enabled})
                self.assertEqual(prepared['changes']['options']['voice_input'], not enabled)


if __name__ == '__main__':
    unittest.main()


class SpeechProviders(unittest.TestCase):
    def config(self, source='openrouter', **settings):
        return {'options': options({'voice_input': True, 'voice_input_source': source,
                                   'voice_input_model': 'synthetic-asr', **settings}),
                'hosted_connections': {'openrouter': {}, 'huggingface': {}}}

    def test_hosted_routes_use_selected_connection_and_revoke_only_speech(self):
        for source, prefix in [('openrouter', '/api/v1'), ('huggingface', '/v1')]:
            config = self.config(source)
            routes = inference.routes(config)
            operation = {'method': 'POST', 'path': prefix + '/audio/transcriptions', 'streamUpload': True}
            self.assertIn(operation, routes[source]['operations'])
            self.assertFalse(any(op['path'].endswith('/audio/transcriptions') for name, route in routes.items()
                                 if name != source for op in route['operations']))
            generated = voice_input.editor_settings(config)
            self.assertEqual(generated['frostpi.voiceInput.provider'], 'custom')
            self.assertEqual(generated['frostpi.voiceInput.endpoint'], f'http://127.0.0.1:19431/r/{source}{prefix}')
            config['options']['voice_input'] = False
            remaining = inference.routes(config)
            self.assertEqual(set(remaining), set(routes))
            self.assertNotIn(operation, remaining[source]['operations'])
            self.assertTrue(any(op['path'].endswith('/chat/completions') for op in remaining[source]['operations']))

    def test_manual_endpoint_cannot_borrow_a_provider_route_or_credentials(self):
        config = self.config('custom', voice_input_url='https://openrouter.ai/api/v1')
        route = inference.routes(config)['voice-custom']
        self.assertEqual(route['auth'], {'type': 'none'})
        self.assertEqual(route['origin'], 'https://openrouter.ai')
        self.assertEqual(route['operations'], [{'method': 'POST', 'path': '/api/v1/audio/transcriptions', 'streamUpload': True}])
        config['model_providers'] = [{'name': 'voice-custom', 'manifest': {'inference': {'origin': 'https://different.example', 'auth': {'type': 'bearer'}, 'operations': []}}}]
        with self.assertRaisesRegex(ValueError, 'reserved for the manual speech endpoint'):
            inference.routes(config)

    def test_manual_loopback_uses_the_local_gateway_and_https_names_remain_remote(self):
        config = self.config('custom', voice_input_url='http://localhost:8081/speech/v1')
        route = inference.routes(config)['voice-custom']
        self.assertTrue(route['local'])
        self.assertEqual(route['origin'], 'http://local-model.internal:8081')
        self.assertEqual(voice_input.port(config), 8081)
        self.assertIn('local-model.internal:8081', voice_input.allowlist(config, ''))
        for invalid in ['https://localhost:8081/v1', 'ftp://host/v1', 'http://user:pass@host/v1', 'http://host/v1?key=secret']:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'Voice input:'):
                self.config('custom', voice_input_url=invalid)

    def test_manual_api_paths_and_loopback_addresses_are_validated_before_saving(self):
        config = self.config('custom', voice_input_url='https://speech.example/api/v1.0')
        self.assertEqual(inference.routes(config)['voice-custom']['operations'][0]['path'], '/api/v1.0/audio/transcriptions')
        for value in ('https://speech.example/../v1', 'https://speech.example/v1..2', 'https://speech.example/a//b', 'https://speech.example/v1%2fother', 'http://[::1]:8081/v1', 'http://127.0.0.2:8081/v1', 'http://0.0.0.0:8081/v1'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Voice input:'):
                self.config('custom', voice_input_url=value)

    def test_missing_or_removed_voice_provider_is_actionable_before_mutation(self):
        from ai_sandbox_factory import hosted_models
        from unittest.mock import patch
        config = self.config()
        with patch.object(inference, 'up') as start, patch.object(inference, 'credentials') as credentials:
            with self.assertRaisesRegex(ValueError, 'Voice input uses this provider'):
                hosted_models.remove(config, '.', 'openrouter')
            start.assert_not_called(); credentials.assert_not_called()
        config['hosted_connections'] = {}
        with self.assertRaisesRegex(ValueError, 'Connect it in Model providers'):
            inference.routes(config)

    def test_catalogue_error_retains_status_and_marks_the_existing_diagnostic_prefix_limit(self):
        from unittest.mock import Mock, patch
        response = Mock(status=503)
        response.read.return_value = b'fixture overloaded ' + b'x' * 65536
        connection = Mock(); connection.getresponse.return_value = response
        with patch.object(voice_input.http.client, 'HTTPSConnection', return_value=connection):
            with self.assertRaisesRegex(ValueError, 'HTTP 503: fixture overloaded.*diagnostic truncated'):
                voice_input._get('https://speech.example/models')
        response.read.assert_called_once_with(65537)
        connection.close.assert_called_once()

    def test_catalogues_select_explicit_speech_capability_and_follow_only_public_hf_pagination(self):
        from unittest.mock import patch
        local = {'data': [{'id': 'chat', 'capabilities': {'chat': True}}, {'id': 'unknown'},
                          {'id': 'unsupported', 'capabilities': True, 'architecture': {'output_modalities': True}},
                          {'id': 'speech', 'capability': 'audio_asr'}]}
        with patch.object(voice_input, '_get', return_value=(local, '')) as get:
            self.assertEqual(voice_input.catalogue('local', port='8081'), ['speech'])
            self.assertEqual(get.call_args.args, ('http://127.0.0.1:8081/v1/models',))
        rows = lambda name: [{'id': name, 'inferenceProviderMapping': [{'status': 'live', 'task': 'automatic-speech-recognition'}]}]
        with patch.object(voice_input, '_get', side_effect=[(rows('one'), '<https://huggingface.co/api/models?cursor=next>; rel="next"'), (rows('two'), '')]):
            self.assertEqual(voice_input.catalogue('huggingface'), ['one', 'two'])
        with patch.object(voice_input, '_get', return_value=([], '<https://different.example/api/models>; rel="next"')):
            with self.assertRaisesRegex(ValueError, 'unexpected pagination destination'):
                voice_input.catalogue('huggingface')


class VoiceCreation(unittest.TestCase):
    def test_hosted_voice_and_new_connection_are_saved_before_start(self):
        import json
        from unittest.mock import patch
        from ai_sandbox_factory import operations
        draft = {**operations.DEFAULT_SETTINGS, 'name': 'speech-example', 'workspace': '/fixture',
                 'engine': 'podman', 'profile': 'base', 'network': 'allowlist', 'allowlist': '',
                 'options': options({'voice_input': True, 'voice_input_source': 'huggingface', 'voice_input_model': 'fixture-asr'}),
                 '_hosted_changes': {'huggingface': {'provider': 'huggingface'}}}
        with tempfile.TemporaryDirectory() as folder:
            service = operations.Service(folder)
            def create(argv, log):
                initial = json.loads(Path(argv[argv.index('--options-file') + 1]).read_text())
                self.assertFalse(initial['voice_input'])
                state = Path(folder) / draft['name']; state.mkdir()
                (state / 'config.json').write_text(json.dumps({'name': draft['name'], 'options': initial}))
            with patch.object(service, 'run', side_effect=create):
                state = service.save_configuration(draft, lambda text: None)
            saved = json.loads((state / 'config.json').read_text())
            self.assertTrue(saved['options']['voice_input'])
            self.assertIn('huggingface', saved['hosted_connections'])
            self.assertIn('huggingface', inference.routes(saved))

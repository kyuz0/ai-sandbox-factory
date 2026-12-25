"""Contract tests for the managed Hermes voice output route."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import inference, sandbox, voice_input, voice_output, settings_controls
from ai_sandbox_factory.sandbox_options import options


def config(**values):
    return {'primary_agent': 'hermes', 'network': 'allowlist', 'options': options({
        'voice_output': True, 'voice_output_port': '8092', 'voice_output_model': 'synthetic-tts',
        'voice_output_voice': 'sample', **values})}


class VoiceOutput(unittest.TestCase):
    def test_isolated_endpoint_and_shared_port_removal(self):
        value = config()
        self.assertEqual(inference.routes(value)['local-8092']['operations'], [
            {'method': 'POST', 'path': '/v1/audio/speech', 'speech': {'model': 'synthetic-tts', 'voice': 'sample'}}])
        self.assertEqual(voice_output.runtime(value)['base_url'], 'http://127.0.0.1:19431/r/local-8092/v1')
        shared = config(voice_input=True, voice_input_port='8092', voice_input_model='synthetic-asr')
        rules = 'example.test:443\nlocal-model.internal:8092\n'
        self.assertEqual(voice_input.allowlist(value, rules, shared), rules)
        disabled = config(voice_output=False, voice_input=True, voice_input_port='8092', voice_input_model='synthetic-asr')
        self.assertEqual(voice_input.allowlist(disabled, rules, shared), rules)
        self.assertEqual(len(inference.routes(shared)['local-8092']['operations']), 2)
        self.assertEqual(sandbox.local_gateway_rules(shared), [('local-model.internal', 8092)])
        disabled['options']['voice_input'] = False
        self.assertEqual(voice_input.allowlist(disabled, rules, shared), 'example.test:443\n')
        self.assertFalse(inference.routes(disabled))
        disabled['local_model_ports'] = '8092'
        self.assertEqual(voice_input.allowlist(disabled, rules, shared), rules)
        self.assertFalse(any('speech' in row for row in inference.routes(disabled)['local-8092']['operations']))

    def test_hermes_only_and_validation(self):
        for agent in ('pi', 'opencode', 'codex'):
            value = {**config(), 'primary_agent': agent}
            self.assertIsNone(voice_output.runtime(value))
            self.assertFalse(inference.routes(value))
            self.assertFalse(any(f.key in voice_output.DEFAULTS for _,fields in settings_controls.groups(value).values()
                                 for f in fields))
        for bad in ({'voice_output_port': 65536}, {'voice_output_source': 'custom'},
                    {'voice_output_model': ''}, {'voice_output': 1}, {'voice_output_voice': 'id\nbad'}):
            with self.assertRaises(ValueError):
                config(**bad)

    def test_hosted_route_needs_explicit_connection(self):
        value = config(voice_output_source='openrouter')
        with self.assertRaisesRegex(ValueError, 'Connect OpenRouter'):
            inference.routes(value)
        value['hosted_connections'] = {'openrouter': {}}
        routes = inference.routes(value)
        self.assertEqual(set(routes), {'openrouter'})
        self.assertEqual(routes['openrouter']['operations'][-1]['path'], '/api/v1/audio/speech')
        self.assertEqual(voice_output.runtime(value)['base_url'], 'http://127.0.0.1:19431/r/openrouter/api/v1')
        self.assertFalse(sandbox.local_gateway_rules(value))

    def test_enable_hosted_output_with_new_connection_before_start(self):
        from ai_sandbox_factory import hosted_models, operations, settings_projection
        draft = {**operations.DEFAULT_SETTINGS, **config(voice_output_source='openrouter'),
                 'name': 'speech-example', 'workspace': '/fixture', 'engine': 'podman', 'profile': 'base',
                 'primary_auth': 'copy',
                 'allowlist': '', '_hosted_changes': {'openrouter': {'provider': 'openrouter', 'key': 'synthetic'}}}
        with tempfile.TemporaryDirectory() as folder:
            service = operations.Service(folder)

            def create(argv, log):
                initial = json.loads(Path(argv[argv.index('--options-file') + 1]).read_text())
                self.assertFalse(initial['voice_output'])
                self.assertNotIn('--start', argv)
                target = Path(folder) / draft['name']
                target.mkdir()
                (target / 'allowlist.txt').write_text('')
                (target / 'config.json').write_text(json.dumps({
                    'name': draft['name'], 'primary_agent': 'hermes', 'profile': {'path': '/fixture/base'}, 'options': initial}))

            with patch.object(service, 'run', side_effect=create):
                state = service.save_configuration(draft, lambda text: None)
            saved = json.loads((state / 'config.json').read_text())
            self.assertTrue(voice_output.hosted(saved))
            self.assertEqual(saved['hosted_connections'], {'openrouter': {}})
            self.assertEqual(inference.routes(saved)['openrouter']['operations'][-1]['speech']['voice'], 'sample')
            with self.assertRaisesRegex(ValueError, 'Voice output'):
                hosted_models.remove(saved, state, 'openrouter')
            copied = settings_projection.local_copy(saved, state)
            self.assertFalse(copied['options']['voice_output'])
            self.assertEqual(copied['options']['voice_output_voice'], 'sample')

    def test_local_roles_and_voices(self):
        rows = {'data': [{'id': 'qwen3-asr', 'architecture': {'input_modalities': ['text', 'audio'], 'output_modalities': ['text']}},
                         {'id': 'chat', 'architecture': {'input_modalities': ['text', 'audio'], 'output_modalities': ['text']}},
                         {'id': 'synthetic-tts', 'architecture': {'output_modalities': ['audio']}}]}
        with patch.object(voice_input, '_get', side_effect=[(rows,''), (rows,''), (rows,''), ({'voices':['a','b','a']},'')]):
            self.assertEqual(voice_input.catalogue('local',port='8091'), ['qwen3-asr'])
            self.assertEqual(voice_output.catalogue('local',port='8091'), ['synthetic-tts'])
            self.assertEqual(voice_output.catalogue('local',port='8091',model='synthetic-tts'), ['a','b'])

    def test_qwen_languages_are_local_and_verified_against_the_current_model_list(self):
        for model in ('kokoro', 'qwen3-tts'):
            endpoint = {'data': [{'id': model, 'architecture': {'output_modalities': ['audio']}}]}
            with patch.object(voice_input, '_get', return_value=(endpoint, None)) as get:
                query = dict(source='local', port='8092', model='qwen3-tts')
                if model == 'kokoro':
                    with self.assertRaisesRegex(ValueError, 'did not advertise'):
                        voice_output.catalogue(**query)
                else:
                    self.assertEqual(voice_output.catalogue(**query), ['en', 'it'])
                get.assert_called_once_with('http://127.0.0.1:8092/v1/models')
        for model, choice in [('qwen3-tts', 'if_sara'), ('qwen3-tts', ''), ('kokoro', 'it')]:
            with self.assertRaises(ValueError):
                config(voice_output_model=model, voice_output_voice=choice)
        for lang in ('it', 'en'):
            with patch.object(voice_input, '_get', return_value=(endpoint, None)), \
                    patch.object(voice_output.http.client, 'HTTPConnection') as connection:
                response = connection.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = b'RIFF0000WAVE'
                voice_output.preview({'port': '8092', 'model': 'qwen3-tts', 'voice': lang})
                payload = json.loads(connection.return_value.request.call_args.args[2])
                self.assertEqual(payload['lang'], lang)
                self.assertTrue(payload['input'].startswith('Ciao' if lang == 'it' else 'Hello'))
                self.assertNotIn('voice', payload)
                self.assertNotIn('raw_prompt', payload)

    def test_local_preview_uses_fixed_pronunciation_only_for_italian_kokoro(self):
        for model, voice, italian in [('kokoro', 'if_sara', True), ('kokoro', 'im_nicola', True),
                                      ('kokoro', 'af_heart', False), ('other', 'if_sara', False)]:
            with self.subTest(model=model, voice=voice), \
                    patch.object(voice_output, 'discover', return_value={'models': [voice]}), \
                    patch.object(voice_output.http.client, 'HTTPConnection') as connection:
                response = connection.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = b'RIFF0000WAVE'
                voice_output.preview({'port': '8092', 'model': model, 'voice': voice})
                method, path, body, _ = connection.return_value.request.call_args.args
                self.assertEqual((method, path), ('POST', '/v1/audio/speech'))
                payload = json.loads(body)
                self.assertEqual(payload['voice'], voice)
                if italian:
                    self.assertIs(payload['raw_prompt'], True)
                    self.assertIn('ʧˈao', payload['input'])
                else:
                    self.assertNotIn('raw_prompt', payload)
                    self.assertTrue(payload['input'].startswith('Hello'))

    def test_hosted_metadata_never_follows_a_user_url(self):
        row = {'id':'fixture/test', 'endpoints':[{'output_modalities':[{'type':'speech', 'supported_parameters':{
            'voice':{'values':['one']}, 'response_format':{'values':['mp3','pcm']}}}]}]}
        with patch.object(voice_input,'_get',side_effect=[({'data':[row]},''),(row,'')]) as get:
            self.assertEqual(voice_output.catalogue('openrouter'), ['fixture/test'])
            self.assertEqual(voice_output.catalogue('openrouter',model='fixture/test'), ['one'])
            for model in ('https://example.test', '../other', 'tenant/../x'):
                with self.assertRaises(ValueError):
                    voice_output.catalogue('openrouter',model=model)
            self.assertEqual(get.call_count,2)
        with self.assertRaises(ValueError):
            voice_output.preview({'port':'8092','model':'example','voice':'id','input':'untrusted'})

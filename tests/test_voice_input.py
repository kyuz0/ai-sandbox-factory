"""Dictation reuses the existing inference and network boundaries."""
from pathlib import Path
import tempfile
import unittest

from ai_sandbox_factory import inference, sandbox, settings_controls, settings_plan, voice_input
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
            'frostpi.voiceInput.endpoint': 'http://127.0.0.1:19431/r/local-8081/v1',
            'frostpi.voiceInput.model': 'synthetic-asr', 'frostpi.voiceInput.language': ''})
        self.assertNotIn('local_model_ports', config)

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

    def test_disabling_removes_the_route_and_clears_generated_frostpi_settings(self):
        config = self.config(options=options({'voice_input': False}))
        self.assertNotIn('local-8081', inference.routes(config))
        self.assertTrue(all(value == '' for value in voice_input.editor_settings(config).values()))
        self.assertNotIn('local-8081', inference.routes(self.config(primary_agent='codex')))

    def test_invalid_choices_name_the_failed_constraint(self):
        for value in ('0', '65536', 'not-a-port'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'server port from 1 to 65535'):
                options({'voice_input': True, 'voice_input_port': value, 'voice_input_model': 'model'})
        with self.assertRaisesRegex(ValueError, 'speech-to-text model ID'):
            options({'voice_input': True, 'voice_input_port': '8081'})
        config = self.config(network='unrestricted')
        with self.assertRaisesRegex(ValueError, 'restricted networking'):
            sandbox.configure_local_gateway(config, None, [('local-model.internal', 8081)])

    def test_both_user_interfaces_expose_the_same_voice_choices(self):
        fields = settings_controls.groups(self.config())['voice-input'][1]
        self.assertEqual({field.key for field in fields}, set(voice_input.DEFAULTS))
        self.assertNotIn('voice-input', settings_controls.groups(self.config(primary_agent='claude')))


if __name__ == '__main__':
    unittest.main()

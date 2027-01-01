"""OpenCode keeps provider secrets and settings approvals outside the editor."""
import asyncio
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from ai_sandbox_factory import browser_editor, editor_controls, editor_settings


class OpenCode(unittest.IsolatedAsyncioTestCase):
    def test_selected_model_routing_and_mcp_enrollment(self):
        launcher = runpy.run_path(str(Path(browser_editor.__file__).parent / 'containers/opencode/launch.py'))
        configure = launcher['configuration']
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        configure.__globals__['CONFIG'] = root
        url = 'http://127.0.0.1:19431/r/example/v1'
        other = 'https://other.example.test'
        model = {'id': 'second', 'name': '{env:USER} {file:example}', 'contextWindow': 16384, 'maxTokens': 2048}
        row = {'baseUrl': url, 'apiKey': 'private-example-key', 'models': [{'id': 'first'}, model]}
        providers = {'test': row, 'other': {**row, 'baseUrl': other}}
        settings = {'defaultProvider': 'test', 'defaultModel': 'second', 'skills': ['/opt/extra-skills/guide']}
        empty = configure({}, settings, providers)
        self.assertNotIn('websearch', empty)
        sx = configure({'searxng_url': 'https://search.example.org'}, settings, providers)
        self.assertEqual(sx['websearch'], {'provider': 'searxng'})
        self.assertIn({'package': '/opt/opencode/searxng', 'options': {'endpoint': 'https://search.example.org'}},
                      sx['plugins'])
        self.assertNotIn('model', empty)
        self.assertIn('factory', empty['mcp']['servers'])
        (root / 'settings-request.json').write_text('{}')
        for protocol, package in [('chat_completions', 'openai-compatible'),
                                  ('anthropic_messages', 'anthropic'), ('responses', 'openai')]:
            config = configure({'endpoints': {url: protocol, other: protocol}}, settings, providers)
            self.assertEqual(config['model'], 'factory-test/second')
            self.assertEqual(list(config['providers']), ['factory-test'])
            item = config['providers']['factory-test']
            self.assertEqual(item['package'], '@ai-sdk/' + package)
            base = url + '/v1' if protocol == 'anthropic_messages' else url
            self.assertEqual(item['settings'], {'baseURL': base, 'apiKey': 'not-needed'})
            self.assertEqual(item['models']['second']['limit'], {'context': 16384, 'output': 2048})
            self.assertEqual(config['skills'], settings['skills'])
            self.assertEqual(config['mcp']['servers']['factory']['command'], ['node', '/opt/opencode/worker-tools.mjs'])
            self.assertEqual({rule['action'] for rule in config['permissions'] if rule['effect'] == 'ask'},
                             {'shell', 'external_directory'})
            self.assertEqual(set(config['agents']), {'build', 'general'})
            for agent in config['agents'].values():
                self.assertEqual(agent['permissions'], [{'action': 'edit', 'resource': '*', 'effect': 'ask'}])
            encoded = launcher['encode'](config)
            for value in ('private-example-key', other, '{env:', '{file:'):
                self.assertNotIn(value, encoded)
            self.assertEqual(json.loads(encoded), config)

    def test_client_and_private_pairing(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = {'primary_agent': 'opencode'}
        self.assertEqual(editor_settings.default_for_agent('opencode', 'podman'), 'browser')
        fields = editor_controls.describe(config, state)['fields']
        self.assertEqual([field['key'] for field in fields], ['mode'])
        self.assertEqual(fields[0]['choices'], [('OpenCode Web', 'browser'), ('OpenCode CLI', 'pi')])
        editor = {'url': 'http://127.0.0.1:12345', 'token': 'fixture', 'opencode': True}
        code = b'z' * 22
        with patch.object(browser_editor, 'control_request', return_value=code + b'\n') as control:
            self.assertEqual(browser_editor.opencode_launch(state, editor), editor['url'] + '/#pair=' + code.decode())
            control.assert_called_once_with(state, 'pair', editor['token'])
            for bad in (b'ready\n', b'', code + b'\nother', code + b'?'):
                control.return_value = bad
                with self.assertRaises(ValueError):
                    browser_editor.opencode_launch(state, editor)
            control.side_effect = TimeoutError()
            with self.assertRaisesRegex(ValueError, 'could not pair'):
                browser_editor.opencode_launch(state, editor)
            control.reset_mock()
            with self.assertRaises(ValueError):
                browser_editor.opencode_launch(state, {**editor, 'opencode': False})
            control.assert_not_called()

    async def test_late_pairing_reply_does_not_authorize_next_tab(self):
        editor = Mock(stdout=asyncio.StreamReader())
        editor.stdin.drain = AsyncMock()
        with patch.object(browser_editor.secrets, 'token_hex', side_effect=['old', 'new', 'failed']):
            slow = asyncio.create_task(browser_editor.pair_opencode(editor))
            await asyncio.sleep(0)
            editor.stdin.write.assert_called_once_with(b'old\n')
            slow.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await slow
            editor.stdout.feed_data(b'old ' + b'a' * 22 + b'\nnew ' + b'b' * 22 + b'\nfailed error\n')
            editor.stdout.feed_eof()
            self.assertEqual(await browser_editor.pair_opencode(editor), b'b' * 22 + b'\n')
            self.assertIsNone(await browser_editor.pair_opencode(editor))

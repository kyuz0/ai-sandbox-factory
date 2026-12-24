"""Hermes uses Factory routing, one-use Webapp launches and scoped host messaging."""
from pathlib import Path
import runpy
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from ai_sandbox_factory import browser_editor, editor_controls, hermes_chat as chat


class HermesClient(unittest.TestCase):
    def test_model_uses_selected_route_and_rejects_unregistered_destinations(self):
        model = runpy.run_path(str(Path(browser_editor.__file__).parent / 'containers/hermes/launch.py'))['model']
        url = 'http://127.0.0.1:19431/r/test/v1'
        row = {'baseUrl': url, 'models': [{'id': 'first'}, {'id': 'second'}]}
        settings = {'defaultProvider': 'test', 'defaultModel': 'second'}
        for api in ('chat_completions', 'anthropic_messages'):
            runtime = {'endpoints': {url: api}}
            result = model(runtime, settings, {'test': row})
            self.assertEqual((result['base_url'], result['api_mode'], result['default']), (url, api, 'second'))
            self.assertEqual(result['api_key'], 'not-needed')
            for change in ({'baseUrl': 'https://unrelated.example'}, {'models': [{'id': 'first'}]}):
                with self.assertRaises(SystemExit):
                    model(runtime, settings, {'test': {**row, **change}})

    def test_voice_effort_respects_selected_local_model(self):
        voice_chat = runpy.run_path(str(Path(browser_editor.__file__).parent / 'containers/hermes/launch.py'))['voice_chat']
        for route in ['local-8000', 'openrouter']:
            url = f'http://127.0.0.1:19431/r/{route}/v1'
            model = {'id': 'demo', 'reasoning': True,
                     'thinkingLevelMap': {'off': None, 'minimal': None, 'low': 'low', 'high': 'high', 'max': 'max'}}
            providers = {'test': {'baseUrl': url, 'models': [model]}}
            selected = {'default': 'demo', 'base_url': url}
            expected = {'voice_chat': {'reasoning_effort': 'low'}} if route == 'local-8000' else {}
            self.assertEqual(voice_chat(selected, providers), expected)
            self.assertEqual(voice_chat({**selected, 'default': 'other'}, providers), {})
            own = {'auxiliary': {'voice_chat': {'model': 'different'}}}
            self.assertEqual(voice_chat(selected, providers, own), {})
            for effort, result in [('high', {}), ('none', expected)]:
                own = {'auxiliary': {'voice_chat': {'reasoning_effort': effort}}}
                self.assertEqual(voice_chat(selected, providers, own), result)
            for levels in ({}, {'off': 'none', 'low': 'low'}, {'low': 'low'}):
                model['thinkingLevelMap'] = levels
                self.assertEqual(voice_chat(selected, providers), {})

    def test_editor_choices_match_supported_connection(self):
        with tempfile.TemporaryDirectory() as root:
            config, state = {'primary_agent': 'hermes'}, Path(root)
            fields = editor_controls.describe(config, state)['fields']
            self.assertEqual([f['key'] for f in fields], ['mode'])
            self.assertIn(('Hermes Webapp', 'browser'), fields[0]['choices'])
            editor_controls.prepare(config, state, {'mode': 'pi'})
            with self.assertRaises(ValueError):
                editor_controls.prepare(config, state, {'address': '0.0.0.0'})

    def test_launch_only_accepts_ticket_fragment_for_current_container(self):
        editor = {'container': 'b' * 64, 'url': 'http://127.1.2.3:4567', 'hermes': True}
        fragment = 'ticket=' + 'a' * 43
        with patch.object(subprocess, 'run') as invoke:
            invoke.return_value = subprocess.CompletedProcess([], 0, (fragment + '\n').encode())
            self.assertEqual(browser_editor.hermes_launch(editor), editor['url'] + '/webapp/launch#' + fragment)
            self.assertIn(editor['container'], invoke.call_args.args[0])
            self.assertIs(invoke.call_args.kwargs['stdin'], subprocess.DEVNULL)
            for data in (b'', b'https://example.test/#ticket=test', (fragment + '&next=other').encode()):
                invoke.return_value = subprocess.CompletedProcess([], 0, data)
                with self.assertRaises(ValueError):
                    browser_editor.hermes_launch(editor)
            invoke.reset_mock()
            with self.assertRaises(ValueError):
                browser_editor.hermes_launch({**editor, 'hermes': False})
            invoke.assert_not_called()


class ChatDelivery(unittest.IsolatedAsyncioTestCase):
    async def test_delivery_scope_and_reconnect(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        agent, send = Mock(reply=AsyncMock(return_value='hi')), AsyncMock()
        def reconnect():
            return chat.Bridge(agent, db, 'telegram:123', '42', '42')
        row = {'from': {'id': 42, 'is_bot': False}, 'chat': {'id': 42, 'type': 'private'}, 'text': 'hello'}
        def message(**changes):
            return chat.telegram({'update_id': 7, 'message': {**row, **changes}})
        for change in ({'from': {'id': 13, 'is_bot': False}}, {'chat': {'id': 55, 'type': 'private'}},
                       {'from': {'id': 42, 'is_bot': True}}, {'forward_origin': {}}, {'text': '/reset'}):
            await reconnect().deliver(message(**change), send)
        agent.reply.assert_not_awaited()
        await reconnect().deliver(message(), send)
        await reconnect().deliver(message(), send)
        agent.reply.assert_awaited_once_with(message())
        send.assert_awaited_once_with(message(), 'hi')
        self.assertEqual(db.execute('SELECT status FROM delivery').fetchall(), [('sent',)])

    async def test_interrupted_delivery_is_never_replayed(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        agent, send = Mock(reply=AsyncMock(return_value='ok')), AsyncMock(side_effect=ConnectionError)
        message = chat.Message('event', 'user', 'channel', 'thread', 'hello')
        bridge = chat.Bridge(agent, db, 'slack:bot', 'user', 'channel')
        with self.assertRaises(ConnectionError):
            await bridge.deliver(message, send)
        await bridge.deliver(message, send)
        self.assertEqual(agent.reply.await_count, 1)
        self.assertEqual(db.execute('SELECT status FROM delivery').fetchall(), [('pending',)])

    def test_slack_and_discord_mentions_remain_scoped(self):
        event = dict(type='app_mention', text='<@bot> question', user='user', channel='room', ts='2', thread_ts='1')
        envelope = dict(event=event, event_id='ev', team_id='T')
        self.assertEqual(chat.slack(envelope, 'T', 'bot'), chat.Message('ev', 'user', 'room', '1', 'question'))
        for changes in (dict(team_id='other'), dict(is_ext_shared_channel=True), dict(event=dict(event, bot_id='bot'))):
            self.assertIsNone(chat.slack({**envelope, **changes}, 'T', 'bot'))
        data = dict(guild_id='G', type=0, id='ev', author={'id': 'user'}, channel_id='room', content='<@!bot> hello')
        self.assertEqual(chat.discord(data, 'G', 'bot'), chat.Message('ev', 'user', 'room', 'ev', 'hello'))
        for changes in (dict(guild_id='other'), dict(author={'bot': True}), dict(webhook_id='id')):
            self.assertIsNone(chat.discord({**data, **changes}, 'G', 'bot'))
        for service, host in [('slack', 'wss-primary.slack.com'), ('discord', 'gateway.discord.gg')]:
            url = 'wss://' + host
            self.assertEqual(chat.socket_url(url, service), url)
            for invalid in (url + '.example', 'ws://' + host, url + ':444', 'wss://user@' + host):
                with self.assertRaises(ValueError):
                    chat.socket_url(invalid, service)

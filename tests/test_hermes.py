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
    def test_nous_models_hidden_by_default_with_native_picker_override(self):
        catalog = runpy.run_path(str(Path(browser_editor.__file__).parent / 'containers/hermes/launch.py'))['model_catalog']
        for saved in ({}, {'model_catalog': {'enabled': False}}, {'model_catalog': None}):
            self.assertEqual(catalog(saved), {'enabled': False, 'excluded_providers': ['nous']})
        for exclusions in ([], ['another'], ['nous', 'another']):
            saved = {'model_catalog': {'excluded_providers': list(exclusions)}}
            self.assertEqual(catalog(saved), {'enabled': False})
            self.assertEqual(saved['model_catalog']['excluded_providers'], exclusions)

    def test_container_defaults_preserve_native_preferences(self):
        settings = runpy.run_path(str(Path(browser_editor.__file__).parent / 'containers/hermes/launch.py'))['container_settings']
        cwd = '/workspace/project'
        native = {'terminal': {'cwd': cwd}}
        self.assertEqual(settings(cwd, {}, podman=False), native)
        legacy = {'terminal': {'backend': 'factory'}, 'browser': {'chromium_args': []}}
        self.assertEqual(settings(cwd, legacy, podman=True), {
            'terminal': {'cwd': cwd, 'backend': 'local'},
            'browser': {'chromium_args': ['--no-sandbox', '--disable-dev-shm-usage']},
        })
        self.assertEqual(legacy['terminal']['backend'], 'factory')
        for browser in ({'chromium_args': ['--lang=it']}, {'executable_path': '/other/browser'}):
            custom = {'terminal': {'backend': 'ssh'}, 'browser': browser}
            self.assertEqual(settings(cwd, custom, podman=True), native)

    def test_native_web_preferences_and_managed_routes(self):
        from ai_sandbox_factory import web_access
        web = runpy.run_path(str(Path(browser_editor.__file__).parent / 'containers/hermes/launch.py'))['web_settings']
        native = {'web': {'backend': 'tavily'}, 'agent': {'disabled_toolsets': ['other']}}
        self.assertEqual(web(web_access.settings(), native)['agent']['disabled_toolsets'], ['other', 'web'])
        search = web_access.settings({'enabled': True})
        self.assertNotIn('search_backend', web(search, native)['web'])
        search['providers']['searxng'] = web_access.provider_settings('searxng', {})
        self.assertNotIn('search_backend', web(search, native)['web'])
        search['providers']['searxng']['endpoint'] = 'https://search.example.org'
        self.assertEqual(web(search, native)['web']['search_backend'], 'factory')
        search['providers'] = {name: {'has_key': True} for name in ('tavily', 'exa')}
        config = {'primary_agent': 'hermes', 'options': {'web_access': search, 'hermes_read_pages': True}}
        for mode, names in [('auto', ('exa', 'tavily')), ('exa', ('exa',)), ('tavily', ('tavily',))]:
            search['mode'] = mode
            managed = web(search, native)['web']
            self.assertEqual((managed['search_backend'], managed['extract_backend']), ('factory', 'factory'))
            self.assertFalse(managed['keyless_rescue'])
            for pages in (True, False):
                config['options']['hermes_read_pages'] = pages
                routes = web_access.hermes_routes(config)
                self.assertEqual(set(routes), {'search-' + n for n in names})
                for n in names:
                    paths = ['/search'] + (['/contents' if n == 'exa' else '/extract'] if pages else [])
                    self.assertEqual(routes['search-' + n]['operations'], [{'method': 'POST', 'path': p} for p in paths])
        search['providers']['tavily']['has_key'] = False
        self.assertFalse(web_access.hermes_routes(config))
        self.assertEqual(web(search, native)['web']['search_backend'], 'factory')
        search['enabled'] = False
        self.assertFalse(web_access.hermes_routes(config))

    def test_brave_is_an_optional_search_only_route_in_hermes(self):
        from ai_sandbox_factory import web_access
        search = web_access.hermes_settings({'enabled': True, 'providers': {
            'brave': {'has_key': True}, 'exa': {'has_key': True}, 'openai': {'has_key': True}}})
        selected = {'web_access': search, 'hermes_read_pages': True}
        config = {'primary_agent': 'hermes', 'options': selected}
        self.assertEqual(set(search['providers']), {'brave', 'exa'})
        self.assertEqual(set(web_access.hermes_routes(config)), {'search-exa', 'search-brave'})
        self.assertTrue(web_access.hermes_page_reading(selected))
        search['mode'] = 'brave'
        self.assertFalse(web_access.hermes_page_reading(selected))
        self.assertEqual(web_access.destinations(search), [('api.search.brave.com', 443)])
        self.assertEqual(web_access.hermes_routes(config), {'search-brave': {
            'origin': 'https://api.search.brave.com',
            'auth': {'type': 'header', 'header': 'x-subscription-token'},
            'operations': [{'method': 'POST', 'path': '/res/v1/web/search'}],
        }})
        search['mode'] = 'exa'
        self.assertEqual(set(web_access.hermes_routes(config)), {'search-exa'})
        search['mode'] = 'brave'
        search['providers']['brave']['has_key'] = False
        self.assertEqual(web_access.hermes_routes(config), {})
        self.assertEqual(web_access.destinations(search), [])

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

    def test_local_ports_keep_models_and_capabilities_on_registered_routes(self):
        launcher = runpy.run_path(str(Path(browser_editor.__file__).parent / 'containers/hermes/launch.py'))
        local = launcher['local_providers']
        first = 'http://127.0.0.1:19431/r/local-8000/v1'
        other = first.replace('8000', '8123')
        hosted = first.replace('local-8000', 'other')
        runtime = {'endpoints': {url: 'chat_completions' for url in (first, other, hosted)}}
        selected = {'default': 'chat', 'base_url': first}
        providers = {
            'a': {'baseUrl': first, 'models': [
                {'id': 'camera', 'input': ['text', 'image'], 'contextWindow': 12000},
                {'id': 'chat', 'input': ['text']}]},
            'b': {'baseUrl': other, 'models': [{'id': 'camera', 'reasoning': True, 'contextWindow': 32000}]},
            'c': {'baseUrl': hosted, 'models': [{'id': 'hosted', 'input': ['text', 'image']}]},
            'd': {'baseUrl': first.replace('8000', '9999'), 'models': [{'id': 'stale'}]},
        }
        rows = local(runtime, selected, providers, {})
        default = launcher['local_default']
        self.assertEqual(default(selected, rows, {})['provider'], 'local-8000')
        manual = {'providers': {'mine': {'api': first + '/', 'models': {'chat': {}}}}}
        self.assertEqual(default(selected, {}, manual)['provider'], 'mine')
        self.assertEqual(default(selected, {}, {}), selected)
        self.assertEqual(list(rows), ['local-8000', 'local-8123'])
        self.assertEqual(rows['local-8000']['api'], first)
        self.assertEqual(rows['local-8000']['default_model'], 'chat')
        self.assertEqual(rows['local-8000']['models'], {
            'camera': {'supports_vision': True, 'context_length': 12000}, 'chat': {}})
        self.assertEqual(rows['local-8123']['api'], other)
        self.assertEqual(rows['local-8123']['models'], {
            'camera': {'supports_reasoning': True, 'context_length': 32000}})
        self.assertEqual(rows['local-8123']['name'], 'Local 8123')
        self.assertEqual(local({'endpoints': {hosted: 'chat_completions'}}, selected, providers, {}), {})
        self.assertEqual(local(runtime, {'base_url': hosted, 'default': 'hosted'}, providers, {})['local-8000']
                         ['default_model'], 'camera')

    def test_local_picker_respects_manual_routes_and_legacy_metadata(self):
        local = runpy.run_path(str(Path(browser_editor.__file__).parent / 'containers/hermes/launch.py'))['local_providers']
        url = 'http://127.0.0.1:19431/r/local-8000/v1'
        other = url.replace('8000', '8123')
        runtime = {'endpoints': {url: 'chat_completions', other: 'chat_completions'}}
        selected = {'default': 'a', 'base_url': url}
        providers = {'one': {'baseUrl': url, 'models': [{'id': 'a'}]},
                     'two': {'baseUrl': other, 'models': [{'id': 'b'}]}}
        saved = {'providers': {'private': {'api': other + '/'},
                               'custom': {'models': {'a': {}, 'b': {}}}}}
        rows = local(runtime, selected, providers, saved)
        self.assertEqual(rows.keys(), {'local-8000', 'custom'})
        self.assertEqual(rows['custom'], {'enabled': False})
        self.assertNotIn('enabled', saved['providers']['custom'])
        saved['providers']['custom']['api'] = 'https://other.invalid'
        self.assertEqual(local(runtime, selected, providers, saved).keys(), {'local-8000'})
        taken = {'providers': {'local-8000': {'api': 'https://other.invalid'}},
                 'custom_providers': [{'name': 'existing', 'base_url': other}]}
        rows = local(runtime, selected, providers, taken)
        self.assertEqual(len(rows), 1)
        self.assertNotIn('local-8000', rows)
        self.assertEqual(next(iter(rows.values()))['api'], url)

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

    def test_mobile_review_and_copy(self):
        from ai_sandbox_factory import editor_settings
        config = {'primary_agent': 'hermes', 'engine': 'podman'}
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            values = {'hermes_mobile': True, 'hermes_mobile_port': '9121', 'mode': 'pi'}
            plan = editor_controls.prepare(config, state, values)
            target = editor_controls.candidate(state, plan['editor'])
            self.assertEqual(target, {**editor_settings.DEFAULTS, **values})
            editor_settings.save(state, target, record_edit=False)
            self.assertFalse(editor_settings.copy_choice(target)['hermes_mobile'])
            self.assertIsNone(editor_controls.prepare(config, state, values)['editor'])
            for bad in (False, 1, '0', '-1', '1023', '65536', '1e4', '9120/'):
                with self.assertRaises(ValueError):
                    editor_settings.validate({**target, 'hermes_mobile_port': bad})
            for other in ({'engine': 'docker'}, {'primary_agent': 'pi'}, {'primary_agent': 'opencode'}):
                with self.assertRaises(ValueError):
                    editor_controls.prepare({**config, **other}, state, values)

    def test_mobile_accepts_only_registered_https_origin(self):
        relay = browser_editor.HermesMobileRelay('b' * 64, 50001, 'host.example.test')
        head = (b'GET /api/sessions HTTP/1.1\r\nHost: host.example.test\r\nOrigin: https://host.example.test\r\n'
                b'X-Forwarded-Host: forged.test\r\nX-Forwarded-Proto: http\r\nX-Forwarded-For: 127.0.0.1\r\n'
                b'Tailscale-User-Login: private\r\nAuthorization: Bearer synthetic\r\n\r\n')
        self.assertEqual(relay.validate(head)['host'], 'host.example.test')
        clean = relay.request_head(head)
        self.assertIn(b'X-Forwarded-Proto: https\r\n', clean)
        self.assertIn(b'Authorization: Bearer synthetic', clean)
        for missing in (b'private', b'forged', b'127.0.0.1'):
            self.assertNotIn(missing, clean)
        for bad in (head.replace(b'Host: host', b'Host: other'), head.replace(b'https:', b'http:'),
                    head.replace(b'Origin:', b'Host:'), head.replace(b'Origin:', b'Forwarded:'),
                    head.replace(b'Origin:', b'Transfer-Encoding:')):
            with self.assertRaises(ValueError):
                relay.validate(bad)
        callback = (b'GET /auth/callback?code=example HTTP/1.1\r\nHost: host.example.test\r\n'
                    b'Sec-Fetch-Site: cross-site\r\nSec-Fetch-Mode: navigate\r\nSec-Fetch-Dest: document\r\n\r\n')
        relay.validate(callback)
        with self.assertRaises(ValueError):
            relay.validate(callback.replace(b'/auth/callback', b'/api/sessions'))
        for invalid in ('http://example.test', '127.0.0.1', 'host.test/path', 'host.test@other.test', 'host.test:99999'):
            with self.assertRaises(ValueError):
                browser_editor.HermesMobileRelay('b' * 64, 50001, invalid)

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

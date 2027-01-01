"""Exercise native Hermes with controlled provider responses in a disposable sandbox."""
import importlib
import json
from pathlib import Path
import tempfile

from gateway.session_policy import _resolve_toolsets
from hermes_cli.config import load_config
from hermes_cli.inventory import build_model_options_payload, load_picker_context
from hermes_cli.tools_config import _get_platform_tools
import model_tools
from agent.web_search_registry import get_active_search_provider
from tools.connectors.gateway.config import connectors_available


assert load_config()['tools']['connectors']['enabled'] is False
assert not connectors_available(entitlement_check=lambda: True)
assert load_config()['terminal']['backend'] == 'local'
assert not Path('/opt/pi-security/hermes-terminal.mjs').exists()
picker = load_picker_context()
assert 'nous' in picker.excluded_providers
rows = build_model_options_payload(picker, include_unconfigured=True)['providers']
assert not any(row['slug'] == 'nous' for row in rows)
assert any(row['slug'] == picker.current_provider and picker.current_model in row['models'] for row in rows)
for platform in ('cli', 'webapp'):
    enabled = _get_platform_tools(load_config(), 'cli') if platform == 'cli' else _resolve_toolsets({}, load_config(), platform, False)
    tools = model_tools._select_tool_names(enabled, None, True)
    required = {'memory', 'session_search', 'skill_view', 'skills_list', 'terminal', 'read_file',
                'write_file', 'browser_exec', 'web_search', 'web_extract', 'sandbox_request'}
    assert required <= tools, (platform, required - tools)
    print(platform, 'native Hermes tools available')

backend = get_active_search_provider()
assert backend.name == 'factory'
adapter = importlib.import_module(backend.__class__.__module__)
plugin = importlib.import_module(adapter.__package__)
calls = []
a, b = 'https://example.test/a', 'https://example.test/b'


def respond(provider, operation, body):
    calls.append((provider, operation, body))
    if provider == 'brave':
        assert operation == 'res/v1/web/search'
        if body['q'] == 'both empty':
            return []
        return [{'url': b, 'title': 'Brave', 'description': 'Search result'}]
    if operation == 'search':
        if provider == 'exa' and body['query'] == 'error':
            raise adapter.httpx.ConnectError('offline')
        if provider == 'exa' and body['query'] in ('empty', 'both empty'):
            return []
        return [{'url': a, 'title': provider, 'content': 'matched'}]
    if operation == 'contents':
        return [{'id': a, 'text': 'one'}]
    return [{'url': b, 'raw_content': 'two'}]


with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    adapter.RUNTIME = plugin.RUNTIME = root
    adapter.request = respond
    adapter.exa_search_keyless = lambda *args: (_ for _ in ()).throw(AssertionError('unexpected keyless request'))
    pages = root / 'hermes.json'
    pages.write_text(json.dumps({'read_pages': True}))
    settings = root / 'web-providers.json'
    policy = {'enabled': True, 'providers': {p: {'has_key': True} for p in ('tavily', 'exa')}}
    for mode, query, expected in [('auto', 'success', ['exa']), ('auto', 'error', ['exa', 'tavily']),
                                  ('auto', 'empty', ['exa', 'tavily']), ('exa', 'error', ['exa']),
                                  ('tavily', 'success', ['tavily'])]:
        policy['mode'] = mode
        settings.write_text(json.dumps(policy))
        calls.clear()
        result = backend.search(query)
        assert [p for p, _, _ in calls] == expected, calls
        assert result['success'] == (mode != 'exa')
    from unittest.mock import patch
    import httpx
    policy['providers']['searxng'] = {'endpoint': 'https://sx.example.org', 'has_key': False}
    for mode, status, data, expected in [
            ('auto', 200, {'results': [{'title': 'A', 'url': a}]}, 'searxng'),
            ('searxng,exa', 200, {'results': []}, 'searxng'),
            ('searxng,exa', 200, {'results': [], 'unresponsive_engines': ['one']}, 'exa'),
            ('searxng,exa', 200, {}, 'exa'), ('searxng,exa', 503, {}, 'exa'),
            ('searxng,exa', 302, {}, None), ('searxng,exa', 402, {}, 'exa'),
            ('searxng,exa', 429, {}, 'exa'), ('searxng,exa', 403, {}, None),
            ('searxng', 503, {}, None)]:
        policy['mode'] = mode
        settings.write_text(json.dumps(policy))
        calls.clear()
        response = httpx.Response(status, json=data, request=httpx.Request('GET', 'https://sx.example.org/search'))
        with patch.object(adapter.httpx, 'get', return_value=response) as get:
            result = backend.search('success')
            assert get.call_count == 1
            assert get.call_args.kwargs['params'] == {'q': 'success', 'format': 'json'}
        assert result.get('provider') == expected and result['success'] == bool(expected), result
        assert [p for p, _, _ in calls] == (['exa'] if expected == 'exa' else [])
    assert not backend.supports_extract()
    del policy['providers']['searxng']
    policy['providers']['brave'] = {'has_key': True}
    for mode, query, expected in [('auto', 'error', ['exa', 'brave']), ('auto', 'empty', ['exa', 'brave']),
                                  ('auto', 'success', ['exa']), ('auto', 'both empty', ['exa', 'brave', 'tavily']),
                                  ('brave', 'success', ['brave']), ('brave', 'both empty', ['brave']),
                                  ('exa', 'error', ['exa']), ('tavily', 'success', ['tavily'])]:
        policy['mode'] = mode
        settings.write_text(json.dumps(policy))
        calls.clear()
        result = backend.search(query, limit=3)
        assert [p for p, _, _ in calls] == expected, calls
        assert result['success'] == ((mode, query) not in [('brave', 'both empty'), ('exa', 'error')])
        if expected[-1] == 'brave' and result['success']:
            assert calls[-1][2] == {'q': query, 'count': 3, 'text_decorations': False}
            assert result['data']['web'] == [{'url': b, 'title': 'Brave', 'description': 'Search result', 'position': 1}]
    policy['mode'] = 'brave'
    settings.write_text(json.dumps(policy))
    calls.clear()
    assert not backend.supports_extract() and plugin.check_web('web_extract')['action'] == 'block'
    assert backend.extract([a])[0]['error'] and not calls
    policy['providers']['brave']['has_key'] = False
    settings.write_text(json.dumps(policy))
    assert plugin.check_web('web_search')['action'] == 'block' and not backend.search('unkeyed')['success'] and not calls
    policy['providers']['brave']['has_key'] = True
    policy['mode'] = 'auto'
    settings.write_text(json.dumps(policy))
    calls.clear()
    rows = backend.extract([a, b])
    assert [r['content'] for r in rows] == ['one', 'two']
    assert [p for p, _, _ in calls] == ['exa', 'tavily']
    assert calls[-1] == ('tavily', 'extract', {'urls': [b]})
    pages.write_text(json.dumps({'read_pages': False}))
    calls.clear()
    assert plugin.check_web('web_extract')['action'] == 'block'
    assert backend.extract([a])[0]['error'] and not calls
    policy['mode'] = 'tavily'
    policy['providers']['tavily']['has_key'] = False
    settings.write_text(json.dumps(policy))
    assert plugin.check_web('web_search')['action'] == 'block'
    assert not backend.search('unkeyed')['success'] and not calls
    print('Fallback, provider isolation, missing keys and page permissions passed')
    policy['enabled'] = False
    settings.write_text(json.dumps(policy))
    assert plugin.check_web('web_search')['action'] == 'block'
    assert not backend.search('disabled')['success'] and not calls


def search_allowance():
    from concurrent.futures import ThreadPoolExecutor
    from agent.tool_guardrails import ToolCallGuardrailConfig, ToolCallGuardrailController

    config = ToolCallGuardrailConfig.from_mapping(load_config().get('tool_loop_guardrails', {}))
    assert config.loop_caps.max_web_searches == 10
    controllers = {}
    for saved in (0, 6, 10, 12):
        selected = ToolCallGuardrailConfig.from_mapping({'loop_caps': {'max_web_searches': saved}})
        assert selected.loop_caps.max_web_searches == saved
        controllers[saved] = ToolCallGuardrailController(selected)

    def attempt(item):
        saved, number = item
        return controllers[saved].before_call('web_search', {'query': f'synthetic route {number}'})

    with ThreadPoolExecutor(max_workers=12) as pool:
        for turn in range(2):
            decisions = list(pool.map(attempt, [(cap, n) for n in range(12) for cap in (6, 10)]))
            for i, cap in enumerate((6, 10)):
                batch = decisions[i::2]
                assert sum(d.allows_execution for d in batch) == cap
                assert sum(d.action == 'steer' and d.code == 'loop_web_search_cap' for d in batch) == 12 - cap
                assert controllers[cap].halt_decision is None
                controllers[cap].reset_for_turn()
                assert controllers[cap]._turn_web_search_count == 0
    print('Factory Hermes default', config.loop_caps.max_web_searches, 'and independent six/ten limits passed.')


search_allowance()

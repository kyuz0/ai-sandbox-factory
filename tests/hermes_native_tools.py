"""Exercise native Hermes with controlled provider responses in a disposable sandbox."""
import importlib
import json
from pathlib import Path
import tempfile

from gateway.session_policy import _resolve_toolsets
from hermes_cli.config import load_config
from hermes_cli.tools_config import _get_platform_tools
import model_tools
from agent.web_search_registry import get_active_search_provider
from tools.connectors.gateway.config import connectors_available


assert load_config()['tools']['connectors']['enabled'] is False
assert not connectors_available(entitlement_check=lambda: True)
assert load_config()['terminal']['backend'] == 'local'
assert not Path('/opt/pi-security/hermes-terminal.mjs').exists()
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
    if operation == 'search':
        if provider == 'exa' and body['query'] == 'error':
            raise adapter.httpx.ConnectError('offline')
        if provider == 'exa' and body['query'] == 'empty':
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
    policy['mode'] = 'auto'
    settings.write_text(json.dumps(policy))
    calls.clear()
    rows = backend.extract([a, b])
    assert [r['content'] for r in rows] == ['one', 'two']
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
    assert config.loop_caps.max_web_searches == ToolCallGuardrailConfig.from_mapping({}).loop_caps.max_web_searches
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
    print('Native Hermes default', config.loop_caps.max_web_searches, 'and independent six/ten limits passed.')


search_allowance()

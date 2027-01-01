"""Connect Hermes to Factory settings, search and sandbox access requests."""
import json
from pathlib import Path
import subprocess

CLIENT = ['/usr/bin/python3', '-I', '/opt/cli-tools/request_client.py']
RUNTIME = Path('/opt/pi-security/config')


def invoke(argv, text):
    directory = json.loads((RUNTIME / 'hermes.json').read_text())['working_directory']
    reply = subprocess.run(argv, cwd=directory, input=text, capture_output=True, text=True, errors='replace')
    if reply.returncode:
        return json.dumps({'error': reply.stderr.strip()[-600:] or f'Tool exited with {reply.returncode}'})
    return reply.stdout


def request(params, **kwargs):
    return invoke([*CLIENT, 'tool'], json.dumps(params))


def check_web(tool_name, **kwargs):
    if tool_name not in ('web_search', 'web_extract'):
        return
    selected = json.loads((RUNTIME / 'web-providers.json').read_text())
    if not selected['enabled']:
        return {'action': 'block', 'message': 'Enable Web Search in Factory first.'}
    mode = selected['mode']
    if mode in ('brave', 'tavily') and not selected['providers'][mode]['has_key']:
        label = 'Brave Search' if mode == 'brave' else 'Tavily'
        return {'action': 'block', 'message': f'Only {label} is selected. Add its API key in Factory.'}
    from .search import providers
    active = providers(selected)
    if not active:
        return {'action': 'block', 'message': 'Configure a search provider in Factory first.'}
    if tool_name == 'web_extract':
        if not json.loads((RUNTIME / 'hermes.json').read_text())['read_pages']:
            return {'action': 'block', 'message': 'Enable page reading in Factory first.'}
        if not any(name in ('exa', 'exa-free', 'tavily') for name in active):
            return {'action': 'block', 'message': 'Select Exa or Tavily in Factory to read pages.'}


def register(ctx):
    from .context import initial, changes
    from .mobile_images import install
    from .mobile_voice import install as install_voice
    from .search import Search
    from .search_budget import install as install_search_budget
    install_search_budget()
    install()
    install_voice()
    ctx.register_web_search_provider(Search())
    ctx.register_tool(name='sandbox_request', toolset='factory', handler=request, schema={
        'name': 'sandbox_request',
        'description': 'Request Factory settings changes, check status or cancel a pending request.',
        'parameters': json.loads(subprocess.check_output([*CLIENT, 'tool-schema'])),
    })
    ctx.register_hook('pre_tool_call', check_web)
    ctx.register_system_prompt_section('factory', initial)
    ctx.register_hook('pre_llm_call', changes)

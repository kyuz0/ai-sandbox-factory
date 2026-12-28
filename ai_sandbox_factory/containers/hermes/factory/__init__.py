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
    if selected['mode'] == 'tavily' and not selected['providers']['tavily']['has_key']:
        return {'action': 'block', 'message': 'Only Tavily is selected. Add its API key in Factory.'}
    if tool_name == 'web_extract' and not json.loads((RUNTIME / 'hermes.json').read_text())['read_pages']:
        return {'action': 'block', 'message': 'Enable page reading in Factory first.'}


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

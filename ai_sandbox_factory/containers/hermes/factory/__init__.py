"""Hermes tool adapters. Factory owns the request protocol and the shell policy."""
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


def context(conversation_history=None, **kwargs):
    latest = conversation_history[-1] if conversation_history else {}
    parts = latest.get('content') if latest.get('role') == 'user' else None
    guidance = ''
    if isinstance(parts, list) and any(isinstance(p, dict) and p.get('type') == 'image_url' for p in parts):
        guidance = ('\nThe attached image pixels are already in this message. Inspect them directly. '
                    'The file path is just a reference. Answer visual questions without vision_analyze or shell tools.')
    state = json.loads((RUNTIME / 'sandbox-state.json').read_text())
    values = state['values']
    return {'context': (
        'Sandbox update: current Factory settings.\n'
        'You are Hermes in a Factory sandbox. Network: ' + values['Network'] +
        '. Workspace folders: ' + values['Folders'] + '\n' +
        state['securityGuidance'] + guidance)}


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
    from .mobile_images import install
    from .search import Search
    from .terminal import FactoryTerminal
    install()
    ctx.register_web_search_provider(Search())
    ctx.register_terminal_environment_provider(FactoryTerminal())
    ctx.register_tool(name='sandbox_request', toolset='factory', handler=request, schema={
        'name': 'sandbox_request',
        'description': 'Request Factory settings changes, check status or cancel a pending request.',
        'parameters': json.loads(subprocess.check_output([*CLIENT, 'tool-schema'])),
    })
    ctx.register_hook('pre_tool_call', check_web)
    ctx.register_hook('pre_llm_call', context)

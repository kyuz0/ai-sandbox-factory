"""Hermes tool adapters. Factory owns the request protocol and the shell policy."""
import json
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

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


def shell(params, **kwargs):
    command = params.get('command')
    if not isinstance(command, str) or not command.strip():
        return json.dumps({'error': 'Enter a shell command.'})
    return invoke(['node', '/opt/pi-security/hermes-terminal.mjs'], command)


def context(**kwargs):
    state = json.loads((RUNTIME / 'sandbox-state.json').read_text())
    values = state['values']
    return {'context': (
        'Sandbox update: current Factory settings.\n'
        'You are Hermes in a Factory sandbox. Network: ' + values['Network'] +
        '. Workspace folders: ' + values['Folders'] + '\n' +
        state['securityGuidance'])}


def web_mode():
    selected = json.loads((RUNTIME / 'web-providers.json').read_text())
    if not selected['enabled'] or 'exa' not in selected['providers']:
        return 'off'
    return 'pages' if json.loads((RUNTIME / 'hermes.json').read_text())['read_pages'] else 'search'


def web(params, **kwargs):
    from plugins.web.keyless_mcp import exa_search_keyless, exa_extract_keyless, KeylessMCPError
    mode = web_mode()
    try:
        if mode in ('search', 'pages') and params.get('query'):
            return json.dumps(exa_search_keyless(params['query']))
        url = params.get('url', '')
        parsed = urlsplit(url)
        if mode == 'pages' and parsed.scheme in ('https', 'http') and parsed.hostname and not parsed.username:
            pages = exa_extract_keyless([url])
            for page in pages:
                for field, value in page.items():
                    if isinstance(value, str) and len(value) > 60000:
                        page[field] = value[:60000] + '…'
            return json.dumps(pages)
    except (KeylessMCPError, ValueError, OSError) as error:
        return json.dumps({'error': f'Exa request failed: {str(error)[:300]}'})
    return json.dumps({'error': 'Check the web tool settings and the URL.'})


def register(ctx):
    def tool(name, description, handler, field=None):
        schema = (json.loads(subprocess.check_output([*CLIENT, 'tool-schema'])) if not field else
                  {'type': 'object', 'required': [field], 'additionalProperties': False,
                   'properties': {field: {'type': 'string'}}})
        ctx.register_tool(name=name, toolset='factory', handler=handler,
                          schema={'name': name, 'description': description, 'parameters': schema})

    tool('sandbox_request', 'Request Factory settings changes, check status or cancel a pending request.', request)
    tool('workspace_shell', 'Run a shell command in the protected workspace. Read and edit files here.', shell, 'command')
    mode = web_mode()
    if mode != 'off':
        tool('search_web', 'Search the web with Exa.', web, 'query')
    if mode == 'pages':
        tool('read_web_page', 'Send a public page URL to Exa and read the extracted page.', web, 'url')
    ctx.register_hook('pre_llm_call', context)

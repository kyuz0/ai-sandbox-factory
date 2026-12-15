#!/usr/bin/python3 -I
"""Start Hermes with an inference-companion route and a persistent private home."""
import json
import os
from pathlib import Path
import sys
import tempfile


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


def model(runtime, settings, providers):
    name = settings.get('defaultProvider')
    selected = settings.get('defaultModel')
    for provider in ([name] if name else providers):
        row = providers.get(provider, {})
        url = row.get('baseUrl')
        if url not in runtime['endpoints'] or not url.startswith('http://127.0.0.1:19431/r/'):
            continue
        models = [m['id'] for m in row.get('models', []) if m.get('id')]
        identifier = selected if name else next(iter(models), None)
        if identifier and (not models or identifier in models):
            return {'default': identifier, 'provider': 'custom', 'base_url': url,
                    'api_key': 'not-needed', 'api_mode': runtime['endpoints'][url]}
    raise SystemExit('Choose a connected chat model in Factory → Models, then reopen Hermes.')


def main():
    os.umask(0o077)
    runtime = load(Path('/opt/pi-security/config/hermes.json'))
    agent = Path('/home/node/.pi/agent')
    home = Path('/home/node/.hermes')
    home.mkdir(mode=0o700, exist_ok=True)
    # In managed mode Hermes validates these directories instead of creating them.
    for name in ('cron', 'sessions', 'logs', 'memories'):
        (home / name).mkdir(mode=0o700, exist_ok=True)
    # Hermes resolves the STT provider from the raw user preference before
    # reading its managed endpoint. Seed a new home only, never overwrite edits.
    try:
        with (home / 'config.yaml').open('x') as stream:
            json.dump({'stt': {'provider': 'openai'}}, stream)
    except FileExistsError:
        pass
    # Use Hermes' managed overlay so a launch never replaces the user's config.yaml.
    managed = home / '.factory'
    managed.mkdir(mode=0o700, exist_ok=True)
    os.environ['HERMES_MANAGED_DIR'] = str(managed)
    config = {
        'model': model(runtime, load(agent / 'settings.json'), load(agent / 'models.json').get('providers', {})),
        'stt': runtime['speech'],
        'model_catalog': {'enabled': False},
        'plugins': {'enabled': ['factory']},
        'agent': {'disabled_toolsets': ['project', 'catalog']},
        'platform_toolsets': {key: ['factory', 'no_mcp'] for key in ('cli', 'acp', 'web', 'tui', 'api_server')},
        'security': {'allow_lazy_installs': False},
        'auxiliary': {'background_review': {'enabled': False}, 'title_generation': {'enabled': False}},
        'tools': {'tool_search': {'enabled': 'off'}},
    }
    with tempfile.NamedTemporaryFile(mode='w', dir=managed, delete=False) as stream:
        json.dump(config, stream)
    os.replace(stream.name, managed / 'config.yaml')
    os.chdir(runtime['working_directory'])
    os.environ['HERMES_HOME'] = str(home)
    command = '/opt/hermes/.venv/bin/hermes'
    os.execv(command, [command, *(sys.argv[1:] or ['chat', '--cli'])])


if __name__ == '__main__':
    main()

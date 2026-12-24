#!/opt/hermes/.venv/bin/python -I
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


def voice_chat(selected, providers, preferences=None):
    """Use the lowest supported voice effort when the local model cannot turn reasoning off."""
    auxiliary = preferences.get('auxiliary') if isinstance(preferences, dict) else None
    route = auxiliary.get('voice_chat') if isinstance(auxiliary, dict) else None
    if not isinstance(route, dict):
        route = {}
    if any(route.get(key) for key in ('model', 'base_url')) or route.get('provider') not in (None, '', 'auto'):
        return {}
    url = selected['base_url']
    if not url.startswith('http://127.0.0.1:19431/r/local-'):
        return {}
    for provider in providers.values():
        if provider.get('baseUrl') != url:
            continue
        for row in provider.get('models', []):
            if row.get('id') != selected['default'] or not row.get('reasoning'):
                continue
            levels = row.get('thinkingLevelMap') or {}
            if isinstance(levels, dict) and 'off' in levels and levels['off'] is None:
                for effort in ('minimal', 'low', 'medium', 'high', 'xhigh', 'max'):
                    if levels.get(effort) == effort:
                        preferred = route.get('reasoning_effort')
                        if isinstance(preferred, str) and preferred and levels.get(preferred) == preferred:
                            return {}
                        return {'voice_chat': {'reasoning_effort': effort}}
    return {}


def main():
    os.umask(0o077)
    runtime = load(Path('/opt/pi-security/config/hermes.json'))
    agent = Path('/home/node/.pi/agent')
    home = Path('/home/node/.hermes')
    home.mkdir(mode=0o700, exist_ok=True)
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
    import yaml
    try:
        preferences = yaml.safe_load((home / 'config.yaml').read_text())
    except yaml.YAMLError:
        preferences = {}  # Leave config diagnostics to Hermes.
    providers = load(agent / 'models.json').get('providers', {})
    selected = model(runtime, load(agent / 'settings.json'), providers)
    config = {
        'model': selected,
        'stt': runtime['speech'],
        'model_catalog': {'enabled': False},
        'plugins': {'enabled': ['factory']},
        'agent': {'disabled_toolsets': ['project', 'catalog']},
        'platform_toolsets': {key: ['factory', 'no_mcp'] for key in ('cli', 'acp', 'web', 'tui', 'api_server')},
        'security': {'allow_lazy_installs': False},
        'auxiliary': {'background_review': {'enabled': False}, 'title_generation': {'enabled': False},
                      **voice_chat(selected, providers, preferences)},
        'tools': {'tool_search': {'enabled': 'off'}},
    }
    # A private browser launch must use Hermes' one-time local ticket even
    # if this home retains a mobile registration for a later opt-in.
    if os.environ.pop('FACTORY_PRIVATE_WEBAPP', '') == '1' and sys.argv[1:3] == ['gateway', 'run']:
        config['webapp'] = {'public_url': ''}
    if runtime.get('transcribe_wav') and config['stt']['enabled']:
        config['stt'] = {'enabled': True, 'provider': 'factoryasr', 'providers': {'factoryasr': {
            'type': 'command', 'command': '/usr/local/bin/hermes-transcribe {input_path} {output_path}'}}}
    if speech := runtime.get('synthesis'):
        # Streaming and whole-message playback have separate provider selectors.
        config['voice'] = {'client_direct': False}
        config['tts'] = {
            'provider': 'factorywav' if speech['local'] else 'openai',
            'use_gateway': False,
            'streaming': {'provider': 'openai'},
            'openai': {'base_url': speech['base_url'], 'api_key': 'not-needed',
                       'model': speech['model'], 'voice': speech['voice'], 'pcm_sample_rate': 24000},
        }
        if speech['local']:
            config['tts']['providers'] = {'factorywav': {
                'type': 'command', 'format': 'wav',
                'command': '/usr/local/bin/hermes-wav {input_path} {output_path}'}}
    with tempfile.NamedTemporaryFile(mode='w', dir=managed, delete=False) as stream:
        json.dump(config, stream)
    os.replace(stream.name, managed / 'config.yaml')
    os.chdir(runtime['working_directory'])
    os.environ['HERMES_HOME'] = str(home)
    command = '/opt/hermes/.venv/bin/hermes'
    os.execv(command, [command, *(sys.argv[1:] or ['chat', '--cli'])])


if __name__ == '__main__':
    main()

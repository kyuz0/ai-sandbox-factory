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


def vision_settings(selected, providers):
    """Describe only the selected local model, leaving Hermes's image mode automatic."""
    url = selected['base_url']
    if url.startswith('http://127.0.0.1:19431/r/local-'):
        for provider in providers.values():
            if provider.get('baseUrl') != url:
                continue
            for row in provider.get('models', []):
                inputs = row.get('input')
                if row.get('id') == selected['default'] and isinstance(inputs, list) and 'image' in inputs:
                    return {'custom': {'models': {selected['default']: {'supports_vision': True}}}}
    return {}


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


def web_settings(search, preferences):
    """Use native user choices in automatic mode unless Factory manages the credentials."""
    if not search['enabled']:
        disabled = (preferences.get('agent') or {}).get('disabled_toolsets') or []
        if isinstance(disabled, str):
            disabled = [disabled]
        return {'agent': {'disabled_toolsets': list(dict.fromkeys([*disabled, 'web']))}}
    # Hermes normally retries on unrelated public services. Factory controls
    # fallback so a query or page URL stays with the providers the user chose.
    web = {'keyless_rescue': False}
    native = preferences.get('web') or {}
    if (search['mode'] != 'auto' or any(row['has_key'] for row in search['providers'].values())
            or not any(native.get(key) for key in ('backend', 'search_backend', 'extract_backend'))):
        web.update(search_backend='factory', extract_backend='factory')
    return {'web': web}


def container_settings(cwd, preferences, *, podman):
    settings = {'terminal': {'cwd': cwd}}
    # Ignore the retired adapter if an older home saved it as a preference.
    terminal = preferences.get('terminal')
    if isinstance(terminal, dict) and terminal.get('backend') == 'factory':
        settings['terminal']['backend'] = 'local'
    # Hermes detects Docker but misses Podman. Match its container defaults
    # when the bundled Chromium would otherwise try a nested PID namespace.
    browser = preferences.get('browser') or {}
    if podman and isinstance(browser, dict) and not browser.get('chromium_args') and not browser.get('executable_path'):
        settings['browser'] = {'chromium_args': ['--no-sandbox', '--disable-dev-shm-usage']}
    return settings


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
    preferences = preferences if isinstance(preferences, dict) else {}
    plugins = (preferences.get('plugins') or {}).get('enabled') or []
    if isinstance(plugins, str):
        plugins = [plugins]
    providers = load(agent / 'models.json').get('providers', {})
    selected = model(runtime, load(agent / 'settings.json'), providers)
    config = {
        'model': selected,
        'stt': runtime['speech'],
        'model_catalog': {'enabled': False},
        'plugins': {'enabled': list(dict.fromkeys([*plugins, 'factory']))},
        'auxiliary': voice_chat(selected, providers, preferences),
    }
    config.update(container_settings(runtime['working_directory'], preferences, podman=Path('/run/.containerenv').exists()))
    if vision := vision_settings(selected, providers):
        config['providers'] = vision
    # Keep Hermes's platform defaults and the user's tool choices. The Factory
    # plugin contributes the request tool alongside the native toolsets.
    search = load(Path('/opt/pi-security/config/web-providers.json'))
    config.update(web_settings(search, preferences))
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

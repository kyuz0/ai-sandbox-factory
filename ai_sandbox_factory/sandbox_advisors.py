"""Optional advisor companion: private login state, bounded socket API, separate egress."""
import json
import hashlib
from . import sandbox_extensions
from pathlib import Path
import re
import subprocess
import sys
import time
from .sandbox_options import RESOURCE_PREFIX
from .settings_catalog import ADVISORS_PATH

# No bytes are sent: the advisor dispatches only a newline-terminated RPC request.
SOCKET_PROBE = """import socket, sys
for path in sys.argv[1:]:
    with socket.socket(socket.AF_UNIX) as client:
        client.setblocking(False)
        try:
            client.connect(path)
        except OSError as error:
            sys.exit(f'{path}: {error}')
"""
HOSTS = {
    'claude': ['api.anthropic.com:443', 'claude.ai:443', 'platform.claude.com:443', 'console.anthropic.com:443'],
    'codex': ['auth.openai.com:443', 'chatgpt.com:443', 'api.openai.com:443'],
    'agy': ['accounts.google.com:443', 'oauth2.googleapis.com:443',
            'cloudcode-pa.googleapis.com:443', 'daily-cloudcode-pa.googleapis.com:443',
            'antigravity.google:443', 'antigravity.google.com:443', 'aicode.googleapis.com:443',
            'www.googleapis.com:443', 'auth.cloud.google:443'],
}


def valid_model_id(value):
    return isinstance(value, str) and (not value or re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._+:/-]*', value) is not None)


MODEL_ID_HELP = 'Use a model ID from /advisor status in Pi. Paste the ID without spaces.'


def validate(value):
    if not isinstance(value, dict) or set(value) - {'providers', 'agy_model', 'agy_quota_group', 'agy_effort', 'extra_hosts', 'max_calls', 'claude_model', 'claude_effort'}:
        raise ValueError('Invalid advisor settings')
    providers = value.get('providers', [])
    if not isinstance(providers, list) or any(not isinstance(p, str) or p not in HOSTS for p in providers) or len(set(providers)) != len(providers):
        raise ValueError('Choose Codex, Claude and/or Antigravity')
    result = dict(value, providers=providers)
    if 'claude' in providers:
        model = value.get('claude_model', '')
        if not valid_model_id(model):
            raise ValueError(MODEL_ID_HELP)
        if value.get('claude_effort', 'medium') not in ('low', 'medium', 'high', 'xhigh', 'max'):
            raise ValueError('Invalid Claude thinking effort')
    if 'agy' in providers:
        model = value.get('agy_model', '')
        if not isinstance(model, str):
            raise ValueError('Antigravity model ID must be text')
        if not valid_model_id(model):
            raise ValueError(MODEL_ID_HELP)
        if not isinstance(value.get('agy_quota_group', ''), str):
            raise ValueError('Enter the Antigravity quota group shown by /usage')
        if value.get('agy_effort', 'medium') not in ('low', 'medium', 'high'):
            raise ValueError('Antigravity effort must be low, medium or high')
    calls = value.get('max_calls')
    if calls is not None and (type(calls) is not int or calls < 1):
        raise ValueError('Advisor calls per session must be a positive integer or null')
    from . import sandbox as core
    if not isinstance(value.get('extra_hosts', ''), str):
        raise ValueError('Additional advisor hosts must be text')
    core.parse_rules(value.get('extra_hosts', ''))
    return result


def enabled(config):
    return bool(config.get('advisors', {}).get('providers'))


def names(config):
    prefix = RESOURCE_PREFIX + config['name'] + '-advisor'
    return prefix, prefix + '-proxy', prefix + '-socket', prefix + '-home', prefix + '-egress'


def source_path(config):
    from . import sandbox as core
    saved = Path(config.get('common', {}).get('path', core.ROOT / 'containers/dev'))
    return saved if (saved / 'extensions.lock.json').exists() else core.ROOT / 'containers/dev'


def local_image(config):
    from . import sandbox as core
    lock = sandbox_extensions.read_lock(source_path(config))['pi-advisor']
    installer = core.ROOT / 'containers/primary'
    pins = b''.join((installer / name).read_bytes() for name in ('agent-versions.json', 'install-agent.py'))
    digest = core.tree_digest(core.ROOT / 'containers/advisor') + hashlib.sha256(
        json.dumps(lock, sort_keys=True).encode() + pins).hexdigest()[:12]
    return f'localhost/pi-sandbox-factory-advisor:{config["uid"]}-{config["gid"]}-{digest}'


def image(config):
    from . import image_sources
    return image_sources.reference(config, 'advisor', local_image(config))


def build(config, *, required=False):
    if not required and not enabled(config):
        return
    from . import sandbox as core, image_sources
    local = local_image(config)
    def build_local():
        with sandbox_extensions.build_contexts(source_path(config), names=['pi-advisor']) as contexts:
            core.run([config['engine'], 'build', '-t', local, *contexts, '-f', core.ROOT / 'containers/advisor/Dockerfile',
                      '--build-arg', f'USER_UID={config["uid"]}', '--build-arg', f'USER_GID={config["gid"]}', core.ROOT / 'containers'])
    image_sources.ensure(config, 'advisor', local, build_local)


def provider_config(settings):
    providers = {}
    for provider in settings['providers']:
        if provider == 'codex':
            providers[provider] = {'executable': '/usr/local/bin/advisor-codex', 'codexHome': '/home/node/.codex', 'sharedHome': True}
        elif provider == 'claude':
            providers[provider] = {'executable': '/usr/local/bin/advisor-claude', 'claudeHome': '/home/node/.claude', 'sharedHome': True}
            if settings.get('claude_model'):
                providers[provider].update(defaultModel=settings['claude_model'], defaultEffort=settings.get('claude_effort','medium'))
        else:
            providers[provider] = {'executable': '/usr/local/bin/agy'}
            if settings.get('agy_model'):
                providers[provider]['models'] = {'default': {
                    'id': settings['agy_model'], 'quotaGroup': settings.get('agy_quota_group', ''),
                    **({'effort': settings['agy_effort']} if 'agy_effort' in settings else {})}}
    return {'provider': settings['providers'][0], 'providers': providers,
            'billingMode': 'subscription', 'containerRuntime': True, 'maxCallsPerSession': settings.get('max_calls')}


def rules(settings):
    from . import sandbox as core
    text = '\n'.join(host for provider in settings['providers'] for host in HOSTS[provider]) + '\n' + settings.get('extra_hosts', '')
    return list(dict.fromkeys(core.parse_rules(text)))


def check_ownership(config):
    from . import sandbox as core
    for name in names(config)[:2]:
        core.inspect(config, name)
    for volume in names(config)[2:]:
        result = core.run([config['engine'], 'volume', 'inspect', volume], capture=True, check=False, stderr=subprocess.DEVNULL)
        if result.returncode == 0 and (json.loads(result.stdout)[0].get('Labels') or {}).get(core.LABEL) != config['name']:
            raise ValueError(f'Refusing to manage unrelated advisor volume: {volume}')


def up(config, state, *, only=None):
    if not enabled(config):
        return
    from . import image_sources, sandbox as core
    settings = validate(config['advisors'])
    check_ownership(config)
    worker, proxy, socket, home, egress = names(config)
    engine = config['engine']
    include_worker = only is None or worker in only
    volumes = (socket, home, egress) if include_worker else (egress,)
    for volume in volumes:
        if core.run([engine, 'volume', 'inspect', volume], capture=True, check=False, stderr=subprocess.DEVNULL).returncode:
            core.run([engine, 'volume', 'create', '--label', f'{core.LABEL}={config["name"]}', volume])
    target = state / 'advisor'
    target.mkdir(exist_ok=True, mode=0o700)
    if include_worker:
        # Host directory is private; config itself is readable by the container user.
        (target / 'config.json').write_text(json.dumps(provider_config(settings), indent=2) + '\n')
        (target / 'config.json').chmod(0o644)
    if only is None or proxy in only:
        (target / 'squid.conf').write_text(core.squid_config(rules(settings)))
    for name in (proxy, worker):
        if only is not None and name not in only:
            continue
        existing = core.inspect(config, name)
        if existing:
            core.resume_existing(config, name, existing)
            continue
        args = [engine, 'run', '-d', '--name', name, '--label', f'{core.LABEL}={config["name"]}',
                '--security-opt=no-new-privileges', '--cap-drop=ALL', '--pids-limit=-1']
        args += image_sources.container_labels(config, 'gateway' if name == proxy else 'advisor')
        if name == proxy:
            args += core.host_platform.gateway_labels()
            args += ['--cap-add=CHOWN', '--cap-add=SETUID', '--cap-add=SETGID', '--cap-add=DAC_OVERRIDE',
                     '-v', f'{target / "squid.conf"}:/etc/squid/sandbox.conf:{core.host_platform.bind_mode()}', '-v', f'{egress}:/run/egress:z', core.image_names(config)[1]]
        else:
            args += ['--network=none', '--security-opt=label=disable',
                     '--user', f'{config["uid"]}:{config["gid"]}',
                     '-v', f'{home}:/home/node', '-v', f'{socket}:/run/advisor',
                     '-v', f'{egress}:/run/egress:ro', '-v', f'{target / "config.json"}:/etc/advisor/config.json:ro']
            if engine == 'podman':
                args += ['--userns=keep-id:uid=1000,gid=1000']
            for key, value in core.RUNTIME_ENV.items():
                args += ['--env', f'{key}={value}']
            args += [image(config)]
        core.run(args)
    if only is not None and proxy in only:
        core.wait_gateway(config, proxy)
    if only is not None and worker not in only:
        return
    for _ in range(80):
        result = core.run([engine, 'exec', worker, 'python3', '-c', SOCKET_PROBE,
                           '/run/advisor/advisor.sock', '/run/advisor-bus/bus'],
                          capture=True, check=False, stderr=subprocess.PIPE)
        if result.returncode == 0:
            return
        time.sleep(.25)
    detail = (result.stderr or result.stdout or 'The engine returned no diagnostic output.').strip()
    raise ValueError(f'Advisor did not become ready. The socket check for {worker} exited with status '
                     f'{result.returncode}: {detail}. Inspect {engine} logs {worker} and retry.')


def mounts(config):
    if not enabled(config):
        return []
    return ['-v', f'{names(config)[2]}:/run/advisor:ro', '--env', 'PI_ADVISOR_SOCKET=/run/advisor/advisor.sock']


def down(config, remove=False):
    from . import sandbox as core
    check_ownership(config)
    for name in names(config)[:2]:
        if core.inspect(config, name):
            core.run([config['engine'], 'rm', '-f', name] if remove else [config['engine'], 'stop', name])


def delete_volumes(config):
    from . import sandbox as core
    check_ownership(config)
    for volume in names(config)[2:]:
        if core.run([config['engine'], 'volume', 'inspect', volume], capture=True, check=False, stderr=subprocess.DEVNULL).returncode == 0:
            core.run([config['engine'], 'volume', 'rm', volume])


def login(config, state, provider):
    if provider not in config.get('advisors', {}).get('providers', []):
        raise ValueError(f'Enable this provider in {ADVISORS_PATH} first')
    if not sys.stdin.isatty():
        raise ValueError('Advisor login requires an interactive terminal')
    from . import sandbox as core
    up(config, state)
    core.run([config['engine'], 'exec', '-it', names(config)[0], '/opt/advisor/login.sh', provider])


def check(config, state):
    if not enabled(config):
        raise ValueError(f'Enable a provider in {ADVISORS_PATH} first')
    from . import sandbox as core
    up(config, state)
    worker = names(config)[0]
    for provider in config['advisors']['providers']:
        print('\n' + {'codex':'Codex','agy':'Antigravity','claude':'Claude'}[provider], flush=True)
        commands = ([['advisor-codex', '-c', 'cli_auth_credentials_store="file"', 'login', 'status']]
                    if provider == 'codex' else [['advisor-claude', 'auth', 'status']] if provider == 'claude' else [['agy', 'models'], ['agy', '-p', '/usage', '--output-format', 'json']])
        for command in commands:
            result = core.run([config['engine'], 'exec', worker] + command, check=False)
            if result.returncode:
                print('Not ready. Sign in to this provider and check its allowed destinations.', flush=True)
                break

"""Host-side lifecycle and token setup for the sandbox's repository companion."""
import json
from pathlib import Path
import subprocess

from . import repositories

IDENTIFIER = '_repositories'  # Outside the external connector identifier format.


def names(config):
    from .connectors.runtime import worker_name
    worker = worker_name(config, IDENTIFIER)
    return worker, worker + '-keys'


def runtime_root(config, state):
    return Path(state) / ('runtime-config' if config.get('primary_agent', 'pi') in ('pi', 'hermes', 'opencode') else 'primary-runtime')


def client_socket(config):
    root = '/opt/pi-security/config' if config.get('primary_agent', 'pi') in ('pi', 'hermes', 'opencode') else '/run/primary-runtime'
    return root + '/repositories/api.sock'


def write_manifest(config, state):
    from .connectors.context import write_text
    value = {'version': 1, 'socket': client_socket(config), 'repositories': repositories.public_connections(config)}
    write_text(runtime_root(config, state) / 'repository-connections.json', json.dumps(value, ensure_ascii=False) + '\n')


def check_ownership(config):
    from . import sandbox
    worker, volume = names(config)
    sandbox.inspect(config, worker)
    result = sandbox.run([config['engine'], 'volume', 'inspect', volume], capture=True, check=False,
                         stderr=subprocess.DEVNULL)
    if not result.returncode and (json.loads(result.stdout)[0].get('Labels') or {}).get(sandbox.LABEL) != config['name']:
        raise ValueError(f'Refusing to manage unrelated repository credential volume {volume!r}. Choose another sandbox name.')


def private_exists(config):
    from . import sandbox
    check_ownership(config)
    return not sandbox.run([config['engine'], 'volume', 'inspect', names(config)[1]], capture=True,
                           check=False, stderr=subprocess.DEVNULL).returncode


def deliver(config, worker, payload, *, starting=False):
    from . import sandbox, model_providers
    command = [config['engine'], 'exec', '-i', worker, 'python3', '-B', '/app/repository_receive.py']
    if starting:
        command.append('--starting')
    result = subprocess.run(command, input=json.dumps(payload), text=True, capture_output=True)
    if result.returncode:
        # The private receiver emits only a sanitized error, never its input.
        raise ValueError(f'Could not configure Git repositories for {config["name"]!r} (exit {result.returncode}). '
                         + (model_providers.diagnostic(result.stderr, payload.get('token')) or 'Inspect the repository companion logs and retry.'))
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise ValueError('The repository companion returned an incomplete control response. Inspect its logs and retry.') from None


def configure(config, worker, *, starting=False):
    return deliver(config, worker, {'operation': 'configure', 'name': config['name'],
                                    'repositories': repositories.public_connections(config)}, starting=starting)


def up(config, state, *, private_only=False):
    from . import host_platform, image_sources, sandbox
    from .connectors import runtime
    worker, volume = names(config)
    if not config.get('repositories') and not private_only:
        return []
    check_ownership(config)
    old = runtime._owned(config, IDENTIFIER)
    if old and old['State']['Running']:
        configure(config, old['Id'])
        return []
    image = image_sources.runtime(config, 'connector', runtime.local_image(), runtime.build)
    userns = ['--userns=keep-id:uid=1000,gid=1000'] if config['engine'] == 'podman' else []
    if not private_exists(config):
        sandbox.run([config['engine'], 'volume', 'create', '--label', f'{sandbox.LABEL}={config["name"]}', volume], capture=True)
        # Initialize this new, Factory-owned volume only; never chown a host folder.
        try:
            sandbox.run([config['engine'], 'run', '--rm', '--network=none', '--entrypoint=python3',
                         '--user=0:0', *userns, '-v', volume + ':/private:rw,Z', image, '-c',
                         'import os,sys;os.chown("/private",int(sys.argv[1]),int(sys.argv[2]));os.chmod("/private",0o700)',
                         str(config['uid']), str(config['gid'])], capture=True)
        except BaseException:
            sandbox.run([config['engine'], 'volume', 'rm', volume], check=False, capture=True)
            raise
    if old:
        sandbox.run([config['engine'], 'rm', old['Id']])
    sockets = runtime_root(config, state) / 'repositories'
    mode = 'rw' if host_platform.is_mac() else 'rw,z'
    if private_only:
        # This container-private tmpfs must be writable by its unprivileged
        # runtime user. The broker sets its socket to 0600; nothing is mounted
        # into the workspace. Podman's tmpfs option does not accept uid/gid.
        socket_mount = ['--network=none', '--tmpfs', '/socket:rw,mode=1777']
    else:
        sockets.mkdir(mode=0o755, parents=True, exist_ok=True)
        socket_mount = ['-v', f'{sockets}:/socket:{mode}']
    args = [config['engine'], 'run', '-d', '--name', worker, '--label', f'{sandbox.LABEL}={config["name"]}',
            '--label', f'{runtime.ROLE}={IDENTIFIER}', '--read-only', '--cap-drop=ALL',
            '--security-opt=no-new-privileges', '--user', f'{config["uid"]}:{config["gid"]}', *userns,
            *socket_mount, '-v', f'{volume}:/private:rw,Z',
            '--entrypoint=python3', *image_sources.container_labels(config, 'connector'),
            image, '-B', '/app/repository_broker.py']
    current = sandbox.run(args, capture=True).stdout.strip()
    try:
        configure(config, current, starting=True)
    except BaseException:
        sandbox.run([config['engine'], 'rm', '-f', current])
        raise
    return [current]


def down(config):
    from . import sandbox
    from .connectors import runtime
    current = runtime._owned(config, IDENTIFIER)
    if current:
        sandbox.run([config['engine'], 'rm', '-f', current['Id']])


def delete_volume(config):
    from . import sandbox
    if private_exists(config):
        sandbox.run([config['engine'], 'volume', 'rm', names(config)[1]], capture=True)


def private_operation(config, state, payload):
    """Token management also works while stopped, without starting the workspace."""
    from . import sandbox
    from .connectors import runtime
    if payload.get('operation') in ('metadata', 'forget-token') and not private_exists(config):
        return {} if payload['operation'] == 'metadata' else {'forgotten': False}
    old = runtime._owned(config, IDENTIFIER)
    running = bool(old and old['State']['Running'])
    try:
        up(config, state, private_only=True)
        return deliver(config, names(config)[0], payload)
    finally:
        if not running:
            down(config)


def login(config, state, url, *, forge=None, forget=False, token=None):
    from .cli_support import prompt_secret, remember_secret
    match = repositories.find(config, url, forge=forge)
    identifier = repositories.identifier(match)
    if forget:
        private_operation(config, state, {'operation': 'forget-token', 'repository': identifier})
        print('Repository token forgotten.')
    else:
        token = prompt_secret('Repository token for ' + match['url']) if token is None else token
        remember_secret(token)
        from .connectors.companion.repository_store import validate_token
        validate_token(token)
        private_operation(config, state, {'operation': 'save-token', 'repository': identifier, 'token': token})
        print('Repository token saved.')


def apply(config, state, selected, *, ssh=None, apply_gate=None):
    """Apply repository grants in place; a failure restores the previous grants."""
    from . import activity, connector_settings, image_sources, sandbox, updating
    from .connectors import runtime
    selected = repositories.settings(selected)
    if selected == config.get('repositories', []) and (ssh is None or ssh == config.get('ssh', {'hosts': []})):
        print('No repository settings changed.')
        return
    updated = {**config, 'repositories': selected}
    if ssh is not None:
        updated['ssh'] = ssh
    workspace = sandbox.inspect(config, sandbox.names(config)[0])
    if selected:
        connector_settings.check_mount(config, state, workspace)
    if selected and workspace:
        command = ([config['engine'], 'exec', workspace['Id']] if workspace['State']['Running'] else
                   [config['engine'], 'run', '--rm', '--network=none', '--cap-drop=ALL',
                    '--security-opt=no-new-privileges', '--entrypoint=test', workspace['Image']])
        arguments = ['test', '-x', '/usr/local/bin/git-remote-factory'] if workspace['State']['Running'] else ['-x', '/usr/local/bin/git-remote-factory']
        helper = sandbox.run(command + arguments, check=False, capture=True, stderr=subprocess.PIPE)
        if helper.returncode:
            if helper.returncode != 1 or helper.stderr:
                from .model_providers import diagnostic
                cause = diagnostic(helper.stderr or helper.stdout)
                raise ValueError(f'Could not check repository tools in sandbox {config["name"]!r} '
                                 f'(exit {helper.returncode}): {cause or "The engine returned no diagnostic output."} '
                                 'Check the container engine and sandbox state, then retry.')
            raise ValueError('This sandbox does not have the repository tools yet. Use Update sources and recreate… '
                             'to install them, review the restart, then add the repository connection again.')
    current = runtime._owned(config, IDENTIFIER)
    if selected:
        if current is None:
            updated['image_refs'] = dict(config.get('image_refs', {}))
            updated['image_refs'].pop('connector', None)
        image_sources.prepare_helper(updated, 'connector', runtime.build)
    if not updating.begin_apply(apply_gate):
        return
    started = []
    try:
        if workspace and workspace['State']['Running'] and selected:
            started = up(updated, state)
            connector_settings.check_sockets(updated, workspace['Id'], [])
        elif current and current['State']['Running']:
            configure(updated, current['Id'])
        activity.save_config(state, updated)
        connector_settings.refresh_agent_context(updated, state)
        if not selected:
            down(updated)
    except BaseException as error:
        failures = []
        def restore(label, action):
            try:
                action()
            except Exception as failure:
                failures.append(f'{label}: {failure}')
        if current and current['State']['Running']:
            def restore_grants():
                retained = runtime._owned(config, IDENTIFIER)
                if retained and retained['State']['Running']:
                    configure(config, retained['Id'])
                else:
                    up(config, state)
            restore('previous repository grants', restore_grants)
        elif started:
            restore('new repository companion cleanup', lambda: down(updated))
        restore('previous saved settings', lambda: activity.save_config(state, config))
        restore('previous agent guidance', lambda: connector_settings.refresh_agent_context(config, state))
        if failures:
            raise ValueError(f'{error} Restoring repository access for {config["name"]!r} also needs attention: '
                             + '; '.join(failures)) from error
        raise
    if started:
        from . import container_updates
        container_updates.record_applied(updated, state, roles_updated=())
    print('Repository access saved.')

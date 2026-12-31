"""One engine-local request receiver per Factory state directory."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import tempfile

from . import host_platform, image_sources, operation_locks
from .containers.dev.shared import request_contract as contract

LABEL = 'io.pi-sandbox-factory.requests.root'
RECIPE = 'io.pi-sandbox-factory.requests.recipe'
MOUNT = '/run/settings-requests'


class UnsupportedHelper(ValueError):
    """A custom or older image cannot expose the dedicated request tool."""


def capabilities(config, state):
    """Describe the enrolled helper without granting or changing its authority."""
    if not (runtime(state, config) / 'settings-request.json').is_file():
        return ()
    try:
        value = enrollment(config, state) or {}
    except (OSError, ValueError):
        # Optional request setup already reports this through availability.
        # It must not prevent ordinary agent context from being published.
        value = {}
    available = value.get('capabilities', [contract.DESTINATIONS, contract.SEARCH])
    return tuple(name for name in contract.INTENTS if name in available)


def guidance(config, state, *, request_capabilities=None):
    available = capabilities(config, state) if request_capabilities is None else request_capabilities
    choices = [text for capability, text in (
        (contract.DESTINATIONS, 'ask for additional destination access'),
        (contract.SEARCH, 'turn Web Search on or off'),
        (contract.GPU, 'request GPU access for rendering or compute'),
        (contract.SCRATCH_VM, 'request a disposable scratch VM (use scratch.revision from status, then ssh scratch when ready)'),
        (contract.PACKAGES, 'request installation of Debian packages')) if capability in available]
    if not choices:
        return []
    description = choices[0] if len(choices) == 1 else ', '.join(choices[:-1]) + ' or ' + choices[-1]
    return ['Use sandbox_request to ' + description + '. '
            'Use the request version and fields advertised by the installed tool; call action=schema to check '
            'available changes. Package requests also review any missing APT repository network access before installation. '
            'Do not retry a blocked install with fewer packages or bypass the gateway; check request status and its diagnostic. '
            'Submit the smallest change with a task-specific reason, '
            'and wait for its status before relying on the change. One pending or applying request is shared '
            'by this sandbox’s sessions. Use status to check it; cancel requires its exact ID and works only while pending. '
            'Use this dedicated tool directly; ordinary sandboxed shell commands do not carry these requests.']


def examples(request_capabilities):
    """Keep complete, validated request examples in the read-only reference."""
    if not request_capabilities:
        return []
    lines = ['### Request a settings change',
             'Read sandbox_request’s advertised parameters and call {"action":"schema"} for the available changes. '
             'The examples below apply only when the installed tool advertises request version 2 with a changes list. '
             'For an older tool, use its advertised request version and wrapper instead.',
             'Submitting a request does not enable access. Check {"action":"status"} and wait until the requested '
             'change is applied before using it. Do not edit managed settings or use another proxy to bypass a block.']
    samples = (
        (contract.DESTINATIONS, 'Request the exact hostname or IP address and port needed for the task:',
         {'type': contract.DESTINATIONS, 'destinations': [{'host': 'docs.python.org', 'port': 443}]},
         'Read the Python API documentation needed for this task.'),
        (contract.SEARCH, 'Request Web Search for the task:',
         {'type': contract.SEARCH, 'enabled': True},
         'Search the public documentation needed for this task.'),
        (contract.PACKAGES, 'Request a Debian package needed for the task:',
         {'type': contract.PACKAGES, 'packages': ['jq']},
         'Use jq to inspect the JSON files for this task.'),
        (contract.SCRATCH_VM, 'Create a scratch VM for an isolated build.',
         {'type': contract.SCRATCH_VM, 'action': 'create', 'revision': '0' * 64},
         'Test the project with Docker Compose in a clean VM.'),
        (contract.SCRATCH_NETWORK, 'Turn off guest internet and keep one workspace service.',
         {'type': contract.SCRATCH_NETWORK, 'internet': False, 'ports': [3000], 'revision': '0' * 64},
         'Run offline tests against the workspace app on port 3000.'),
        (contract.SCRATCH_SIZE, 'Ask the owner for a new scratch VM size.',
         {'type': contract.SCRATCH_SIZE, 'cpus': 2, 'memory_gib': 4, 'disk_gib': 16, 'revision': '0' * 64},
         'The build needs 4 GiB of RAM.'),
    )
    if contract.SCRATCH.intersection(request_capabilities):
        lines.append('Submit each scratch VM change separately. Replace the zeros with scratch.revision from status. '
                     'Use create, start, stop, reset or delete. Wait for scratch.ready before using ssh scratch as root. '
                     'Copy needed files explicitly. Reset and delete discard all guest data. Stop keeps the disk.')
    gpu_rows = []
    if contract.GPU in request_capabilities:
        from . import gpu_access
        gpu_rows, _ = gpu_access.inventory()
        if gpu_rows:
            samples += ((contract.GPU, 'Request a detected GPU needed for rendering or compute:',
                         {'type': contract.GPU, 'gpus': [gpu_rows[0]['id']]},
                         'Render the project using a compatible installed GPU backend.'),)
    for capability, description, change, reason in samples:
        if capability not in request_capabilities:
            continue
        request = contract.validate({'version': contract.REQUEST_VERSION, 'changes': [change], 'reason': reason})
        lines.extend([description, '```json', json.dumps({'action': 'submit', 'request': request}, indent=2), '```'])
    if contract.GPU in request_capabilities:
        from . import gpu_access
        lines.append('GPU access is off unless granted in Resources. Host setup and application GPU libraries may still be needed. '
                     'A request adds only its listed GPUs and needs Factory review; it cannot install host drivers. '
                     'Use these detected identifiers: '
                     + (', '.join(row['id'] for row in gpu_rows) or 'None detected on this host.')
                     + ' Changing GPU access replaces the workspace and interrupts active tasks; save work first.')
    if contract.PACKAGES in request_capabilities:
        lines.append('Factory checks the configured APT repositories and includes any missing HTTP/HTTPS destinations '
                     'in the same review before installation. Wait for Applied before using the packages. '
                     'If installation fails, check its status and ask the user to review the diagnostic; do not guess a smaller package set.')
    if contract.SEARCH in request_capabilities:
        lines.append('Opening a search result still follows the sandbox’s network rules.')
    return lines


def directory(state):
    path = Path(state) / 'settings-requests'
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def identity(config, root):
    value = json.dumps([config['engine'], str(Path(root).resolve())], separators=(',', ':'))
    return hashlib.sha256(value.encode()).hexdigest()


def names(config, root):
    worker = 'pi-sandbox-factory-requests-' + identity(config, root)
    return worker, worker + '-socket', worker + '-data'


def runtime(state, config):
    return Path(state) / ('runtime-config' if config.get('primary_agent', 'pi') in ('pi', 'hermes', 'opencode') else 'primary-runtime')


def registration_confirmed(state):
    """Only a confirmed helper probe and receiver registration can enable delegation."""
    try:
        value = contract.loads((Path(state) / 'settings-requests/availability.json').read_bytes())
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get('available') is True


def enrollment(config, state):
    path = Path(state) / 'settings-requests/enrollment.json'
    try:
        value = contract.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    contract.exact(value, ('version', 'root', 'name', 'instance', 'token'), ('committed', 'registration_attempted', 'capabilities', 'disabled', 'scratch_epoch'), label='Settings-request enrollment')
    if value['root'] != identity(config, Path(state).parent) or value['name'] != config['name']:
        return None  # A manually copied/moved state folder gets a fresh identity.
    contract.identifier(value['instance'])
    if 'scratch_epoch' in value:
        contract.identifier(value['scratch_epoch'])
    if type(value['version']) is not int or value['version'] != contract.VERSION:
        raise ValueError('Settings-request enrollment uses an unsupported version. Re-enroll this sandbox through Factory.')
    if (not isinstance(value['token'], str) or len(value['token']) != 43
            or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in value['token'])):
        raise ValueError('Settings-request enrollment has an invalid submission token. Re-enroll this sandbox through Factory.')
    for field in ('committed', 'registration_attempted', 'disabled'):
        if field in value and type(value[field]) is not bool:
            raise ValueError(f'Settings-request enrollment {field} must be a boolean. Re-enroll this sandbox through Factory.')
    if 'capabilities' in value and (not isinstance(value['capabilities'], list)
            or any(not isinstance(name, str) or name not in contract.INTENTS for name in value['capabilities'])):
        raise ValueError('Settings-request enrollment capabilities are not supported. Reopen this sandbox through Factory.')
    return value


def _write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        # mkstemp creates the file as 0600 before any token or receipt is written.
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        parent_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _owned(config, root):
    from . import sandbox
    name = names(config, root)[0]
    result = sandbox.run([config['engine'], 'container', 'inspect', name], capture=True, check=False, stderr=subprocess.PIPE)
    if result.returncode:
        if any(message in (result.stderr or '').lower() for message in ('no such', 'no container', 'does not exist')):
            return None
        raise ValueError(f'Cannot inspect settings-request receiver {name} (exit {result.returncode}): '
                         f'{result.stderr or result.stdout or "No diagnostic output."} Check the container engine.')
    value, = json.loads(result.stdout)
    if (value.get('Config', {}).get('Labels') or {}).get(LABEL) != identity(config, root):
        raise ValueError(f'Refusing to manage unrelated container {name}. Choose a different Factory state directory.')
    return value


def control(config, root, value, *, starting=False, container_id=None):
    name = container_id or names(config, root)[0]
    argv = [config['engine'], 'exec', '-i', name, 'python3', '-B', '/app/request_receive.py']
    if starting:
        argv.append('--starting')
    result = subprocess.run(argv, input=json.dumps(value), capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f'Settings-request control for {name} exited {result.returncode}: '
                         f'{result.stderr or result.stdout or "No diagnostic output."} Check its container logs in Factory.')
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise ValueError(f'Settings-request receiver {name} returned incomplete JSON. Check its container logs in Factory.') from None


def _find_volume(config, root, volume):
    from . import sandbox
    result = sandbox.run([config['engine'], 'volume', 'inspect', volume], capture=True, check=False, stderr=subprocess.PIPE)
    if not result.returncode:
        value, = json.loads(result.stdout)
        if (value.get('Labels') or {}).get(LABEL) != identity(config, root):
            raise ValueError(f'Refusing to manage unrelated request volume {volume}. Choose a different Factory state directory.')
        return value
    if not any(message in (result.stderr or '').lower() for message in ('no such', 'no volume', 'does not exist')):
        raise ValueError(f'Cannot inspect request volume {volume} (exit {result.returncode}): '
                         f'{result.stderr or result.stdout or "No diagnostic output."} Check the container engine.')
    return None


def _volume(config, root, volume):
    from . import sandbox
    if _find_volume(config, root, volume) is None:
        sandbox.run([config['engine'], 'volume', 'create', '--label', LABEL + '=' + identity(config, root), volume], capture=True)


def _ledger_exists(config, root):
    return _find_volume(config, root, names(config, root)[2]) is not None


def inventory(config, root):
    result, uncertain = [], []
    for state in Path(root).iterdir():
        try:
            if not stat.S_ISDIR(state.stat().st_mode):
                continue
            try:
                (state / 'settings-requests/enrollment.json').stat()
            except FileNotFoundError:
                continue
            saved = contract.loads((state / 'config.json').read_bytes())
            if not isinstance(saved, dict):
                raise ValueError('the saved configuration must be a JSON object')
            if saved.get('engine') not in ('podman', 'docker') or saved.get('name') != state.name:
                raise ValueError('the saved configuration must identify its container engine and sandbox directory name')
            if saved.get('engine') == config['engine']:
                value = enrollment(saved, state)
                if value:
                    result.append(value['instance'])
        except (OSError, ValueError) as error:
            # This list controls destructive reconciliation and last-owner GC.
            # Keep an unreadable peer's data; it is not evidence of deletion.
            uncertain.append(state.name)
            print(f'Cannot inspect settings-request ownership for {state.name}: {error}. '
                  'Its request records will be retained; repair its saved configuration in Factory.', flush=True)
    return result, uncertain


def _ready(config, root):
    control(config, root, {'operation': 'list'}, starting=True)
    instances, uncertain = inventory(config, root)
    if not uncertain:
        control(config, root, {'operation': 'reconcile', 'instances': instances})


def _run_isolated(config, *args):
    # Do not import workstation proxy settings into a request-only service.
    return [config['engine'], 'run', *(['--http-proxy=false'] if config['engine'] == 'podman' else []), *args]


def ensure(config, root):
    """Prepare the shared receiver without restarting a workspace or editor."""
    from . import sandbox
    from .connectors import runtime as companions
    root = Path(root)
    key = identity(config, root)
    with operation_locks.request_receiver(key):
        current = _owned(config, root)
        recipe = image_sources.recipe(config, 'connector')
        if (current and current['State']['Running']
                and (current['Config'].get('Labels') or {}).get(RECIPE) == recipe):
            _ready(config, root)
            return current
        settings = {**config, 'image_refs': {}, 'image_artifacts': []}
        with image_sources.recording() as artifacts:
            image = companions.build(settings)
        settings['image_artifacts'] = list(artifacts.values())
        worker, public, private = names(config, root)
        userns = ['--userns=keep-id:uid=1000,gid=1000'] if config['engine'] == 'podman' else []
        for volume, mode in ((public, 0o755), (private, 0o700)):
            _volume(config, root, volume)
            # Replacement reuses volumes owned by the unprivileged receiver.
            # The fixed initializer needs FOWNER to chmod that existing root.
            sandbox.run(_run_isolated(config, '--rm', '--network=none', '--cap-drop=ALL', '--cap-add=CHOWN', '--cap-add=FOWNER',
                             '--security-opt=no-new-privileges', '--user=0:0', *userns,
                             '-v', f'{volume}:/owned:rw,z', '--entrypoint=python3', image, '-c',
                             'import os,sys;os.chmod("/owned",int(sys.argv[3]));os.chown("/owned",int(sys.argv[1]),int(sys.argv[2]))',
                        str(config['uid']), str(config['gid']), str(mode)), capture=True)
        # Check the replacement's maintained modules before touching the old
        # service. The private ledger is mounted only during actual startup.
        sandbox.run(_run_isolated(config, '--rm', '--network=none', '--read-only',
                     '--cap-drop=ALL', '--security-opt=no-new-privileges', '--entrypoint=python3',
                     image, '-B', '-c', 'import request_broker, request_store, request_contract'), capture=True)
        previous_name = worker + '-previous-' + secrets.token_hex(8)
        moved = False
        stopped = False
        args = [config['engine'], 'run', '-d', '--name', worker, '--label', LABEL + '=' + key,
                '--label', RECIPE + '=' + recipe,
                '--network=none', '--restart=on-failure', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                '--user', f'{config["uid"]}:{config["gid"]}', *userns,
                # Workspaces never mount the ledger. Shared labeling lets the
                # retained receiver read it again after a failed replacement.
                '-v', f'{public}:/socket:rw,z', '-v', f'{private}:/private:rw,z',
                '--entrypoint=python3', *image_sources.container_labels(settings, 'connector'), image, '-B', '/app/request_broker.py']
        if config['engine'] == 'podman':
            args.insert(3, '--http-proxy=false')
        try:
            if current:
                if current['State']['Running']:
                    sandbox.run([config['engine'], 'stop', current['Id']], capture=True)
                    stopped = True
                sandbox.run([config['engine'], 'rename', current['Id'], previous_name], capture=True)
                moved = True
            sandbox.run(args, capture=True)
            _ready(config, root)
        except BaseException as failure:
            if moved or not current:
                sandbox.run([config['engine'], 'rm', '-f', worker], capture=True, check=False)
            if current:
                try:
                    if moved:
                        sandbox.run([config['engine'], 'rename', current['Id'], worker], capture=True)
                    if stopped:
                        sandbox.run([config['engine'], 'start', current['Id']], capture=True)
                        _ready(config, root)
                except Exception as restore:
                    raise ValueError(f'Cannot start settings-request service: {failure}. '
                                     f'Restoring its previous container {current["Id"]} also failed: {restore}. '
                                     'Workspace and editor processes were left running; inspect the request service in the engine.') from failure
            raise
        if moved:
            sandbox.run([config['engine'], 'rm', current['Id']], capture=True)
        return _owned(config, root)


def _withdraw(config, state):
    """Retain the identity for retry/deletion while withdrawing its authority."""
    value=enrollment(config,state)
    if value is None or value.get('disabled'):
        return
    value={**value,'committed':False}
    _write(directory(state)/'enrollment.json',value)
    disable(config,state)
    _write(directory(state)/'enrollment.json',{**value,'disabled':True})


def restore_connection(config, state, workspace):
    """Reconcile an affected workspace; None means no previous container existed."""
    if not workspace:
        (runtime(state,config)/'settings-request.json').unlink(missing_ok=True)
        _withdraw(config,state)
        return
    if not workspace['State']['Running']:
        prepare(config, state, workspace, None)
    value=enrollment(config,state)
    installed=any(row.get('Destination') == MOUNT for row in workspace.get('Mounts', []))
    if installed or value is not None:
        try:
            status = contract.loads((directory(state) / 'availability.json').read_bytes())
        except FileNotFoundError:
            status={'available':False,'message':'The restored request connection has no readiness record. Reopen this sandbox in Factory.'}
        if status.get('unsupported_helper') and (value is None or value.get('disabled') and not value.get('committed',True)):
            return  # This probe confirmed both unsupported access and withdrawal.
        if not status.get('available') or not value or not value.get('committed',True):
            raise ValueError(f'Cannot restore the previous settings-request connection: {status.get("message", "Its registration or revocation is not confirmed. Reopen this sandbox in Factory.")}')


HELPER_PROBE = '''
import json, runpy, sys
from pathlib import Path
helper = Path(sys.argv.pop(1))
if not helper.is_file():
    print(json.dumps({'factory_helper_unavailable': True}))
else:
    runpy.run_path(str(helper), run_name='__main__')
'''


def _prepare(config, state, workspace, image):
    """Enroll only a workspace that has the installed helper and socket mount."""
    from . import sandbox
    state = Path(state)
    manifest = runtime(state, config) / 'settings-request.json'
    mount = next((row for row in (workspace or {}).get('Mounts', []) if row.get('Destination') == MOUNT), None)
    if workspace and not mount:
        manifest.unlink(missing_ok=True)
        _withdraw(config,state)
        raise UnsupportedHelper('This main agent sandbox predates settings requests. Review Container updates in Factory to install them without losing project files or saved chats.')
    if mount and (mount.get('Name') != names(config, state.parent)[1] or mount.get('RW') is not False):
        manifest.unlink(missing_ok=True)
        _withdraw(config,state)
        raise UnsupportedHelper('The settings-request socket mount does not match this Factory state directory or is writable. Review Container updates to restore the managed read-only connection.')
    if workspace and workspace.get('State', {}).get('Running', True):
        command = [config['engine'], 'exec', workspace.get('Id', sandbox.names(config)[0]),
                   '/usr/bin/python3', '-I', '-c', HELPER_PROBE, '/opt/cli-tools/request_client.py', 'tool-schema']
    else:
        image = (workspace or {}).get('Image') or image
        command = [config['engine'], 'run', '--rm', '--network=none', '--cap-drop=ALL',
                   '--security-opt=no-new-privileges', '--entrypoint=/usr/bin/python3', image,
                   '-I', '-c', HELPER_PROBE, '/opt/cli-tools/request_client.py', 'tool-schema']
        if config['engine'] == 'podman':
            command.insert(3, '--http-proxy=false')
    checked = sandbox.run(command, capture=True, check=False, stderr=subprocess.PIPE)
    if checked.returncode:
        # A failed engine/helper process does not prove that support is absent.
        # Preserve the live manifest and an owned mount for an ordinary retry.
        raise ValueError(f'Cannot inspect the Factory request helper in this container profile (exit {checked.returncode}): '
                         f'{checked.stderr or checked.stdout or "No diagnostic output."} '
                         'For a built-in profile, review Container updates; for a custom profile, update its Factory base image.')
    schema=None
    try:
        schema = json.loads(checked.stdout)
        fields = schema['properties']['request']['properties']
        version = fields['version']['const']
        choice = fields['changes']['items'] if version == contract.REQUEST_VERSION else fields['intent']
        capabilities = [row['properties']['type']['const'] for row in choice['oneOf']]
        matching = (bool(capabilities) and len(capabilities) == len(set(capabilities))
                    and set(capabilities) <= contract.INTENTS.keys()
                    and schema == contract.tool_schema(capabilities, request_version=version))
    except (ValueError, KeyError, TypeError):
        matching = False
    if not matching:
        manifest.unlink(missing_ok=True)
        _withdraw(config,state)
        if schema=={'factory_helper_unavailable':True}:
            raise UnsupportedHelper('This container profile has no Factory request helper at /opt/cli-tools/request_client.py. '
                                    'For a built-in profile, review Container updates; for a custom profile, update its Factory base image.')
        raise UnsupportedHelper('The workspace request helper does not match a supported Factory schema. Review Container updates before enabling requests.')
    if config.get('primary_agent') == 'opencode':
        # The native websearch picker belongs to OpenCode, not Pi Web Search.
        capabilities = [key for key in capabilities if key != contract.SEARCH]
    from . import scratch_policy
    if not scratch_policy.enabled(config) or not host_platform.scratch_supported():
        capabilities = [key for key in capabilities if key not in contract.SCRATCH]
    value = enrollment(config, state)
    if value is None:
        value = {'version': contract.VERSION, 'root': identity(config, state.parent), 'name': config['name'],
                 'instance': secrets.token_hex(16), 'token': secrets.token_urlsafe(32),
                 'committed': False, 'registration_attempted': False}
        _write(directory(state) / 'enrollment.json', value)
    with operation_locks.request_receiver(identity(config, state.parent)):
        ensure(config, state.parent)
        # A previous epoch is reusable only after a confirmed refresh of the
        # same running workspace. A lost register reply grants no delegation.
        epoch = value.pop('scratch_epoch', None)
        if (value.get('disabled') or not registration_confirmed(state)
                or not (workspace or {}).get('State', {}).get('Running')
                or set(value.get('capabilities', ())) != set(capabilities)):
            epoch = None
        # Persist before register: a lost reply can still install a usable token.
        value = {**value, 'registration_attempted': True, 'disabled':False}
        _write(directory(state) / 'enrollment.json', value)
        control(config, state.parent, {'operation': 'register', 'instance': value['instance'],
                                     'token_hash': hashlib.sha256(value['token'].encode()).hexdigest(),
                                     'capabilities': capabilities})
        if contract.SCRATCH.intersection(capabilities):
            value['scratch_epoch'] = epoch or secrets.token_hex(16)
        value = {**value, 'capabilities': capabilities}
        manifest.parent.mkdir(mode=0o700, exist_ok=True)
        if config.get('primary_agent') == 'opencode':
            _write(manifest.with_name('request-schema.json'), contract.tool_schema(capabilities, request_version=version))
        _write(manifest, {'version': contract.VERSION, 'token': value['token']})
        _write(directory(state) / 'enrollment.json', {**value, 'committed': True})
    return ['-v', names(config, state.parent)[1] + ':' + MOUNT + ':ro']


def prepare(config, state, workspace, image):
    """An optional request receiver must never prevent normal agent startup."""
    state = Path(state)
    status = directory(state) / 'availability.json'
    try:
        mounts = _prepare(config, state, workspace, image)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        _write(status, {'available': False, 'message': str(error),'unsupported_helper':isinstance(error,UnsupportedHelper)})
        print(f'Settings requests are unavailable for {config["name"]}: {error}', flush=True)
        # A previously installed manifest remains useful during a transient
        # receiver outage: the dedicated tool reports the actual transport error.
        if not workspace and not isinstance(error, UnsupportedHelper):
            # If startup failed after this owned volume was prepared, keep its
            # read-only mount in the new workspace so a retry can reconnect it.
            try:
                if _find_volume(config, state.parent, names(config, state.parent)[1]):
                    return ['-v', names(config, state.parent)[1] + ':' + MOUNT + ':ro']
            except (OSError, ValueError, subprocess.SubprocessError):
                pass  # Preserve the original availability diagnostic above.
        return []
    _write(status, {'available': True})
    return mounts


def prepare_for_delete(config, state):
    """Make an existing ledger reachable without withdrawing access."""
    from . import sandbox
    value = enrollment(config, state)
    if value is None:
        return
    root = Path(state).parent
    with operation_locks.request_receiver(identity(config, root)):
        current = _owned(config, root)
        if current is None:
            if value.get('registration_attempted') is False:
                return  # Durable proof that register was never attempted.
            if not _ledger_exists(config, root):
                return  # No receiver or persisted capability exists to revoke.
            # Repair only the request service; never start the workspace.
            current = ensure(config, root)
        if not current['State']['Running']:
            sandbox.run([config['engine'], 'start', current['Id']], capture=True)
        return value


def disable(config, state):
    root = Path(state).parent
    with operation_locks.request_receiver(identity(config, root)):
        value = prepare_for_delete(config, state)
        if value:
            control(config, root, {'operation': 'disable', 'instance': value['instance']}, starting=True)


def forget(config, state):
    from . import sandbox
    value = enrollment(config, state)
    if value:
        root = Path(state).parent
        with operation_locks.request_receiver(identity(config, root)):
            current = _owned(config, root)
            instances, uncertain = inventory(config, root)
            peers = uncertain or any(instance != value['instance'] for instance in instances)
            if peers:
                if current is None and value.get('registration_attempted') is not False and _ledger_exists(config, root):
                    current = ensure(config, root)
                if current:
                    if not current['State']['Running']:
                        sandbox.run([config['engine'], 'start', current['Id']], capture=True)
                    control(config, root, {'operation': 'revoke', 'instance': value['instance']}, starting=True)
                # Retire under this same root lock. Concurrent deletions must
                # not both see the other's already-revoked enrollment as a peer.
                (Path(state) / 'settings-requests/enrollment.json').unlink(missing_ok=True)
                return
            _, public, private = names(config, root)
            # Check every label before removing shared resources. A concurrent
            # enrollment is serialized through ensure() on this same root lock.
            volumes = [volume for volume in (public, private) if _find_volume(config, root, volume)]
            if current:
                sandbox.run([config['engine'], 'rm', '-f', current['Id']], capture=True)
            for volume in volumes:
                sandbox.run([config['engine'], 'volume', 'rm', volume], capture=True)
            (Path(state) / 'settings-requests/enrollment.json').unlink(missing_ok=True)

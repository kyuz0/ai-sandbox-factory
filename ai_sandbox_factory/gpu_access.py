"""Explicit GPU grants for the main workspace, resolved again before launch."""
import hashlib
import json
import os
import shutil
import stat
import subprocess

from . import host_platform

from .containers.dev.shared.gpu_devices import gpu_identifiers

HELP = ('Off unless you select a GPU. Access is shared with the host and can use its GPU memory and compute. '
        'Applications also need compatible GPU libraries and a supported rendering backend inside the sandbox. '
        'Changing access replaces the main sandbox; project files, private home and chats are kept.')
AMD_NOTE = ('AMD compute also exposes /dev/kfd, the shared kernel compute interface. '
            'Selecting a render device does not provide hardware isolation from other AMD GPUs.')


def selection(value=None):
    if value is None:
        return []
    return gpu_identifiers(value)


def inventory():
    """Public inventory contains device identities and setup advice, never credentials."""
    return host_platform.gpu_inventory()


def field(config, *, inventory_result=None):
    rows, advice = inventory() if inventory_result is None else inventory_result
    current = selection(config.get('gpus'))
    choices = [(row['label'], row['id']) for row in rows]
    offered = {item for _, item in choices}
    choices.extend(('Unavailable saved GPU · ' + item, item) for item in current if item not in offered)
    notes = [HELP, *advice]
    if any(row['id'].startswith('amd:') for row in rows) or any(item.startswith('amd:') for item in current):
        notes.append(AMD_NOTE)
    return {'key': 'gpus', 'label': 'GPUs available to this sandbox', 'type': 'multi',
            'value': current, 'choices': choices, 'help': ' '.join(notes),
            'groups': [], 'group': 'gpu-access'}


def summary(value):
    return ', '.join(selection(value)) or 'Off'


def review_notes(value):
    selected = selection(value)
    return ([HELP] if selected else []) + ([AMD_NOTE] if any(item.startswith('amd:') for item in selected) else [])


def _json(command):
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f'Cannot check GPU container support: {error}') from error
    if result.returncode:
        raise ValueError(f'Cannot check GPU container support (exit {result.returncode}): {result.stderr.strip()}')
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError) as error:
        raise ValueError('The container engine returned an invalid GPU setup check.') from error


def resolve(config):
    selected = selection(config.get('gpus'))
    if not selected:
        return []
    rows, advice = inventory()
    available = {row['id']: row for row in rows}
    result = []
    for identifier in selected:
        if identifier not in available:
            raise ValueError(f'GPU {identifier} is unavailable on this computer. '
                             'Choose a currently available GPU or turn GPU access off in Resources. ' + ' '.join(advice))
        result.append(available[identifier])
    return result


def arguments(config):
    return launch_plan(config)[0]


BINDING_LABEL = 'io.pi-sandbox-factory.gpu-binding'


def launch_plan(config):
    """Validate the engine namespace and emit finite, workspace-only device grants."""
    rows = resolve(config)
    if not rows:
        return [], None
    engine = config['engine']
    if engine == 'auto':
        engine = host_platform.find_engine(engine)
    if engine == 'podman':
        info = _json([engine, 'info', '--format', 'json'])
        host = info.get('host', {})
        if host.get('serviceIsRemote'):
            raise ValueError('GPU access requires local Podman in the same Linux or WSL distribution as Factory. Remote engines and Podman Machines cannot use this computer’s GPU selections.')
    elif engine == 'docker':
        context = _json([engine, 'context', 'inspect'])
        endpoint = context[0].get('Endpoints', {}).get('docker', {}).get('Host', '') if isinstance(context, list) and context else ''
        if not os.environ.get('DOCKER_CONTEXT'):
            endpoint = os.environ.get('DOCKER_HOST') or endpoint
        if not endpoint.startswith('unix://'):
            raise ValueError('GPU access requires a local Linux Docker engine. Remote Docker GPU grants are not supported.')
        host = {}
    else:
        raise ValueError('Choose Podman or Docker before enabling GPU access.')
    args, nodes, nvidia, cdi_nodes, bindings = [], [], [], [], []
    for row in rows:
        if row['id'].startswith('nvidia:'):
            uuid = row['id'].removeprefix('nvidia:')
            if engine == 'podman':
                edits = host_platform.nvidia_cdi_edits(uuid, host.get('cdiSpecDirs', []))
                if edits is None:
                    raise ValueError('NVIDIA GPU access needs an up-to-date NVIDIA Container Toolkit CDI specification for this GPU. '
                                     'Install the toolkit on this Linux or WSL host, run nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml, '
                                     'then check nvidia-ctk cdi list. See the GPU setup guide.')
                args += ['--device', 'nvidia.com/gpu=' + uuid]
                cdi_nodes.extend(node.get('hostPath') or node['path'] for edit in edits
                                 for node in (edit.get('deviceNodes') or []))
                bindings.append(edits)
            else:
                info = _json([engine, 'info', '--format', '{{json .}}'])
                if ('nvidia' not in (info.get('Runtimes') or {})
                        and not any(shutil.which(name) for name in ('nvidia-container-runtime-hook', 'nvidia-cdi-hook'))):
                    raise ValueError('NVIDIA GPU access needs NVIDIA Container Toolkit configured for this Docker engine. See the GPU setup guide.')
                nvidia.append(uuid)
        else:
            nodes.append(row['device'])
            if row['id'].startswith('amd:'):
                nodes.append('/dev/kfd')
    groups = set()
    for node in sorted(set(nodes + cdi_nodes)):
        try:
            details = os.stat(node)
        except OSError as error:
            raise ValueError(f'GPU device {node} is unavailable: {error}. Check the host GPU driver.') from error
        if not stat.S_ISCHR(details.st_mode) or not os.access(node, os.R_OK | os.W_OK):
            raise ValueError(f'GPU device {node} is not readable and writable by your host user. Configure its render/video group access, sign in again, then retry. Factory does not change device permissions.')
        if node in nodes:
            args += ['--device', node + ':' + node + ':rw']
        world_rw = stat.S_IROTH | stat.S_IWOTH
        bindings.append([node, details.st_rdev])
        if (engine == 'docker' and details.st_mode & world_rw != world_rw
                and details.st_gid not in {*os.getgroups(), os.getgid()}):
            raise ValueError(f'Docker GPU device {node} needs your host user in its render/video group. '
                             'Host ACL access alone is not preserved by Docker device mappings. Sign in again after configuring group access.')
        if (details.st_uid != os.getuid() and details.st_mode & world_rw != world_rw
                and details.st_gid in {*os.getgroups(), os.getgid()}):
            groups.add(details.st_gid)
    if groups:
        if engine == 'podman':
            if host.get('ociRuntime', {}).get('name') != 'crun':
                raise ValueError('Rootless GPU group access needs Podman’s crun runtime. Select crun on the host before retrying.')
            args += ['--group-add', 'keep-groups']
        else:
            for group in sorted(groups):
                args += ['--group-add', str(group)]
    if nvidia:
        # Docker parses a single CSV device request; quote a multi-UUID value.
        args += ['--gpus', '"device=' + ','.join(nvidia) + '"',
                 '--env', 'NVIDIA_DRIVER_CAPABILITIES=compute,utility,graphics']
    binding = hashlib.sha256(json.dumps([selection(config.get('gpus')), args, bindings], sort_keys=True).encode()).hexdigest()
    return args, binding


def check_existing(current, binding):
    """A stopped container retains the device mappings resolved at creation."""
    if binding and not current['State']['Running'] and current['Config'].get('Labels', {}).get(BINDING_LABEL) != binding:
        raise ValueError('GPU device mappings changed since this sandbox was created. '
                         'Review GPU access in Resources and recreate the sandbox before starting it. '
                         'The existing container and your work were kept.')


def validate(config):
    arguments(config)
    return selection(config.get('gpus'))

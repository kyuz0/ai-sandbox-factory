"""Scratch VM settings and host resource admission. No hypervisor imports here."""
from . import host_platform
from .containers.dev.shared.request_contract import (LIFECYCLE as ACTIONS, MAX_PORTS, RESERVED,
    SCRATCH_MINIMUM, check_scratch_size, scratch_ports as ports)

SIZE = tuple(SCRATCH_MINIMUM)
GIB = 1024 ** 3
WEB_PORT = 3129  # Loopback only, inside the sandbox gateway.


def defaults():
    cpu, ram, _ = host_platform.scratch_capacity()
    small = cpu < 4 or ram < 16
    return dict(enabled=False, allow=[], cpus=1 if small else 2, memory_gib=2, disk_gib=12 if small else 16,
                internet=True, ports=[], auto_network=False)


def normalize(value):
    result = defaults()
    if not isinstance(value, dict) or set(value) - result.keys():
        raise ValueError('Unknown scratch VM setting. Use the supported lifecycle, size and network controls.')
    # Policies saved before the on/off switch were explicit grants.
    result.update({'enabled': True, **value})
    allow = result['allow']
    if (not isinstance(allow, list) or any(action not in ACTIONS for action in allow)
            or len(allow) != len(set(allow))):
        raise ValueError('Choose each scratch VM action at most once from ' + ', '.join(ACTIONS) + '.')
    result['allow'] = [a for a in ACTIONS if a in allow]
    for key in ('enabled', 'internet', 'auto_network'):
        if type(result[key]) is not bool:
            raise ValueError(f'Scratch VM {key} must be a boolean.')
    result['ports'] = ports(result['ports'])
    check_scratch_size(result)
    return result


def enabled(config):
    value = config.get('scratch_vm')
    return isinstance(value, dict) and value.get('enabled', True) is True


def policy(config):
    return normalize(config['scratch_vm']) if 'scratch_vm' in config else defaults()


def shape(value):
    return {key: value[key] for key in SIZE}


def dimensions(value):
    return f"{value['cpus']} vCPU · {value['memory_gib']} GiB RAM · {value['disk_gib']} GiB disk"


def connectivity(value):
    web = 'Internet follows sandbox rules' if value['internet'] else 'Internet off'
    ports = ', '.join(f'workspace:{port}' for port in value['ports'])
    access = f' The VM can connect to {ports}.' if ports else ''
    return f'{web}.{access}'


def summary(value):
    p = normalize(value)
    if not p['enabled']:
        return ['Scratch VM off.']
    actions = [*p['allow']]
    if p['auto_network']:
        actions.append('change connections within the limits you set')
    permissions = 'Allowed without asking: ' + ', '.join(actions) if actions else 'Ask before each VM action.'
    lines = [permissions, dimensions(p), connectivity(p)]
    if {'reset', 'delete'}.intersection(p['allow']):
        lines.append('The agent may erase all files on the scratch VM without another approval.')
    return lines


def admit(path, size, others=(), *, allocate=True, running=True, growth=False):
    cpu, memory, available = host_platform.scratch_capacity()
    if not cpu or not memory:
        raise ValueError('Cannot determine host CPU or memory capacity. Run ai-sandbox-factory scratch doctor.')
    if cpu < 2 or memory < 8:
        raise ValueError('Scratch VMs need at least two available CPUs and 8 GiB host memory.')
    vcpus = size['cpus'] + sum(row['cpus'] for row in others)
    ram = size['memory_gib'] + sum(row['memory_gib'] for row in others)
    if vcpus > cpu // 2 or ram > memory // 2:
        raise ValueError(f'Scratch VMs together may use up to {cpu // 2} CPUs and {memory // 2} GiB RAM.')
    if running and available < size['memory_gib'] + 4.5 + sum(row.get('starting', 0) for row in others):
        raise ValueError('Leave at least 4 GiB available memory after starting the scratch VM.')
    # The image cache, export and writable disk coexist during first boot.
    required = 16 + sum(row.get('staging', 0) for row in others)
    if allocate or growth:
        required += size['disk_gib'] + (4 if allocate else 0)
    if host_platform.scratch_driver().free_disk_bytes(path) < required * GIB:
        raise ValueError(f'The scratch VM needs {required} GiB free including host reserves.')

"""One host-owned scratch slot per sandbox. All clients share the same plans."""
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import time
from typing import Protocol

from . import activity, host_platform, manager_store, operation_locks, scratch_policy as rules
from .scratch_policy import ACTIONS, normalize, policy, summary


class Driver(Protocol):
    """Trusted host boundary. Only Factory chooses the image, paths and generation."""

    def capacity(self): ...
    def free_disk_bytes(self, state: Path) -> int: ...
    def host_addresses(self) -> list[str]: ...
    def doctor(self, *, probe): ...
    def inspect(self, state, generation): ...
    def ssh_target(self, state, config, generation, network) -> str: ...
    def prepare(self, state, config, generation, size): ...
    def boot(self, state, config, generation, size, network, *, fresh): ...
    def connect(self, state, config, generation, network): ...
    def disconnect(self, state, generation): ...
    def stop(self, state, generation): ...
    def remove(self, state, generation, *, staged=False): ...
    def removed(self, state, generation): ...
    def resize(self, state, generation, size): ...


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _config(state):
    from .operations import Service
    config = Service(state.parent).config(state.name)
    if config.get('name') != state.name or state.is_symlink():
        raise ValueError('The scratch VM must belong to this saved sandbox.')
    return config


def _slot(state):
    try:
        record = json.loads((state / 'scratch/slot.json').read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(record, dict):
        raise ValueError('Cannot read the saved scratch VM state. Check scratch/slot.json.')
    if record.get('instance') != manager_store.sandbox_instance(state):
        raise ValueError('Scratch VM belongs to a different sandbox instance.')
    return record


def present(state):
    return bool(_slot(Path(state)).get('generation'))


def mounts(config, state):
    """Prepare a stable SSH-only endpoint. Creating a workspace never boots a VM."""
    if not rules.enabled(config) or not host_platform.scratch_supported():
        return []
    client = manager_store.private_directory(state / 'scratch-client')
    include = state / 'scratch-ssh.conf'
    if not include.exists():
        include.write_text('Include /run/factory-scratch/config\n')
    return ['-v', f'{client}:/run/factory-scratch:ro',
            '-v', f'{include}:/etc/ssh/ssh_config.d/05-factory-scratch.conf:ro']


def started(config, state):
    if not rules.enabled(config) and not present(state):
        return
    from . import scratch_dispatch
    reconnect(config, state)
    if (state / 'settings-requests/enrollment.json').is_file():
        scratch_dispatch.ensure(config, state)


def check_parent_stop(state):
    if _slot(state).get('pending'):
        raise ValueError('Recover the interrupted scratch VM operation before stopping or deleting this sandbox.')


def parent_stop(config, state, *, delete=False):
    from . import scratch_dispatch
    check_parent_stop(state)
    if present(state):
        if delete:
            print('Deleting the scratch VM and its private disk.', flush=True)
            execute(state, plan(state, 'delete'))
        elif status(state)['state'] != 'stopped':
            execute(state, plan(state, 'stop'))
        else:
            # A guest may have shut itself down before its relays did.
            host_platform.scratch_driver().stop(state, _slot(state)['generation'])
            _release(state)
    scratch_dispatch.pause(config, state)


def _store(state, record):
    path = state / 'scratch'
    manager_store.private_directory(path)
    record.update(instance=manager_store.sandbox_instance(state, create=True), serial=secrets.token_hex(16))
    manager_store.atomic_json(path / 'slot.json', record)


def _paths(record, p):
    restricted = record.get('network', {})
    return dict(internet=p['internet'] and restricted.get('internet', True),
                ports=sorted(set(p['ports']) & set(restricted.get('ports', p['ports']))))


def _version(state, record, config):
    text = (state / 'allowlist.txt').read_text() if (state / 'allowlist.txt').exists() else ''
    # Status is also published during creation. Only the creating manager
    # may assign its instance marker, and doing so must not invalidate status.
    directory = state.stat()
    return _digest([str(state.resolve()), directory.st_dev, directory.st_ino, activity.load(state)['created'],
                    config['engine'], policy(config), config.get('network'), config.get('website_groups'), text, record])


def inventory(root):
    """Read only provisioned or interrupted slots, on explicit request."""
    from .sandbox_options import SANDBOX_NAME
    rows = []
    for path in sorted(Path(root).glob('*/scratch/slot.json')):
        state = path.parent.parent
        name = state.name
        if not SANDBOX_NAME.fullmatch(name) or state.is_symlink() or path.parent.is_symlink():
            continue
        try:
            with operation_locks.sandbox(name, 'check the scratch VM for'):
                info = status(state)
                if info['state'] != 'absent':
                    rows.append(dict(name=name, instance=manager_store.sandbox_instance(state), **info))
        except (OSError, ValueError, RuntimeError) as error:
            rows.append(dict(name=name, state='uncertain', ready=False, error=str(error)))
    return rows


def ssh(state):
    """Use the same private alias and numeric user as the workspace terminal."""
    import sys
    from . import sandbox
    if not sys.stdin.isatty():
        raise ValueError('Open an interactive terminal to connect to the scratch VM.')
    with operation_locks.sandbox(state.name, 'connect to the scratch VM for'):
        config = _config(state)
        record = _slot(state)
        if record.get('pending'):
            raise ValueError('Check the unfinished scratch VM operation before connecting.')
        if not rules.enabled(config) or not record.get('generation'):
            raise ValueError('Enable and create the scratch VM before connecting.')
        target = host_platform.scratch_driver().ssh_target(
            state, config, record['generation'], _paths(record, policy(config)))
    sandbox.run([config['engine'], 'exec', '-it', target, 'ssh', '-t', 'scratch'])


def status(state):
    state = Path(state)
    config, record = _config(state), _slot(state)
    p = policy(config)
    result = dict(state='absent', ready=False, ssh='scratch', policy=p, size=record.get('size', rules.shape(p)),
                  revision=_version(state, record, config), error='', dispatcher=False, **_paths(record, p))
    if p['enabled'] and (p['allow'] or p['auto_network']):
        from . import scratch_dispatch
        result['dispatcher'] = scratch_dispatch.running(config, state)
    if record.get('generation'):
        try:
            result.update(host_platform.scratch_driver().inspect(state, record['generation']))
            if 'connected' in result and result['connected'] != _paths(record, p):
                result.update(ready=False, **result['connected'])
                if not record.get('pending'):
                    result['error'] = 'Stop and start the VM to restore its saved connections.'
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            result.update(state='uncertain', error=str(exc))
    if record.get('pending'):
        causes = dict.fromkeys(filter(None, (record.get('error'), result['error'])))
        result.update(state='uncertain', ready=False,
                      error=' '.join([*causes, 'An operation was interrupted. Review recovery before continuing.']))
    elif record.get('error') and not result['error']:
        result['error'] = record['error']
    return result


def _network(params, p, current):
    if not params or set(params) - {'internet', 'ports'}:
        raise ValueError('A network request must change internet access or workspace ports.')
    internet = params.get('internet', current['internet'])
    ports = rules.ports(params.get('ports', current['ports']))
    if type(internet) is not bool:
        raise ValueError('Internet access must be true or false.')
    if (internet and not p['internet']) or set(ports) - set(p['ports']):
        raise ValueError('This exceeds the approved network. Review Scratch VM limits in Settings first.')
    return dict(internet=internet, ports=ports)


def _new_size(state, params, before, *, existing):
    if not params or set(params) - set(rules.SIZE):
        raise ValueError('Choose CPU, memory or disk capacity for this size request.')
    size = rules.shape(normalize({**before, **params}))
    if not existing:
        # A first-use size is a preference. Capacity is checked on creation.
        return size
    if size['disk_gib'] < before['disk_gib']:
        raise ValueError('A scratch disk cannot shrink. The existing disk has been kept.')
    rules.admit(state, size, running=False, allocate=False, growth=size['disk_gib'] > before['disk_gib'])
    return size


def validate_change(state, value):
    p = normalize(value)
    record = _slot(Path(state))
    if record.get('pending'):
        raise ValueError('Resolve the interrupted scratch VM operation first.')
    if record.get('generation') and not p['enabled']:
        raise ValueError('Delete the scratch VM in VM status and actions before turning it off. Its disk was kept.')
    if record.get('generation') and rules.shape(p) != record['size']:
        raise ValueError('Change an existing VM’s size with a reviewed scratch resize after stopping it.')
    return p


def plan(state, action, *, revision=None, **params):
    state = Path(state)
    current = status(state)
    if revision is not None and revision != current['revision']:
        raise ValueError('The scratch VM changed. Request its current status and review again.')
    p = current['policy']
    allowed = {'create': ('absent',), 'start': ('stopped',), 'stop': ('running',),
               'reset': ('running', 'stopped'), 'delete': ('running', 'stopped'),
               'network': ('running', 'stopped', 'absent'), 'resize': ('stopped', 'absent'),
               'configure': ('running', 'stopped', 'absent'), 'recover': ('uncertain',)}
    if action not in allowed or current['state'] not in allowed[action]:
        raise ValueError(f"Cannot {action} a scratch VM in state {current['state']}. Check status first.")
    if action in ('create', 'start', 'reset') or (action == 'resize' and current['state'] == 'stopped'):
        host_platform.require_scratch()
    if not p['enabled'] and action != 'configure' and current['state'] == 'absent':
        raise ValueError('Enable Scratch VM in Settings → Resources & environment and save before requesting a VM.')
    automatic = p['enabled'] and action in p['allow']
    title = 'Change VM connections' if action == 'network' else action.capitalize() + ' scratch VM'
    lines = [f'{title} for {state.name}']
    if action == 'configure':
        if set(params) != {'policy'}:
            raise ValueError('Provide only a scratch VM policy.')
        params = dict(policy=validate_change(state, params['policy']))
        if params['policy']['enabled'] != p['enabled']:
            lines.append('Turning Scratch on or off replaces the main container and interrupts running tasks. '
                         'Before first start, only settings are saved.')
        lines.extend(summary(params['policy']))
    elif action == 'network':
        params = _network(params, p, current)
        automatic = p['enabled'] and p['auto_network']
        lines.append(rules.connectivity(params))
    elif action == 'resize':
        existing = current['state'] == 'stopped'
        params = _new_size(state, params, current['size'], existing=existing)
        if not existing:
            lines[0] = f'Set the size for the first scratch VM in {state.name}. No VM will be created.'
        lines.extend(['Current: ' + rules.dimensions(current['size']), 'Requested: ' + rules.dimensions(params)])
    elif params:
        raise ValueError('This scratch VM action takes no additional settings.')
    elif action in ('create', 'start', 'reset'):
        if any(h['alias'].lower() == 'scratch' for h in _config(state).get('ssh', {}).get('hosts', [])):
            raise ValueError('Choose a different SSH connector alias before using ssh scratch.')
        if action == 'create':
            lines.extend([rules.dimensions(current['size']), rules.connectivity(current)])
        elif action == 'start':
            lines.append('The VM will start with its saved disk.')
    elif action == 'stop':
        lines.append('SSH sessions and previews will close. The VM keeps its disk.')
    if action in ('network', 'configure'):
        target = params if action == 'network' else params['policy']
        removed = sorted(set(current['ports']) - set(target['ports']))
        if removed:
            services = ', '.join(f'workspace:{port}' for port in removed)
            lines.append(f'The VM will lose access to {services}.')
    if action in ('delete', 'reset'):
        lines.insert(1, 'This permanently erases the VM disk. Your workspace and chats are kept.')
    if action == 'recover':
        record = _slot(state)
        lines.append('Check the interrupted operation, stop the guest and keep its current disk if present.')
        if record.get('staging'):
            lines.append('Remove the unfinished VM.')
        if record.get('retiring'):
            lines.append('Finish the approved reset by removing the previous disk.')
    value = dict(action=action, params=params, revision=current['revision'], automatic=automatic, summary=lines)
    return dict(value, digest=_digest(value))


def apply(state, reviewed):
    state = Path(state)
    with operation_locks.sandbox(state.name, 'manage scratch VM for'):
        return execute(state, reviewed)


def save_policy(state, config, value):
    from . import scratch_dispatch
    p = validate_change(state, value)
    record = _slot(state)
    updated = {**config, 'scratch_vm': p}
    if p == config.get('scratch_vm'):
        reconnect(config, state)
        scratch_dispatch.ensure(config, state)
        return
    reroute = record.get('generation') and _paths(record, policy(config)) != _paths(record, p)
    old_gateway = None
    if rules.enabled(config) != p['enabled']:
        from . import sandbox
        # The first gateway must reflect the saved link, including removal.
        gateway = state / 'squid.conf'
        old_gateway = gateway.read_text()
        new_gateway = sandbox.network_policy(updated, sandbox.parse_rules((state / 'allowlist.txt').read_text()))
    scratch_dispatch.pause(config, state)
    try:
        if old_gateway is not None:
            gateway.write_text(new_gateway)
        if reroute:
            disconnect(state)
        activity.save_config(state, updated)
        _store(state, record)
        if reroute:
            reconnect(updated, state)
        scratch_dispatch.ensure(updated, state)
    except Exception:
        if old_gateway is not None:
            gateway.write_text(old_gateway)
        scratch_dispatch.pause(updated, state)
        activity.save_config(state, config)
        _store(state, record)
        if reroute:
            disconnect(state)
            reconnect(config, state)
        scratch_dispatch.ensure(config, state)
        raise


def check_reconnect(config, state, *, web_only=False):
    """Check before replacing a container that the VM would need to reconnect to."""
    record = _slot(Path(state))
    if not record.get('generation'):
        return
    network = _paths(record, policy(config))
    # An interrupted network change may have switched the relay before saving.
    if web_only and not network['internet'] and record.get('pending') != 'network':
        return
    if record.get('pending'):
        raise ValueError('Recover the interrupted scratch VM operation before reconnecting the VM.')
    return record['generation'], network


def reconnect(config, state, *, web_only=False):
    target = check_reconnect(config, state, web_only=web_only)
    if target:
        gen, network = target
        driver = host_platform.scratch_driver()
        if driver.inspect(state, gen)['state'] == 'running':
            driver.connect(state, config, gen, network)


def disconnect(state):
    if present(state):
        host_platform.scratch_driver().disconnect(state, _slot(state)['generation'])


def _reserve(state, size, *, allocate):
    directory = host_platform.private_runtime_dir() / 'scratch-capacity'
    manager_store.private_directory(directory)
    own = directory / _digest(str(state.resolve()))
    rows = []
    for entry in directory.glob('*.json'):
        if entry != own.with_suffix('.json'):
            rows.append(json.loads(entry.read_text()))
    rules.admit(state, size, rows, allocate=allocate)
    manager_store.atomic_json(own.with_suffix('.json'), dict(size, starting=size['memory_gib'],
                              staging=size['disk_gib'] + 4 if allocate else 0))


def _running(state, size):
    key = _digest(str(state.resolve()))
    manager_store.atomic_json(host_platform.private_runtime_dir() / 'scratch-capacity' / (key + '.json'), size)


def _release(state):
    key = _digest(str(state.resolve()))
    (host_platform.private_runtime_dir() / 'scratch-capacity' / (key + '.json')).unlink(missing_ok=True)


def _check_churn(state):
    """Bound delegated disk creation across requests, including delete/create."""
    path = host_platform.private_runtime_dir() / 'scratch-creations.json'
    now = time.time()
    key = _digest(str(state.resolve()))
    history = json.loads(path.read_text()) if path.exists() else []
    recent = [(stamp, slot) for stamp, slot in history if stamp > now - 60]
    same = [row for row in recent if row[1] == key]
    for window, limit in ((same, 3), (recent, 8)):
        if len(window) >= limit:
            raise ValueError(f'Too many scratch creations. Try again in {int(window[0][0] + 60 - now) + 1} seconds.')
    manager_store.atomic_json(path, recent + [(now, key)])


def _transition(state, config, record, action, params, *, delegated):
    driver: Driver = host_platform.scratch_driver()
    gen = record.get('generation')
    size = record.get('size', rules.shape(policy(config)))
    paths = _paths(record, policy(config))
    if action in ('create', 'reset', 'start'):
        with operation_locks.scratch_admission():
            if delegated and action != 'start':
                _check_churn(state)
            _reserve(state, size, allocate=action != 'start')
    if action in ('create', 'reset'):
        new = secrets.token_hex(16)
        record['staging'] = new
        _store(state, record)
        driver.prepare(state, config, new, size)
        if gen:
            driver.stop(state, gen)
        driver.boot(state, config, new, size, paths, fresh=True)
        record.update(generation=new, size=size)
        del record['staging']
        if gen:
            record['retiring'] = gen
        # A usable SSH client must never refer to a disposable staging disk.
        _store(state, record)
        driver.connect(state, config, new, paths)
        if gen:
            driver.remove(state, gen)
            del record['retiring']
    elif action == 'start':
        driver.boot(state, config, gen, size, paths, fresh=False)
    elif action in ('stop', 'delete'):
        driver.stop(state, gen)
        if action == 'delete':
            record['deleting'] = gen
            _store(state, record)
            driver.remove(state, gen)
            record.pop('deleting')
            record.pop('generation')
            record.pop('size')
        _release(state)
    elif action == 'network':
        if gen and driver.inspect(state, gen)['state'] == 'running':
            driver.disconnect(state, gen)
            driver.connect(state, config, gen, params)
        record['network'] = params
    elif action == 'resize':
        with operation_locks.scratch_admission():
            rules.admit(state, params, allocate=False, running=False, growth=params['disk_gib'] > size['disk_gib'])
            driver.resize(state, gen, params)
        record['size'] = params
        activity.save_config(state, {**config, 'scratch_vm': {**policy(config), **params}})
    if action in ('create', 'start', 'reset'):
        _running(state, size)


def _reconcile(state, record):
    driver = host_platform.scratch_driver()
    if deleting := record.get('deleting'):
        if deleting != record.get('generation'):
            raise ValueError('The interrupted deletion belongs to another scratch VM.')
        # An interrupted delete never authorizes a second attempt. Only
        # finish metadata cleanup if the driver confirms the disk is gone.
        if driver.removed(state, deleting):
            driver.remove(state, deleting, staged=True)
            record.pop('generation')
            record.pop('size')
        record.pop('deleting')
    if record.get('staging'):
        # Only a new, uncommitted generation can be discarded. Never delete
        # the previous disk when the caller lost a reply.
        driver.remove(state, record['staging'], staged=True)
        del record['staging']
    if record.get('retiring'):
        driver.remove(state, record['retiring'], staged=True)
        del record['retiring']
    if record.get('generation'):
        details = driver.inspect(state, record['generation'])
        driver.stop(state, record['generation'])
        if details.get('size'):
            record['size'] = details['size']
            config = _config(state)
            if rules.shape(policy(config)) != record['size']:
                activity.save_config(state, {**config, 'scratch_vm': {**policy(config), **record['size']}})
    _release(state)


def execute(state, reviewed, *, delegated=False):
    """Run only after taking the parent's lifecycle lock. Never trust a client plan."""
    state = Path(state)
    canonical = plan(state, reviewed['action'], revision=reviewed['revision'], **reviewed['params'])
    if _digest(canonical) != _digest(reviewed) or (delegated and not canonical['automatic']):
        raise ValueError('The approved scratch VM operation changed. Review it again.')
    action = canonical['action']
    config = _config(state)
    if action == 'resize' and not present(state):
        save_policy(state, config, {**policy(config), **canonical['params']})
    elif action == 'configure':
        from . import sandbox
        selected = canonical['params']['policy']
        if selected['enabled'] != rules.enabled(config):
            sandbox.apply_settings(config, state, {'scratch_vm': selected})
        else:
            save_policy(state, config, selected)
    else:
        record = _slot(state)
        record.pop('error', None)
        record['pending'] = action
        _store(state, record)
        try:
            if action == 'recover':
                _reconcile(state, record)
            else:
                _transition(state, config, record, action, canonical['params'], delegated=delegated)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            record['error'] = str(exc)[:500]
            if record.get('staging'):
                try:
                    host_platform.scratch_driver().remove(state, record['staging'], staged=True)
                    del record['staging']
                except (OSError, ValueError, subprocess.SubprocessError):
                    pass
            if not (record.get('staging') or record.get('retiring') or record.get('deleting')
                    or action in ('recover', 'resize', 'network') or action == 'create' and record.get('generation')):
                record.pop('pending', None)
                if not record.get('generation'):
                    _release(state)
                elif action in ('start', 'reset'):
                    try:
                        info = host_platform.scratch_driver().inspect(state, record['generation'])
                        if info['state'] == 'stopped':
                            _release(state)
                        elif info['state'] == 'running':
                            _running(state, info['size'])
                    except (OSError, ValueError, subprocess.SubprocessError):
                        record['pending'] = action
            _store(state, record)
            from . import scratch_dispatch
            try:
                scratch_dispatch.publish(_config(state), state)
            except (OSError, ValueError, subprocess.SubprocessError) as publication:
                exc.add_note(f'Cannot refresh scratch request status: {publication}')
            raise
        record.pop('pending', None)
        _store(state, record)
    from . import scratch_dispatch
    scratch_dispatch.publish(_config(state), state)
    return status(state)

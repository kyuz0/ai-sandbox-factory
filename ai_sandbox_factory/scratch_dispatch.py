"""Consume enrolled scratch requests on the host. The receiver cannot run a VM."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from . import host_platform, operation_locks, request_access, scratch_policy
from .containers.dev.shared import request_contract as contract


def _revision(enrollment, slot):
    return contract.digest([enrollment['root'], enrollment['instance'], enrollment['scratch_epoch'], slot])


def _eligible(state, value):
    return bool(value and value.get('committed') and value.get('scratch_epoch') and not value.get('disabled')
                and contract.SCRATCH.intersection(value.get('capabilities', ()))
                and request_access.registration_confirmed(state))


def publish(config, state):
    """Only public guest facts go to the read-only agent runtime directory."""
    from . import scratch
    path = request_access.runtime(state, config) / 'scratch-status.json'
    try:
        # A failed helper probe or unconfirmed registration is optional for
        # normal workspace startup. It cannot confer scratch authority.
        enrollment = request_access.enrollment(config, state)
    except (OSError, ValueError):
        enrollment = None
    if not scratch_policy.enabled(config) or not _eligible(state, enrollment):
        pause(config, state)
        return
    status = scratch.status(state)
    public = {key: status[key] for key in ('state', 'ready', 'internet', 'ports', 'size') if key in status}
    public.update(revision=_revision(enrollment, status['revision']), policy=scratch_policy.policy(config))
    if public.get('ready'):
        public['ssh'] = 'scratch'
    from . import primary_workspace
    selected = config.get('options', {})
    guidance = []
    if public['state'] == 'absent':
        guidance.append('When asked, submit scratch_vm create with this revision. Use defaults for routine tasks. '
                        'If size or access looks insufficient, explain why and ask for the change. '
                        'For a different size, request scratch_size before creation and recheck status after owner approval.')
    elif public['state'] in ('running', 'stopped'):
        guidance.append('If resources are insufficient, explain the need and request scratch_size for the stopped VM '
                        'with a fresh revision. Owner review required. Disk can only grow.')
    guidance.append('Ports: VM access to workspace services only. Web inherits sandbox rules.')
    agent = primary_workspace.agent(config)
    if agent == 'pi' and selected.get('inner_sandbox', True):
        guidance.append('SSH needs an approval mode.' if selected.get('approval') == 'off' else
                        'Use bash_escalate directly for SSH, transfers and preview.')
    provider = host_platform.scratch_provider()
    guest = f' ({provider.guest})' if provider and provider.guest else ''
    guidance.append(f'When ready use ssh scratch{guest}. Transfer files with scp -O.')
    if agent == 'hermes' or selected.get('browser', True):
        guidance.append('To show a VM site, run /run/factory-scratch/preview 8080 in the main sandbox '
                        '(use the site’s VM port). No manual tunnels.')
        if agent == 'hermes':
            guidance.append('Sandbox-only URL for browser_exec. If available, use desktop_preview open on a '
                            'screenshot file labeled snapshot, never the URL.')
        elif agent == 'pi':
            guidance.append('Open the returned URL with browser, verify the site and focus the app tab. '
                            'Share only the link from browser_viewer.')
        else:
            guidance.append('Open URL with the Factory browser and share its live viewer link.')
    public['guidance'] = ' '.join(guidance)
    request_access._write(path, public)
    return enrollment


def plan(state, enrollment, change):
    """Resolve the public revision only against the authenticated current slot."""
    from . import scratch
    if not _eligible(state, enrollment) or change['type'] not in enrollment['capabilities']:
        raise ValueError('Scratch VM requests are unavailable. Review Container updates and reopen the sandbox.')
    fields = {k: v for k, v in change.items() if k not in ('type', 'revision')}
    action = ('network' if change['type'] == contract.SCRATCH_NETWORK else
              'resize' if change['type'] == contract.SCRATCH_SIZE else fields.pop('action'))
    reviewed = scratch.plan(state, action, **fields)
    if _revision(enrollment, reviewed['revision']) != change['revision']:
        raise ValueError('The scratch VM or its permissions changed. Cancel this request and check status again.')
    return reviewed


def _marker(state):
    return Path(state) / 'settings-requests/scratch-dispatch.json'


def _lock(key):
    return host_platform.private_runtime_dir() / ('scratch-dispatch-' + key + '.lock')


def running(config, state):
    if not _marker(state).is_file():
        return False
    path = _lock(request_access.identity(config, Path(state).parent))
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def allowed(config, state, enrollment, vm):
    """Revalidate delegation and the actual workspace under lifecycle ownership."""
    from . import sandbox
    policy = scratch_policy.policy(config)
    if (not policy['enabled'] or not vm['automatic'] or not _eligible(state, enrollment) or not _marker(state).is_file()
            or not (vm['action'] in policy['allow'] or vm['action'] == 'network' and policy['auto_network'])):
        return False
    marker = contract.loads(_marker(state).read_bytes())
    if (marker['instance'] != enrollment['instance'] or marker['epoch'] != enrollment['scratch_epoch']
            or marker['key'] != enrollment['root']):
        return False
    workspace = sandbox.inspect(config, sandbox.names(config)[0]) or {}
    return bool(workspace.get('State', {}).get('Running') and marker['workspace'] == workspace.get('Id'))


def execute(state, binding, vm):
    """One already claimed request, in the existing settings worker."""
    from . import scratch
    with operation_locks.sandbox(state.name, 'apply the scratch VM request for'):
        config = json.loads((state / 'config.json').read_text())
        enrollment = request_access.enrollment(config, state)
        if not _eligible(state, enrollment) or enrollment['instance'] != binding['instance']:
            raise ValueError('The scratch VM request belongs to a different enrollment.')
        current = request_access.control(config, state.parent,
            {'operation': 'get', 'instance': binding['instance'], 'id': binding['id']})
        if (not current or current['state'] != 'applying' or current.get('job_id') != binding['job']
                or current['id'] != binding['id'] or contract.digest(current['request']) != binding['hash']):
            raise ValueError('The approved scratch VM request is no longer claimed by this job.')
        change, = contract.intents(contract.validate(current['request']))
        if change['type'] not in contract.SCRATCH or plan(state, enrollment, change) != vm:
            raise ValueError('The scratch VM operation changed after approval. Review the current slot.')
        receipt = contract.loads((request_access.directory(state) / 'job.json').read_bytes())
        if receipt.get('delegated') and not allowed(config, state, enrollment, vm):
            raise ValueError('The workspace or its delegated scratch VM permissions changed.')
        scratch.execute(state, vm, delegated=bool(receipt.get('delegated')))


def pause(config, state):
    """The host closes delegation before parent stop or replacement."""
    _marker(state).unlink(missing_ok=True)
    (request_access.runtime(state, config) / 'scratch-status.json').unlink(missing_ok=True)


def ensure(config, state):
    """Subscribe once per root and engine when a running workspace delegates."""
    from . import sandbox
    state = Path(state)
    enrollment = publish(config, state)
    if not enrollment:
        return
    policy = scratch_policy.policy(config)
    if not (policy['allow'] or policy['auto_network']):
        _marker(state).unlink(missing_ok=True)
        return
    workspace = sandbox.inspect(config, sandbox.names(config)[0]) or {}
    if not workspace.get('State', {}).get('Running') or not workspace.get('Id'):
        pause(config, state)
        return
    key = request_access.identity(config, state.parent)
    with operation_locks.request_receiver(key):
        request_access._write(_marker(state), {'key': key, 'workspace': workspace['Id'],
            'instance': enrollment['instance'], 'epoch': enrollment['scratch_epoch']})
        with os.fdopen(os.open(_lock(key), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'rb') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            # Only the dispatcher lock survives launch. No lifecycle or job lock.
            child = subprocess.Popen(host_platform.python_command('ai_sandbox_factory.scratch_dispatch',
                str(state.parent.resolve()), config['engine'], str(lock.fileno())), start_new_session=True,
                pass_fds=(lock.fileno(),), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            host_platform.reap_background(child)


def _enrolled(root, key):
    for path in root.glob('*/settings-requests/scratch-dispatch.json'):
        try:
            row = contract.loads(path.read_bytes())
            if row.get('key') == key and isinstance(row.get('instance'), str):
                yield path.parent.parent.name, row['instance']
        except (OSError, ValueError):
            continue


def watch(root, engine, fd):
    from . import operations, request_feed, settings_requests
    os.set_inheritable(fd, False)
    key = request_access.identity({'engine': engine}, root)
    service = operations.Service(root)
    requests = settings_requests.Requests(service)
    feed = request_feed.Watch({'engine': engine}, root)
    observed = {}
    try:
        while True:
            states = dict(_enrolled(root, key))
            if not states:
                # A concurrent ensure either sees this subscriber or launches a new one.
                with operation_locks.request_receiver(key):
                    if not any(_enrolled(root, key)):
                        os.close(fd)
                        return
                continue
            for name, instance in states.items():
                row = feed.snapshot(instance)
                if (row.get('state') != 'pending' or row.get('intent') not in (contract.SCRATCH_VM, contract.SCRATCH_NETWORK)
                        or observed.get(instance) == row.get('id')):
                    continue
                try:
                    requests.dispatch(name, instance, row['id'])
                except operation_locks.LockBusy:
                    continue
                except (OSError, ValueError, subprocess.SubprocessError):
                    # An uncertain dispatch must not trigger a retry. The ordinary
                    # request review and receipt remain available on the host.
                    pass
                observed[instance] = row['id']
            time.sleep(1)
    finally:
        feed.close()
        service.close()


if __name__ == '__main__':
    watch(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))

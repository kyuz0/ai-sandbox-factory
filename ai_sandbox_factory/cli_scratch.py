"""Host-only CLI for the same scratch actions as the managers."""
from contextlib import contextmanager, redirect_stdout
import json
import os
from pathlib import Path
import secrets
import sys
import time

from . import manager_store, scratch
from .cli_support import emit


def _allow(value):
    return {'all': list(scratch.ACTIONS), 'none': []}.get(value, value.split(','))


def creation_policy(args, saved=None):
    value = json.loads(args.scratch_vm) if getattr(args, 'scratch_vm', None) else saved or {}
    if getattr(args, 'scratch_lifecycle', None):
        value = {**scratch.normalize(value), 'enabled': True, 'allow': _allow(args.scratch_lifecycle)}
    return scratch.normalize(value)


def register(sub):
    actions = sub.add_parser('scratch', help='Manage the sandbox’s private scratch VM').add_subparsers(
        required=True, dest='action')
    listing = actions.add_parser('list', help='List scratch VMs by parent sandbox')
    listing.add_argument('--json', action='store_true')
    listing.set_defaults(cli_handler=run)
    shell = actions.add_parser('ssh', help='Open a root shell in a running scratch VM')
    shell.add_argument('name', help='Parent sandbox name')
    shell.set_defaults(cli_handler=run)
    doctor = actions.add_parser('doctor', help='Check the host Scratch VM provider without installing anything')
    doctor.add_argument('--json', action='store_true')
    doctor.set_defaults(cli_handler=run)
    for action in ('status', 'configure', 'apply', 'resize', 'network', 'recover', *scratch.ACTIONS):
        p = actions.add_parser(action)
        p.set_defaults(cli_handler=run)
        p.add_argument('name')
        p.add_argument('--json', action='store_true')
        if action in ('status', 'apply'):
            if action == 'apply':
                p.add_argument('--review', required=True)
            continue
        p.add_argument('--preview', action='store_true', help='Save the exact operation for review')
        if action == 'configure':
            p.add_argument('--enabled', choices=('on', 'off'), help='Enable or disable the private VM link')
            p.add_argument('--allow', help='all, none, or comma-separated lifecycle actions')
            p.add_argument('--network-requests', choices=('within-limits', 'ask'))
        if action in ('configure', 'resize'):
            for key in ('cpus', 'memory-gib', 'disk-gib'):
                p.add_argument('--' + key, type=int)
        if action in ('configure', 'network'):
            p.add_argument('--internet', choices=('gateway', 'off'))
            ports = p.add_mutually_exclusive_group()
            ports.add_argument('--service', action='append', metavar='workspace:PORT')
            ports.add_argument('--clear-services', action='store_true')


def _params(args, state):
    fields = {k: v for k, v in vars(args).items() if k in ('cpus', 'memory_gib', 'disk_gib') and v is not None}
    if getattr(args, 'internet', None):
        fields['internet'] = args.internet == 'gateway'
    if getattr(args, 'clear_services', False):
        fields['ports'] = []
    if getattr(args, 'service', None):
        if any(not s.startswith('workspace:') or not s[10:].isdecimal() for s in args.service):
            raise ValueError('Use --service workspace:PORT.')
        fields['ports'] = [int(s[10:]) for s in args.service]
    if args.action == 'configure':
        fields['enabled'] = args.enabled != 'off'
        if args.allow is not None:
            fields['allow'] = _allow(args.allow)
        if args.network_requests:
            fields['auto_network'] = args.network_requests == 'within-limits'
        return {'policy': {**scratch.status(state)['policy'], **fields}}
    return fields


@contextmanager
def _progress():
    """Keep engine subprocess output and Python progress off the JSON stream."""
    sys.stdout.flush()
    saved = os.dup(1)
    try:
        os.dup2(2, 1)
        with redirect_stdout(sys.stderr):
            yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


def _command(args, action, *options):
    from .cli_recipes import Recipe, Step
    step = Step(('scratch', action, args.name, *options))
    return Recipe('', (step,), args.state_dir).render(width=10000).strip()


def _show_status(args, result):
    if args.json:
        return emit(args, result)
    if result['state'] == 'absent':
        return emit(args, result['error'] or ('No scratch VM.' if result['policy']['enabled'] else 'Scratch VM is off.'))
    print(args.name, result['state'], scratch.rules.dimensions(result['size']), sep='  ')
    if result['error']:
        print(result['error'])
    else:
        print(scratch.rules.connectivity(result))
        if result['ready']:
            print(_command(args, 'ssh'))


def run(args):
    if args.action == 'doctor':
        from . import host_platform
        report = host_platform.scratch_doctor()
        heading = report['provider'] or 'Scratch VM'
        status = report['status'].replace('_', ' ')
        message = '\n'.join([f"{heading} on {report['system']} ({report['architecture']}): {status}",
                             *report['issues'], report['docs']])
        emit(args, report if args.json else message)
        if not report['ready']:
            raise SystemExit(1)
        return
    from .cli_management import service
    root = Path(service(args).state)
    if args.action == 'list':
        rows = scratch.inventory(root)
        if args.json:
            return emit(args, rows)
        for row in rows:
            detail = row.get('error') or scratch.rules.dimensions(row['size']) + ' · ' + scratch.rules.connectivity(row)
            print(row['name'], row['state'], detail, sep='  ')
        if not rows:
            print('No scratch VMs.')
        return
    state = root / args.name
    if args.action == 'ssh':
        return scratch.ssh(state)
    if args.action == 'status':
        return _show_status(args, scratch.status(state))
    path = state / 'scratch' / 'cli-review.json'
    if args.action == 'apply':
        try:
            item = json.loads(path.read_text())
            if item['id'] != args.review or item['expires'] < time.time():
                raise ValueError('The scratch review expired or was replaced. Preview the operation again.')
            reviewed = item['plan']
        except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError) as error:
            raise ValueError('Cannot read the saved VM review. Preview the operation again.') from error
    else:
        reviewed = scratch.plan(state, args.action, **_params(args, state))
        if args.preview or args.action in ('delete', 'reset', 'resize', 'configure', 'recover'):
            token = secrets.token_hex(16)
            manager_store.private_directory(path.parent)
            manager_store.atomic_json(path, dict(id=token, plan=reviewed, expires=time.time() + 900))
            command = _command(args, 'apply', '--review', token)
            if args.json:
                return emit(args, dict(review=token, summary=reviewed['summary'], next=command))
            return emit(args, '\n'.join([*reviewed['summary'], '', 'To apply this change, run', command]))
    with _progress():
        result = scratch.apply(state, reviewed)
    _show_status(args, result)

"""Read-only, bounded sandbox activity shared by all clients."""
from collections import defaultdict
from datetime import datetime, timezone
from itertools import chain
import heapq
import json
import os
import stat
import subprocess

from . import activity, host_platform, request_access, sandbox
from .containers.proxy.network_events import GAP, MAX_BYTES, RECORD
from .sandbox_options import SANDBOX_NAME

OUTCOMES = {
    'lifecycle': activity.LIFECYCLE,
    'network': ('allowed', 'blocked', 'error', 'unknown'),
    'permission': ('pending', 'applying', 'applied', 'already_satisfied', 'rejected',
                   'cancelled', 'failed', 'interrupted'),
}
PAGE_SIZE = 25
ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def connection(line):
    match = RECORD.fullmatch(line)
    if not match:
        raise ValueError('Malformed network record')
    stamp, method, host, port, result, status = (field.decode('ascii') for field in match.groups())
    timestamp = datetime.fromtimestamp(float(stamp), timezone.utc).isoformat(timespec='milliseconds')
    code = int(status)
    if result in ('TCP_DENIED', 'TCP_DENIED_REPLY'):
        outcome = 'blocked'
    elif code >= 400 or code == 0:
        outcome = 'error'
    elif 200 <= code < 400:
        outcome = 'allowed'
    else:
        outcome = 'unknown'
    if ':' in host:
        host = '[' + host.strip('[]') + ']'
    return dict(time=timestamp, type='network', target=f'{host}:{port}', outcome=outcome,
                method=method, status=code, result=result)


def network_files(directory):
    # A rotation replaces previous with current. Never count either file twice.
    for _ in range(3):
        data = []
        missing = []
        for name in ('previous', 'current'):
            try:
                with activity.private_file(directory / name) as stream:
                    raw = stream.read(MAX_BYTES + 1)
                    if len(raw) > MAX_BYTES:
                        raise ValueError('Oversized activity file')
                    data.append((name, os.fstat(stream.fileno()), raw))
            except FileNotFoundError:
                missing.append(directory / name)
        try:
            if (not any(path.exists() for path in missing)
                    and all(os.path.samestat(info, (directory / name).lstat()) for name, info, _ in data)):
                return [raw for _, _, raw in data]
        except FileNotFoundError:
            continue
    raise ValueError('Network records changed during rotation. Refresh to try again.')


def network(state, config):
    directory = state / 'activity' / 'network'
    for path in (directory.parent, directory):
        try:
            info = path.lstat()
        except FileNotFoundError:
            break
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or path == directory and info.st_mode & 0o077):
            raise ValueError('Unsafe network directory')
    files = network_files(directory)
    notes = []
    interrupted = False
    if files:
        notes.append('Retained gateway records do not confirm that recording is active now.')
    direct = sandbox.network_mode(config) == 'unrestricted'
    if direct:
        notes.append(('Local model and speech gateway only. ' if config.get('local_model_gateway') else '')
                     + 'Direct connections aren’t recorded.')
    if sandbox.needs_gateway(config) and not files:
        notes.append('No gateway records available. Check Start and Container updates.')
    rows = []
    for raw in files:
        for line in raw.splitlines(keepends=True):
            if line == GAP or not line.endswith(b'\n'):
                interrupted = True
                note = 'Recording was interrupted. Some network activity may be missing.'
                if note not in notes:
                    notes.append(note)
            else:
                try:
                    rows.append(connection(line[:-1]))
                except (OverflowError, OSError, ValueError) as exc:
                    raise ValueError('Invalid network record') from exc
    return rows, notes, direct, interrupted


def permission(row):
    outcome = row['state']
    if outcome not in OUTCOMES['permission']:
        raise ValueError('Unknown permission outcome')
    for key in ('created_at', 'updated_at', 'claimed_at'):
        if key in row and datetime.fromisoformat(row[key]).tzinfo is None:
            raise ValueError('Permission timestamp requires a timezone')
    if not isinstance(row['target'], str) or not isinstance(row['id'], str):
        raise ValueError('Invalid permission record')
    return dict(time=row.get('updated_at', row['created_at']), type='permission',
                target=row['target'], outcome=outcome, request_id=row['id'],
                requested=row['created_at'], approved=row.get('claimed_at'))


def identities(root):
    """Pin reads to an existing directory. Never create a manager identity on read."""
    result = {}
    if root.is_dir():
        for path in sorted(root.iterdir()):
            if not SANDBOX_NAME.fullmatch(path.name):
                continue
            try:
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode) and (path / 'config.json').is_file():
                    result[path.name] = f'{info.st_dev:x}-{info.st_ino:x}'
            except FileNotFoundError:
                continue
    return result


def read_sources(root, selected, kind='', *, preserve=False):
    """Yield one sandbox at a time, sharing private receiver calls across peers."""
    pending = defaultdict(list)
    for name in selected:
        state = root / name
        source = dict(name=name, rows=[], notes=[], errors=[], captured={}, interrupted=False)
        try:
            path = state / 'config.json'
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError('Unsafe configuration')
            config = json.loads(path.read_text())
            if config['name'] != name or config['engine'] not in ('podman', 'docker'):
                raise ValueError('Mismatched sandbox config')
        except ERRORS:
            source['errors'].append('Cannot read the saved configuration.')
            yield source
            continue
        if not kind or kind == 'network':
            try:
                rows, notes, source['direct'], source['interrupted'] = network(state, config)
                source['rows'] = rows
                source['notes'].extend(notes)
                source['captured']['network'] = now()
            except ERRORS:
                source['errors'].append('Cannot read network records. Check the activity files.')
        if not kind or kind == 'lifecycle':
            try:
                source['rows'].extend(dict(row, type='lifecycle') for row in activity.history(state))
                source['captured']['lifecycle'] = now()
            except ERRORS:
                source['errors'].append('Cannot read lifecycle history. Check the activity files.')
        if not kind or kind == 'permission':
            try:
                enrollment = request_access.enrollment(config, state)
                if enrollment and enrollment.get('registration_attempted', True):
                    host_platform.check_engine(config['engine'], config.get('podman_connection'), full=False)
                    key = (config['engine'], config.get('podman_connection'))
                    batch = pending[key]
                    batch.append((state, config, enrollment['instance'], source))
                    if len(batch) == 32:
                        yield from permission_batch(root, batch, preserve)
                        batch.clear()
                    continue
                if enrollment:
                    source['notes'].append('Permission requests unavailable. Start the sandbox and refresh.')
                else:
                    source['notes'].append('Factory permission requests aren’t configured.')
            except ERRORS:
                source['errors'].append('Cannot verify the permission receiver.')
        yield source
    for batch in pending.values():
        if batch:
            yield from permission_batch(root, batch, preserve)


def permission_batch(root, batch, preserve):
    _, config, _, _ = batch[0]
    try:
        if preserve and not request_access.prepare_for_delete(config, batch[0][0]):
            source = batch[0][3]
            source['notes'].append('No permission ledger remains for this sandbox.')
            yield source
            return
        receiver = request_access._owned(config, root)
        if not receiver or not receiver['State']['Running']:
            raise ValueError('Receiver unavailable')
        ids = [instance for _, _, instance, _ in batch]
        data = request_access.control(config, root, {'operation': 'history', 'instances': ids},
                                      container_id=receiver['Id'], starting=preserve)
        if (request_access._owned(config, root) or {}).get('Id') != receiver['Id']:
            raise ValueError('Receiver changed')
    except ERRORS:
        data = {}
    for state, config, instance, source in batch:
        try:
            if (request_access.enrollment(config, state) or {}).get('instance') != instance:
                raise ValueError('Enrollment changed')
            history = data[instance]
            rows = [permission(row) for row in history['rows']]
            if history['incomplete']:
                source['interrupted'] = True
                source['notes'].append('Some past permission records could not be saved.')
            source['rows'].extend(rows)
            source['captured']['permission'] = now()
        except ERRORS:
            source['errors'].append('Permission history unavailable. Check Container updates or start the sandbox and refresh.')
        yield source


def page(rows, number):
    if type(number) is not int or number < 1:
        raise ValueError('Choose a positive page number.')
    number = min(number, max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE))
    return dict(total=len(rows), page=number, page_size=PAGE_SIZE,
                rows=rows[(number - 1) * PAGE_SIZE:number * PAGE_SIZE])


def query(root, *, name='', identity='', kind='', outcome='', search='', number=1, saved=''):
    from . import activity_archive
    if (kind and kind not in OUTCOMES or outcome and outcome not in
            (OUTCOMES[kind] if kind else chain.from_iterable(OUTCOMES.values()))):
        raise ValueError('Choose a valid activity type and outcome.')
    if not isinstance(search, str) or len(search) > 512:
        raise ValueError('Enter up to 512 characters.')
    choices = {} if saved else identities(root)
    if not saved and name and (name not in choices or identity and choices[name] != identity):
        raise ValueError('Sandbox deleted or replaced. Choose a sandbox again or open Saved.')
    selected = {name: choices[name]} if name and not saved else choices
    sources = [activity_archive.load(root, saved)] if saved else read_sources(root, selected, kind)
    if type(number) is not int or number < 1:
        raise ValueError('Choose a positive page number.')
    notes, errors, rows = [], [], []
    total = direct = 0
    interrupted = False
    last_network = None
    saved_at = None
    needle = search.strip().casefold()
    for source in sources:
        label = source['name']
        if saved:
            saved_at = source['time']
        direct += int(source.get('direct', False))
        interrupted |= source['interrupted']
        notes.extend(f'{label} · {note}' for note in source['notes'])
        errors.extend(f'{label} · {error}' for error in source['errors'])
        for row in source['rows']:
            if row['type'] == 'network' and (not last_network or last_network < row['time']):
                last_network = row['time']
            if kind and row['type'] != kind or outcome and row['outcome'] != outcome:
                continue
            if needle and needle not in (label + ' ' + ' '.join(map(str, row.values()))).casefold():
                continue
            # Keep only the newest matches through the requested page.
            # The receiver returns newest first. Gateway and lifecycle append oldest first.
            order = -total if row['type'] == 'permission' else total
            item = (datetime.fromisoformat(row['time']), label, order, row)
            if len(rows) < number * PAGE_SIZE:
                heapq.heappush(rows, item)
            else:
                heapq.heappushpop(rows, item)
            total += 1
    if not saved:
        latest = identities(root)
        if any(latest.get(key) != value for key, value in selected.items()):
            raise ValueError('Sandbox deleted or replaced. Choose a sandbox again or open Saved.')
    rows.sort(reverse=True)
    result = page(rows, number)
    result['total'] = total
    result['rows'] = [dict(row, sandbox=label) for _, label, _, row in result['rows']]
    return dict(**result, sandboxes=choices, notes=notes, errors=errors, last_network=last_network,
                direct=direct, selected=len(selected), saved_at=saved_at, interrupted=interrupted,
                read_at=now(), outcomes=OUTCOMES)


def display(data):
    lines = [*data['errors'], *data['notes']]
    for row in data['rows']:
        lines.append('  '.join(row[k] for k in ('time', 'sandbox', 'type', 'target', 'outcome')))
    lines.append(f"{data['total']} matches · Page {data['page']}")
    return '\n'.join(lines)

"""Shared Library source checks and local comparisons against saved sandbox snapshots."""
from collections import defaultdict
import fcntl
import json
from pathlib import Path
import tempfile
import threading
import time

from . import frozen_inputs, registry, skill_library
from .library_sources import Source, Unavailable, probe

CACHE = 'source-checks.json'
DEFAULT_HOURS = 8
PREFERENCES = 'source-schedule.json'


def interval(base):
    try:
        hours = json.loads((base / PREFERENCES).read_text())['hours']
    except FileNotFoundError:
        return DEFAULT_HOURS
    except (TypeError, KeyError, ValueError) as error:
        raise ValueError('Save a new Library interval to restore scheduled checks.') from error
    return validate_interval(hours)


def validate_interval(hours):
    if type(hours) is not int or hours < 0:
        raise ValueError('Enter whole hours or 0 for manual checks only.')
    return hours


def set_interval(hours):
    validate_interval(hours)
    with registry.locked() as base:
        registry.write_registry(base, {'hours': hours}, filename=PREFERENCES)


def schedule(hours):
    if not hours:
        return 'Manual checks only'
    return 'Every hour' if hours == 1 else f'Every {hours} hours'


LABELS = {
    'current': 'Up to date', 'available': 'Source update available', 'pinned': 'Pinned',
    'missing': 'Branch or folder missing', 'unknown': 'Missing tracking data. Update this package to record its source revision.',
    'unavailable': 'Source unavailable', 'timeout': 'Source timed out', 'auth': 'Check Git sign-in',
    'unchecked': 'Not checked yet',
}
ERRORS = {'unavailable', 'timeout', 'auth'}


def sources(kind, item):
    provenance = item.get('provenance', {})
    if kind == 'skill':
        local = item.get('commit') == 'local'
        yield Source(item.get('repository') or item['source'], item.get('tracking_ref', item.get('ref')) or '',
                     '' if local else item.get('commit') or '', item['folder'],
                     item.get('context_digest') if local else item.get('source_tree'),
                     pinned=item.get('source_pinned', False), permissions=True)
        return
    digest = provenance.get('tree') or provenance.get('folder_digest')
    if not item.get('commit') and not item.get('dependencies'):
        digest = digest or item.get('context_digest')
    yield Source(item['source'], item.get('ref') or '', item.get('commit') or '', item.get('subdir') or '.',
                 digest, provenance.get('pinned', False))
    for url, commit in item.get('dependencies', {}).items():
        dependency = provenance.get('dependency')
        if dependency is None:
            # The old registry recorded a SHA but dropped git_ref. Never guess HEAD.
            yield None
        else:
            yield Source(url, dependency.get('ref') or '', commit or '', '.',
                         dependency.get('tree') or dependency.get('folder_digest'), dependency.get('pinned', False))


def packages(base):
    data = registry.read_registry(base)
    for kind in ('profile', 'provider', 'skill'):
        rows = skill_library.entries(base) if kind == 'skill' else data.get(kind, {})
        for key, item in rows.items():
            yield kind, key, item, list(sources(kind, item))


def read_cache(base):
    try:
        cache = json.loads((base / CACHE).read_text())
        return {k: v for k, v in cache.items() if isinstance(v, dict) and v.get('state') in LABELS
                and isinstance(v.get('checked'), (int, float))}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def due(entry, now, hours):
    return not entry or (hours > 0 and not 0 <= now - entry['checked'] < hours * 3600)


def refresh(base, *, force=False):
    """Single flight across processes. Do not hold the registry lock during network IO."""
    if not base.is_dir():
        return
    with (base / 'source-checks.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        hours = interval(base)
        if not hours and not force:
            return
        previous = read_cache(base)
        now = time.time()
        cache = {}
        groups = defaultdict(set)
        for _, _, _, checks in packages(base):
            for source in checks:
                if source is None:
                    continue
                cached = previous.get(source.key)
                if force or due(cached, now, hours):
                    groups[source.url].add(source)
                else:
                    cache[source.key] = cached
        for url, items in groups.items():
            try:
                results = probe(url, items, previous)
            except (OSError, ValueError, Unavailable) as error:
                state = str(error) if isinstance(error, Unavailable) else 'unavailable'
                results = {s.key: {'state': state} for s in items}
            for key, value in results.items():
                last = previous.get(key, {})
                if value['state'] in ERRORS:
                    value = {**value, 'last': last.get('last'), 'success': last.get('success')}
                else:
                    value = {**value, 'last': value['state'], 'success': now}
                cache[key] = dict(value, checked=now)
        if cache != previous:
            registry.write_registry(base, cache, filename=CACHE)


_guard = threading.Lock()
_running = set()
_errors = set()


def _worker(base, force):
    try:
        refresh(base, force=force)
    except BlockingIOError:
        pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        with _guard:
            _errors.add(base)
    finally:
        with _guard:
            _running.discard(base)


def start(base, force):
    with _guard:
        if base not in _running and (force or base not in _errors):
            _running.add(base)
            _errors.discard(base)
            threading.Thread(target=_worker, args=(base, force), daemon=True).start()
            return True
        return base in _running


def checking(base):
    with _guard:
        if base in _running:
            return True
    lock = base / 'source-checks.lock'
    if lock.exists():
        try:
            with lock.open() as stream:
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def consumers(configs):
    users = defaultdict(list)
    profiles = registry.installed('profile')
    for config in configs:
        name = config['name']
        profile = config.get('profile') or {}
        if profile.get('registry_name'):
            protected = frozen_inputs.saved_profile_only(config)
            users['profile', registry.profile_alias(profile, profiles)].append((name, profile, protected))
        for row in config.get('model_providers', []):
            if isinstance(row, dict):
                users['provider', row.get('name')].append((name, row, bool(row.get('imported_setup'))))
        for row in config.get('extra_skills', []):
            if isinstance(row, dict):
                users['skill', row.get('library_id')].append((name, row, bool(row.get('imported_setup'))))
    return users


def update_entry(row, base):
    """Update only the registration shown in the review, never its sandbox copies."""
    key, kind = row['key'], row['kind']
    expected = row['revision']
    if kind != 'skill':
        registry.update(kind, key, expected=expected, expected_root=base, expected_source=row['source'])
        return
    item = skill_library.entries(base).get(key)
    if not item or skill_library.record_revision(item) != expected:
        raise registry.RegistryChanged('This skill changed. Check the Library again.')
    with tempfile.TemporaryDirectory() as directory:
        candidates = skill_library.discover(item['source'], Path(directory) / 'source', item.get('ref'),
                                           expected_source=item.get('repository'))
        match = next((entry for entry in candidates if entry['id'] == key), None)
        if not match or match.get('error') or match['name'] != item['name']:
            raise ValueError('The skill was renamed, removed or failed validation. Review its source in Skills.')
        skill_library.install([match], expected={key: expected}, expected_root=base)


def report(configs, *, auto=False, force=False, actions=False):
    base = registry.root().resolve()
    cache = read_cache(base)
    hours = interval(base)
    users = consumers(configs)
    now = time.time()
    rows = []
    expired = False
    for kind, key, item, checks in packages(base):
        statuses = []
        for source in checks:
            entry = cache.get(source.key) if source else {'state': 'unknown'}
            stale = bool(source and due(entry, now, hours))
            expired |= stale
            state = (entry or {}).get('state', 'unchecked')
            label = LABELS[state]
            if state in ERRORS and entry.get('last') in LABELS:
                label += ' · Last known: ' + LABELS[entry['last']]
            if stale and entry:
                label += ' · Stale'
            statuses.append(dict(state=state, label=label, stale=stale,
                                 checked=(entry or {}).get('checked'), success=(entry or {}).get('success')))
        available = any(s['state'] == 'available' for s in statuses)
        installed, different, protected = [], [], []
        for name, saved, custom in users[kind, key]:
            installed.append(name)
            if custom or not saved.get('digest'):
                protected.append(name)
            elif saved['digest'] != item.get('digest') or (
                    saved.get('context_digest') and item.get('context_digest') and
                    saved['context_digest'] != item['context_digest']):
                different.append(name)
        rows.append(dict(kind=kind, key=key, name=item['name'], sources=statuses, available=available,
                         installed=sorted(installed), different=sorted(different), protected=sorted(protected)))
        if actions:
            revision = (skill_library.record_revision(item) if kind == 'skill' else
                        registry.registration_revision(kind, key, base=base, data={kind: {key: item}}))
            rows[-1].update(revision=revision, source=item['source'], base=base)
    busy = checking(base)
    if not busy and (force or (auto and hours and expired)):
        busy = start(base, force)
    return dict(items=sorted(rows, key=lambda row: (not (row['available'] or row['different']), row['kind'], row['name'])),
                hours=hours, checking=busy, error='Cannot save source checks. Check Library permissions.' if base in _errors else '')


def inventory(records):
    try:
        summary = report([row['config'] for row in records if row.get('config', {}).get('name')], auto=True)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {'items': [], 'error': 'Cannot read Library registrations.', 'checking': False}
    counts = defaultdict(int)
    for item in summary['items']:
        for name in item['installed'] if item['available'] else item['different']:
            if name in item['protected']:
                continue
            counts[name] += 1
    for row in records:
        row.pop('library_updates', None)
        if counts[row['name']]:
            row['library_updates'] = counts[row['name']]
    return summary


def saved(root, name=None):
    for path in sorted(root.glob('*/config.json')):
        if name and path.parent.name != name:
            continue
        try:
            config = json.loads(path.read_text())
            if config.get('name') == path.parent.name:
                yield config
        except (OSError, ValueError, AttributeError):
            continue


def cli(root, args):
    configs = list(saved(root, args.sandbox))
    if args.sandbox and not configs:
        raise ValueError('No readable saved sandbox with that name.')
    if args.hours is not None:
        set_interval(args.hours)
    if args.check:
        try:
            refresh(registry.root().resolve(), force=True)
        except BlockingIOError:
            pass
    result = report(configs)
    if args.sandbox:
        result['items'] = [row for row in result['items'] if args.sandbox in row['installed']]
    if args.json:
        print(json.dumps(result))
        return
    print('Automatic Library checks:', schedule(result['hours']))
    if result['checking']:
        print('Library check in progress. Showing saved results.')
    if not result['items']:
        print('No registered packages to check.')
    for row in result['items']:
        print(row['kind'].capitalize(), row['name'], '—', describe(row))
    if result['items']:
        print('Use library-updates --check to refresh. Review changes in Library before updating sandboxes.')


def describe(row):
    parts = []
    for index, status in enumerate(row['sources']):
        label = ('Dependency: ' if index else '') + status['label']
        if status['success']:
            label += time.strftime(' (%Y-%m-%d %H:%M)', time.localtime(status['success']))
        parts.append(label)
    for field, caption in [('installed', 'Used by'), ('different', 'Library differs'), ('protected', 'Independent copy')]:
        if row[field]:
            parts.append(caption + ': ' + ', '.join(row[field]))
    return ' · '.join(parts)

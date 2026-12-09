"""Reviewed global Skills Library actions, using native discovery and snapshots."""
from pathlib import Path
import re
import secrets
import time

from . import browser_features, manager_jobs, manager_lifecycle, registry, skill_library
from .manager_store import identifier

FIELDS = {'kind', 'action', 'source', 'ref', 'discovery', 'selected', 'entry', 'name'}
ACTIONS = {'discover': 'Find and validate skills', 'install': 'Install selected skills', 'remove': 'Remove Library skill'}


def public_entry(entry):
    value = {key: entry[key] for key in ('name', 'description', 'source', 'folder', 'commit', 'digest', 'context_digest', 'ref') if key in entry}
    if value.get('source'):
        try:
            safe_values({'kind': 'skill', 'source': value['source'], 'ref': value.get('ref') or ''})
        except ValueError:
            value['source'] = '[hidden source]'
    return value


def safe_values(values):
    if not isinstance(values, dict) or values.keys() - FIELDS:
        raise ValueError('Skill drafts accept a source, revision, discovery and selected skill IDs.')
    result = {'kind': 'skill', 'action': 'discover', 'source': '', 'ref': '', 'discovery': '',
              'selected': [], 'entry': '', 'name': '', **values}
    if (any(not isinstance(value, str) for key, value in result.items() if key != 'selected')
            or result['kind'] != 'skill' or result['action'] not in ACTIONS
            or not isinstance(result['selected'], list)
            or any(not isinstance(key, str) or not re.fullmatch(r'[0-9a-f]{24}', key) for key in result['selected'])):
        raise ValueError('Choose a listed skill action and skill IDs; source and revision must be text.')
    for key in ('discovery',):
        if result[key]:
            identifier(result[key])
    if result['entry'] and not re.fullmatch(r'[0-9a-f]{24}', result['entry']):
        raise ValueError('Choose the exact installed skill entry for removal.')
    if any(ord(char) < 32 or ord(char) == 127 for key, value in result.items() if key != 'selected' for char in value):
        raise ValueError('Skill source fields must be single-line text without control characters.')
    # Preserve incomplete drafts while applying the same URL credential checks
    # as the existing package-source form. Fetch validation remains native.
    from . import manager_library
    manager_library.safe_values({'kind': 'profile', 'source': result['source'], 'ref': result['ref']})
    result['selected'] = sorted(set(result['selected']))
    return result


def title(values):
    label = values.get('name') or values.get('source') or ''
    return ACTIONS[values['action']] + (' · ' + label if label else '')


def current(values, entries=None):
    entries = skill_library.entries() if entries is None else entries
    keys = values['selected'] if values['action'] == 'install' else [values['entry']] if values['action'] == 'remove' else []
    return {key: skill_library.record_revision(entries.get(key)) for key in keys}


def revision(values):
    return manager_jobs.digest(current(values))


def result(store, key):
    try:
        return _result(store, key)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError('This saved skill discovery is incomplete. Find its source again; the original record is kept.') from error


def _result(store, key):
    value = store.get('skill-discoveries', identifier(key))
    if value is None:
        raise ValueError('This discovery has no confirmed result. Check its job diagnostic or find the source again; your source and selections are kept.')
    job = store.get('jobs', key)
    review = store.get('reviews', value.get('review', ''))
    if (not job or not review or job.get('kind') != 'library' or job.get('root') != store.identity
            or job.get('instance') != store.identity or review.get('root') != store.identity
            or job.get('operation_digest') != value.get('operation_digest') or value.get('id') != key
            or value.get('root') != store.identity or value.get('operation_digest') != review.get('operation_digest')
            or job.get('review') != review['id'] or review['plan']['values'].get('kind') != 'skill'
            or review['plan']['values'].get('action') != 'discover'
            or value.get('source') != review['plan']['values']['source'] or value.get('ref') != review['plan']['values']['ref']):
        raise ValueError('This skill discovery no longer matches its exact Factory job and source. Find skills again; no skill was changed.')
    if (not isinstance(value['rows'], list) or any(not isinstance(row, dict) or not re.fullmatch(r'[0-9a-f]{24}', row['id']) for row in value['rows'])
            or type(value['created']) not in (int, float)):
        raise ValueError('This saved skill discovery is incomplete. Find its source again; the original record is kept.')
    return value


def metadata(application):
    rows = []
    for key, entry in skill_library.entries().items():
        item = {field: entry[field] for field in ('name', 'description', 'source', 'folder', 'commit', 'digest', 'context_digest', 'ref') if field in entry}
        item['id'] = key
        try:
            safe_values({'kind': 'skill', 'source': entry['source'], 'ref': entry.get('ref') or ''})
        except ValueError:
            item.pop('source', None)
            item['error'] = 'The saved source contains unsupported or credential text. Its source is hidden; remove this entry or correct it in the terminal Library.'
        rows.append(item)
    discoveries, discovery_errors = [], []
    for path in (application.store.path / 'skill-discoveries').glob('*.json'):
        try:
            confirmed = result(application.store, path.stem)
        except (ValueError, OSError):
            discovery_errors.append('A saved skill discovery could not be opened. Find its source again; the original record is kept.')
            continue
        discoveries.append({key: confirmed[key] for key in ('id', 'source', 'ref', 'created')})
    drafts = [{'id': row['id'], 'revision': row['revision'], 'label': title(row['sections'][0]['values'])}
              for row in application.store.list('drafts') if row['name'] == '@library'
              and row['sections'][0]['values'].get('kind') == 'skill']
    return {'skills': sorted(rows, key=lambda row: (row['name'], row['id'])),
            'discoveries': sorted(discoveries, key=lambda row: row['created'], reverse=True),
            'discovery_errors': discovery_errors, 'drafts': drafts}


def selected_rows(store, values):
    discovery = result(store, values['discovery'])
    if values['source'] != discovery['source'] or values['ref'] != discovery['ref']:
        raise ValueError('The selected discovery belongs to another source or revision. Open its found skills again; your draft is kept.')
    candidates = {row['id']: row for row in discovery['rows'] if not row.get('error')}
    if not values['selected'] or any(key not in candidates for key in values['selected']):
        raise ValueError('Select at least one valid skill from this discovery.')
    return [candidates[key] for key in values['selected']]


def plan(store, values):
    values = safe_values(values)
    with registry.locked() as base:
        return _plan(store, values, base)


def _plan(store, values, base):
    rows = []
    entries = skill_library.entries(base)
    local_source = None
    if values['action'] == 'discover':
        if values['discovery'] or values['selected'] or values['entry'] or values['name']:
            raise ValueError('Find skills uses only its source and optional Git revision.')
        values = {**values, 'source': values['source'].strip(), 'ref': values['ref'].strip()}
        source = skill_library.skill_source_url(values['source'])
        local_source = source if Path(source).is_absolute() else None
    elif values['action'] == 'install':
        if values['entry'] or values['name']:
            raise ValueError('Install uses the selected skills from the exact discovery.')
        rows = selected_rows(store, values)
    else:
        entry = entries.get(values['entry'])
        if entry is None:
            raise ValueError('This skill is no longer installed in Library. Refresh its current entries; your draft is kept.')
        if values['name'] != entry['name'] or values['source'] or values['ref'] or values['discovery'] or values['selected']:
            raise ValueError('Remove the exact listed skill by its entry ID and displayed name.')
        rows = [{'id': values['entry'], **public_entry(entry)}]
    return {'values': values, 'rows': rows, 'expected': current(values, entries),
            'before': {row['id']: {'id': row['id'], **public_entry(entries[row['id']])} if row['id'] in entries else None for row in rows if 'id' in row},
            'registry_dir': str(base), 'local_source': local_source,
            'title': title(values), 'completion': 'Skills Library action completed.'}


def preview(application, draft, session):
    prepared = plan(application.store, draft['sections'][0]['values'])
    key = secrets.token_hex(16)
    saved = {'id': key, 'kind': 'library', 'root': application.store.identity, 'name': 'Library',
             'instance': application.store.identity, 'revision': manager_jobs.digest(prepared['expected']),
             'operation_digest': manager_jobs.digest(prepared), 'session': manager_jobs.session_identity(session),
             'plan': prepared, 'created': time.time()}
    application.store.put('reviews', key, saved)
    action = prepared['values']['action']
    notes = {'discover': ['Fetches this source and validates its skill files. It keeps discovery metadata for later selection and removes the temporary fetched files.'],
             'install': ['Fetches the reviewed Git commit again, or checks the reviewed local files and permissions, then installs only the selected skills in Library.'],
             'remove': ['Removes only this Library entry and its unused Library snapshot.']}[action]
    return {'id': key, 'title': prepared['title'], 'values': prepared['values'], 'notes': notes,
            'kept': ['Existing sandbox copies, project files, saved chats, source files and drafts are kept.'],
            'rows': prepared['rows'], 'before': prepared['before'],
            'registry_dir': prepared['registry_dir'], 'confirmation': prepared['values']['name'] if action == 'remove' else ''}


def checked(store, saved):
    prepared = plan(store, saved['plan']['values'])
    if prepared != saved['plan'] or manager_jobs.digest(prepared['expected']) != saved['revision']:
        raise registry.RegistryChanged('The selected skills or their Library versions changed after review. Review the saved selection again; no skill was changed.')
    return prepared


def execute(store, job, saved, prepared):
    values = prepared['values']
    if values['action'] == 'discover':
        rows = browser_features.discover_skills(values['source'], values['ref'],
            **({'expected_source': prepared['local_source']} if prepared['local_source'] is not None else {}))
        receipt = {'id': job['id'], 'root': store.identity, 'review': saved['id'],
                   'operation_digest': saved['operation_digest'], 'source': values['source'], 'ref': values['ref'],
                   'rows': rows, 'created': time.time()}
        store.put('skill-discoveries', job['id'], receipt)
        valid = sum(not row.get('error') for row in rows)
        return f'Found {valid} valid skills and {len(rows) - valid} invalid skills.'
    elif values['action'] == 'install':
        skill_library.import_reviewed(values['source'], values['ref'], prepared['rows'],
            expected=prepared['expected'], expected_root=prepared['registry_dir'])
        return f'Installed {len(prepared["rows"])} selected skills in Library.'
    else:
        skill_library.remove(values['entry'], expected=prepared['expected'][values['entry']], expected_root=prepared['registry_dir'])
        return f'Removed {values["name"]!r} from the Skills Library.'

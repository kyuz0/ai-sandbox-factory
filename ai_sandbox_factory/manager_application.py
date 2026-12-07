"""Explicit public projections and settings workflows for the local manager."""
from contextlib import contextmanager
import json
import os
import secrets
import stat

from . import operation_locks, operations, primary_workspace, settings_batch, settings_catalog, settings_controls, settings_plan
from .manager_store import Store, atomic_json, identifier
from .sandbox_options import SANDBOX_NAME

# Section ownership follows the existing terminal categories. Unsupported forms
# stay visible as terminal workflows; they are not silently dropped or flattened.
SECTION_CATEGORY = {
    'network': 'network-settings', 'destinations': 'network-settings', 'web-search': 'network-settings',
    'approvals': 'approval-settings', 'features': 'agent-tools', 'browser': 'agent-tools',
    'models': 'models', 'resources': 'resources', 'directory': 'folders', 'skills': 'skills',
    'packages': 'resources', 'profile': 'resources', 'connectors': 'connectors',
}
PUBLIC_REVIEW = ('id', 'title', 'operation', 'notes', 'runtime_effect', 'summary', 'packages',
                 'groups', 'review_groups', 'sections', 'information')


class Application:
    def __init__(self, root, *, service=None):
        self.store = Store(root)
        self.service = service or operations.Service(self.store.root)

    def close(self):
        self.service.close()

    def state(self, name):
        if not isinstance(name, str) or not SANDBOX_NAME.fullmatch(name):
            raise ValueError('Choose a saved sandbox by its listed name; directory paths are not sandbox names.')
        state = self.store.root / name
        if state.is_symlink() or not state.is_dir():
            raise ValueError(f'Sandbox {name!r} is not saved in this Factory state root. Refresh the sandbox list.')
        return state

    def instance(self, state):
        path = state / '.manager-instance'
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError(f'Sandbox instance marker {path} must be a private regular file owned by your user. Correct it before reopening settings.')
                raw = stream.read(100)
                try:
                    return identifier(json.loads(raw))
                except json.JSONDecodeError:
                    return identifier(raw)
        except FileNotFoundError:
            pass
        value = secrets.token_hex(16)
        atomic_json(path, value)
        return value

    @contextmanager
    def sandbox(self, name, expected=None):
        with operation_locks.sandbox(name, 'use the web manager for'):
            state = self.state(name)
            config = self.service.config(name)
            generation = self.instance(state)
            if expected is not None and expected != generation:
                raise ValueError(f'Sandbox {name!r} was recreated. Your previous draft is kept; open its current settings before making changes.')
            yield state, generation, config

    def inventory(self):
        result = []
        for row in self.service.inventory(recover_requests=False):
            config = row.get('config', {})
            name = row['name']
            request = row.get('settings_request') or {}
            result.append({'name': name, 'workspace': row.get('workspace', ''),
                           'engine': row.get('engine', config.get('engine', 'Unknown')),
                           'agent': primary_workspace.agent(config), 'profile': row.get('profile', ''),
                           'status': row.get('dev', 'unknown'), 'creation': row.get('creation'),
                           'error': row.get('error') or row.get('inspection_error'),
                           'request': {key: request[key] for key in
                                       ('id', 'state', 'attention', 'label', 'summary', 'status_label') if key in request}})
        return {'sandboxes': result, 'root': self.store.identity, 'jobs': self.jobs(),
                'capabilities': {'settings': True, 'apply': False, 'lifecycle': False},
                'preview': 'Local prototype: live inventory, saved drafts and combined review. Apply and lifecycle actions are not enabled yet.'}

    def settings(self, name):
        with self.sandbox(name) as (state, generation, config):
            controls = settings_controls.describe(config, state)
            def annotate(rows, inherited=None):
                for row in rows:
                    row['category'] = inherited or SECTION_CATEGORY.get(row['id'], 'connectors' if row['id'].startswith('connector:') else 'network-settings')
                    annotate(row.get('children', []), row['category'])
            annotate(controls)
            return {'name': name, 'instance': generation, 'revision': settings_plan.revision(state),
                    'categories': [{'id': key, 'label': value.label} for key, value in settings_catalog.CATEGORIES.items()],
                    'controls': controls,
                    'drafts': [{key: row[key] for key in ('id', 'revision', 'updated', 'instance')}
                               for row in self.store.list('drafts') if row['name'] == name]}

    def safe_sections(self, config, state, sections):
        """Only advertised non-credential fields may enter durable draft storage."""
        if not isinstance(sections, list) or any(not isinstance(row, dict) or set(row) != {'section', 'values'} for row in sections):
            raise ValueError('Save a draft as named settings sections and their values.')
        def descendants(rows):
            for row in rows:
                yield row
                yield from descendants(row.get('children', []))
        described = {row['id']: row for row in descendants(settings_controls.describe(config, state))}
        result, seen = [], set()
        for row in sections:
            key, values = row['section'], row['values']
            if not isinstance(key, str) or key not in described or key in seen or not isinstance(values, dict):
                raise ValueError('Each draft section must be an available form, listed once.')
            seen.add(key)
            if key == 'profile':
                raise ValueError('Profile review is not enabled in this prototype because it can recover an interrupted replacement. Use the terminal manager.')
            fields = {field['key']: field for field in described[key].get('fields', [])
                      if field.get('type') in ('checkbox', 'text', 'textarea', 'select', 'multi')
                      and not field.get('secret') and not field.get('private')}
            if described[key].get('settings_revision') is not None:
                fields['settings_revision'] = {'label': 'Displayed settings revision', 'type': 'text'}
            if set(values) - fields.keys():
                raise ValueError(f'Draft section {key!r} contains an unavailable or private field. Credentials are never saved in drafts.')
            for field, value in values.items():
                kind = fields[field]['type']
                if ((kind == 'checkbox' and type(value) is not bool)
                        or (kind in ('text', 'textarea', 'select') and not isinstance(value, str))
                        or (kind == 'multi' and (not isinstance(value, list) or any(not isinstance(item, str) for item in value)))):
                    raise ValueError(f'Draft field {fields[field]["label"]!r} has the wrong value type.')
                choices = fields[field].get('choices')
                if kind in ('select', 'multi') and choices:
                    allowed = {choice[1] for choice in choices}
                    if any(item not in allowed for item in (value if kind == 'multi' else [value])):
                        raise ValueError(f'Choose {fields[field]["label"]!r} from the displayed options; the unavailable choice was not saved.')
            result.append({'section': key, 'values': values})
        return result

    def save_draft(self, name, body):
        if set(body) != {'id', 'instance', 'revision', 'sections'}:
            raise ValueError('Save requires the draft ID, sandbox instance, revision and sections.')
        identifier(body['instance'])
        with self.sandbox(name, body['instance']) as (state, generation, config):
            sections = self.safe_sections(config, state, body['sections'])
            return self.store.save_draft(body['id'], name=name, instance=generation,
                                         revision=body['revision'], sections=sections)

    def draft(self, key):
        value = self.store.get('drafts', key)
        if value is None:
            raise ValueError('That saved draft no longer exists. Open Saved drafts to select an available draft.')
        return value

    def preview(self, name, body, session):
        if set(body) != {'instance', 'sections'}:
            raise ValueError('Review requires the sandbox instance and all changed sections.')
        identifier(body['instance'])
        with self.sandbox(name, body['instance']) as (state, generation, config):
            sections = self.safe_sections(config, state, body['sections'])
            if not sections:
                raise ValueError('Change at least one setting before reviewing it.')
            plan = settings_batch.prepare_forms(self.service, name, sections)
            # Apply is unavailable in this prototype: neither an executable
            # plan nor a live HTTP credential needs persistent storage.
            return {key: plan[key] for key in PUBLIC_REVIEW if key in plan}

    def jobs(self):
        return [{key: row[key] for key in ('id', 'name', 'title', 'status', 'created', 'error', 'steps') if key in row}
                for row in self.store.list('jobs')]

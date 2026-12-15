"""Browser forms for shared Web Search and skill operations.

Descriptors contain public metadata only. Entered credentials remain in the
private review and are supplied to the existing credential command over stdin.
"""
import copy
import hashlib
import json
from pathlib import Path
import tempfile

from . import skill_library, web_access
from .sandbox_options import options


def revision(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def field(key, label, kind='text', value='', **extra):
    return {**dict(key=key, label=label, type=kind, value=value, choices=[], help='', depends=''), **extra}


def web_search(config):
    value = options(config.get('options'))['web_access']
    children, available = [], []
    if config.get('primary_agent') == 'hermes':
        pages = options(config.get('options'))['hermes_read_pages']
        return dict(id='web-search', label='Web Search', status='On' if value['enabled'] else 'Off',
                    settings_revision=revision([value, pages]), fields=[
                        field('enabled', 'Search with Exa', 'checkbox', value['enabled']),
                        field('hermes_read_pages', 'Read pages through Exa', 'checkbox', pages, depends='enabled')],
                    help='Exa receives your searches and, if enabled, the page URLs. Direct browsing still follows your network rules.')
    for name, (label, _, _) in web_access.SERVICES.items():
        saved = value['providers'].get(name)
        row = saved or web_access.provider_settings(name, {})
        fields = [field('included', 'Include this provider', 'checkbox', True)]
        if name in ('openai', 'searxng'):
            fields.append(field('endpoint', 'Server URL' if name == 'searxng' else 'Responses endpoint',
                                value=row['endpoint'], help='Leave empty for the standard OpenAI endpoint.' if name == 'openai' else 'Enter your SearXNG server URL.'))
        if name == 'openai':
            fields.append(field('model', 'Search model', value=row['model']))
        if name != 'searxng':
            fields.append(field('api_key', 'API key', 'password',
                                secret=True,
                                placeholder='Key saved · leave empty to keep it' if row['has_key'] else '',
                                help='Leave empty to keep the saved key for this endpoint. Entered keys stay only in this tab until Apply and are not stored in drafts.'))
            if row['has_key']:
                fields.append(field('remove_key', 'Remove saved API key', 'checkbox', False))
        child = dict(id='search-provider:' + name, label=label, icon='search', fields=fields,
                     settings_revision=revision(value), status=('Key saved' if row['has_key'] else
                         'Ready' if saved and web_access.ready(name, row) else 'Not configured'),
                     help='Search keys are kept in this sandbox, separately from exported settings. '
                          'Changing an endpoint does not reuse its previous key.')
        if saved is None:
            child.update(action='add-search-provider', action_label='Review provider')
        (children if saved else available).append(child)
    if available:
        children.append(dict(id='search-add', label='Add provider', icon='search', fields=[], children=available))
    return dict(id='web-search', label='Web Search', status='On' if value['enabled'] else 'Off',
                settings_revision=revision(value), fields=[field('enabled', 'Enable Web Search', 'checkbox', value['enabled']),
                    {**field('search_mode', 'Search mode', 'select', value['mode']),
                     'choices':[('Automatic fallback', 'auto'), *[('Only ' + web_access.SERVICES[name][0], name) for name in value['providers']]],
                     'depends':'enabled'}], children=children,
                help='Provider endpoints are allowed automatically. Reading a website still uses the sandbox network rules. '
                     'Automatic fallback uses the configured providers; Only limits search to one provider.')


def prepare_search(config, section, values):
    value = copy.deepcopy(options(config.get('options'))['web_access'])
    values = dict(values)
    if config.get('primary_agent') == 'hermes':
        selected = options(config.get('options'))
        if section != 'web-search' or values.pop('settings_revision', None) != revision([value, selected['hermes_read_pages']]):
            raise ValueError('Reopen Web Search to review the current settings.')
        if values.keys() - {'enabled', 'hermes_read_pages'} or any(type(v) is not bool for v in values.values()):
            raise ValueError('Choose whether to search and read pages with Exa.')
        summary = []
        for k, label in [('enabled', 'Search with Exa'), ('hermes_read_pages', 'Read pages through Exa')]:
            source = selected['web_access'] if k == 'enabled' else selected
            if k in values and source[k] != values[k]:
                summary.append(dict(label=label, type='checkbox', before=source[k], after=values[k]))
                source[k] = values[k]
        return dict(operation='update', title='Web Search', changes={'options': selected} if summary else {},
                    web_keys={}, clear_keys=[], summary=summary, completion='Reopen Hermes to use the new tools.')
    if values.pop('settings_revision', None) != revision(value):
        raise ValueError('Web Search changed while this form was open. Discard edits and review its current settings.')
    keys, clear_keys, summary = {}, [], []
    if section == 'web-search':
        if values.keys() - {'enabled', 'search_mode'}:
            raise ValueError('Web Search accepts only Enable Web Search and Search mode.')
        for key, selected in values.items():
            if (key == 'enabled' and type(selected) is not bool) or (key == 'search_mode' and not isinstance(selected, str)):
                raise ValueError('Enable Web Search must be on or off; Search mode must be one of its listed choices.')
            setting = 'mode' if key == 'search_mode' else key
            if selected != value[setting]:
                summary.append(dict(label='Enable Web Search' if key == 'enabled' else 'Search mode',
                                    type='checkbox' if key == 'enabled' else 'select', before=value[setting], after=selected,
                                    choices=[] if key == 'enabled' else web_search(config)['fields'][1]['choices']))
                value[setting] = selected
    else:
        name = section.removeprefix('search-provider:')
        if name not in web_access.SERVICES:
            raise ValueError(f'Unknown Web Search provider {name!r}. Choose a listed provider.')
        allowed = {'included', 'api_key', 'remove_key'} if name != 'searxng' else {'included', 'endpoint'}
        if name == 'openai':
            allowed |= {'endpoint', 'model'}
        if values.keys() - allowed:
            raise ValueError('The provider accepts only its displayed settings.')
        previous = value['providers'].get(name)
        included = values.get('included', previous is not None)
        remove = values.get('remove_key', False)
        key = values.get('api_key', '')
        if type(included) is not bool or type(remove) is not bool or not isinstance(key, str):
            raise ValueError('Provider selection and key removal must be on or off; API key must be text.')
        if key and remove:
            raise ValueError('Enter a replacement API key or select Remove saved API key, not both.')
        if any(ord(char) < 32 or ord(char) == 127 for char in key) or len(key) > 16384:
            # The installed sandbox-web-access credential helper accepts one
            # line of at most 16 KiB; reject before interrupting the sandbox.
            raise ValueError('API key must be one line of at most 16384 characters, as required by the search credential helper.')
        row = web_access.provider_settings(name, {**(previous or {}),
            **{key: values[key] for key in ('endpoint', 'model') if key in values}})
        same_endpoint = previous is not None and previous['endpoint'] == row['endpoint']
        if name != 'searxng' and previous and previous['has_key'] and not same_endpoint:
            clear_keys.append(name)
        row['has_key'] = bool(key.strip()) or bool(same_endpoint and previous['has_key'] and not remove)
        if included:
            if name == 'searxng' and not row['endpoint']:
                raise ValueError('Enter the SearXNG server URL before including this provider.')
            value['providers'][name] = row
            if key.strip() or remove or (name != 'searxng' and previous and previous['has_key'] and not same_endpoint):
                keys[name] = '' if remove else key.strip()
        else:
            value['providers'].pop(name, None)
            if previous and previous['has_key'] and name != 'searxng':
                clear_keys.append(name)
            if value['mode'] == name:
                value['mode'] = 'auto'
        label = web_access.SERVICES[name][0]
        if bool(previous) != included:
            summary.append(dict(label='Include ' + label, type='checkbox', before=previous is not None,after=included))
        if previous and included:
            for key_name,title in (('endpoint','Server URL'),('model','Search model')):
                if previous[key_name] != row[key_name]:
                    summary.append(dict(label=title,type='text',before=previous[key_name] or 'Default',after=row[key_name] or 'Default'))
        if keys or clear_keys:
            if keys.get(name):
                summary.append(dict(label='Credential destination', type='text', before='',
                    after=row['endpoint'] or web_access.SERVICES[name][2].rsplit(':', 1)[0]))
            summary.append(dict(label='API key', type='text', before='Saved' if previous and previous['has_key'] else 'Not saved',
                                after=('Replace' if previous and previous['has_key'] else 'Save') if keys.get(name) else 'Remove'))
        if previous and included and keys:
            # web-key owns credential status and refreshes the live gateway.
            # A key change alone needs no image or container replacement.
            public_before = {key:val for key,val in previous.items() if key != 'has_key'}
            public_after = {key:val for key,val in row.items() if key != 'has_key'}
            if public_before == public_after:
                value['providers'][name]['has_key'] = previous['has_key']
    value = web_access.settings(value)
    selected = options(config.get('options'))
    changes = {}
    if value != selected['web_access']:
        selected['web_access'] = value
        changes['options'] = selected
    return dict(operation='update', title='Web Search', changes=changes, web_keys=keys, clear_keys=clear_keys, summary=summary,
                completion='Web Search updated.')


def skills(config):
    from .sandbox_options import PROFILE_SKILLS, SKILLS
    existing = config.get('extra_skills', [])
    library = skill_library.entries()
    choices = [(f"{row['name']} · saved sandbox copy", 'saved:' + row['name']) for row in existing]
    choices += [(f"{row['name']} · library version", 'library:' + key) for key, row in library.items()
                if not any(old.get('library_id') == key and skill_library.selection_revision(old) == skill_library.selection_revision(row) for old in existing)]
    fields = [{**field('selected', 'Selected skills', 'multi', ['saved:' + row['name'] for row in existing]),
               'choices':choices, 'empty_label':'No skills installed or saved in the library yet.'}]
    builtins = PROFILE_SKILLS.get(config.get('profile', {}).get('name'), [])
    if builtins:
        disabled = options(config.get('options'))['disabled_skills']
        fields.insert(0, {**field('builtins', 'Built-in skills', 'multi', [key for key in builtins if key not in disabled]),
                          'choices':[(SKILLS[key][0], key) for key in builtins]})
    return dict(id='skills', label='Skills', status=f'{len(existing)} installed',
                settings_revision=revision([existing, library, fields]),
                fields=fields,
                children=[dict(id='skills-source', label='Add skills from source', icon='skills', fields=[
                    field('source', 'Git repository URL or folder on this computer'),
                    field('ref', 'Branch, tag or commit · optional')], action='discover-skills', action_label='Find skills')],
                help='Select saved sandbox copies or versions from your skill library. Each sandbox keeps its own copy. '
                     'Deselect a saved copy before selecting another version with the same name. '
                     'Deselecting removes the skill from this sandbox, leaving its library copy available.')


def prepare_skills(config, values):
    current = skills(config)
    values = dict(values)
    if values.pop('settings_revision', None) != current['settings_revision']:
        raise ValueError('The sandbox skills or skill library changed. Discard edits and review the current skills.')
    fields = {row['key']:row for row in current['fields']}
    selected = values.get('selected', fields['selected']['value'])
    allowed = dict((key, label) for label, key in fields['selected']['choices'])
    if (values.keys() - fields.keys() or not isinstance(selected, list)
            or any(not isinstance(key, str) or key not in allowed for key in selected)):
        raise ValueError('Choose skills from the displayed saved copies and library versions.')
    library = [key.removeprefix('library:') for key in selected if key.startswith('library:')]
    retained = {key.removeprefix('saved:') for key in selected if key.startswith('saved:')}
    rows = skill_library.selections(library)
    if len({row['name'] for row in rows}) != len(rows):
        raise ValueError('Select only one library version of each skill name.')
    conflicts = retained.intersection(row['name'] for row in rows)
    if conflicts:
        raise ValueError('Deselect the saved copy before selecting the library version: ' + ', '.join(sorted(conflicts)))
    removed = sorted(row['name'] for row in config.get('extra_skills', []) if row['name'] not in retained)
    changes = dict(library_skills=library, remove_skills=removed) if library or removed else {}
    if library:
        changes['expected_library_skills'] = {row['id']:skill_library.selection_revision(row) for row in rows}
    summary = [dict(label='Selected skills', type='multi', before=[label for label,key in fields['selected']['choices'] if key in fields['selected']['value']],
                    after=[allowed[key] for key in selected])] if changes else []
    if 'builtins' in values:
        choices = dict((key,label) for label,key in fields['builtins']['choices'])
        chosen = values['builtins']
        if not isinstance(chosen,list) or any(not isinstance(key,str) or key not in choices for key in chosen):
            raise ValueError('Choose built-in skills from the displayed list.')
        chosen = sorted(set(chosen))
        if sorted(chosen) != sorted(fields['builtins']['value']):
            selected_options = options(config.get('options'))
            selected_options['disabled_skills'] = [key for key in selected_options['disabled_skills'] if key not in choices] + [key for key in choices if key not in chosen]
            changes['options'] = selected_options
            summary.append(dict(label='Built-in skills',type='multi',before=fields['builtins']['value'],after=chosen,
                                choices=fields['builtins']['choices']))
    return dict(operation='update', title='Skills', changes=changes, summary=summary, completion='Skills updated.')


def discover_skills(source, ref='', *, expected_source=None):
    if not isinstance(source, str) or not source.strip() or not isinstance(ref, str):
        raise ValueError('Enter a Git repository URL or an existing skill folder; the revision must be text.')
    with tempfile.TemporaryDirectory(prefix='factory-browser-skills-') as temp:
        rows = skill_library.discover(source.strip(), Path(temp) / 'source', ref.strip() or None,
            **({'expected_source': expected_source} if expected_source is not None else {}))
        return public_skills(rows)


def public_skills(rows):
    return [{key:row[key] for key in ('id','name','description','folder','commit','digest','context_digest','error','repository','source_root') if key in row} for row in rows]


def import_skills(request):
    """Revalidate the reviewed source before changing the shared library."""
    return skill_library.import_reviewed(request['source'], request.get('ref') or '', request['rows'])


def prepare_import(config, reviewed, body):
    """Compile a selection from the exact discovery shown to this user."""
    values = body['values']
    if not reviewed or body['section'] != reviewed['descriptor']['id'] or set(values) != {'selected'}:
        raise ValueError('This skill discovery is no longer current. Find skills again before importing.')
    selected = values['selected']
    choices = {row['id']:row for row in reviewed['rows'] if not row.get('error')}
    if not isinstance(selected, list) or not selected or any(not isinstance(key,str) or key not in choices for key in selected):
        raise ValueError('Select at least one valid skill from this discovery.')
    rows = [choices[key] for key in dict.fromkeys(selected)]
    names = [row['name'] for row in rows]
    if len(names) != len(set(names)):
        raise ValueError('Select only one version of each skill name.')
    conflicts = set(names) & {row['name'] for row in config.get('extra_skills', [])}
    return dict(operation='update', title='Add skills', changes={'library_skills':[], 'remove_skills':sorted(conflicts)},
                skill_import=dict(source=reviewed['source'], ref=reviewed['ref'], rows=rows),
                skill_replacements=sorted(conflicts),
                summary=[dict(label='Skills to add or update', type='multi', before=[], after=names)],
                completion='Skills added to this sandbox and its skill library.')

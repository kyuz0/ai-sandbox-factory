"""Public New and Copy choices compiled against the selected creation baseline."""
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace

from . import (browser_features, model_providers, network_groups, primary_workspace,
               sandbox, sandbox_skills, settings_catalog, settings_controls, skill_library, web_access)
from .sandbox_options import PROFILE_SKILLS, SKILLS, options


def controls(draft, profile, *, gpu_inventory=None):
    agent = primary_workspace.agent(draft)
    selected = options(draft.get('options'))
    field = browser_features.field
    def control(identifier, category, label, fields):
        return dict(id=identifier, category=category, label=label, fields=fields)
    parts = network_groups.category_sections()
    network = control('destinations', 'network-settings', 'Allowed destinations', [
        field('allowlist', 'Additional allowed destinations', 'textarea', draft.get('allowlist', ''),
              help='One hostname or IP address with a port per line. Required model destinations are added automatically.'),
        field('website_groups', 'Website categories', 'multi', selected['website_groups'],
              choices=[row for part in parts for row in part['choices']],
              groups=[dict(id=p['id'], label=p['label'], values=[v for _, v in p['choices']]) for p in parts])])
    from . import gpu_access
    gpu = control('gpu-access', 'resources', 'GPU access', [gpu_access.field(draft, inventory_result=gpu_inventory)])
    gpu['groups'] = [{'id': 'gpu-access', 'label': 'GPU access', 'collapsed': True, 'state_field': 'gpus'}]
    vm = settings_controls.SCRATCH_VM
    result = [network, gpu, control('scratch-vm', 'resources', vm.label, [vm.describe(draft, None)])]
    if agent == 'opencode':
        result.append(control('opencode-provider', 'network-settings', settings_catalog.WEB_SEARCH_LABEL,
                              [settings_controls.OPENCODE_SEARCH.describe(draft, None)]))
        return result
    specs = settings_controls.groups(draft)
    approval_id = 'approval-settings' if primary_workspace.uses_inference(agent) else 'primary-approvals'
    approvals = [spec.describe(draft, None) for spec in specs['approvals'][1]]
    if primary_workspace.uses_inference(agent):
        if agent in ('pi', 'hermes') and draft.get('reuse_from') and draft.get('_source_has_search_keys'):
            result.append(control('copy-search', 'network-settings', 'Copy search credentials', [
                field('include_source_search_keys', 'Include matching Web Search API keys from the source sandbox', 'checkbox', False)]))
        search = browser_features.web_search(draft)
        search['category'] = 'network-settings'
        search_forms = flatten([search])
        for provider in draft.get('_source_has_search_keys', ()):
            form = search_forms.get('search-provider:' + provider)
            if form and not any(f['key'] == 'remove_key' for f in form['fields']):
                form['fields'].append(field('remove_key', 'Omit the source API key for this provider', 'checkbox', False))
        result.append(search)
        if agent == 'hermes':
            label, fields = specs['hermes-connectors']
            result.append(control('hermes-connectors', 'network-settings', label,
                                  [spec.describe(draft, None) for spec in fields]))
        reference = selected['approval_model']
        approvals.append(field('approval_model', 'Reviewer model', 'select', reference,
            choices=[('Current conversation model', 'current'), *([(reference, reference)] if reference != 'current' else [])]))
        result.append(control('features', 'agent-tools', settings_catalog.PI_FEATURES_LABEL,
            [spec.describe(draft, None) for spec in settings_controls.FEATURES if spec.key != 'browser']))
    else:
        result.append(control(agent + '-search', 'network-settings', settings_catalog.WEB_SEARCH_LABEL,
            [spec.describe(draft, None) for spec in specs['web-search'][1]]))
    result.append(control(approval_id, approval_id, specs['approvals'][0], approvals))
    skill_config = {**draft, 'profile': profile if primary_workspace.uses_inference(agent) else {}}
    if draft.get('_frozen_inputs'):
        # Extraction locations change on each verified open. The source ZIP binds their contents.
        skill_config['extra_skills'] = [{key: value for key, value in row.items() if key not in ('path', 'portable_files')}
                                       for row in draft.get('extra_skills', [])]
    skill_form = browser_features.skills(skill_config)
    skill_form.pop('children')  # Source installs belong to the Library. Creation assigns reviewed versions.
    selection = next(f for f in skill_form['fields'] if f['key'] == 'selected')
    offered = {value for _, value in selection['choices']}
    retained = {row.get('library_id') for row in draft.get('extra_skills', [])}
    for key in draft.get('library_skills', []):
        value = 'library:' + key
        if value not in offered:
            if key in retained:
                continue
            selection['choices'].append(('Missing Library skill · ' + key, value))
        if value not in selection['value']:
            selection['value'].append(value)
    skill_form['category'] = 'skills'
    result.append(skill_form)
    if agent == 'hermes':
        result = [row for row in result if row['category'] in settings_catalog.categories(agent)]
    return result


def public_sections(rows):
    """Validate saved edits even when their original baseline is stale or unavailable."""
    field_types = {
        'destinations': {'allowlist': str, 'website_groups': list},
        'gpu-access': {'gpus': list},
        'scratch-vm': {'scratch_vm': dict},
        'approval-settings': {s.key: (bool if s.kind == 'checkbox' else str) for s in settings_controls.PI_APPROVALS} | {'approval_model': str},
        'primary-approvals': {'native_approval': str},
        'features': {s.key: (bool if s.kind == 'checkbox' else str) for s in settings_controls.FEATURES if s.key != 'browser'},
        'skills': {'builtins': list, 'selected': list, 'settings_revision': str},
        'web-search': {'enabled': bool, 'hermes_read_pages': bool, 'search_mode': str, 'settings_revision': str},
        'copy-search': {'include_source_search_keys': bool},
        'opencode-provider': {'opencode_searxng_url': str},
        'hermes-connectors': {'hermes_hosted_connectors': bool},
        **{agent + '-search': {key: bool} for agent, key in primary_workspace.WEB_SEARCH_OPTIONS.items()}}
    for name in web_access.SERVICES:
        fields = {'included': bool, 'settings_revision': str}
        if name != 'searxng':
            fields.update(remove_key=bool, replace_key=bool)
        if name in ('openai', 'searxng'):
            fields['endpoint'] = str
        if name == 'openai':
            fields['model'] = str
        field_types['search-provider:' + name] = fields
    if not isinstance(rows, list):
        raise ValueError('Creation sections must be a list of displayed choices.')
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'section', 'values'} or not isinstance(row['section'], str):
            raise ValueError('Save each creation section with its public values.')
        key, values = row['section'], row['values']
        if key in seen or key not in field_types or not isinstance(values, dict) or values.keys() - field_types[key].keys():
            raise ValueError('Each creation section accepts only its displayed public fields.')
        seen.add(key)
        if key == 'scratch-vm':
            from . import manager_scratch
            manager_scratch.draft(values.get('scratch_vm'))
        for name, value in values.items():
            if type(value) is not field_types[key][name] or isinstance(value, list) and not all(isinstance(item, str) for item in value):
                raise ValueError('Use the displayed type for each creation choice.')
        if 'settings_revision' in values and not re.fullmatch('[a-f0-9]{64}', values['settings_revision']):
            raise ValueError('Use the section revision supplied with the creation choices.')
        if 'endpoint' in values:
            web_access.provider_settings(key.removeprefix('search-provider:'), {'endpoint': values['endpoint']})
    return rows


def flatten(controls):
    return {row['id']: row for control in controls for row in (control, *flatten(control.get('children', [])).values())}


def apply_sections(draft, profile, sections, entered, *, require_private=True):
    """Apply only the submitted deltas. Keep hidden agent choices in the public draft."""
    forms = flatten(controls(draft, profile))
    search_base = {'primary_agent': primary_workspace.agent(draft), 'options': options(draft['options'])}
    search = draft['options']['web_access']
    private_actions = {}
    mode = None
    for row in public_sections(sections):
        section, values = row['section'], dict(row['values'])
        if section not in forms:
            if section == 'copy-search' and primary_workspace.agent(draft) in ('pi', 'hermes') and values.get('include_source_search_keys'):
                raise ValueError('This source does not offer Web Search keys to copy.')
            continue
        form = forms[section]
        version = values.pop('settings_revision', None)
        if 'settings_revision' in form and version != form['settings_revision']:
            raise ValueError(f'{form["label"]} changed while this creation draft was open. Review its current choices.')
        fields = {f['key']: f for f in form['fields']}
        for key, value in values.items():
            if key in ('replace_key', 'remove_key') and section.startswith('search-provider:'):
                continue
            if key not in fields:
                raise ValueError(f'Choose a displayed field in {form["label"]}.')
            if fields[key]['type'] in ('multi', 'select') and key != 'search_mode':
                allowed = {v for _, v in fields[key]['choices']}
                if any(item not in allowed for item in (value if isinstance(value, list) else [value])):
                    raise ValueError(f'Choose a displayed value for {fields[key]["label"]}.')
        if section == 'scratch-vm':
            from . import manager_scratch
            draft['scratch_vm'] = manager_scratch.policy(values['scratch_vm'])
        elif section == 'gpu-access':
            from . import gpu_access
            draft['gpus'] = gpu_access.validate({**draft, 'gpus': values.get('gpus', draft.get('gpus', []))})
        elif section == 'destinations':
            if 'allowlist' in values and draft['network'] != 'unrestricted':
                sandbox.parse_rules(values['allowlist'])
                draft['allowlist'] = values['allowlist']
            if 'website_groups' in values:
                draft['options']['website_groups'] = values['website_groups']
        elif section == 'skills':
            if 'selected' in values:
                selected = values['selected']
                library = [v.removeprefix('library:') for v in selected if v.startswith('library:')]
                keep = {v.removeprefix('saved:') for v in selected if v.startswith('saved:')}
                names = [row['name'] for row in skill_library.selections(library)]
                if len(names) != len(set(names)) or keep.intersection(names):
                    raise ValueError('Choose one version of each skill name.')
                draft['library_skills'] = library
                draft['remove_skills'] = [r['name'] for r in draft.get('extra_skills', []) if r['name'] not in keep]
            if 'builtins' in values:
                names = PROFILE_SKILLS.get(profile['name'], [])
                before = draft['options']['disabled_skills']
                draft['options']['disabled_skills'] = [k for k in SKILLS if (k not in values['builtins'] if k in names else k in before)]
        elif section.startswith('search-provider:'):
            name = section.removeprefix('search-provider:')
            replace = values.pop('replace_key', False)
            if require_private and replace != (name in entered):
                raise ValueError('Reenter the selected Web Search keys to review this creation draft.')
            if replace and (not values.get('included', name in search['providers']) or values.get('remove_key')):
                raise ValueError('Include the provider and choose one action for its Web Search key.')
            if replace and name in entered:
                values['api_key'] = entered[name]
            prepared = browser_features.prepare_search(search_base, section, {**values, 'settings_revision': version})
            providers = prepared['changes'].get('options', search_base['options'])['web_access']['providers']
            if name in providers:
                search['providers'][name] = providers[name]
            else:
                search['providers'].pop(name, None)
            if replace or values.get('remove_key'):
                private_actions[name] = 'replace' if replace else 'remove'
        elif section == 'web-search':
            search['enabled'] = values.get('enabled', search['enabled'])
            if 'hermes_read_pages' in values:
                draft['options']['hermes_read_pages'] = values['hermes_read_pages']
            mode = values.get('search_mode')
        elif section == 'copy-search':
            draft['_include_source_search_keys'] = values.get('include_source_search_keys', False)
        else:
            if 'subagents' in values:
                draft['subagents'] = values.pop('subagents')
            draft['options'].update(values)
    if require_private and entered.keys() != {name for name, intent in private_actions.items() if intent == 'replace'}:
        raise ValueError('Each entered Web Search key requires its own selected provider in the creation draft.')
    if mode is not None:
        search['mode'] = mode
    else:
        web_access.reconcile_removal(search)
    draft['options'] = options(draft['options'])
    if private_actions:
        draft['_search_key_actions'] = private_actions


def package_inputs(draft, profile, provider_records, *, fetch=True):
    """Bind inputs at review. The native creation subprocess checks each actual copy."""
    inputs = {}
    applied = draft.get('reused_profile') or {}
    if draft.get('reuse_from') and applied.get('path') == profile['path']:
        profile = applied
    for role, package in (('profile', profile), ('common', sandbox.common_profile())):
        portable = package.get('portable_files', False)
        context = sandbox.build_context_digest(package['path'], portable=portable, all_permissions=True)
        inputs[role] = {'context': context}
        if fetch and package.get('git_source'):
            with tempfile.TemporaryDirectory(prefix='factory-profile-review-') as work:
                captured = sandbox.snapshot_profile(package, Path(work), expected_digest=package['digest'], expected_context=context)
                inputs[role]['output'] = sandbox.build_context_digest(captured['path'], all_permissions=True)
    inputs['providers'] = {}
    for name in draft['model_providers']:
        path, _, digest = model_providers.source({'model_providers': provider_records}, name)
        previous = next((row for row in provider_records if row['name'] == name), {})
        inputs['providers'][name] = model_providers.package_revision(path, digest, portable=previous.get('imported_setup', False))
    inputs['library'] = {row['id']: skill_library.selection_revision(row) for row in skill_library.selections(draft.get('library_skills', []))}
    inputs['saved_skills'] = {row['name']: sandbox.build_context_digest(row['path'],
        portable=row.get('portable_files',False), all_permissions=True)
        for row in draft.get('extra_skills', []) if row['name'] not in draft.get('remove_skills', [])}
    if fetch and draft.get('skill_repo'):
        with tempfile.TemporaryDirectory(prefix='factory-skill-review-') as work:
            inputs['skill_source'] = sandbox_skills.snapshot(draft['skill_repo'], draft['skill_path'], Path(work),
                SimpleNamespace(run=sandbox.run, tree_digest=sandbox.tree_digest), review=True)
    return inputs

"""Compose reviewed settings sections against one immutable saved configuration.

Form adapters return complete option or connector snapshots. Only their deltas
belong to the draft: merging those snapshots directly would lose other edits.
Execution keeps configuration, credentials and package installation distinct.
"""
import copy
import json
from pathlib import Path
import subprocess

from . import primary_workspace, settings_plan, system_packages
from .containers.dev.shared import request_contract
from .sandbox_options import options


_ABSENT = object()
_CONNECTOR_LISTS = {'connector_ids'}
_GUARDS = {'expected_connector_ids', 'expected_connector_operations',
           'expected_connector_routes', 'expected_connector_instructions',
           'expected_aws_access', 'expected_aws_installation', 'expected_library_skills', 'expected_extra_folders', 'expected_model_providers'}


def _patch(before, after, path=()):
    if before == after:
        return {}
    if isinstance(before, dict) and isinstance(after, dict):
        result = {}
        for key in before.keys() | after.keys():
            old, new = before.get(key, _ABSENT), after.get(key, _ABSENT)
            if old == new:
                continue
            result.update(_patch(old, new, (*path, key)))
        return result
    return {path: after}


def _put(target, path, value):
    for key in path[:-1]:
        target = target.setdefault(key, {})
    if value is _ABSENT:
        target.pop(path[-1], None)
    else:
        target[path[-1]] = copy.deepcopy(value)


def compose(config, state, sections):
    """Merge prepared forms, retaining their sections and independent effects.

    Every adapter must have validated against ``config``, never the result of a
    preceding adapter. This preserves each form's optimistic revision guard.
    """
    baseline = {**config, 'options': options(config.get('options')),
                'connector_ids': config.get('connector_ids', []),
                'connector_operations': config.get('connector_operations', {})}
    from . import model_providers
    baseline['model_providers'] = model_providers.selected_settings(config)
    combined, edits, guards = {}, {}, {}
    requested_ports = _ABSENT
    groups, keys, clear, packages, imports, profile = [], {}, set(), [], None, None
    seen, section_steps = set(), {}
    instructions = []
    single_completion = None
    prompt = None
    editor, editor_private = None, {}
    additive = {'library_skills': [], 'remove_skills': []}
    skill_replacements = []
    sections = list(sections)
    mode = next((item['changes']['network'] for key, item in sections
                 if key == 'network' and 'network' in item.get('changes', {})), config.get('network', 'allowlist'))
    for section, prepared in sections:
        if not isinstance(section, str) or section in seen:
            raise ValueError(f'Settings section {section!r} was supplied more than once. Review each section once.')
        seen.add(section)
        if section == 'destinations' and mode == 'unrestricted':
            continue
        steps = []
        operation = prepared.get('operation', 'update')
        summary = prepared.get('summary', [])
        if operation in ('profile-fork', 'profile-apply'):
            if profile is not None:
                raise ValueError('A settings review can apply only one final container profile. Review the profile section again.')
            profile = copy.deepcopy(prepared)
            if prepared.get('runtime_effect') != 'none':
                steps.append('configuration')
            if operation == 'profile-fork':
                summary = [{'label': 'Editable profile folder', 'before': '', 'after': prepared['destination'], 'type': 'text'}]
        elif operation == 'save-editor':
            if prepared.get('editor') is not None:
                if editor is not None:
                    raise ValueError('A combined review can save only one final editor choice. Review Editor settings again.')
                editor = copy.deepcopy(prepared['editor'])
                editor_private = copy.deepcopy(prepared.get('editor_private', {}))
                steps.append('editor')
        elif operation == 'assign-prompt':
            if prepared.get('prompt') is not None:
                if prompt is not None:
                    raise ValueError('A combined review can assign only one prompt add-on. Review its current instructions again.')
                prompt = copy.deepcopy(prepared['prompt'])
                steps.append('prompt')
        elif operation == 'install-system-packages':
            packages.extend(system_packages.package_names(prepared['packages']))
            steps.append('packages')
            summary = [{'label': 'Packages to install', 'before': [], 'after': prepared['packages'], 'type': 'packages'}]
        elif operation != 'update':
            raise ValueError(f'Cannot combine settings operation {operation!r} from {section}. Reload the settings form.')
        else:
            if prepared.get('changes') or prepared.get('skill_import'):
                steps.append('configuration')
            for key, value in prepared.get('changes', {}).items():
                if section == request_contract.DESTINATIONS and key == 'local_model_ports':
                    # A missing gateway needs replacement even if a stale
                    # configuration already lists the requested port.
                    requested_ports = value
                    continue
                if key in additive:
                    additive[key] = list(dict.fromkeys([*additive[key], *value]))
                    continue
                if key in _GUARDS:
                    if key in ('expected_connector_routes', 'expected_connector_instructions', 'expected_library_skills', 'expected_model_providers'):
                        old = guards.setdefault(key, {})
                        for name, grant in value.items():
                            if name in old and old[name] != grant:
                                raise ValueError(f'The reviewed {key} for {name} disagree. Reload the settings forms.')
                            old[name] = copy.deepcopy(grant)
                    elif key in guards and guards[key] != value:
                        raise ValueError(f'The reviewed {key} changed between sections. Reload the settings forms.')
                    else:
                        guards[key] = copy.deepcopy(value)
                    continue
                before = baseline.get(key, _ABSENT)
                if key == 'options' and prepared.get('web_keys'):
                    value = copy.deepcopy(value)
                    old_providers = baseline['options']['web_access']['providers']
                    for name, secret in prepared['web_keys'].items():
                        row = value['web_access']['providers'].get(name)
                        previous = old_providers.get(name)
                        if row and secret and (not previous or previous['endpoint'] != row['endpoint']):
                            # A supplied key is still an unsaved draft. The
                            # credential helper publishes readiness after save.
                            row['has_key'] = False
                if key in _CONNECTOR_LISTS:
                    # Each connector form owns its own membership, not the
                    # complete baseline list returned by its adapter.
                    for name in set(before) | set(value):
                        if (name in before) != (name in value):
                            path, selected = (key, name), name in value
                            if path in edits and edits[path] != selected:
                                raise ValueError(f'The selected settings for {name} disagree. Review its section again.')
                            edits[path] = selected
                    continue
                delta = _patch(before, value, (key,))
                for path, selected in delta.items():
                    if path in edits and edits[path] != selected:
                        raise ValueError(f'The selected settings for {" / ".join(path)} disagree. Review the affected sections again.')
                    edits[path] = selected
                if delta:
                    combined.setdefault(key, copy.deepcopy(before) if before is not _ABSENT else {})
            if prepared.get('skill_import'):
                if imports is not None:
                    raise ValueError('The skill discovery changed during review. Find skills again before applying.')
                imports = copy.deepcopy(prepared['skill_import'])
                skill_replacements.extend(prepared.get('skill_replacements', []))
        if summary or operation.startswith('profile-'):
            groups.append({'id': section, 'label': prepared['title'], 'changes': copy.deepcopy(summary)})
            section_steps[section] = steps
            single_completion = prepared.get('completion') or ('Packages installed.' if operation == 'install-system-packages'
                                                               else prepared['title'] + ' updated.')
        if prepared.get('web_keys'):
            steps.append('save-keys')
        if prepared.get('clear_keys'):
            steps.append('clear-keys')
        for name, value in prepared.get('web_keys', {}).items():
            keys[name] = value
        clear.update(prepared.get('clear_keys', []))
        instructions.extend(prepared.get('instructions', []))
    for path, value in edits.items():
        if path[0] in _CONNECTOR_LISTS:
            continue
        _put(combined, path, value)
    # Validate search membership once, after all provider and order edits.
    if any(path[:2] == ('options', 'web_access') for path in edits):
        from . import web_access
        search = combined['options']['web_access']
        if ('options', 'web_access', 'mode') not in edits:
            web_access.reconcile_removal(search)
        combined['options']['web_access'] = web_access.settings(search)
    if any(path[0] == 'connector_ids' for path in edits):
        members = set(baseline['connector_ids'])
        for path, enabled in edits.items():
            if path[0] == 'connector_ids':
                (members.add if enabled else members.discard)(path[1])
        combined['connector_ids'] = sorted(members)
    elif 'connector_operations' in combined:
        # The connector validator requires explicit membership alongside
        # operation changes, even when that membership did not change.
        combined['connector_ids'] = list(baseline['connector_ids'])
    combined.update(guards)
    combined.update({key:value for key,value in additive.items() if value})
    if imports:
        from . import skill_library
        names = [row['name'] for row in skill_library.selections(additive['library_skills'])]
        names.extend(row['name'] for row in imports['rows'])
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError('Choose one version of each skill across the library and imported source: ' + ', '.join(duplicates))
    shortcuts = {'approval_model', 'native_approval', *primary_workspace.WEB_SEARCH_OPTIONS.values()}
    selected = {key: combined.pop(key) for key in list(combined) if key in shortcuts}
    if selected and (combined or len(selected) > 1 or imports or profile):
        combined['options'] = {**options(combined.get('options', config.get('options'))), **selected}
    else:
        combined.update(selected)
    combined = settings_plan.local_port_changes(config, state, combined)
    if requested_ports is not _ABSENT:
        # This is a network grant. The model form would also install a
        # provider and grant destinations for unrelated saved ports.
        combined['local_model_ports'] = requested_ports
    combined = settings_plan.normalize_mode(config, state, combined)
    previous_rules = combined.get('allowlist', (Path(state) / 'allowlist.txt').read_text())
    combined = model_providers.network_changes(config, state, combined)
    provider_rules = combined.get('allowlist', previous_rules)
    combined = settings_plan.normalize(config, state, combined)
    if 'model_providers' in combined:
        providers = combined['model_providers']
        ordered = [name for name in baseline['model_providers'] if name in providers]
        ordered.extend(sorted(providers.keys() - baseline['model_providers'].keys()))
        combined['model_providers'] = {name: providers[name] for name in ordered}
    if provider_rules != previous_rules:
        groups.append({'id': 'provider-destinations', 'label': 'Provider destinations', 'changes': [
            {'label': 'Additional allowed destinations', 'type': 'textarea', 'before': previous_rules, 'after': provider_rules}]})
        section_steps['provider-destinations'] = ['configuration']
    if 'local_model_ports' in combined:
        from . import sandbox
        # Voice normalization also owns gateway destinations. Validate only
        # after both chat and speech have contributed their final rules.
        text = combined['allowlist'] if 'allowlist' in combined else (Path(state) / 'allowlist.txt').read_text()
        sandbox.configure_local_gateway({**config, **combined}, combined['local_model_ports'], sandbox.parse_rules(text))
    return {'operation': 'batch', 'title': 'Settings changes', 'changes': combined,
            'groups': groups, 'sections': [row['id'] for row in groups],
            'section_steps': section_steps,
            'packages': system_packages.package_names(packages) if packages else [],
            'web_keys': keys, 'clear_keys': sorted(clear),
            **({'skill_import': imports} if imports else {}),
            **({'skill_replacements': sorted(set(skill_replacements))} if skill_replacements else {}),
            **({'profile': profile} if profile else {}),
            **({'prompt': prompt} if prompt is not None else {}),
            **({'editor': editor, 'editor_private': editor_private} if editor is not None else {}),
            'instructions': instructions,
            'completion': single_completion if len(groups) == 1 and single_completion else 'All reviewed settings changes applied.'}


def prepare_profile(service, config, state, values):
    """Review the attached profile with the same rules in either client."""
    import secrets
    from . import profile_edit
    plan = {'revision': settings_plan.revision(state), 'id': secrets.token_hex(16),
            'runtime_effect': 'replace'}
    if not config.get(profile_edit.EDIT):
        if (not isinstance(values, dict) or set(values) != {'destination'}
                or not isinstance(values['destination'], str) or not values['destination'].strip()):
            raise ValueError('Enter a new or empty folder in Folder for editable copy.')
        folder, _ = profile_edit.fork_destination(config, state, values['destination'].strip())
        return {**plan, 'operation': 'profile-fork', 'destination': str(folder),
                'title': profile_edit.MAKE_EDITABLE.removesuffix('…'), 'completion': 'Editable profile ready.',
                'notes': [f'Factory will attach {folder} as {profile_edit.PATH} in the sandbox.',
                          *profile_edit.consequences(config)]}
    if values != {}:
        raise ValueError('Review profile changes uses the attached profile folder and accepts no other settings. Reload the form.')
    reviewed = service.review_profile(state.name)
    return {**plan, 'operation': 'profile-apply', 'title': profile_edit.APPLY_CHANGES,
            'completion': 'Profile changes applied.', 'profile_revision': reviewed['revision'],
            'runtime_effect': 'replace' if reviewed['changes'] else 'none',
            'notes': (['Factory builds images first, then prepares services before replacing the main agent sandbox.',
                       *profile_edit.consequences(config, reviewed)] if reviewed['changes'] else
                      ['These files match the applied profile. There are no changes to apply.']),
            **{key: reviewed[key] for key in ('changes', 'diff', 'added_services', 'removed_services',
                                              'replaced_services', 'retained_volumes', 'shared_with')}}


def prepare_forms(service, name, forms, *, discovery=None, editor_private=None, search_private=None):
    """Compile one global review from the Web UI or TUI's preserved form drafts."""
    import secrets
    from . import browser_features, operation_locks, search_credentials, settings_controls
    if not isinstance(forms, list) or not forms:
        raise ValueError('Choose settings to change before reviewing them.')
    if any(not isinstance(row, dict) or set(row) != {'section', 'values'}
           or not isinstance(row['section'], str) or not isinstance(row['values'], dict) for row in forms):
        raise ValueError('Each settings draft must name its section and selected values. Reload the settings form.')
    identifiers = [row['section'] for row in forms]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('A settings section was supplied more than once. Review each section once.')
    entered = search_credentials.private(search_private) if search_private is not None else {}
    if any('search-provider:' + name not in identifiers for name in entered):
        raise ValueError('Each entered Web Search key requires its own displayed provider section.')
    with operation_locks.sandbox(name, 'review settings for'):
        state, config = service.state / name, service.config(name)
        prepared = []
        for row in forms:
            key = row['section']
            if key == 'profile':
                value = prepare_profile(service, config, state, row['values'])
            elif key == 'advisors':
                from . import advisor_controls
                value = advisor_controls.prepare(config, row['values'])
            elif key == 'editor':
                from . import editor_controls
                value = editor_controls.prepare(config, state, row['values'], editor_private)
            elif key == 'environment':
                value = settings_controls.prepare_environment(config, state, row['values'])
            elif key.startswith('skills-candidates:'):
                value = browser_features.prepare_import(config, discovery, row)
            else:
                fields = row['values']
                if key.startswith('search-provider:') and key.removeprefix('search-provider:') in entered:
                    fields = {**fields, 'api_key': entered[key.removeprefix('search-provider:')]}
                if (key == 'web-search' or key.startswith('search-provider:')) and primary_workspace.agent(config) in ('pi', 'hermes'):
                    value = browser_features.prepare_search(config, key, fields, batch=True)
                else:
                    value = settings_controls.prepare(config, state, key, fields)
            prepared.append((key, value))
        plan = preview(service, name, compose(config, state, prepared))
        return {**plan, 'review_groups': grouped_review(plan['groups'], profile=plan.get('profile')), 'id': secrets.token_hex(16)}


def grouped_review(groups, *, profile=None):
    """Preserve parent categories when several provider or connector forms change."""
    from . import settings_catalog, web_access
    result, categories = [], {}
    for group in groups:
        identifier = group['id']
        if identifier == 'profile' and profile and profile['operation'] == 'profile-apply':
            rows = [{'label': label, 'type': 'text', 'before': '', 'after': profile[key]}
                    for key, label in (('changes', 'Changed files'), ('added_services', 'Services to add'),
                                       ('replaced_services', 'Services to replace'), ('removed_services', 'Services to remove'),
                                       ('retained_volumes', 'Retained service volumes'), ('shared_with', 'Other sandboxes sharing this folder'))
                    if profile[key]]
            result.append({**group, 'changes': rows, 'file_diff': profile['diff']})
            continue
        category = ('web-search' if identifier == 'web-search' or identifier.startswith('search-provider:') else
                    'models' if identifier in ('models', 'provider-destinations') or identifier.startswith('model-provider:') else
                    'connectors' if identifier.startswith('connector:') else
                    'skills' if identifier == 'skills' or identifier.startswith('skills-candidates:') else None)
        if category is None:
            result.append(group)
            continue
        if category not in categories:
            label = settings_catalog.WEB_SEARCH_LABEL if category == 'web-search' else settings_catalog.CATEGORIES[category].label
            parent = categories[category] = {'id':category, 'label':label, 'children':[]}
            result.append(parent)
        child = copy.deepcopy(group)
        if identifier.startswith('search-provider:'):
            child['label'] = web_access.SERVICES[identifier.removeprefix('search-provider:')][0]
        elif identifier == 'web-search':
            child['label'] = 'Search settings'
        elif identifier == 'skills':
            child['label'] = 'Selected skills'
        elif identifier == 'models':
            child['label'] = 'Local models and voice'
        categories[category]['children'].append(child)
    return result


def configuration(config, state, changes):
    """Validate individual guards before compiling one replacement configuration."""
    from . import connector_settings, operations, sandbox
    state = Path(state)
    selected = copy.deepcopy(changes)
    if 'env_file' in selected:
        sandbox.validate_env(selected['env_file'], state_root=state.parent, canonical=True)
    allowed = sandbox.EDITABLE_SETTINGS | _GUARDS | {'connector_ids', 'connector_operations'}
    if len(selected) == 1:
        allowed |= {'approval_model', 'native_approval', *primary_workspace.WEB_SEARCH_OPTIONS.values()}
    unknown = set(selected) - allowed
    if unknown:
        raise ValueError('Unknown editable sandbox settings: ' + ', '.join(sorted(unknown)))
    if {'expected_aws_access', 'expected_aws_installation'} & selected.keys():
        aws = {key: selected[key] for key in ('aws_access', 'expected_aws_access', 'expected_aws_installation') if key in selected}
        operations.Service(state.parent).preview_settings(state.name, aws)
        selected.pop('expected_aws_access', None)
        selected.pop('expected_aws_installation', None)
    if {'connector_ids', 'connector_operations'} & selected.keys():
        grants = {key: selected[key] for key in selected if key.startswith(('connector_', 'expected_connector_'))}
        connector_settings.preview(config, state, grants)
        # The grants and manifests are checked together again during staging.
        for key in list(selected):
            if key.startswith('expected_connector_'):
                selected.pop(key)
    return selected


def preview(service, name, plan):
    """Review every section and the final configuration before any mutation."""
    from . import sandbox
    state = service.state / name
    config = service.config(name)
    changes = configuration(config, state, plan['changes'])
    # An import has reviewed source/digest metadata but no installed library
    # IDs until Apply. It still needs a build/replacement review on its own.
    reviewed_changes = {**changes, 'library_skills':changes.get('library_skills', [])} if plan.get('skill_import') else changes
    reviewed = service.preview_settings(name, reviewed_changes)
    notes = list(reviewed['notes']) if reviewed_changes else []
    if 'local_model_ports' in changes and request_contract.DESTINATIONS not in plan.get('sections', ()):
        notes.append('Connects selected host-local model ports through the model gateway and adds their required destinations. Other network rules are kept.'
                     if changes['local_model_ports'] else 'Turns off local chat-model discovery. Voice input keeps its own speech-service setting.'
                     + (' Unrestricted networking has no active allowlist.' if changes.get('network', config.get('network', 'allowlist')) == 'unrestricted' else ' Other network rules are kept.'))
    if plan.get('skill_replacements'):
        notes.append('Replaces the installed versions of: ' + ', '.join(plan['skill_replacements']) + '.')
    effect = reviewed['runtime_effect'] if reviewed_changes else 'none'
    if 'editor' in plan:
        from . import editor_controls
        editor_controls.candidate(state, plan['editor'], plan.get('editor_private'))
        notes.append('Saves host-side editor preferences. If the browser editor is open, applying closes it and interrupts its active reply. Saved conversations and project files are kept; Open uses the selected client.')
        if effect == 'none':
            effect = 'editor'
    if 'prompt' in plan:
        from . import prompt_library
        selected = plan['prompt']
        if not isinstance(selected, dict) or selected.keys() != {'value', 'expected'}:
            raise ValueError('The prompt stage must include the reviewed instructions and previous sandbox copy. Review the prompt section again.')
        prompt_library.prompt(selected['value'])
        prompt_library.prompt(selected['expected'])
        if prompt_library.selection(state) != selected['expected']:
            raise ValueError('The sandbox prompt add-on changed after review. Review its current instructions; no settings were applied.')
        notes.append('Saves a separate sandbox copy of the reviewed instructions. Pi reads it on its next turn; other agents use it when next opened. Library entries and custom drafts are kept.')
        if effect == 'none':
            effect = 'prompt'
    if plan.get('profile'):
        from . import profile_edit
        profile = plan['profile']
        mount_config = {**config, **changes}
        if profile['operation'] == 'profile-apply':
            profile_edit._folder(config[profile_edit.EDIT]['path'], mount_config, state)
            profile_edit.prepare_apply(config, state, profile['profile_revision'])
        elif profile['operation'] == 'profile-fork':
            profile_edit.fork_destination(mount_config, state, profile['destination'], reviewed=True)
        if profile['runtime_effect'] != 'none':
            effect = 'replace'
        notes.extend(profile.get('notes', []))
    if plan.get('packages') or plan.get('web_keys') or plan.get('clear_keys'):
        container = sandbox.inspect(config, sandbox.names(config)[0])
        if not container or not container['State']['Running']:
            raise ValueError('Start this sandbox before applying package installation or Web Search API key changes. No settings were applied.')
    if plan.get('packages'):
        notes.extend(system_packages.REQUEST_NOTES)
        if effect == 'none':
            effect = 'install'
    if (plan.get('web_keys') or plan.get('clear_keys')) and effect == 'none':
        effect = 'credentials'
    if effect == 'replace':
        notes.append('Files stored only in the old container, including manually installed system packages, will be removed.')
    return {**plan, **({'completion':reviewed['completion']} if len(plan.get('groups', [])) == 1 and reviewed_changes and reviewed.get('completion') else {}),
            'revision': reviewed['revision'], 'runtime_effect': effect,
            'notes': list(dict.fromkeys(notes)) or ['No settings changed.'],
            'information': list(system_packages.INSTALL_NOTES) if plan.get('packages') else []}


def apply_configuration(config, state, plan, *, apply_gate=None):
    """Apply the final configuration with at most one workspace replacement."""
    from . import profile_edit, profile_services, sandbox, updating
    changes = configuration(config, state, plan['changes'])
    profile = plan.get('profile')
    if profile and profile['runtime_effect'] == 'none':
        profile = None
    external = bool({'connector_ids', 'connector_operations'} & changes.keys())
    connector_only = external and set(changes) <= {'connector_ids', 'connector_operations'}
    if not profile and (not external or connector_only):
        # Preserve existing live-only and next-launch optimizations.
        aws_only = set(plan['changes']) <= {'aws_access', 'expected_aws_access', 'expected_aws_installation'}
        sandbox.apply_settings(config, state, plan['changes'] if connector_only or aws_only else changes, apply_gate=apply_gate)
        return
    base, pending = config, None
    if profile:
        if profile['operation'] == 'profile-fork':
            base, pending, _ = profile_edit.prepare_fork(config, state, profile['destination'], reviewed=True)
        elif profile['operation'] == 'profile-apply':
            base, _ = profile_edit.prepare_apply(config, state, profile['profile_revision'])
        else:
            raise ValueError(f'Unknown profile operation {profile["operation"]!r}. Review the profile again.')
    updated, text = sandbox.prepare_settings(base, state, changes)
    profile_services.validate_update(config, updated, allow_service_changes=bool(profile))
    grants = {key: value for key, value in plan['changes'].items()
              if key.startswith(('connector_', 'expected_connector_'))} if external else None
    try:
        _replace_configuration(config, updated, state, text, grants, bool(profile), apply_gate)
    except updating.UpdateCancelled:
        return
    if pending:
        pending.unlink(missing_ok=True)


def _replace_configuration(config, updated, state, text, grants, profile, apply_gate):
    from . import aws_access, profile_replacement, profile_runtime, profile_services, sandbox, updating
    with sandbox.image_graph(updated):
        # The journal owns manifests before they are staged or used by a build.
        # A failed rollback or post-commit cleanup keeps those files until normal
        # Start recovery can finish the same recorded transaction.
        with profile_replacement.prepared_services(config, updated, state, defer_preparation=True,
                                                   connector_changes=grants) as prepare:
            sandbox.build(updated, state)
            if not updating.begin_apply(apply_gate):
                raise updating.UpdateCancelled()
            prepare()
            profile_runtime.select(updated, state)
            profile_services.up(updated, state)
            profile_services.ready(updated, state, check_ssh=False)
            if updated.get('aws_access') and not config.get('aws_access'):
                aws_access.up(updated, state)
            profile_replacement.apply(config, updated, state, text=text,
                                      allow_service_changes=profile, retain_previous=True)


def receipt_path(state, identifier):
    from .containers.dev.shared.request_contract import identifier as valid_identifier
    return Path(state) / 'browser-controls' / 'results' / (valid_identifier(identifier) + '.json')


def read_result(state, identifier):
    path = receipt_path(state, identifier)
    try:
        value = json.loads(path.read_text())
        if (not isinstance(value, dict) or value.get('id') != identifier
                or value.get('status') not in ('running', 'succeeded', 'failed', 'uncertain') or not isinstance(value.get('steps'), list)
                or any(not isinstance(row, dict) or row.get('id') not in ('clear-keys', 'configuration', 'prompt', 'editor', 'save-keys', 'packages')
                       or not isinstance(row.get('label'), str)
                       or row.get('status') not in ('pending', 'running', 'completed', 'failed', 'restored', 'uncertain') for row in value['steps'])):
            raise ValueError('the result must identify this job and contain recognized execution steps and outcomes')
        return value
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ValueError(f'Cannot read the settings execution result at {path}: {error}. '
                         'Review current settings and the job diagnostic before retrying; its effects must not be replayed automatically.') from error


def execute(state, plan, revision, identifier, lock_fd, keys=None, *, manager_job=None, editor_private=None):
    if manager_job:
        from . import manager_jobs, search_credentials
        if plan.get('manager_job') != manager_job or identifier != manager_job:
            raise ValueError('The web settings execution does not match its independently admitted worker identity.')
        with manager_jobs.execution(state, manager_job, plan, revision) as (publish, binding):
            try:
                effective = search_credentials.worker_keys(manager_jobs.Store(Path(state).parent), manager_job,
                                                           {} if keys is None else keys)
                return _execute(state, plan, revision, identifier, lock_fd, effective, publish=publish, manager_binding=binding, editor_private=editor_private)
            except Exception as error:
                detail = str(error)
                for private in (editor_private, keys):
                    for secret in private.values() if isinstance(private, dict) else ():
                        if isinstance(secret, str) and secret:
                            detail = detail.replace(secret, '[redacted]')
                if detail != str(error):
                    raise ValueError(detail) from None
                raise
    if plan.get('manager_job'):
        raise ValueError('A web settings plan requires its independently admitted worker identity.')
    return _execute(state, plan, revision, identifier, lock_fd, keys, editor_private=editor_private)


def _execute(state, plan, revision, identifier, lock_fd, keys=None, *, publish=None, manager_binding=None, editor_private=None):
    """Run ordered, journaled effects once; never replay an uncertain install."""
    from . import browser_features, operation_locks, operations, runtime_context, sandbox, settings_jobs, skill_library
    from .request_access import _write as write_json
    state = Path(state)
    keys = keys or {}
    editor_private = {} if editor_private is None else editor_private
    if not isinstance(editor_private, dict):
        raise ValueError('The editor worker credential handoff must be a JSON object. No changes were started.')
    service = operations.Service(state.parent)
    file = receipt_path(state, identifier)
    stages = ([('clear-keys', 'Remove keys for changed providers')] if plan.get('clear_keys') else [])
    if plan.get('changes') or plan.get('profile', {}).get('runtime_effect', 'none') != 'none' or plan.get('skill_import'):
        stages.append(('configuration', 'Apply settings'))
    if 'prompt' in plan:
        stages.append(('prompt', 'Save prompt add-on'))
    if 'editor' in plan:
        stages.append(('editor', 'Save editor settings'))
    if keys:
        stages.append(('save-keys', 'Save Web Search keys'))
    if plan.get('packages'):
        stages.append(('packages', 'Install system packages'))
    receipt = {'id': identifier, 'status': 'running',
               'steps': [{'id': key, 'label': label, 'status': 'pending'} for key, label in stages]}
    if manager_binding:
        receipt['manager'] = manager_binding
    redactions = [value for value in (*keys.values(), *editor_private.values()) if isinstance(value, str) and value]

    def redact(value):
        for secret in redactions:
            value = value.replace(secret, '[redacted]')
        return value

    child = {}

    def save_receipt():
        try:
            write_json(file, receipt)
        except BaseException as error:
            if publish:
                # Preserve confirmed effects in independent host storage even
                # when the sandbox-local receipt cannot be written. Completion
                # still belongs to the owner after rollback/cleanup has finished.
                publish({**receipt, 'status': 'running', 'recording_error':
                         f'Cannot save the sandbox receipt at {file}: {redact(str(error))}. The root job retains its confirmed steps.'})
            raise
        else:
            if publish:
                publish(receipt)

    def save_keys(values, providers):
        expected = {name: providers[name]['endpoint'] for name in values}
        result = subprocess.run(settings_jobs.command(state, 'web-key', state.name, '--keys-stdin',
                                '--expected-endpoints', json.dumps(expected)),
                                input=json.dumps(values), capture_output=True, text=True, **child)
        if result.returncode:
            raise ValueError(f'Cannot save Web Search keys (exit {result.returncode}): '
                             + redact(result.stderr or result.stdout or 'No diagnostic output was returned.'))

    with operation_locks.sandbox(state.name, 'apply the reviewed settings to'):
        child.update(operation_locks.factory_child(state.name))
        child['pass_fds'] = tuple(dict.fromkeys((*child.get('pass_fds', ()), lock_fd)))
        from . import editor_controls
        editor_value = (editor_controls.verify_private(state, plan, editor_private, plan.get('manager_job'))
                        if 'editor' in plan or editor_private else None)
        if editor_value and editor_value['password_hash']:
            redactions.append(editor_value['password_hash'])
        sandbox.recover_profile(service.config(state.name), state)
        settings_plan.check(state, revision)
        if plan.get('settings_request'):
            from . import settings_requests
            if keys or editor_private:
                raise ValueError('Settings requests cannot supply private credentials.')
            executable = settings_requests.execution(plan)
            settings_requests.verify_worker(state, plan['settings_request'], executable, revision)
            receipt.update(binding=plan['settings_request'], revision=revision,
                           operation_digest=settings_requests.operation_digest(executable))
        # Recheck the whole review before clearing a key, importing a skill or
        # changing a live configuration. A package install requires a running
        # workspace even when another section would recreate it.
        preview(service, state.name, {**plan, 'web_keys': keys, 'editor_private':editor_controls.private(
            {key:value for key,value in editor_private.items() if key == 'password'})})
        if file.exists():
            raise ValueError(f'Settings job {identifier} already has an execution receipt. Review its result before starting a new job.')
        original = service.config(state.name)
        original_search = options(original.get('options'))['web_access']
        desired_search = options(plan.get('changes', {}).get('options', original.get('options')))['web_access']
        old_keys = {}
        if keys or plan.get('clear_keys'):
            verified = subprocess.run(settings_jobs.command(state, 'web-key', state.name, '--bindings'),
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, **child)
            if verified.returncode:
                raise ValueError(f'Cannot verify the running Web Search key helper (exit {verified.returncode}): '
                                 + redact(verified.stderr or verified.stdout or 'No diagnostic output was returned.'))
            binding = json.loads(verified.stdout)
            if not isinstance(binding, dict) or binding.get('expected_endpoints') is not True:
                raise ValueError('The running Web Search helper cannot verify reviewed endpoints. '
                                 'Apply Container updates before changing keys in a combined review. No keys were sent.')
        if plan.get('clear_keys'):
            result = subprocess.run(settings_jobs.command(state, 'web-key', state.name, '--export-keys'),
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, **child)
            if result.returncode:
                raise ValueError(f'Cannot preserve Web Search keys (exit {result.returncode}): '
                                 + redact(result.stderr or result.stdout or 'No diagnostic output was returned.'))
            try:
                old_keys = browser_features.web_access.matching_keys(json.loads(result.stdout), original_search)
            except ValueError as error:
                raise ValueError(f'Cannot preserve Web Search keys: {error}. No settings were applied.') from None
            redactions.extend(value for value in old_keys.values() if value)
        save_receipt()
        current = None
        try:
            for current in receipt['steps']:
                current['status'] = 'running'
                save_receipt()
                if current['id'] == 'clear-keys':
                    save_keys({name: '' for name in plan['clear_keys']}, original_search['providers'])
                elif current['id'] == 'save-keys':
                    save_keys(keys, desired_search['providers'])
                elif current['id'] == 'configuration':
                    if plan.get('skill_import'):
                        identifiers = browser_features.import_skills(plan['skill_import'])
                        plan = copy.deepcopy(plan)
                        plan['changes']['library_skills'] = list(dict.fromkeys([
                            *plan['changes'].get('library_skills', []), *identifiers]))
                        plan['changes']['expected_library_skills'] = {
                            **plan['changes'].get('expected_library_skills', {}),
                            **{row['id']: skill_library.selection_revision(row) for row in plan['skill_import']['rows']}}
                    # Publish a successful configuration even if a later key
                    # save or APT installation fails. Its receipt remains true.
                    with runtime_context.applied(state, require_save=True):
                        apply_configuration(service.config(state.name), state, plan)
                elif current['id'] == 'prompt':
                    service.assign_prompt(state.name, plan['prompt']['value'], expected=plan['prompt']['expected'])
                elif current['id'] == 'editor':
                    service.save_editor(state.name, editor_value, expected=plan['editor']['expected'])
                else:
                    system_packages.install(service.config(state.name), plan['packages'], None, state=state, pass_fds=child['pass_fds'])
                current['status'] = 'completed'
                save_receipt()
            receipt['status'] = 'succeeded'
            save_receipt()
        except BaseException as error:
            from . import editor_settings, prompt_library
            uncertain = isinstance(error, (prompt_library.AssignmentUncertain, editor_settings.EditorSaveUncertain))
            activity_failure = current is not None and current['id'] == 'prompt' and isinstance(error, operations.PromptActivityError)
            if activity_failure:
                current['status'] = 'completed'
            receipt.update(status='uncertain' if uncertain else 'failed', error=redact(str(error)))
            confirmed = current is not None and current['status'] == 'completed'
            if confirmed:
                receipt['recording_error'] = (redact(str(error)) if activity_failure else
                    f'{current["label"]} completed, but Factory could not record its result '
                    f'at {file}: {redact(str(error))}. Review the current settings before retrying.')
            elif current is not None:
                current.update(status='uncertain' if uncertain else 'failed', error=redact(str(error)))
            if (not confirmed and current and current['id'] in ('configuration', 'clear-keys') and plan.get('clear_keys')
                    and not (state / 'profile-preparation').exists()):
                # A failed replacement can restore the old endpoint. Restore
                # only keys still bound to that endpoint, never to a new one.
                now = options(service.config(state.name).get('options'))['web_access']['providers']
                old = original_search['providers']
                restore = {name: old_keys[name] for name in plan['clear_keys']
                           if name in old_keys and name in old and name in now
                           and old[name]['endpoint'] == now[name]['endpoint']}
                if restore:
                    try:
                        save_keys(restore, old)
                        receipt['steps'][0]['status'] = 'restored'
                    except Exception as recovery:
                        current['error'] += '\n' + redact(str(recovery))
                        save_receipt()
                        raise ValueError(current['error']) from error
            try:
                save_receipt()
            except OSError as recording:
                detail = receipt.get('recording_error', redact(str(error)))
                raise ValueError(f'{detail} The execution receipt at {file} could not be saved: '
                                 f'{recording}. Its last unconfirmed step must not be retried automatically.') from error
            if confirmed:
                raise ValueError(receipt['recording_error']) from error
            if isinstance(error, Exception) and redact(str(error)) != str(error):
                raise ValueError(redact(str(error))) from None
            raise
    return receipt


def main():
    import sys
    state, revision, identifier, lock_fd, *extra = sys.argv[1:]
    if len(extra) > 1:
        raise ValueError("Unexpected settings worker arguments; no operation was started.")
    value = json.load(sys.stdin)
    try:
        execute(Path(state), value['plan'], revision, identifier, int(lock_fd), value.get('keys', {}),
                **({'manager_job': extra[0]} if extra else {}), editor_private=value.get('editor_private',{}))
    except Exception as error:
        diagnostic = str(error)
        for key in (item for field in ('keys','editor_private') if isinstance(value.get(field), dict) for item in value[field].values()):
            if isinstance(key,str) and key:
                diagnostic = diagnostic.replace(key, '[redacted]')
        print(diagnostic, file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

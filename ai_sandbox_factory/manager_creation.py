"""Native creation drafts and jobs using Factory's reservation/cleanup supervisor."""
from contextlib import ExitStack, contextmanager
import copy
import hmac
import json
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from types import SimpleNamespace

from . import (cli_lifecycle, creation, creation_defaults, editor_settings, folders, manager_jobs, manager_lifecycle,
               operations, operation_locks, primary_workspace, prompt_controls, registry, sandbox, settings_catalog, web_access)
from . import gpu_access, local_chat, simple_setup, voice_output
from . import manager_creation_choices as creation_choices, manager_creation_import as archive_import
from . import creation_workspace, manager_creation_setup as setup
from .manager_store import atomic_json, identifier, sandbox_instance
from .sandbox_options import SANDBOX_NAME, SANDBOX_NAME_ERROR, options

NAMESPACE = '@creation'
TEXT_FIELDS = frozenset(('name', 'workspace', 'profile', 'primary_agent', 'primary_auth', 'network',
                        'memory', 'engine', 'image_source', 'editor', 'local_model_ports', 'working_directory',
                        'source', 'source_instance', 'source_revision', 'env_file', 'pi_config', *prompt_controls.FIELDS))
GUIDED_FIELDS = frozenset(('simple_source', 'saved_ports', 'local_chat_model', 'local_chat_port'))
BOOL_FIELDS = frozenset(('browser','allow_uploads','mkdir','open_editor','simple','guided'))
REVIEW_OPTIONS = {
    'approval-settings': {'approval_model': 'Reviewer model'},
    'network-settings': {'codex_web_search': 'Codex Web Search', 'claude_web_search': 'Claude Web Search', 'agy_web_search': 'Antigravity Web Search'},
    'models': {'voice_input_source': 'Speech service', 'voice_input_url': 'Speech endpoint',
               'voice_input_port': 'Speech service port', 'voice_input_language': 'Speech language'},
    'communications': {'communications': 'Channel connections'},
    'document-search': {'knowledge_embedding': 'Embedding service', 'knowledge_embedding_provider': 'Embedding provider',
                        'knowledge_embedding_url': 'Embedding endpoint', 'knowledge_embedding_model': 'Embedding model'},
    'connectors': {'git_identity': 'Git commit author'},
}


def receipt_text(receipt):
    # A creation form contains scalar fields and row lists. Keep the native
    # receipt intact as one canonical text field, including both target paths.
    return json.dumps(receipt, sort_keys=True, separators=(',', ':'))


def safe_values(value):
    if not isinstance(value, dict) or set(value) - (TEXT_FIELDS | GUIDED_FIELDS | BOOL_FIELDS | {'extra_folders', 'defaults_receipt', 'archive_path', 'archive_request', 'import_id'}):
        raise ValueError('Creation drafts accept only the displayed non-credential sandbox fields. Enter credentials through their dedicated setup controls.')
    if 'archive_path' in value or 'archive_request' in value:
        if not isinstance(value.get('archive_path'), str):
            raise ValueError('Choose the archive path on the computer running Factory.')
        identifier(value.get('archive_request'))
    if 'import_id' in value:
        identifier(value.get('import_id'))
        if value.get('defaults_receipt') or any(value.get(key) for key in ('source', 'source_instance', 'source_revision')):
            raise ValueError('Choose one creation source for this settings import.')
    if value.get('simple') and not value.get('guided'):
        raise ValueError('Start Simple setup with its own defaults or continue editing in Expert.')
    if value.get('guided') and (value.get('source') or value.get('import_id')):
        raise ValueError('Open copied or imported settings in Expert to review the full configuration.')
    result = copy.deepcopy(value)
    for key, item in value.items():
        if key == 'defaults_receipt':
            try:
                receipt = json.loads(item) if isinstance(item, str) else None
            except ValueError:
                receipt = None
            if (value.get('source') or not isinstance(receipt, dict) or set(receipt) != {'path','keys_path','revision'}
                    or not all(isinstance(v, str) for v in receipt.values())
                    or not all(Path(receipt[k]).is_absolute() for k in ('path','keys_path'))
                    or not re.fullmatch(r'[0-9a-f]{64}', receipt['revision']) or receipt_text(receipt) != item):
                raise ValueError('Use the workstation defaults receipt supplied for this New sandbox form.')
        if key == 'extra_folders':
            result[key] = folders.draft_rows(item)
        if (key in TEXT_FIELDS | GUIDED_FIELDS and not isinstance(item, str)) or (key in BOOL_FIELDS and type(item) is not bool):
            raise ValueError(f'Creation field {key!r} must be {"text" if key in TEXT_FIELDS else "true or false"}. Keep the draft and correct that field.')
    return result


def project(draft):
    return {key: str(draft.get(key) or '') for key in TEXT_FIELDS - {'source', 'source_instance', 'source_revision'}} | {
        'editor': draft.get('editor', {}).get('mode', 'browser'),
        'browser': options(draft.get('options'))['browser'],
        'open_editor': bool(draft.get('open_editor', False)), 'mkdir': False,
        'allow_uploads':draft.get('editor',{}).get('allow_uploads',False),
        'extra_folders': folders.draft_rows(draft.get('extra_folders', [])),
        'working_directory': draft.get('working_directory') or '.',
        **prompt_controls.defaults(draft.get('system_prompt')),
        'source': '', 'source_instance': '', 'source_revision': ''}


def form_choices(application):
    profiles = []
    for name, description in registry.choices('profile').items():
        data = registry.manifest('profile', registry.resolve('profile', name))
        profiles.append({'id': name, 'label': name, 'description': description,
                         'agents': data.get('agents', list(primary_workspace.AGENTS) if name == 'base' else ['pi'])})
    drafts = []
    for row in application.store.list('drafts'):
        if row['name'] == NAMESPACE:
            fields = row['sections'][0]['values']
            drafts.append({key: row[key] for key in ('id', 'revision', 'updated')} | {
                'label': fields.get('name') or 'Untitled sandbox', 'source': ('Settings ZIP' if fields.get('import_id') else fields.get('source', ''))})
    return {'profiles': profiles, 'agents': list(primary_workspace.AGENTS.items()), 'drafts': drafts,
            'copy_sign_in_agents': [name for name in primary_workspace.AGENTS if primary_workspace.can_copy_sign_in(name)]}


def _source_key_providers(config):
    return [p for p, row in options(config.get('options'))['web_access']['providers'].items() if row['has_key']]


def _connector_manifests(config, state):
    from . import connectors
    return {name: connectors._read(state / 'connector-manifests' / (name + '.json'), name)[1]
            for name in config.get('connector_ids', [])}


def _controls(values, baseline, *, source_has_keys=(), form_values=None, gpu_inventory=None):
    if values.get('guided'):
        baseline = simple_setup.defaults()
    agent = primary_workspace.agent(values)
    profile = sandbox.load_profile(values['profile'])
    if values.get('source'):
        draft = operations.copy_for_agent(baseline, agent)
        draft['_source_has_search_keys'] = source_has_keys
    else:
        draft = operations.preset(values['profile'], baseline, profile.get('defaults'))
        if not primary_workspace.uses_inference(agent):
            draft['options'] = options({key: draft['options'][key] for key in ('git_identity', 'website_groups')})
    draft['primary_agent'] = agent
    if agent == 'hermes':
        draft['options']['web_access'] = web_access.hermes_settings(draft['options']['web_access'])
    draft['local_model_ports'] = values.get('local_model_ports', draft.get('local_model_ports')) or None
    draft['editor'] = {**draft.get('editor', {}), 'mode': values.get('editor', 'browser')}
    records = baseline.get('model_providers', [])
    return creation_choices.controls(draft, profile, gpu_inventory=gpu_inventory) + setup.controls(
        draft, records if isinstance(records, list) else [], form_values=form_values)


def choices(application, body):
    if set(body) - {'sections'} != {'values'}:
        raise ValueError('Select a creation baseline, coding agent and profile.')
    forms = setup.routing_values(body.get('sections', []))
    values = safe_values(body['values'])
    if values.get('import_id'):
        return archive_import.describe(application, values, form_values=forms)
    if source := values.get('source'):
        with application.sandbox(source, values.get('source_instance')) as (state, _, config):
            manager_lifecycle.check_recovery(state)
            record = {'name': source, 'config': config}
            if operations.copy_revision(record, application.store.root) != values.get('source_revision'):
                raise ValueError('The source sandbox changed. Its creation draft is kept.')
            baseline = operations.copy_draft(record, application.store.root)
            if config.get('connector_ids'):
                baseline['_creation_connector_manifests'] = _connector_manifests(config, state)
            controls = _controls(values, baseline, source_has_keys=_source_key_providers(config), form_values=forms)
    else:
        baseline = creation_defaults.snapshot(search_status=primary_workspace.agent(values) in ('pi', 'hermes'))
        if receipt_text(baseline['receipt']) != values.get('defaults_receipt'):
            raise creation_defaults.DefaultsChanged('Workstation defaults changed. Copy the saved edits into a new draft.')
        controls = _controls(values, baseline['values'], form_values=forms)
    return {'controls': controls}


def metadata(application):
    snapshot = creation_defaults.snapshot(search_status=True)
    defaults = snapshot['values']
    values = project({**defaults, 'name': '', 'workspace': '', 'primary_agent': 'pi', 'primary_auth': 'login'})
    values['defaults_receipt'] = receipt_text(snapshot['receipt'])
    clean = simple_setup.defaults()
    simple = {**project(clean), 'guided': True, 'simple': True, 'simple_source': 'local',
              'defaults_receipt': values['defaults_receipt'], 'mkdir': True}
    # Both modes describe the same host, but can have different GPU grants.
    devices = gpu_access.inventory()
    return {**form_choices(application), 'values': values, 'controls': _controls(values, defaults, gpu_inventory=devices),
            'prompt': prompt_controls.describe(defaults.get('system_prompt')),
            'simple': {'values': simple, 'scratch': simple_setup.scratch_choices(),
                       'controls': _controls(simple, clean, gpu_inventory=devices),
                       'prompt': prompt_controls.describe(clean.get('system_prompt')),
                       'workspace_root': simple_setup.workspace_root(), 'presets': simple_setup.presets(),
                       'saved': simple_setup.saved(application.store.root)}}


def template(application, name):
    with application.sandbox(name) as (state, instance, config):
        manager_lifecycle.validate_config(config, name)
        manager_lifecycle.check_recovery(state)
        draft = operations.copy_draft({'name': name, 'config': config}, application.store.root)
        if config.get('connector_ids'):
            draft['_creation_connector_manifests'] = _connector_manifests(config, state)
        values = project(draft)
        values.update(name='', workspace='', source=name, source_instance=instance,
                      source_revision=operations.copy_revision({'name': name, 'config': config}, application.store.root))
        return {**form_choices(application), 'values': values, 'controls': _controls(values, draft, source_has_keys=_source_key_providers(config)), 'prompt': prompt_controls.describe(draft.get('system_prompt')), 'profile': {'id': values['profile'],
            'label': 'Applied profile · ' + config['profile']['name'],
            'agents': config['profile'].get('agents', list(primary_workspace.AGENTS) if config['profile']['name'] == 'base' else ['pi'])}}


def _draft_sections(application, values, sections, draft_id):
    if (not isinstance(sections, list) or any(not isinstance(row, dict) or set(row) != {'section', 'values'}
            or not isinstance(row['section'], str) or not isinstance(row['values'], dict) for row in sections)
            or len({row['section'] for row in sections}) != len(sections)):
        raise ValueError('Save each displayed creation section once with its public field values.')
    ordinary = [r for r in sections if not setup.owns(r['section'])]
    creation_choices.public_sections(ordinary)
    extra = [r for r in sections if setup.owns(r['section'])]
    if not extra:
        return sections
    old = application.store.get('drafts', identifier(draft_id))
    known = {r['section']:r['values'] for r in old['sections'][1:]} if old and old['name'] == NAMESPACE else {}
    changed = [r for r in extra if r['values'] != known.get(r['section'])]
    if changed:
        # Port text can be incomplete while the user edits another setting.
        # Only key changes need a port recipient here. Review validates the
        # original text, which save_draft retains even when it is incomplete.
        if not any(row['section'].startswith('local-key:') for row in changed):
            values = {**values, 'local_model_ports': ''}
        form_values = setup.routing_values(extra)
        if values.get('import_id'):
            controls = archive_import.describe(application, values, form_values=form_values)['controls']
        elif values.get('source'):
            with application.sandbox(values['source'], values.get('source_instance')) as (state, _, config):
                base = operations.copy_draft({'name': values['source'], 'config': config}, application.store.root)
                if config.get('connector_ids'):
                    base['_creation_connector_manifests'] = _connector_manifests(config, state)
                controls = _controls(values, base, form_values=form_values)
        else:
            controls = _controls(values, creation_defaults.snapshot()['values'], form_values=form_values)
        available = creation_choices.flatten(controls)
        for row in changed:
            if row['section'] not in available:
                raise ValueError('The setup form changed. Keep the saved draft and reload the selected setup choices.')
            setup.public_values(row['section'], row['values'], available[row['section']])
    return sections


def save_draft(application, body):
    if set(body) - {'sections'} != {'id', 'revision', 'values'}:
        raise ValueError('Save a creation draft with its ID, saved revision and displayed field values.')
    values = safe_values(body['values'])
    sections = _draft_sections(application, values, body.get('sections', []), body['id'])
    store = application.store
    with store.locked():
        if key := values.get('import_id'):
            archive_import.receipt(store, key)
        old = store.get('drafts', body['id'])
        if old and old['name'] == NAMESPACE:
            baseline = old['sections'][0]['values']
            if any(baseline.get(field) != values.get(field)
                   for field in ('defaults_receipt', 'source', 'source_instance', 'source_revision', 'import_id')):
                raise ValueError('Keep the saved creation baseline. Copy edits into a new draft to use current defaults.')
        return store.save_draft(body['id'], name=NAMESPACE, instance=store.identity,
            revision=body['revision'], sections=[{'section': 'creation', 'values': values}, *sections])


def draft_record(application, key, revision):
    draft = application.store.get('drafts', identifier(key))
    if (not draft or draft.get('id') != key or draft['name'] != NAMESPACE or draft['instance'] != application.store.identity
            or type(revision) is not int or type(draft['revision']) is not int or draft['revision'] != revision):
        raise ValueError('This creation draft changed or belongs to another Factory root. Resume its current saved revision before reviewing it; your edits are kept.')
    return draft


def compile_draft(application, values, sections=(), entered=None, *, for_cleanup=False):
    if for_cleanup and entered:
        raise ValueError('Cleanup compiles public creation choices without private credential input.')
    values = safe_values(values)
    name = values.get('name', '')
    if not SANDBOX_NAME.fullmatch(name):
        raise ValueError(SANDBOX_NAME_ERROR)
    workspace, pending = creation_workspace.requested(values.get('workspace'), mkdir=values.get('mkdir', False))
    if values.get('simple') and values.get('mkdir') and not pending:
        raise ValueError(f'{workspace} already exists. Confirm use of the existing folder or choose a new path.')
    values['workspace'] = workspace
    source = values.get('source', '')
    if primary_workspace.agent(values) in ('hermes', 'opencode'):
        values['primary_auth'] = 'login'
    if values.get('primary_auth') == 'copy' and not primary_workspace.can_copy_sign_in(primary_workspace.agent(values)):
        raise ValueError('Choose a separate sign-in for this coding agent on this computer.')
    entered = private_keys({} if entered is None else entered)
    keys, original_providers = {}, {}
    if source:
        with application.sandbox(source, values.get('source_instance')) as (state, instance, config):
            manager_lifecycle.check_recovery(state)
            if operations.copy_revision({'name': source, 'config': config}, application.store.root) != values.get('source_revision'):
                raise ValueError('The source sandbox settings changed after this copy draft was opened. Start a fresh copy review; this draft is kept.')
            draft = operations.copy_draft({'name': source, 'config': config}, application.store.root)
            if config.get('connector_ids'):
                draft['_creation_connector_manifests'] = _connector_manifests(config, state)
            original_providers = options(config.get('options'))['web_access']['providers']
            draft['_source_has_search_keys'] = [p for p, row in original_providers.items() if row['has_key']]
            copy_keys = any(row['section'] == 'copy-search' and row['values'].get('include_source_search_keys') for row in sections)
            if not for_cleanup and primary_workspace.agent(values) in ('pi', 'hermes') and copy_keys and draft['_source_has_search_keys']:
                keys = private_keys(web_access.matching_keys(application.service.search_keys(source), options(config.get('options'))['web_access']))
            target_agent = values.get('primary_agent') or primary_workspace.agent(draft)
            if target_agent != primary_workspace.agent(draft):
                draft = operations.copy_for_agent(draft, target_agent)
            draft['local_model_ports'] = (values.get('local_model_ports') or None) if primary_workspace.uses_inference(target_agent) else None
            draft['_reuse_instance'] = instance
            draft['_reuse_state_revision'] = values['source_revision']
    else:
        snapshot = (creation_defaults.snapshot() if values.get('guided') else
                    creation_defaults.snapshot(search_status=True, include_search_keys=False) if for_cleanup else
                    creation_defaults.snapshot(include_search_keys=primary_workspace.agent(values) in ('pi', 'hermes')))
        if values.get('defaults_receipt') != receipt_text(snapshot['receipt']):
            raise creation_defaults.DefaultsChanged('Workstation defaults changed or this draft predates defaults receipts. Copy the saved edits into a new draft to review them with current defaults.')
        defaults = simple_setup.defaults() if values.get('guided') else snapshot['values']
        original_providers = defaults['options']['web_access']['providers']
        keys = private_keys(snapshot.get('keys', {}))
        initial = {key: item for key, item in values.items()
            if key in cli_lifecycle.REQUEST_FIELDS and key not in ('memory', 'editor', 'local_model_ports','env_file','pi_config')}
        # These displayed fields are normalized below. Suppress inherited paths
        # and generated rules before the CLI compiler validates its first draft.
        initial.update(env_file='', pi_config='', local_model_ports=None, allowlist='')
        if primary_workspace.uses_inference(primary_workspace.agent(initial)):
            from . import voice_input
            initial['local_model_ports'] = values.get('local_model_ports') or None
            ports = sandbox.local_model_ports(initial['local_model_ports']) if initial['local_model_ports'] else []
            speech = voice_input.ports({**initial, 'options': defaults['options']})
            ports = list(dict.fromkeys([*ports, *sorted(speech)]))
            initial['allowlist'] = '\n'.join(f'local-model.internal:{port}' for port in ports) if initial.get('network', defaults['network']) != 'unrestricted' else ''
        draft = cli_lifecycle.complete_draft(initial,
            SimpleNamespace(name=name, start=True, open=False, use_defaults=True, secrets_stdin=False), defaults=defaults,
            **({'workspace_receipt': pending} if pending else {}))
    for key in ('workspace', 'profile', 'primary_agent', 'primary_auth', 'network', 'engine', 'image_source'):
        if key in values:
            draft[key] = values[key]
    if pending:
        draft['_new_workspace'] = pending
    draft.update(name=name, memory=values.get('memory') or None,
                 open_editor=values.get('open_editor',False), editor=editor_settings.copy_choice({**draft.get('editor', {}), 'mode': values.get('editor', 'browser')}))
    draft['editor']['allow_uploads'] = values.get('allow_uploads', draft['editor']['allow_uploads'])
    if 'env_file' in values:
        from . import settings_controls
        prepared = settings_controls.prepare_environment({'env_file':''}, application.store.root / name, {'env_file':values['env_file']})
        draft['env_file'] = prepared['changes'].get('env_file','')
    if 'pi_config' in values and primary_workspace.agent(draft) == 'pi':
        try:
            draft['pi_config'] = str(sandbox.directory(values['pi_config'])) if values['pi_config'] else ''
        except (OSError,ValueError) as error:
            raise ValueError(f'Cannot use Pi settings folder {values["pi_config"]!r}: {error}. Choose an existing readable folder or leave it empty for a fresh private home.') from error
    if 'working_directory' in values:
        draft['working_directory'] = values['working_directory'] or '.'
    if 'extra_folders' in values:
        draft['extra_folders'] = folders.prepare_rows(values['extra_folders'], draft['workspace'], application.store.root,
            private_paths=[draft.get('pi_config')])
    draft['_reviewed_folders'] = True
    if 'prompt_choice' in values:
        current = draft.get('system_prompt') if source else defaults.get('system_prompt')
        draft['system_prompt'] = prompt_controls.resolve({key: values[key] for key in prompt_controls.FIELDS if key in values}, current)
    draft['options'] = options(draft.get('options'))
    if primary_workspace.agent(draft) in ('hermes', 'opencode'):
        if primary_workspace.agent(draft) == 'hermes':
            draft['options']['browser'] = False
            draft['options']['web_access'] = web_access.hermes_settings(draft['options']['web_access'])
        else:
            draft['options']['browser'] = values.get('browser', draft['options']['browser'])
            draft['options'].update(web_access=web_access.settings({'enabled': False}), voice_input=False)
        draft['editor']['allow_uploads'] = False
        draft['primary_auth'] = 'login'
    else:
        draft['options']['browser'] = values.get('browser', draft['options']['browser'])
    profile = sandbox.load_profile(draft['profile'])
    previous_providers = draft.get('model_providers', [])
    previous_providers = previous_providers if isinstance(previous_providers, list) else []
    public_sections = [row for row in sections if not setup.owns(row['section'])]
    if public_sections or entered:
        if for_cleanup:
            creation_choices.apply_sections(draft, profile, public_sections, {}, require_private=False)
        else:
            creation_choices.apply_sections(draft, profile, public_sections, entered)
    if any(setup.owns(row['section']) for row in sections) or draft.get('_hosted_changes'):
        setup.apply_sections(draft, sections, previous_providers, **({'for_cleanup':True} if for_cleanup else {}))
    draft.pop('_creation_connector_manifests', None)
    draft.pop('_source_has_search_keys', None)
    final = draft['options']['web_access']['providers']
    actions = draft.get('_search_key_actions', {})
    keys = {provider: secret for provider, secret in keys.items() if provider in final and provider not in actions
            and provider in original_providers and final[provider]['endpoint'] == original_providers[provider]['endpoint']}
    keys.update(entered)
    if draft['network'] == 'unrestricted':
        draft['allowlist'] = ''
    elif draft['network'] == 'allowlist':
        from . import curlie_catalog, network_groups
        if any(network_groups.catalog()[key].get('curlie') for key in draft['options']['website_groups']):
            if latest := curlie_catalog.metadata():
                draft['_curlie_list'] = latest['revision']
    providers = draft.get('model_providers') or {}
    if isinstance(providers, list):
        providers = {row['name']: row.get('settings', {}) for row in providers}
    if not draft.get('local_model_ports'):
        providers = {key: value for key, value in providers.items() if key != 'local'}
    from . import model_providers
    provider_rows = []
    for provider_name, value in providers.items():
        if not isinstance(provider_name, str) or not registry.NAME.fullmatch(provider_name):
            raise ValueError('A saved model provider has an invalid package name. Correct workstation defaults before creating this sandbox.')
        _, manifest, _ = model_providers.source({'model_providers': previous_providers}, provider_name)
        model_providers.validate_public_settings(provider_name, manifest, value)
        provider_rows.append({'name': provider_name, 'manifest': manifest, 'settings': value})
    if draft.get('skill_repo'):
        from . import manager_library
        manager_library.safe_values({'source': draft['skill_repo']})
    draft['model_providers'] = providers
    if draft.get('local_model_ports') and primary_workspace.uses_inference(primary_workspace.agent(draft)):
        draft['model_providers'] = {**providers, 'local': {}}
    if primary_workspace.uses_inference(primary_workspace.agent(draft)) and (
            values.get('local_chat_model') or values.get('local_chat_port')):
        port = values.get('local_chat_port', '')
        draft['_local_selection'] = local_chat.selection(
            {'port': int(port) if re.fullmatch('[0-9]{1,5}', port) else None, 'id': values.get('local_chat_model')},
            draft.get('local_model_ports'))
    if values.get('simple'):
        draft['_guided'] = True
        simple_setup.validate(draft, values.get('simple_source'))
    if draft['network'] != 'unrestricted':
        from . import voice_input
        rules = sandbox.parse_rules(voice_input.allowlist(draft, draft.get('allowlist', '')))
        ports = draft.get('local_model_ports')
        for port in (sandbox.local_model_ports(ports) if ports else ()):
            if ('local-model.internal', port) not in rules:
                rules.append(('local-model.internal', port))
        for rule in sandbox.parse_rules('\n'.join(model_providers.required_rules(provider_rows))):
            if rule not in rules:
                rules.append(rule)
        draft['allowlist'] = '\n'.join(f'{host}:{port}' for host, port in rules)
    # Preserve the chosen registration for later source reviews. The worker still
    # checks the reviewed content and layout before publishing its snapshot.
    if draft['profile'] not in registry.installed('profile'):
        draft['profile'] = profile['path']
    draft['_profile_digest'] = profile['digest']
    draft['_common_digest'] = sandbox.common_profile()['digest']
    cli_lifecycle.validate_draft(draft, application.store.root)
    draft['_reviewed_inputs'] = (creation_choices.package_inputs(draft, profile, previous_providers, fetch=False)
                                 if for_cleanup else creation_choices.package_inputs(draft, profile, previous_providers))
    return draft, profile, keys


@contextmanager
def cleanup_draft(application, key, revision):
    """Compile the same public form without reading or consuming credentials."""
    row = draft_record(application, key, revision)
    values, sections = row['sections'][0]['values'], row['sections'][1:]
    if values.get('import_id'):
        with archive_import.compiled(application, values, sections, search_keys={}, for_cleanup=True) as (draft, _, record):
            fingerprint = manager_jobs.digest({'values': values, 'sections': sections,
                'runtime': record['runtime_revision'], 'inputs': draft['_reviewed_inputs']})
            yield draft, fingerprint
    else:
        draft, _, keys = compile_draft(application, values, sections, for_cleanup=True)
        if keys:
            raise ValueError('Cleanup must not hydrate creation credentials.')
        yield draft, manager_jobs.digest({'values': values, 'sections': sections, 'draft': draft})


def review_groups(draft, profile):
    selected = options(draft['options'])
    groups = []
    def display(value):
        if value is True:
            return 'On'
        if value is False:
            return 'Off'
        if value is None or value == '' or value == {} or value == []:
            return 'None'
        if isinstance(value, dict):
            return '\n'.join(key.replace('_', ' ').capitalize() + ': ' + display(item) for key, item in value.items())
        if isinstance(value, list):
            return '\n'.join(display(item) for item in value)
        return str(value)
    def add(label, rows):
        groups.append({'label': label, 'rows': [{'label': key, 'value': str(value)} for key, value in rows]})
    agent = primary_workspace.agent(draft)
    add('Sandbox', [('Name', draft['name']), ('Coding agent', primary_workspace.AGENTS[agent])])
    if not primary_workspace.uses_inference(agent):
        add(settings_catalog.categories(agent)['primary-sign-in'].label,
            [('Host sign-in', 'Copy the host sign-in into this sandbox’s private service' if draft.get('primary_auth') == 'copy' else 'Sign in separately')])
    add(settings_catalog.CATEGORIES['editor-settings'].label, [('Editor', editor_settings.modes(agent)[draft['editor']['mode']]),
        *([('Hermes Mobile', '127.0.0.1:' + draft['editor']['hermes_mobile_port'])]
          if draft['editor'].get('hermes_mobile') else []),
        *([] if agent in ('hermes', 'opencode') else [('Browser file uploads', 'On' if draft['editor']['allow_uploads'] else 'Off')])])
    add(settings_catalog.CATEGORIES['folders'].label, [('Workspace', draft['workspace']),
        ('Starting folder', draft.get('working_directory', '.')),
        ('Additional folders', '\n'.join(f'{row["name"]}: {row["source"]} ({"read-only" if row.get("read_only", True) else "read and write"})' for row in draft.get('extra_folders', [])) or 'None')])
    from . import gpu_access, scratch
    add(settings_catalog.CATEGORIES['resources'].label, [('Container profile', profile['name']), ('Profile revision', profile['digest']),
        ('Profile services', ', '.join(profile.get('services', {})) or 'None'), ('Memory limit', draft.get('memory') or 'No explicit limit'),
        ('GPU access', ', '.join(draft.get('gpus', [])) or 'Off'),
        *([('GPU sharing', ' '.join(gpu_access.review_notes(draft.get('gpus'))))] if draft.get('gpus') else []),
        *([('Scratch VM', '\n'.join(scratch.summary(draft['scratch_vm'])))] if draft.get('scratch_vm') else []),
        ('Container engine', draft['engine']), ('Image setup', draft['image_source']), ('Environment file', draft.get('env_file') or 'None'),
        *([('Pi settings folder used to seed the private home',draft['pi_config'])] if draft.get('pi_config') else [])])
    from . import network_groups, web_access
    search = selected['web_access']
    add(settings_catalog.CATEGORIES['network-settings'].label, [('Network', settings_catalog.network_mode_label(draft['network'])),
        *([('Additional destinations', draft.get('allowlist', '') or 'None')] if draft['network'] != 'unrestricted' else []),
        *([('Website categories', ', '.join(network_groups.catalog()[key]['title'] for key in selected['website_groups']) or 'None')]
          if draft['network'] == 'allowlist' else []),
        ('Web Search', 'On' if search['enabled'] else 'Off'), ('Search mode', web_access.mode_label(search['mode'])),
        ('Search providers', ', '.join(web_access.SERVICES[key][0] for key in web_access.active(search)) or 'None')])
    add(settings_catalog.CATEGORIES['approval-settings'].label if primary_workspace.uses_inference(agent) else settings_catalog.categories(agent)['primary-approvals'].label, [(settings_catalog.CONTROL_LABELS[key],
        'On' if selected[key] is True else 'Off' if selected[key] is False else selected[key])
        for key in ('approval', 'inner_sandbox', 'protect_credentials', 'protect_browser_credentials', 'native_approval')])
    add(settings_catalog.CATEGORIES['agent-tools'].label, [(settings_catalog.CONTROL_LABELS[key], 'On' if selected[key] else 'Off')
        for key in ('browser', 'goals', 'scheduling', 'question_forms')] + [('Subagents', 'On' if draft.get('subagents') else 'Off'),
        ('Conversation recall', selected['compaction_recall'])])
    providers = draft.get('model_providers') or {}
    add(settings_catalog.CATEGORIES['models'].label, [('Local model ports', draft.get('local_model_ports') or 'None'),
        ('Provider plugins', ', '.join(providers if isinstance(providers, dict) else (row['name'] for row in providers)) or 'None'),
        *([] if agent == 'opencode' else [('Voice input', 'On' if selected['voice_input'] else 'Off'),
                                         ('Speech model', selected['voice_input_model'] or 'Not selected')]),
        *([('Voice output', 'On' if selected['voice_output'] else 'Off'),
           *([('Text-to-speech service', 'OpenRouter' if selected['voice_output_source'] == 'openrouter'
               else 'Local port ' + selected['voice_output_port']),
              ('Text-to-speech model', selected['voice_output_model']), (
                  ('Speech language', voice_output.QWEN_LANGUAGES.get(selected['voice_output_voice'], 'Not selected'))
                  if voice_output.language_choice(selected['voice_output_source'], selected['voice_output_model'])
                  else ('Voice', selected['voice_output_voice']))]
             if selected['voice_output'] else []),
           ('Image generation', selected['image_model'] + ' · local port ' + selected['image_port']
            if selected['image_generation'] else 'Off')] if agent == 'hermes' else [])])
    add(settings_catalog.CATEGORIES['skills'].label, [('Additional skills', ', '.join(draft.get('library_skills', []) + [row['name'] for row in draft.get('extra_skills', []) if row['name'] not in draft.get('remove_skills', [])]) or 'None'),
        ('Skill source', draft.get('skill_repo') or 'None'), ('Skill subfolder', draft.get('skill_path') or 'Repository root'),
        ('Disabled skills', ', '.join(selected['disabled_skills']) or 'None')])
    add(settings_catalog.CATEGORIES['connectors'].label, [('HTTPS connectors', '\n'.join(name + ': ' + ', '.join(draft.get('connector_operations', {}).get(name, ['All assigned operations'])) for name in draft.get('connector_ids', [])) or 'None'),
        ('Git repositories', '\n'.join(f'{row["url"]}: {row["mode"]}' for row in draft.get('repositories', [])) or 'None'),
        ('SSH destinations', '\n'.join(f'{row["alias"]}: {row["user"]}@{row["hostname"]}:{row["port"]}' for row in draft.get('ssh', {}).get('hosts', [])) or 'None'),
        ('AWS permissions', display(draft.get('aws_access'))),
        ('Advisors', ', '.join(draft.get('advisors', {}).get('providers', [])) or 'None')])
    prompt = draft.get('system_prompt')
    add(settings_catalog.CATEGORIES['system-prompt'].label, [('Add-on', prompt['name'] if prompt else settings_catalog.NO_SYSTEM_PROMPT_ADD_ON),
        *([('Instructions', prompt['text'])] if prompt else [])])
    for category, fields in REVIEW_OPTIONS.items():
        label = settings_catalog.CATEGORIES[category].label
        group = next((row for row in groups if row['label'] == label), None)
        if group is None:
            add(label, [])
            group = groups[-1]
        group['rows'].extend({'label': title, 'value': display(selected[key])} for key, title in fields.items())
    model_group = next(row for row in groups if row['label'] == settings_catalog.CATEGORIES['models'].label)
    model_group['rows'].append({'label': 'Provider settings', 'value': display(
        providers if isinstance(providers, dict) else {row['name']: row.get('settings', {}) for row in providers})})
    from . import manager_creation_services
    for category, label, value in manager_creation_services.review_rows(draft):
        heading = settings_catalog.CATEGORIES[category].label
        matching = next((row for row in groups if row['label'] == heading), None)
        if matching:
            matching['rows'].append({'label': label, 'value': value})
    network_group = next(row for row in groups if row['label'] == settings_catalog.CATEGORIES['network-settings'].label)
    network_group['rows'].append({'label': 'Search provider settings', 'value': '\n'.join(
        ' · '.join(filter(None, (web_access.SERVICES[name][0], row['endpoint'], row['model'],
                                 'Saved API key' if row['has_key'] else '',
                                 '' if web_access.ready(name, row) else 'Inactive')))
        for name, row in search['providers'].items()) or 'None'})
    if not primary_workspace.uses_inference(agent):
        native_search = primary_workspace.WEB_SEARCH_OPTIONS[agent]
        shared_network = ('Network', 'Additional destinations', 'Website categories', REVIEW_OPTIONS['network-settings'][native_search])
        network_group['rows'] = [row for row in network_group['rows'] if row['label'] in shared_network]
    if 'primary-browser' in settings_catalog.categories(agent):
        browser_group = next(row for row in groups if row['label'] == settings_catalog.CATEGORIES['agent-tools'].label)
        browser_group.update(label=settings_catalog.PRIMARY_CATEGORIES['primary-browser'].label,
            rows=[{'label':settings_catalog.CONTROL_LABELS['native_browser'], 'value':display(selected['browser'])}])
    if not primary_workspace.uses_inference(agent):
        native_approvals = next(row for row in groups if row['label'] == settings_catalog.PRIMARY_CATEGORIES['primary-approvals'].label)
        native_approvals['rows'] = [{'label':settings_catalog.CONTROL_LABELS['native_approval'], 'value':display(selected['native_approval'])}]
        available = {category.label for category in settings_catalog.categories(agent).values()}
        groups = [group for group in groups if group['label'] in available or group['label'] == 'Sandbox']
    if agent in ('hermes', 'opencode'):
        available = {category.label for category in settings_catalog.categories(agent).values()}
        groups = [group for group in groups if group['label'] in available or group['label'] == 'Sandbox']
    if agent == 'opencode':
        network_group['rows'] = [row for row in network_group['rows'] if row['label'] in ('Network', 'Additional destinations', 'Website categories')]
        if selected['opencode_searxng_url']:
            network_group['rows'].append({'label': 'SearXNG server URL', 'value': selected['opencode_searxng_url']})
    if agent == 'hermes':
        network_group['rows'].append({'label': settings_catalog.HERMES_HOSTED_LABEL,
                                      'value': display(selected['hermes_hosted_connectors'])})
        network_group['rows'].append({'label': 'Read pages with the search provider', 'value': display(web_access.hermes_page_reading(selected))})
    order = {category.label: index for index, category in enumerate(settings_catalog.categories(primary_workspace.agent(draft)).values())}
    return sorted(groups, key=lambda group: -1 if group['label'] == 'Sandbox' else order.get(group['label'], len(order)))


def preview(application, body, session):
    if set(body) - {'search_private', 'credentials'} != {'draft', 'revision'}:
        raise ValueError('Review the exact saved creation draft and revision.')
    row = draft_record(application, body['draft'], body['revision'])
    values = row['sections'][0]['values']
    if values.get('import_id'):
        keys = private_keys(body.get('search_private', {}))
        with archive_import.compiled(application, values, row['sections'][1:], search_keys=keys) as (draft, profile, record):
            inputs = {'import_id': record['id'], 'sha256': record['sha256'], 'values': values, 'sections': row['sections'][1:],
                      'inputs': draft['_reviewed_inputs'], 'engine': draft['engine'], 'runtime_revision': record['runtime_revision']}
            return _record_review(application, row, session, draft, profile, keys, inputs, body.get('credentials', {}))
    draft, profile, keys = compile_draft(application, values, row['sections'][1:], body.get('search_private'))
    search = draft['options']['web_access']
    for provider, value in search['providers'].items():
        value['has_key'] = bool(keys.get(provider))
    conflicts = application.service.check_creation(draft)
    conflicts.require_available()
    draft['engine'] = conflicts.engine
    inputs = {'draft': draft, 'profile_digest': profile['digest'], 'common_digest': draft['_common_digest']}
    return _record_review(application, row, session, draft, profile, keys, inputs, body.get('credentials', {}))


def _private_setup(draft, supplied):
    from . import settings_transfer
    result = setup.bind_private(draft, supplied)
    if draft.get('_frozen_inputs'):
        settings_transfer.check_start(result.draft, pending_connector_tokens=result.connector_tokens)
    return result


def _credential_proof(keys, bound):
    return {'search': keys, 'setup': bound.proof} if bound.proof else keys


def _record_review(application, row, session, draft, profile, keys, inputs, supplied):
    proof = _credential_proof(keys, _private_setup(draft, supplied))
    key = secrets.token_hex(16)
    plan = {'title': 'Create sandbox', 'completion': f'Sandbox {draft["name"]} is ready. Open it or configure its model connection in Settings.',
            **inputs}
    saved = {'id': key, 'kind': 'creation', 'root': application.store.identity, 'name': draft['name'],
        'instance': secrets.token_hex(16), 'session': manager_jobs.session_identity(session),
        'revision': manager_jobs.digest(inputs if 'import_id' in inputs else draft), 'operation_digest': manager_jobs.digest(plan),
        'draft_id': row['id'], 'draft_revision': row['revision'], 'plan': plan, 'created': time.time()}
    if proof:
        from . import manager_connections
        saved['credential_commitment'] = manager_connections.commitment(
            manager_connections.verifier(application, key), saved['operation_digest'], proof)
    application.store.put('reviews', key, saved)
    groups = review_groups(draft, profile)
    token_effects = archive_import.token_effects(draft)
    if token_effects:
        connector_group = next(group for group in groups if group['label'] == settings_catalog.CATEGORIES['connectors'].label)
        connector_group['rows'].extend(token_effects)
    if 'import_id' in inputs:
        archive = archive_import.receipt(application.store, inputs['import_id'])
        groups[0]['rows'].extend([{'label': 'Settings ZIP', 'value': archive['label']},
                                  {'label': 'Verified SHA-256', 'value': archive['sha256']}])
    return {'id': key, 'name': draft['name'], 'groups': groups,
        **({'simple': simple_setup.review(draft)} if draft.get('_guided') else {}),
        'notes': ['Your files stay in the workspace folder. The sandbox stores its settings and conversations separately.',
                  'Setup may download or build software. You can close this tab and check progress in Jobs.',
                  'If the name is already in use, setup stops without overwriting anything.']}


def check_inputs(application, saved):
    plan, draft = saved['plan'], saved['plan']['draft']
    if (manager_jobs.digest(plan) != saved['operation_digest'] or manager_jobs.digest(draft) != saved['revision']
            or sandbox.load_profile(draft['profile'])['digest'] != plan['profile_digest']
            or sandbox.common_profile()['digest'] != plan['common_digest']):
        raise ValueError('The reviewed creation inputs or Factory image sources changed. Review the current choices again; the previous draft is kept.')
    provider_records = []
    if source := draft.get('reuse_from'):
        with application.sandbox(source, draft['_reuse_instance']) as (state, _, config):
            manager_lifecycle.check_recovery(state)
            provider_records = config.get('model_providers', [])
            if operations.copy_revision({'name': source, 'config': config}, application.store.root) != draft['_reuse_state_revision']:
                raise ValueError('The source sandbox settings changed after copy review. Start a new review; no copy was started.')
    if expected := draft.get('_reviewed_inputs'):
        current = creation_choices.package_inputs(draft, sandbox.load_profile(draft['profile']), provider_records, fetch=False)
        if (any(current[role]['context'] != expected[role]['context'] for role in ('profile', 'common'))
                or any(current[key] != expected[key] for key in ('providers', 'library', 'saved_skills'))):
            raise ValueError('A selected creation package or skill changed after review. Review the current files; the draft is kept.')
    cli_lifecycle.validate_draft(draft, application.store.root)
    application.service.check_creation(draft).require_available()


def apply(application, body, session):
    if set(body) - {'search_private', 'credentials', 'lookup_only'} != {'review', 'invocation'} or type(body.get('lookup_only', False)) is not bool:
        raise ValueError('Create the exact reviewed configuration using its review and invocation IDs.')
    submission = {key: identifier(body[key]) for key in ('review', 'invocation')}
    fingerprint = manager_jobs.digest(submission)
    prior = manager_jobs.existing(application.store, body['review'], body['invocation'], fingerprint)
    if prior:
        return manager_lifecycle.public(application.store, application.store.get('jobs', prior['id']))
    with ExitStack() as ownership:
        envelope = None
        with manager_jobs.review_validation(application.store, body['review'], body['invocation'], fingerprint):
            if body.get('lookup_only'):
                raise ValueError('This submission was not admitted. Resume the saved draft and review it again.')
            saved = application.store.get('reviews', body['review'])
            if (not saved or saved.get('kind') != 'creation' or saved['root'] != application.store.identity
                    or saved['session'] != manager_jobs.session_identity(session)):
                raise ValueError('This creation review belongs to another session or Factory root. Review the saved draft again.')
            ownership.enter_context(operation_locks.sandbox(saved['name'], 'create'))
            fd = ownership.enter_context(manager_lifecycle.claim(application.store, saved['id']))
            entered = private_keys(body.get('search_private', {}))
            if 'import_id' in saved['plan']:
                reviewed, _, _ = ownership.enter_context(archive_import.checked(application, saved, entered))
            else:
                reviewed = saved['plan']['draft']
            actions = reviewed.get('_search_key_actions', {})
            if entered.keys() != {name for name, intent in actions.items() if intent == 'replace'}:
                raise ValueError('Reenter the selected Web Search keys and review this creation draft.')
            supplied = body.get('credentials', {})
            bound = _private_setup(reviewed, supplied)
            if bound.proof and not saved.get('credential_commitment'):
                raise ValueError('The setup credential review is incomplete. Review the saved creation draft again.')
            if saved.get('credential_commitment'):
                from . import manager_connections
                keys = entered if 'import_id' in saved['plan'] else {**search_keys(reviewed, application), **entered}
                verifier = manager_connections.verifier(application, saved['id'])
                if not hmac.compare_digest(manager_connections.commitment(verifier, saved['operation_digest'], _credential_proof(keys, bound)), saved['credential_commitment']):
                    cause = 'The selected setup credentials changed' if bound.proof else 'The saved Web Search keys changed'
                    raise ValueError(cause + ' or Factory restarted after review. Your creation draft is kept; review it again before creating the sandbox.')
                envelope = json.dumps({'run': True, 'keys': keys, 'verifier': verifier.hex(), **({'credentials': supplied} if supplied else {})})
                if len(envelope.encode()) > manager_connections.INPUT_LIMIT:
                    raise ValueError('The private creation input exceeds the supported control-message size. No sandbox was created.')
            if 'import_id' not in saved['plan']:
                check_inputs(application, saved)
        with application.store.locked():
            with manager_jobs.review_validation(application.store, body['review'], body['invocation'], fingerprint):
                draft_record(application, saved['draft_id'], saved['draft_revision'])
            job, created = manager_jobs.admit(application.store, saved['id'], body['invocation'], fingerprint, saved)
        if created:
            if envelope is None:
                manager_lifecycle.launch(application.store, job, fd)
            else:
                manager_lifecycle.launch(application.store, job, fd, private_input=envelope)
        return manager_lifecycle.public(application.store, application.store.get('jobs', job['id']))


def cancel(application, key):
    with application.store.locked():
        job = application.store.get('jobs', identifier(key))
        if not job or job.get('kind') != 'creation' or job['root'] != application.store.identity:
            raise ValueError('This Factory root has no creation job with that ID. Refresh Jobs before requesting cancellation.')
        if job['status'] not in manager_jobs.TERMINAL:
            job.update(cancel_requested=True, updated=time.time())
            atomic_json(application.store.path / 'jobs' / f'{key}.json', job)
        return manager_lifecycle.public(application.store, job)


def search_keys(draft, application=None):
    """New uses endpoint-matched workstation keys; Copy never falls back to them."""
    if primary_workspace.agent(draft) not in ('pi', 'hermes'):
        return {}
    selected = draft['options']['web_access']
    inherited = {p for p, row in selected['providers'].items() if row['has_key'] and p not in draft.get('_search_key_actions', {})}
    if not inherited:
        return {}
    if source := draft.get('reuse_from'):
        if not draft.get('_include_source_search_keys'):
            return {}
        with application.sandbox(source, draft['_reuse_instance']) as (state, _, config):
            manager_lifecycle.check_recovery(state)
            if operations.copy_revision({'name': source, 'config': config}, application.store.root) != draft['_reuse_state_revision']:
                raise ValueError('The source sandbox changed after its keys were reviewed.')
            original = options(config.get('options'))['web_access']['providers']
            inherited = {p for p in inherited if p in original and original[p]['endpoint'] == selected['providers'][p]['endpoint']}
            keys = private_keys(web_access.matching_keys(application.service.search_keys(source), options(config.get('options'))['web_access']))
    else:
        keys = private_keys(operations.default_search_keys(selected))
    return {p: key for p, key in keys.items() if p in inherited}


def private_keys(value):
    from . import web_access
    if not isinstance(value, dict) or set(value) - web_access.SERVICES.keys():
        raise ValueError('Private creation input accepts only configured Web Search providers.')
    result = {}
    for provider, secret in value.items():
        result[provider] = web_access.validate_key(provider, secret)
        if not result[provider]:
            raise ValueError('A selected search key is empty. Review the saved connection again.')
    return result


def execute(root, key, fd, envelope=None):
    from contextvars import copy_context
    def run():
        try:
            return _execute(root, key, fd, envelope)
        except (creation.Cancelled, creation.StopFailed) as error:
            raise type(error)(manager_lifecycle.diagnostic(str(error))) from None
        except Exception as error:
            raise ValueError(manager_lifecycle.diagnostic(str(error))) from None
    return copy_context().run(run)


def _execute(root, key, fd, envelope):
    from . import cli_support, manager_connections
    keys, verifier = {}, None
    if envelope is not None:
        if not isinstance(envelope, dict) or set(envelope) - {'credentials'} != {'run', 'keys', 'verifier'} or envelope['run'] is not True:
            raise ValueError('Creation did not receive its exact private startup input. No sandbox was created.')
        keys = private_keys(envelope['keys'])
        for secret in keys.values():
            cli_support.remember_secret(secret)
        try:
            verifier = bytes.fromhex(envelope['verifier'])
            if len(verifier) != 32:
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError('Creation did not receive a valid private review verifier. No sandbox was created.') from None
    from .manager_application import Application
    application = Application(root)
    store = application.store
    job = store.get('jobs', identifier(key))
    if not job or job.get('kind') != 'creation' or job['root'] != store.identity:
        application.close()
        raise ValueError('The creation worker has no matching root admission. No sandbox was created.')
    with manager_lifecycle.claim(store, key, fd), ExitStack() as ownership:
        steps, watcher_error = [{'id': 'creation', 'label': 'Create sandbox', 'status': 'running'}], []
        confirmed = False
        done = threading.Event()
        controller = creation.Creation()
        def progress(index, total, label):
            # The existing channel reports stage entry, not completion. Keep it
            # as live progress rather than inventing confirmed partial effects.
            try:
                manager_jobs.publish(store, key, {'status': 'running', 'steps': steps,
                    'progress': {'current': index, 'total': total, 'label': label}})
            except (OSError, ValueError) as error:
                print(manager_lifecycle.diagnostic(f'Cannot record creation progress for job {key}: {error}'), file=sys.stderr, flush=True)
        controller.progress = progress
        def watch_cancel():
            while not done.wait(.1):
                stage = 'Read cancellation request'
                try:
                    current = store.get('jobs', key)
                    if current.get('cancel_requested'):
                        accepted = controller.cancel()
                        stage = 'Record cancellation acknowledgement'
                        manager_jobs.publish(store, key, {'status': 'running', 'cancel_status': 'accepted' if accepted else 'too_late'}, expected=('running',))
                        return
                except Exception as error:
                    watcher_error.append(f'{stage} for creation job {key}: {error}')
                    controller.cancel()
                    return
        watcher = None
        try:
            ownership.enter_context(operation_locks.sandbox(job['name'], 'create'))
            saved = store.get('reviews', job['review'])
            if (not saved or saved.get('kind') != 'creation' or job['status'] != 'admitted'
                    or any(saved[field] != job[field] for field in ('name', 'instance', 'revision', 'operation_digest'))):
                raise ValueError('The creation admission changed. No sandbox was created; review the current draft.')
            if 'import_id' in saved['plan']:
                draft, _, _ = ownership.enter_context(archive_import.checked(application, saved, keys))
            else:
                check_inputs(application, saved)
                draft = saved['plan']['draft']
            bound = _private_setup(draft, envelope.get('credentials', {}) if envelope else {})
            # Earlier search-only jobs predate the separate job commitment.
            admitted = job.get('creation_credentials', None if bound.proof else saved.get('credential_commitment'))
            if admitted != saved.get('credential_commitment'):
                raise ValueError('The private creation review changed after admission. Review the current choices.')
            if saved.get('credential_commitment'):
                if verifier is None or not hmac.compare_digest(manager_connections.commitment(
                        verifier, saved['operation_digest'], _credential_proof(keys, bound)), saved['credential_commitment']):
                    raise ValueError('The private creation input differs from its reviewed connections. No sandbox was created.')
            elif envelope is not None or bound.proof:
                raise ValueError('This creation review did not authorize a private handoff. No sandbox was created.')
            draft = bound.draft
            if job.get('cancel_requested'):
                controller.cancel()
            manager_jobs.publish(store, key, {'status': 'running', 'steps': steps,
                **({'cancel_status': 'accepted'} if job.get('cancel_requested') else {})})
            if not job.get('cancel_requested'):
                watcher = threading.Thread(target=watch_cancel, name='factory-web-create-cancel')
                watcher.start()
            if not controller.requested.is_set():
                if receipt := draft.pop('_new_workspace', None):
                    creation_workspace.create(draft['workspace'], receipt)
                    cli_lifecycle.validate_draft(draft, store.root)
                archive_import.save_connector_tokens(store, key, draft, bound.connector_tokens, steps, controller)
            # Web creation only offers Open as a follow-up. No client runs here
            # to discover providers, so finish discovery before reporting success.
            result = application.service.create({**draft, 'open_editor': False}, keys or None,
                lambda line: print(manager_lifecycle.diagnostic(line), flush=True), cancellation=controller)
            if isinstance(result, str) and result:
                draft['_choose_model'] = True
            confirmed = True
            done.set()
            if watcher:
                watcher.join()
            state = store.root / job['name']
            if (state / '.manager-instance').exists():
                if sandbox_instance(state) != job['instance']:
                    raise ValueError('The new sandbox instance marker changed during creation. Its files were kept; inspect the created sandbox before proceeding.')
            else:
                atomic_json(state / '.manager-instance', job['instance'])
            for step in steps:
                if step['status'] == 'running':
                    step['status'] = 'completed'
            followups = {}
            if (draft.get('open_editor') or draft.get('_ssh_key') or draft.get('_hosted_changes')
                    or draft.get('_provider_credential_choices') or draft.get('_guided') or draft.get('_choose_model')):
                from . import manager_creation_followups
                followups = manager_creation_followups.available(draft, application.service.config(job['name']), state)
            with store.locked():
                current = store.get('jobs', key)
                manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps, 'setup_choices': followups,
                    **({'creation_client': editor_settings.load(state)['mode']} if 'open' in followups else {}),
                    **({'ssh_setup_duration': draft['_ssh_key_duration']} if 'ssh-import' in followups else {}),
                    **({'cancel_status': 'too_late'} if current.get('cancel_requested') and not current.get('cancel_status') else {}),
                    **({'recording_error': manager_lifecycle.diagnostic('Creation completed, but cancellation monitoring reported: ' + watcher_error[0])} if watcher_error else {})})
        except Exception as error:
            uncertain = confirmed or controller.retry_blocked
            cancelled = isinstance(error, creation.Cancelled) and not watcher_error and not uncertain
            for step in steps:
                if step['status'] == 'running':
                    step['status'] = 'completed' if confirmed else 'uncertain' if uncertain else 'cancelled' if cancelled else 'failed'
            message = ('Creation cancellation monitoring failed: ' + watcher_error[0] + '. Creation outcome: ' + str(error)) if watcher_error else str(error)
            message = manager_lifecycle.diagnostic(f'{message} Workspace files and the saved creation draft are kept. Inspect any remaining partial sandbox in Factory; delete that exact partial attempt or choose a different name before retrying.')
            try:
                manager_jobs.publish(store, key, {'status': 'uncertain' if uncertain else 'cancelled' if cancelled else 'failed', 'steps': steps, 'error': message})
            except Exception as recording:
                raise ValueError(manager_lifecycle.diagnostic(f'{message} Saving the terminal creation receipt also failed: {recording}. Do not repeat uncertain effects.')) from error
            raise
        finally:
            done.set()
            if watcher:
                watcher.join()
            application.close()


def main():
    try:
        root, key, fd = sys.argv[1:]
        from .manager_connections import INPUT_LIMIT
        raw = sys.stdin.buffer.read(INPUT_LIMIT + 1)
        if len(raw) > INPUT_LIMIT:
            raise ValueError('The private creation startup input is too large. No sandbox was created.')
        envelope = None
        if raw != b'run\n':
            envelope = json.loads(raw)
            if not isinstance(envelope, dict):
                raise ValueError('Creation did not receive its trusted startup object. No sandbox was created.')
        execute(root, key, int(fd), envelope)
    except Exception as error:
        print(manager_lifecycle.diagnostic(str(error)), file=sys.stderr, flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()

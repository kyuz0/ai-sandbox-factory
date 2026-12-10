"""Native creation drafts and jobs using Factory's reservation/cleanup supervisor."""
from contextlib import ExitStack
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
               operations, operation_locks, primary_workspace, prompt_controls, registry, sandbox, settings_catalog)
from .manager_store import atomic_json, identifier, sandbox_instance
from .sandbox_options import SANDBOX_NAME, SANDBOX_NAME_ERROR, options

NAMESPACE = '@creation'
TEXT_FIELDS = frozenset(('name', 'workspace', 'profile', 'primary_agent', 'primary_auth', 'network',
                        'memory', 'engine', 'image_source', 'editor', 'local_model_ports', 'working_directory',
                        'source', 'source_instance', 'source_revision', 'env_file', 'pi_config', *prompt_controls.FIELDS))
BOOL_FIELDS = frozenset(('browser','allow_uploads'))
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
    if not isinstance(value, dict) or set(value) - (TEXT_FIELDS | BOOL_FIELDS | {'extra_folders', 'defaults_receipt'}):
        raise ValueError('Creation drafts accept only the displayed non-credential sandbox fields. Enter credentials through their dedicated setup controls.')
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
        if (key in TEXT_FIELDS and not isinstance(item, str)) or (key in BOOL_FIELDS and type(item) is not bool):
            raise ValueError(f'Creation field {key!r} must be {"text" if key in TEXT_FIELDS else "true or false"}. Keep the draft and correct that field.')
    return result


def project(draft):
    return {key: str(draft.get(key) or '') for key in TEXT_FIELDS - {'source', 'source_instance', 'source_revision'}} | {
        'editor': draft.get('editor', {}).get('mode', 'browser'),
        'browser': options(draft.get('options'))['browser'],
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
                'label': fields.get('name') or 'Untitled sandbox', 'source': fields.get('source', '')})
    return {'profiles': profiles, 'agents': list(primary_workspace.AGENTS.items()), 'drafts': drafts}


def metadata(application):
    snapshot = creation_defaults.snapshot(search_status=True)
    defaults = snapshot['values']
    values = project({**defaults, 'name': '', 'workspace': '', 'primary_agent': 'pi', 'primary_auth': 'login'})
    values['defaults_receipt'] = receipt_text(snapshot['receipt'])
    return {**form_choices(application), 'values': values, 'prompt': prompt_controls.describe(defaults.get('system_prompt'))}


def template(application, name):
    with application.sandbox(name) as (state, instance, config):
        manager_lifecycle.validate_config(config, name)
        manager_lifecycle.check_recovery(state)
        draft = operations.copy_draft({'name': name, 'config': config}, application.store.root)
        values = project(draft)
        values.update(name='', workspace='', source=name, source_instance=instance,
                      source_revision=operations.copy_revision({'name': name, 'config': config}, application.store.root))
        return {**form_choices(application), 'values': values, 'prompt': prompt_controls.describe(draft.get('system_prompt')), 'profile': {'id': values['profile'],
            'label': 'Applied profile · ' + config['profile']['name'],
            'agents': config['profile'].get('agents', list(primary_workspace.AGENTS) if config['profile']['name'] == 'base' else ['pi'])}}


def save_draft(application, body):
    if set(body) != {'id', 'revision', 'values'}:
        raise ValueError('Save a creation draft with its ID, saved revision and displayed field values.')
    values = safe_values(body['values'])
    store = application.store
    with store.locked():
        old = store.get('drafts', body['id'])
        if old and old['name'] == NAMESPACE:
            baseline = old['sections'][0]['values']
            if any(baseline.get(field) != values.get(field)
                   for field in ('defaults_receipt', 'source', 'source_instance', 'source_revision')):
                raise ValueError('Keep the saved creation baseline. Copy edits into a new draft to use current defaults.')
        return store.save_draft(body['id'], name=NAMESPACE, instance=store.identity,
            revision=body['revision'], sections=[{'section': 'creation', 'values': values}])


def draft_record(application, key, revision):
    draft = application.store.get('drafts', identifier(key))
    if (not draft or draft['name'] != NAMESPACE or draft['instance'] != application.store.identity
            or draft['revision'] != revision):
        raise ValueError('This creation draft changed or belongs to another Factory root. Resume its current saved revision before reviewing it; your edits are kept.')
    return draft


def compile_draft(application, values):
    values = safe_values(values)
    name = values.get('name', '')
    if not SANDBOX_NAME.fullmatch(name):
        raise ValueError(SANDBOX_NAME_ERROR)
    source = values.get('source', '')
    keys = {}
    if source:
        with application.sandbox(source, values.get('source_instance')) as (state, instance, config):
            manager_lifecycle.check_recovery(state)
            if operations.copy_revision({'name': source, 'config': config}, application.store.root) != values.get('source_revision'):
                raise ValueError('The source sandbox settings changed after this copy draft was opened. Start a fresh copy review; this draft is kept.')
            draft = operations.copy_draft({'name': source, 'config': config}, application.store.root)
            target_agent = values.get('primary_agent') or primary_workspace.agent(draft)
            if target_agent != primary_workspace.agent(draft):
                draft = operations.copy_for_agent(draft, target_agent)
            draft['_reuse_instance'] = instance
            draft['_reuse_state_revision'] = values['source_revision']
    else:
        snapshot = creation_defaults.snapshot(include_search_keys=primary_workspace.agent(values) == 'pi')
        if values.get('defaults_receipt') != receipt_text(snapshot['receipt']):
            raise creation_defaults.DefaultsChanged('Workstation defaults changed or this draft predates defaults receipts. Copy the saved edits into a new draft to review them with current defaults.')
        defaults = snapshot['values']
        keys = private_keys(snapshot.get('keys', {}))
        initial = {key: item for key, item in values.items()
            if key in cli_lifecycle.REQUEST_FIELDS and key not in ('memory', 'editor', 'local_model_ports','env_file','pi_config')}
        # These displayed fields are normalized below. Suppress inherited paths
        # and generated rules before the CLI compiler validates its first draft.
        initial.update(env_file='', pi_config='', local_model_ports=values.get('local_model_ports') or None,
                       allowlist='')
        if primary_workspace.agent(initial) == 'pi':
            from . import voice_input
            ports = sandbox.local_model_ports(values['local_model_ports']) if values.get('local_model_ports') else []
            if speech_port := voice_input.port({'options': defaults['options']}):
                ports = list(dict.fromkeys([*ports, speech_port]))
            initial['allowlist'] = '\n'.join(f'local-model.internal:{port}' for port in ports) if initial.get('network', defaults['network']) != 'unrestricted' else ''
        draft = cli_lifecycle.complete_draft(initial,
            SimpleNamespace(name=name, start=True, open=False, use_defaults=True, secrets_stdin=False), defaults=defaults)
    for key in ('workspace', 'profile', 'primary_agent', 'primary_auth', 'network', 'engine', 'image_source'):
        if key in values:
            draft[key] = values[key]
    draft.update(name=name, memory=values.get('memory') or None, local_model_ports=values.get('local_model_ports') or None,
                 open_editor=False, editor=editor_settings.copy_choice({**draft.get('editor', {}), 'mode': values.get('editor', 'browser')}))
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
    draft['options']['browser'] = values.get('browser', draft['options']['browser'])
    if draft['network'] == 'unrestricted':
        draft['allowlist'] = ''
    providers = draft.get('model_providers') or {}
    previous_providers = providers if isinstance(providers, list) else []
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
    if draft.get('local_model_ports') and primary_workspace.agent(draft) == 'pi':
        draft['model_providers'] = {**providers, 'local': {}}
        rules = sandbox.parse_rules(draft.get('allowlist', ''))
        for port in sandbox.local_model_ports(draft['local_model_ports']):
            if ('local-model.internal', port) not in rules:
                rules.append(('local-model.internal', port))
        draft['allowlist'] = '\n'.join(f'{host}:{port}' for host, port in rules)
    if draft['network'] == 'allowlist':
        rules = sandbox.parse_rules(draft.get('allowlist', ''))
        for rule in sandbox.parse_rules('\n'.join(model_providers.required_rules(provider_rows))):
            if rule not in rules:
                rules.append(rule)
        draft['allowlist'] = '\n'.join(f'{host}:{port}' for host, port in rules)
    profile = sandbox.load_profile(draft['profile'])
    draft['profile'] = profile['path']
    draft['_profile_digest'] = profile['digest']
    draft['_common_digest'] = sandbox.common_profile()['digest']
    cli_lifecycle.validate_draft(draft, application.store.root)
    return draft, profile, keys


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
    if agent != 'pi':
        add(settings_catalog.categories(agent)['primary-sign-in'].label,
            [('Host sign-in', 'Copy the host sign-in into this sandbox’s private service' if draft.get('primary_auth') == 'copy' else 'Sign in separately')])
    add(settings_catalog.CATEGORIES['editor-settings'].label, [('Editor', editor_settings.modes(agent)[draft['editor']['mode']]),
        ('Browser file uploads', 'On' if draft['editor']['allow_uploads'] else 'Off')])
    add(settings_catalog.CATEGORIES['folders'].label, [('Workspace', draft['workspace']),
        ('Starting folder', draft.get('working_directory', '.')),
        ('Additional folders', '\n'.join(f'{row["name"]}: {row["source"]} ({"read-only" if row.get("read_only", True) else "read and write"})' for row in draft.get('extra_folders', [])) or 'None')])
    add(settings_catalog.CATEGORIES['resources'].label, [('Container profile', profile['name']), ('Profile revision', profile['digest']),
        ('Profile services', ', '.join(profile.get('services', {})) or 'None'), ('Memory limit', draft.get('memory') or 'No explicit limit'),
        ('Container engine', draft['engine']), ('Image setup', draft['image_source']), ('Environment file', draft.get('env_file') or 'None'),
        *([('Pi settings folder used to seed the private home',draft['pi_config'])] if draft.get('pi_config') else [])])
    from . import network_groups, web_access
    search = selected['web_access']
    add(settings_catalog.CATEGORIES['network-settings'].label, [('Network', settings_catalog.network_mode_label(draft['network'])),
        ('Additional destinations', draft.get('allowlist', '') or 'None'),
        ('Website categories', ', '.join(network_groups.catalog()[key]['title'] for key in selected['website_groups']) or 'None'),
        ('Web Search', 'On' if search['enabled'] else 'Off'), ('Search mode', search['mode']),
        ('Search providers', ', '.join(web_access.SERVICES[key][0] for key in web_access.active(search)) or 'None')])
    add(settings_catalog.CATEGORIES['approval-settings'].label, [(settings_catalog.CONTROL_LABELS[key],
        'On' if selected[key] is True else 'Off' if selected[key] is False else selected[key])
        for key in ('approval', 'inner_sandbox', 'protect_credentials', 'protect_browser_credentials', 'native_approval')])
    add(settings_catalog.CATEGORIES['agent-tools'].label, [(settings_catalog.CONTROL_LABELS[key], 'On' if selected[key] else 'Off')
        for key in ('browser', 'goals', 'scheduling', 'question_forms')] + [('Subagents', 'On' if draft.get('subagents') else 'Off'),
        ('Conversation recall', selected['compaction_recall'])])
    providers = draft.get('model_providers') or {}
    add(settings_catalog.CATEGORIES['models'].label, [('Host-local model ports', draft.get('local_model_ports') or 'None'),
        ('Provider plugins', ', '.join(providers if isinstance(providers, dict) else (row['name'] for row in providers)) or 'None'),
        ('Voice input', 'On' if selected['voice_input'] else 'Off'), ('Speech model', selected['voice_input_model'] or 'Not selected')])
    add(settings_catalog.CATEGORIES['skills'].label, [('Additional skills', ', '.join(draft.get('library_skills', []) + [row['name'] for row in draft.get('extra_skills', [])]) or 'None'),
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
    network_group = next(row for row in groups if row['label'] == settings_catalog.CATEGORIES['network-settings'].label)
    network_group['rows'].append({'label': 'Search provider settings', 'value': '\n'.join(
        f'{web_access.SERVICES[name][0]}: {row["endpoint"] or "Default endpoint"}; {row["model"] or "Automatic model"}; '
        + ('saved API key selected' if row['has_key'] else 'no saved API key') for name, row in search['providers'].items()) or 'None'})
    order = {category.label: index for index, category in enumerate(settings_catalog.categories(primary_workspace.agent(draft)).values())}
    return sorted(groups, key=lambda group: -1 if group['label'] == 'Sandbox' else order.get(group['label'], len(order)))


def preview(application, body, session):
    if set(body) != {'draft', 'revision'}:
        raise ValueError('Review the exact saved creation draft and revision.')
    row = draft_record(application, body['draft'], body['revision'])
    draft, profile, keys = compile_draft(application, row['sections'][0]['values'])
    search = draft['options']['web_access']
    for provider, value in search['providers'].items():
        value['has_key'] = bool(keys.get(provider))
    conflicts = application.service.check_creation(draft)
    conflicts.require_available()
    draft['engine'] = conflicts.engine
    key = secrets.token_hex(16)
    plan = {'title': 'Create sandbox', 'completion': f'Sandbox {draft["name"]} is ready. Open it or configure its model connection in Settings.',
            'draft': draft, 'profile_digest': profile['digest'], 'common_digest': draft['_common_digest']}
    saved = {'id': key, 'kind': 'creation', 'root': application.store.identity, 'name': draft['name'],
        'instance': secrets.token_hex(16), 'session': manager_jobs.session_identity(session),
        'revision': manager_jobs.digest(draft), 'operation_digest': manager_jobs.digest(plan),
        'draft_id': row['id'], 'draft_revision': row['revision'], 'plan': plan, 'created': time.time()}
    if keys:
        from . import manager_connections
        saved['credential_commitment'] = manager_connections.commitment(
            manager_connections.verifier(application, key), saved['operation_digest'], keys)
    application.store.put('reviews', key, saved)
    return {'id': key, 'name': draft['name'], 'groups': review_groups(draft, profile),
        'notes': ['The selected workspace is kept. This sandbox gets its own private home and saved conversations.',
                  'Images and profile software may be downloaded or built. Closing the browser does not cancel an accepted job.',
                  'Existing resources with this name block creation; this action never deletes conflicting data.']}


def check_inputs(application, saved):
    plan, draft = saved['plan'], saved['plan']['draft']
    if (manager_jobs.digest(plan) != saved['operation_digest'] or manager_jobs.digest(draft) != saved['revision']
            or sandbox.load_profile(draft['profile'])['digest'] != plan['profile_digest']
            or sandbox.common_profile()['digest'] != plan['common_digest']):
        raise ValueError('The reviewed creation inputs or Factory image sources changed. Review the current choices again; the previous draft is kept.')
    if source := draft.get('reuse_from'):
        with application.sandbox(source, draft['_reuse_instance']) as (state, _, config):
            manager_lifecycle.check_recovery(state)
            if operations.copy_revision({'name': source, 'config': config}, application.store.root) != draft['_reuse_state_revision']:
                raise ValueError('The source sandbox settings changed after copy review. Start a new review; no copy was started.')
    cli_lifecycle.validate_draft(draft, application.store.root)
    application.service.check_creation(draft).require_available()


def apply(application, body, session):
    if set(body) != {'review', 'invocation'}:
        raise ValueError('Create the exact reviewed configuration using its review and invocation IDs.')
    for value in body.values():
        identifier(value)
    fingerprint = manager_jobs.digest(body)
    prior = manager_jobs.existing(application.store, body['review'], body['invocation'], fingerprint)
    if prior:
        return manager_lifecycle.public(application.store, application.store.get('jobs', prior['id']))
    with ExitStack() as ownership:
        envelope = None
        with manager_jobs.review_validation(application.store, body['review'], body['invocation'], fingerprint):
            saved = application.store.get('reviews', body['review'])
            if (not saved or saved.get('kind') != 'creation' or saved['root'] != application.store.identity
                    or saved['session'] != manager_jobs.session_identity(session)):
                raise ValueError('This creation review belongs to another session or Factory root. Review the saved draft again.')
            ownership.enter_context(operation_locks.sandbox(saved['name'], 'create'))
            fd = ownership.enter_context(manager_lifecycle.claim(application.store, saved['id']))
            if saved.get('credential_commitment'):
                from . import manager_connections
                keys = search_keys(saved['plan']['draft'])
                verifier = manager_connections.verifier(application, saved['id'])
                if not hmac.compare_digest(manager_connections.commitment(verifier, saved['operation_digest'], keys), saved['credential_commitment']):
                    raise ValueError('The saved Web Search keys changed or Factory restarted after review. Your creation draft is kept; review it again before creating the sandbox.')
                envelope = json.dumps({'run': True, 'keys': keys, 'verifier': verifier.hex()})
                if len(envelope.encode()) > manager_connections.INPUT_LIMIT:
                    raise ValueError('The private creation input exceeds the supported control-message size. No sandbox was created.')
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


def search_keys(draft):
    """New uses endpoint-matched workstation keys; Copy never falls back to them."""
    from . import web_access
    if draft.get('reuse_from') or primary_workspace.agent(draft) != 'pi':
        return {}
    return private_keys(operations.default_search_keys(draft['options']['web_access']))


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
        if not isinstance(envelope, dict) or set(envelope) != {'run', 'keys', 'verifier'} or envelope['run'] is not True:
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
            if saved.get('credential_commitment'):
                if verifier is None or not hmac.compare_digest(manager_connections.commitment(verifier, saved['operation_digest'], keys), saved['credential_commitment']):
                    raise ValueError('The private creation input differs from its reviewed search connections. No sandbox was created.')
            elif envelope is not None:
                raise ValueError('This creation review did not authorize a private search-key handoff. No sandbox was created.')
            check_inputs(application, saved)
            draft = saved['plan']['draft']
            if job.get('cancel_requested'):
                controller.cancel()
            manager_jobs.publish(store, key, {'status': 'running', 'steps': steps,
                **({'cancel_status': 'accepted'} if job.get('cancel_requested') else {})})
            if not job.get('cancel_requested'):
                watcher = threading.Thread(target=watch_cancel, name='factory-web-create-cancel')
                watcher.start()
            application.service.create(draft, keys or None, lambda line: print(manager_lifecycle.diagnostic(line), flush=True), cancellation=controller)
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
            with store.locked():
                current = store.get('jobs', key)
                manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps,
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

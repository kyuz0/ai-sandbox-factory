"""Settings ZIP sources for the native manager creation form and its worker."""
from contextlib import contextmanager
from copy import deepcopy
import os
import stat

from . import (frozen_inputs, host_platform, manager_creation_choices, manager_lifecycle,
               manager_creation_setup, manager_transfers, primary_workspace, prompt_controls, registry, settings_archive, settings_transfer)
from .manager_store import identifier, private_directory

PROFILE = '@archive'


def _paths(store, key):
    directory = private_directory(store.path / 'transfers')
    return directory / (identifier(key) + '.zip'), directory / (key + '.json')


def receipt(store, key):
    record = store.get('transfers', identifier(key))
    if not record or record.get('id') != key or record.get('root') != store.identity:
        raise ValueError('This settings import belongs to another Factory root or was discarded. Inspect the intended ZIP again.')
    if not record.get('sha256'):
        raise ValueError('This settings inspection was interrupted. Inspect the same source again to recover its retained copy.')
    return record


@contextmanager
def open_archive(store, key):
    record = receipt(store, key)
    path, _ = _paths(store, key)
    with manager_transfers._verified_stage(path, record['sha256']) as source:
        with settings_archive.open_settings(record['label'], record['sha256'], source=source) as opened:
            yield opened, record


def _copy_source(store, selected, destination):
    path = manager_transfers._external(store, selected)
    with manager_transfers._directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        with os.fdopen(fd, 'rb') as source:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError('Choose a regular settings ZIP on the computer running Factory.')
            digest = manager_transfers._copy_digest(source, destination)
            after = os.fstat(fd)
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('The selected settings ZIP changed while being read. Inspect the current file again.')
    return digest


def _capture(store, key, selected):
    path, metadata = _paths(store, key)
    selected_path = manager_transfers._external(store, selected)
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError('An unrecorded settings copy is retained for this inspection. Inspect the source in a new draft.')
    pending = {'id': key, 'root': store.identity, 'source': selected, 'label': selected_path.name}
    # Bind a crash-surviving copy to its exact inspection before creating it.
    store.put('transfers', key, pending)
    # Publish the verified digest only after native ZIP and package validation.
    with manager_transfers._directory(store.path) as owner:
        os.fsync(owner)
    with manager_transfers._directory(path.parent) as directory:
        fd = os.open(path.name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, 'w+b') as target:
            created = os.fstat(fd)
            record = None
            try:
                digest = _copy_source(store, selected, target)
                target.flush()
                os.fchmod(fd, 0o400)
                os.fsync(fd)
                os.fsync(directory)
                target.seek(0)
                label = host_platform.local_path(selected).name
                with settings_archive.open_settings(label, digest, source=target) as opened:
                    settings_transfer.inspect(opened)
                record = {'id': key, 'root': store.identity, 'source': selected, 'label': label, 'sha256': digest}
                store.put('transfers', key, record)
            except BaseException:
                # A directory-fsync error can follow atomic receipt replacement.
                # Keep the verified ZIP whenever that receiver may have committed.
                remove = record is None
                if record is not None:
                    try:
                        published = store.get('transfers', key)
                        remove = not published or not published.get('sha256')
                    except (OSError, ValueError):
                        remove = False
                if remove:
                    manager_transfers._unlink_owned(path, created)
                    metadata.unlink(missing_ok=True)
                raise


def _recover_capture(store, key, pending):
    """Verify a retained capture without reopening or repeating its source read."""
    path, _ = _paths(store, key)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        # No copy was created; the user's explicit inspection can start it.
        return _capture(store, key, pending['source'])
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)):
            raise ValueError('The retained settings copy changed. Keep this inspection and inspect the source in a new draft.')
        try:
            with settings_archive.open_settings(pending['label'], source=source) as opened:
                settings_transfer.inspect(opened)
                digest = opened.digest
        except ValueError as error:
            raise ValueError('The interrupted settings copy could not be verified. It is kept; inspect the original ZIP in a new draft. '
                             + str(error)) from error
        os.fchmod(fd, 0o400)
        os.fsync(fd)
        with manager_transfers._directory(path.parent) as directory:
            os.fsync(directory)
        store.put('transfers', key, {**pending, 'sha256': digest})


def _baseline(opened, record, values):
    from . import operations, sandbox
    draft = settings_transfer.imported_draft(opened, record['label'])
    draft.setdefault('primary_agent', primary_workspace.agent(draft))
    if agent := values.get('primary_agent'):
        draft = operations.copy_for_agent(draft, agent)
    if 'editor' in values:
        draft['editor']['mode'] = values['editor']
    if 'allow_uploads' in values:
        draft['editor']['allow_uploads'] = values['allow_uploads']
    if 'local_model_ports' in values:
        draft['local_model_ports'] = values['local_model_ports'] or None
    profile = frozen_inputs.imported_profile(opened.inputs)
    selected = values.get('profile', PROFILE)
    if selected != PROFILE:
        if selected not in registry.choices('profile'):
            raise ValueError('The selected local profile is no longer installed. Choose the archive profile or another local profile.')
        profile = sandbox.load_profile(selected)
    draft['profile'] = profile['path']
    providers = [dict(row, imported_setup=True) for row in opened.inputs['model_providers'] if row['name'] != 'local']
    return draft, profile, providers


def describe(application, values, *, form_values=None):
    from . import manager_creation
    with open_archive(application.store, values['import_id']) as (opened, record):
        draft, profile, providers = _baseline(opened, record, values)
        result = manager_creation.form_choices(application)
        result['profiles'].insert(0, {'id': PROFILE, 'label': 'Imported profile · ' + opened.inputs['profile']['name'],
            'agents': opened.inputs['profile'].get('agents', list(primary_workspace.AGENTS) if opened.inputs['profile']['name'] == 'base' else ['pi'])})
        result.update(archive={'label': record['label'], 'sha256': opened.digest, 'requirements': opened.requirements,
                               'notices': list(opened.notices)},
                      controls=[*manager_creation_choices.controls(draft, profile),
                                *manager_creation_setup.controls(draft, providers, form_values=form_values)],
                      prompt=prompt_controls.describe(draft.get('system_prompt')))
        result['values'] = dict(manager_creation.project(draft), profile=PROFILE, import_id=record['id'], primary_auth='login',
                                archive_path=record['source'], archive_request=record['id'])
        return result


def inspect(application, body):
    if (set(body) != {'id', 'revision', 'source'} or type(body['revision']) is not int or body['revision'] != 0
            or not isinstance(body['source'], str) or not body['source'].strip()):
        raise ValueError('Inspect one host settings ZIP in a new creation draft.')
    from . import manager_creation
    store, key = application.store, identifier(body['id'])
    with manager_lifecycle.claim(store, key):
        existing = store.get('drafts', key)
        if existing and (existing['name'] != manager_creation.NAMESPACE or existing['sections'][0]['values'].get('import_id') != key):
            raise ValueError('This draft is already in use. Choose a new import draft.')
        if recorded := store.get('transfers', key):
            if recorded.get('root') != store.identity or recorded.get('source') != body['source']:
                raise ValueError('This request already identifies another source. Inspect the new ZIP in a separate draft.')
            if not recorded.get('sha256'):
                _recover_capture(store, key, recorded)
        else:
            _capture(store, key, body['source'])
        data = describe(application, {'import_id': key})
        draft = existing or manager_creation.save_draft(application, {'id': key, 'revision': 0, 'values': data['values']})
        if not any(item['id'] == key for item in data['drafts']):
            data['drafts'].insert(0, {'id': key, 'revision': draft['revision'], 'updated': draft['updated'],
                'label': draft['sections'][0]['values'].get('name') or 'Untitled sandbox', 'source': data['archive']['label']})
        return {**data, 'draft': draft}


def discard(store, draft, revision):
    """Remove the last explicitly discarded archive only when no unfinished work can need it."""
    key = draft['sections'][0]['values']['import_id']
    with store.locked():
        if any(row['id'] != draft['id'] and row['name'] == '@creation' and row['sections'][0]['values'].get('import_id') == key
               for row in store.list('drafts')):
            return store.discard_draft(draft['id'], revision)
        for row in store.list('reviews'):
            if row.get('plan', {}).get('import_id') == key:
                job = store.get('jobs', row['id'])
                if job and job.get('status') != 'succeeded':
                    return store.discard_draft(draft['id'], revision)
        record = receipt(store, key)
        path, metadata = _paths(store, key)
        with manager_transfers._verified_stage(path, record['sha256']) as source:
            store.discard_draft(draft['id'], revision)
            manager_transfers._unlink_owned(path, os.fstat(source.fileno()))
            metadata.unlink()

def _overrides(application, values, opened):
    from . import cli_lifecycle, editor_settings, folders
    from .sandbox_options import SANDBOX_NAME, SANDBOX_NAME_ERROR
    if not SANDBOX_NAME.fullmatch(values.get('name', '')):
        raise ValueError('Choose a new sandbox name. ' + SANDBOX_NAME_ERROR)
    changes = {key: value for key, value in values.items()
               if key in cli_lifecycle.REQUEST_FIELDS and key not in ('editor', 'extra_folders', 'profile')}
    if not changes.get('workspace'):
        raise ValueError('Choose the existing workspace folder for the imported sandbox.')
    editor = editor_settings.copy_choice(opened.settings.get('editor', {}))
    changes['editor'] = {**editor, 'mode': values.get('editor', editor['mode'])}
    changes['editor']['allow_uploads'] = values.get('allow_uploads', changes['editor']['allow_uploads'])
    if values['profile'] != PROFILE:
        if values['profile'] not in registry.choices('profile'):
            raise ValueError('Choose the verified archive profile or an installed container profile.')
        changes['profile'] = values['profile']
    if 'extra_folders' in values:
        changes['extra_folders'] = folders.prepare_rows(values['extra_folders'], changes['workspace'], application.store.root,
            private_paths=[changes.get('pi_config')])
    changes['options'] = {'browser': values.get('browser', opened.settings.get('options', {}).get('browser', False))}
    if 'prompt_choice' in values:
        changes['system_prompt'] = prompt_controls.resolve({k: values[k] for k in prompt_controls.FIELDS if k in values},
                                                           opened.settings.get('system_prompt'))
    for key in ('memory', 'local_model_ports'):
        if key in changes and not changes[key]:
            changes[key] = None
    return changes


def runtime_revision(draft, archive_digest):
    """Bind normalized recipient paths and effective settings across separate archive extractions."""
    from . import manager_jobs
    public = deepcopy(draft)
    frozen = public.pop('_frozen_inputs')
    public.pop('_reviewed_inputs', None)
    if public['profile'] == frozen['profile']['path']:
        public['profile'] = {'archive_profile': frozen['profile']['digest']}
    # These are the exact extracted package locations assigned by open_settings.
    # Keep the native skill descriptors, and substitute only the verified archive package path.
    archived = {row['path']: row['name'] for row in frozen['extra_skills']}
    for row in public.get('extra_skills', []):
        if row.get('path') in archived:
            row['path'] = {'archive_skill': archived[row['path']]}
    return manager_jobs.digest({'archive': archive_digest, 'runtime': public})


@contextmanager
def compiled(application, values, sections, *, search_keys, expected=None, for_cleanup=False):
    if for_cleanup and (search_keys or expected is not None):
        raise ValueError('Cleanup compiles public imported choices without private input or creation approval.')
    from types import SimpleNamespace
    from . import cli_lifecycle, creation_workspace, sandbox
    with open_archive(application.store, values['import_id']) as (opened, record):
        form, profile, providers = _baseline(opened, record, values)
        changes = _overrides(application, values, opened)
        shared = [row for row in sections if manager_creation_setup.owns(row['section'])]
        ordinary = [row for row in sections if not manager_creation_setup.owns(row['section'])]
        if for_cleanup:
            manager_creation_choices.apply_sections(form, profile, ordinary, {}, require_private=False)
        else:
            manager_creation_choices.apply_sections(form, profile, ordinary, search_keys)
        manager_creation_setup.apply_sections(form, shared, providers, **({'for_cleanup':True} if for_cleanup else {}))
        changes['options'] = {**form['options'], **changes['options']}
        changes.update({key: form[key] for key in ('allowlist', 'advisors', 'repositories', 'ssh', 'library_skills', 'subagents')
                        if key in form})
        if form.get('aws_access', {}).get('profile') or any(row['section'] == 'connector:aws' for row in shared):
            changes['aws_access'] = form.get('aws_access', {})
        changes['model_providers'] = settings_transfer.providers_for_local_ports(
            form.get('model_providers', {}), form.get('local_model_ports'))
        changes['hosted_connections'] = {name: {key: value for key, value in row.items() if key != 'provider'}
                                         for name, row in form.get('_hosted_changes', {}).items()}
        changes['connectors'] = form.get('connector_ids', [])
        changes['connector_review'] = {'routes': form.get('_connector_routes', {}), 'operations': form.get('connector_operations', {}),
                                        'agent_instructions': form.get('_connector_instructions', {})}
        changes['workspace'], requested_workspace = creation_workspace.requested(changes['workspace'], mkdir=values.get('mkdir', False))
        configuration = settings_transfer.creation_settings(opened, changes)
        args = SimpleNamespace(name=values['name'], start=True, open=False, use_defaults=False, secrets_stdin=False)
        draft = cli_lifecycle.complete_draft(configuration, args, staged_inputs=opened.inputs, workspace_receipt=requested_workspace)
        draft['_settings_archive'] = {'sha256': opened.digest, 'settings': opened.settings}
        draft['extra_skills'] = [dict(row, portable_files=True) for row in opened.inputs['extra_skills']]
        draft['website_groups'] = opened.inputs['website_groups']
        draft.update(profile=profile['path'], _profile_digest=profile['digest'], _common_digest=sandbox.common_profile()['digest'],
                     _reviewed_folders=True)
        # Private editor settings are verified by bind_private after the public connection is restored.
        draft['editor'] = form['editor']
        for key in ('_setup_credentials', '_advisor_imports', '_ssh_key', '_ssh_key_duration', '_search_key_actions', 'remove_skills'):
            if key in form:
                draft[key] = form[key]
        for provider, setting in draft['options']['web_access']['providers'].items():
            setting['has_key'] = bool(search_keys.get(provider))
        inputs = manager_creation_choices.package_inputs(draft, profile, providers, fetch=expected is None and not for_cleanup)
        cli_lifecycle.validate_draft(draft, application.store.root)
        if not for_cleanup:
            conflicts = application.service.check_creation(draft)
            conflicts.require_available()
            draft['engine'] = conflicts.engine
        if expected is not None:
            previous = expected['inputs']
            if (opened.digest != expected['sha256'] or draft['engine'] != expected['engine']
                    or any(inputs[role]['context'] != previous[role]['context'] for role in ('profile', 'common'))
                    or any(inputs[key] != previous[key] for key in ('providers', 'library', 'saved_skills'))):
                raise ValueError('A reviewed settings archive or local creation input changed. Review the saved import again.')
            inputs = previous
        draft['_reviewed_inputs'] = inputs
        revision = runtime_revision(draft, opened.digest)
        if expected is not None and revision != expected['runtime_revision']:
            raise ValueError('The approved local folder, credentials recipient or creation settings changed. Review the saved import again.')
        yield draft, profile, {**record, 'runtime_revision': revision}


@contextmanager
def checked(application, saved, search_keys):
    from . import manager_jobs
    plan = saved['plan']
    if manager_jobs.digest(plan) != saved['operation_digest']:
        raise ValueError('The reviewed import changed. Review the saved creation draft again.')
    inputs = {key: value for key, value in plan.items() if key not in ('title', 'completion')}
    if manager_jobs.digest(inputs) != saved['revision']:
        raise ValueError('The reviewed creation source changed. Inspect the current draft.')
    with compiled(application, plan['values'], plan['sections'], search_keys=search_keys, expected=plan) as result:
        yield result


def token_effects(draft):
    from . import connector_settings
    selected = [intent for intent in draft.get('_setup_credentials', {}).values() if intent['group'] == 'connector_tokens']
    if not selected:
        return []
    rows = []
    for intent in selected:
        routes = '\n'.join(f'{name} · {url}' for name, url in intent['routing']['routes'].items())
        rows.append({'label': 'Save workstation token for ' + intent['target'],
                     'value': connector_settings.TOKEN_SHARING + ' The saved token stays on this computer if sandbox creation fails or is cancelled.\n' + routes})
    return rows


def save_connector_tokens(store, job_id, draft, tokens, steps, controller):
    """Persist individually reviewed workstation token writes before reserving the new sandbox."""
    from . import connectors, creation, manager_jobs
    from .connectors.runtime import _validate_token
    if not tokens:
        return
    manifests = draft.get('_frozen_inputs', {}).get('connector_manifests', {})
    # Copy uses the source sandbox's saved manifests even if the same named workstation package was replaced.
    copied = {}
    if source := draft.get('reuse_from'):
        selected = draft.get('connector_ids', [])
        source_state = store.root / source
        for name in selected:
            path = source_state / 'connector-manifests' / (name + '.json')
            if path.is_file():
                copied[name] = connectors._read(path, name)[0]
    pending = []
    for name, token in tokens.items():
        if name not in draft.get('connector_ids', []):
            raise ValueError('The proposed service token does not match a selected connector.')
        plugin = copied.get(name) or settings_transfer._selected_connectors([name], manifests)[0]
        if not plugin.external or dict(plugin.routes) != draft.get('_connector_routes', {}).get(name):
            raise ValueError('The connector routes changed since review. Its workstation token was kept.')
        connectors.permitted_routes(plugin, draft)
        _validate_token(token)
        pending.append((plugin, token))
    for plugin, token in pending:
        if controller.requested.is_set():
            raise creation.Cancelled('Creation was cancelled before saving the next service token.')
        step = {'id': 'connector-token-' + plugin.id, 'label': 'Save workstation token for ' + plugin.title, 'status': 'running'}
        steps.insert(len(steps) - 1, step)
        manager_jobs.publish(store, job_id, {'status': 'running', 'steps': steps})
        try:
            connectors.store_token(plugin, token)
            step['status'] = 'completed'
            manager_jobs.publish(store, job_id, {'status': 'running', 'steps': steps})
        except Exception:
            step['status'] = 'uncertain'
            controller.retry_blocked = True
            raise ValueError(f'The workstation token save for {plugin.title} could not be confirmed. Check its configured status before choosing another write.') from None
    settings_transfer.check_start(draft)

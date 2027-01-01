"""Browser forms and durable jobs for the workstation creation defaults."""
import copy
from contextlib import ExitStack
import hmac
import json
from pathlib import Path
import secrets
import sys
import time

from . import (browser_features, creation_defaults, document_search_controls, editor_settings, git_settings,
               manager_connections, manager_jobs, manager_lifecycle, model_providers, network_groups,
               operation_locks, operations, provider_controls, registry, sandbox, search_credentials,
               settings_catalog, settings_controls, skill_library, voice_input, web_access)
from .manager_store import Store, identifier
from .sandbox_options import PROFILE_SKILLS, SKILLS, memory_limit

NAMESPACE = '@defaults'
JOB_NAME = 'Workstation defaults'


def _providers(values):
    """Adapt selected workstation packages to the shared read-only descriptor."""
    installed = registry.choices('provider')
    rows = []
    for name, settings in values['model_providers'].items():
        if name not in installed:
            continue
        path, info, digest = model_providers.source({}, name)
        public = {key: settings[key] for key, spec in info.get('settings', {}).items()
                  if spec['type'] != 'secret' and isinstance(settings.get(key), str)}
        rows.append({'name': name, 'path': str(path), 'manifest': info, 'digest': digest, 'settings': public})
    return {'model_providers': rows, 'options': values['options']}


def _controls(values):
    selected = values['options']
    controls = []
    field = browser_features.field

    def section(key, category, label, fields):
        controls.append({'id': key, 'category': category, 'label': label, 'fields': fields})

    section('identity', 'identity', 'New sandboxes', [
        field('profile', 'Default container profile', 'select', values['profile'],
              choices=[(label, name) for name, label in operations.profile_titles().items()]),
        field('workspace_parent', 'Workspace parent folder', value=values['workspace_parent'], browse={})])
    config = _providers(values)
    groups = settings_controls.groups(values)
    group_fields = lambda specs: [spec.describe(values, None) for spec in specs]
    model_fields = group_fields(groups['models'][1])
    section('models', 'models', settings_catalog.LOCAL_MODELS_LABEL, model_fields[:1])
    plugins = []
    for name in registry.choices('provider'):
        if name != 'local':
            form = provider_controls.descriptor(config, name)
            form.update(category='models', help='Reusable settings for new sandboxes.')
            plugins.append(form)
    if plugins:
        controls.append({'id':'provider-plugins', 'label':settings_catalog.PROVIDER_PLUGINS_LABEL,
                         'category':'models', 'fields':[], 'children':plugins})
    section('voice-input', 'models', 'Voice input', model_fields[1:])
    section('editor', 'editor-settings', 'Editor', [
        field('mode', 'Client', 'select', values['editor']['mode'],
              choices=[(label, mode) for mode, label in editor_settings.modes().items()]),
        field('allow_uploads', 'Allow uploads', 'checkbox', values['editor']['allow_uploads']),
        field('open_editor', 'Open client after creation', 'checkbox', values['open_editor'])])
    parts = network_groups.category_sections()
    section('network', 'network-settings', 'Network', [
        settings_controls.NETWORK.describe(values, None),
        field('website_groups', 'Website categories', 'multi', selected['website_groups'],
              choices=[choice for part in parts for choice in part['choices']],
              groups=[{'id': p['id'], 'label': p['label'], 'values': [v for _, v in p['choices']]} for p in parts])])
    search = browser_features.web_search(values)
    search.update(category='network-settings')
    for child in search['children']:
        for provider in child.get('children', [child]):
            provider['help'] = 'Keys are saved privately on this workstation for new sandboxes using this provider and endpoint.'
    controls.append(search)
    section('approvals', 'approval-settings', 'Approvals and sandbox', group_fields(settings_controls.PI_APPROVALS))
    section('features', 'agent-tools', 'Pi features', group_fields(settings_controls.FEATURES))
    names = PROFILE_SKILLS.get(values['profile'], [])
    section('skills', 'skills', 'Skills', [
        field('disabled_skills', 'Disabled profile skills', 'multi', [s for s in names if s in selected['disabled_skills']],
              choices=[(SKILLS[s][0], s) for s in names]),
        field('library_skills', 'Library skills', 'multi', values['library_skills'],
              choices=[(row['name'], key) for key, row in skill_library.entries().items()])])
    identity = selected['git_identity'] or {}
    section('git-identity', 'connectors', 'Git commit identity', [
        field('enabled', 'Set Git commit identity', 'checkbox', bool(identity)),
        field('name', 'Author name', value=identity.get('name', ''), depends='enabled'),
        field('email', 'Author email', value=identity.get('email', ''), depends='enabled')])
    section('communications', 'communications', 'Slack access', [
        field('slack', 'Enable Slack tools', 'checkbox', selected['communications']['slack'])])
    documents = document_search_controls.describe(config)
    documents.update(category='document-search')
    controls.append(documents)
    section('resources', 'resources', 'Resources', [
        field('engine', 'Container engine', 'select', values['engine'],
              choices=[('Automatic', 'auto'), ('Podman', 'podman'), ('Docker', 'docker')]),
        *group_fields(settings_controls.RESOURCES),
        field('env_file', 'Credentials environment file', value=values['env_file'], browse={'mode':'file'}),
        field('pi_config', 'Seed Pi agent directory', value=values['pi_config'], browse={})])
    order = ['identity', *settings_catalog.CATEGORIES]
    return sorted(controls, key=lambda row: order.index(row['category']))


def _forms(controls):
    result = {}
    for control in controls:
        result[control['id']] = control
        result.update(_forms(control.get('children', [])))
    return result


def _endpoint(field, value):
    if not value:
        return
    key = field['key']
    if key == 'endpoint':
        web_access.provider_settings('openai', {'endpoint': value})
    elif key == 'voice_input_url':
        voice_input.endpoint(value)
    elif field.get('network_endpoint'):
        model_providers.public_endpoint(value, field['label'])


def _public_controls(values):
    controls = _controls(values)
    for form in _forms(controls).values():
        for field in form.get('fields', []):
            try:
                _endpoint(field, field['value'])
            except ValueError:
                field.update(value='', value_withheld=True)
    return controls


def metadata(application):
    saved = creation_defaults.snapshot(search_status=True)
    controls = _public_controls(saved['values'])
    categories = {'identity': 'New sandboxes', **{k: v.label for k, v in settings_catalog.CATEGORIES.items()}}
    used = {row['category'] for row in controls}
    return {'receipt': saved['receipt'], 'controls': controls,
            'categories': [{'id': k, 'label': label} for k, label in categories.items() if k in used],
            'drafts': [{k: draft[k] for k in ('id', 'revision', 'updated')} for draft in application.store.list('drafts')
                       if draft['name'] == NAMESPACE and draft['instance'] == application.store.identity]}


def _validated(data, forms):
    sections, providers, receipt = data['sections'], data['search_key_providers'], data['receipt']
    if not isinstance(receipt, dict) or set(receipt) != {'revision', 'path', 'keys_path'} or not all(isinstance(v,str) for v in receipt.values()):
        raise ValueError('Use the workstation defaults receipt shown when this form was opened.')
    if not isinstance(sections, list) or not isinstance(providers, list) or not all(
            isinstance(p, str) and p in web_access.SERVICES and web_access.SERVICES[p][1] for p in providers):
        raise ValueError('Save only the displayed defaults sections and search provider selections.')
    seen = set()
    for row in sections:
        if not isinstance(row, dict) or set(row) != {'section', 'values'} or not isinstance(row['section'], str):
            raise ValueError('Each defaults section needs its displayed identifier and fields.')
        section, changes = row['section'], row['values']
        form = forms.get(section, {})
        fields = {f['key']: f for f in form.get('fields', []) if f['type'] != 'password' and not f.get('secret')}
        if not fields or section in seen or not isinstance(changes, dict):
            raise ValueError('Each displayed defaults section can be edited once.')
        seen.add(section)
        for key, value in changes.items():
            if (key == 'settings_revision' and 'settings_revision' in form and isinstance(value, str)
                    and len(value) == 64 and all(c in '0123456789abcdef' for c in value)):
                continue
            if key not in fields:
                raise ValueError('A defaults draft can contain only the displayed public fields.')
            f = fields[key]
            kind = f['type']
            if ((kind == 'checkbox' and type(value) is not bool)
                    or (kind == 'multi' and (not isinstance(value,list) or not all(isinstance(v,str) for v in value)))
                    or (kind not in ('checkbox','multi') and not isinstance(value,str))):
                raise ValueError(f'Use the displayed value type for {f["label"]}.')
            _endpoint(f, value)
    if len(providers) != len(set(providers)) or any('search-provider:' + p not in seen for p in providers):
        raise ValueError('Each search key replacement requires its displayed provider section.')
    return data


def save_draft(application, body):
    if set(body) != {'id','revision','receipt','sections','search_key_providers'}:
        raise ValueError('Save the displayed workstation defaults with their receipt and draft revision.')
    data = {k:body[k] for k in ('receipt','sections','search_key_providers')}
    saved = creation_defaults.snapshot(search_status=True)
    _validated(data, _forms(_public_controls(saved['values'])))
    store = application.store
    with store.locked():
        old = store.get('drafts', body['id'])
        if old:
            baseline = old['sections'][0]['values'].get('receipt')
        else:
            baseline = data['receipt']
        if data['receipt'] != baseline:
            raise creation_defaults.DefaultsChanged('The workstation defaults baseline changed. Keep this draft and reopen the current defaults.')
        return store.save_draft(body['id'], name=NAMESPACE, instance=store.identity, revision=body['revision'],
                                sections=[{'section':'defaults', 'values':data}])


def _draft(store, key, revision):
    draft = store.get('drafts', identifier(key))
    if (not draft or draft['name'] != NAMESPACE or draft['instance'] != store.identity
            or type(revision) is not int or draft['revision'] != revision):
        raise ValueError('The workstation defaults draft changed. Review its current saved revision.')
    return draft['sections'][0]['values']


def _review_choices(groups, form, key):
    """Include labels for newly selected providers while keeping labels for removed choices."""
    field = next(row for row in form['fields'] if row['key'] == key)
    for group in groups:
        if group['id'] != form['id']:
            continue
        for change in group['changes']:
            if change['label'] == field['label']:
                known = {value for _, value in change['choices']}
                change['choices'] = [*change['choices'], *(row for row in field['choices'] if row[1] not in known)]


def _compiled(store, data, entered):
    baseline = creation_defaults.snapshot(include_search_keys=True)
    if baseline['receipt'] != data['receipt']:
        raise creation_defaults.DefaultsChanged('Workstation defaults changed after this draft was opened. The saved draft is kept.')
    current = baseline['values']
    forms = _forms(_public_controls(current))
    _validated(data, forms)
    if set(data['search_key_providers']) != entered.keys():
        raise ValueError('Reenter the Web Search keys selected in this draft before reviewing or applying it.')
    result = copy.deepcopy(current)
    selected = result['options']
    groups, bindings = [], {}
    search_rows = {}
    rewrite_keys = False
    original_search = current['options']['web_access']
    documents = None
    for section in data['sections']:
        key = section['section']
        form = forms[key]
        values = dict(section['values'])
        revision = values.pop('settings_revision', None)
        if revision is not None and revision != form.get('settings_revision'):
            raise ValueError('The displayed defaults section changed. Reopen its current settings before review.')
        fields = {f['key']: f for f in form['fields']}
        changes = []
        for name, value in values.items():
            f = fields[name]
            if f['type'] in ('select','multi'):
                allowed = {v for _, v in f['choices']}
                if key == 'web-search' and name == 'search_mode':
                    web_access.provider_order(value, web_access.SERVICES)
                    allowed.add(value)
                if key == 'document-search' and name == 'knowledge_embedding_provider':
                    allowed.update(registry.choices('provider'))
                if any(v not in allowed for v in (value if f['type'] == 'multi' else [value])):
                    raise ValueError(f'Choose a current value for {f["label"]}.')
            if value != f['value']:
                changes.append({'label': f['label'], 'before': f['value'], 'after': value,
                                'type':f['type'], 'choices': f.get('choices', [])})
        if key.startswith('model-provider:'):
            name = key.removeprefix('model-provider:')
            prepared = provider_controls.prepare(_providers(current), key, {**values, 'settings_revision':form['settings_revision']})
            bindings[key] = form['settings_revision']
            if 'model_providers' in prepared['changes']:
                updated = prepared['changes']['model_providers']
                if name in updated:
                    result['model_providers'][name] = {**current['model_providers'].get(name, {}), **updated[name]}
                else:
                    result['model_providers'].pop(name, None)
        elif key.startswith('search-provider:'):
            name = key.removeprefix('search-provider:')
            if name in entered:
                values['api_key'] = entered[name]
            prepared = browser_features.prepare_search(current, key, {**values, 'settings_revision':form['settings_revision']})
            new = prepared['changes'].get('options', current['options'])['web_access']
            if name in entered and not prepared['web_keys'].get(name):
                raise ValueError('Include the selected Web Search provider before entering its key.')
            if name in new['providers']:
                selected['web_access']['providers'][name] = new['providers'][name]
            else:
                selected['web_access']['providers'].pop(name, None)
            search_rows.update(prepared['web_keys'])
            rewrite_keys |= bool(prepared['web_keys'] or prepared['clear_keys'])
            public_fields = {fields[k]['label'] for k in ('endpoint', 'model') if k in fields and name in new['providers']}
            changes = [row for row in changes if row['label'] in public_fields]
            changes.extend(row for row in prepared['summary']
                           if row['label'].startswith('Include ') or row['label'] in ('Credential destination', 'API key'))
        elif key == 'web-search':
            # Apply the root mode after all provider membership changes below.
            pass
        elif key == 'document-search':
            documents = values
        elif key == 'git-identity':
            fields_before = {k:v['value'] for k,v in fields.items()}
            choice = {**fields_before, **values}
            selected['git_identity'] = git_settings.identity({'name':choice['name'], 'email':choice['email']}) if choice['enabled'] else None
        elif key == 'communications':
            selected['communications'].update(values)
        elif key == 'editor':
            if 'open_editor' in values:
                result['open_editor'] = values.pop('open_editor')
            result['editor'] = editor_settings.copy_choice({**current['editor'], **values})
        else:
            for name, value in values.items():
                if name in result:
                    result[name] = value
                else:
                    selected[name] = value
                if name == 'local_model_ports':
                    result[name] = value or None
                    if value:
                        result['model_providers'].setdefault('local', {})
                    else:
                        result['model_providers'].pop('local', None)
                elif name == 'library_skills':
                    skill_library.selections(value)
                elif name == 'disabled_skills':
                    hidden = set(current['options']['disabled_skills']) - set(PROFILE_SKILLS.get(current['profile'], []))
                    selected[name] = sorted(hidden | set(value))
                elif name == 'env_file':
                    sandbox.validate_env(value, state_root=store.root)
                elif name == 'memory':
                    result[name] = memory_limit(value)
        if changes:
            groups.append({'id': key, 'label': form['label'], 'changes':changes})
    for section in data['sections']:
        if section['section'] == 'web-search':
            fields = section['values']
            for key, dest in (('enabled','enabled'), ('search_mode','mode')):
                if key in fields:
                    selected['web_access'][dest] = fields[key]
    if not any(row['section'] == 'web-search' and 'search_mode' in row['values'] for row in data['sections']):
        web_access.reconcile_removal(selected['web_access'])
    if (selected['web_access']['mode'] != original_search['mode']
            and not any(row['section'] == 'web-search' and 'search_mode' in row['values'] for row in data['sections'])):
        group = next((g for g in groups if g['id'] == 'web-search'), None)
        if group is None:
            group = {'id':'web-search', 'label':forms['web-search']['label'], 'changes':[]}
            groups.append(group)
        mode = next(f for f in forms['web-search']['fields'] if f['key'] == 'search_mode')
        group['changes'].append({'label':mode['label'], 'type':'select', 'choices':mode['choices'],
                                 'before':original_search['mode'], 'after':selected['web_access']['mode']})
    if documents is not None:
        doc_config = _providers(result)
        form = document_search_controls.describe(doc_config)
        _review_choices(groups, form, 'knowledge_embedding_provider')
        prepared = document_search_controls.prepare(doc_config, {**documents, 'settings_revision':form['settings_revision']})
        selected.update({k:v for k,v in prepared['changes'].get('options',{}).items() if k in document_search_controls.FIELDS})
    embedding = selected['knowledge_embedding_provider']
    if embedding and embedding in current['model_providers'] and embedding not in result['model_providers']:
        raise ValueError('The embedding provider is no longer configured. Choose another provider in Document search.')
    result = operations.validate_defaults(result)
    if (result['editor']['mode'] == 'browser' and (current['editor'] != result['editor'] or current['engine'] != result['engine'])
            and editor_settings.default_mode(result['engine']) != 'browser'):
        raise ValueError('Browser editor requires rootless Podman. Choose Pi CLI or a supported engine.')
    if result['local_model_ports'] and any(result[k] != current[k] for k in ('network','engine','local_model_ports')):
        actual = sandbox.choose_engine(result['engine'], quiet=True)
        ports = sandbox.local_model_ports(result['local_model_ports'])
        sandbox.configure_local_gateway({'engine':actual, 'network':result['network']}, result['local_model_ports'],
                                       [('local-model.internal', port) for port in ports])
    search = result['options']['web_access']
    complete = None
    search_edited = any(row['section'] == 'web-search' or row['section'].startswith('search-provider:') for row in data['sections'])
    if search_edited:
        _review_choices(groups, browser_features.web_search(result), 'search_mode')
        complete = {name: key for name, key in baseline['keys'].items()
                    if name in search['providers'] and original_search['providers'][name]['endpoint'] == search['providers'][name]['endpoint']}
        for name, key in search_rows.items():
            if key:
                complete[name] = key
            else:
                complete.pop(name, None)
        for name, row in search['providers'].items():
            row['has_key'] = bool(complete.get(name))
        if search['enabled'] and not web_access.active(search):
            raise ValueError('Configure an active Web Search provider before saving these defaults.')
        if not rewrite_keys:
            complete = None
    changes = {key: value for key, value in result.items() if value != current[key]}
    if not changes and not rewrite_keys:
        raise ValueError('Change a workstation default before reviewing.')
    order = {key:index for index,key in enumerate(forms)}
    return changes, complete, sorted(groups, key=lambda group: order[group['id']]), bindings


def preview(application, body, session):
    if not {'draft','revision'} <= body.keys() or body.keys() - {'draft','revision','search_private'}:
        raise ValueError('Review the exact saved defaults draft and enter its selected private keys.')
    store = application.store
    data = _draft(store, body['draft'], body['revision'])
    entered = search_credentials.private(body.get('search_private', {}))
    _, _, groups, bindings = _compiled(store, data, entered)
    key = secrets.token_hex(16)
    plan = {'title':'Save workstation defaults', 'completion':'Workstation defaults saved.', 'data':data,
            'draft':body['draft'], 'draft_revision':body['revision'], 'groups':groups, 'bindings':bindings}
    saved = {'id':key, 'kind':'defaults', 'root':store.identity, 'instance':store.identity, 'name':JOB_NAME,
             'session':manager_jobs.session_identity(session), 'operation_digest':manager_jobs.digest(plan),
             'revision':data['receipt']['revision'], 'plan':plan, 'created':time.time()}
    if entered:
        verifier = manager_connections.verifier(application, key)
        saved['credential_commitment'] = manager_connections.commitment(verifier, saved['operation_digest'], entered)
    store.put('reviews', key, saved)
    return {'id':key, 'title':plan['title'], 'groups':groups,
            'notes':['These choices apply to future sandboxes. Existing sandboxes keep their settings.']}


def _check(store, saved, entered, verifier, job=None):
    plan = saved['plan']
    if (saved.get('kind') != 'defaults' or saved['name'] != JOB_NAME or saved['root'] != store.identity
            or saved['instance'] != store.identity or saved['operation_digest'] != manager_jobs.digest(plan)
            or (job and any(job[k] != saved[k] for k in ('root','instance','name','kind','revision','operation_digest')))):
        raise ValueError('The workstation defaults operation no longer matches its reviewed root.')
    if entered or 'credential_commitment' in saved or verifier:
        if len(verifier) != 32 or not hmac.compare_digest(manager_connections.commitment(verifier, saved['operation_digest'], entered),
                                                         saved.get('credential_commitment','')):
            raise ValueError('The Web Search keys changed or Factory restarted. Reenter the keys and review this draft again.')
    changes, keys, groups, bindings = _compiled(store, plan['data'], entered)
    # JSON storage represents descriptor choice tuples as lists.
    if manager_jobs.digest([groups, bindings]) != manager_jobs.digest([plan['groups'], plan['bindings']]):
        raise ValueError('The available defaults choices changed. Review their current values again.')
    return changes, keys


def apply(application, body, session):
    if not {'review','invocation'} <= body.keys() or body.keys() - {'review','invocation','search_private'}:
        raise ValueError('Apply the reviewed defaults using their review and invocation IDs.')
    store = application.store
    key, invocation = identifier(body['review']), identifier(body['invocation'])
    fingerprint = manager_jobs.digest({'kind':'defaults','review':key,'invocation':invocation})
    old = manager_jobs.existing(store, key, invocation, fingerprint)
    if old:
        return manager_lifecycle.public(store, store.get('jobs', old['id']))
    with ExitStack() as ownership:
        with manager_jobs.review_validation(store, key, invocation, fingerprint):
            fd = ownership.enter_context(manager_lifecycle.claim(store, key))
            saved = store.get('reviews', key)
            if not saved or saved.get('session') != manager_jobs.session_identity(session):
                raise ValueError('Review this workstation defaults draft in the current browser session.')
            entered = search_credentials.private(body.get('search_private', {}))
            verifier = manager_connections.verifier(application, key) if saved.get('credential_commitment') else b''
            _check(store, saved, entered, verifier)
            envelope = json.dumps({'run':True, 'keys':entered, 'verifier':verifier.hex()})
        with store.locked():
            with manager_jobs.review_validation(store, key, invocation, fingerprint):
                data = _draft(store, saved['plan']['draft'], saved['plan']['draft_revision'])
                if data != saved['plan']['data']:
                    raise ValueError('The workstation defaults draft changed after review.')
            job, created = manager_jobs.admit(store,key,invocation,fingerprint,saved)
        if created:
            manager_lifecycle.launch(store, job, fd, private_input=envelope)
        return manager_lifecycle.public(store, store.get('jobs', job['id']))


def observe(store, job):
    if job['status'] not in manager_jobs.TERMINAL:
        try:
            with manager_lifecycle.claim(store, job['id']):
                manager_jobs.publish(store, job['id'], {'status':'uncertain',
                    'error':'The defaults worker stopped before confirming its result. Inspect workstation defaults before another save.'},
                    expected=('admitted','running'))
        except operation_locks.LockBusy:
            pass
    return manager_lifecycle.public(store, store.get('jobs', job['id']))


def execute(root, key, fd, envelope):
    store = Store(root)
    key = identifier(key)
    with manager_lifecycle.claim(store, key, fd):
        job = store.get('jobs', key)
        if not job or job.get('kind') != 'defaults' or job['root'] != store.identity or job['status'] != 'admitted':
            raise ValueError('The defaults worker has no unconsumed admission at this root.')
        returned = False
        try:
            if not isinstance(envelope, dict) or set(envelope) != {'run','keys','verifier'} or envelope['run'] is not True:
                raise ValueError('The defaults worker did not receive its reviewed private input.')
            entered = search_credentials.private(envelope['keys'])
            try:
                verifier = bytes.fromhex(envelope['verifier'])
            except (ValueError, TypeError):
                raise ValueError('The defaults worker received an invalid verifier.') from None
            saved = store.get('reviews', job['review'])
            if not saved or saved['id'] != job['review']:
                raise ValueError('The defaults review is missing.')
            changes, keys = _check(store, saved, entered, verifier, job)
            manager_jobs.publish(store, key, {'status':'running'})
            creation_defaults.save(changes, keys=keys, expected=saved['plan']['data']['receipt'])
            returned = True
            manager_jobs.publish(store, key, {'status':'succeeded'})
            return True
        except Exception as error:
            status = 'uncertain' if returned or isinstance(error, creation_defaults.DefaultsUncertain) else 'failed'
            message = manager_lifecycle.diagnostic(str(error))
            if isinstance(envelope, dict) and isinstance(envelope.get('keys'), dict):
                for value in envelope['keys'].values():
                    if isinstance(value, str) and value:
                        message = message.replace(value, '[redacted]')
            manager_jobs.publish(store, key, {'status':status, 'error':message})
            return False


def main():
    root, key, fd = sys.argv[1:]
    raw = sys.stdin.buffer.read(manager_connections.INPUT_LIMIT + 1)
    if len(raw) > manager_connections.INPUT_LIMIT:
        raise ValueError('The private defaults input exceeds the supported limit.')
    return execute(root, key, int(fd), json.loads(raw))


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)

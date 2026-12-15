"""Creation-time provider selection and explicit private inputs for native setup."""
import hashlib
from copy import deepcopy
from dataclasses import dataclass
from types import SimpleNamespace

from . import (cli_lifecycle, editor_controls, editor_settings, hosted_models, host_platform, inference, manager_connections, manager_provider_keys,
               model_providers, primary_workspace, provider_controls, provider_credentials, registry, repositories,
               sandbox, settings_catalog)
from .browser_features import field
from .manager_store import identifier
from . import manager_creation_services as services


def _section(section, label, fields):
    return {'id': section, 'category': 'models', 'label': label, 'fields': fields}


def _selected(draft):
    selected = draft.get('model_providers', {})
    if isinstance(selected, list):
        return model_providers.selected_settings(draft)
    return selected or {}


def _record(name, records, settings):
    source = next((row for row in records if row['name'] == name), None)
    if source is None:
        path, manifest, digest = model_providers.source({}, name)
        source = {'name': name, 'path': str(path), 'manifest': manifest, 'digest': digest}
    return {**source, 'settings': settings}


def _plugin_form(name, selected, records):
    enabled = name in selected
    row = _record(name, records, selected.get(name, {}))
    form = provider_controls.descriptor({'model_providers': [row]}, name)
    form.update(category='models', status='On' if enabled else 'Off',
                help='Configure the provider for this sandbox.')
    form['fields'][0]['value'] = enabled
    return form, row


def _choice_fields(binding, *, required=False, iam=False):
    if iam:
        return [field(key, label, 'password', '', secret=True, depends='enabled')
                for key, label in (('access_key', 'AWS access key ID'), ('secret_key', 'AWS secret access key'),
                                   ('session_token', 'Session token (optional)'))]
    choices = [('Enter an API key', 'enter')]
    if not required:
        choices.insert(0, ('No API key', 'later'))
    records = provider_credentials.entries(binding) if binding else {}
    choices.extend((row['label'], ref) for ref, row in records.items())
    fields = [field('credential', 'API key source', 'select', choices[0][1], choices=choices),
              field('key', 'API key', 'password', '', secret=True, visible_when={'credential': 'enter'})]
    if binding:
        fields.extend([field('label', 'Save key on this computer as (optional)', visible_when={'credential': 'enter'}),
                       field('replace', 'Replace saved key', 'select', '', visible_when={'credential': 'enter'},
                             choices=[('Keep existing keys', ''), *((row['label'], ref) for ref, row in records.items())])])
    return fields


def _hosted_form(name, routing, pending):
    public = routing if routing is not None else {}
    fields = [field('enabled', 'Enable ' + hosted_models.PROVIDERS[name], 'checkbox', routing is not None)]
    if name == 'azure':
        fields.append(field('endpoint', 'Azure HTTPS endpoint', value=public.get('endpoint', ''), depends='enabled'))
    if name == 'amazon-bedrock':
        fields += [field('region', 'AWS region', value=public.get('region', ''), depends='enabled'),
                   field('method', 'Authentication', 'select', public.get('method', 'bearer'), depends='enabled',
                         choices=[('Bearer token', 'bearer'), ('IAM credentials', 'iam')])]
    routing_values = {f['key']: pending.get(f['key'], f['value']) for f in fields}
    try:
        binding = hosted_models.credential_scope({'provider': name, **routing_values})
    except ValueError:
        # Incomplete recipient edits can be retained. The complete routing is validated on review.
        binding = None
    private = _choice_fields(binding, required=True)
    if name == 'amazon-bedrock':
        for item in private:
            item['visible_when'] = {**item.get('visible_when', {}), 'method': 'bearer'}
        for item in _choice_fields(None, iam=True):
            item['visible_when'] = {'method': 'iam'}
            private.append(item)
    for item in private:
        item['depends'] = 'enabled'
    if name == 'azure':
        description = routing_values.get('endpoint') or 'Choose an Azure HTTPS endpoint'
    elif name == 'amazon-bedrock':
        description = routing_values.get('region') or 'Choose an AWS region'
    else:
        description = hosted_models.ENDPOINTS[name]
    return {**_section('hosted:' + name, hosted_models.PROVIDERS[name], [*fields, *private]),
            'description': description}


def routing_values(sections):
    """Read only public fields needed to resolve dependent recipients."""
    result = {}
    if not isinstance(sections, list):
        raise ValueError('Supply the public creation section edits.')
    for row in sections:
        if (not isinstance(row, dict) or set(row) != {'section','values'}
                or not isinstance(row['section'], str) or not isinstance(row['values'], dict)):
            raise ValueError('Each creation setup section requires its public field values.')
        name, values = row['section'], row['values']
        if name.startswith('hosted:'):
            endpoint = values.get('endpoint', '')
            if endpoint:
                model_providers.public_endpoint(endpoint, 'Hosted endpoint')
            result[name] = {key: values[key] for key in ('enabled', 'endpoint', 'region', 'method') if key in values}
        elif name.startswith('model-provider:'):
            result[name] = {'enabled':values['enabled']} if 'enabled' in values else {}
        elif name == 'connector:ssh' and 'repositories' in values:
            try:
                result[name] = {'repositories': repositories.settings(values['repositories'])}
            except (TypeError, ValueError):
                # Incomplete edited rows have no private token recipient yet.
                result[name] = {'repositories': []}
    return result


def _model_config(draft, records):
    selected = _selected(draft)
    return {**draft, 'model_providers': [_record(name, records, settings) for name, settings in selected.items()
                                         if name != 'local']}


def controls(draft, provider_records, *, form_values=None):
    form_values = form_values or {}
    recipient_draft = {**draft, **form_values.get('connector:ssh', {})}
    if not primary_workspace.uses_inference(primary_workspace.agent(draft)):
        return services.controls(draft, draft, recipients=recipient_draft)
    selected = _selected(draft)
    controls = []
    if ports := draft.get('local_model_ports'):
        for port in sandbox.local_model_ports(ports):
            binding = provider_credentials.scope('local', inference.local_route(port))
            fields = _choice_fields(binding)
            fields[0]['label'] = f'API key for port {port}'
            controls.append(_section('local-key:' + str(port), 'Local server · port ' + str(port), fields))
    hosted = draft.get('_hosted_changes', draft.get('hosted_connections', {}))
    controls.append({**_section('hosted-providers', settings_catalog.HOSTED_PROVIDERS_LABEL, []), 'action': 'choose-creation-provider',
                     'children': [_hosted_form(name, hosted.get(name), form_values.get('hosted:' + name, {})) for name in hosted_models.PROVIDERS]})
    plugins = []
    names = dict.fromkeys([*registry.choices('provider'), *(row['name'] for row in provider_records), *selected])
    for name in names:
        if name == 'local':
            continue
        form, row = _plugin_form(name, selected, provider_records)
        manifest = row['manifest']
        if any(spec['type'] == 'secret' for spec in manifest.get('settings', {}).values()):
            binding = provider_credentials.scope(name, manifest.get('inference'))
            for item in _choice_fields(binding):
                item['depends'] = 'enabled'
                form['fields'].append(item)
        plugins.append(form)
    if plugins:
        controls.append({**_section('provider-plugins', settings_catalog.PROVIDER_PLUGINS_LABEL, []),
                         'action': 'choose-creation-provider', 'children': plugins})
    effective = dict(selected)
    effective_hosted = dict(hosted)
    for section, values in form_values.items():
        kind, name = section.split(':', 1)
        if kind == 'model-provider' and name in names and 'enabled' in values:
            if values['enabled']:
                effective.setdefault(name, {})
            else:
                effective.pop(name, None)
        elif kind == 'hosted' and name in hosted_models.PROVIDERS and 'enabled' in values:
            if values['enabled']:
                effective_hosted.setdefault(name, {})
            else:
                effective_hosted.pop(name, None)
    model_config = _model_config({**draft, 'model_providers':effective, '_hosted_changes':effective_hosted}, provider_records)
    return controls + services.controls(draft, model_config, recipients=recipient_draft)


def owns(section):
    return section.startswith(('model-provider:', 'local-key:', 'hosted:')) or services.owns(section)


def public_values(section, values, form):
    """Only actual public fields of this source package can enter durable drafts."""
    if not isinstance(values, dict):
        raise ValueError('Creation provider choices must be an object.')
    fields = {item['key']: item for item in form['fields'] if not item.get('secret')}
    for key, value in values.items():
        if key == 'settings_revision' and 'settings_revision' in form and isinstance(value, str):
            continue
        if key not in fields:
            raise ValueError('Save only displayed public setup choices. Enter credentials in their password fields.')
        kind = fields[key]['type']
        expected_type = {'checkbox': bool, 'rows': list, 'multi': list}.get(kind, str)
        if type(value) is not expected_type:
            raise ValueError('Use the displayed type for each creation setup choice.')
        if kind == 'multi' and any(not isinstance(item, str) for item in value):
            raise ValueError('Choose the displayed items.')
        if kind == 'rows':
            columns = {item['key']: item for item in fields[key]['columns']}
            if any(not isinstance(row, dict) or row.keys() - columns.keys()
                   or any(type(item) not in ({'checkbox': (bool,), 'number': (int, str)}.get(columns[col]['type'], (str,)))
                          for col, item in row.items()) for row in value):
                raise ValueError('Use only the displayed public columns in each setup row.')
            if key == 'repositories':
                for row in value:
                    if url := row.get('url'):
                        model_providers.public_endpoint(url, 'Repository URL')
        if fields[key].get('network_endpoint'):
            model_providers.public_endpoint(value, fields[key]['label'])
        if key == 'endpoint' and value:
            manager_connections.public_values({'endpoint': value})
        if key == 'credential' and value not in ('later', 'enter'):
            identifier(value)
        if key == 'replace' and value:
            identifier(value)
    return dict(values)


def _intent(group, name, choice, binding, routing, submitted, *, required=False, public_only=False):
    if choice == 'later':
        if required and not public_only:
            raise ValueError('This hosted connection needs a credential before creation.')
        return {}
    if choice not in ('enter', 'iam'):
        identifier(choice)
        if not binding:
            raise ValueError('This provider does not support a saved key.')
    saved = ({'ref': choice} if choice not in ('enter', 'iam') else
             {key: submitted[key] for key in ('label', 'replace') if submitted.get(key)})
    if saved and not binding:
        raise ValueError('This authentication method does not use saved keys.')
    if saved.get('replace') and not saved.get('label'):
        raise ValueError('Name the new key before replacing a saved key.')
    return {'group': group, 'target': name, 'method': choice if choice in ('enter', 'iam') else 'saved',
            'routing': routing, 'binding': binding, 'choice': saved,
            'records': {} if public_only else manager_provider_keys.records(binding, saved)}


def apply_sections(draft, sections, provider_records, *, for_cleanup=False):
    if not primary_workspace.uses_inference(primary_workspace.agent(draft)):
        intents = {}
        services.apply_sections(draft, sections, draft, intents, **({'for_cleanup':True} if for_cleanup else {}))
        if intents:
            draft['_setup_credentials'] = intents
        return
    selected = dict(_selected(draft))
    hosted = deepcopy(draft.get('_hosted_changes', draft.get('hosted_connections', {})))
    intents = {}
    ports = set(sandbox.local_model_ports(draft['local_model_ports'])) if draft.get('local_model_ports') else set()
    by_section = {row['section']: row['values'] for row in sections if row['section'].startswith(('hosted:', 'local-key:', 'model-provider:'))}
    names = set(registry.choices('provider')) | {row['name'] for row in provider_records} | set(selected)
    for section, values in by_section.items():
        kind, name = section.split(':', 1)
        if kind == 'hosted':
            if name not in hosted_models.PROVIDERS:
                raise ValueError('Choose a listed hosted model provider.')
            if not values.get('enabled', name in hosted):
                hosted.pop(name, None)
                continue
            routing = manager_connections.connection(name, {'method': 'bearer', **hosted.get(name, {}), **values})
            hosted[name] = {'provider': name, **routing}
            continue
        if kind == 'local-key':
            if name not in {str(port) for port in ports}:
                continue
            route = inference.local_route(int(name))
            intent = _intent('local_model_keys', name, values.get('credential', 'later'),
                             provider_credentials.scope('local', route), route, values, public_only=for_cleanup)
        else:
            if name == 'local' or name not in names:
                raise ValueError('This model provider is unavailable. Choose an installed or included provider.')
            form, row = _plugin_form(name, selected, provider_records)
            plugin_values = {k: v for k, v in values.items() if k.startswith('setting:') or k in ('enabled', 'settings_revision')}
            plugin_values.setdefault('enabled', name in selected)
            config = {'model_providers': [row]}
            changes = provider_controls.prepare(config, section, plugin_values)['changes']
            if not plugin_values['enabled']:
                selected.pop(name, None)
                continue
            settings = changes.get('model_providers', {name: row['settings']})[name]
            if name not in selected:
                # Native creation supplies declared defaults for a newly enabled plugin.
                for key, spec in row['manifest'].get('settings', {}).items():
                    if spec['type'] != 'secret':
                        settings.setdefault(key, spec.get('default', ''))
            model_providers.validate_public_settings(name, row['manifest'], settings)
            selected[name] = settings
            route = row['manifest'].get('inference')
            binding = provider_credentials.scope(name, route)
            if values.get('credential', 'later') != 'later' and not any(
                    item['type'] == 'secret' for item in row['manifest'].get('settings', {}).values()):
                raise ValueError('This model provider does not declare a credential.')
            intent = _intent('provider_credentials' if binding else 'provider_keys', name,
                             values.get('credential', 'later'), binding, route or {}, values, public_only=for_cleanup)
        if intent:
            intents[section] = intent
    for name, row in hosted.items():
        section = 'hosted:' + name
        values = by_section.get(section, {})
        routing = manager_connections.connection(name, row)
        binding = hosted_models.credential_scope({'provider': name, **routing})
        method = 'iam' if routing.get('method') == 'iam' else values.get('credential', 'enter')
        intents[section] = _intent('hosted', name, method, binding, routing, values, required=True, public_only=for_cleanup)
    draft['model_providers'] = selected
    if hosted:
        draft['_hosted_changes'] = {name: {'provider': name, **manager_connections.connection(name, row)}
                                    for name, row in hosted.items()}
    else:
        draft.pop('_hosted_changes', None)
    draft.pop('hosted_connections', None)
    services.apply_sections(draft, sections, _model_config(draft, provider_records), intents,
                            **({'for_cleanup':True} if for_cleanup else {}))
    if intents:
        draft['_setup_credentials'] = intents


@dataclass
class PrivateSetup:
    draft: dict
    proof: dict
    connector_tokens: dict


def bind_private(draft, supplied):
    """Validate exact reviewed recipients, then hydrate only the supervised child payload."""
    if not isinstance(supplied, dict) or any(not isinstance(value, dict) for value in supplied.values()):
        raise ValueError('Enter creation credentials only in the displayed private fields.')
    received = {(group, target): value for group, rows in supplied.items() for target, value in rows.items()}
    if any(not rows for rows in supplied.values()):
        raise ValueError('Omit unused credential groups.')
    native, reference_keys, connector_tokens, files = {}, {}, {}, {}
    hydrated = deepcopy(draft)
    intents = hydrated.pop('_setup_credentials', {})
    for intent in intents.values():
        group, target = intent['group'], intent['target']
        method = intent['method']
        raw = received.pop((group, target), None)
        if method == 'password':
            value = editor_controls.private({'password': raw})
            if not value:
                raise ValueError('Enter the new editor password before reviewing.')
            editor_settings.validate_password(value['password'])
            native['editor'] = value
            continue
        if method == 'file':
            if not isinstance(raw, str) or not raw:
                raise ValueError('Choose the private setup file again for this review.')
            path = host_platform.resolve_path(raw, strict=True)
            if not path.is_file():
                raise ValueError('Choose a regular file for private setup.')
            hydrated['editor'][target] = str(path)
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            files[target] = {'path': str(path), 'sha256': digest}
            continue
        if method == 'token':
            if group == 'connector_tokens':
                from .connectors.runtime import _validate_token
                if not isinstance(raw, str) or not raw:
                    raise ValueError('Enter the service token for the selected connector.')
                _validate_token(raw)
                connector_tokens[target] = raw
            else:
                from . import manager_service_keys
                action = 'repository-set' if group == 'repository_tokens' else 'slack-set'
                manager_service_keys._credentials({'action': action, 'target': target}, {'token': raw})
                native.setdefault(group, {})[target] = raw
            continue
        choice, binding = intent['choice'], intent['binding']
        if manager_provider_keys.records(binding, choice) != intent['records']:
            raise ValueError('This saved key changed. Review the current selection.')
        for ref in intent['records']:
            reference_keys[ref] = provider_credentials.read(ref, binding)
        if method == 'saved':
            if raw is not None:
                raise ValueError('A saved-key selection cannot also accept a new credential.')
            value = {'credential': choice} if group == 'hosted' else choice
        elif method == 'iam':
            if not isinstance(raw, dict) or set(raw) - {'access_key','secret_key','session_token'}:
                raise ValueError('Enter the displayed IAM credentials again for this connection.')
            private = manager_connections.credentials(raw)
            if not private['access_key'] or not private['secret_key']:
                raise ValueError('Enter both IAM credential fields for this connection.')
            value = {key: text for key, text in private.items() if text}
        else:
            if not isinstance(raw, str) or not raw:
                raise ValueError('Enter the credential again for the reviewed provider.')
            if group == 'provider_keys':
                if any(c in raw for c in '\r\n\0'):
                    raise ValueError('Enter a single-line provider credential.')
                value = raw.strip()
                if not value:
                    raise ValueError('Enter the provider credential before reviewing.')
            else:
                key = provider_credentials.validate_key(raw)
                if group == 'hosted':
                    value = {'credential': {**choice, 'key': key}} if binding else {'key': key}
                else:
                    value = {**choice, 'key': key}
        native.setdefault(group, {})[target] = value
    if received:
        raise ValueError('A credential targets a connection outside the reviewed creation choices.')
    if native:
        cli_lifecycle.attach_secrets(hydrated, cli_lifecycle.secrets(SimpleNamespace(), native))
    if hydrated.get('editor'):
        hydrated['editor'] = editor_settings.validate(hydrated['editor'])
        editor_settings.tls_context(hydrated['editor'])
    proof = ({'native': native, 'saved': reference_keys, 'connector_tokens': connector_tokens, 'files': files}
             if native or connector_tokens or files else {})
    return PrivateSetup(hydrated, proof, connector_tokens)

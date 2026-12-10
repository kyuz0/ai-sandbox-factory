"""Public browser descriptors for the connectors available to one sandbox."""
import hashlib
import json

from . import connectors


def settings_revision(*values):
    """Bind a browser draft to the connector configuration it displayed."""
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def check_revision(title, expected, current):
    if expected != current:
        raise ValueError(f'The settings or requests for {title} changed. Discard edits and review the current settings before applying.')


def _external(plugin, config):
    enabled = plugin.id in config.get('connector_ids', [])
    routes = dict(plugin.routes)
    selected = []
    status = 'Off'
    if enabled and routes:
        selected = list(dict(connectors.permitted_routes(plugin, config)))
        status = f'{len(selected)} of {len(routes)} requests' if len(routes) > 1 else 'On'
    elif enabled:
        status = 'Configuration unreadable'
    elif len(routes) == 1:
        selected = list(routes)
    choices = [(f'{name} · GET {url}', name) for name, url in plugin.routes]
    fields = [{'key':'enabled', 'label':'Enable ' + plugin.title, 'type':'checkbox', 'value':enabled,
               'choices':[], 'help':'', 'depends':''}]
    if routes:
        fields.append({'key':'operations', 'label':'Allowed requests', 'type':'multi', 'value':selected,
                       'choices':choices, 'help':'Select the requests this sandbox can make.', 'depends':'enabled'})
    # Bind the exact displayed manifest and this connector's grants. Other
    # connectors may change independently while this form is open.
    displayed = [plugin.id, plugin.title, plugin.description, plugin.documentation, plugin.routes,
                 plugin.reviewed_instructions, enabled, selected]
    detail = {'fields':fields, 'status':status, 'settings_revision':settings_revision(*displayed),
              'instructions':plugin.reviewed_instructions}
    if not plugin.routes:
        return detail
    detail['setup_command'] = connectors.login_command(plugin.id, config['name'] if enabled else None)
    return detail


def describe(config, state):
    plugins, errors = connectors.catalog_with_errors(config, state)
    children = []
    for plugin in plugins:
        if not plugin.available:
            continue
        if plugin.external:
            descriptor = _external(plugin, config)
        else:
            adapter = connectors.ADAPTERS[plugin.id]
            try:
                descriptor = {'status':adapter.status(config), **adapter.browser_describe(config, state)}
            except (ValueError, OSError) as error:
                detail = f'Cannot load {plugin.title} settings: {error}. Correct the reported configuration and reopen Connectors.'
                descriptor = {'status':'Unavailable', 'fields':[], 'description':detail,
                              'settings_revision':settings_revision(plugin.id, detail)}
        children.append({'id':'connector:' + plugin.id, 'label':plugin.title, 'description':plugin.description,
                         'documentation':plugin.documentation, **descriptor})
    enabled = [child['label'] for child in children if child['status'] not in ('Off', 'Unavailable')]
    status = 'Off' if not enabled else enabled[0]
    if len(enabled) > 1:
        status += f' · +{len(enabled) - 1} more'
    return {'id':'connectors', 'label':'Connectors', 'status':status, 'fields':[], 'children':children,
            'errors':list(errors)}


def prepare(config, state, identifier, values):
    plugins, errors = connectors.catalog_with_errors(config, state)
    plugin = next((item for item in plugins if item.available and 'connector:' + item.id == identifier), None)
    if plugin is None:
        detail = ' '.join(errors)
        raise ValueError(f'Connector {identifier!r} is unavailable. Open Connectors to review the installed services.'
                         + (' ' + detail if detail else ''))
    if not isinstance(values, dict):
        raise ValueError(f'Send the selected settings for {plugin.title} as a JSON object. Reopen Connectors.')
    values = dict(values)
    revision = values.pop('settings_revision', None)
    if not plugin.external:
        adapter = connectors.ADAPTERS[plugin.id]
        descriptor = adapter.browser_describe(config, state)
        check_revision(plugin.title, revision, descriptor['settings_revision'])
        return adapter.browser_prepare(config, state, values, expected_revision=revision)

    return prepare_external(config, plugin, values, expected_revision=revision)


def prepare_external(config, plugin, values, *, expected_revision, new_connection=False, token_pending=False, require_token=True):
    """Compile a reviewed service grant for saved settings or a new sandbox."""
    if not plugin.external or not isinstance(values, dict):
        raise ValueError('Choose the displayed settings for an external service.')
    if type(new_connection) is not bool or type(token_pending) is not bool or type(require_token) is not bool:
        raise ValueError('Service setup requires an explicit connection and token decision.')

    descriptor = _external(plugin, config)
    fields = {field['key']:field for field in descriptor['fields']}
    if extra := values.keys() - fields.keys():
        raise ValueError(f'{plugin.title} accepts only its displayed settings. Remove {", ".join(sorted(extra))}.')
    check_revision(plugin.title, expected_revision, descriptor['settings_revision'])
    enabled = values.get('enabled', fields['enabled']['value'])
    if type(enabled) is not bool:
        raise ValueError(f'Enable {plugin.title} must be on or off.')
    old = config.get('connector_ids', [])
    prior = config.get('connector_operations', {})
    active = plugin.id in old
    original = fields.get('operations', {}).get('value', [])
    selected = values.get('operations', original)
    if 'operations' in values and (not isinstance(selected, list) or any(not isinstance(name, str) for name in selected)):
        raise ValueError(f'Allowed requests for {plugin.title} must be a list of operation names.')
    if enabled:
        if not plugin.routes:
            raise ValueError(f'The saved manifest for {plugin.title} is unreadable. Restore the saved manifest or disconnect this connector.')
        selected = list(dict(connectors.permitted_routes(plugin, {'connector_operations':{plugin.id:selected}})))
        if require_token and (not active or new_connection) and not token_pending and not connectors.has_token(plugin):
            raise ValueError(f'Run ai-sandbox-factory connector-login {plugin.id} on this computer to save a service token for {plugin.title}, then review again.')
    plan = {'operation':'update', 'title':plugin.title, 'summary':[], 'changes':{}}
    if active == enabled and (not enabled or selected == original) and not (enabled and new_connection):
        return plan
    chosen = list(old)
    grants = dict(prior)
    if enabled:
        if not active:
            chosen.append(plugin.id)
        grants[plugin.id] = selected
    else:
        chosen.remove(plugin.id)
        grants.pop(plugin.id, None)
    changes = {'connector_ids':chosen, 'connector_operations':grants,
               'expected_connector_ids':old, 'expected_connector_operations':prior}
    if enabled and not active:
        changes.update(expected_connector_routes={plugin.id:dict(plugin.routes)},
                       expected_connector_instructions={plugin.id:plugin.reviewed_instructions})
    if active != enabled:
        plan['summary'].append({'label':fields['enabled']['label'], 'type':'checkbox', 'before':active, 'after':enabled, 'choices':[]})
    if plugin.routes:
        plan['summary'].append({'label':'Allowed requests', 'type':'multi', 'before':original if active else [],
                                'after':selected if enabled else [], 'choices':fields['operations']['choices']})
    if enabled:
        by_operation = dict(plugin.operation_instructions)
        instructions = [plugin.agent_instructions, *(by_operation.get(name) for name in selected)]
        plan['instructions'] = [text for text in instructions if text]
    plan['changes'] = changes
    plan['completion'] = plugin.title + (' access saved.' if enabled else ' disconnected.')
    return plan

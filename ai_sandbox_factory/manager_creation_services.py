"""Service choices compiled for a new sandbox before its private state exists."""
from . import (advisor_credentials, browser_features, connector_controls, connectors, document_search_controls, editor_controls, editor_settings,
               host_platform, primary_workspace, repositories, sandbox_advisors, sandbox_ssh,
               settings_controls, voice_input, voice_output)
from .sandbox_options import options


def catalogue(draft):
    manifests = draft.get('_frozen_inputs', {}).get('connector_manifests', {})
    manifests = {**draft.get('_creation_connector_manifests', {}), **manifests}
    plugins, errors = connectors.catalog_with_errors()
    result = {item.id: item for item in plugins if item.available}
    result.update({name: connectors._parse(value, name) for name, value in manifests.items()})
    return result, errors


def _form(section, category, label, fields):
    return {'id': section, 'category': category, 'label': label, 'fields': fields}


def _private(field_name, label, depends):
    return browser_features.field(field_name, label, 'password', '', secret=True, depends=depends)


def controls(draft, model_config, *, recipients=None):
    field = browser_features.field
    result = []
    if primary_workspace.agent(draft) not in ('hermes', 'opencode') and draft.get('editor', {}).get('mode', 'browser') == 'browser':
        editor = draft.get('editor', {})
        result.append(_form('editor-connection', 'editor-settings', 'Browser connection', [
            field('address', 'Listen address', value=editor.get('address', ''),
                  help='Leave empty for access from this computer. A custom address requires a password.'),
            field('port', 'Editor port', value=str(editor.get('port') or ''), help='Leave empty for an automatic port.'),
            field('set_password', 'Require a password', 'checkbox', False),
            _private('password', 'New editor password', 'set_password'),
            field('tls', 'Use an HTTPS certificate and key', 'checkbox', False),
            _private('certificate', 'Certificate file on this computer', 'tls'),
            _private('private_key', 'Private key file on this computer', 'tls')]))
    if primary_workspace.agent(draft) == 'hermes' and draft.get('engine') == 'podman':
        result.append(_form('hermes-mobile', 'editor-settings', 'Hermes Mobile',
                            editor_controls.mobile_fields(draft.get('editor', {}))))
    plugins, errors = catalogue(draft)
    children = []
    for name, plugin in plugins.items():
        if not plugin.external:
            adapter = connectors.ADAPTERS[name]
            data = {'status': adapter.status(draft), **adapter.browser_describe(draft, None)}
        else:
            data = connector_controls._external(plugin, draft)
            data.pop('setup_command', None)
            data['fields'] += [
                field('write_token', 'Save a service token on this computer', 'checkbox', False, depends='enabled'),
                _private('token', 'Service token', 'write_token')]
        children.append({'id': 'connector:' + name, 'label': plugin.title, 'category': 'connectors', **data,
                         'description': data.get('description') or plugin.description})
    ssh_controls = []
    for identifier, row in repositories.public_connections(recipients or draft).items():
        ssh_controls.append(_form('repository-key:' + identifier, 'connectors', repositories.label(row), [
            field('set_token', 'Set a repository token', 'checkbox', False),
            _private('token', 'Repository token', 'set_token')]))
    ssh_controls.append(_form('ssh-setup', 'connectors', 'SSH key setup', [
        field('method', 'After creation', 'select', 'later', choices=[
            ('Set up later', 'later'), ('Generate a new key', 'generate'), ('Import and unlock a key', 'import')]),
        field('duration', 'Unlock duration', value=sandbox_ssh.DEFAULT_UNLOCK_DURATION, visible_when={'method': 'import'},
              help='Choose the key when you open the interactive import after creation.')]))
    if ssh := next((child for child in children if child['id'] == 'connector:ssh'), None):
        ssh['children'] = ssh_controls
    result.append({**_form('connectors', 'connectors', 'Connectors', []), 'children': children, 'errors': list(errors)})
    if primary_workspace.agent(draft) == 'hermes':
        model_specs = settings_controls.groups(draft)['models'][1]
        result.append(_form('voice-input', 'models', 'Voice input',
                            [spec.describe(draft, None) for spec in model_specs if spec.key in voice_input.DEFAULTS]))
        result.append(_form('voice-output', 'models', 'Voice output',
                            [spec.describe(draft, None) for spec in model_specs if spec.key in voice_output.DEFAULTS]))
    if primary_workspace.agent(draft) != 'pi':
        return result
    selected = options(draft.get('options'))
    advisor_fields = []
    copy_ids = draft.get('_advisor_imports', [])
    for name, label in advisor_credentials.LABELS.items():
        advisor_fields.append(field(name, label, 'checkbox', name in draft.get('advisors', {}).get('providers', [])))
        if not (host_platform.is_mac() and name == 'agy'):
            advisor_fields.append(field('copy_' + name, 'Copy ' + label + ' sign-in from this computer',
                                        'checkbox', name in copy_ids, depends=name))
    result.append(_form('advisors', 'advisors', 'Advisor agents', advisor_fields))
    slack_fields = [field('slack', 'Enable Slack tools', 'checkbox', selected['communications']['slack'])]
    for target, label in (('botToken', 'Bot token'), ('userToken', 'User token')):
        slack_fields += [field('set_' + target, 'Set ' + label.lower(), 'checkbox', False, depends='slack'),
                         _private(target, label, 'set_' + target)]
    result.append(_form('communications', 'communications', 'Slack access', slack_fields))
    model_specs = settings_controls.groups(draft)['models'][1]
    result.append(_form('voice-input', 'models', 'Voice input',
                        [spec.describe(draft, None) for spec in model_specs if spec.key in voice_input.DEFAULTS]))
    doc = document_search_controls.describe(model_config)
    result.append({'category': 'document-search', **doc})
    return result


def owns(section):
    return section in ('communications', 'advisors', 'voice-input', 'voice-output', 'document-search', 'editor-connection', 'hermes-mobile', 'ssh-setup') or section.startswith(('connector:', 'repository-key:'))


def _token(intents, group, target, routing):
    intents[group + ':' + target] = {'group': group, 'target': target, 'routing': routing, 'method': 'token'}


def apply_sections(draft, rows, model_config, intents, *, for_cleanup=False):
    plugins, _ = catalogue(draft)
    settings = options(draft.get('options'))
    selected = list(draft.get('connector_ids', []))
    grants = dict(draft.get('connector_operations', {}))
    by_section = {row['section']: row['values'] for row in rows if owns(row['section'])}
    for section, supplied in by_section.items():
        if not section.startswith('connector:'):
            continue
        name = section.removeprefix('connector:')
        if name not in plugins:
            raise ValueError('A selected connector is no longer available. Review its current declaration.')
        plugin = plugins[name]
        values = dict(supplied)
        expected = values.pop('settings_revision', None)
        if not plugin.external:
            change = connectors.ADAPTERS[name].browser_prepare(draft, None, values, expected_revision=expected)['changes']
            for key in ('ssh', 'repositories', 'aws_access'):
                if key in change:
                    draft[key] = change[key]
            if 'options' in change:
                settings['git_identity'] = change['options']['git_identity']
            continue
        write_token = values.pop('write_token', False)
        public_only = {'require_token':False} if for_cleanup else {}
        prepared = connector_controls.prepare_external(
            {**draft, 'connector_ids': selected, 'connector_operations': grants}, plugin, values,
            expected_revision=expected, new_connection=True, token_pending=write_token, **public_only)
        selected = prepared['changes'].get('connector_ids', selected)
        grants = prepared['changes'].get('connector_operations', grants)
        if name in selected and write_token:
            granted = grants.get(name, [])
            _token(intents, 'connector_tokens', name, {'routes': dict(plugin.routes), 'operations': granted})
    if selected or draft.get('connector_ids'):
        draft.update(connector_ids=selected, connector_operations=grants,
                     _connector_routes={key: dict(plugins[key].routes) for key in selected},
                     _connector_instructions={key: plugins[key].reviewed_instructions for key in selected})
    for identifier, row in repositories.public_connections(draft).items():
        if by_section.get('repository-key:' + identifier, {}).get('set_token'):
            _token(intents, 'repository_tokens', identifier, row)
    if 'hermes-mobile' in by_section:
        mobile = by_section['hermes-mobile']
        if mobile.keys() - editor_controls.MOBILE or primary_workspace.agent(draft) != 'hermes':
            raise ValueError('Review the Hermes Mobile settings.')
        if not mobile.get('hermes_mobile'):
            mobile = {'hermes_mobile': mobile.get('hermes_mobile', False)}
        draft['editor'] = editor_settings.validate({**draft['editor'], **mobile})
        editor_settings.check_mobile(draft, draft['editor'])
    if draft.get('editor', {}).get('mode', 'browser') == 'browser' and 'editor-connection' in by_section:
        values = by_section['editor-connection']
        try:
            port = int(values.get('port') or 0)
        except ValueError:
            raise ValueError('Enter an editor port from 1 to 65535, or leave it empty.') from None
        draft['editor'].update(address=values.get('address', ''), port=port)
        if values.get('set_password'):
            intents['editor:password'] = {'group': 'editor', 'target': 'password', 'method': 'password'}
        if values.get('tls'):
            for target in ('certificate', 'private_key'):
                intents['editor_tls:' + target] = {'group': 'editor_tls', 'target': target, 'method': 'file'}
    ssh = by_section.get('ssh-setup', {})
    if ssh.get('method', 'later') != 'later':
        if not draft.get('ssh', {}).get('hosts'):
            raise ValueError('Add an SSH destination before selecting SSH key setup.')
        method = ssh['method']
        if method not in ('generate', 'import'):
            raise ValueError('Choose an available SSH key setup action.')
        draft['_ssh_key'] = method
        if method == 'import':
            duration = ssh.get('duration', sandbox_ssh.DEFAULT_UNLOCK_DURATION)
            sandbox_ssh.unlock_seconds(duration)
            draft['_ssh_key_duration'] = duration
    if primary_workspace.agent(draft) == 'pi':
        if 'advisors' in by_section:
            values = by_section['advisors']
            current = draft.get('advisors', {})
            agents = [name for name in advisor_credentials.LABELS if values.get(name, name in current.get('providers', []))]
            imports = [name for name in agents if values.get('copy_' + name, name in draft.get('_advisor_imports', []))]
            if host_platform.is_mac() and 'agy' in imports:
                raise ValueError('Use Antigravity advisor sign-in after creation on macOS.')
            draft.update(advisors=sandbox_advisors.validate({**current, 'providers': agents}), _advisor_imports=imports)
        if 'communications' in by_section:
            values = by_section['communications']
            settings['communications'] = {**settings['communications'], 'slack': values.get('slack', settings['communications']['slack'])}
            if settings['communications']['slack']:
                for target in ('botToken', 'userToken'):
                    if values.get('set_' + target):
                        _token(intents, 'communication_keys', target, {'slack': True})
        if 'document-search' in by_section:
            prepared = document_search_controls.prepare({**model_config, 'options': settings}, by_section['document-search'])
            settings.update(prepared['changes'].get('options', {}))
    if primary_workspace.uses_inference(primary_workspace.agent(draft)) and 'voice-input' in by_section:
        settings.update(voice_input.settings({**settings, **by_section['voice-input']}))
    if primary_workspace.agent(draft) == 'hermes' and 'voice-output' in by_section:
        settings.update(voice_output.settings({**settings, **by_section['voice-output']}))
        if not for_cleanup:
            voice_output.runtime({**draft, 'options': settings})
    draft['options'] = options(settings)


def review_rows(draft):
    """List actual native destinations and explicit credential effects without private input."""
    rows = []
    if draft.get('_new_workspace'):
        rows.append(('folders', 'Create workspace folder', draft['workspace']))
    editor = draft.get('editor', {})
    if editor.get('address') or editor.get('port'):
        rows.extend([('editor-settings', 'Listen address', editor.get('address') or 'This computer'),
                     ('editor-settings', 'Editor port', str(editor.get('port') or 'Automatic'))])
    if draft.get('open_editor'):
        rows.append(('editor-settings', 'After creation', 'Offer to open the saved client'))
    for name, value in draft.get('_hosted_changes', {}).items():
        from . import hosted_models
        routing = hosted_models.connection({**value, 'provider': name})
        rows.append(('models', hosted_models.PROVIDERS[name], ' · '.join(routing.values()) or hosted_models.ENDPOINTS[name]))
    for row in draft.get('_setup_credentials', {}).values():
        group, target = row['group'], row['target']
        if group in ('provider_keys', 'provider_credentials', 'local_model_keys', 'hosted'):
            choice = row['choice']
            scope = (row.get('binding') or {}).get('endpoint') or target
            text = 'Set the entered credential'
            if ref := choice.get('ref'):
                text = 'Use saved key ' + row['records'][ref]['label']
            elif row['method'] == 'iam':
                text = 'Set the entered AWS IAM credentials'
            if label := choice.get('label'):
                text += '. Save workstation key ' + label
                if replace := choice.get('replace'):
                    text += ' and replace ' + row['records'][replace]['label']
            rows.append(('models', target + ' credential', text + ' for ' + scope))
        elif group == 'repository_tokens':
            rows.append(('connectors', 'Private repository token', 'Save token for ' + row['routing']['url']))
        elif group == 'communication_keys':
            rows.append(('communications', 'Private Slack credential', 'Set ' + ('bot token' if target == 'botToken' else 'user token')))
        elif group == 'editor':
            rows.append(('editor-settings', 'Editor password', 'Set the entered password'))
        elif group == 'editor_tls' and target == 'certificate':
            rows.append(('editor-settings', 'HTTPS', 'Use the selected certificate and private key on this computer'))
    if draft.get('_advisor_imports'):
        rows.append(('advisors', 'Copy host sign-ins into private advisor services', ', '.join(
            advisor_credentials.LABELS[name] for name in draft['_advisor_imports'])))
    if draft.get('_ssh_key') in ('generate', 'import'):
        rows.append(('connectors', 'After creation', 'Offer SSH key generation' if draft['_ssh_key'] == 'generate'
                     else 'Offer interactive SSH key import and unlock for ' + draft['_ssh_key_duration']))
    return rows

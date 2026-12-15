"""Nonsecret provider-plugin forms shared by the terminal and browser."""
import hashlib
import json

from . import model_providers, primary_workspace, registry, settings_catalog


def descriptor(config, name):
    path, info, digest = model_providers.source(config, name)
    previous = next((row for row in model_providers.selections(config) if row['name'] == name), {})
    package = model_providers.package_revision(path, digest, portable=previous.get('portable_files', False))
    settings = model_providers.selected_settings(config)
    enabled = name in settings
    title = info.get('description') or name
    fields = [{'key': 'enabled', 'label': 'Enable ' + title, 'type': 'checkbox', 'value': enabled}]
    for key, spec in info.get('settings', {}).items():
        if spec['type'] == 'secret':
            continue
        value = settings.get(name, {}).get(key, spec.get('default', ''))
        withheld = False
        if spec.get('network'):
            try:
                model_providers.public_endpoint(value, spec.get('label', key))
            except ValueError:
                value, withheld = '', True
        fields.append({'key': 'setting:' + key, 'label': spec.get('label', key), 'type': 'text',
                       'value': value, 'value_withheld': withheld,
                       'depends': 'enabled', 'help': spec.get('help', ''), 'network_endpoint': bool(spec.get('network'))})
    revision = hashlib.sha256(json.dumps([name, info, package, enabled, settings.get(name)], sort_keys=True).encode()).hexdigest()
    public_settings = {**settings.get(name, {}), **{field['key'].removeprefix('setting:'): field['value'] for field in fields if field.get('network_endpoint')}}
    rules = model_providers.required_rules([{'manifest': info, 'settings': public_settings}])
    for field in fields:
        if field.get('value_withheld'):
            field['help'] = 'The saved endpoint contains URL credentials, a query string or a fragment, so it is hidden. Replace it with a public endpoint or disable this plugin. The stored setting is kept until you apply that change.'
    return {'id': 'model-provider:' + name, 'label': title, 'fields': fields,
            'status': 'On' if enabled else 'Off', 'settings_revision': revision, 'package_revision': package,
            'description': ('Required destinations: ' + ', '.join(rules) + '.' if rules else ''),
            'help': 'Changing a provider plugin rebuilds the sandbox from its saved package. Project files, private home and saved chats are kept. '
                    'Configure credentials separately in Model Providers after applying the plugin.'}


def describe(config):
    names = dict.fromkeys([*registry.choices('provider'), *model_providers.selected_settings(config)])
    return {'id': 'provider-plugins', 'label': settings_catalog.PROVIDER_PLUGINS_LABEL, 'fields': [],
            'description': 'Enable installed plugins here. Install or update packages in Library. Applied sandboxes keep their saved package versions until their sources are updated.',
            'children': [descriptor(config, name) for name in names if name != 'local']}


def prepare(config, section, values):
    if not primary_workspace.uses_inference(primary_workspace.agent(config)):
        raise ValueError('Provider plugins apply only to Pi sandboxes. Use this coding agent’s own model settings.')
    name = section.removeprefix('model-provider:')
    names = set(registry.choices('provider')) | model_providers.selected_settings(config).keys()
    if name == 'local' or name not in names:
        raise ValueError(f'Provider plugin {name!r} is unavailable. Install it in Library or reopen the saved sandbox settings.')
    form = descriptor(config, name)
    fields = {field['key']: field for field in form['fields']}
    if not isinstance(values, dict) or values.keys() - (fields.keys() | {'settings_revision'}):
        raise ValueError(f'{form["label"]} accepts only its displayed nonsecret settings. Use the separate credential controls for keys.')
    if values.get('settings_revision') != form['settings_revision']:
        raise ValueError(f'The package or settings for {form["label"]} changed. Reopen its current settings and review again; your draft is kept.')
    enabled = values.get('enabled', fields['enabled']['value'])
    if type(enabled) is not bool:
        raise ValueError(f'Enable {form["label"]} must be on or off.')
    before = model_providers.selected_settings(config)
    settings = dict(before.get(name, {}))
    for key, field in fields.items():
        if key == 'enabled':
            continue
        value = values.get(key, field['value'])
        if not isinstance(value, str):
            raise ValueError(f'{form["label"]}: {field["label"]} must be text.')
        if field.get('network_endpoint'):
            model_providers.public_endpoint(value, field['label'])
            if enabled and field.get('value_withheld') and not value:
                raise ValueError(f'{field["label"]} is hidden because its saved URL may contain credentials. Replace it with a public endpoint or disable this plugin before reviewing.')
        setting = key.removeprefix('setting:')
        if name not in before or setting in settings or value != field['value']:
            settings[setting] = value
    after = dict(before)
    if enabled:
        after[name] = settings
    else:
        after.pop(name, None)
    summary = []
    if enabled != fields['enabled']['value']:
        summary.append({'label': fields['enabled']['label'], 'before': fields['enabled']['value'], 'after': enabled, 'type': 'checkbox'})
    if enabled:
        summary.extend({'label': field['label'], 'before': 'Saved endpoint (hidden)' if field.get('value_withheld') else field['value'], 'after': settings[key.removeprefix('setting:')], 'type': 'text'}
                       for key, field in fields.items() if key != 'enabled' and key.removeprefix('setting:') in settings and field['value'] != settings[key.removeprefix('setting:')])
    changes = {'model_providers': after} if after != before else {}
    if changes and enabled:
        changes['expected_model_providers'] = {name: form['package_revision']}
    return {'operation': 'update', 'title': form['label'], 'summary': summary, 'changes': changes}

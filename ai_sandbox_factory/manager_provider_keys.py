"""Reviewed local/plugin key operations through the existing credential owners."""
from . import inference, manager_jobs, provider_credentials

ACTIONS = {'assign': 'Assign provider key', 'disconnect': 'Disconnect provider key',
           'remember': 'Save workstation key', 'forget': 'Forget workstation key'}
FIELDS = frozenset(('provider', 'ref', 'label', 'replace', 'refresh'))


def public_record(row):
    scope = {field: row['scope'].get(field, '') for field in ('provider', 'endpoint', 'auth')}
    if any(not isinstance(value, str) for value in scope.values()):
        raise ValueError('A saved workstation key has malformed provider, endpoint or authentication metadata. Repair its index before using that entry; no credential was changed.')
    return {'label': row['label'], 'scope': scope}


def values(value):
    if not isinstance(value, dict) or set(value) - FIELDS or any(not isinstance(item, str) for item in value.values()):
        raise ValueError('Provider-key drafts contain only the selected provider, saved-key reference, name, replacement and refresh choice. Enter API keys in the separate password field.')
    from .manager_store import identifier
    for field in ('ref', 'replace'):
        if value.get(field):
            identifier(value[field])
    if value.get('refresh', 'yes') not in ('yes', 'no'):
        raise ValueError('Choose whether to refresh the newly connected provider’s catalogue.')
    return dict(value)


def providers(config):
    from . import hosted_models
    plugins = {row['name'] for row in config.get('model_providers', ())}
    result = {}
    for name, route in inference.routes(config).items():
        # The key-only flow must not bypass hosted connection dependency checks.
        if name in hosted_models.PROVIDERS or name in config.get('hosted_connections', {}):
            continue
        if not route.get('local') and name not in plugins:
            continue
        binding = provider_credentials.scope('local' if route.get('local') else name, route)
        if binding:
            result[name] = {'binding': binding, 'route_digest': manager_jobs.digest(route),
                            'label': name, 'local': bool(route.get('local'))}
    return result


def records(binding, choice):
    refs = [choice[field] for field in ('ref', 'replace') if choice.get(field)]
    if not refs:
        return {}
    rows = provider_credentials.entries(binding)
    if any(ref not in rows for ref in refs):
        raise ValueError('A selected saved key is unavailable for this provider and exact endpoint. Choose its current key before reviewing; no credential was changed.')
    return {ref: public_record(rows[ref]) for ref in refs}


def metadata(config):
    try:
        saved = {ref: public_record(row) for ref, row in provider_credentials.entries().items()}
        error = ''
    except (ValueError, OSError) as failure:
        from .manager_lifecycle import diagnostic
        saved, error = {}, diagnostic(str(failure))
    return {'providers': [{'id': name, 'label': row['label'], 'endpoint': row['binding']['endpoint']}
                          for name, row in providers(config).items()],
            'connections': [], 'workstation_error': error,
            'workstation_keys': [{'ref': ref, 'label': row['label'],
                'provider': row['scope']['provider'], 'endpoint': row['scope']['endpoint'], 'auth': row['scope']['auth']}
                for ref, row in saved.items()]}


def choice(config, provider):
    row = providers(config).get(provider)
    if row is None:
        raise ValueError(f'Provider {provider!r} is not a configured local server or API-key plugin in this sandbox. Select a current provider; hosted connections use their own controls.')
    return row


def operation(application, name, config, form, action, private):
    from .manager_connections import assignment
    if action not in ('assign', 'disconnect', 'remember'):
        raise ValueError('Choose Assign, Disconnect or Save workstation key for the selected local/plugin provider.')
    target = choice(config, form.get('provider'))
    if any(private[field] for field in private if field != 'key'):
        raise ValueError('A local/plugin provider uses the API key field. AWS credentials belong to the hosted connection form.')
    selected = {'ref': form['ref']} if form.get('ref') else {field: form[field] for field in ('label', 'replace') if form.get(field)}
    if selected.get('label'):
        selected['label'] = selected['label'].strip()
        if not selected['label']:
            selected.pop('label')
    if action != 'disconnect' and selected.get('replace') and not selected.get('label'):
        raise ValueError('Replacing a saved key requires a nonblank name and a newly entered API key. Enter its name before reviewing; the existing key and assignment are kept.')
    if action == 'disconnect':
        from .sandbox_options import check_reviewer_provider
        check_reviewer_provider(config, form.get('provider'))
        if any(private.values()):
            raise ValueError('Disconnect does not accept newly entered credentials. Your password entry is kept separately from this review.')
        selected = {}
    elif action == 'remember':
        if form.get('ref') or not form.get('label', '').strip():
            raise ValueError('Saving a workstation key requires Enter a key and a name. Choose a new name or an explicit replacement; your form is kept.')
        provider_credentials.validate_choice(target['binding'], key=private['key'], **selected)
    else:
        provider_credentials.validate_choice(target['binding'], **({'ref': selected['ref']} if selected.get('ref') else {'key': private['key'], **selected}))
    observed = assignment(application, name, form.get('provider')) if action != 'remember' else None
    if action == 'disconnect' and not observed['configured']:
        raise ValueError('This provider has no assigned key to disconnect. Refresh its current status; nothing was removed.')
    return {'managed': True, 'action': action, 'provider': form['provider'], 'label': target['label'],
            'routing': {'endpoint': target['binding']['endpoint']}, 'previous': {'endpoint': target['binding']['endpoint']},
            'binding': target['binding'], 'route_digest': target['route_digest'], 'assignment': observed,
            'choice': selected, 'key_records': records(target['binding'], selected),
            'refresh': form.get('refresh', 'yes') == 'yes', 'title': ACTIONS[action],
            'completion': {'assign': 'Provider key assigned.', 'disconnect': 'Provider key disconnected. Its workstation copy, if any, was kept.',
                           'remember': 'Workstation key saved. Existing sandbox assignments were kept.'}[action]}


def forget_plan(ref):
    from .manager_store import identifier
    row = provider_credentials.entries().get(identifier(ref))
    if row is None:
        raise ValueError('This saved workstation key no longer exists. Refresh the saved keys; nothing was removed.')
    row = public_record(row)
    return {'managed': True, 'action': 'forget', 'provider': row['scope'].get('provider', ''), 'label': row['label'],
            'routing': {'endpoint': row['scope']['endpoint'], 'auth': row['scope']['auth']}, 'previous': {'endpoint': row['scope']['endpoint']},
            'choice': {'ref': ref}, 'key_records': {ref: row}, 'assignment': None,
            'title': ACTIONS['forget'], 'completion': 'Saved workstation key forgotten. Sandbox copies and assigned credentials were kept.'}


def check(application, saved):
    from .manager_connections import assignment
    plan = saved['plan']
    if plan.get('action') == 'forget':
        actual = forget_plan(plan['choice']['ref'])
        if actual != plan:
            raise ValueError('This saved key’s metadata changed after review. Review its current name and endpoint; nothing was forgotten.')
        return plan
    if plan.get('action') not in ('assign', 'disconnect', 'remember'):
        raise ValueError('The provider-key review has no supported operation. Review its current form again.')
    target = choice(application.service.config(saved['name']), plan['provider'])
    if (target['binding'] != plan['binding'] or target['route_digest'] != plan['route_digest']
            or records(target['binding'], plan['choice']) != plan['key_records']):
        raise ValueError('The provider route or saved key changed after review. Review its current endpoint and key; no credential was changed.')
    if plan['action'] != 'remember' and assignment(application, saved['name'], plan['provider']) != plan['assignment']:
        raise ValueError('The provider’s assigned key changed after review. Review its current assignment; the newer credential was kept.')
    return plan


def confirmation(plan):
    return plan['label'] if plan['action'] == 'forget' else plan['provider'] if plan['action'] == 'disconnect' else ''


def public(plan):
    action, selected = plan['action'], plan['choice']
    saved = plan['key_records']
    return {'action': action, 'label': plan['label'], 'confirmation': confirmation(plan),
            'credential_action': {'assign': 'Use the selected saved key' if selected.get('ref') else 'Assign the entered API key',
                'disconnect': 'Remove this sandbox’s assigned key', 'remember': 'Save the entered API key on this computer',
                'forget': 'Remove this named key from the workstation credential store'}[action],
            'saved_key_action': ('Forget “' + plan['label'] + '” on this computer.' if action == 'forget' else
                'Use saved key “' + saved[selected['ref']]['label'] + '”.' if selected.get('ref') else
                'Replace “' + saved[selected['replace']]['label'] + '” with “' + selected.get('label', '') + '”.' if selected.get('replace') else
                'Save as “' + selected['label'] + '”.' if selected.get('label') else ''),
            'notes': (['Only the saved workstation key is removed. Sandboxes keep their assigned copies and remain usable.',
                       'Your connection form, entered passwords, chats, workspace and saved drafts are kept.'] if action == 'forget' else
                      ['The main sandbox keeps running. Chats, workspace files and saved drafts are kept.',
                       'Workstation key changes do not change other sandboxes’ assigned copies.',
                       'The provider is contacted to verify an assigned key. A first assignment may refresh its catalogue.' if action == 'assign' else
                       'Requests that require this key may stop working. Its saved workstation copy is kept.' if action == 'disconnect' else
                       'Saving here does not verify the key with its provider or change a sandbox assignment.'])}


def run(application, name, plan, private, log):
    action, selected = plan['action'], plan['choice']
    if action == 'forget':
        provider_credentials.forget(selected['ref'])
        return None
    if action == 'remember':
        return provider_credentials.save(plan['binding'], selected['label'], private['key'], replace=selected.get('replace'))
    if action == 'disconnect':
        application.service.disconnect_provider_key(name, plan['provider'])
        return None
    literal = {'ref': selected['ref']} if selected.get('ref') else {'key': private['key'], **selected}
    return application.service.assign_provider_key(name, plan['provider'], literal, log, refresh=plan['refresh'])


def verify(application, name, plan, result):
    from .manager_connections import assignment
    action, selected = plan['action'], plan['choice']
    rows = provider_credentials.entries() if action in ('forget', 'remember') or selected.get('replace') else {}
    if action == 'forget':
        if selected['ref'] in rows:
            raise ValueError('The credential owner returned but the saved workstation key still exists. Inspect its current entry before retrying.')
        return
    if selected.get('replace') and selected['replace'] in rows:
        raise ValueError('The credential owner returned but the reviewed replacement key still exists. Inspect the saved entries before retrying.')
    if action == 'remember':
        if rows.get(result) != {'label': selected['label'].strip(), 'scope': plan['binding']}:
            raise ValueError('The credential owner returned but its saved key name and endpoint were not confirmed. Inspect saved keys before retrying.')
        return
    status = assignment(application, name, plan['provider'])
    if status['configured'] != (action == 'assign'):
        raise ValueError('The credential owner returned but the provider’s assigned-key status was not confirmed. Inspect this provider before retrying.')
    if action == 'assign' and (selected.get('ref') or selected.get('label')):
        expected = {'ref': selected['ref']} if selected.get('ref') else {'label': selected['label'].strip()}
        if any((status['assignment'] or {}).get(field) != value for field, value in expected.items()):
            raise ValueError('The credential owner returned but the selected saved-key assignment was not confirmed. Inspect its current key before retrying.')

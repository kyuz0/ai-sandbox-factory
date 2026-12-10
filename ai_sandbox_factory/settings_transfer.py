"""Export applied declarations and prepare recipient-owned creation settings."""
import copy
import json
from pathlib import Path
import shlex

from . import frozen_inputs, operation_locks, profile_edit, sandbox, settings_archive, settings_projection


def export(state, output):
    """Capture one applied revision, excluding credentials and runtime state."""
    state = Path(state)
    with operation_locks.sandbox(state.name, 'export settings from'):
        journal = state / 'profile-preparation' / 'record.json'
        try:
            pending = journal.exists() and not json.loads(journal.read_text()).get('committed')
        except (OSError, ValueError, AttributeError) as error:
            raise ValueError(f'Cannot export {state.name}: could not read update recovery record {journal}: {error}. '
                             'Complete the interrupted update recovery before exporting.') from error
        if pending:
            raise ValueError(f'Cannot export {state.name}: its profile update needs recovery. '
                             f'Run ai-sandbox-factory up {state.name} to complete recovery, then export again.')
        from .operations import Service
        config = Service(state.parent).config(state.name)
        settings, requirements = settings_projection.portable(config, state)
        inputs = frozen_inputs.capture(config, state)
        settings_projection.validate_portable(settings, requirements, inputs)
        notices = []
        diagnostics = []
        if editable := config.get(profile_edit.EDIT):
            try:
                changed = sandbox.build_context_digest(editable['path']) != sandbox.build_context_digest(config['profile']['path'])
            except (OSError, ValueError) as error:
                diagnostics.append(f'Exported the applied container profile. Could not compare the editable folder: {error}')
            else:
                if changed:
                    notices.append('Unapplied container profile edits are not included.')
        digest = settings_archive.write_settings(output, settings, inputs, requirements=requirements, notices=notices)
    return {'sha256': digest, 'notices': [*notices, *diagnostics]}


def inspect(opened):
    """Describe the verified archive without creating a sandbox or contacting an engine."""
    opened.require_open()
    settings_projection.validate_portable(opened.settings, opened.requirements, opened.inputs)
    return {'sha256': opened.digest, 'software': opened.inputs['profile']['name'],
            'settings': copy.deepcopy(opened.settings), 'requirements': copy.deepcopy(opened.requirements),
            'services': list(opened.inputs['profile'].get('services', {})),
            'skills': [row['name'] for row in opened.inputs['extra_skills']],
            'notices': list(opened.notices)}


def imported_draft(opened, path):
    """Seed the creation form with verified packages and unresolved local choices."""
    from . import connector_settings, editor_settings
    from .operations import DEFAULT_SETTINGS
    from .sandbox_options import options
    inspect(opened)
    draft = copy.deepcopy(DEFAULT_SETTINGS)
    draft.update(copy.deepcopy(opened.settings))
    draft.update(profile=opened.inputs['profile']['path'], reused_profile=copy.deepcopy(opened.inputs['profile']),
                 workspace_parent='', workspace='', name='', _frozen_inputs=copy.deepcopy(opened.inputs),
                 _settings_archive={'path': str(path), 'sha256': opened.digest, 'settings': copy.deepcopy(opened.settings)},
                 _import_requirements=copy.deepcopy(opened.requirements),
                 extra_skills=copy.deepcopy(opened.inputs['extra_skills']),
                 website_groups=copy.deepcopy(opened.inputs['website_groups']),
                 model_providers=copy.deepcopy(opened.inputs['model_providers']))
    draft['options'] = options(draft['options'])
    draft['editor'] = editor_settings.validate(draft['editor'])
    draft['extra_folders'] = [dict(row, source='') for row in opened.requirements.get('extra_folders', [])]
    hosted = draft.pop('hosted_connections', {})
    draft['_hosted_changes'] = {name: dict(value, provider=name) for name, value in hosted.items()}
    ids, _ = connector_settings.parse_cli_grants(draft.pop('connectors', []))
    review = draft.pop('connector_review', {})
    draft.update(connector_ids=ids, connector_operations=review.get('operations', {}),
                 _connector_routes=review.get('routes', {}),
                 _connector_instructions=review.get('agent_instructions', {}))
    return draft


def import_baseline(settings, overrides):
    """Apply the copy wizard's agent transition before recipient overrides."""
    from . import operations, primary_workspace
    if 'primary_agent' not in overrides or primary_workspace.agent(overrides) == primary_workspace.agent(settings):
        return settings
    value = operations.copy_for_agent(settings, overrides['primary_agent'])
    value.pop('_copy_source_agent')
    return value


def providers_for_local_ports(providers, ports):
    selected = dict(providers)
    if ports:
        selected.setdefault('local', {})
    else:
        selected.pop('local', None)
    return selected


def creation_settings(opened, overrides):
    """Bind explicit recipient choices to a previously verified, privately held archive."""
    inspect(opened)
    if not isinstance(overrides, dict):
        raise ValueError('Import choices must be a JSON object.')
    baseline = import_baseline(opened.settings, overrides)
    requirements = dict(opened.requirements)
    if baseline is not opened.settings:
        requirements.pop('knowledge_embedding', None)
    if missing := settings_projection.unresolved(requirements, overrides):
        raise ValueError('Settings import needs local choices. ' + ' '.join(missing)
                         + ' Supply these choices with --config FILE or in Review sandbox.')
    value = settings_projection.merge_import(baseline, overrides)
    if 'local_model_ports' in overrides and 'model_providers' not in overrides:
        value['model_providers'] = providers_for_local_ports(value.get('model_providers', {}), value['local_model_ports'])
    if overrides.get('network') == 'unrestricted' and 'allowlist' not in overrides:
        value['allowlist'] = ''
    if 'aws_access' in overrides and set(overrides['aws_access']) == {'profile'}:
        value['aws_access'] = {**opened.settings.get('aws_access', {}), **overrides['aws_access']}
    if value.get('aws_access'):
        from .aws_access import settings as aws_settings
        value['aws_access'] = aws_settings(value['aws_access'])
    if 'connectors' in overrides and 'connector_review' not in overrides:
        value['connector_review'] = reviewed_connectors(
            overrides['connectors'], opened.inputs['connector_manifests'],
            opened.settings.get('connector_review', {}).get('operations', {}))
    value.setdefault('profile', opened.inputs['profile']['path'])
    return value


def _selected_connectors(ids, manifests):
    from . import connectors
    plugins = []
    installed = None
    for identifier in ids:
        if identifier in manifests:
            plugin = connectors._parse(manifests[identifier], identifier)
        else:
            if installed is None:
                installed = {item.id: item for item in connectors.catalog() if item.external}
            plugin = installed.get(identifier)
            if plugin is None:
                raise ValueError(f'Connector {identifier!r} is not included or installed. Install its definition or remove this choice.')
        plugins.append(plugin)
    return plugins


def reviewed_connectors(choices, manifests, previous_operations=None):
    """Keep imported definitions while reviewing the recipient's selected operations."""
    from . import connectors, connector_settings
    ids, explicit = connector_settings.parse_cli_grants(choices)
    plugins = _selected_connectors(ids, manifests)
    grants = {key: copy.deepcopy(value) for key, value in (previous_operations or {}).items() if key in ids}
    grants.update(explicit)
    for plugin in plugins:
        connectors.permitted_routes(plugin, {'connector_operations': grants})
    return {'routes': {item.id: dict(item.routes) for item in plugins},
            'agent_instructions': {item.id: item.reviewed_instructions for item in plugins},
            'operations': grants}


def _check_reviewer_connection(draft):
    from . import inference, sandbox
    from .sandbox_options import check_reviewer_provider
    original = draft.get('_settings_archive', {}).get('settings', {})
    options = draft.get('options', {})
    reviewer = options.get('approval_model', 'current')
    if not original or reviewer == 'current' or options.get('approval', 'automatic') not in ('automatic', 'assisted'):
        return
    provider = reviewer.partition('/')[0]
    # Pi can also discover reviewers from the user's own configuration.
    # Check only connections that Factory supplied in the exported sandbox.
    def local_routes(ports):
        return {inference.local_route_id(port) for port in sandbox.local_model_ports(ports)} if ports else set()
    adapters = {row['name'] for row in draft['_frozen_inputs']['model_providers'] if row.get('manifest', {}).get('inference')}
    previous = (set(original.get('hosted_connections', {})) | local_routes(original.get('local_model_ports'))
                | (adapters & original.get('model_providers', {}).keys()))
    selected = set(draft.get('_hosted_changes', {})) | local_routes(draft.get('local_model_ports')) | set(draft.get('model_providers', {}))
    if provider in previous - selected:
        try:
            check_reviewer_provider(draft, provider)
        except ValueError:
            raise ValueError(f'The imported approval model {reviewer} uses the removed connection {provider}. '
                             'Keep that connection or choose the current model in Review sandbox → Approvals & sandbox. '
                             'With --config, set options.approval_model to "current".') from None


def check_start(draft, archive_path=None, *, starting=True, pending_connector_tokens=None):
    """Check required recipient credentials before an import reserves resources.

    Imported HTTPS connectors need their own route-bound token even for saved
    configuration. Hosted connections consume credentials only at startup.
    Provider plugins retain their existing ability to start without sign-in.
    """
    if not draft.get('_frozen_inputs'):
        return
    from . import connectors, hosted_models, provider_credentials
    _check_reviewer_connection(draft)
    manifests = draft['_frozen_inputs']['connector_manifests']
    pending = pending_connector_tokens or {}
    if pending.keys() - set(draft.get('connector_ids', [])):
        raise ValueError('The entered service token does not match a selected connector.')
    for plugin in _selected_connectors(draft.get('connector_ids', []), manifests):
        identifier = plugin.id
        if identifier in pending:
            from .connectors.runtime import _validate_token
            if not plugin.external or dict(plugin.routes) != draft.get('_connector_routes', {}).get(identifier):
                raise ValueError('The entered service token requires the exact reviewed connector routes.')
            connectors.permitted_routes(plugin, draft)
            _validate_token(pending[identifier])
            continue
        if not connectors.has_token(plugin):
            command = f'ai-sandbox-factory connector-login {shlex.quote(identifier)}'
            if archive_path is not None and identifier in manifests:
                command += ' --from-settings ' + shlex.quote(str(archive_path))
            raise ValueError(f'{plugin.title} needs a service token on this computer. '
                             f'Connect it in Review sandbox → Connectors, run {command}, or remove it before creating the sandbox.')
    if not starting:
        return
    for provider, row in draft.get('_hosted_changes', {}).items():
        value = hosted_models.validate({**row, 'provider': provider})
        choice = value.get('credential') or {}
        if choice:
            binding = hosted_models.credential_scope(value)
            provider_credentials.validate_choice(binding, **choice)
        if choice.get('ref'):
            provider_credentials.read(choice['ref'], binding)
            continue
        if choice.get('key'):
            provider_credentials.validate_key(choice['key'])
            continue
        supplied = (value['access_key'] and value['secret_key']
                    if provider == 'amazon-bedrock' and value['method'] == 'iam' else value['key'])
        if not supplied:
            raise ValueError(f'{hosted_models.PROVIDERS[provider]} needs credentials on this computer. '
                             'Connect it in Review sandbox → Model Providers, provide hosted credentials with '
                             '--secrets-stdin, or remove the connection before starting the sandbox.')

"""Shared settings normalization and optimistic revision checks."""
import hashlib
from pathlib import Path

from . import model_providers, settings_catalog


def revision(state):
    state = Path(state)
    digest = hashlib.sha256()
    for name in ('config.json', 'allowlist.txt'):
        value = (state / name).read_bytes()
        digest.update(name.encode() + b'\0' + str(len(value)).encode() + b'\0' + value)
    return digest.hexdigest()


def check(state, expected):
    if expected is not None and revision(state) != expected:
        raise ValueError(f'Settings for {Path(state).name} changed after review. '
                         'Review the current settings before applying again.')


def native_preferences(config, changes):
    """Identify native approval/search preferences that need no replacement."""
    from . import primary_workspace
    from .sandbox_options import options
    agent = primary_workspace.agent(config)
    if primary_workspace.uses_inference(agent) or not isinstance(changes, dict) or set(changes) != {'options'}:
        return None
    before, after = options(config.get('options')), options(changes['options'])
    changed = {key for key in after if after[key] != before[key]}
    allowed = {'native_approval', primary_workspace.WEB_SEARCH_OPTIONS[agent]}
    return changed if changed <= allowed else None


def normalize_mode(config, state, changes):
    """A mode edit keeps its destination semantics when combined with other edits."""
    if not isinstance(changes, dict):
        return changes
    if changes.get('network', config.get('network')) == 'unrestricted':
        changes = {k: v for k, v in changes.items() if k != 'allowlist'}
    if 'network' not in changes:
        return changes
    mode = changes['network']
    if not isinstance(mode, str) or mode not in settings_catalog.NETWORK_VALUES:
        raise ValueError(f'Unknown Network mode {mode!r}. Choose allowlist, public-web or unrestricted.')
    if mode == config.get('network', 'allowlist'):
        return {key:value for key,value in changes.items() if key != 'network'}
    text = changes.get('allowlist', '')
    if mode != 'unrestricted':
        from .sandbox import parse_rules
        text = changes.get('allowlist', (Path(state) / 'allowlist.txt').read_text())
        present = set(parse_rules(text))
        # When switching back, keep the local ports already selected in Models.
        from .sandbox import local_gateway_rules
        for host, port in local_gateway_rules({**config, **changes}):
            if (host, port) not in present:
                text += ('\n' if text and not text.endswith('\n') else '') + f'{host}:{port}'
    # Unrestricted mode has no active allowlist, including when a destination
    # form was edited earlier in the same draft.
    result = {**changes, 'network': mode, 'allowlist': text if mode != 'unrestricted' else ''}
    return result


def network_rules_only(config, changes):
    from .sandbox_options import options
    if (config.get('network','allowlist') == 'unrestricted' or not isinstance(changes,dict) or not changes
            or not set(changes) <= {'allowlist','options','curlie_list'}):
        return False
    before = options(config.get('options'))
    after = options(changes.get('options',before))
    return {key for key in after if after[key] != before[key]} <= {'website_groups'}


def curlie_needed(config, changes):
    from . import curlie_catalog, network_groups
    from .sandbox_options import options
    if not isinstance(changes,dict) or changes.get('network', config.get('network','allowlist')) != 'allowlist':
        return False
    current = options(config.get('options'))['website_groups']
    names = options(changes.get('options',config.get('options')))['website_groups']
    if config.get('imported_website_groups_pending') and names == current:
        # A non-network edit must not attach the workstation's Curlie revision
        # to the initial rules accepted during import.
        return False
    return (not changes.get('curlie_list') and not curlie_catalog.assigned(config.get('website_groups',{}))
            and any(network_groups.catalog()[name].get('curlie') for name in names))


def normalize(config, state, changes):
    if isinstance(changes, dict) and 'image_generation' in changes:
        from . import settings_controls
        changes = settings_controls.prepare(config, state, 'models', changes)['changes']
    if isinstance(changes, dict) and 'hermes_hosted_connectors' in changes:
        from . import settings_controls
        changes = settings_controls.prepare(config, state, 'hermes-connectors', changes)['changes']
    if isinstance(changes, dict) and isinstance(changes.get('options'), dict):
        if changes['options'].get('image_generation') and config.get('primary_agent') != 'hermes':
            raise ValueError('Local image generation requires Hermes.')
        if changes['options'].get('hermes_hosted_connectors') and config.get('primary_agent') != 'hermes':
            raise ValueError('Hosted connectors require a Hermes sandbox.')
    result = normalize_mode(config,state,changes)
    if isinstance(result, dict):
        result = model_providers.network_changes(config, state, result)
    if isinstance(result, dict) and result:
        from . import voice_input
        candidate = {**config, **result}
        if candidate.get('network', 'allowlist') != 'unrestricted' and (voice_input.ports(candidate) or voice_input.ports(config)):
            original = result.get('allowlist', (Path(state) / 'allowlist.txt').read_text())
            selected = voice_input.allowlist(candidate, original, config)
            if selected != original:
                result = {**result, 'allowlist': selected}
    if result and curlie_needed(config,result):
        from . import curlie_catalog
        if cached := curlie_catalog.metadata():
            result = {**result, 'curlie_list': cached['revision']}
    return result


def local_port_changes(config, state, changes):
    """Complete the explicit local-model form after combining section deltas."""
    if 'local_model_ports' not in changes:
        return changes
    from . import sandbox, settings_transfer
    value = changes['local_model_ports']
    if value is not None and not isinstance(value, str):
        raise ValueError('Host-local model ports must be text, such as 8000,8081 or 8000-8003. Leave the field empty to turn local models off.')
    value = (value.strip() or None) if isinstance(value, str) else None
    try:
        ports = sandbox.local_model_ports(value) if value else []
    except ValueError as error:
        raise ValueError(f'Host-local model ports {value!r} cannot be used: {error}. Enter comma-separated ports or increasing ranges from 1 to 65535, or leave the field empty.') from None
    providers = {row['name']: row.get('settings', {}) for row in config.get('model_providers', ())}
    selected = changes.get('model_providers', providers)
    if not isinstance(selected, dict):
        raise ValueError('Provider choices must map installed provider names to their nonsecret settings. Reload Model Providers before reviewing.')
    updated = settings_transfer.providers_for_local_ports(selected, value)
    result = {**changes, 'local_model_ports': value or None}
    if updated != providers:
        result['model_providers'] = updated
    else:
        result.pop('model_providers', None)
    if changes.get('network', config.get('network')) == 'unrestricted':
        return result
    # Use the draft's final destinations, not a baseline snapshot from one form.
    text = result['allowlist'] if 'allowlist' in result else (Path(state) / 'allowlist.txt').read_text()
    rules = sandbox.parse_rules(text)
    added = []
    for port in ports:
        if ('local-model.internal', port) not in rules:
            rules.append(('local-model.internal', port))
            added.append(f'local-model.internal:{port}')
    if added:
        result['allowlist'] = text + ('\n' if text and not text.endswith('\n') else '') + '\n'.join(added)
    return result

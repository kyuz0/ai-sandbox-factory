"""Small, explicit starting choices shared by both New sandbox interfaces."""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path

from . import (curlie_catalog, editor_settings, hosted_models, local_chat, network_groups,
               operations, primary_workspace, sandbox, web_access)
from . import scratch_policy
from .sandbox_options import APPROVAL_MODES, SANDBOX_NAME, SANDBOX_NAME_LIMIT, options

_NEWS = ('ut1-press', 'curlie-reference', 'curlie-science')
_PREVIOUS_DEVELOPER = ('dev-github', 'dev-python', 'dev-npmjs', 'dev-rust', 'dev-readthedocs')
_DEVELOPER = _PREVIOUS_DEVELOPER + ('dev-docker',)
_ALL_GROUPS = _NEWS + _DEVELOPER


# Only these non-destructive requests can be delegated from Simple.
VM_ACTIONS = ['create', 'start', 'stop']


def scratch_choices():
    from . import host_platform
    return dict(actions=VM_ACTIONS, supported=host_platform.scratch_supported(),
                hint=host_platform.scratch_setup_hint())


def scratch_label(policy):
    if not policy['enabled']:
        return 'Off'
    if not policy['allow']:
        return 'Ask except for network changes' if policy['auto_network'] else 'Ask each time'
    if policy['allow'] == VM_ACTIONS:
        return 'Agent may create, start and stop'
    return 'Custom actions in Expert'


def scratch_review(policy):
    from .scratch_policy import dimensions
    automatic = policy['allow']
    parts = [scratch_label(policy) if not automatic or automatic == VM_ACTIONS else 'Agent may ' + ', '.join(automatic)]
    if {'reset', 'delete'}.intersection(automatic):
        parts.append('Agent can erase VM files without asking')
    parts += ['Sandbox web rules' if policy['internet'] else 'Web off', dimensions(policy)]
    if policy['ports']:
        parts.append('VM can reach sandbox ports ' + ', '.join(map(str, policy['ports'])))
    if automatic and policy['auto_network']:
        parts.append('Agent can change connections within limits')
    return ' · '.join(parts)


def presets():
    # Saved sandboxes and drafts store the actual groups. The old Developer
    # choice therefore reopens with both lists enabled.
    return [{'id': 'model', 'label': 'Model connections only', 'groups': []},
            {'id': 'news', 'label': 'News & reference', 'groups': list(_NEWS)},
            {'id': 'developer', 'label': 'Developer sites', 'groups': list(_DEVELOPER)},
            {'id': 'both', 'label': 'News & reference + Developer sites', 'groups': list(_ALL_GROUPS)},
            {'id': 'developer-previous', 'label': 'Developer sites (without Docker Hub)',
             'groups': list(_PREVIOUS_DEVELOPER)},
            {'id': 'both-previous', 'label': 'News & reference + Developer sites (without Docker Hub)',
             'groups': list(_NEWS + _PREVIOUS_DEVELOPER)}]


@lru_cache(maxsize=3)
def _destinations(group, cache, revision, modified):
    # Reuse parsed lists while filtering. A category update changes the cache key.
    rows = network_groups.snapshots([group], cache=cache, curlie_revision=revision, preview=True)
    return rows[group]['domains']


def sites(body):
    """Page through the current local list without refreshing or pinning a revision."""
    if (not isinstance(body, dict) or set(body) != {'group', 'query', 'page'}
            or body['group'] not in _ALL_GROUPS or not isinstance(body['query'], str)
            or type(body['page']) is not int or body['page'] < 1):
        raise ValueError('Choose a website category, search text and page number.')
    group = body['group']
    cache = curlie_catalog.category_cache()
    path = cache / (group + '.json')
    try:
        modified = path.stat().st_mtime_ns
    except FileNotFoundError:
        modified = None
    revision = None
    if network_groups.catalog()[group].get('curlie'):
        metadata = curlie_catalog.metadata(cache)
        if not metadata:
            raise ValueError('The local website list is unavailable. Check the list in Network settings.')
        revision = metadata['revision']
    domains = _destinations(group, cache, revision, modified)
    query = body['query'].strip().lower()
    if query:
        domains = [domain for domain in domains if query in domain]
    size = 8
    pages = max(1, (len(domains) + size - 1) // size)
    page = min(body['page'], pages)
    return {'domains': domains[(page - 1) * size:page * size], 'total': len(domains),
            'pages': pages, 'page': page}


def workspace_root():
    return str(Path.home() / 'Sandboxes')


def free_name(root, name):
    """Suggest a free name. The creation reservation still owns the final check."""
    root = Path(root)
    if not isinstance(name, str) or not SANDBOX_NAME.fullmatch(name):
        return None
    candidate = name
    number = 2
    while (root / candidate).exists() or (root / candidate).is_symlink():
        suffix = f'-{number}'
        candidate = name[:SANDBOX_NAME_LIMIT - len(suffix)] + suffix
        number += 1
    return candidate


def defaults():
    """Never project workstation grants or credentials into a fresh guided setup."""
    value = deepcopy(operations.DEFAULT_SETTINGS)
    value.update(primary_agent='pi', primary_auth='login')
    value['options'] = options({'website_groups': list(_NEWS),
                                'web_access': {'enabled': False, 'mode': 'exa', 'providers': {'exa': {}}}})
    return value


def _preset(groups):
    return next((row for row in presets() if set(groups) == set(row['groups'])), None)


def saved(root):
    """Offer hints, not copies. No old folders, credentials, direct hosts or custom grants."""
    results = []
    for path in sorted(Path(root).glob('*/config.json')):
        name = path.parent.name
        if not SANDBOX_NAME.fullmatch(name) or path.parent.is_symlink() or path.is_symlink():
            continue
        try:
            config = json.loads(path.read_text())
            if config.get('name') != name or sandbox.network_mode(config) != 'allowlist':
                continue
            agent = primary_workspace.agent(config)
            selected = options(config.get('options'))
            preset = _preset(selected['website_groups'])
            if not preset or selected['approval'] == 'off':
                continue
            ports = config.get('local_model_ports') or ''
            if ports:
                numbers = sandbox.local_model_ports(ports)
                ports = ','.join(map(str, numbers)) if len(numbers) <= local_chat.MAX_PORTS else ''
            results.append({'name': name, 'agent': agent, 'ports': ports, 'preset': preset['id'],
                            'approval': selected['approval' if agent == 'pi' else 'native_approval']})
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            # One unreadable sandbox must not prevent starting a new setup.
            continue
    return results


def _model(draft, agent):
    if not primary_workspace.uses_inference(agent):
        return 'Copy this computer’s sign-in' if draft.get('primary_auth') == 'copy' else 'Sign in separately'
    choices = []
    chosen = draft.get('_local_selection')
    if chosen:
        choices.append(f"Local · {chosen['port']} · {chosen['id']}")
    elif draft.get('local_model_ports'):
        choices.append('Local · ' + draft['local_model_ports'])
    for name, row in draft.get('_hosted_changes', {}).items():
        choices.append(hosted_models.PROVIDERS[name] + ' · ' + (row.get('endpoint') or
                       hosted_models.ENDPOINTS.get(name) or row.get('region', '')))
    for provider in draft.get('model_providers') or ():
        name = provider if isinstance(provider, str) else provider['name']
        if name != 'local':
            choices.append('Plugin · ' + name)
    if not chosen:
        choices.append('Choose model after starting')
    return ' · '.join(choices)


def _access(draft, agent, selected):
    groups = selected['website_groups']
    preset = _preset(groups)
    if draft.get('network') == 'unrestricted':
        access = 'Unrestricted · Any reachable site or local service'
    elif draft.get('network') == 'public-web':
        access = 'All public websites · Through the gateway'
    elif not groups:
        access = 'Model connections only' if primary_workspace.uses_inference(agent) else 'Sign-in and agent services only'
    elif preset:
        access = preset['label'] + ' · Restricted'
    else:
        access = 'Restricted · ' + ', '.join(network_groups.catalog()[g]['title'] for g in groups)
    if agent == 'opencode':
        search = 'OpenCode controls search within these network rules'
    elif agent in primary_workspace.WEB_SEARCH_OPTIONS:
        search = 'Built-in search ' + ('on' if selected[primary_workspace.WEB_SEARCH_OPTIONS[agent]] else 'off')
    else:
        providers = web_access.active(selected['web_access'])
        search = 'Search via ' + ', '.join(web_access.SERVICES[p][0] for p in providers) if providers else 'Search off'
        if agent == 'hermes' and web_access.hermes_page_reading(selected):
            search += ' and provider page reading'
    if groups or draft.get('network') in ('public-web', 'unrestricted'):
        access += ' · Sites can receive uploads'
    return access + ' · ' + search


def review(draft):
    """Summarise the compiled draft. Always name departures from the basic choices."""
    agent = primary_workspace.agent(draft)
    selected = options(draft.get('options'))
    editor = draft.get('editor') or {}
    client = editor_settings.modes(agent)[editor.get('mode', 'browser')]
    approvals = {'pi': APPROVAL_MODES[selected['approval']][0],
                 'hermes': 'Hermes controls tools inside the sandbox',
                 'opencode': 'OpenCode · Ask for shell, external folders and build edits'}
    if selected['native_approval'] == 'manual':
        native = 'Ask for approval'
    else:
        native = 'Allow enabled tools' if agent == 'agy' else 'Automatic review'
    rows = []

    def add(label, text, step='expert'):
        rows.append({'label': label, 'value': text, 'step': step})

    add('Agent', primary_workspace.AGENTS[agent] + ' · ' + client, 'workspace')
    folder = 'New folder · Editable' if draft.get('_new_workspace') else 'Existing folder · Edits change the originals'
    add('Workspace', f"{draft['workspace']} · {folder}", 'workspace')
    add('Model' if primary_workspace.uses_inference(agent) else 'Sign-in', _model(draft, agent), 'model')
    add('Web access', _access(draft, agent, selected), 'access')
    add('Approvals', approvals.get(agent, native), None if agent in ('hermes', 'opencode') else 'access')
    if scratch_policy.enabled(draft):
        from .scratch_policy import policy
        vm = policy(draft)
        add('Scratch VM', scratch_review(vm), 'access')
    for folder in draft.get('extra_folders', []):
        add('Additional folder', folder['source'] + (' · Read only' if folder.get('read_only', True) else ' · Editable'))
    if draft.get('network') != 'unrestricted':
        extra = [f'{host}:{port}' for host, port in sandbox.parse_rules(draft.get('allowlist') or '')
                 if host != 'local-model.internal']
        if extra:
            add('Other destinations', ', '.join(extra))
    profile = draft.get('profile', 'base')
    if profile != 'base' and Path(profile) != Path(__file__).parent / 'profiles' / 'base':
        add('Container profile', str(profile))
    if editor.get('allow_uploads'):
        add('Browser uploads', 'On')
    if editor.get('hermes_mobile'):
        add('Hermes Mobile', 'Local port ' + str(editor['hermes_mobile_port']))
    if selected['hermes_hosted_connectors']:
        add('Hermes hosted connectors', 'On')
    if agent == 'pi':
        for key, title in [('inner_sandbox', 'Inner sandbox'), ('protect_credentials', 'Credential protection'),
                           ('protect_browser_credentials', 'Browser credential protection')]:
            if not selected[key]:
                add(title, 'Off')
    for key, title in [('voice_input', 'Voice input'), ('voice_output', 'Voice output'),
                       ('image_generation', 'Image generation')]:
        if selected[key]:
            add(title, 'On')
    for key, title in [('connector_ids', 'Connectors'), ('library_skills', 'Added skills')]:
        if draft.get(key):
            add(title, ', '.join(draft[key]))
    for key, title in [('aws_access', 'AWS permissions'), ('ssh', 'SSH access'), ('repositories', 'Repositories'),
                       ('env_file', 'Environment file'), ('pi_config', 'Pi home'), ('advisors', 'Advisors'),
                       ('subagents', 'Subagents'), ('gpus', 'GPU access')]:
        value = draft.get(key)
        if key == 'advisors' and isinstance(value, dict):
            value = value.get('providers')
        if value:
            add(title, 'Configured · Review in Expert')
    if any(selected['communications'].values()):
        add('Communications', 'Configured · Review in Expert')
    return rows


def validate(draft, source=None):
    """Check the effective choices, including edits that originated in Expert."""
    agent = primary_workspace.agent(draft)
    selected = options(draft.get('options'))
    native = agent in primary_workspace.WEB_SEARCH_OPTIONS
    search = (selected[primary_workspace.WEB_SEARCH_OPTIONS[agent]] if native
              else selected['web_access']['enabled'])
    if draft.get('network') == 'allowlist' and not selected['website_groups'] and search:
        raise ValueError('Web search needs an external connection. Select News & reference or Developer sites, '
                         'or turn off search before continuing with model connections only.')
    if native:
        return
    local = draft.get('local_model_ports')
    providers = draft.get('model_providers') or {}
    plugins = [name for row in providers if (name := row if isinstance(row, str) else row['name']) != 'local']
    hosted = draft.get('_hosted_changes') or {}
    if not (local or hosted or plugins):
        raise ValueError(f'Choose a local server, hosted API or provider plugin for {primary_workspace.AGENTS[agent]}.')
    if len(plugins) + len(hosted) + bool(local) > 1:
        raise ValueError('Simple setup uses one model source. Choose one connection or review all sources in Expert.')
    kind = 'local' if local else 'hosted' if hosted else 'plugin'
    if source and source != kind:
        raise ValueError('The selected source changed. Check the connection on the Model step before creating.')
    if local and len(sandbox.local_model_ports(local)) != 1:
        raise ValueError('Choose a model on one local server or configure multiple server ports in Expert.')
    if agent in ('hermes', 'opencode'):
        if 'amazon-bedrock' in hosted:
            raise ValueError('AWS Bedrock uses ConverseStream. Choose a provider with a compatible chat API.')
        for name in plugins:
            from . import model_providers
            _, manifest, _ = model_providers.source({}, name)
            if not sandbox.chat_protocol(agent, manifest.get('inference') or {}):
                raise ValueError(f'{name} has no compatible chat route for {primary_workspace.AGENTS[agent]}. '
                                 'Choose a compatible provider or local server.')

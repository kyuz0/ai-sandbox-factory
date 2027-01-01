"""Public, model-readable settings for the next turn of a sandbox conversation."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial, wraps
import hashlib
from inspect import signature
import json
from pathlib import Path

from . import settings_catalog, folders, network_groups, primary_workspace, prompt_library, web_access
from .connectors.context import PREVIEW_CHARACTERS, write_text
from .sandbox_options import APPROVAL_MODES, guidance, options

_transactions = ContextVar('sandbox_settings_transactions', default=frozenset())
REFERENCE = '/opt/sandbox/context.md'


def _digest(public_value):
    data = json.dumps(public_value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


def _names(values):
    return ', '.join(sorted(set(values))) or 'None'


def _switch(enabled):
    return 'On' if enabled else 'Off'


def pi_security(config, selected, network, state=None):
    from . import request_access
    available_requests = request_access.capabilities(config, state) if state is not None else ()
    lines = guidance(selected, config.get('subagents', False), network=network,
                     request_capabilities=available_requests) + folders.guidance(config)
    extra = request_access.guidance(config, state, request_capabilities=available_requests) if state is not None else []
    return lines + ('\n' + '\n'.join(extra) if extra else '')


def _profile_instructions(config, state):
    from . import profile_runtime, profile_services
    lines = []
    lines.append(profile_runtime.guidance(state, config) + profile_services.guidance(config))
    profile = config.get('profile') or {}
    source = profile.get('path') if isinstance(profile, dict) else None
    if source and (Path(source) / 'profile.md').is_file():
        lines.extend(['## Profile instructions', '', (Path(source) / 'profile.md').read_text().rstrip()])
    if source and Path(source).is_dir():
        from . import registry
        lines.append(registry.profile_system_prompt(source, profile.get('name', 'Profile')))
    addon = prompt_library.selection(state)
    if addon:
        lines.extend(['## System prompt add-on', '', addon['text']])
    return lines


def snapshot(config, state):
    """Project only sandbox-visible choices. Never serialize config, environment or credentials."""
    from . import profile_edit, sandbox
    state = Path(state)
    agent = primary_workspace.agent(config)
    selected = options(config.get('options'))
    mode = sandbox.network_mode(config)
    values = {'Network': settings_catalog.network_mode_label(mode)}
    if mode != 'unrestricted':
        rules = state / 'allowlist.txt'
        destinations = sandbox.parse_rules(rules.read_text()) if rules.is_file() else []
        values['Additional allowed destinations'] = _names(f'{host}:{port}' for host, port in destinations)
    if mode == 'allowlist':
        categories = []
        for name in selected['website_groups']:
            domains = config.get('website_groups', {}).get(name, {}).get('domains', [])
            title = network_groups.catalog()[name]['title']
            categories.append(f'{title} ({len(domains)} domains, list {_digest(sorted(domains))[:12]})')
        values['Website categories'] = _names(categories)

    profile = config.get('profile') or {}
    if isinstance(profile, str):
        profile = {'name': Path(profile).name}
    if profile.get('name'):
        revision = profile.get('digest', '')
        values['Profile'] = profile['name'] + (f' (revision {revision})' if revision else '')
    values['Profile services'] = _names(profile.get('services', {}))
    values['Editable profile'] = _switch(config.get(profile_edit.EDIT))
    start = config.get('working_directory') or '.'
    values['Starting folder for new sessions'] = str(Path('/workspace') / start)
    values['Folders'] = _names(f'{path} ({"read-only" if ro else "read and write"})'
                               for path, ro in folders.roots(config))
    if config.get('memory'):
        values['Memory limit'] = config['memory']
    from . import gpu_access
    values['GPU access'] = gpu_access.summary(config.get('gpus'))
    if config.get('gpus'):
        values['GPU use'] = ('Use an installed, hardware-compatible backend such as CUDA/OptiX, HIP or oneAPI. '
                             'Verify actual device detection and rendering; a device grant does not prove acceleration. '
                             'GPU memory and compute are shared with the host.')
    values['Browser'] = _switch(selected['browser'])
    values['Additional skills'] = _names(row['name'] + (f' ({row["digest"][:12]})' if row.get('digest') else '')
                                       for row in config.get('extra_skills', []))
    author = selected['git_identity']
    values['Git commit author'] = f'{author["name"]} <{author["email"]}>' if author else 'None'
    connectors = config.get('connector_operations', {})
    values['HTTPS connector grants'] = _names(
        f'{name} ({_names(connectors[name]) if name in connectors else "all assigned operations"})'
        for name in config.get('connector_ids', []))
    from . import repositories
    values['Git repositories'] = _names(f'{row["url"]} ({dict((value, name) for name, value in repositories.ACCESS)[row["mode"]]}; branch prefix {row["branch_prefix"] or "none"}; issue changes {_switch(row["issues"])})'
                                        for row in repositories.settings(config.get('repositories')))
    values['SSH destinations'] = _names(f'{row["alias"]} ({row["user"]}@{row["hostname"]}:{row["port"]})'
                                        for row in config.get('ssh', {}).get('hosts', []))
    if config.get('ssh', {}).get('repositories'):
        values['SSH repository references'] = _names(row['url'] + ' via ' + row['alias']
                                                   for row in config['ssh']['repositories'])
    aws = config.get('aws_access')
    if aws:
        from .aws_access import session_policy
        grants = (f'{", ".join(row["Action"])} on {", ".join(row["Resource"])}'
                  for row in session_policy(aws['grants'])['Statement'] if row['Effect'] == 'Allow')
        values['AWS permissions'] = f'{aws["region"]}, role {aws["role"]}: {_names(grants)}'
    else:
        values['AWS permissions'] = 'Off'
    custom = prompt_library.selection(state)
    label = 'System prompt add-on' if primary_workspace.uses_inference(agent) else 'System prompt add-on for newly opened clients'
    values[label] = f'{custom["name"]} (revision {_digest(custom["text"])[:12]})' if custom else 'None'
    client_context = {}
    if agent in ('hermes', 'opencode'):
        from . import request_access
        from .sandbox_options import access_guidance
        capabilities = request_access.capabilities(config, state)
        instructions = access_guidance(mode, request_capabilities=capabilities, update_notice=agent != 'opencode')
        if agent == 'hermes':
            instructions.append('Use the native terminal and file tools in the workspace. Read the project instructions.')
            instructions.append(
                'Sandbox and Scratch VM servers are private. In a user’s browser or mobile app, localhost means '
                'their device. Never offer a loopback link. Test servers with browser_exec. If desktop_preview '
                'is available, open a self-contained HTML file or a labeled screenshot of a server app. '
                'Otherwise report what you verified. Explain the limit when asked. Never publish without permission.')
        instructions.extend(request_access.guidance(config, state, request_capabilities=capabilities))
        if agent == 'opencode':
            instructions = [part.replace('sandbox_request', 'factory_sandbox_request') for part in instructions]
            instructions.append(
                'You are OpenCode inside a Factory sandbox. Use factory_sandbox_context to read the current '
                '/opt/sandbox/context.md before diagnosing blocked access and after settings change. '
                'An OpenCode permission, including Auto-accept, cannot grant Factory access. '
                'A pending Factory request needs host approval in the Requests toolbar.')
            if selected['browser']:
                instructions.append(
                    'Use factory_browser for interactive browsing and Playwright JavaScript. The page variable is '
                    'the active Chromium tab inside the sandbox. Reuse it across calls. For a live view, return '
                    'the Live browser link from the tool in a normal chat message. It grants control of this '
                    'session. Share it only with the user, never with a site. For manual steps wait for the user '
                    'and continue on the same tab. Use localhost for project servers inside this sandbox.')
            else:
                instructions.append('Interactive browsing is off. Ask the user to enable Browser in sandbox Settings if needed.')
            if selected['opencode_searxng_url']:
                instructions.append('SearXNG is the default for websearch. Use webfetch to read a result. '
                                    'If a page is blocked, check its host and port separately. '
                                    'Do not probe credentials or switch providers to bypass a restriction.')
            else:
                instructions.append(
                    'Web search is built into OpenCode. Call websearch with a query. Exa supports keyless search. '
                    'An empty MCP list or a missing API key does not mean Exa is unavailable. '
                    'OpenCode remembers the user’s provider choice. For a specific provider on first use, tell the '
                    'user to select Choose another provider and then its name. The first option selects randomly. '
                    'The tool takes no provider argument. If a search fails and you cannot identify the provider, '
                    'ask which one the user selected. Never claim a specific provider ran without evidence. '
                    'Use the returned links directly when the user asks for search results. '
                    'If webfetch or a download fails, check access to the page or file host separately. '
                    'Do not probe the shell, MCP registry or credentials to diagnose a blocked page.')
            if mode == 'allowlist' and not selected['opencode_searxng_url']:
                instructions.append(
                    'For restricted web search, check factory_sandbox_context for the provider destination. '
                    'A failed search can mean blocked network access. If the user names a provider, use its '
                    'destination. Allowing a host does not select a provider. Random selection can change '
                    'providers across sessions. Do not silently substitute another search service. '
                    'Use factory_sandbox_request with add_destinations for only the missing host and port when '
                    'available. Wait for approval, check the updated context and retry websearch. '
                    'For Exa use mcp.exa.ai:443, '
                    'Firecrawl mcp.firecrawl.dev:443, Parallel search.parallel.ai:443, Tavily api.tavily.com:443, '
                    'TinyFish agent.tinyfish.ai:443 or Perplexity api.perplexity.ai:443. '
                    'Fetching a result page needs that page’s own destination.')
        instructions.append(folders.guidance(config))
        instructions.extend(_profile_instructions(config, state))
        client_context['securityGuidance'] = '\n\n'.join(part for part in instructions if part)
    if agent == 'opencode':
        if selected['opencode_searxng_url']:
            values['Web Search'] = 'SearXNG'
        values['Tool permissions'] = 'OpenCode controls tool approvals. Factory reviews changes to sandbox access separately.'
    elif agent == 'hermes':
        values['Tool permissions'] = 'Hermes controls tools inside the container. Factory reviews changes to sandbox access.'
        search = selected['web_access']
        providers = web_access.active(search)
        values['Web Search'] = _names(web_access.SERVICES[name][0] for name in providers) if providers else 'Off'
        values['Read pages with the search provider'] = _switch(web_access.hermes_page_reading(selected))
        values['Dictation'] = _switch(selected['voice_input'])
        values.pop('Browser', None)
    elif agent == 'pi':
        client_context['securityGuidance'] = pi_security(config, selected, mode, state)
        values['Shell approval'] = APPROVAL_MODES[selected['approval']][0]
        values['Saved approval model'] = selected['approval_model']
        search = selected['web_access']
        providers = _names(web_access.SERVICES[name][0] for name in web_access.active(search))
        values['Web Search'] = (f'On ({search["mode"]}, available providers: {providers})'
                                if search['enabled'] else 'Off')
        if search['enabled']:
            values['Web Search destinations'] = _names(f'{host}:{port}' for host, port in web_access.destinations(search))
        for label, key in (('Inner command sandbox', 'inner_sandbox'), ('Goal tracking', 'goals'),
                           ('Scheduled prompts', 'scheduling'), ('Question forms', 'question_forms')):
            values[label] = _switch(selected[key])
        if selected['inner_sandbox']:
            values['Protect workspace credentials'] = _switch(selected['protect_credentials'])
        if selected['browser']:
            values['Protect browser credentials'] = _switch(selected['protect_browser_credentials'])
        values['Subagents'] = _switch(config.get('subagents'))
        values['Conversation recall'] = selected['compaction_recall'].capitalize()
        if selected['knowledge_embedding'] != 'off':
            values['Document search embeddings'] = selected['knowledge_embedding_model'] or 'Local embeddings'
            if selected['knowledge_embedding'] == 'endpoint':
                values['Document search endpoint'] = selected['knowledge_embedding_url']
        values['Slack'] = _switch(selected['communications']['slack'])
        values['Advisors'] = _names(primary_workspace.AGENTS[name]
                                   for name in config.get('advisors', {}).get('providers', []))
        if config.get('local_model_ports'):
            values['Host-local model ports'] = config['local_model_ports']
        configured = config.get('model_providers', [])
        providers = configured.keys() if isinstance(configured, dict) else (row['name'] for row in configured)
        values['Model providers'] = _names([*providers, *config.get('hosted_connections', {})])
    else:
        values['Web Search for newly opened clients'] = _switch(selected[primary_workspace.WEB_SEARCH_OPTIONS[agent]])
        values['Approval after sandbox restart'] = selected['native_approval'].capitalize()
    revision = _digest({'values': values, **client_context})
    details = {}
    for label, value in values.items():
        if len(value) > PREVIEW_CHARACTERS:
            # Keep long lists out of every turn while retaining the entire public value on disk.
            details[label] = value
            values[label] = (f'{value[:PREVIEW_CHARACTERS]}… (full value in {REFERENCE}, '
                             f'revision {_digest(value)[:12]})')
    result = {'revision': revision, 'network': settings_catalog.network_transport(mode), 'values': values, **client_context}
    if details:
        result['details'] = details
    return result


def publish_saved(state):
    """Use the committed configuration and the same directory-mounted file on every revision."""
    state = Path(state)
    if state in _transactions.get() or (state / 'profile-preparation/record.json').exists():
        return
    config_file = state / 'config.json'
    if not config_file.is_file():
        return
    config = json.loads(config_file.read_text())
    directory = 'runtime-config' if primary_workspace.uses_inference(primary_workspace.agent(config)) else 'primary-runtime'
    current = snapshot(config, state)
    text = reference_text(config, state, current)
    current['guidanceRevision'] = _digest(text)
    current['revision'] = _digest([current['revision'], current['guidanceRevision']])
    reference = state / directory / 'sandbox-context.md'
    previous = reference.read_text() if reference.is_file() else ''
    try:
        write_text(reference, text)
        write_text(state / directory / 'sandbox-state.json',
                   json.dumps(current, ensure_ascii=False, indent=2) + '\n')
    except Exception as error:
        try:
            write_text(reference, previous)
        except Exception as recovery:
            raise ValueError(f'Cannot publish sandbox context for {state.name}: {error}. '
                             f'Cannot restore its previous reference at {reference}: {recovery}. '
                             'Check the saved context before retrying.') from error
        raise

    if primary_workspace.uses_inference(primary_workspace.agent(config)):
        from . import host_platform
        host_platform.wait_for_runtime_config(config, state)


def reference_text(config, state, current):
    """Describe only agent-visible choices and instructions, never the private config object."""
    from . import primary_agents, request_access
    from .connectors import context
    from .containers.dev.shared import request_contract
    state = Path(state)
    selected = options(config.get('options'))
    available_requests = request_access.capabilities(config, state)
    agent = primary_workspace.agent(config)
    pi = agent == 'pi'
    values = {**current['values'], **current.get('details', {})}
    lines = ['# Current sandbox configuration', '',
             'Factory maintains this read-only reference after settings are successfully applied. '
             'It describes this sandbox, including changes made after a conversation started.', '',
             '## Settings', '', '```json', json.dumps(values, ensure_ascii=False, indent=2), '```', '',
             '## Guidance', '']
    if primary_workspace.uses_inference(agent):
        lines.append(current['securityGuidance'].rstrip())
        if pi:
            lines.extend(_profile_instructions(config, state))
    else:
        lines.append(primary_agents.guidance(config, state).rstrip())
    _, connector_reference = context.render(config, state)
    if connector_reference:
        lines.append(connector_reference.rstrip())
    if config.get('network', 'allowlist') == 'allowlist':
        categories = config.get('website_groups', {})
        if selected['website_groups']:
            lines.extend(['## Allowed website categories', '', '```json',
                          json.dumps({name: categories.get(name, {}).get('domains', [])
                                      for name in selected['website_groups']}, indent=2), '```'])
    shell = 'bash_escalate' if pi and selected['inner_sandbox'] and selected['approval'] != 'off' else 'bash'
    example_start = len(lines)
    lines.extend(['## Examples for this sandbox', '',
                  'Inspect the project with the shell or file tools:', '', '```sh', 'pwd', 'ls /workspace', '```', '',
                  ('If a Debian package is needed for the task, request its installation with sandbox_request.'
                   if request_contract.PACKAGES in available_requests else
                   'If a system package is missing, tell the user its Debian package name and why it is needed. '
                   'Ask them to use Actions → Install system packages… in Factory.')])
    if current['network'] == 'unrestricted':
        lines.extend(['', 'Use an ordinary network request, for example:', '', '```sh',
                      'curl --head --fail-with-body https://example.com', '```'])
    else:
        lines.extend(['', 'Use the inherited proxy settings for HTTP and HTTPS. If a required destination is blocked, '
                      + ('request its exact hostname or IP address and port with sandbox_request.'
                         if request_contract.DESTINATIONS in available_requests else
                         'ask the user to allow its hostname or IP address and port in Settings → Network and Web Search → Network.')])
    examples_for = tuple(name for name in available_requests
                         if name != request_contract.DESTINATIONS or current['network'] == 'allowlist')
    lines.extend(request_access.examples(examples_for))
    if agent == 'opencode':
        lines[example_start:] = [part.replace('sandbox_request', 'factory_sandbox_request')
                                 for part in lines[example_start:]]
    if pi and request_contract.SEARCH in examples_for:
        lines.append('Pi Web Search requests use the sandbox’s configured provider; they cannot supply credentials '
                     'or configure a new provider. If setup is missing, ask the user to configure Web Search in Factory, '
                     'then review the request again. Existing chats keep their saved tool selection.')
    if agent not in ('opencode', 'hermes') and selected['browser']:
        launch = shell if not (pi and selected['inner_sandbox'] and selected['approval'] == 'off') else 'the editor terminal'
        lines.extend(['', f'To preview a web page, start a server through {launch}, then open '
                      'http://localhost:8000 with the browser tool:', '', '```sh',
                      'nohup python3 -m http.server 8000 --bind 0.0.0.0 >/tmp/preview.log 2>&1 </dev/null &', '```'])
    return '\n\n'.join(part for part in lines if part).rstrip() + '\n'


def _config_version(state):
    # Factory saves config.json by atomic replacement under the sandbox lock.
    try:
        info = (state / 'config.json').stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_ctime_ns


@contextmanager
def applied(state, *, require_save=False):
    """Defer publication until the outer operation, including its readiness checks, succeeds."""
    state = Path(state)
    active = _transactions.get()
    if state in active:
        yield
        return
    before = _config_version(state) if require_save else None
    token = _transactions.set(active | {state})
    try:
        yield
    finally:
        _transactions.reset(token)
    if not require_save or before != _config_version(state):
        publish_saved(state)


def publish_after(operation, *, require_save=False):
    arguments = signature(operation)

    @wraps(operation)
    def run(*args, **kwargs):
        state = arguments.bind(*args, **kwargs).arguments['state']
        with applied(state, require_save=require_save):
            return operation(*args, **kwargs)
    return run


# Settings Apply can return successfully when cancelled or when a review has no changes.
publish_after_save = partial(publish_after, require_save=True)

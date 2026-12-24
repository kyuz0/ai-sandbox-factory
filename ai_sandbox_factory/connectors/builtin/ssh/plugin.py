"""Configure SSH destinations, key setup and the Git author for a sandbox."""

saved_action = 'ssh-settings'
browser_options = ('git_identity',)
browser_settings = ('ssh', 'repositories')


def browser_describe(config, state):
    from .browser import describe
    return describe(config, state)


def browser_prepare(config, state, values, *, expected_revision=None):
    from .browser import prepare
    return prepare(config, state, values, expected_revision=expected_revision)


def status(config):
    count = len(config.get('ssh', {}).get('hosts', []))
    repositories = len(config.get('repositories', []))
    parts = [f'{count} destination' if count == 1 else f'{count} destinations'] if count else []
    if repositories:
        parts.insert(0, f'{repositories} Git ' + ('repository' if repositories == 1 else 'repositories'))
    if config.get('options', {}).get('git_identity'):
        parts.append('Git commit identity set')
    return ' · '.join(parts) or 'Off'


def draft_editor(draft, connector):
    from ....repository_ui import CreateSSHDialog
    return CreateSSHDialog(draft, connector.title)


def apply_draft(draft, value):
    settings, identity = value
    for key in ('_ssh_key_file', '_ssh_key_duration'):
        draft.pop(key, None)
    draft.update(settings)
    draft['options']['git_identity'] = identity


def hint(config):
    from ...context import Hint
    hosts = config.get('ssh', {}).get('hosts', [])
    if not hosts:
        return repository_hint(config)
    destinations = []
    for host in hosts:
        destinations.append(f'{host["alias"]} connects to {host["hostname"]} as {host["user"]} on port {host["port"]}.')
    for row in config.get('ssh', {}).get('repositories', []):
        destinations.append(f'SSH repository reference: {row["url"]} through alias {row["alias"]}; the key’s server permissions apply.')
    status_command = 'sandbox-ssh-status' if config.get('primary_agent', 'pi') in ('pi', 'hermes', 'opencode') else 'ssh-add -l'
    ssh = Hint(
        'SSH & Git',
        f'Use ssh with a configured alias. The SSH companion holds the private key. Run {status_command} '
        'to check whether it is unlocked. The remote server controls shell, repository and branch permissions.',
        destinations,
        reference='Use the alias in Git remotes, for example USER@ALIAS:group/project.git. '
        'Keep the configured proxy, signing agent and pinned host keys. A direct DNS or TCP probe does not test '
        'this connection. If the key is locked or missing, ask the user to open Settings → Connectors → SSH & Git '
        '→ SSH key. Never request a private key or passphrase, or generate a replacement inside the sandbox. '
        'Keep the Git exit status when reporting a failed operation.',
    )

    repository = repository_hint(config)
    if repository:
        ssh.entries.extend(repository.entries)
        ssh.guidance += '\n' + repository.guidance
        ssh.reference += '\n' + repository.reference
    if config.get('ssh', {}).get('repositories') and not any(row['mode'] == 'contribute' for row in config.get('repositories', [])):
        ssh.guidance += (' For SSH repository work intended for review, use an ai- topic branch and run relevant tests. '
                         'Where the key permits pushing, push the branch and open a request through available review tools, '
                         'or give the user its review link. Describe what changed, why and test results, and check CI. '
                         'Leave approval and merging to the user unless told otherwise; user and project instructions take precedence.')
    return ssh


def repository_hint(config):
    from .... import repositories
    from ...context import Hint
    rows = repositories.settings(config.get('repositories'))
    if not rows:
        return None
    entries = []
    for row in rows:
        access = 'Read only' if row['mode'] == 'read' else 'Contribute'
        naming = (' Topic branch prefix: ' + row['branch_prefix'] + '.') if row['branch_prefix'] else ''
        entries.append(f'{row["url"]}: {access}.{naming} Git remote: factory::{row["url"]}.git')
    guidance = ('For HTTPS repository connections, use their factory:: Git remotes and sandbox-repo for API requests. '
                'Tokens stay in a separate companion. The Git host controls branch, tag and merge permissions; '
                'branch prefixes are naming guidance. ')
    if any(row['mode'] == 'contribute' for row in rows):
        guidance += ('For changes intended for review, use a topic branch, run relevant tests, push, open a pull or merge request, '
                     'and check CI. Fix failures caused by the change and report infrastructure failures. '
                     'Leave approval and merging to the user unless told otherwise. Describe what changed, why and test results. '
                     'User instructions and project contribution rules take precedence within available permissions. ')
    if any(row['mode'] == 'read' for row in rows):
        guidance += 'Read only permits clone, fetch, request and CI reads, and local edits/commits; it rejects pushes and API changes. '
    guidance += ('If authentication fails, ask the user to set up the token in Factory’s SSH & Git settings; never request it in chat. '
                 'Use sandbox-repo list for connections and sandbox-repo --repo URL help for available requests.')
    reference = ('Examples: git clone factory::https://github.com/example/project.git; '
                 'sandbox-repo --repo URL GET pulls for GitHub, or GET merge_requests for GitLab. '
                 'Create a request with POST pulls or POST merge_requests and --data-file FILE containing the hosting service’s JSON fields. '
                 'The connection provides no generic authenticated proxy.')
    if config.get('ssh', {}).get('hosts'):
        reference += ' SSH access has the key’s separate server permissions, including to a project also listed here.'
    return Hint('SSH & Git', guidance, entries, reference=reference)

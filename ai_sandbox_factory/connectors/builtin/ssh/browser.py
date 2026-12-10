"""Public SSH and Git fields; the shared update operation owns their lifecycle."""
from pathlib import Path
import shlex

from .... import git_settings, sandbox_ssh, repositories
from ....sandbox_options import options


def destinations(settings):
    return '\n'.join(f'{host["alias"]} {host["user"]} {host["hostname"]} {host["port"]}'
                     for host in settings.get('hosts', []))


def describe(config, state):
    from ....connector_controls import settings_revision
    from ....settings_controls import Field
    identity = options(config.get('options'))['git_identity'] or {}
    current = {'source': 'destinations', 'hosts': destinations(config.get('ssh', {})),
               'aliases': '', 'known_hosts': str(Path.home() / '.ssh/known_hosts'),
               'git_enabled': bool(identity), 'git_name': identity.get('name', ''),
               'git_email': identity.get('email', '')}
    fields = (
        Field('repositories', 'Git repositories', 'rows', help='Read only rejects pushes and API changes through this connection. Contribute uses the token’s Git-host permissions; protect branches and tags on that host. Token setup is separate.'),
        Field('source', 'SSH destinations', 'select', choices=(
            ('Enter destinations', 'destinations'), ('Import host SSH aliases', 'aliases'))),
        Field('hosts', 'Destinations', 'rows',
              help='An alias is the name the agent uses for this destination. Remove all destinations to remove SSH access.'),
        Field('known_hosts', 'Trusted known_hosts file', 'text',
              help='Factory reads keys for new or changed destinations from this file on your computer. Existing destinations keep their trusted keys unless you select Refresh trusted host keys. Verify unknown hosts in your host terminal first.'),
        Field('refresh_host_keys', 'Refresh trusted host keys',
              help='Reads trusted keys for existing destinations from the selected known_hosts file, including keys rotated at the same file path. Review the key changes before applying.'),
        Field('aliases', 'Aliases from ~/.ssh/config', 'text',
              help='Separate Host aliases with spaces. Import replaces this sandbox’s destination list.'),
        Field('git_enabled', 'Set Git commit identity',
              help='Sets this sandbox’s Git author. Each repository can override it. SSH access uses its own key.'),
        Field('git_name', 'Commit author name', 'text', depends='git_enabled'),
        Field('git_email', 'Commit author email', 'text', depends='git_enabled',
              help='Use an address you want recorded in Git history.'),
    )
    described = [field.describe(current, state) for field in fields
                 if field.key != 'refresh_host_keys' or config.get('ssh', {}).get('hosts')]
    for field in described:
        if field['key'] == 'repositories':
            field.update(value=repositories.settings(config.get('repositories')), add_label='Add repository', row_label='Repository',
                columns=[{'key':'url', 'label':'Repository URL', 'type':'text', 'wide':True, 'placeholder':'https://github.com/owner/project'},
                    {'key':'mode', 'label':'Access', 'type':'select', 'choices':repositories.ACCESS, 'default':'contribute'},
                    {'key':'forge', 'label':'Hosting service', 'type':'select', 'choices':(
                        ('Choose service', ''), *repositories.SERVICES), 'inferred_hosts':{'github.com':'github','gitlab.com':'gitlab'}},
                    {'key':'branch_prefix', 'label':'Branch prefix for agent instructions', 'type':'text', 'default':'ai-', 'advanced':True},
                    {'key':'issues', 'label':'Create and update issues', 'type':'checkbox', 'default':False, 'advanced':True, 'visible_when':{'mode':'contribute'}}])
        if field['key'] == 'hosts':
            field.update(value=[{key: host[key] for key in ('alias', 'user', 'hostname', 'port')}
                                for host in config.get('ssh', {}).get('hosts', [])],
                         columns=[{'key': key, 'label': label, 'type': kind, **({'default': 22} if key == 'port' else {})}
                                  for key, label, kind in (('alias', 'Alias', 'text'), ('user', 'Username', 'text'),
                                                          ('hostname', 'Hostname or IP', 'text'), ('port', 'Port', 'number'))],
                         add_label='Add destination', row_label='Destination')
        if field['key'] in ('source', 'hosts', 'known_hosts', 'refresh_host_keys', 'aliases'):
            field['group'] = 'ssh-destinations'
        if field['key'] in ('git_enabled', 'git_name', 'git_email'):
            field['group'] = 'git-identity'
        if field['key'] in ('hosts', 'known_hosts', 'refresh_host_keys', 'aliases'):
            field['visible_when'] = {'source': 'aliases' if field['key'] == 'aliases' else 'destinations'}
    name = shlex.quote(Path(state).name) if state is not None else None
    result = {'fields': described, 'description': '',
            'groups': [{'id':'ssh-destinations', 'label':'SSH destinations · ' + str(len(config.get('ssh', {}).get('hosts', []))),
                        'collapsed':not bool(config.get('ssh', {}).get('hosts'))},
                       {'id':'git-identity', 'label':'Git commit identity · ' + ('set' if identity else 'not set'), 'collapsed':True}],
            'setup_after_field':'repositories', 'settings_revision': settings_revision(config.get('ssh', {}), identity, config.get('repositories', [])),
            'setup_actions': [{'label':'Repository token · ' + repositories.label(row),
                               'command':repositories.login_command(row, Path(state).name)}
                              for row in repositories.settings(config.get('repositories')) if state is not None],
            'help_blocks': repositories.help_blocks(),
            'documentation_url': 'https://github.com/kyuz0/ai-sandbox-factory/blob/main/docs/repository-access.md',
            'help': 'Apply destinations before setting up a key. Private keys stay in the SSH companion. '
                    'Import a key from your computer or generate a repository key, then register its public key with the server. '
                    'Import and unlock prompt for a passphrase in your host terminal when needed.',
            'setup_command': '# Import an existing key\n'
                             f'ai-sandbox-factory ssh-import-key {name} --key-file ~/.ssh/id_ed25519\n\n'
                             '# Or generate a repository key\n'
                             f'ai-sandbox-factory ssh-generate-key {name}\n\n'
                             '# Show its public key\n'
                             f'ai-sandbox-factory ssh-public-key {name}\n\n'
                             '# Unlock a saved key\n'
                             f'ai-sandbox-factory ssh-unlock {name}'}
    if state is None:
        result.pop('setup_command')
        result.pop('setup_actions')
    return result


def prepare(config, state, values, *, expected_revision=None):
    descriptor = describe(config, state)
    if expected_revision is not None and expected_revision != descriptor['settings_revision']:
        raise ValueError('SSH & Git settings changed. Discard edits and review the current settings before applying.')
    fields = descriptor['fields']
    known = {field['key']: field for field in fields}
    if not isinstance(values, dict) or values.keys() - known.keys():
        raise ValueError('SSH & Git accepts only destination, trusted host-key and Git identity settings. Reload the form.')
    for key, value in values.items():
        if key in ('hosts', 'repositories'):
            if not isinstance(value, list):
                raise ValueError('Git repositories must be a list of project URLs and connection choices.' if key == 'repositories' else 'SSH destinations must be a list of aliases, usernames, hosts and ports.')
            continue
        if (type(value) is not bool if known[key]['type'] == 'checkbox' else not isinstance(value, str)):
            raise ValueError(f'{known[key]["label"]} must be ' + ('on or off.' if known[key]['type'] == 'checkbox' else 'text.'))
    current = {field['key']: field['value'] for field in fields}
    selected = {**current, **values}
    if selected['source'] not in ('destinations', 'aliases'):
        raise ValueError('Choose Enter destinations or Import host SSH aliases.')
    if any(not isinstance(row, dict) for row in selected['repositories']):
        raise ValueError('Each Git repository needs a project URL and connection settings.')
    selected['repositories'] = repositories.settings([
        {**row, 'forge': row.get('forge') or None,
         'issues': row.get('issues', False) if row.get('mode', 'contribute') == 'contribute' else False}
        for row in selected['repositories']])
    previous_ssh = config.get('ssh', {'hosts': []})
    if selected['source'] == 'aliases':
        ssh = sandbox_ssh.import_aliases(selected['aliases'])
    else:
        refresh_keys = selected.get('refresh_host_keys', False)
        hosts = []
        for index, row in enumerate(selected['hosts'], 1):
            if not isinstance(row, dict) or set(row) != {'alias', 'user', 'hostname', 'port'}:
                raise ValueError(f'SSH destination {index} needs an alias, username, hostname and port.')
            row = {key: value.strip() if isinstance(value, str) else value for key, value in row.items()}
            previous = next((host for host in previous_ssh.get('hosts', [])
                             if all(host[key] == value for key, value in row.items())), None)
            if previous and not refresh_keys:
                # Existing grants retain their pinned keys even if the host's
                # known_hosts file has moved or no longer contains this host.
                hosts.append(previous)
                continue
            candidate = {**row, 'host_keys': ['ssh-ed25519 AAAA']}
            try:
                sandbox_ssh.validate({'hosts': [candidate]})
                candidate['host_keys'] = sandbox_ssh.trusted_keys(row['hostname'], row['port'], selected['known_hosts'])
            except (ValueError, OSError) as error:
                detail = {
                    'Invalid SSH port': f'Port {row["port"]!r} must be a whole number from 1 to 65535.',
                    'Invalid SSH username': f'Username {row["user"]!r} must start with a letter, digit or underscore and use only letters, digits, underscores, dots or hyphens.',
                    'Invalid SSH hostname': f'Hostname {row["hostname"]!r} must be nonempty and at most 253 characters.',
                    'Use an exact IP address or hostname for SSH': f'Hostname {row["hostname"]!r} must be an exact IP address or hostname without spaces or wildcard patterns.',
                }.get(str(error), str(error))
                raise ValueError(f'SSH destination {index} ({row["alias"]!r}): {detail}') from error
            hosts.append(candidate)
        ssh = sandbox_ssh.validate({'hosts': hosts})
    previous_hosts = {host['alias']: host for host in previous_ssh.get('hosts', [])}
    ssh = {'hosts': [
        {**host, 'host_keys': previous_hosts[host['alias']]['host_keys']}
        if host['alias'] in previous_hosts and set(previous_hosts[host['alias']]['host_keys']) == set(host['host_keys'])
        else host for host in ssh['hosts']
    ]}
    references = [row for row in previous_ssh.get('repositories', [])
                  if row['alias'] in {host['alias'] for host in ssh['hosts']}]
    if references:
        ssh['repositories'] = references
    previous_options = options(config.get('options'))
    identity = git_settings.identity({'name': selected['git_name'].strip(), 'email': selected['git_email'].strip()}) if selected['git_enabled'] else None
    changes, summary = {}, []
    if ssh != previous_ssh:
        changes['ssh'] = ssh
        before, after = destinations(previous_ssh), destinations(ssh)
        if before != after:
            summary.append({'label': 'SSH destinations', 'before': before,
                            'after': after, 'type': 'textarea', 'expanded': True, 'choices': []})
        for host in ssh['hosts']:
            previous = previous_hosts.get(host['alias'])
            if previous and set(previous['host_keys']) != set(host['host_keys']):
                summary.append({'label': 'Trusted SSH host keys · ' + host['alias'],
                                'before': '\n'.join(previous['host_keys']), 'after': '\n'.join(host['host_keys']),
                                'type': 'textarea', 'expanded': True, 'choices': []})
    if identity != previous_options['git_identity']:
        changes['options'] = {**previous_options, 'git_identity': identity}
        def author(value):
            return f'{value["name"]} <{value["email"]}>' if value else 'Not set'
        summary.append({'label': 'Git commit identity', 'before': author(previous_options['git_identity']),
                        'after': author(identity), 'type': 'text', 'choices': []})
    if selected['repositories'] != config.get('repositories', []):
        changes['repositories'] = selected['repositories']
        def describe_repositories(rows):
            access = dict((value, title) for title, value in repositories.ACCESS)
            return '\n'.join(row['url'] + ' · ' + dict((value, title) for title, value in repositories.SERVICES)[row['forge']] + ' · ' + access[row['mode']]
                + f' · Branch prefix: {row["branch_prefix"] or "None"}'
                + (' · Create and update issues: On' if row['issues'] else ' · Create and update issues: Off') for row in rows) or 'None'
        summary.append({'label':'Git repositories', 'before':describe_repositories(config.get('repositories', [])),
                        'after':describe_repositories(selected['repositories']), 'type':'textarea', 'expanded':True, 'choices':[]})
    return {'operation': 'update', 'title': 'SSH & Git', 'changes': changes, 'summary': summary}

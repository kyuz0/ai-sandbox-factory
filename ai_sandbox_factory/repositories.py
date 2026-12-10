"""Repository connection choices shared by creation, settings and clients."""
import hashlib
import json
import subprocess
from urllib.parse import quote, unquote, urlsplit, urlunsplit


TITLE = 'Git repositories'
ACCESS = (('Read only', 'read'), ('Contribute', 'contribute'))
SERVICES = (('GitHub', 'github'), ('GitLab', 'gitlab'))
FIELDS = {'url', 'forge', 'mode', 'branch_prefix', 'issues'}
DEFAULT_PREFIX = 'ai-'


def project_url(value, forge=None):
    """Normalize a project URL, never accepting credentials or API paths."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Enter the repository’s HTTPS project URL, such as https://github.com/example/project.')
    value = value.strip()
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise ValueError('The repository URL has an invalid host or port. Use an HTTPS project URL with a port from 1 to 65535.') from error
    if parsed.username is not None or parsed.password is not None:
        raise ValueError('Keep sign-in details out of the repository URL. Enter its HTTPS project URL and set up the token separately.')
    if parsed.scheme != 'https' or not parsed.hostname:
        raise ValueError('Repository connections require HTTPS. Enter the project URL from GitHub or GitLab, not an SSH clone address.')
    if (parsed.query or parsed.fragment or '\\' in value or
            any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in value)):
        raise ValueError('Use the HTTPS project URL without a query, fragment, backslash or whitespace.')
    if port is not None and not 1 <= port <= 65535:
        raise ValueError('The repository HTTPS port must be from 1 to 65535.')
    host = parsed.hostname.lower()
    try:
        host = host.encode('idna').decode('ascii').removesuffix('.')
    except UnicodeError as error:
        raise ValueError('The repository URL needs a valid DNS hostname or IP address.') from error
    if not host:
        raise ValueError('The repository URL needs a valid DNS hostname or IP address.')
    if ':' in host:
        host = '[' + host + ']'
    authority = host + (':' + str(port) if port and port != 443 else '')
    path = parsed.path.rstrip('/')
    if path.endswith('.git'):
        path = path[:-4]
    segments = path.split('/')[1:]
    try:
        decoded = [unquote(part, encoding='utf-8', errors='strict') for part in segments]
    except UnicodeError as error:
        raise ValueError('The repository path contains invalid UTF-8 escapes. Copy its HTTPS project URL from the Git host.') from error
    if len(decoded) < 2:
        raise ValueError(f'Repository URL {value!r} has no complete project path. Enter the full URL, such as https://github.com/owner/project.')
    if any(not part or part in ('.', '..') for part in decoded):
        raise ValueError(f'Repository URL {value!r} contains an empty, . or .. segment in its project path. Copy the full HTTPS project URL from the Git host.')
    if any(any(character in '/\\?#%' or ord(character) < 32 or ord(character) == 127 for character in part) for part in decoded):
        raise ValueError(f'Repository URL {value!r} contains a reserved or control character in its project path. Copy its HTTPS project URL from the Git host.')
    known = {'github.com': 'github', 'gitlab.com': 'gitlab'}.get(host)
    selected = known if forge is None else forge
    if selected not in ('github', 'gitlab'):
        raise ValueError('Choose GitHub or GitLab as the hosting service for this host.')
    if known and selected != known:
        raise ValueError(f'{parsed.hostname} uses {dict((value, name) for name, value in SERVICES)[known]}. Select that hosting service.')
    if selected == 'github' and len(decoded) != 2:
        raise ValueError('A GitHub project URL must contain exactly an owner and repository, such as https://github.com/example/project.')
    normalized = '/' + '/'.join(quote(part, safe='-._~') for part in decoded)
    return urlunsplit(('https', authority, normalized, '', '')), selected


def settings(value):
    """Validate declarations only. Tokens never belong in saved settings."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError('Git repositories must be a list of repository connection settings.')
    result = []
    seen = set()
    for index, row in enumerate(value, 1):
        if not isinstance(row, dict):
            raise ValueError(f'Repository {index} must contain a project URL and its connection choices.')
        if row.keys() - FIELDS:
            if {'token', 'password', 'access_token'} & row.keys():
                raise ValueError(f'Repository {index}: keep tokens out of settings. Use repository-login on your computer to save the token.')
            raise ValueError(f'Repository {index} accepts only url, forge, mode, branch_prefix and issues.')
        try:
            url, forge = project_url(row.get('url'), row.get('forge'))
            mode = row.get('mode', 'contribute')
            if mode not in ('read', 'contribute'):
                raise ValueError('Choose Read only or Contribute.')
            prefix = row.get('branch_prefix', DEFAULT_PREFIX)
            if not isinstance(prefix, str):
                raise ValueError('The branch prefix for agent instructions must be text, or empty to use ordinary topic branches.')
            if prefix:
                # Git defines the supported branch format; this is naming guidance,
                # not a restriction imposed on the remote Git protocol.
                probe = subprocess.run(['git', 'check-ref-format', '--branch', prefix + 'change'],
                                       capture_output=True, text=True)
                if probe.returncode:
                    raise ValueError('The branch prefix must form a valid Git branch name, such as ai- or agent/.')
            issues = row.get('issues', False)
            if type(issues) is not bool:
                raise ValueError('Create and update issues must be on or off.')
            if issues and mode == 'read':
                raise ValueError('Creating and updating issues changes the repository. Select Contribute, or turn off Create and update issues.')
        except (OSError, ValueError) as error:
            raise ValueError(f'Repository {index}: {error}') from error
        key = url.casefold() if forge == 'github' else url
        if key in seen:
            raise ValueError(f'Repository {url} is listed more than once. Keep one connection with the access you want.')
        seen.add(key)
        result.append({'url': url, 'forge': forge, 'mode': mode, 'branch_prefix': prefix, 'issues': issues})
    return result


def identifier(repository):
    """Bind a route and saved token to an exact service and project URL."""
    url = repository['url'].casefold() if repository['forge'] == 'github' else repository['url']
    return hashlib.sha256(json.dumps([repository['forge'], url]).encode()).hexdigest()


def label(repository):
    parsed = urlsplit(repository['url'])
    return parsed.netloc + unquote(parsed.path)


def api_base(repository):
    parsed = urlsplit(repository['url'])
    if repository['forge'] == 'github':
        return 'https://api.github.com' if parsed.netloc == 'github.com' else f'https://{parsed.netloc}/api/v3'
    return f'https://{parsed.netloc}/api/v4'


def login_command(repository, name='NAME'):
    import shlex
    return 'ai-sandbox-factory repository-login ' + shlex.quote(name) + ' ' + shlex.quote(repository['url'])


def public_connections(config):
    return {identifier(row): dict(row) for row in settings(config.get('repositories'))}


def help_text():
    from pathlib import Path
    return (Path(__file__).parent / 'repository-access.md').read_text(encoding='utf-8')


def find(config, url, *, forge=None):
    """Resolve a saved connection's service, including self-hosted instances."""
    for row in settings(config.get('repositories')):
        if forge is not None and forge != row['forge']:
            continue
        try:
            canonical, _ = project_url(url, row['forge'])
        except ValueError:
            continue
        if canonical == row['url'] or row['forge'] == 'github' and canonical.casefold() == row['url'].casefold():
            return row
    raise ValueError('That project is not configured for this sandbox. Add it in Settings → Connectors → SSH & Git first.')


def help_blocks():
    """Share the packaged guide with the browser using text-only DOM blocks."""
    from markdown_it import MarkdownIt
    result, role = [], None
    for token in MarkdownIt().parse(help_text()):
        if token.type in ('heading_open', 'paragraph_open'):
            role = 'heading' if token.type == 'heading_open' else 'paragraph'
        elif token.type == 'inline' and role:
            parts, links = [], []
            for child in token.children or []:
                if child.type in ('text', 'code_inline'):
                    parts.append(child.content)
                elif child.type in ('softbreak', 'hardbreak'):
                    parts.append('\n')
                elif child.type == 'link_open':
                    links.append(child.attrGet('href'))
                elif child.type == 'link_close' and links:
                    parts.append(' (' + links.pop() + ')')
            text = ''.join(parts)
            result.append({'type':role, 'text':text})
        elif token.type in ('heading_close', 'paragraph_close'):
            role = None
    return result

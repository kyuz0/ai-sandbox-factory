"""Run an explicitly requested APT install in the existing workspace container."""
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from . import job_progress, operation_locks, updating
from .settings_catalog import NETWORK_PATH
from .containers.dev.shared.debian_packages import package_names
from .containers.dev.shared.network_rules import parse_rules


INSTALL = r'''
set -eu
if ! grep -q '^CapBnd:[[:space:]]*0000000000000000$' /proc/self/status ||
   ! grep -q '^NoNewPrivs:[[:space:]]*1$' /proc/self/status; then
    echo 'Factory requires dropped Linux capabilities and no-new-privileges for this install.' >&2
    exit 1
fi
work=$(mktemp -d /tmp/factory-apt.XXXXXX)
trap 'rm -rf -- "$work"' EXIT
export TMPDIR="$work"
mkdir "$work/lists" "$work/archives"
apt_get() {
    apt-get -o APT::Sandbox::User=root -o Dir::State::lists="$work/lists" \
        -o Dir::Cache::archives="$work/archives" "$@"
}
apt_get -o APT::Update::Error-Mode=any update
for package in "$@"; do
    if ! apt-cache -o Dir::State::lists="$work/lists" show --no-all-versions "$package" |
        grep -Fxq "Package: $package"; then
        echo "Package $package is unavailable in the configured APT repositories." >&2
        exit 1
    fi
done
apt_get install -y --no-install-recommends --no-remove -o DPkg::Options::=--force-confold -- "$@"
'''


INSTALL_NOTES = (
    'Package scripts can run as root inside this sandbox.',
    'APT installs the named packages and required dependencies from the configured repositories, and can upgrade installed packages. It cannot remove packages with this operation.',
    'Install only packages you trust. The sandbox stays running.',
    'Installed packages are kept until this container is replaced. Edit the profile to include them in future builds.',
    'A failed or interrupted install can leave some packages installed. Review the diagnostic before retrying.',
)

REQUEST_NOTES = (
    'Package scripts can run as root inside this sandbox.',
    'APT uses the configured repositories and may install dependencies or upgrade existing packages.',
    'The sandbox stays running during installation.',
    'Packages remain until this container is replaced.',
    'A failed install can leave some packages installed.',
)

REPOSITORY_PROBE = r'''
set -eu
work=$(mktemp -d /tmp/factory-apt-review.XXXXXX)
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work/lists/partial"
apt-get -o Dir::State::lists="$work/lists" -o Debug::NoLocking=1 --print-uris update
'''


def preview(packages):
    return {'operation': 'install-system-packages', 'packages': package_names(packages),
            'runtime_effect': 'install', 'notes': list(INSTALL_NOTES), 'completion':'Packages installed.'}


def _exec(config, container, *, root=False):
    result = [config['engine'], 'exec', *(['--user', '0:0'] if root else []), '--workdir', '/']
    # Clear inherited variables before launching even the environment wrapper.
    # In particular, the root process must not load a workspace-supplied library.
    for entry in container['Config'].get('Env') or ():
        key = entry.split('=', 1)[0]
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
            result += ['--env', key + '=']
    return [*result, container['Id'], '/usr/bin/env', '-i',
            'PATH=/usr/sbin:/usr/bin:/sbin:/bin', 'HOME=/tmp', 'TMPDIR=/tmp', 'LC_ALL=C']


def repository_destinations(config, container=None, *, root=False):
    """Ask APT itself for its configured index URIs, without fetching or hooks."""
    from . import sandbox
    container = container or sandbox.inspect(config, sandbox.names(config)[0])
    if not container or not container['State']['Running']:
        raise ValueError('Start the sandbox before reviewing APT repository access.')
    # Print-URIs returns before ListUpdate, its hooks and cache writes. Keep the
    # configured non-root workspace user and never inherit credential-write stdin.
    try:
        result = subprocess.run([*_exec(config, container, root=root), '/bin/sh', '-c', REPOSITORY_PROBE],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30,
            **operation_locks.engine_child(config['name']))
    except subprocess.TimeoutExpired:
        raise ValueError('Reading APT repository destinations timed out. Check the container engine, then review installation again.') from None
    if result.returncode:
        raise ValueError(f'Cannot read APT repository destinations (exit {result.returncode}). '
                         'Check the sandbox’s APT configuration before reviewing installation.')
    destinations = set()
    for line in result.stdout.splitlines():
        if not line.startswith("'"):
            continue  # APT can also print notices, not just URI records.
        try:
            record = re.fullmatch(r"'([^']+)'\s+\S+\s+\d+(?:\s+\S*)?", line)
            if not record:
                raise ValueError('invalid APT URI record')
            uri = urlsplit(record[1])
            if uri.scheme in ('file', 'cdrom'):
                continue
            if uri.scheme not in ('http', 'https'):
                raise ValueError('unsupported repository transport')
            host = uri.hostname
            port = uri.port if uri.port is not None else (443 if uri.scheme == 'https' else 80)
            destinations.update(parse_rules(f'{host}:{port}'))
        except ValueError:
            # Never include repository userinfo, paths or authentication in a review.
            raise ValueError('APT uses a repository that cannot be allowed through the HTTP/HTTPS gateway. '
                             'Configure an HTTP/HTTPS repository with a DNS hostname before installing.') from None
    return [{'host': host, 'port': port} for host, port in sorted(destinations)]


def missing_destinations(config, state, container=None, *, root=False):
    from . import sandbox
    if sandbox.network_mode(config) != 'allowlist':
        return []
    allowed = set(parse_rules((Path(state) / 'allowlist.txt').read_text()))
    return [row for row in repository_destinations(config, container, root=root) if (row['host'], row['port']) not in allowed]


def command(config, container, packages):
    from . import sandbox
    environment = ['HOME=/root', 'DEBIAN_FRONTEND=noninteractive']
    if sandbox.network_mode(config) != 'unrestricted':
        environment += [key + '=' + sandbox.RUNTIME_ENV[key] for key in ('http_proxy', 'https_proxy', 'no_proxy')]
    return [*_exec(config, container, root=True), *environment,
            '/bin/sh', '-c', INSTALL, 'factory-apt', *packages]


def install(config, requested, apply_gate, *, state, pass_fds=(), expected_container=None):
    from . import sandbox

    progress = job_progress.Progress(('Check running sandbox', 'Install packages with APT'))
    with progress.stage('Check running sandbox'):
        packages = package_names(requested)
        container = sandbox.inspect(config, sandbox.names(config)[0])
        if not container or not container['State']['Running']:
            raise ValueError('Start the sandbox, then choose Install system packages again.')
        if expected_container is not None and container['Id'] != expected_container:
            raise ValueError('The running workspace container changed after review. Review its packages again.')
    if not updating.begin_apply(apply_gate):
        return False
    with progress.stage('Install packages with APT'):
        missing = missing_destinations(config, state, container, root=True)
        if missing:
            hosts = ', '.join(f'{row["host"]}:{row["port"]}' for row in missing)
            raise ValueError(f'APT repository access requires approval: {hosts}. '
                             'Review a package request with its network access before installing. No APT installation started.')
        result = sandbox.run(command(config, container, packages), check=False, **({'pass_fds': pass_fds} if pass_fds else {}))
        if result.returncode:
            advice = (f' If the gateway blocked a repository, allow its hostname and port in {NETWORK_PATH} and retry.'
                      if sandbox.network_mode(config) != 'unrestricted' else '')
            raise ValueError(f'APT could not install {", ".join(packages)} (exit {result.returncode}). '
                             f'See the package manager output.{advice}')
    print(f'System packages ready in the running sandbox: {", ".join(packages)}.')
    return True

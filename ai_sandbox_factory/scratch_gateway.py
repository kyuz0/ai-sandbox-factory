"""Compile a credential-free, public-web-only subset of the workspace gateway."""
import json
from pathlib import Path
import subprocess

from . import host_platform, network_groups, operation_locks, sandbox

OWNER = 'io.ai-sandbox-factory.scratch'


def policy(config, state, host_addresses=()):
    unrestricted = sandbox.network_mode(config) == 'unrestricted'
    groups = {} if unrestricted else config.get('website_groups', {})
    rules = [] if unrestricted else sandbox.parse_rules((Path(state) / 'allowlist.txt').read_text())
    public = []
    for host, port in rules:
        address = sandbox.literal_address(host)
        if port not in (80, 443) or host.endswith(('.internal', '.local', '.localhost')) or host == 'localhost':
            continue
        if address and (not address.is_global or address.is_multicast or str(address) in host_addresses):
            continue
        public.append((host, port))
    base = sandbox.squid_config(public, groups).splitlines()
    # Resolve only names which passed the parent's domain/category checks.
    first_allow = next((i for i, line in enumerate(base) if line.startswith('http_access allow')), len(base)-1)
    base[first_allow:first_allow] = [
        'acl scratch_connect method CONNECT', 'acl scratch_http port 80', 'acl scratch_tls port 443',
        'http_access deny scratch_connect !scratch_tls', 'http_access deny !scratch_connect !scratch_http']
    # Literal IP rules are already filtered above and use dst -n. Keep
    # their non-resolving checks before DNS, even for an IP-only policy.
    before_dns = next((i for i, line in enumerate(base)
                       if line.startswith(('http_access allow host_', 'http_access deny category_hosts '))),
                      len(base)-1)
    if not unrestricted and before_dns == len(base)-1:
        return '\n'.join(base + [''])
    guard = ['acl scratch_local dst ' + ' '.join([network_groups.PRIVATE_RANGES, *host_addresses]),
             'http_access deny scratch_local']
    if unrestricted:
        guard.append('http_access allow all')
    return '\n'.join(base[:before_dns] + guard + base[before_dns:] + [''])


def _identity(vm):
    return 'asf-scratch-web-' + vm.generation


def _owned(vm, config):
    engine = config['engine']
    name = _identity(vm)
    found = sandbox.run([engine, 'ps', '-a', '--no-trunc', '--filter', 'name=' + name,
                         '--format', '{{.Names}}'], capture=True)
    if name not in found.stdout.splitlines():
        return None
    data = json.loads(sandbox.run([engine, 'inspect', name], capture=True).stdout)[0]
    if data['Config']['Labels'].get(OWNER) != vm.generation:
        raise ValueError('Refusing to control an unrelated scratch gateway.')
    return data


def close(vm, config):
    if data := _owned(vm, config):
        sandbox.run([config['engine'], 'rm', '-f', data['Id']], capture=True, **operation_locks.engine_child(vm.state.name))
    (vm.run / 'web/proxy.sock').unlink(missing_ok=True)
    (vm.run / 'policy').unlink(missing_ok=True)


def open_web(vm, config):
    from . import image_sources
    engine = config['engine']
    directory = vm.run / 'web'
    directory.mkdir(exist_ok=True, mode=0o700)
    text = policy(config, vm.state, host_platform.scratch_host_addresses())
    rules = vm.run / 'policy'
    if data := _owned(vm, config):
        if (data['State']['Running'] and rules.is_file() and rules.read_text() == text
                and (directory / 'proxy.sock').is_socket()):
            return
        close(vm, config)
    rules.write_text(text)
    image = image_sources.reference(config, 'gateway', 'localhost/pi-sandbox-factory-proxy:1')
    if sandbox.run([engine, 'image', 'inspect', image], capture=True, check=False,
                   stderr=subprocess.DEVNULL).returncode:
        # Unrestricted workspaces may not have needed a gateway yet.
        image = 'localhost/ai-sandbox-factory-scratch-proxy:' + sandbox.tree_digest(sandbox.ROOT / 'containers/proxy')
        sandbox.run([engine, 'build', '-t', image, str(sandbox.ROOT / 'containers/proxy')], capture=True,
                    **operation_locks.engine_child(vm.state.name))
    name = _identity(vm)
    args = [engine, 'run', '-d', '--name', name, '--label', OWNER + '=' + vm.generation,
            '--security-opt=no-new-privileges', '--cap-drop=ALL', '--cap-add=CHOWN',
            '--cap-add=SETUID', '--cap-add=SETGID', '--cap-add=DAC_OVERRIDE',
            '-v', f'{rules}:/etc/squid/sandbox.conf:ro,Z', '-v', f'{directory}:/run/egress:Z']
    if engine == 'podman':
        args.append('--http-proxy=false')
    sandbox.run(operation_locks.daemon_launcher([*args, image]), capture=True,
                **operation_locks.engine_child(vm.state.name))
    sandbox.wait_gateway({'engine': engine}, name)

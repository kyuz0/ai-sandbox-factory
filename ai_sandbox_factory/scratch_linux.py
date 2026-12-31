"""Linux host driver. The local msb CLI owns all hypervisor operations."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time

from . import host_platform, manager_store, operation_locks, scratch_bridge, scratch_policy

IMAGE = Path(__file__).parent / 'containers/scratch'
KEY = 'io.ai-sandbox-factory.scratch'
GATEWAY = 5312
PROXY = 'http://172.17.0.1:3128'


def _run(*cmd, env=None, cwd=None, timeout=None, owner=None):
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                env=env, cwd=cwd, timeout=timeout, errors='replace',
                                **(operation_locks.engine_child(owner) if owner else {}))
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f'{Path(cmd[0]).name} did not confirm completion. Check scratch VM status.') from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-600:]
        raise ValueError(f'{Path(cmd[0]).name} {cmd[1]} failed ({result.returncode}): {detail}')
    return result.stdout.strip()


def _workspace(config, state):
    from . import sandbox
    data = sandbox.inspect(config, sandbox.names(config)[0]) or {}
    if not data.get('State', {}).get('Running'):
        raise ValueError('Start the main sandbox before using the scratch VM.')
    if not any(mount.get('Destination') == '/run/factory-scratch' and not mount['RW']
               and Path(mount['Source']).resolve() == (state / 'scratch-client').resolve()
               for mount in data.get('Mounts', ())):
        raise ValueError('Recreate the main container with this Factory version to install the private scratch SSH link.')
    return data['Id']


class Machine:
    def __init__(self, state, generation):
        self.state = Path(state).resolve()
        self.generation = manager_store.identifier(generation)
        self.name = 'scratch-' + self.generation
        self.root = self.state / 'scratch' / self.generation
        self.client = self.state / 'scratch-client'
        self.run = host_platform.private_runtime_dir() / self.name
        self.home = self.root / 'msb'
        self.cli = host_platform.scratch_cli()
        if not self.cli:
            raise ValueError('Install Microsandbox on the host with pipx install microsandbox==0.8.7 and reopen Factory.')
        self.cli = os.path.abspath(self.cli)
        # Keep the disk under persistent sandbox state. The CLI derives Unix
        # sockets under MSB_HOME, even when the state path is hundreds of bytes.
        self.alias = self.run.parent / ('m-' + self.generation[:24])
        self.env = dict(HOME=str(self.root), PATH='/usr/bin:/bin', MSB_HOME=str(self.alias), MSB_BACKEND='local',
                        XDG_CONFIG_HOME=str(self.root / '.config'), LANG='C.UTF-8')
        self.image = 'localhost/ai-sandbox-factory-scratch:' + hashlib.sha256(
            (IMAGE / 'Dockerfile').read_bytes()).hexdigest()[:16]

    def command(self, *args):
        if not self.home.is_dir():
            raise ValueError('The scratch VM storage directory is missing.')
        try:
            self.alias.symlink_to(self.home, target_is_directory=True)
        except FileExistsError:
            if not self.alias.is_symlink() or self.alias.readlink() != self.home:
                raise ValueError('The scratch VM runtime path is already in use.')
        return [self.cli, *args]

    def msb(self, *args, timeout=None):
        return _run(*self.command(*args), env=self.env, cwd=self.root, timeout=timeout, owner=self.state.name)

    def launch(self, size, *args):
        # Bound host scheduling as well as the guest's advertised CPU count.
        pool = sorted(os.sched_getaffinity(0))
        offset = int(self.generation, 16) % len(pool)
        allowed = (pool[offset:] + pool[:offset])[:size['cpus']]
        command = ['taskset', '--cpu-list', ','.join(map(str, allowed)), *self.command(*args)]
        _run(*operation_locks.daemon_launcher(command), env=self.env, cwd=self.root, owner=self.state.name)

    def guest(self, script, *, background=False):
        return self.msb('exec', '-d' if background else '--no-stdin', self.name, '--', 'sh', '-ec', script)

    def inspect(self):
        data = json.loads(self.msb('inspect', self.name, '--format', 'json'))
        config = data.get('active_config') or data['config']
        network = config['network']
        if (config['labels'].get(KEY) != self.generation or config.get('mounts') or network['ports']
                or network['policy'] != {'default_ingress':'deny', 'default_egress':'deny', 'rules':[]}
                or config.get('vsock', {}).get('routes') != self.routes()):
            raise ValueError('Unexpected scratch VM identity, storage or network. Refusing to use this machine.')
        spec = config['resources']
        size = dict(cpus=spec['cpus'], memory_gib=spec['memory_mib'] // 1024,
                    disk_gib=config['image']['Oci']['root_disk']['size_mib'] // 1024)
        mode = data['status'].lower()
        if mode not in ('running', 'stopped'):
            raise ValueError('Check scratch VM state. Microsandbox reports ' + mode + '.')
        result = dict(state=mode, size=size, ready=False)
        if mode == 'running':
            info = scratch_bridge.request(self.run, 'status')
            result.update(ready=bool(info and (self.client / 'ssh.sock').is_socket()),
                          connected=dict(ports=info['ports'] if info else [],
                                         internet=bool(info and info.get('internet'))))
        return result

    def routes(self):
        sockets = [self.run / 'web/proxy.sock', *(self.run / f'app{i}' for i in range(scratch_policy.MAX_PORTS))]
        return [dict(host_socket=str(path), port=GATEWAY + i, socket_type='stream') for i, path in enumerate(sockets)]

    def allocate(self, size):
        # The local adapter uses only flat root disks. Reserve sparse extents
        # on that exact owned file without mounting a guest filesystem.
        folder = self.home / 'sandboxes' / self.name
        layout = json.loads((folder / 'root-disk.json').read_text())
        layers = layout.get('layers', [])
        if (layout.get('schema') != 'microsandbox.runtime-root-disk/1' or layout.get('layout') != 'flat-root'
                or len(layers) != 1 or layers[0].get('format') != 'raw'):
            raise ValueError('Cannot identify the active flat scratch disk.')
        # Offline growth publishes a new layer without moving the base.
        disk = Path(layers[0]['path']).resolve()
        total = size['disk_gib'] * scratch_policy.GIB
        if (disk.name != 'rootfs.raw' or not disk.is_relative_to(folder)
                or not disk.is_file() or disk.stat().st_size != total):
            raise ValueError('Cannot verify the scratch disk allocation.')
        with disk.open('r+b') as f:
            os.posix_fallocate(f.fileno(), 0, total)
            if os.fstat(f.fileno()).st_blocks * 512 < total:
                raise ValueError('The filesystem could not reserve the scratch disk.')

    def build(self, engine):
        archive = self.root / 'guest.tar'
        try:
            with operation_locks.image_artifact(engine, self.image):
                _run(engine, 'build', '-t', self.image, str(IMAGE), owner=self.state.name)
                _run(engine, 'save', '-o', str(archive), self.image, owner=self.state.name)
            self.msb('image', 'load', '-i', str(archive), '--materialize', 'flat')
        finally:
            archive.unlink(missing_ok=True)

    def keys(self):
        identity = self.root / 'identity'
        _run('ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'scratch', '-f', str(identity))
        self.msb('ssh', 'authorize', '--file', str(identity) + '.pub')
        # Enroll from the host over a fixed stdio channel to this generation.
        # No client, lookup or remote hostname participates in the first pin.
        proxy = shlex.join(self.command('ssh', 'serve', '--stdio', '--user', 'root', self.name))
        _run('ssh', '-F', '/dev/null', '-i', str(identity), '-o', 'IdentitiesOnly=yes',
             '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=accept-new',
             '-o', 'UserKnownHostsFile=known_hosts', '-o', 'GlobalKnownHostsFile=/dev/null',
             '-o', 'ProxyCommand=' + proxy, 'root@scratch', 'test "$(id -u)" = 0',
             env=self.env, cwd=self.root, timeout=30)

    def start_services(self):
        # /run persists in flat guests. Remove only our boot-specific
        # bookkeeping before any new guest service can reuse the old PID.
        self.guest('mkdir -p /work /root/.docker /etc/docker /etc/profile.d; '
                   'rm -f /var/run/docker.pid /var/run/docker/containerd/containerd.pid /run/factory-apps; '
                   'grep -q "127.0.0.2 workspace" /etc/hosts || echo "127.0.0.2 workspace" >> /etc/hosts; '
                   'if [ ! -e /root/.docker/config.json ]; then printf "%s" '
                   + shlex.quote(json.dumps({'proxies': {'default': {'httpProxy': PROXY, 'httpsProxy': PROXY,
                       'noProxy': 'localhost,127.0.0.1,workspace'}}})) + ' > /root/.docker/config.json; fi; '
                   'printf "%s\\n" ' + shlex.quote(f'export http_proxy={PROXY} https_proxy={PROXY} no_proxy=localhost,127.0.0.1,workspace')
                   + ' > /etc/profile.d/factory-proxy.sh')
        self.guest(f'exec env HTTP_PROXY={PROXY} HTTPS_PROXY={PROXY} NO_PROXY=localhost,127.0.0.1 '
                   'dockerd --host=unix:///var/run/docker.sock --storage-driver=overlay2 >/tmp/scratch-docker.log 2>&1',
                   background=True)
        self.guest('for i in $(seq 1 150); do if test -S /var/run/docker.sock && '
                   'timeout 2 docker info >/dev/null 2>&1; then docker compose version; exit; fi; '
                   'sleep 0.2; done; echo "Docker did not start in the guest." >&2; exit 1')
        self.guest(f'exec socat TCP4-LISTEN:3128,bind=172.17.0.1,reuseaddr,fork VSOCK-CONNECT:2:{GATEWAY}',
                   background=True)
        self.guest('for i in $(seq 1 50); do grep -qi ":0C38 .* 0A " /proc/net/tcp && exit 0; sleep .1; done; exit 1')

    def open_ssh(self, workspace):
        info = scratch_bridge.request(self.run, 'status')
        if info and info['workspace'] != workspace:
            self.close_ssh()
            info = None
        preview = self.client / 'preview.new'
        shutil.copyfile(Path(__file__).with_name('scratch_preview.py'), preview)
        preview.chmod(0o755)
        preview.replace(self.client / 'preview')
        if info:
            return
        for filename in ('identity', 'known_hosts'):
            shutil.copyfile(self.root / filename, self.client / filename)
            (self.client / filename).chmod(0o600)
        (self.client / 'config').write_text(
            'Host scratch\n  HostName scratch\n  User root\n  BatchMode yes\n  IdentityAgent none\n'
            '  IdentityFile /run/factory-scratch/identity\n  IdentitiesOnly yes\n'
            '  UserKnownHostsFile /run/factory-scratch/known_hosts\n  StrictHostKeyChecking yes\n'
            '  ForwardAgent no\n  ClearAllForwardings yes\n  ForwardX11 no\n'
            '  ProxyCommand socat - UNIX-CONNECT:/run/factory-scratch/ssh.sock\nHost *\n')
        proc = subprocess.Popen(host_platform.python_command('ai_sandbox_factory.scratch_bridge', str(self.state),
                                 self.generation, workspace), cwd=self.root, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        host_platform.reap_background(proc)
        for _ in range(100):
            if proc.poll() is not None:
                break
            if scratch_bridge.request(self.run, 'status'):
                return
            time.sleep(.05)
        raise ValueError('Cannot establish the private scratch SSH relay.')

    def close_ssh(self):
        if scratch_bridge.request(self.run, 'stop'):
            for _ in range(100):
                if not (self.run / 'control').exists():
                    break
                time.sleep(.02)
        for filename in ('config', 'identity', 'known_hosts', 'ssh.sock', 'preview'):
            (self.client / filename).unlink(missing_ok=True)

    def services(self, ports, internet):
        # Revoke the host targets first. Guest root has no authority over the
        # listener-to-workspace mapping, even if it changes its own relays.
        if scratch_bridge.request(self.run, 'services') is None:
            raise ValueError('The scratch VM relay is unavailable.')
        self.guest('if [ -f /run/factory-apps ]; then while read -r pid; do '
                   'case "$pid" in ""|*[!0-9]*) continue;; esac; '
                   'if [ "$(cat /proc/$pid/comm 2>/dev/null)" = socat ]; then kill "$pid" || true; fi; '
                   'done </run/factory-apps; fi; : > /run/factory-apps')
        for index, port in enumerate(ports):
            self.guest(f'socat TCP4-LISTEN:{port},bind=127.0.0.2,reuseaddr,fork '
                       f'VSOCK-CONNECT:2:{GATEWAY+index+1} >/dev/null 2>&1 & '
                       'echo $! >>/run/factory-apps; wait', background=True)
            self.guest('for i in $(seq 1 50); do '
                       f'grep -qi "0200007F:{port:04X} .* 0A " /proc/net/tcp && '
                       'kill -0 "$(tail -1 /run/factory-apps)" && exit 0; sleep .1; done; exit 1')
        info = scratch_bridge.request(self.run, 'services-web' if internet else 'services', ports)
        if not info or info.get('ports') != ports:
            raise ValueError('The scratch VM relay did not confirm the requested workspace services.')


class Microsandbox:
    def ssh_target(self, state, config, generation, network):
        # The running relay already owns the msb executable. The terminal
        # connecting to it need not have the manager's PATH.
        workspace = _workspace(config, state)
        run = host_platform.private_runtime_dir() / ('scratch-' + manager_store.identifier(generation))
        info = scratch_bridge.request(run, 'status')
        if not info or not (state / 'scratch-client/ssh.sock').is_socket():
            raise ValueError('Start the scratch VM and wait for SSH to be ready before connecting.')
        if info['workspace'] != workspace or any(info.get(k) != v for k, v in network.items()):
            raise ValueError('The scratch VM connections have changed. Stop and start the VM to restore them.')
        return workspace

    def capacity(self):
        return host_platform.linux_scratch_capacity()

    def free_disk_bytes(self, state):
        return shutil.disk_usage(state).free

    def host_addresses(self):
        """Public interface addresses must also be out of bounds to the guest."""
        interfaces = json.loads(_run('ip', '-j', 'address', 'show'))
        addresses = {ipaddress.ip_address(row['local']) for iface in interfaces
                     for row in iface.get('addr_info', []) if 'local' in row}
        return sorted(str(a) for a in addresses if a.is_global)

    def doctor(self, *, probe):
        issues = []
        if not os.access('/dev/kvm', os.R_OK | os.W_OK):
            issues.append('Enable KVM and grant your account read and write access to /dev/kvm.')
        for tool, package in (('ip', 'iproute2'), ('taskset', 'util-linux'),
                              ('ssh', 'OpenSSH client'), ('ssh-keygen', 'OpenSSH client')):
            if not shutil.which(tool):
                issues.append(f'Install {package} for {tool}.')
        if probe:
            cpu, memory, _ = self.capacity()
            if not cpu or not memory:
                issues.append('Cannot read host CPU or memory capacity. Check /proc and cgroup access.')
            elif cpu < 2 or memory < 8:
                issues.append('Provide at least two CPUs and 8 GiB of host memory.')
        cli = host_platform.scratch_cli()
        if not cli or not Path(cli).is_file() or not os.access(cli, os.X_OK):
            issues.append('Install Microsandbox with pipx install microsandbox==0.8.7 and reopen Factory.')
        elif probe:
            try:
                version = _run(cli, '--version', timeout=5)
            except (OSError, ValueError, subprocess.SubprocessError):
                issues.append('Check that msb --version runs and reports msb 0.8.7.')
            else:
                if version != 'msb 0.8.7':
                    issues.append('Select Microsandbox 0.8.7 on PATH and check msb --version.')
        return issues

    def inspect(self, state, generation):
        return Machine(state, generation).inspect()

    def prepare(self, state, config, generation, size):
        _workspace(config, state)
        vm = Machine(state, generation)
        if not os.access('/dev/kvm', os.R_OK | os.W_OK):
            raise ValueError('Scratch VMs need read and write access to /dev/kvm on this host.')
        vm.root.mkdir(mode=0o700)
        vm.home.mkdir(mode=0o700)
        if vm.msb('--version') != 'msb 0.8.7':
            raise ValueError('Install Microsandbox 0.8.7 on this host before creating a scratch VM.')
        vm.build(config['engine'])

    def boot(self, state, config, generation, size, network, *, fresh):
        _workspace(config, state)
        vm = Machine(state, generation)
        manager_store.private_directory(vm.run)
        (vm.run / 'web').mkdir(mode=0o700, exist_ok=True)
        if fresh:
            args = ['create', '--name', vm.name, '--net', 'none', '--user', 'root', '--pull', 'never',
                    '--cpus', str(size['cpus']), '--memory', f"{size['memory_gib']}G",
                    '--root-disk', f"flat:{size['disk_gib']}G", '--label', KEY + '=' + generation]
            for key, value in (('http_proxy', PROXY), ('https_proxy', PROXY), ('no_proxy', 'localhost,127.0.0.1,workspace')):
                args.extend(['--env', key + '=' + value, '--env', key.upper() + '=' + value])
            for route in vm.routes():
                args.extend(['--vsock', f"{route['host_socket']}:{route['port']}"])
            vm.launch(size, *args, vm.image)
        else:
            if vm.inspect()['state'] != 'stopped':
                raise ValueError('Check current VM state before starting.')
            vm.launch(size, 'start', vm.name)
        try:
            info = vm.inspect()
            if info['size'] != size or info['state'] != 'running':
                raise ValueError('The guest did not start with the reviewed limits.')
            vm.allocate(size)
            if fresh:
                vm.keys()
            vm.start_services()
            if not fresh:
                self.connect(state, config, generation, network)
        except Exception:
            self.stop(state, generation)
            raise

    def connect(self, state, config, generation, network):
        vm = Machine(state, generation)
        workspace = _workspace(config, state)
        if network['internet']:
            from . import sandbox
            gateway = sandbox.inspect(config, sandbox.names(config)[1])
            if not gateway or not gateway['State']['Running']:
                raise ValueError('Start the sandbox gateway before enabling VM web access.')
            sandbox.restore_local_policy(config, state, gateway)
            _run(config['engine'], 'exec', gateway['Id'], 'bash', '-c',
                 f'echo >/dev/tcp/127.0.0.1/{scratch_policy.WEB_PORT}', owner=state.name)
        vm.open_ssh(workspace)
        try:
            vm.services(network['ports'], network['internet'])
        except Exception:
            self.disconnect(state, generation)
            raise

    def disconnect(self, state, generation):
        vm = Machine(state, generation)
        scratch_bridge.request(vm.run, 'services')

    def stop(self, state, generation):
        vm = Machine(state, generation)
        info = vm.inspect()
        # Shut down the guest first so even older relays see SSH hang up.
        if info['state'] == 'running':
            vm.msb('stop', vm.name)
            if vm.inspect()['state'] != 'stopped':
                raise ValueError('The scratch VM did not confirm shutdown.')
        vm.close_ssh()

    def remove(self, state, generation, *, staged=False):
        if staged and not (state / 'scratch' / manager_store.identifier(generation)).exists():
            return
        vm = Machine(state, generation)
        if vm.root.resolve() != vm.root:
            raise ValueError('Invalid scratch VM storage directory.')
        if (vm.home / 'sandboxes' / vm.name).exists():
            if vm.inspect()['state'] == 'running':
                self.stop(state, generation)
            vm.msb('remove', vm.name)
        elif not staged:
            raise ValueError('The scratch VM disk is missing. Check state before removing it.')
        shutil.rmtree(vm.root)
        if vm.alias.is_symlink() and vm.alias.readlink() == vm.home:
            vm.alias.unlink(missing_ok=True)
        if vm.run.exists():
            shutil.rmtree(vm.run)

    def removed(self, state, generation):
        root = state / 'scratch' / manager_store.identifier(generation)
        if root.resolve() != root.absolute():
            raise ValueError('Invalid scratch VM storage directory.')
        return not (root / 'msb/sandboxes' / ('scratch-' + generation)).exists()

    def resize(self, state, generation, size):
        vm = Machine(state, generation)
        before = vm.inspect()
        if before['state'] != 'stopped':
            raise ValueError('Stop the scratch VM before changing its size.')
        flags = {'cpus': '--cpus', 'memory_gib': '--memory', 'disk_gib': '--root-disk'}
        changes = []
        for key, flag in flags.items():
            if size[key] != before['size'][key]:
                changes.extend([flag, str(size[key]) + ('' if key == 'cpus' else 'G')])
        if changes:
            vm.msb('modify', vm.name, *changes, '--next-start')
        if vm.inspect()['size'] != size:
            raise ValueError('Microsandbox did not confirm the requested size.')
        vm.allocate(size)

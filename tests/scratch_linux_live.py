"""Exercise an installed Factory and an actual disposable Linux scratch VM."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import pty
import secrets
import select
import shutil
import subprocess
import tempfile
import time


@contextmanager
def active_ssh(cli, state, name, env, *, command=None):
    """Hold an actual terminal open through the operation, including its review."""
    master, slave = pty.openpty()
    try:
        with subprocess.Popen(command or [cli, '--state-dir', str(state), 'scratch', 'ssh', name],
                              env=env, cwd=state.parent, stdin=slave, stdout=slave, stderr=slave) as client:
            try:
                os.write(master, b"echo session-$(id -u)-connected\n")
                data = b''
                deadline = time.monotonic() + 60
                while b'session-0-connected' not in data:
                    assert select.select([master], [], [], max(0, deadline - time.monotonic()))[0], data
                    data += os.read(master, 4096)
                yield client
                client.wait(timeout=30)
            finally:
                if client.poll() is None:
                    client.terminate()
    finally:
        os.close(slave)
        os.close(master)


WEB = """example.com:80
example.com:443
cdn.alpinelinux.org:443
dl-cdn.alpinelinux.org:443
"""

BUILD = """set -eu
test "$(id -u)" = 0
test ! -e /dev/kvm
test ! -e /workspace/host-only
test ! -e /run/factory-scratch/identity
test ! -e /run/podman/podman.sock
docker compose version
curl -fsS --max-time 20 https://example.com | grep -qi 'Example Domain'
test "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 http://denied.invalid)" = 403
if curl --noproxy '*' -fsS --max-time 6 http://example.com; then exit 1; fi
apk add --no-cache jq
curl -fsS --max-time 25 https://registry.npmjs.org/is-number/latest | jq -e '.name=="is-number"'
docker pull busybox:1.37
cd /work
echo keep > retained
cat > Dockerfile <<'EOF'
FROM busybox:1.37
RUN echo scratch-build-ok >/built
EOF
cat > compose.yaml <<'EOF'
services:
  web:
    build: .
    command: ["nc", "-lk", "-p", "8080", "-e", "/bin/cat", "/built"]
  check:
    image: busybox:1.37
    command: ["nc", "-w", "6", "web", "8080"]
EOF
docker compose up --build -d web
docker compose run -T --rm --no-deps check | grep -Fx scratch-build-ok
docker compose down
docker run --rm busybox:1.37 wget -qO- -T 10 http://example.com | grep -qi 'Example Domain'
"""


def check(cli):
    name = 'scratch-' + secrets.token_hex(6)
    root = Path(tempfile.mkdtemp(prefix='factory-' + name + '-', dir='/var/tmp'))
    print('Private test folder', root, flush=True)
    state = root / 'state'
    workspace = root / 'workspace'
    workspace.mkdir()
    marker = workspace / 'host-only'
    marker.write_text(name)
    allow = root / 'web.txt'
    allow.write_text(WEB)
    options = root / 'options.json'
    options.write_text(json.dumps({'website_groups': ['dev-docker', 'dev-npmjs']}))
    env = dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'packages'))
    env.pop('PYTHONPATH', None)

    def run(*args, script='', capture=False):
        result = subprocess.run([cli, '--state-dir', str(state), *args], input=script, text=True, cwd=root,
                                env=env, stdout=subprocess.PIPE if capture else None, check=True)
        return result.stdout

    def vm(action, *args):
        data = json.loads(run('scratch', action, name, *args, '--json', capture=True))
        if 'review' in data:
            data = vm('apply', '--review', data['review'])
        print(action, data['state'], data['size'], flush=True)
        return data

    def guest(script):
        run('exec', name, 'ssh', 'scratch', 'sh -se', script=script)

    run('create', name, '--engine', 'podman', '--profile', 'base', '--workspace', str(workspace),
        '--image-source', 'local', '--no-browser', '--no-subagents', '--scratch-lifecycle', 'none')
    for enabled in ('off', 'on'):
        assert vm('configure', '--enabled', enabled)['policy']['enabled'] == (enabled == 'on')
        assert json.loads(run('show', name, '--section', 'containers', '--json', capture=True)) == []
    run('build', name)
    run('up', name)
    run('delete', name)
    assert not (state / name).exists() and marker.read_text() == name

    policy = dict(cpus=1, memory_gib=2, disk_gib=12, ports=[3000])
    run('create', name, '--engine', 'podman', '--profile', 'base', '--workspace', str(workspace),
        '--image-source', 'local', '--allowlist', str(allow), '--options-file', str(options), '--no-browser', '--no-subagents',
        '--scratch-vm', json.dumps(policy), '--start')
    assert vm('status')['state'] == 'absent'
    assert vm('create')['ready']
    row, = json.loads(run('scratch', 'list', '--json', capture=True))
    assert row['name'] == name and row['ready'] and row['size']['cpus'] == 1
    guest(BUILD)
    assert not vm('network', '--internet', 'off')['internet']
    guest('if curl -sf --max-time 8 http://example.com; then exit 1; fi')
    run('exec', name, 'sh', '-se', script="""
test ! -e /dev/kvm
test ! -S /var/run/docker.sock
mkdir -p /tmp/offline
echo approved > /tmp/offline/result
python3 -m http.server 3000 --bind 127.0.0.1 --directory /tmp/offline >/dev/null 2>&1 &
pid=$!
trap 'kill "$pid"' EXIT
ssh scratch 'curl -fsS --retry 4 --retry-connrefused --max-time 10 http://workspace:3000/result' | grep -Fx approved
scp -O /tmp/offline/result scratch:/work/transfer
""")
    assert vm('network', '--internet', 'gateway')['internet']
    guest('curl -fsS --max-time 20 https://example.com | grep -qi "Example Domain"')
    assert not vm('network', '--internet', 'off')['internet']
    guest('docker run --name preview-web -d -p 127.0.0.1:8080:80 busybox:1.37 sh -c "echo preview-ok >/index.html; exec httpd -f -h /"')
    run('exec', name, 'sh', '-se', script="""
if /run/factory-scratch/preview 99999; then exit 1; fi
if /run/factory-scratch/preview 18081; then exit 1; fi
url=$(/run/factory-scratch/preview 8080)
case "$url" in http://127.0.0.1:*/) ;; *) exit 1;; esac
curl -fsS --max-time 10 "$url" | grep -Fx preview-ok
echo "$url" >/tmp/preview-url
""")
    with active_ssh(cli, state, name, env):
        run('down', name)
    assert vm('status')['state'] == 'stopped'
    run('up', name)
    assert vm('status')['state'] == 'stopped'
    assert vm('resize', '--disk-gib', '13')['size']['disk_gib'] == 13
    assert vm('start')['ready']
    guest('grep -Fx keep /work/retained; grep -Fx approved /work/transfer; jq --version; '
          'test "$(cat /sys/block/vda/size)" = 27262976')
    guest('docker start preview-web >/dev/null')
    run('exec', name, 'sh', '-se', script="""
url=$(/run/factory-scratch/preview 8080)
curl -fsS --max-time 10 "$url" | grep -Fx preview-ok
echo "$url" >/tmp/preview-url
""")
    with active_ssh(cli, state, name, env):
        assert not vm('reset')['internet']
    guest('test ! -e /work/retained; docker info >/dev/null')
    run('exec', name, 'sh', '-se', script="""
port=$(cut -d: -f3 /tmp/preview-url | tr -d /)
if timeout 3 bash -c "echo >/dev/tcp/127.0.0.1/$port"; then exit 1; fi
""")
    with active_ssh(cli, state, name, env):
        assert vm('delete')['state'] == 'absent'
    run('delete', name)
    assert not (state / name).exists() and marker.read_text() == name
    shutil.rmtree(root)
    print('Scratch VM workflow passed.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', required=True, type=Path)
    check(parser.parse_args().cli.absolute())

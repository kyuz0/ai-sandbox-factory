"""Exercise an installed Factory and an actual disposable Linux scratch VM."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile


WEB = """example.com:80
example.com:443
auth.docker.io:443
registry-1.docker.io:443
production.cloudflare.docker.com:443
production.cloudfront.docker.com:443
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

    policy = dict(cpus=1, memory_gib=2, disk_gib=12, ports=[3000])
    run('create', name, '--engine', 'podman', '--profile', 'base', '--workspace', str(workspace),
        '--image-source', 'local', '--allowlist', str(allow), '--no-browser', '--no-subagents',
        '--scratch-vm', json.dumps(policy), '--start')
    assert vm('status')['state'] == 'absent'
    assert vm('create')['ready']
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
    run('down', name)
    assert vm('status')['state'] == 'stopped'
    run('up', name)
    assert vm('status')['state'] == 'stopped'
    assert vm('resize', '--disk-gib', '13')['size']['disk_gib'] == 13
    assert vm('start')['ready']
    guest('grep -Fx keep /work/retained; grep -Fx approved /work/transfer; jq --version; '
          'test "$(cat /sys/block/vda/size)" = 27262976')
    assert not vm('reset')['internet']
    guest('test ! -e /work/retained; docker info >/dev/null')
    assert vm('delete')['state'] == 'absent'
    run('delete', name)
    assert not (state / name).exists() and marker.read_text() == name
    shutil.rmtree(root)
    print('Scratch VM workflow passed.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', required=True, type=Path)
    check(parser.parse_args().cli.absolute())

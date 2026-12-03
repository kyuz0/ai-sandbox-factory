"""Production receiver in an isolated engine, with synthetic request identities."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
from unittest.mock import patch

from ai_sandbox_factory import image_sources, operation_locks, request_access
from ai_sandbox_factory.connectors import runtime as companions
from ai_sandbox_factory.containers.dev.shared import request_contract as contract
from ai_sandbox_factory.sandbox_options import write_json

ROOT = Path(__file__).resolve().parents[1]
CLIENT = '''
import json,socket,sys
value=json.loads(sys.argv[1])
with socket.socket(socket.AF_UNIX) as channel:
 channel.connect('/socket/api.sock')
 channel.sendall((json.dumps(value)+'\\n').encode())
 with channel.makefile('rb') as stream: print(stream.readline().decode().strip())
'''


def run(argv, **kw):
    result = subprocess.run(argv, text=True, capture_output=True, **kw)
    if result.returncode:
        raise RuntimeError(f'{argv[:4]} exited {result.returncode}: {result.stderr or result.stdout}')
    return result.stdout.strip()


def remove(argv):
    result = subprocess.run(argv, text=True, capture_output=True)
    if result.returncode and not any(word in result.stderr.lower() for word in ('no such', 'does not exist', 'not known')):
        raise RuntimeError(f'Cannot clean disposable request fixture {argv[1:]}: {result.stderr or result.stdout}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-image', required=True, help='Locally cached Factory connector image')
    parser.add_argument('--engine', default='podman', choices=('podman', 'docker'))
    parser.add_argument('--installed',action='store_true',help='Use the exact supplied receiver image without overlaying checkout files')
    args = parser.parse_args()
    engine = args.engine
    fixture = 'localhost/factory-requests-fixture:' + secrets.token_hex(12)
    if args.installed:
        fixture=args.base_image
    config = {'name': 'receiver-fixture', 'engine': engine,
              'uid': 1000 if engine == 'podman' else os.getuid(),
              'gid': 1000 if engine == 'podman' else os.getgid()}
    with tempfile.TemporaryDirectory(prefix='factory-request-receiver-') as temporary, ExitStack() as cleanup:
        root = Path(temporary)
        build = root / 'build'
        build.mkdir()
        for source in (ROOT / 'ai_sandbox_factory/connectors/companion').glob('*.py'):
            shutil.copyfile(source, build / source.name)
        for source in (ROOT / 'ai_sandbox_factory/containers/dev/shared').glob('*.py'):
            shutil.copyfile(source, build / source.name)
        (build / 'Dockerfile').write_text(f'FROM {args.base_image}\nCOPY *.py /app/\n')
        if not args.installed:
            cleanup.callback(remove, [engine, 'image', 'rm', fixture])
            run([engine, 'build', '--network=none', '--pull=never', '-t', fixture, str(build)])
        state_root = root / 'state'
        state = state_root / config['name']
        state.mkdir(parents=True)
        write_json(state / 'config.json', config)
        instance, token = secrets.token_hex(16), secrets.token_urlsafe(32)
        enrollment = {'version': 1, 'name': config['name'], 'root': request_access.identity(config, state_root),
                      'instance': instance, 'token': token}
        request_access._write(request_access.directory(state) / 'enrollment.json', enrollment)
        lock_root = root / 'locks'
        lock_root.mkdir()
        worker, public, private = request_access.names(config, state_root)
        cleanup.callback(remove, [engine, 'volume', 'rm', private, public])
        cleanup.callback(remove, [engine, 'rm', '-f', worker])
        with patch.object(companions, 'build', return_value=fixture), \
             patch.object(operation_locks, 'private_runtime_dir', return_value=lock_root):
            request_access.ensure(config, state_root)
            registered = {'operation': 'register', 'instance': instance,
                          'token_hash': hashlib.sha256(token.encode()).hexdigest(), 'capabilities': list(contract.INTENTS)}
            request_access.control(config, state_root, registered)
            def client(action, body=None, *, secret=token, uid=65532):
                argv = request_access._run_isolated(config, '--rm', '--network=none', '--cap-drop=ALL',
                    '--security-opt=no-new-privileges', '--read-only', '--user', str(uid),
                    *(['--userns=keep-id:uid=1000,gid=1000'] if engine == 'podman' else []),
                    '-v', public + ':/socket:ro,z', '--entrypoint=python3', fixture, '-B', '-c', CLIENT,
                    json.dumps({'version': 1, 'token': secret, 'action': action, 'body': {} if body is None else body}))
                return json.loads(run(argv))
            assert client('schema')['ok']
            assert client('status', uid=1000)['result']['state'] == 'none'
            submitted = client('submit', {'version': 1, 'intent': {'type': contract.SEARCH, 'enabled': True},
                                           'reason': 'Synthetic task needs documentation search.'})
            assert submitted['ok'], submitted
            request_id = submitted['result']['id']
            assert not client('status', secret=secrets.token_urlsafe(32))['ok']
            assert not client('claim', {'id': request_id})['ok']
            probe = "import socket; s=socket.socket(socket.AF_UNIX); s.connect('\\0pi-factory-settings-request-control')"
            denied = subprocess.run(request_access._run_isolated(config, '--rm', '--network=none', '--cap-drop=ALL',
                '--security-opt=no-new-privileges', '--read-only', '--entrypoint=python3', fixture, '-B', '-c', probe),
                capture_output=True, text=True)
            assert denied.returncode and 'Connection refused' in denied.stderr, denied.stderr
            watched = subprocess.Popen([engine, 'exec', '-i', worker, 'python3', '-B', '/app/request_receive.py', '--watch'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                # The watch has an initial snapshot; no mutation is needed.
                import selectors
                with selectors.DefaultSelector() as selected:
                    selected.register(watched.stdout, selectors.EVENT_READ)
                    assert selected.select(30), 'Private watch did not become ready'
                assert json.loads(watched.stdout.readline())['ok']
                watched.stdin.close()
                assert watched.wait(timeout=30) == 0, watched.stderr.read()
            finally:
                if watched.poll() is None:
                    watched.kill()
                    watched.wait(timeout=30)
                watched.stdout.close()
                watched.stderr.close()
            run([engine, 'restart', worker])
            request_access.control(config, state_root, {'operation': 'list'}, starting=True)
            assert client('status')['result']['id'] == request_id
            request_access.disable(config, state)
            assert not client('status')['ok']
            request_access.control(config, state_root, registered)
            assert client('status')['result']['state'] == 'pending'
            peer = state_root / 'second-fixture'
            peer.mkdir()
            peer_config = {**config, 'name': peer.name}
            write_json(peer / 'config.json', peer_config)
            peer_identity = {**enrollment, 'name': peer.name, 'instance': secrets.token_hex(16), 'token': secrets.token_urlsafe(32)}
            request_access._write(request_access.directory(peer) / 'enrollment.json', peer_identity)
            request_access.control(config, state_root, {**registered, 'instance': peer_identity['instance'],
                'token_hash': hashlib.sha256(peer_identity['token'].encode()).hexdigest()})
            prior=json.loads(run([engine,'inspect',worker]))[0]['Id']
            original_recipe=image_sources.recipe
            ready=request_access._ready
            failures=[True]
            def fail_replacement_once(*arguments):
                if failures:
                    failures.pop()
                    raise ValueError('Synthetic replacement readiness failure')
                return ready(*arguments)
            def replacement_recipe(configuration,role):
                value=original_recipe(configuration,role)
                return hashlib.sha256(('next fixture '+value).encode()).hexdigest() if role=='connector' else value
            with patch.object(image_sources,'recipe',side_effect=replacement_recipe):
                with patch.object(request_access,'_ready',side_effect=fail_replacement_once):
                    try:
                        request_access.ensure(config,state_root)
                    except ValueError as error:
                        assert 'Synthetic replacement readiness failure' in str(error),error
                    else:
                        raise AssertionError('Receiver replacement ignored its readiness failure')
                assert json.loads(run([engine,'inspect',worker]))[0]['Id']==prior
                assert client('status')['result']['id']==request_id
                assert client('status',secret=peer_identity['token'])['result']['state']=='none'
                request_access.ensure(config,state_root)
                assert json.loads(run([engine,'inspect',worker]))[0]['Id']!=prior
                assert client('status')['result']['id']==request_id
                assert client('status',secret=peer_identity['token'])['result']['state']=='none'
            print('PASS shared receiver replacement failure restores its original container, pending request and sibling access; a fresh retry preserves the ledger.',flush=True)
            run([engine, 'stop', worker])
            request_access.forget(config, state)
            assert not client('status')['ok']
            # A fresh process can start the receiver with no frontend or readiness
            # reader attached. The persisted revocation remains in force.
            run([engine, 'restart', worker])
            request_access.control(config, state_root, {'operation': 'list'}, starting=True)
            assert not client('status')['ok']
            shutil.rmtree(state)  # Production deletion removes the whole saved state.
            run([engine, 'stop', worker])
            request_access.forget(peer_config, peer)
            absent = subprocess.run([engine, 'container', 'inspect', worker], capture_output=True, text=True)
            assert absent.returncode and 'no such' in absent.stderr.lower(), absent.stderr
        print('PASS: production receiver; read-only multi-UID socket, token/private-control isolation, watcher ownership, restart persistence and revocation.')


if __name__ == '__main__':
    main()

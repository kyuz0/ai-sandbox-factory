"""Controlled synthetic effect inside the real web lifecycle supervisor."""
from pathlib import Path
import json
import os
import sys
import subprocess
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import manager_lifecycle, manager_store, operation_locks, operations


def models():
    from ai_sandbox_factory import hosted_models, manager_models, sandbox
    root = Path(sys.argv[2])
    store = manager_store.Store(root)
    job = store.get('jobs', sys.argv[3])
    model = store.get('reviews', job['review'])['plan']['model']
    actual_run = subprocess.run
    def engine(command, **kwargs):
        if command[:3] != ['podman', 'exec', '-i']:
            raise ValueError('The fixture permits only its exact model engine RPC.')
        descriptors = kwargs.get('pass_fds', ())
        if len(descriptors) != 1 or operation_locks._HANDOFF in kwargs.get('env', {}):
            raise ValueError('The engine RPC did not retain ownership without Factory reentry authority.')
        return actual_run([sys.executable, str(Path(__file__).resolve()), 'model-engine', str(root), str(descriptors[0])], **kwargs)
    def current(service, name):
        return {'provider': model['provider'], 'model': model['id']} if (root / 'native-model-write').exists() else {'provider': 'previous-provider', 'model': 'previous-model'}
    with patch.object(operation_locks, 'private_runtime_dir', return_value=root / 'locks'), \
            patch.object(operations.Service, 'local_models', autospec=True, return_value={'models': [model]}), \
            patch.object(operations.Service, 'current_model', autospec=True, side_effect=current), \
            patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
            patch.object(hosted_models.subprocess, 'run', side_effect=engine):
        sys.argv = [sys.argv[0], *sys.argv[2:]]
        manager_models.main()


def model_engine():
    root, fd = Path(sys.argv[2]), int(sys.argv[3])
    request = json.load(sys.stdin)
    assert request['action'] == 'select'
    assert operation_locks._HANDOFF not in os.environ and operation_locks._inherited is None
    os.fstat(fd)
    (root / 'engine-pid').write_text(str(os.getpid()))
    (root / 'engine-entered').touch()
    with (root / 'engine-release.fifo').open('rb', buffering=0) as gate:
        assert gate.read(1) == b'1'
    (root / 'native-model-write').touch()
    try:
        print(json.dumps({'provider': request['provider'], 'model': request['model']}), flush=True)
    except BrokenPipeError:
        # The test deliberately killed the supervisor waiting for this reply.
        os._exit(0)


def connection():
    from ai_sandbox_factory import inference, manager_connections, sandbox
    from ai_sandbox_factory.sandbox_options import write_json
    root = Path(sys.argv[2])
    store = manager_store.Store(root)
    job = store.get('jobs', sys.argv[3])
    state = root / job['name']
    (state / 'inference').mkdir(mode=0o700, exist_ok=True)
    actual_run = subprocess.run
    def engine(command, **kwargs):
        if command[:3] != ['podman', 'exec', '-i']:
            raise ValueError('The fixture permits only its exact credential engine RPC.')
        descriptors = kwargs.get('pass_fds', ())
        if len(descriptors) != 2 or operation_locks._HANDOFF in kwargs.get('env', {}):
            raise ValueError('The credential engine did not retain both host locks without Factory authority.')
        return actual_run([sys.executable, str(Path(__file__).resolve()), 'connection-engine', str(root),
                           *map(str, descriptors)], **kwargs)
    def save(service, name, value):
        config = service.config(name)
        inference.credentials(config, state, {'id': value['provider'], 'credentials': {'key': value['key']}})
        config['hosted_connections'] = {value['provider']: {}}
        write_json(state / 'config.json', config)
    def status(service, name):
        return {'configured': ['openrouter'] if (root / 'credential-effect').exists() else [], 'assignments': {}}
    with patch.object(operation_locks, 'private_runtime_dir', return_value=root / 'locks'), \
            patch.object(manager_connections, 'companion_running', return_value=False), \
            patch.object(operations.Service, 'hosted_save', autospec=True, side_effect=save), \
            patch.object(operations.Service, 'provider_key_status', autospec=True, side_effect=status), \
            patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
            patch.object(inference.subprocess, 'run', side_effect=engine):
        sys.argv = [sys.argv[0], *sys.argv[2:]]
        manager_connections.main()


def connection_engine():
    root = Path(sys.argv[2])
    request = json.load(sys.stdin)
    assert request['id'] == 'openrouter' and request['credentials']['key']
    assert operation_locks._HANDOFF not in os.environ and operation_locks._inherited is None
    for fd in sys.argv[3:]:
        os.fstat(int(fd))
    (root / 'credential-entered').touch()
    with (root / 'credential-release.fifo').open('rb', buffering=0) as gate:
        assert gate.read(1) == b'1'
    (root / 'credential-effect').touch()
    try:
        print(json.dumps({'configured': ['openrouter']}), flush=True)
    except BrokenPipeError:
        os._exit(0)


def main():
    root, key, _ = sys.argv[1:]
    root = Path(root)
    store = manager_store.Store(root)
    job = store.get('jobs', key)
    review = store.get('reviews', job['review'])
    def run(service, command, log):
        if (root / 'spawn-leaf').exists():
            child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'leaf', str(root)],
                stdin=subprocess.DEVNULL, **operation_locks.factory_child(job['name']))
            if child.wait():
                raise ValueError('Synthetic lifecycle child did not finish')
            return
        with (root / 'mutations').open('a') as record:
            record.write(command[0] + '\n')
        (root / 'entered').touch()
        with (root / 'release.fifo').open('rb', buffering=0) as gate:
            if gate.read(1) != b'1':
                raise ValueError('Synthetic lifecycle gate was not released')
    with patch('ai_sandbox_factory.operation_locks.private_runtime_dir', return_value=root / 'locks'), \
            patch.object(manager_lifecycle, 'containers', return_value=review['plan']['containers']), \
            patch.object(operations.Service, 'run', autospec=True, side_effect=run):
        manager_lifecycle.main()


if __name__ == '__main__':
    if sys.argv[1] == 'connection':
        connection()
    elif sys.argv[1] == 'connection-engine':
        connection_engine()
    elif sys.argv[1] == 'models':
        models()
    elif sys.argv[1] == 'model-engine':
        model_engine()
    elif sys.argv[1] == 'leaf':
        root = Path(sys.argv[2])
        with patch.object(operation_locks, 'private_runtime_dir', return_value=root / 'locks'), \
                operation_locks.sandbox('example', 'finish the synthetic child for'):
            (root / 'entered').touch()
            with (root / 'release.fifo').open('rb', buffering=0) as gate:
                if gate.read(1) != b'1':
                    raise ValueError('Synthetic child gate was not released')
            (root / 'leaf-completed').touch()
    else:
        main()

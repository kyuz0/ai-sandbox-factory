"""Controlled synthetic effect inside the real web lifecycle supervisor."""
from pathlib import Path
import sys
import subprocess
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import manager_lifecycle, manager_store, operation_locks, operations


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
    if sys.argv[1] == 'leaf':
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

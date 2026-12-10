"""Synthetic engine leaf beneath the real web and creation supervisors."""
import json
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import creation, host_platform, job_progress, manager_creation, operation_locks, operations
from ai_sandbox_factory.sandbox_options import write_json


def main():
    root = Path(sys.argv[2])
    original = host_platform.python_command
    def command(module, *args):
        return [sys.executable, str(Path(__file__).resolve()), 'leaf'] if module == 'ai_sandbox_factory.creation' else original(module, *args)
    def delete(service, args, log):
        if args != ['delete', 'new-example']:
            raise ValueError('The fixture only deletes its exact synthetic creation attempt.')
        shutil.rmtree(service.state / args[1])
    # Keep the real reservation, subprocess communication, process-group stop,
    # cleanup policy, job admission and terminal publication in the path.
    with patch.object(operation_locks, 'private_runtime_dir', return_value=root / 'locks'), \
            patch.object(operations.Service, 'check_creation', return_value=creation.ResourceConflicts('podman', None, (), ())), \
            patch.object(operations.Service, 'run', autospec=True, side_effect=delete), \
            patch.object(host_platform, 'python_command', side_effect=command):
        sys.argv = [sys.argv[0], *sys.argv[2:]]
        manager_creation.main()


def leaf():
    value = json.load(sys.stdin)
    root = Path(value['state'])
    draft = value['draft']
    if value.get('key'):
        if value['key'] != {'openai': 'synthetic-search-credential'}:
            raise ValueError('The search-key fixture received different private input.')
        (root / 'search-key-received').touch()
    state = root / draft['name']
    with patch.object(operation_locks, 'private_runtime_dir', return_value=root / 'locks'), \
            operation_locks.sandbox(draft['name'], 'finish synthetic creation for'):
        creation.reserved(state, value['token'])
        write_json(state / 'config.json', {'name': draft['name'], 'workspace': draft['workspace']})
        (state / creation.READY).write_text(value['token'])
        (root / 'leaf-pid').write_text(str(os.getpid()))
        progress = job_progress.Progress(['Synthetic container readiness'], path=value['progress_path'])
        with progress.stage('Synthetic container readiness'):
            (root / 'entered').touch()
            with (root / 'release.fifo').open('rb', buffering=0) as gate:
                if gate.read(1) != b'1':
                    raise ValueError('The synthetic creation gate was not released.')
        (root / 'leaf-completed').touch()


if __name__ == '__main__':
    leaf() if sys.argv[1] == 'leaf' else main()

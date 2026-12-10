"""Finite child-process boundaries for synthetic workstation-default fixtures."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import creation_defaults, operation_locks, operations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--action', choices=('save', 'recover', 'read', 'probe'), default='save')
    parser.add_argument('--stop-after', choices=('journal', 'keys', 'settings', 'before-commit', 'commit'))
    parser.add_argument('--gate', action='store_true')
    args = parser.parse_args()
    os.environ['XDG_CONFIG_HOME'] = str(args.root / 'config')
    runtime = args.root / 'runtime'
    runtime.mkdir(exist_ok=True, mode=0o700)
    operation_locks.private_runtime_dir = lambda: runtime
    if args.action == 'probe':
        try:
            creation_defaults._bytes(args.root / 'probe')
        except ValueError:
            print('rejected')
            return
        raise AssertionError('unsafe private file was read')
    paths = creation_defaults._locations()
    journal = creation_defaults._journal(paths)
    original_publish = creation_defaults._publish
    original_remove = creation_defaults._remove
    def publish(path, raw):
        original_publish(path, raw)
        milestone = ('journal' if path == journal else 'keys' if path == paths[1] else 'settings')
        if args.stop_after == milestone:
            os._exit(73)
        if args.gate and path == paths[1]:
            print('keys-published', flush=True)
            if sys.stdin.readline() != 'continue\n':
                raise AssertionError('writer gate was not released')
    def remove(path):
        if path == journal and args.stop_after == 'before-commit':
            os._exit(73)
        original_remove(path)
        if path == journal and args.stop_after == 'commit':
            os._exit(73)
    creation_defaults._publish = publish
    creation_defaults._remove = remove
    if args.action == 'save':
        operations.save_defaults_with_search({'memory': '12g'},
            {'enabled': True, 'providers': {'brave': {}}}, {'brave': 'synthetic-replacement'})
        print('saved')
    else:
        saved = operations.load_defaults()
        keys = operations.default_search_keys(saved['options']['web_access'])
        print(json.dumps({'memory': saved['memory'], 'keys': keys}))


if __name__ == '__main__':
    main()

"""Synthetic mutation boundary around the real detached web/settings workers."""
from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import browser_shell, host_platform, manager_jobs, operations, request_access, settings_requests, runtime_context, settings_batch, settings_plan
from ai_sandbox_factory.sandbox_options import write_json


def main():
    role, *arguments = sys.argv[1:]
    state = Path(arguments[1] if role in ('worker', 'settle') else arguments[0])
    root = state.parent
    original = host_platform.python_command
    def command(module, *args):
        if module == 'ai_sandbox_factory.settings_batch':
            return [sys.executable, str(Path(__file__).resolve()), 'batch', *args]
        if module == 'ai_sandbox_factory.settings_requests':
            return [sys.executable, str(Path(__file__).resolve()), 'settle', *args]
        return original(module, *args)
    actual_publish = manager_jobs.publish
    def publish(store, key, value, **kwargs):
        if role == 'batch' and value['status'] == 'succeeded' and (root / 'pause-terminal').exists():
            (root / 'terminal-local-ready').write_text(str(os.getpid()))
            with (root / 'terminal-release.fifo').open('rb', buffering=0) as gate:
                gate.read(1)
        return actual_publish(store, key, value, **kwargs)
    def apply(config, current, plan, **kwargs):
        (root / 'batch-entered').write_text(str(os.getpid()))
        with (root / 'release.fifo').open('rb', buffering=0) as gate:
            if gate.read(1) != b'1':
                raise ValueError('Synthetic effect gate was not released')
        changes = plan['changes']
        write_json(current / 'config.json', {**config, **{key: value for key, value in changes.items() if key in ('memory', 'options')}})
        if 'allowlist' in changes:
            (current / 'allowlist.txt').write_text(changes['allowlist'])
    with ExitStack() as resources, patch('ai_sandbox_factory.operation_locks.private_runtime_dir', return_value=root / 'locks'), \
            patch.object(host_platform, 'python_command', side_effect=command), \
            patch.object(manager_jobs, 'publish', side_effect=publish), \
            patch.object(operations.Service, 'preview_settings', side_effect=lambda name, changes: {
                'revision': settings_plan.revision(state), 'notes': [], 'runtime_effect': 'none'}), \
            patch.object(settings_batch, 'apply_configuration', side_effect=apply), \
            patch.object(runtime_context, 'applied', side_effect=lambda *args, **kwargs: nullcontext()):
        if (root / 'receiver.sqlite').is_file():
            from ai_sandbox_factory.connectors.companion.request_broker import Receiver
            from ai_sandbox_factory.connectors.companion.request_store import Store
            store = Store(root / 'receiver.sqlite')
            resources.callback(store.close)
            receiver = Receiver(store)
            resources.enter_context(patch.object(request_access, 'control', side_effect=lambda config, selected, frame, **kwargs: receiver.control(frame)))
        sys.argv = [sys.argv[0], *arguments]
        if role == 'settle':
            with (root / 'settle-calls').open('a') as count:
                count.write('1\n')
            settings_requests.finish(state, json.loads(arguments[2]), strict=True)
        elif role == 'worker':
            (root / 'worker.pid').write_text(str(os.getpid()))
            browser_shell.main()
        else:
            raise SystemExit(settings_batch.main())


if __name__ == '__main__':
    main()

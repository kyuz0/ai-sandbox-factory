"""Synthetic engine boundary for real detached worker/supervisor handoff tests."""
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import operation_locks
operation_locks.private_runtime_dir = lambda: Path(os.environ['FACTORY_REQUEST_TEST_LOCKS'])
HERE = Path(__file__).resolve()


def main():
    mode, *argv = sys.argv[1:]
    state = Path(os.environ['FACTORY_REQUEST_TEST_STATE'])
    if mode == 'runner':
        from ai_sandbox_factory import browser_shell, settings_jobs
        settings_jobs.command = lambda state, *args: [sys.executable, str(HERE), 'supervisor', '--state-dir', str(state.parent), *args]
        real_command = browser_shell.host_platform.python_command
        browser_shell.host_platform.python_command = lambda module,*args: (
            [sys.executable,str(HERE),'settler',*args[1:]] if module == 'ai_sandbox_factory.settings_requests'
            else real_command(module,*args))
        sys.argv = ['browser_shell', 'apply', *argv]
        browser_shell.main()
        return
    if mode == 'settler':
        from ai_sandbox_factory import settings_requests
        settings_requests.finish(Path(argv[0]), json.loads(argv[1]))
        return
    from ai_sandbox_factory import cli, operations, sandbox
    (state / (mode + '.pid')).write_text(str(os.getpid()))
    if mode == 'supervisor':
        operations.Service.command = lambda service, *args: [sys.executable, str(HERE), 'worker', '--state-dir', str(service.state), *args]
    elif mode == 'worker':
        original = sandbox.apply_settings
        def update(config, location, changes, **kw):
            (state / 'worker.ready').write_text('ready')
            while not (state / 'worker.release').exists():
                time.sleep(.02)
            original(config, location, changes, **kw)
            (state / 'worker.finished').write_text('finished')
        sandbox.apply_settings = update
        sandbox.inspect = lambda config, name: None  # No live engine or user sandbox.
    else:
        raise ValueError(f'Unknown fixture mode {mode!r}')
    sys.argv = ['ai-sandbox-factory', *argv]
    cli.main()


if __name__ == '__main__':
    main()

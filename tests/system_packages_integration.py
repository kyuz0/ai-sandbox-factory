"""Check live APT installs in a disposable Factory sandbox with rootless Podman."""
import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ai_sandbox_factory import runtime_context, sandbox
from ai_sandbox_factory.sandbox_tui import Service
from ai_sandbox_factory.updating import Update


def main(agent, *, browser_output=None):
    with TemporaryDirectory(prefix='factory-live-apt-test-') as directory:
        root = Path(directory)
        workspace = root / 'project'
        workspace.mkdir()
        env = root / 'env'
        env.write_text('APT_CONFIG=/workspace/untrusted-apt.conf\n')
        (workspace / 'untrusted-apt.conf').write_text('This is not valid APT configuration.\n')
        service = Service(root / 'state')
        name = 'live-apt-' + uuid4().hex[:10]
        output, progress = [], []

        def log(line):
            output.append(line)
            print(line, flush=True)

        def run(*args):
            service.run(list(args), log)

        def install(package, expected_error=None):
            args = ['install-system-packages', name, package]
            output.clear()
            progress.clear()
            try:
                service.run_update(args, log, Update(progress=lambda *step: progress.append(step)))
            except ValueError as error:
                assert expected_error, str(error)
                assert 'Step 2 of 2' in str(error), str(error)
                assert any(expected_error in line for line in output), output[-20:]
                assert not any('Traceback' in line for line in output), output[-20:]
            else:
                assert not expected_error, f'Installation of {package} should have failed'
            assert progress[-1] == (2, 2, 'Install packages with APT'), progress

        run('create', name, '--engine', 'podman', '--workspace', str(workspace), '--no-browser',
            '--primary-agent', agent, '--primary-auth', 'login', '--env-file', str(env))
        terminal = None
        try:
            if agent != 'pi':
                run('build', name)
            service.start(name, log)
            config = service.config(name)
            container = sandbox.names(config)[0]
            old = sandbox.inspect(config, container)

            def check(*command):
                return subprocess.check_output(['podman', 'exec', container, *command], text=True).strip()

            terminal = subprocess.Popen(['podman', 'exec', '-i', container, 'bash', '-c',
                'printf "ready\\n"; read -r message; printf "%s\\n" "$message"'], text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            assert terminal.stdout.readline().strip() == 'ready'
            install('hello', 'allow its hostname and port')
            assert sandbox.inspect(config, container)['Id'] == old['Id']
            allow = root / 'allowlist.txt'
            allow.write_text('deb.debian.org:80\ndeb.debian.org:443\n')
            run('network', name, '--allowlist', str(allow))
            missing = 'factory-fixture-missing-package-0137'
            install(missing, f'Package {missing} is unavailable')
            if browser_output is None:
                install('hello')
            else:
                from ai_sandbox_factory import manager
                from browser_manager_packages import workflow
                url = manager.start(service.state)
                try:
                    workflow(url, name, browser_output)
                finally:
                    manager.stop(service.state)
            assert check('/usr/bin/hello') == 'Hello, world!'
            assert check('id', '-u') == '1000'
            status = check('cat', '/proc/self/status')
            assert 'NoNewPrivs:\t1' in status and 'CapEff:\t0000000000000000' in status
            current = sandbox.inspect(config, container)
            assert current['Id'] == old['Id'] and current['State']['StartedAt'] == old['State']['StartedAt']
            assert terminal.communicate('same session\n')[0].strip() == 'same session'
            if agent == 'pi':
                # Pi's installed turn hook owns current security guidance; AGENTS.md
                # intentionally retains only the initial profile instructions.
                guidance = check('node', '--input-type=module', '-e', '''
                    import { readFileSync } from 'node:fs';
                    import systemPrompt from '/opt/sandbox/system-prompt.mjs';
                    const settings = JSON.parse(readFileSync('/home/node/.pi/agent/settings.json', 'utf8'));
                    if (!settings.extensions.includes('/opt/sandbox/system-prompt.mjs'))
                        throw new Error('Current guidance hook is not registered');
                    const handlers = {};
                    systemPrompt({on: (name, handler) => { handlers[name] = handler; }, appendEntry: () => {}});
                    const result = handlers.before_agent_start({systemPrompt: 'Fixture'},
                        {sessionManager: {getBranch: () => []}});
                    if (!result?.systemPrompt) throw new Error('Current guidance hook returned no prompt');
                    process.stdout.write(result.systemPrompt);
                ''')
            else:
                guidance = check('cat', '/run/primary-runtime/context.md')
            assert runtime_context.REFERENCE in guidance
            assert 'Actions → Install system packages…' in guidance
            assert 'Actions → Install system packages…' in check('cat', runtime_context.REFERENCE)
            run('down', name)
            service.start(name, log)
            assert check('/usr/bin/hello') == 'Hello, world!'
            assert sandbox.inspect(config, container)['Id'] == old['Id']
            print(f'PASS {agent}: blocked repo, missing package, live install, preserved session and stop/start.')
        finally:
            if terminal and terminal.poll() is None:
                terminal.communicate('finish\n')
            run('delete', name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--agent', choices=('pi', 'codex', 'claude', 'agy'), default='pi')
    parser.add_argument('--browser-output', type=Path, help='Install the permitted package through the packaged browser manager.')
    args = parser.parse_args()
    main(args.agent, browser_output=args.browser_output)

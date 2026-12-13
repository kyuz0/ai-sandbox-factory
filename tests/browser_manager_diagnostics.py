"""Packaged troubleshooting with native engine logs and owned cancellation.

Creates only its own saved sandbox and two short-lived labelled containers from
an explicitly supplied local image. No model, sign-in or sandbox build is used.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
import signal
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from manager_geometry import stub_application_update
import httpx
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_application, manager_diagnostics, sandbox


def run(*args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, **kwargs)
    if result.returncode:
        raise AssertionError(f'{args[0]} exited {result.returncode}: {result.stderr or result.stdout}')
    return result.stdout.strip()


def check(image, output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    errors = []
    with tempfile.TemporaryDirectory(prefix='factory-manager-diagnostics-') as temporary:
        root = Path(temporary)
        state_root, workspace = root / 'state', root / 'workspace'
        workspace.mkdir()
        sentinel = workspace / 'user.txt'
        sentinel.write_text('Keep fixture work.')
        name = 'manager-logs-' + secrets.token_hex(4)
        run(sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root), 'create', name,
            '--primary-agent', 'codex', '--primary-auth', 'login', '--profile', 'base', '--workspace', str(workspace),
            '--engine', 'podman', '--network', 'unrestricted', '--editor', 'cli', '--no-browser', '--json', cwd=ROOT)
        config = json.loads((state_root / name / 'config.json').read_text())
        primary = sandbox.names(config)[0]
        peer = primary + '-diagnostic-peer'
        names = [primary, peer]
        running = False
        def stop():
            nonlocal running
            if running:
                manager.stop(state_root)
                running = False
        try:
            for container, marker in zip(names, ['primary log marker', 'peer log marker']):
                run('podman', 'run', '--detach', '--pull=never', '--name', container, '--label', f'{sandbox.LABEL}={name}',
                    '--entrypoint', '/bin/sh', image, '-c', f'printf "{marker}\\n"; printf "stderr marker\\n" >&2')
                run('podman', 'wait', container)
            url = manager.start(state_root)
            running = True
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        page = browser.new_page(viewport={'width': 1536, 'height': 1024}, reduced_motion='reduce')
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        console_errors = []
                        page.on('console', lambda message: console_errors.append(message.text) if message.type == 'error' else None)
                        stub_application_update(page)
                        page.goto(url)
                        expect(page).to_have_title('AI Sandbox Factory')
                        navigation = page.get_by_role('navigation', name='Main navigation')
                        row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                        row.get_by_label(f'More actions for {name}', exact=True).click()
                        page.get_by_role('menuitem', name='Troubleshooting', exact=True).click()
                        expect(page.get_by_role('heading', name='Troubleshooting', exact=True)).to_be_visible()
                        panel = page.get_by_role('tabpanel')
                        containers = panel.get_by_role('table', name='Sandbox containers')
                        expect(containers.get_by_role('button', name='Main agent sandbox, view details', exact=True)).to_be_visible()
                        expect(containers.get_by_text(primary, exact=True)).to_be_visible()
                        expect(containers.get_by_text(peer, exact=True)).to_be_visible()
                        page.screenshot(path=str(output / 'containers-desktop.png'), full_page=True)
                        page.get_by_role('tab', name='Containers', exact=True).focus()
                        page.keyboard.press('ArrowRight')
                        expect(page.get_by_role('tab', name='Logs', exact=True)).to_be_focused()
                        page.keyboard.press('Enter')
                        page.get_by_label('Container', exact=True).select_option(primary)
                        with page.expect_response(lambda reply: reply.url.endswith('/logs')) as response:
                            page.get_by_role('button', name='Read logs', exact=True).click()
                        assert response.value.status == 200, response.value.text()
                        native = response.value.json()
                        assert native['container_id'] == run('podman', 'inspect', '--format', '{{.Id}}', primary)
                        expect(page.get_by_role('region', name='Container log output')).to_contain_text('primary log marker')
                        expect(page.get_by_role('region', name='Container log output')).to_contain_text('stderr marker')
                        # Ignore one abort in the synthetic transport and deliver
                        # its stale success after a newer real result is visible.
                        page.evaluate("""(native) => {
                            window.fixtureFetch = window.fetch;
                            window.fixtureAborts = 0;
                            window.fixtureHeld = false;
                            window.fixtureConsumed = false;
                            window.fetch = (url, options) => {
                                if (String(url).endsWith('/logs') && !window.fixtureHeld) {
                                    window.fixtureHeld = true;
                                    options.signal.addEventListener('abort', () => { window.fixtureAborts += 1; });
                                    return new Promise(resolve => {
                                        window.fixtureReply = () => {
                                            const response = new Response(JSON.stringify({...native,output:'STALE OUTPUT'}), {status:200});
                                            const text = response.text.bind(response);
                                            response.text = async () => {
                                                const value = await text();
                                                window.fixtureConsumed = true;
                                                return value;
                                            };
                                            resolve(response);
                                        };
                                    });
                                }
                                return window.fixtureFetch(url, options);
                            };
                        }""", native)
                        page.get_by_role('button', name='Read logs', exact=True).click()
                        page.wait_for_function('window.fixtureHeld === true')
                        page.get_by_label('Container', exact=True).select_option(peer)
                        page.get_by_role('button', name='Read logs', exact=True).click()
                        expect(page.get_by_role('region', name='Container log output')).to_contain_text('peer log marker')
                        page.evaluate("""() => { window.fixtureReply(); }""")
                        page.wait_for_function('window.fixtureConsumed === true')
                        page.evaluate("""async () => { await new Promise(resolve => requestAnimationFrame(resolve)); await new Promise(resolve => requestAnimationFrame(resolve)); }""")
                        assert page.evaluate('window.fixtureAborts') == 1
                        expect(page.get_by_role('region', name='Container log output')).to_contain_text('peer log marker')
                        expect(page.get_by_text('STALE OUTPUT', exact=True)).to_have_count(0)
                        page.evaluate("""() => { window.fetch = window.fixtureFetch; delete window.fixtureFetch; delete window.fixtureReply; }""")
                        page.get_by_label('Recent log lines', exact=True).fill('20')
                        page.get_by_role('tab', name='Profile', exact=True).click()
                        expect(panel.get_by_role('heading', name='Profile guide', exact=True)).to_be_visible()
                        page.get_by_role('tab', name='Alerts', exact=True).click()
                        expect(panel).to_contain_text('No alerts were reported')
                        page.get_by_role('tab', name='Logs', exact=True).click()
                        expect(page.get_by_label('Recent log lines', exact=True)).to_have_value('20')
                        # Removed containers fail without reading a same-name peer.
                        run('podman', 'rm', peer)
                        with page.expect_response(lambda reply: reply.url.endswith('/logs')) as missing:
                            page.get_by_role('button', name='Read logs', exact=True).click()
                        assert missing.value.status == 409, missing.value.text()
                        expect(page.get_by_role('alert')).to_contain_text('no longer owned')
                        page.get_by_role('button', name='Refresh details', exact=True).click()
                        expect(page.get_by_label('Container', exact=True).locator('option')).to_have_count(1)
                        page.get_by_role('button', name='Read logs', exact=True).click()
                        expect(page.get_by_role('region', name='Container log output')).to_contain_text('primary log marker')
                        page.set_viewport_size({'width': 390, 'height': 844})
                        button = page.get_by_role('button', name='Read logs', exact=True)
                        button.scroll_into_view_if_needed()
                        rect = button.bounding_box()
                        assert rect and rect['width'] > 0 and rect['height'] > 0
                        assert page.get_by_role('heading', name='Troubleshooting', exact=True).evaluate("""heading => {
                            const range = document.createRange();
                            range.selectNodeContents(heading);
                            return range.getClientRects().length === 1;
                        }"""), 'The narrow title broke inside its word'
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        page.screenshot(path=str(output / 'logs-narrow.png'), full_page=True)
                        page.get_by_role('tab', name='Profile', exact=True).click()
                        expect(panel.get_by_role('heading', name='Profile guide', exact=True)).to_be_visible()
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        page.screenshot(path=str(output / 'profile-narrow.png'), full_page=True)
                        navigation.get_by_role('button', name='Jobs', exact=True).click()
                        expect(page.get_by_role('heading', name='Jobs', exact=True)).to_be_visible()
                        assert not errors, errors
                        unexpected = [text for text in console_errors if '409' not in text]
                        assert not unexpected, unexpected
                    except BaseException:
                        (output / 'failure-dom.txt').write_text(page.locator('body').inner_text())
                        page.screenshot(path=str(output / 'failure.png'), full_page=True)
                        raise
                    finally:
                        browser.close()
            finally:
                stop()
            app = manager_application.Application(state_root)
            try:
                command, target = manager_diagnostics.log_target(app, name,
                    {'instance': app.settings(name)['instance'], 'container': primary, 'tail': 100})
            finally:
                app.close()
            run('podman', 'rm', primary)
            replacement = run('podman', 'run', '--detach', '--pull=never', '--name', primary, '--label', f'{sandbox.LABEL}={name}',
                '--entrypoint', '/bin/sh', image, '-c', 'printf "replacement log marker\\n"')
            run('podman', 'wait', primary)
            assert replacement != target['container_id']
            removed = subprocess.run(command, capture_output=True, text=True)
            assert removed.returncode != 0, 'The previous container ID incorrectly read its same-name replacement'
            assert 'replacement log marker' not in removed.stdout
            # Only this controller gets a synthetic engine-log stall. Its lookup
            # and all other engine commands still go to the real local engine.
            executable = shutil.which('podman')
            shim = root / 'bin'
            shim.mkdir()
            marker = root / 'blocked-reader'
            script = (f'#!{sys.executable}\nimport os,sys,time\n'
                      "if len(sys.argv)>1 and sys.argv[1]=='logs':\n"
                      f' open({str(marker)!r},"w").write(str(os.getpid()))\n'
                      ' while True: time.sleep(1)\n'
                      f'os.execv({executable!r}, [{executable!r}, *sys.argv[1:]])\n')
            (shim / 'podman').write_text(script)
            (shim / 'podman').chmod(0o755)
            for mode in ('control', 'SIGTERM'):
                marker.unlink(missing_ok=True)
                handles = []
                original = subprocess.Popen
                def spawn(*args, **kwargs):
                    process = original(*args, **kwargs)
                    handles.append(process)
                    return process
                with patch.dict(os.environ, {'PATH': str(shim) + os.pathsep + os.environ['PATH']}), \
                        patch.object(manager.subprocess, 'Popen', side_effect=spawn):
                    url = manager.start(state_root)
                    running = True
                assert len(handles) == 1
                origin = url.split('/#')[0]
                with httpx.Client(base_url=origin, headers={'Origin': origin}, timeout=30) as client:
                    paired = client.post('/api/pair', json={'code': urlsplit(url).fragment.removeprefix('pair=')}).json()
                    client.headers.update({'Authorization': 'Bearer ' + paired['token'], 'X-Factory-Build': paired['build']})
                    info = client.get(f'/api/sandboxes/{name}/diagnostics')
                    assert info.status_code == 200, info.text
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        pending = executor.submit(client.post, f'/api/sandboxes/{name}/logs',
                            json={'instance': info.json()['instance'], 'container': primary, 'tail': 100})
                        deadline = time.monotonic() + 15
                        while not marker.exists():
                            assert not pending.done() and time.monotonic() < deadline, f'{mode}: log reader did not reach its controlled engine stall'
                            time.sleep(.01)
                        pid = int(marker.read_text())
                        if mode == 'control':
                            stop()
                        else:
                            os.kill(handles[0].pid, signal.SIGTERM)
                            handles[0].wait(20)
                            running = False
                        stopped = pending.result(15)
                        assert stopped.status_code == 409, stopped.text
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            pass
                        else:
                            raise AssertionError(f'{mode}: manager left its engine log reader running')
                assert 'Exception in ASGI application' not in (state_root / '.manager' / 'server.log').read_text()
            assert sentinel.read_text() == 'Keep fixture work.'
            result = {'status': 'passed', 'flows': ['native container roles', 'full engine ID log read',
                'stderr output', 'stale success ignored and request aborted', 'typed line count retained across tabs',
                'profile guide and alerts', 'removed container failure and refresh retry', 'narrow layout',
                'old container ID cannot read a same-name replacement',
                'real web stop and SIGTERM cancel and reap an active engine reader'], 'model_calls': 0,
                'console_errors': errors, 'expected_transport_errors': console_errors}
        finally:
            stop()
            for container in names:
                subprocess.run(['podman', 'rm', '--force', container], capture_output=True, text=True)
                exists = subprocess.run(['podman', 'container', 'exists', container], capture_output=True, text=True)
                assert exists.returncode == 1, f'Fixture container cleanup was not verified: {container}: {exists.stderr}'
    report.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    check(args.image, args.output.resolve())

"""Browser approval through the installed helper, receiver and real APT worker.

Owns one disposable workspace container and its request companion. Uses an
existing prepared image; no models, credentials or user sandboxes are involved.
"""
from contextlib import ExitStack
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, sandbox, settings_requests, operations
from frostpi_settings_requests import prepare


def engine(*args, **kwargs):
    result = subprocess.run(['podman', *args], text=True, capture_output=True, **kwargs)
    if result.returncode:
        raise AssertionError(f'Podman {args[0]} exited {result.returncode}: {result.stderr or result.stdout}')
    return result.stdout.strip()


def check(image, output, *, restricted=False):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'runtime-result.json'
    report.unlink(missing_ok=True)
    engine('image', 'exists', image)
    with tempfile.TemporaryDirectory(prefix='factory-manager-runtime-') as temporary, ExitStack() as resources:
        root = Path(temporary)
        (root / 'workspace').mkdir()
        (root / 'runtime-config').mkdir()
        sentinel = root / 'workspace/user-work.txt'
        sentinel.write_text('Keep synthetic user work.\n')
        container = sandbox.RESOURCE_PREFIX + 'manager-runtime-' + uuid.uuid4().hex[:10]
        def cli(*args):
            value = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(root / 'state'), *args],
                                   cwd=ROOT, text=True, capture_output=True)
            with (output / 'cli.log').open('a') as log:
                log.write(value.stdout + value.stderr)
            assert value.returncode == 0, value.stderr or value.stdout
            return value.stdout
        if restricted:
            name = container.removeprefix(sandbox.RESOURCE_PREFIX)
            policy = root / 'policy.txt'
            policy.write_text('# Keep the existing project rule.\ndocs.python.org:443\n')
            providers = root / 'providers.json'
            providers.write_text('{}')
            cli('create', name, '--profile', 'base', '--workspace', str(root / 'workspace'),
                '--engine', 'podman', '--network', 'allowlist', '--allowlist', str(policy),
                '--providers-file', str(providers), '--editor', 'cli', '--no-browser', '--json')
            state = root / 'state' / name
            config = json.loads((state / 'config.json').read_text())
            sandbox.write_json(state / 'config.json', {**config, 'image_refs': {**config.get('image_refs', {}), 'workspace': image}})
            resources.callback(cli, 'delete', name)
            cli('up', name)
        else:
            state, mounts = prepare(root, image, resources, container)
        # ExitStack removes the workspace before the companion's enrollment and
        # volumes. Register before run so failed launches also receive cleanup.
        if not restricted:
            resources.callback(engine, 'rm', '-f', '--ignore', '-t', '2', container)
            engine('run', '-d', '--pull=never', '--name', container,
            '--label', sandbox.LABEL + '=' + state.name,
            '--userns=keep-id:uid=1000,gid=1000', '--user', '1000:1000',
            '--cap-drop=ALL', '--security-opt=no-new-privileges', '--security-opt=label=disable',
            '-v', f'{root / "workspace"}:/workspace:rw',
            '-v', f'{root / "runtime-config"}:/opt/pi-security/config:ro',
            *mounts, '--entrypoint=sleep', image, 'infinity')
        def inside(*args, **kwargs):
            return engine('exec', '-i', container, *args, **kwargs)
        original = engine('inspect', '--format', '{{.Id}}', container)
        inside('test', '!', '-x', '/usr/bin/hello')
        if restricted:
            # Confirm the actual gateway rejects the repository before review.
            blocked = inside('python3', '-I', '-c', '''
import urllib.request, urllib.error
try:
    urllib.request.urlopen('http://deb.debian.org/debian/dists/trixie/InRelease', timeout=20)
except urllib.error.HTTPError as error:
    assert error.code == 403, error
    print('repository blocked')
else:
    raise AssertionError('Repository unexpectedly allowed before review')
''')
            assert blocked == 'repository blocked', blocked
        request = json.loads(inside('sandbox-request', 'submit', '--stdin', input=json.dumps({
            'version': 1, 'intent': {'type': 'install_system_packages', 'packages': ['hello']},
            'reason': 'Install the synthetic integration fixture executable.'})))
        url = manager.start(state.parent)
        resources.callback(manager.stop, state.parent)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(url)
                page.get_by_role('button', name='Requests', exact=False).click()
                page.get_by_role('button', name='Review request', exact=True).click()
                expect(page.get_by_role('heading', name='Requested changes', exact=True)).to_be_visible()
                expect(page.get_by_text('hello', exact=True)).to_be_visible()
                if restricted:
                    expect(page.get_by_text('Allowed destinations', exact=True)).to_be_visible()
                    expect(page.get_by_text('Allow deb.debian.org:80', exact=True)).to_be_visible()
                    # Rejection must leave both the real gateway and package alone.
                    pending = settings_requests.Requests(operations.Service(state.parent))
                    pending.reject(state.name, request['id'])
                    assert 'deb.debian.org' not in (state / 'allowlist.txt').read_text()
                    inside('test', '!', '-x', '/usr/bin/hello')
                    request = json.loads(inside('sandbox-request', 'submit', '--stdin', input=json.dumps({
                        'version': 2, 'changes': [{'type': 'install_system_packages', 'packages': ['hello']}],
                        'reason': 'Install the actual restricted-network fixture command.'})))
                    page.reload()
                    page.get_by_role('button', name='Requests', exact=False).click()
                    page.get_by_role('button', name='Review request', exact=True).click()
                    expect(page.get_by_text('Allow deb.debian.org:80', exact=True)).to_be_visible()
                    for width in (1440, 834, 390):
                        page.set_viewport_size({'width': width, 'height': 1000})
                        approve = page.get_by_role('button', name='Approve changes', exact=True)
                        approve.scroll_into_view_if_needed()
                        from browser_geometry import visible_box
                        box = visible_box(approve)
                        assert box['x'] >= 0 and box['x'] + box['width'] <= width, box
                        page.screenshot(path=str(output / f'apt-network-review-{width}.png'))
                    page.set_viewport_size({'width': 1440, 'height': 1000})
                with page.expect_response(lambda response: response.url.endswith('/request-decision')) as admitted:
                    approve = page.get_by_role('button', name='Approve changes' if restricted else 'Approve installation', exact=True)
                    approve.focus()
                    approve.press('Space')
                assert admitted.value.status == 200, admitted.value.text()
                job = admitted.value.json()
                card = page.locator(f'[data-job-id="{job["id"]}"]')
                card.get_by_role('button', name='View details').click()
                details = page.locator(f'[data-job-details="{job["id"]}"]')
                # Inspect both terminal outcomes so a real APT failure reports
                # its saved diagnostic immediately instead of a success timeout.
                deadline = time.monotonic() + 600
                while True:
                    receipt = details.inner_text()
                    outcome = details.locator('.job-detail-meta .job-status').get_attribute('data-status')
                    assert outcome not in ('failed', 'uncertain', 'cancelled') and 'not confirmed' not in receipt, receipt
                    if outcome == 'succeeded' and 'delivered' in receipt:
                        break
                    if time.monotonic() >= deadline:
                        log = state / 'browser-controls/job.log'
                        raise AssertionError(receipt + '\n' + (log.read_text(errors='replace') if log.exists() else 'No worker log was created.'))
                    page.wait_for_timeout(100)
                expect(details).to_contain_text('delivered')
                assert inside('/usr/bin/hello') == 'Hello, world!'
                status = json.loads(inside('sandbox-request', 'status', request['id']))
                assert status['state'] == 'applied', status
                assert engine('inspect', '--format', '{{.Id}}', container) == original
                assert sentinel.read_text() == 'Keep synthetic user work.\n'
                if restricted:
                    config = json.loads((state / 'config.json').read_text())
                    assert config['network'] == 'allowlist', config['network']
                    rules = (state / 'allowlist.txt').read_text()
                    assert '# Keep the existing project rule.' in rules and 'docs.python.org:443' in rules and 'deb.debian.org:80' in rules, rules
                    receipt = json.loads((state / 'settings-requests/job.json').read_text())
                    assert [row['status'] for row in receipt['steps']] == ['completed', 'completed'], receipt
                assert not errors, errors
                page.screenshot(path=str(output / 'runtime-applied.png'), full_page=True)
                report.write_text(json.dumps({'status': 'passed', 'job': job['id'],
                    'flows': ['installed helper submission', 'actual receiver', 'browser immutable review',
                              'real detached APT install', 'agent delivery', 'same container', 'workspace preserved'],
                    'restricted': restricted, 'model_calls': 0, 'console_errors': errors}, indent=2) + '\n')
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--restricted', action='store_true', help='Exercise missing APT destinations through the actual gateway and combined review')
    args = parser.parse_args()
    check(args.image, args.output.resolve(), restricted=args.restricted)

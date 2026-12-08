"""Built web New/Copy through the real creation workers and container engine."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_application, sandbox


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'creation-result.json'
    report.unlink(missing_ok=True)
    errors = []
    with tempfile.TemporaryDirectory(prefix='factory-browser-creation-') as temporary:
        root = Path(temporary)
        state_root = root / 'state'
        first, second = root / 'project', root / 'copy-project'
        first.mkdir()
        second.mkdir()
        (first / 'user.txt').write_text('Keep source project.')
        (second / 'user.txt').write_text('Keep copy project.')
        suffix = uuid.uuid4().hex[:8]
        names = ['manager-create-' + suffix, 'manager-copy-' + suffix]
        def milestone(label):
            with (output / 'progress.log').open('a') as log:
                log.write(label + '\n')
            print(label, flush=True)
        def command(*args):
            result = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root), *args],
                                    cwd=ROOT, capture_output=True, text=True)
            if result.returncode:
                raise AssertionError(f'Fixture command {args[0]} exited {result.returncode}: {result.stderr or result.stdout}')
            return result
        url = manager.start(state_root)
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(url)
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_label('Sandbox name', exact=True).fill(names[0])
                    page.get_by_label('Workspace folder', exact=True).fill(str(first))
                    page.get_by_label('Coding agent', exact=True).select_option('pi')
                    page.get_by_label('Container profile', exact=True).select_option('base')
                    page.get_by_label('Memory limit', exact=True).fill('4g')
                    page.get_by_label('Container engine', exact=True).select_option('podman')
                    page.get_by_label('Image setup', exact=True).select_option('prebuilt')
                    page.get_by_label('Network mode', exact=True).select_option('allowlist')
                    page.get_by_label('Editor', exact=True).select_option('browser')
                    page.get_by_label('Browser tools', exact=True).uncheck()
                    page.get_by_label('Host-local model ports', exact=True).fill('')
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_text('Saved creation drafts', exact=True).click()
                    page.get_by_role('button', name='Resume ' + names[0], exact=True).click()
                    expect(page.get_by_label('Workspace folder', exact=True)).to_have_value(str(first))
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    expect(page.get_by_role('heading', name='Review new sandbox', exact=True)).to_be_visible()
                    page.set_viewport_size({'width': 390, 'height': 844})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Creation review overflows a narrow screen'
                    page.screenshot(path=str(output / 'creation-review-narrow.png'), full_page=True)
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    page.get_by_role('button', name='Back to editing', exact=True).click()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value(names[0])
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    def submit():
                        with page.expect_response(lambda response: response.url.endswith('/api/creation/apply')) as response:
                            page.get_by_role('button', name='Create and start sandbox', exact=True).click()
                        assert response.value.status == 200, response.value.text()
                        job = response.value.json()
                        card = page.locator(f'[data-job-id="{job["id"]}"]')
                        expect(card).to_be_visible()
                        milestone('Accepted creation job for ' + job['name'])
                        # Builds/downloads can take minutes; keep the actual job and
                        # its diagnostics rather than turning an observation into a retry.
                        expect(card.locator('p').first).to_contain_text(re.compile(r'\b(succeeded|failed|cancelled|uncertain)\b'), timeout=600000)
                        receipt = manager_application.Application(state_root)
                        try:
                            result = receipt.job(job['id'])
                            assert result['status'] == 'succeeded', result.get('error', result)
                        finally:
                            receipt.close()
                        milestone('Completed creation job for ' + job['name'])
                        return job
                    jobs = [submit()]
                    config = json.loads((state_root / names[0] / 'config.json').read_text())
                    dev = sandbox.names(config)[0]
                    subprocess.run(['podman', 'exec', dev, 'sh', '-c', 'printf synthetic > /home/node/.copy-sentinel'], check=True)
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    row = page.get_by_role('row').filter(has=page.get_by_text(names[0], exact=True))
                    row.get_by_label('More actions for ' + names[0]).click()
                    row.get_by_role('button', name='Copy settings', exact=True).click()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value('')
                    expect(page.get_by_label('Workspace folder', exact=True)).to_have_value('')
                    page.get_by_label('Sandbox name', exact=True).fill(names[1])
                    page.get_by_label('Workspace folder', exact=True).fill(str(second))
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_text('Saved creation drafts', exact=True).click()
                    page.get_by_role('button', name='Resume ' + names[1], exact=True).click()
                    expect(page.get_by_label('Container profile', exact=True)).to_have_value(config['profile']['path'])
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    expect(page.get_by_role('heading', name='Review new sandbox', exact=True)).to_be_visible()
                    jobs.append(submit())
                    copied = json.loads((state_root / names[1] / 'config.json').read_text())
                    subprocess.run(['podman', 'exec', sandbox.names(copied)[0], 'test', '!', '-e', '/home/node/.copy-sentinel'], check=True)
                    assert copied['workspace'] == str(second)
                    assert copied['profile']['digest'] == config['profile']['digest']
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_label('Sandbox name', exact=True).fill('disposable-draft')
                    page.get_by_role('button', name='Discard draft…', exact=True).click()
                    dialog = page.get_by_role('dialog')
                    expect(dialog).to_contain_text('disposable-draft')
                    dialog.get_by_role('button', name='Keep editing', exact=True).click()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value('disposable-draft')
                    page.get_by_role('button', name='Discard draft…', exact=True).click()
                    page.get_by_role('dialog').get_by_role('button', name='Discard this draft', exact=True).click()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value('')
                    app = manager_application.Application(state_root)
                    try:
                        assert all(app.job(job['id'])['status'] == 'succeeded' for job in jobs)
                        assert len(app.store.list('drafts')) == 2
                    finally:
                        app.close()
                    # The actual worker/cancellation owner is exercised in the
                    # process suite. Pause its UI status feed here to prove the
                    # action's own HTTP response supplies immediate feedback.
                    fake = {'id': 'a' * 32, 'name': 'synthetic-cancellation', 'title': 'Create sandbox',
                            'kind': 'creation', 'status': 'running', 'created': 1,
                            'progress': {'current': 1, 'total': 2, 'label': 'Preparing synthetic images'}}
                    finished = {**fake, 'id': 'b' * 32, 'name': 'synthetic-finished'}
                    page.route('**/api/jobs', lambda route: route.fulfill(json={'jobs': [fake, finished]}))
                    page.route('**/api/jobs/' + fake['id'] + '/cancel', lambda route: route.fulfill(
                        json={**fake, 'cancel_requested': True, 'cancel_status': 'accepted'}))
                    page.route('**/api/jobs/' + finished['id'] + '/cancel', lambda route: route.fulfill(
                        json={**finished, 'status': 'succeeded', 'cancel_requested': False}))
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    card = page.locator(f'[data-job-id="{fake["id"]}"]')
                    expect(card).to_contain_text('Preparing synthetic images')
                    card.get_by_role('button', name='Cancel creation', exact=True).click()
                    expect(card).to_contain_text('Cancellation accepted.')
                    with page.expect_response(lambda response: response.url.endswith('/api/jobs')):
                        page.get_by_role('button', name='Refresh jobs', exact=True).click()
                    expect(card).to_contain_text('Cancellation accepted.')
                    final_card = page.locator(f'[data-job-id="{finished["id"]}"]')
                    final_card.get_by_role('button', name='Cancel creation', exact=True).click()
                    expect(final_card).to_contain_text('Creation has finished (succeeded).')
                    expect(final_card.get_by_role('button', name='Cancel creation', exact=True)).to_have_count(0)
                    page.screenshot(path=str(output / 'creation-complete.png'), full_page=True)
                    assert not errors, errors
                    report.write_text(json.dumps({'status': 'passed', 'flows': ['autosaved creation draft across navigation',
                        'grouped review and back', 'narrow review', 'real creation and container readiness',
                        'copy applied profile to fresh workspace', 'separate private home', 'durable jobs and drafts',
                        'explicit draft discard preserves other drafts', 'immediate cancellation acknowledgement with paused status feed'],
                        'jobs': [job['id'] for job in jobs], 'model_calls': 0, 'console_errors': errors}, indent=2) + '\n')
                finally:
                    browser.close()
        finally:
            manager.stop(state_root)
            for name in names:
                if (state_root / name).is_dir():
                    command('delete', name)
            assert (first / 'user.txt').read_text() == 'Keep source project.'
            assert (second / 'user.txt').read_text() == 'Keep copy project.'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

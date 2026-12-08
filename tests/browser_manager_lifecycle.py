"""Real browser lifecycle against an existing prepared Pi image, without models."""
from contextlib import ExitStack
import argparse
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_store, sandbox
from ai_sandbox_factory.sandbox_options import write_json
from browser_manager_runtime import engine


def check(image, output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'lifecycle-result.json'
    report.unlink(missing_ok=True)
    engine('image', 'exists', image)
    with tempfile.TemporaryDirectory(prefix='factory-manager-lifecycle-') as temporary, ExitStack() as resources:
        root = Path(temporary)
        state_root, workspace = root / 'state', root / 'workspace'
        workspace.mkdir()
        sentinel = workspace / 'user-work.txt'
        sentinel.write_text('Keep the synthetic project.\n')
        name = 'manager-lifecycle-' + uuid.uuid4().hex[:10]
        def cli(*args):
            value = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root), *args],
                cwd=ROOT, capture_output=True, text=True)
            assert value.returncode == 0, value.stderr or value.stdout
            return value.stdout
        cli('create', name, '--profile', 'base', '--workspace', str(workspace), '--engine', 'podman',
            '--network', 'unrestricted', '--editor', 'cli', '--no-browser', '--json')
        state = state_root / name
        config = json.loads((state / 'config.json').read_text())
        # Select the caller's already-prepared image using the supported saved
        # image-reference field. No image recipe or worker effect is substituted.
        config['image_refs'] = {**config.get('image_refs', {}), 'workspace': image}
        write_json(state / 'config.json', config)
        resources.callback(lambda: cli('delete', name) if state.exists() else None)
        url = manager.start(state_root)
        resources.callback(manager.stop, state_root)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(url)
                def row():
                    return page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                def inventory():
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    with page.expect_response(lambda response: response.url.endswith('/api/inventory')):
                        page.get_by_role('button', name='Refresh', exact=True).click()
                def submit(action):
                    label = {'start': 'Start sandbox', 'stop': 'Stop sandbox', 'delete': 'Delete sandbox'}[action]
                    if action == 'delete':
                        row().get_by_label(f'More actions for {name}', exact=True).click()
                        row().get_by_role('button', name=label, exact=True).click()
                    else:
                        row().get_by_role('button', name=action.capitalize(), exact=True).click()
                    expect(page.get_by_role('heading', name=label, exact=True)).to_be_visible()
                    expect(page.get_by_role('heading', name='What is kept', exact=True)).to_be_visible()
                    button = page.get_by_role('button', name=label, exact=True)
                    if action == 'delete':
                        expect(button).to_be_disabled()
                        page.set_viewport_size({'width': 390, 'height': 844})
                        page.wait_for_function('''() => { const view = document.querySelector('.lifecycle-detail'); const footer = view.querySelector('footer'); return parseFloat(getComputedStyle(view).paddingBottom) >= footer.getBoundingClientRect().height + 24; }''')
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Deletion review overflows the narrow viewport'
                        page.screenshot(path=str(output / 'delete-review-narrow.png'))
                        page.get_by_label(f'Type {name} to confirm', exact=True).fill(name)
                    with page.expect_response(lambda response: response.url.endswith('/lifecycle-apply')) as admitted:
                        button.click()
                    assert admitted.value.status == 200, admitted.value.text()
                    job = admitted.value.json()
                    card = page.locator(f'[data-job-id="{job["id"]}"]')
                    expect(card).to_contain_text('succeeded', timeout=180000)
                    expect(card).to_contain_text('completed')
                    page.screenshot(path=str(output / f'{action}-completed.png'), full_page=True)
                    return job
                started = submit('start')
                container = sandbox.names(config)[0]
                original = engine('inspect', '--format', '{{.Id}}', container)
                engine('exec', container, 'sh', '-c', 'printf "Synthetic saved home" > /home/node/preserved-home.txt')
                store = manager_store.Store(state_root)
                instance = json.loads((state / '.manager-instance').read_text())
                draft = store.save_draft(secrets.token_hex(16), name=name, instance=instance,
                    revision=0, sections=[{'section': 'resources', 'values': {'memory': '8g'}}])
                inventory()
                stopped = submit('stop')
                assert engine('inspect', '--format', '{{.State.Running}}', container) == 'false'
                assert sentinel.is_file()
                inventory()
                resumed = submit('start')
                assert engine('inspect', '--format', '{{.Id}}', container) == original
                assert engine('exec', container, 'cat', '/home/node/preserved-home.txt') == 'Synthetic saved home'
                inventory()
                deleted = submit('delete')
                assert not state.exists()
                assert sentinel.read_text() == 'Keep the synthetic project.\n'
                assert store.get('drafts', draft['id']) == draft
                assert store.get('jobs', deleted['id'])['status'] == 'succeeded'
                assert not engine('ps', '-a', '--filter', f'label={sandbox.LABEL}={name}', '--format', '{{.Names}}')
                assert not engine('volume', 'ls', '--filter', 'name=' + container, '--format', '{{.Name}}')
                assert not errors, errors
                report.write_text(json.dumps({'status': 'passed', 'jobs': [value['id'] for value in (started, stopped, resumed, deleted)],
                    'flows': ['actual CLI saved configuration', 'browser Start', 'actual readiness', 'browser Stop',
                              'same-container resume', 'private home preserved', 'named deletion confirmation',
                              'workspace and drafts kept', 'terminal result after deletion', 'owned resources removed'],
                    'model_calls': 0, 'console_errors': errors}, indent=2) + '\n')
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    check(args.image, args.output.resolve())

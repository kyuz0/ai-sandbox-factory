"""Real browser lifecycle against an existing prepared Pi image, without models."""
from contextlib import ExitStack, contextmanager
import argparse
import json
from pathlib import Path
import secrets
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
from manager_geometry import assert_confirmation_spacing, assert_review_actions
from ai_sandbox_factory import editor_settings, manager, manager_store, sandbox
from ai_sandbox_factory.sandbox_options import write_json


@contextmanager
def fixture_directory(output, *, name):
    """Keep failed or interrupted lifecycle work available for native recovery."""
    root = Path(tempfile.mkdtemp(prefix='factory-manager-lifecycle-'))
    receipt = output / 'fixture-recovery.json'
    record = {'root': str(root), 'status': 'active', 'name': name,
              'state_root': str(root / 'state'), 'state': str(root / 'state' / name)}
    write_json(receipt, record)
    try:
        yield root
    except BaseException:
        write_json(receipt, {**record, 'status': 'retained'})
        raise
    else:
        # check() reaches this only after its explicit named Delete and all
        # resource-removal and preservation assertions have passed.
        shutil.rmtree(root)
        write_json(receipt, {**record, 'status': 'removed'})


def check(image, output, open_editor=False):
    from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
    from browser_manager_runtime import engine
    from ai_sandbox_factory.manager_jobs import TERMINAL

    output.mkdir(parents=True, exist_ok=True)
    report = output / 'lifecycle-result.json'
    report.unlink(missing_ok=True)
    engine('image', 'exists', image)
    name = 'manager-lifecycle-' + uuid.uuid4().hex[:10]
    with fixture_directory(output, name=name) as root, ExitStack() as resources:
        state_root, workspace = root / 'state', root / 'workspace'
        workspace.mkdir()
        sentinel = workspace / 'user-work.txt'
        sentinel.write_text('Keep the synthetic project.\n')
        def cli(*args):
            value = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root), *args],
                cwd=ROOT, capture_output=True, text=True)
            assert value.returncode == 0, value.stderr or value.stdout
            return value.stdout
        cli('create', name, '--profile', 'base', '--workspace', str(workspace), '--engine', 'podman',
            '--network', 'unrestricted', '--editor', 'browser' if open_editor else 'cli', '--no-browser', '--json')
        state = state_root / name
        config = json.loads((state / 'config.json').read_text())
        # Select the caller's already-prepared image using the supported saved
        # image-reference field. No image recipe or worker effect is substituted.
        config['image_refs'] = {**config.get('image_refs', {}), 'workspace': image}
        write_json(state / 'config.json', config)
        url = manager.start(state_root)
        resources.callback(manager.stop, state_root)
        store = manager_store.Store(state_root)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                link_responses, link_failures = [], []
                def record_link(response):
                    if response.url.endswith('/editor-link'):
                        link_responses.append(response)
                        (output / 'editor-link-responses.json').write_text(json.dumps([
                            {'url': item.url, 'status': item.status} for item in link_responses], indent=2) + '\n')
                page.on('response', record_link)
                page.on('requestfailed', lambda request: link_failures.append(request) if request.url.endswith('/editor-link') else None)
                page.goto(url)
                def editor_link(job_id, first, failed):
                    expected = f'/api/jobs/{job_id}/editor-link'
                    deadline = time.monotonic() + 180
                    index = first
                    while True:
                        assert len(link_failures) == failed, 'Editor link transport failed: ' + str(link_failures[-1].failure if link_failures else '')
                        while index < len(link_responses):
                            response = link_responses[index]
                            index += 1
                            assert response.url.endswith(expected), 'The editor link targeted another job'
                            if response.status == 200:
                                return response
                            assert response.status == 409 and response.json().get('busy') is True, response.text()
                        assert time.monotonic() < deadline, 'The same editor job never produced its ready link'
                        page.wait_for_timeout(20)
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
                        page.get_by_role('menuitem', name=label, exact=True).click()
                    else:
                        row().get_by_role('button', name=action.capitalize(), exact=True).click()
                    expect(page.get_by_role('heading', name=label, exact=True)).to_be_visible()
                    expect(page.get_by_role('heading', name='What is kept', exact=True)).to_be_visible()
                    button = page.get_by_role('button', name=label, exact=True)
                    assert_review_actions(page, action, output)
                    if action != 'delete':
                        page.get_by_role('button', name='Back', exact=True).focus()
                        page.keyboard.press('Tab')
                        expect(button).to_be_focused()
                    if action == 'delete':
                        expect(button).to_be_disabled()
                        page.set_viewport_size({'width': 390, 'height': 844})

                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Deletion review overflows the narrow viewport'
                        page.screenshot(path=str(output / 'delete-review-narrow.png'))
                        confirmation = page.get_by_label(f'Type {name} to confirm', exact=True)
                        confirmation.fill('wrong-name')
                        expect(button).to_be_disabled()
                        assert_confirmation_spacing(page, confirmation, output)
                        confirmation.fill(name)
                        confirmation.scroll_into_view_if_needed()
                        assert confirmation.evaluate('''field => {
                            const rect = field.getBoundingClientRect();
                            const bar = document.querySelector('.review-actions').getBoundingClientRect();
                            return rect.top >= bar.bottom + 24 && rect.bottom <= innerHeight &&
                                field.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2));
                        }'''), 'Action bar or viewport obscures the deletion confirmation'
                    with page.expect_response(lambda response: response.url.endswith('/lifecycle-apply')) as admitted:
                        button.click()
                    assert admitted.value.status == 200, admitted.value.text()
                    job = admitted.value.json()
                    card = page.locator(f'[data-job-id="{job["id"]}"]')
                    expect(card.locator('.job-status')).to_have_attribute(
                        'data-status', re.compile('^(?:' + '|'.join(sorted(TERMINAL)) + ')$'), timeout=180000)
                    job = store.get('jobs', job['id'])
                    assert job['status'] == 'succeeded', job
                    expect(card.locator('.job-status')).to_contain_text('Completed')
                    card.get_by_role('button', name='View details').click()
                    details = page.locator(f'[data-job-details="{job["id"]}"]')
                    expect(details.locator('.job-steps')).to_contain_text('Completed')
                    details.get_by_role('button', name='Close details').click()
                    page.screenshot(path=str(output / f'{action}-completed.png'), full_page=True)
                    return job
                started = submit('start')
                container = sandbox.names(config)[0]
                original = engine('inspect', '--format', '{{.Id}}', container)
                engine('exec', container, 'sh', '-c', 'printf "Synthetic saved home" > /home/node/preserved-home.txt')
                instance = json.loads((state / '.manager-instance').read_text())
                draft = store.save_draft(secrets.token_hex(16), name=name, instance=instance,
                    revision=0, sections=[{'section': 'resources', 'values': {'memory': '8g'}}])
                opened = running_opened = settings_saved = None
                if open_editor:
                    # Open owns starting this saved browser client; verify its
                    # actual fresh worker from an owned stopped container.
                    cli('down', name)
                    assert engine('inspect', '--format', '{{.State.Running}}', container) == 'false'
                    assert editor_settings.load(state)['mode'] == 'browser'
                    inventory()
                    links = []
                    page.on('request', lambda request: links.append(request.url) if request.url.endswith('/editor-link') else None)
                    previous_jobs = len(store.list('jobs'))
                    page.evaluate('() => { window.fixtureRealOpen = window.open; window.open = () => null; }')
                    row().get_by_role('button', name='Open', exact=True).click()
                    expect(page.get_by_role('alert')).to_contain_text('Allow popups')
                    assert not links, 'A blocked tab still minted a pairing code'
                    assert len(store.list('jobs')) == previous_jobs, 'A blocked popup submitted an Open operation'
                    page.evaluate('() => { window.open = window.fixtureRealOpen; delete window.fixtureRealOpen; }')
                    assert len(page.context.pages) == 1, 'Restoring the native opener created an unrelated tab'
                    first_link, failed_links = len(link_responses), len(link_failures)
                    with page.expect_response(lambda response: response.url.endswith('/lifecycle-apply')) as admission, page.expect_popup() as popup:
                        row().get_by_role('button', name='Open', exact=True).click()
                    assert admission.value.status == 200, admission.value.text()
                    response = editor_link(admission.value.json()['id'], first_link, failed_links)
                    opened = store.get('jobs', admission.value.json()['id'])
                    assert opened['status'] == 'succeeded', opened
                    assert [(step['id'], step['status']) for step in opened['steps']] == [('start', 'completed'), ('editor', 'completed')]
                    assert engine('inspect', '--format', '{{.State.Running}}', container) == 'true'
                    assert engine('inspect', '--format', '{{.Id}}', container) == original
                    assert editor_settings.load(state)['mode'] == 'browser'
                    assert engine('exec', container, 'cat', '/home/node/preserved-home.txt') == 'Synthetic saved home'
                    expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
                    expect(page.get_by_role('heading', name='What will happen', exact=True)).to_have_count(0)
                    editor = popup.value
                    editor.on('pageerror', lambda error: errors.append(str(error)))
                    assert response.status == 200, response.text()
                    destination = response.json()['url']
                    editor.wait_for_url(lambda url: str(url).split('#')[0] == destination.split('#')[0], timeout=15000)
                    assert len(page.context.pages) == 2, 'Open editor created more than one tab'
                    (output / 'editor-navigation.json').write_text(json.dumps({'status': response.status,
                        'expected': destination.split('#')[0], 'actual': editor.url.split('#')[0]}, indent=2))
                    assert editor.url.split('#')[0] == destination.split('#')[0], 'The new tab did not reach the verified editor address'
                    try:
                        expect(editor.frame_locator('#editor').locator('.monaco-workbench')).to_be_visible(timeout=90000)
                    except AssertionError:
                        editor.screenshot(path=str(output / 'editor-load-error.png'), full_page=True)
                        (output / 'editor-load-error.json').write_text(json.dumps([{'url': frame.url.split('#')[0],
                            'text': frame.locator('body').inner_text(timeout=10000)[:2000]} for frame in editor.frames], indent=2))
                        raise
                    assert editor.evaluate('window.opener === null'), 'The editor retained access to the Factory opener'
                    deadline = time.monotonic() + 40
                    while True:
                        try:
                            frostpi = next((frame for frame in editor.frames if
                                frame.get_by_label('Message Pi', exact=True).count() or
                                frame.get_by_role('heading', name='Start or resume a Pi session', exact=True).count()), None)
                        except PlaywrightError as error:
                            if 'Frame was detached' not in str(error):
                                raise
                            frostpi = None
                        if frostpi:
                            break
                        if time.monotonic() >= deadline:
                            editor.screenshot(path=str(output / 'frostpi-load-error.png'), full_page=True)
                            raise AssertionError('The opened editor did not render FrostPi’s composer or empty-session home')
                        editor.wait_for_timeout(100)
                    editor.screenshot(path=str(output / 'opened-editor.png'), full_page=True)
                    (output / 'editor-frames.json').write_text(json.dumps([{'url': frame.url.split('#')[0],
                        'text': frame.locator('body').inner_text(timeout=10000)[:1500]} for frame in editor.frames], indent=2))
                    assert not any('#pair=' in (path.read_text(errors='replace')) for path in (store.path / 'jobs').glob('*.log')), 'A pairing code was written to a job log'
                    with page.expect_popup() as unpaired:
                        page.evaluate('(url) => { const tab = window.open(url, "_blank"); if (tab) tab.opener = null; }', destination.split('#')[0])
                    public = unpaired.value
                    expect(public.get_by_text('This page is not connected to Factory. Open the sandbox again from Factory.', exact=True)).to_be_visible()
                    assert public.locator('#editor').get_attribute('src') in (None, ''), 'An unpaired navigation received the editor frame'
                    public.close()
                    editor.close()
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    card = page.locator(f'[data-job-id="{opened["id"]}"]')
                    card.get_by_role('button', name='View details').click()
                    details = page.locator(f'[data-job-details="{opened["id"]}"]')
                    links.clear()
                    page.evaluate('() => { window.fixtureRealOpen = window.open; window.open = () => null; }')
                    details.get_by_role('button', name='Open editor', exact=True).click()
                    expect(details.get_by_role('alert')).to_contain_text('blocked the editor tab')
                    assert not links, 'Jobs minted a pairing code for a blocked popup'
                    page.evaluate('() => { window.open = window.fixtureRealOpen; delete window.fixtureRealOpen; }')
                    assert len(page.context.pages) == 1
                    with page.expect_popup() as retry:
                        details.get_by_role('button', name='Open editor', exact=True).click()
                    expect(retry.value.frame_locator('#editor').locator('.monaco-workbench')).to_be_visible(timeout=90000)
                    assert retry.value.evaluate('window.opener === null')
                    retry.value.close()
                    details.get_by_role('button', name='Close details').click()
                    inventory()
                    first_link, failed_links = len(link_responses), len(link_failures)
                    with page.expect_response(lambda response: response.url.endswith('/lifecycle-apply')) as admission, page.expect_popup() as current_popup:
                        row().get_by_role('button', name='Open', exact=True).click()
                    assert admission.value.status == 200, admission.value.text()
                    running_link = editor_link(admission.value.json()['id'], first_link, failed_links)
                    assert running_link.status == 200, running_link.text()
                    running_opened = store.get('jobs', admission.value.json()['id'])
                    assert running_opened['status'] == 'succeeded', running_opened
                    assert [(step['id'], step['status']) for step in running_opened['steps']] == [('start', 'completed'), ('editor', 'completed')]
                    expect(current_popup.value.frame_locator('#editor').locator('.monaco-workbench')).to_be_visible(timeout=90000)
                    assert current_popup.value.evaluate('window.opener === null')
                    current_popup.value.close()
                    assert engine('inspect', '--format', '{{.Id}}', container) == original
                    assert editor_settings.load(state)['mode'] == 'browser'
                    row().get_by_role('button', name='Settings', exact=True).click()
                    expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
                    page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Connectors', exact=False).click()
                    page.get_by_role('button', name='Configure SSH & Git', exact=True).click()
                    page.get_by_text('Git commit identity · not set', exact=True).click()
                    page.get_by_label('Set Git commit identity', exact=True).check()
                    page.get_by_label('Commit author name', exact=True).fill('Lifecycle Fixture')
                    page.get_by_label('Commit author email', exact=True).fill('lifecycle@example.test')
                    review_settings = page.get_by_role('button', name='Review all changes', exact=True)
                    expect(review_settings).to_be_enabled()
                    with page.expect_response(lambda response: response.url.endswith('/preview')) as settings_preview:
                        review_settings.click()
                    assert settings_preview.value.status == 200, settings_preview.value.text()
                    reviewed = settings_preview.value.json()
                    assert reviewed['runtime_effect'] == 'replace', reviewed
                    expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                    for note in reviewed['notes']:
                        expect(page.get_by_text(note, exact=True)).to_be_visible()
                    with page.expect_response(lambda response: response.url.endswith('/apply')) as applied:
                        page.get_by_role('button', name='Apply all changes', exact=True).click()
                    assert applied.value.status == 200, applied.value.text()
                    settings_id = applied.value.json()['id']
                    settings_row = page.locator(f'[data-job-id="{settings_id}"]')
                    expect(settings_row.locator('.job-status')).to_have_attribute(
                        'data-status', re.compile('^(?:' + '|'.join(sorted(TERMINAL)) + ')$'), timeout=1200000)
                    settings_saved = store.get('jobs', settings_id)
                    assert settings_saved['status'] == 'succeeded', settings_saved
                    expect(settings_row.locator('.job-status')).to_contain_text('Completed')
                    saved = json.loads((state / 'config.json').read_text())
                    assert saved['options']['git_identity'] == {'name': 'Lifecycle Fixture', 'email': 'lifecycle@example.test'}
                    assert engine('exec', '--env', 'HOME=/home/node', container, 'git', 'config', 'user.email') == 'lifecycle@example.test'
                    replaced = engine('inspect', '--format', '{{.Id}}', container)
                    assert replaced != original, 'Reviewed settings replacement did not replace the container'
                    assert engine('exec', container, 'cat', '/home/node/preserved-home.txt') == 'Synthetic saved home'
                    assert sentinel.read_text() == 'Keep the synthetic project.\n'
                    original = replaced
                    assert editor_settings.load(state)['mode'] == 'browser'
                    page.screenshot(path=str(output / 'settings-completed.png'), full_page=True)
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
                report.write_text(json.dumps({'status': 'passed', 'jobs': [value['id'] for value in (started, opened, running_opened, settings_saved, stopped, resumed, deleted) if value],
                    'editor_opened': bool(opened),
                    'flows': ['actual CLI saved configuration', 'browser Start', 'actual readiness', 'browser Stop',
                              *(['Open stopped saved browser client', 'Open running saved browser client', 'save Settings through native worker', 'one-click Open without review', 'blocked Open submits nothing', 'real toolbar and FrostPi home/composer', 'one tab without opener', 'Jobs Open retry', 'unpaired navigation denied'] if opened else []),
                              'same-container resume', 'private home preserved', 'named deletion confirmation',
                              'workspace and drafts kept', 'terminal result after deletion', 'owned resources removed'],
                    'model_calls': 0, 'console_errors': errors}, indent=2) + '\n')
                (output / 'editor-link-responses.json').write_text(json.dumps([
                    {'url': response.url, 'status': response.status,
                     **({'busy': response.json().get('busy')} if response.status != 200 else {})}
                    for response in link_responses], indent=2) + '\n')
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--open-editor', action='store_true')
    args = parser.parse_args()
    check(args.image, args.output.resolve(), args.open_editor)

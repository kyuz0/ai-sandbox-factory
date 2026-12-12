"""Built folder picker: real metadata, native preview, drafts and forced old replies."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from manager_geometry import expand_creation_sections
from ai_sandbox_factory import manager_application, manager_folders, manager_http
from ai_sandbox_factory.sandbox_options import write_json


def check(output):
    from playwright.sync_api import expect, sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-browser-folders-') as temporary, ExitStack() as cleanup:
        root = Path(temporary).resolve()
        workspace = root / 'workspace'
        workspace.mkdir()
        for name in ('chosen', 'slow-success', 'slow-error', '.hidden'):
            (workspace / name).mkdir()
        (workspace / 'escape').symlink_to(root, target_is_directory=True)
        (workspace / 'private.env').write_text('synthetic-private-file')
        reference = root / 'reference'
        reference.mkdir()
        state = root / 'state'
        folder = state / 'example'
        folder.mkdir(parents=True)
        config = {'name': 'example', 'engine': 'podman', 'network': 'allowlist', 'options': {},
                  'model_providers': [], 'workspace': str(workspace), 'working_directory': '.',
                  'extra_folders': [{'source':str(reference), 'name':'legacy'}],
                  'subagents': False, 'memory': '4g', 'profile': {'name': 'base'}}
        write_json(folder / 'config.json', config)
        before = (folder / 'config.json').read_bytes()
        (folder / 'allowlist.txt').write_text('')
        locks = root / 'locks'
        locks.mkdir()
        cleanup.enter_context(patch('ai_sandbox_factory.operation_locks.private_runtime_dir', return_value=locks))
        app = manager_application.Application(state)
        cleanup.callback(app.close)
        cleanup.enter_context(patch.object(app.service, 'inventory', return_value=[{'name': 'example',
            'workspace': str(workspace), 'profile': 'base', 'config': config, 'dev': 'missing', 'settings_request': {}}]))
        entered, released = threading.Event(), threading.Event()
        failed_entered, failed_release = threading.Event(), threading.Event()
        initial_entered, initial_release = threading.Event(), threading.Event()
        original = manager_folders.listing
        def gated(state, body):
            if body.get('path') == '' and not body.get('within') and not initial_entered.is_set():
                initial_entered.set()
                if not initial_release.wait(30):
                    raise AssertionError('Initial directory listing was not released')
            if body.get('path') == str(workspace / 'slow-success'):
                entered.set()
                if not released.wait(30):
                    raise AssertionError('Old directory listing was not released')
            if body.get('path') == str(workspace / 'slow-error'):
                failed_entered.set()
                if not failed_release.wait(30):
                    raise AssertionError('Old directory failure was not released')
                raise ValueError('Synthetic delayed directory error')
            return original(state, body)
        cleanup.enter_context(patch.object(manager_folders, 'listing', side_effect=gated))
        cleanup.enter_context(patch.object(manager_folders, 'PAGE_SIZE', 2))
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        http = manager_http.HTTP(state, f'http://127.0.0.1:{listener.getsockname()[1]}', application=app)
        server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline, 'Folder fixture controller did not become ready'
                time.sleep(.01)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                # Observe response-body consumption and the subsequent render
                # frames, rather than passing a negative assertion before the
                # delayed API promise has reached the component callback.
                page.add_init_script('''
                    window.__folderReads = {};
                    const originalFetch = window.fetch.bind(window);
                    window.fetch = async (...args) => {
                        const response = await originalFetch(...args);
                        if (String(args[0]).endsWith('/api/folders/list')) {
                            const path = JSON.parse(args[1].body).path;
                            const originalText = response.text.bind(response);
                            response.text = async () => {
                                const text = await originalText();
                                setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(() => {
                                    window.__folderReads[path] = (window.__folderReads[path] || 0) + 1;
                                })), 0);
                                return text;
                            };
                        }
                        return response;
                    };
                ''')
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                try:
                    page.goto(http.pair())
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    field = page.get_by_label('Workspace folder', exact=True)
                    expect(field).to_have_value('')
                    browse = page.get_by_role('button', name='Browse for Workspace folder', exact=True)
                    def go(path):
                        page.get_by_label('Folder path', exact=True).fill(path)
                        expect(page.get_by_role('button', name='Use this folder', exact=True)).to_be_disabled()
                        with page.expect_response(lambda response: response.url.endswith('/api/folders/list') and response.request.post_data_json.get('path') == path) as pending:
                            page.get_by_role('button', name='Go', exact=True).click()
                        return pending.value
                    browse.click()
                    editor = page.get_by_label('Folder path', exact=True)
                    # Finish the initial lookup between selection and paste.
                    # Canonicalizing the editable value here used to collapse
                    # the selection and prepend the home path to pasted input.
                    editor.focus()
                    editor.press('ControlOrMeta+A')
                    assert initial_entered.wait(5), 'Initial folder lookup did not start'
                    with page.expect_response(lambda response: response.url.endswith('/api/folders/list') and response.request.post_data_json.get('path') == ''):
                        initial_release.set()
                    page.wait_for_function('() => window.__folderReads[""] === 1')
                    expect(editor).to_have_value('')
                    expect(editor).to_have_attribute('placeholder', str(Path.home().resolve()))
                    page.keyboard.insert_text(str(workspace))
                    expect(editor).to_have_value(str(workspace))
                    with page.expect_response(lambda response: response.url.endswith('/api/folders/list') and response.request.post_data_json.get('path') == str(workspace)) as pasted:
                        page.get_by_role('button', name='Go', exact=True).click()
                    assert pasted.value.status == 200, pasted.value.text()
                    expect(page.get_by_role('list', name='Folders')).not_to_contain_text('private.env')
                    expect(page.get_by_role('button', name='.hidden', exact=True)).to_have_count(0)
                    page.get_by_label('Show hidden folders', exact=True).check()
                    expect(page.get_by_role('button', name='.hidden', exact=True)).to_be_visible()
                    page.get_by_role('button', name='Next page', exact=True).click()
                    expect(page.get_by_role('button', name='Previous page', exact=True)).to_be_enabled()
                    page.get_by_label('Show hidden folders', exact=True).uncheck()
                    expect(page.get_by_role('button', name='Previous page', exact=True)).to_be_disabled()
                    expect(page.get_by_role('button', name='chosen', exact=True)).to_be_visible()
                    page.get_by_role('button', name='chosen', exact=True).click()
                    expect(page.get_by_text('Selected folder:', exact=False)).to_contain_text(str(workspace / 'chosen'))
                    page.keyboard.press('Escape')
                    expect(page.get_by_role('dialog')).to_have_count(0)
                    expect(field).to_have_value('')
                    expect(browse).to_be_focused()
                    browse.click()
                    assert go(str(workspace)).status == 200
                    with page.expect_response(lambda response: response.url.endswith('/api/creation/draft')) as saved:
                        page.get_by_role('button', name='Use this folder', exact=True).click()
                    assert saved.value.status == 200, saved.value.text()
                    expect(field).to_have_value(str(workspace))
                    expect(page.get_by_role('dialog')).to_have_count(0)
                    expand_creation_sections(page)
                    with page.expect_response(lambda response: response.url.endswith('/api/creation/draft')) as empty_saved:
                        page.get_by_role('button', name='Add host folder', exact=True).click()
                    assert empty_saved.value.status == 200, empty_saved.value.text()
                    grant = page.locator('.folder-grant').first
                    expect(grant.get_by_role('switch', name='Read-only', exact=True)).to_be_checked()
                    grant.get_by_label('Name under /mnt', exact=True).press_sequentially('remove-me')
                    expect(grant.get_by_label('Name under /mnt', exact=True)).to_be_focused()
                    page.get_by_role('button', name='Add host folder', exact=True).click()
                    second = page.locator('.folder-grant').nth(1)
                    expect(second.get_by_label('Folder on your computer', exact=True)).to_be_focused()
                    stable_id = second.get_by_label('Name under /mnt', exact=True).get_attribute('id')
                    second.get_by_label('Name under /mnt', exact=True).press_sequentially('kept-name')
                    expect(second.get_by_label('Name under /mnt', exact=True)).to_be_focused()
                    page.get_by_role('button', name='Remove /mnt/remove-me, folder 1', exact=True).click()
                    expect(page.locator('.folder-grant')).to_have_count(1)
                    remaining = page.locator('.folder-grant').first
                    assert remaining.get_by_label('Name under /mnt', exact=True).get_attribute('id') == stable_id
                    expect(remaining.get_by_label('Name under /mnt', exact=True)).to_have_value('kept-name')
                    remaining.get_by_role('button', name='Browse host folder…', exact=True).click()
                    assert go(str(reference)).status == 200
                    with page.expect_response(lambda response: response.url.endswith('/api/creation/draft') and response.request.post_data_json.get('values',{}).get('extra_folders') == [{'source':str(reference), 'name':'kept-name', 'read_only':True}]) as final_grant:
                        page.get_by_role('button', name='Use this folder', exact=True).click()
                    assert final_grant.value.status == 200, final_grant.value.text()
                    expect(remaining.get_by_label('Folder on your computer', exact=True)).to_have_value(str(reference))
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
                    creation = next(row for row in app.store.list('drafts') if row['name'] == '@creation')
                    self_values = creation['sections'][0]['values']
                    assert self_values['extra_folders'] == [{'source': str(reference), 'name': 'kept-name', 'read_only': True}]
                    row = page.get_by_role('row').filter(has=page.get_by_text('example', exact=True))
                    row.get_by_role('button', name='Settings', exact=True).click()
                    page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Folders', exact=False).click()
                    legacy = page.locator('.folder-grant').first
                    expect(legacy.get_by_label('Folder on your computer', exact=True)).to_have_value(str(reference))
                    expect(legacy.get_by_role('switch', name='Read-only', exact=True)).to_be_checked()
                    page.get_by_role('button', name='Remove /mnt/legacy, folder 1', exact=True).click()
                    expect(page.locator('.folder-grant')).to_have_count(0)
                    start = page.get_by_role('textbox', name='Starting directory', exact=True)
                    page.get_by_role('button', name='Browse for Starting directory', exact=True).click()
                    expect(page.get_by_role('button', name='escape · Outside workspace', exact=True)).to_be_disabled()
                    expect(page.get_by_role('button', name='Up', exact=True)).to_be_disabled()
                    page.get_by_role('button', name='chosen', exact=True).click()
                    expect(page.get_by_text('Selected folder:', exact=False)).to_contain_text('chosen')
                    with page.expect_response(lambda response: response.url.endswith('/api/sandboxes/example/draft')) as saved:
                        page.get_by_role('button', name='Use this folder', exact=True).click()
                    assert saved.value.status == 200, saved.value.text()
                    expect(start).to_have_value('chosen')
                    page.get_by_role('button', name='Add host folder', exact=True).click()
                    page.get_by_role('button', name='Review all changes', exact=True).click()
                    expect(page.get_by_role('alert')).to_contain_text('Additional folder 1')
                    expect(page.locator('.folder-grant')).to_have_count(1)
                    grant = page.locator('.folder-grant').first
                    grant.get_by_label('Folder on your computer', exact=True).fill(str(reference))
                    grant.get_by_label('Name under /mnt', exact=True).fill('reference')
                    grant.get_by_role('switch', name='Read-only', exact=True).uncheck()
                    page.get_by_role('button', name='Review all changes', exact=True).click()
                    expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                    expect(page.get_by_text('chosen', exact=True)).to_be_visible()
                    expect(page.get_by_text('/mnt/reference · read and write', exact=False)).to_be_visible()
                    page.get_by_role('button', name='Back to editing', exact=True).click()
                    page.set_viewport_size({'width':390, 'height':844})
                    remove_grant = page.get_by_role('button', name='Remove /mnt/reference, folder 1', exact=True)
                    remove_grant.scroll_into_view_if_needed()
                    expect(remove_grant).to_be_visible()
                    rectangle = remove_grant.bounding_box()
                    assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0 and rectangle['x'] >= 0 and rectangle['x'] + rectangle['width'] <= 390
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(output / 'folder-grant-narrow.png'), full_page=True)
                    page.set_viewport_size({'width':1536, 'height':1024})
                    page.get_by_role('button', name='Browse for Starting directory', exact=True).click()
                    assert go('missing-typed-folder').status == 409
                    expect(page.get_by_role('dialog').get_by_role('alert')).to_contain_text('No such file')
                    expect(page.get_by_label('Folder path', exact=True)).to_have_value('missing-typed-folder')
                    expect(page.get_by_role('button', name='Use this folder', exact=True)).to_be_disabled()
                    page.set_viewport_size({'width': 390, 'height': 844})
                    long_path = 'missing/' + 'nested/' * 50
                    assert go(long_path).status == 409
                    expect(page.get_by_role('dialog').get_by_role('alert')).to_contain_text(long_path)
                    page.locator('.directory-list').evaluate('element => { element.scrollTop = element.scrollHeight; }')
                    assert go(long_path).status == 409
                    assert page.locator('.directory-list').evaluate('element => element.scrollTop') == 0
                    cancel = page.get_by_role('button', name='Cancel', exact=True)
                    expect(cancel).to_be_visible()
                    cancel_box = cancel.bounding_box()
                    assert cancel_box and cancel_box['width'] > 0 and cancel_box['height'] > 0 and cancel_box['y'] >= 0 and cancel_box['y'] + cancel_box['height'] <= 844
                    page.screenshot(path=str(output / 'long-path-error.png'), full_page=True)
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    page.get_by_role('button', name='Workspace root', exact=True).click()
                    expect(page.get_by_role('button', name='chosen', exact=True)).to_be_visible()
                    # A newer listing wins even while the prior success remains in flight.
                    page.get_by_label('Folder path', exact=True).fill(str(workspace / 'slow-success'))
                    with page.expect_request(lambda request: request.url.endswith('/api/folders/list')):
                        page.get_by_role('button', name='Go', exact=True).click()
                    assert entered.wait(10), 'The old directory read never entered its gate'
                    assert go(str(workspace / 'chosen')).status == 200
                    expect(page.get_by_text('Selected folder:', exact=False)).to_contain_text('chosen')
                    with page.expect_response(lambda response: response.url.endswith('/api/folders/list')):
                        released.set()
                    page.wait_for_function('path => window.__folderReads[path] === 1', arg=str(workspace / 'slow-success'))
                    expect(page.get_by_label('Folder path', exact=True)).to_have_value(str(workspace / 'chosen'))
                    expect(page.get_by_text('Selected folder:', exact=False)).to_contain_text('chosen')
                    # Typing, even without another Go, invalidates an old read.
                    entered.clear()
                    released.clear()
                    page.get_by_label('Folder path', exact=True).fill(str(workspace / 'slow-success'))
                    page.get_by_role('button', name='Go', exact=True).click()
                    assert entered.wait(10), 'The typed-path read never entered its gate'
                    page.get_by_label('Folder path', exact=True).fill('unfinished-path')
                    released.set()
                    page.wait_for_function('path => window.__folderReads[path] === 2', arg=str(workspace / 'slow-success'))
                    expect(page.get_by_label('Folder path', exact=True)).to_have_value('unfinished-path')
                    expect(page.get_by_role('button', name='Use this folder', exact=True)).to_be_disabled()
                    assert go(str(workspace / 'chosen')).status == 200
                    # An old failure after dismissal must not modify the form or a new modal.
                    page.get_by_label('Folder path', exact=True).fill(str(workspace / 'slow-error'))
                    with page.expect_request(lambda request: request.url.endswith('/api/folders/list')):
                        page.get_by_role('button', name='Go', exact=True).click()
                    assert failed_entered.wait(10), 'The delayed directory failure never entered its gate'
                    page.get_by_role('button', name='Cancel', exact=True).click()
                    expect(start).to_have_value('chosen')
                    page.get_by_role('button', name='Browse for Starting directory', exact=True).click()
                    expect(page.get_by_role('button', name='Use this folder', exact=True)).to_be_enabled()
                    with page.expect_response(lambda response: response.url.endswith('/api/folders/list') and response.status == 409):
                        failed_release.set()
                    page.wait_for_function('path => window.__folderReads[path] === 1', arg=str(workspace / 'slow-error'))
                    expect(page.get_by_role('dialog').get_by_role('alert')).to_have_count(0)
                    expect(page.get_by_label('Folder path', exact=True)).to_have_value('chosen')
                    page.set_viewport_size({'width': 390, 'height': 844})
                    select = page.get_by_role('button', name='Use this folder', exact=True)
                    expect(select).to_be_visible()
                    box = select.bounding_box()
                    assert box and box['width'] > 0 and box['height'] > 0 and box['y'] >= 0 and box['y'] + box['height'] <= 844
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(output / 'narrow.png'), full_page=True)
                    page.get_by_role('button', name='Cancel', exact=True).click()
                    assert (folder / 'config.json').read_bytes() == before
                    assert (workspace / 'private.env').read_text() == 'synthetic-private-file'
                    assert not errors, errors
                    result = {'status': 'passed', 'flows': ['New workspace picker and durable draft', 'cancel and focus restoration',
                        'empty folder rows autosave', 'row focus and identity survive edits and preceding removal', 'extra-folder picker reaches durable creation draft',
                        'legacy saved grant defaults stay visible until explicit removal',
                        'initial response preserves path selection and pasted text',
                        'failed review retains incomplete row', 'native mount summary includes canonical path and access mode',
                        'hidden directories and pagination reset', 'workspace-scoped relative selection and blocked outside link', 'actual native combined preview',
                        'missing path preserved and retry', 'old success after newer listing', 'typing invalidates pending read', 'old failure after modal replacement',
                        '390px modal geometry', 'saved configuration and files unchanged'], 'console_errors': errors}
                except Exception:
                    (output / 'failure.txt').write_text(page.locator('body').inner_text()[:18000])
                    page.screenshot(path=str(output / 'failure.png'), full_page=True)
                    raise
                finally:
                    browser.close()
        finally:
            released.set()
            failed_release.set()
            initial_release.set()
            server.should_exit = True
            thread.join(35)
            listener.close()
            assert not thread.is_alive(), 'Folder fixture HTTP controller did not stop'
    report.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output.resolve())

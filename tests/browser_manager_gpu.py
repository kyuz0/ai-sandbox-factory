"""Built Resources GPU controls: bounded choices, drafts, keyboard and setup errors."""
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
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import uvicorn
from ai_sandbox_factory import gpu_access, manager_application, manager_http
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update


def check(output):
    from playwright.sync_api import expect, sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    (output / 'result.json').unlink(missing_ok=True)
    rows = [{'id': f'nvidia:GPU-{index:08x}-1234-1234-1234-123456789abc',
             'label': f'Synthetic NVIDIA renderer {index:02d} with a long descriptive hardware name', 'device': ''}
            for index in range(12)]
    with tempfile.TemporaryDirectory(prefix='factory-browser-gpu-') as temporary, ExitStack() as cleanup:
        root = Path(temporary)
        state = root / 'state'
        folder = state / 'example'
        folder.mkdir(parents=True)
        workspace = root / 'workspace'
        workspace.mkdir()
        config = {'name': 'example', 'engine': 'podman', 'network': 'allowlist', 'options': {},
                  'model_providers': [], 'workspace': str(workspace), 'subagents': False,
                  'memory': '4g', 'gpus': [], 'profile': {'name': 'base'}}
        write_json(folder / 'config.json', config)
        before = (folder / 'config.json').read_bytes()
        (folder / 'allowlist.txt').write_text('')
        locks = root / 'locks'
        locks.mkdir()
        cleanup.enter_context(patch('ai_sandbox_factory.operation_locks.private_runtime_dir', return_value=locks))
        cleanup.enter_context(patch.object(gpu_access, 'inventory', return_value=(rows, [])))
        app = manager_application.Application(state)
        cleanup.callback(app.close)
        cleanup.enter_context(patch.object(app.service, 'inventory', return_value=[{'name': 'example',
            'workspace': str(workspace), 'profile': 'base', 'config': config, 'dev': 'missing', 'settings_request': {}}]))
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        http = manager_http.HTTP(state, f'http://127.0.0.1:{listener.getsockname()[1]}', application=app)
        server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(.01)
            with sync_playwright() as driver:
                browser = driver.chromium.launch()
                page = browser.new_page(viewport={'width': 1440, 'height': 900})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                stub_application_update(page)
                try:
                    page.goto(http.pair())
                    page.get_by_role('row').filter(has=page.get_by_text('example', exact=True)).get_by_role('button', name='Settings', exact=True).click()
                    navigation = page.get_by_role('navigation', name='Settings areas')
                    navigation.get_by_role('button', name='Resources', exact=False).click()
                    group = page.locator('[data-control="resources"] details').filter(has=page.locator('summary').filter(has_text='GPU access')).first
                    summary = group.locator(':scope > summary')
                    expect(summary).to_contain_text('Off')
                    expect(group.get_by_role('checkbox').first).not_to_be_visible()
                    summary.focus()
                    page.keyboard.press('Enter')
                    expect(group.get_by_role('checkbox')).to_have_count(8)
                    group.get_by_role('checkbox').first.check()
                    group.get_by_role('button', name='Next', exact=True).click()
                    expect(group.get_by_role('checkbox')).to_have_count(4)
                    group.get_by_role('checkbox').last.check()
                    search = group.get_by_role('textbox', name='Search GPUs')
                    search.fill(rows[11]['id'])
                    expect(group.get_by_role('checkbox')).to_have_count(1)
                    expect(group.get_by_role('checkbox')).to_be_checked()
                    search.fill('')
                    summary.focus()
                    page.keyboard.press('Enter')
                    expect(summary).to_contain_text('2 selected')
                    navigation.get_by_role('button', name='Folders', exact=True).click()
                    navigation.get_by_role('button', name='Resources', exact=False).click()
                    if group.get_attribute('open') is None:
                        summary.click()
                    expect(summary).to_contain_text('2 selected')
                    for width in (1440, 820, 390):
                        page.set_viewport_size({'width': width, 'height': 900})
                        group.scroll_into_view_if_needed()
                        assert_page_width(page)
                        assert_action_groups(page)
                        for control in group.get_by_role('checkbox').all():
                            rectangle = control.bounding_box()
                            assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0
                            assert rectangle['x'] >= 0 and rectangle['x'] + rectangle['width'] <= width
                        page.screenshot(path=str(output / f'gpu-resources-{width}.png'), full_page=True)
                    with patch.object(gpu_access, 'validate', side_effect=ValueError('Synthetic GPU setup is unavailable. Check the host driver.')):
                        with page.expect_response(lambda response: response.url.endswith('/preview')) as pending:
                            page.get_by_role('button', name='Review all changes', exact=True).click()
                        assert pending.value.status == 409
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic GPU setup is unavailable')
                    expect(summary).to_contain_text('2 selected')
                    assert (folder / 'config.json').read_bytes() == before
                    assert not app.store.list('jobs')
                    group.get_by_role('button', name='Clear all', exact=True).click()
                    expect(summary).to_contain_text('Off')
                    assert not errors, errors
                    (output / 'result.json').write_text(json.dumps({'status': 'passed', 'widths': [1440, 820, 390],
                        'paging': True, 'identity_search': True, 'keyboard_disclosure': True,
                        'draft_preserved': True, 'setup_error_preserved': True, 'console_errors': errors}, indent=2))
                except BaseException:
                    (output / 'failure.txt').write_text(page.locator('body').inner_text())
                    page.screenshot(path=str(output / 'failure.png'), full_page=True)
                    raise
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(15)
            listener.close()
            assert not thread.is_alive()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output)

"""Exercise packaged CLI recipes, recoverable package drafts and exact lifecycle admission."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager_http, manager_lifecycle, sandbox
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update
from test_manager_packages import PackageActions


def workflow(url, name, output):
    """Use the same production browser entry point in the synthetic and live APT fixtures."""
    output.mkdir(parents=True, exist_ok=True)
    (output / 'result.json').unlink(missing_ok=True)
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        context = browser.new_context(viewport={'width':1440,'height':900}, reduced_motion='reduce',
                                      permissions=['clipboard-read','clipboard-write'])
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        stub_application_update(page)
        page.goto(url)
        def choose(label):
            page.get_by_role('button', name=f'More actions for {name}', exact=True).click()
            item = page.get_by_role('menuitem', name=label, exact=True)
            item.focus()
            page.keyboard.press('Enter')
        def sizes(stem, target):
            for width, height in ((1440, 900), (820, 900), (390, 844)):
                page.set_viewport_size({'width':width, 'height':height})
                rect = target.bounding_box()
                assert rect and rect['width'] > 0 and rect['height'] > 0
                assert rect['x'] >= 0 and rect['x'] + rect['width'] <= width + 1, (stem, rect)
                assert_page_width(page)
                assert_action_groups(page)
                page.screenshot(path=str(output / f'{stem}-{width}.png'))
            page.set_viewport_size({'width':1440,'height':900})
        try:
            held = []
            page.route('**/cli-recipe', lambda route: held.append((route, route.fetch())))
            choose('CLI commands')
            status = page.get_by_role('status').filter(has_text='Reading saved settings')
            expect(status.locator('svg')).to_be_visible()
            page.get_by_role('button', name='Sandboxes', exact=True).last.click()
            deadline = time.monotonic() + 10
            while not held:
                assert time.monotonic() < deadline
                page.wait_for_timeout(10)
            route, received = held.pop()
            with page.expect_response(lambda response: response.url.endswith('/cli-recipe')) as delayed:
                route.fulfill(response=received)
            delayed.value.finished()
            expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
            expect(page.get_by_role('button', name='Copy commands')).to_have_count(0)
            page.unroute('**/cli-recipe')
            choose('CLI commands')
            commands = page.get_by_label('CLI commands', exact=True)
            original = commands.input_value()
            assert 'create' in original
            sizes('commands', commands)
            page.get_by_role('button', name='Copy commands', exact=True).click()
            expect(page.get_by_text('Commands copied.', exact=True)).to_be_visible()
            assert page.evaluate('navigator.clipboard.readText()') == original
            page.get_by_role('button', name='Sandboxes', exact=True).last.click()
            choose('Install system packages')
            field = page.get_by_label('Debian package names', exact=True)
            field.fill('hello,  hello,, --invalid')
            page.get_by_role('button', name='Review package installation', exact=True).click()
            expect(page.get_by_role('alert').filter(has_text='Invalid Debian package names')).to_be_visible()
            expect(field).to_have_value('hello,  hello,, --invalid')
            with page.expect_response(lambda response: response.url.endswith('/package-draft')) as saved:
                field.fill('hello,  hello,, ')
            assert saved.value.status == 200
            sizes('packages', field)
            page.get_by_role('button', name='Discard this draft…', exact=True).click()
            dialog = page.get_by_role('dialog')
            expect(dialog).to_contain_text(name)
            page.keyboard.press('Escape')
            expect(field).to_have_value('hello,  hello,, ')
            page.get_by_role('button', name='Sandboxes', exact=True).last.click()
            choose('Install system packages')
            page.get_by_text('Saved package drafts', exact=True).click()
            page.get_by_role('button',name='Resume draft',exact=True).click()
            expect(field).to_have_value('hello,  hello,, ')
            page.get_by_role('button', name='Review package installation', exact=True).click()
            expect(page.get_by_text(f'Install hello in {name}.', exact=True)).to_be_visible()
            expect(page.get_by_text('A failed or interrupted install can leave some packages installed.', exact=False)).to_be_visible()
            install = page.get_by_role('button', name='Install reviewed packages', exact=True)
            sizes('package-review', install)
            receipt = {}
            def lose_reply(route):
                response = route.fetch()
                assert response.status == 200, response.text()
                receipt.update(body=route.request.post_data_json, job=response.json())
                route.fulfill(response=response, json={**response.json(),'invocation':'bad-reply'})
            page.route('**/lifecycle-apply', lose_reply)
            install.click()
            expect(page.get_by_role('alert').filter(has_text='did not confirm')).to_be_visible()
            page.unroute('**/lifecycle-apply')
            page.reload()
            choose('Install system packages')
            retry = page.get_by_role('button', name='Retry exact submission', exact=True)
            expect(retry).to_be_enabled()
            expect(page.get_by_role('button', name='Discard this draft…')).to_have_count(0)
            with page.expect_response(lambda response: response.url.endswith('/lifecycle-apply')) as resumed:
                retry.click()
            assert resumed.value.request.post_data_json == receipt['body']
            job = resumed.value.json()
            assert job['id'] == receipt['job']['id']
            row = page.locator(f'[data-job-id="{job["id"]}"]')
            expect(row).to_contain_text('Completed', timeout=300000)
            row.get_by_role('button', name='View details').click()
            expect(page.locator(f'[data-job-details="{job["id"]}"]')).to_contain_text('Packages installed.')
            page.get_by_role('button', name='Close details').click()
            page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
            choose('Install system packages')
            page.get_by_text('Saved package drafts', exact=True).click()
            page.get_by_role('button', name='Resume draft', exact=True).click()
            expect(field).to_have_value('hello,  hello,, ')
            page.get_by_role('button', name='Discard this draft…', exact=True).click()
            with page.expect_response(lambda response: response.url.endswith('/discard')) as deleted:
                page.get_by_role('dialog').get_by_role('button', name='Discard this draft', exact=True).click()
            assert deleted.value.status == 200
            expect(field).to_have_value('')
            expect(page.get_by_text('Saved package drafts', exact=True)).to_have_count(0)
            assert not errors, errors
            (output/'result.json').write_text(json.dumps({'status':'passed','jobs':1,'model_calls':0,
                'flows':['native CLI recipe and clipboard','package draft recovery','normalized review',
                         'lost admission reply, cold reload and exact retry','confirmed package job']},indent=2)+'\n')
        except BaseException:
            (output / 'failure-dom.txt').write_text(page.locator('body').inner_text())
            page.screenshot(path=str(output / 'failure.png'))
            raise
        finally:
            browser.close()


def check(output):
    fixture = PackageActions()
    try:
        fixture.setUp()
        with ExitStack() as cleanup:
            fixture.config.update(primary_agent='codex',profile={'name':'base','path':str(fixture.root/'base')})
            write_json(fixture.state/'config.json',fixture.config)
            cleanup.enter_context(patch.object(fixture.app.service,'inventory',autospec=True,return_value=[{
                'name':'example','workspace':fixture.config['workspace'],'profile':'base','config':fixture.config,
                'dev':'running','settings_request':{}}]))
            cleanup.enter_context(patch.object(sandbox,'inspect',autospec=True,return_value=fixture.container))
            def native_run(argv, **kwargs):
                assert argv[-2:] == ['factory-apt','hello'] and 'owned-container' in argv, argv
                return subprocess.CompletedProcess(argv,0)
            apt = cleanup.enter_context(patch.object(sandbox,'run',autospec=True,side_effect=native_run))
            fixture.launch.side_effect=lambda store, job, fd: manager_lifecycle.execute(store.root,job['id'],os.dup(fd))
            listener = socket.socket()
            listener.bind(('127.0.0.1',0))
            origin = f'http://127.0.0.1:{listener.getsockname()[1]}'
            http = manager_http.HTTP(fixture.root,origin,application=fixture.app)
            server = uvicorn.Server(uvicorn.Config(http.app(),log_level='warning',access_log=False))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
            thread.start()
            try:
                deadline = time.monotonic()+15
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < deadline
                    time.sleep(.01)
                workflow(http.pair(),'example',output)
                assert apt.call_count == 1 and fixture.launch.call_count == 1
            finally:
                server.should_exit=True
                thread.join(15)
                assert not thread.is_alive()
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    check(parser.parse_args().output.resolve())

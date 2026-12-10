"""Inspect native cleanup reviews through New without approving synthetic deletion."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import uvicorn
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager_http
from manager_geometry import assert_action_groups, assert_modal_actions, assert_page_width, stub_application_update
from test_manager import ManagerFixture


class Fixture(ManagerFixture, unittest.TestCase):
    pass


def geometry(page, dialog, width):
    assert_page_width(page)
    assert_action_groups(page)
    outer = dialog.bounding_box()
    footer = dialog.locator('.cleanup-actions').bounding_box()
    content = dialog.locator('.cleanup-content').bounding_box()
    assert outer and footer and content and min(outer['width'], footer['width'], content['width']) > 0
    assert outer['x'] >= 0 and outer['x'] + outer['width'] <= width + 1
    assert outer['y'] >= 0 and outer['y'] + outer['height'] <= 901
    assert content['y'] + content['height'] <= footer['y'] + 1, 'Review content obscures its footer'
    for button in dialog.locator('.cleanup-actions').get_by_role('button').all():
        rectangle = button.bounding_box()
        assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0
        assert button.evaluate('''element => {
            const r=element.getBoundingClientRect();
            const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
            return hit===element || element.contains(hit);
        }'''), 'A footer control is occluded'


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    fixture = Fixture()
    fixture.setUp()
    try:
        with ExitStack() as cleanup:
            cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(fixture.root / 'host-config'),
                                             SANDBOX_REGISTRY_DIR=str(fixture.root / 'registry')))
            cleanup.enter_context(patch.object(fixture.app.service, 'inventory', autospec=True, return_value=[]))
            forbidden = cleanup.enter_context(patch.object(fixture.app, 'creation_cleanup_apply', autospec=True,
                side_effect=AssertionError('Synthetic layout review must never be applied')))
            project = fixture.root / 'project'
            project.mkdir()
            name = 'layout-recipient'
            groups = [{'kind': kind, 'label': kind.capitalize(),
                'names': [f'pi-sandbox-factory-{name}-{kind}-{index:02}-' + 'long-resource-name-' * 6 for index in range(31)],
                'warnings': [f'All listed {kind} will be permanently deleted. Existing user work must be backed up first.'],
                'backup': ['podman volume export ' + 'private-volume-' * 12 + ' --output new-backup.tar'] if kind == 'volumes' else []}
                for kind in ('containers', 'volumes', 'networks')]
            review = {'id': 'a' * 32, 'instance': 'b' * 32, 'name': name, 'title': 'Delete conflicting creation resources',
                'action': 'conflicts', 'confirmation': name, 'available': False, 'groups': groups,
                'summary': ['Delete only the exact reviewed resources. Creation does not start after cleanup.'],
                'kept': ['Host project files, creation drafts and entered private setup values are kept.']}
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            http = manager_http.HTTP(fixture.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=fixture.app)
            server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < deadline, 'Cleanup layout controller did not start'
                    time.sleep(.01)
                with sync_playwright() as driver, driver.chromium.launch() as browser:
                    page = browser.new_page(viewport={'width': 1440, 'height': 900}, reduced_motion='reduce')
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    stub_application_update(page)
                    held = []
                    mode = ['hold']
                    previews = []
                    def preview(route):
                        previews.append(route.request.post_data_json)
                        if mode[0] == 'hold':
                            held.append(route)
                        elif mode[0] == 'error':
                            route.fulfill(status=409, json={'error': 'The resource list changed. Review it again.'})
                        else:
                            route.fulfill(json=review)
                    page.route('**/api/creation/cleanup-review', preview)
                    page.goto(http.pair())
                    expect(page).to_have_title('AI Sandbox Factory')
                    expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    expect(page.get_by_role('heading', name='New sandbox', exact=True)).to_be_visible()
                    page.get_by_label('Sandbox name', exact=True).fill(name)
                    folders = page.locator('details.creation-group[data-category-id="folders"]')
                    if folders.get_attribute('open') is None:
                        folders.locator(':scope > summary').click()
                    page.get_by_label('Workspace folder', exact=True).fill(str(project))
                    trigger = page.get_by_role('button', name='Review name conflicts…', exact=True)
                    expect(trigger).to_be_enabled()
                    trigger.click()
                    dialog = page.locator('dialog.cleanup-dialog')
                    expect(dialog.get_by_text('Reading the exact cleanup scope…', exact=True)).to_be_visible()
                    expect(dialog.locator('.spin')).to_be_visible()
                    expect(dialog.get_by_role('heading')).to_be_focused()
                    for width in (1440, 820, 390):
                        page.set_viewport_size({'width': width, 'height': 900})
                        geometry(page, dialog, width)
                        page.screenshot(path=str(output / f'loading-{width}.png'))
                    deadline = time.monotonic() + 15
                    while not held:
                        assert time.monotonic() < deadline, 'Cleanup preview never reached its explicit gate'
                        page.wait_for_timeout(10)
                    held.pop().fulfill(json=review)
                    expect(dialog.get_by_role('heading', name=review['title'])).to_be_visible()
                    expect(dialog.get_by_role('button', name='Delete listed resources', exact=True)).to_be_disabled()
                    assert_modal_actions(page, dialog, dialog.get_by_role('button', name='Back', exact=True), output=output / 'cleanup-review', require_scroll=True)
                    for width in (1440, 820, 390):
                        page.set_viewport_size({'width': width, 'height': 900})
                        for kind in ('containers', 'volumes', 'networks'):
                            tab = dialog.get_by_role('tab', name=f'{kind.capitalize()} (31)', exact=False)
                            tab.scroll_into_view_if_needed()
                            tab.focus()
                            tab.press('Enter')
                            expect(tab).to_have_attribute('aria-selected', 'true')
                            table = dialog.get_by_role('table', name=f'Conflicting {kind}', exact=True)
                            expect(table.get_by_role('row')).to_have_count(26)
                            expect(dialog.get_by_text('1–25 of 31 items', exact=True)).to_be_visible()
                            first = table.get_by_role('button').first
                            first.scroll_into_view_if_needed()
                            if kind == 'containers':
                                page.screenshot(path=str(output / f'list-{width}.png'))
                            first.focus()
                            first.press('Enter')
                            details = page.locator('dialog.collection-details')
                            expect(details.get_by_role('heading')).to_have_text(groups[['containers','volumes','networks'].index(kind)]['names'][0])
                            rectangle = details.bounding_box()
                            assert rectangle and rectangle['width'] > 0 and rectangle['x'] >= 0
                            assert rectangle['x'] + rectangle['width'] <= width + 1
                            assert rectangle['y'] >= 0 and rectangle['y'] + rectangle['height'] <= 901
                            assert details.evaluate('element => element.scrollWidth <= element.clientWidth + 1'), 'Long Details content spills horizontally'
                            assert details.get_by_role('heading').evaluate('element => { const style=getComputedStyle(element); return element.getBoundingClientRect().height <= parseFloat(style.lineHeight)*2+1; }'), 'Repeated full name makes the Details title oversized'
                            expect(details.locator('dd').first).to_have_text(groups[['containers','volumes','networks'].index(kind)]['names'][0])
                            if kind == 'containers':
                                page.screenshot(path=str(output / f'details-{width}.png'))
                            details.press('Escape')
                            expect(details).to_have_count(0)
                            expect(first).to_be_focused()
                            search = dialog.get_by_role('searchbox', name=f'Search Conflicting {kind}', exact=True)
                            search.fill(f'{kind}-30-')
                            expect(table.get_by_role('row')).to_have_count(2)
                            expect(dialog.get_by_text('1–1 of 1 matching (31 total)', exact=True)).to_be_visible()
                            search.fill('no-matching-resource')
                            expect(dialog.get_by_text('No matching items. Change your search to see more.', exact=True)).to_be_visible()
                            search.fill('')
                            dialog.get_by_role('button', name='Next page', exact=True).click()
                            expect(dialog.get_by_text('26–31 of 31 items', exact=True)).to_be_visible()
                            expect(table.get_by_role('row')).to_have_count(7)
                            dialog.get_by_role('button', name='Previous page', exact=True).click()
                            if kind == 'volumes':
                                summary = dialog.locator('summary').filter(has_text='Back up volumes before deletion')
                                summary.click()
                                expect(dialog.locator('pre')).to_be_visible()
                            checkbox = dialog.get_by_role('checkbox')
                            checkbox.check()
                            geometry(page, dialog, width)
                            page.screenshot(path=str(output / f'{kind}-{width}.png'))
                        field = dialog.get_by_label(f'Type {name} to confirm deletion', exact=True)
                        field.fill('wrong-target')
                        expect(dialog.get_by_role('button', name='Delete listed resources', exact=True)).to_be_disabled()
                        field.fill(name)
                        expect(dialog.get_by_role('button', name='Delete listed resources', exact=True)).to_be_enabled()
                        geometry(page, dialog, width)
                        page.screenshot(path=str(output / f'consent-{width}.png'))
                    # Arrow keys move focus only; Enter selects, without mutation.
                    first_tab = dialog.get_by_role('tab').first
                    first_tab.focus()
                    first_tab.press('End')
                    expect(dialog.get_by_role('tab').last).to_be_focused()
                    dialog.press('Escape')
                    expect(dialog).to_have_count(0)
                    expect(trigger).to_be_focused()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value(name)
                    mode[0] = 'error'
                    trigger.click()
                    expect(dialog.get_by_role('alert')).to_contain_text('The resource list changed')
                    for width in (1440, 820, 390):
                        page.set_viewport_size({'width': width, 'height': 900})
                        geometry(page, dialog, width)
                        page.screenshot(path=str(output / f'error-{width}.png'))
                    mode[0] = 'review'
                    dialog.get_by_role('button', name='Read cleanup scope again', exact=True).click()
                    expect(dialog.get_by_role('heading', name=review['title'])).to_be_visible()
                    expect(dialog.get_by_role('checkbox')).not_to_be_checked()
                    expect(dialog.get_by_label(f'Type {name} to confirm deletion', exact=True)).to_have_value('')
                    dialog.press('Escape')
                    # An unreadable uncertain receipt cannot be bypassed by a fresh review.
                    receipt_key = f'factory-manager-creation-cleanup-v1:{fixture.app.store.identity}:{name}:' + 'c' * 32
                    page.evaluate('([key, value]) => { sessionStorage.setItem(key, value); }', [receipt_key, '{unreadable-fixture'])
                    previous_previews = len(previews)
                    trigger.click()
                    expect(dialog.get_by_role('alert')).to_contain_text('unreadable')
                    dialog.get_by_role('button', name='Read cleanup scope again', exact=True).click()
                    expect(dialog.get_by_role('alert')).to_contain_text('unreadable')
                    expect(dialog.get_by_role('button', name='Read cleanup scope again', exact=True)).to_be_enabled()
                    expect(dialog.get_by_role('button', name='Delete listed resources', exact=True)).to_have_count(0)
                    assert len(previews) == previous_previews, 'Fresh review bypassed an unreadable cleanup receipt'
                    assert page.evaluate('key => sessionStorage.getItem(key)', receipt_key) == '{unreadable-fixture'
                    dialog.press('Escape')
                    page.evaluate('key => { sessionStorage.removeItem(key); }', receipt_key)
                    forbidden.assert_not_called()
                    assert not errors, errors
                    assert previews and all(set(value) == {'draft', 'revision'} for value in previews)
                    report.write_text(json.dumps({'status': 'passed', 'browser': 'Chromium; Browser plugin not available',
                        'widths': [1440, 820, 390], 'apply_calls': 0, 'preview_calls': len(previews), 'errors': errors,
                        'checks': ['real New entry and saved public draft', '31 long names in each native kind',
                            'manual keyboard tabs', 'details complete value and focus return', 'search/count/empty/paging',
                            'per-kind acknowledgement retention', 'typed target gate', 'modal/footer geometry and hit targets',
                            'loading spinner', 'error and explicit retry', 'Escape keeps original form', 'fresh consent after review',
                            'unreadable receipt cannot bypass uncertain operation'],
                        'limits': 'Synthetic preview only. No cleanup Apply, containers, model requests or deletion.'}, indent=2))
            finally:
                server.should_exit = True
                thread.join(timeout=20)
                assert not thread.is_alive(), 'Cleanup layout controller did not stop'
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

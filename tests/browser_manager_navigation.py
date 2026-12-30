"""Built navigation preserves drafts and rejects superseded settings responses."""
import argparse
import asyncio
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

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from manager_geometry import assert_action_groups, assert_modal_actions, assert_page_width, stub_application_update
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager_http
from test_manager import ManagerFixture


class Fixture(ManagerFixture, unittest.TestCase):
    pass


def check_activity(page, navigation, collector, output):
    """Feed synthetic companion lines through the manager's real snapshot and live stream."""
    target = {'source': 'inference', 'sandbox': 'example', 'agent': 'pi', 'container': 'example-inference'}
    busy = 'api.example.test/' + 'a' * 165

    def publish(start, stop, distinct=0):
        for i in range(start, stop):
            line = json.dumps({'event': 'activity', 'method': 'POST', 'status': 200,
                'destination': f'host-{i}.example.test' if i < start + distinct else busy,
                'request_id': f'request-{i}', 'time': '2026-12-29T12:00:00Z',
                'message': 'Detail line\n' * 20 if i == 500 else f'Connection {i}'})
            assert collector.ingest_line(target, line)

    view = page.locator('.activity-view')

    def fail_first_stream(route):
        expect(view.get_by_text('Connecting to activity streams…')).to_be_visible()
        route.fulfill(status=503, json={'error': 'Synthetic stream unavailable'})

    publish(1, 501, distinct=75)
    page.route('**/api/activity/stream?*', fail_first_stream, times=1)
    navigation.get_by_role('button', name='Activity', exact=True).click()
    expect(view.get_by_text('Live stream unavailable', exact=False)).to_be_visible()
    expect(view.locator('.activity-group-row')).to_have_count(25)
    view.get_by_role('button', name='Dismiss activity notice').click()
    expect(view.get_by_role('alert')).to_have_count(0)
    view.get_by_role('button', name='Reconnect', exact=True).click()
    expect(view.locator('.activity-connection')).to_have_attribute('data-state', 'live')

    async def send(*args):
        publish(*args)

    def stream(*args):
        loop = collector._discovery_task.get_loop()
        asyncio.run_coroutine_threadsafe(send(*args), loop).result(timeout=10)

    toggle = view.get_by_role('button', name='Group by destination')
    expand = view.get_by_role('button', name=f'Expand {busy}', exact=True)
    expand.press('Enter')
    rows = view.locator('.activity-child-row')
    expect(rows).to_have_count(25)
    child_pages = view.get_by_role('navigation', name=f'Events for {busy}')
    child_pages.get_by_role('button', name='Show more').press('Enter')
    expect(rows).to_have_count(25)
    expect(rows.first).to_contain_text('Connection 475')
    child_pages.get_by_role('button', name='Previous page').click()
    expect(rows.first).to_contain_text('Detail line')
    search = view.get_by_label('Search activity')
    search.fill('request-500')
    expect(rows).to_have_count(1)
    expect(child_pages).to_have_count(0)
    search.fill('')
    expect(rows).to_have_count(25)
    dialog = page.get_by_role('dialog', name='Activity details')
    close = dialog.get_by_role('button', name='Close activity details')
    trigger = rows.first.get_by_role('button', name='View')
    trigger.press('Enter')
    expect(dialog).to_contain_text('request-500')
    assert_modal_actions(page, dialog, close, output=output / 'activity-details', require_scroll=True)
    close.click()
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    for width, height in ((1440, 900), (820, 700), (390, 650)):
        page.set_viewport_size({'width': width, 'height': height})
        for grouped in (True, False):
            expect(toggle).to_have_attribute('aria-pressed', str(grouped).lower())
            assert_page_width(page)
            assert_action_groups(page, selector='.activity-actions, .activity-pager')
            assert view.locator('.activity-table').evaluate('''table => {
                if (table.scrollWidth > table.clientWidth + 1) return false;
                const cells = [...table.querySelectorAll('td, th')].filter(c => c.getClientRects().length);
                return cells.length > 0 && cells.every(c => c.clientWidth > 0 && c.clientHeight > 0 &&
                    c.scrollWidth <= c.clientWidth + 1);
            }'''), f'Activity cells overflow at {width}px'
            trigger_or_flat = view.get_by_role('button', name='View', exact=True).first
            trigger_or_flat.press('Enter')
            expect(dialog).to_contain_text('request-500')
            page.keyboard.press('Escape')
            expect(dialog).to_be_hidden()
            expect(trigger_or_flat).to_be_focused()
            toggle.press('Space')
    page.set_viewport_size({'width': 1440, 'height': 900})
    trigger.press('Enter')
    expect(dialog).to_contain_text('request-500')
    stream(501, 526, 25)
    expect(rows).to_have_count(0)
    expect(dialog).to_contain_text('request-500')
    page.keyboard.press('Escape')
    expect(view.locator('.activity-sort-button')).to_be_focused()

    # Fill the live window, then evict the 75 oldest single-event destinations.
    stream(526, 1001)
    expect(view.locator('.activity-status-bar')).to_contain_text('101 destinations (1000 events)', timeout=15000)
    pager = view.get_by_role('navigation', name='Activity pagination')
    for _ in range(4):
        pager.get_by_role('button', name='Next page').click()
    expect(pager).to_contain_text('Page 5 of 5')
    stream(1001, 1076)
    expect(view.locator('.activity-status-bar')).to_contain_text('26 destinations (1000 events)')
    expect(pager).to_contain_text('Page 2 of 2')
    pager.get_by_role('button', name='Previous page').click()
    expect(pager).to_contain_text('Page 1 of 2')
    expect(rows).to_have_count(25)
    navigation.get_by_role('button', name='Sandboxes', exact=True).click()
    expect(view).to_have_count(0)


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    fixture = Fixture()
    try:
        fixture.setUp()
        workspace = Path(fixture.config['workspace'])
        workspace.mkdir()
        (workspace / 'user.txt').write_text('Keep navigation fixture work.')
        with ExitStack() as cleanup:
            cleanup.enter_context(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(fixture.root / 'host-config'),
                'SANDBOX_REGISTRY_DIR': str(fixture.root / 'registry')}))
            cleanup.enter_context(patch.object(fixture.app.service, 'inventory', autospec=True, return_value=[{
                'name': 'example', 'workspace': str(workspace), 'profile': 'base', 'config': fixture.config,
                'dev': 'missing', 'settings_request': {}}]))
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            http = manager_http.HTTP(fixture.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=fixture.app)
            cleanup.enter_context(patch.object(http.activity, '_discover_targets', return_value=({}, [], [], [])))
            server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < deadline, 'Navigation controller did not become ready'
                    time.sleep(.01)
                with sync_playwright() as playwright, ExitStack() as browser_owner:
                    browser = playwright.chromium.launch()
                    browser_owner.callback(browser.close)
                    page = browser.new_page(viewport={'width': 1536, 'height': 1024}, reduced_motion='reduce')
                    errors = []
                    console_errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.on('console', lambda message: console_errors.append((message.text, message.location.get('url', '')))
                            if message.type == 'error' else None)
                    stub_application_update(page)
                    page.goto(http.pair())
                    expect(page).to_have_title('AI Sandbox Factory')
                    navigation = page.get_by_role('navigation', name='Main navigation')

                    def settings():
                        navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                        page.get_by_role('row').filter(has=page.get_by_text('example', exact=True)).get_by_role('button', name='Settings', exact=True).click()
                        expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
                        page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Resources & environment', exact=False).click()

                    settings()
                    draft = []
                    page.route('**/api/sandboxes/example/draft', lambda route: draft.append(route))
                    page.get_by_label('Memory limit', exact=True).fill('9g')
                    deadline = time.monotonic() + 10
                    while not draft:
                        assert time.monotonic() < deadline, 'Edited draft never reached its controlled save'
                        page.wait_for_timeout(10)
                    navigation.get_by_role('button', name='Library', exact=True).click()
                    expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
                    expect(page.get_by_label('Memory limit', exact=True)).to_have_value('9g')
                    rejected = draft.pop()
                    draft_id = rejected.request.post_data_json['id']
                    rejected.fulfill(status=503, json={'error': 'Synthetic draft storage unavailable'})
                    expect(page.get_by_role('status').filter(has_text='Navigation paused')).to_be_visible()
                    notice = page.get_by_role('status').filter(has_text='Navigation paused').bounding_box()
                    requests = page.get_by_role('button', name='Requests', exact=True).bounding_box()
                    assert notice and requests and notice['width'] > 0 and requests['width'] > 0
                    assert notice['y'] >= requests['y'] + requests['height'], 'Global feedback overlaps Requests'
                    expect(page.get_by_label('Memory limit', exact=True)).to_have_value('9g')
                    page.unroute('**/api/sandboxes/example/draft')
                    with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/draft')
                            and response.request.post_data_json.get('id') == draft_id) as retried:
                        page.get_by_role('button', name='Retry saving', exact=True).click()
                    assert retried.value.status == 200, retried.value.text()
                    navigation.get_by_role('button', name='Library', exact=True).click()
                    expect(page.get_by_role('heading', name='Library', exact=True)).to_be_visible()
                    saved = fixture.app.draft(draft_id)
                    assert any(section['values'].get('memory') == '9g' for section in saved['sections'])
                    navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                    held = []
                    page.route('**/api/sandboxes/example/settings', lambda route: held.append((route, route.fetch())))
                    page.get_by_role('row').filter(has=page.get_by_text('example', exact=True)).get_by_role('button', name='Settings', exact=True).click()
                    deadline = time.monotonic() + 10
                    while not held:
                        assert time.monotonic() < deadline, 'Settings read never reached its controlled reply'
                        page.wait_for_timeout(10)
                    navigation.get_by_role('button', name='Jobs', exact=True).click()
                    expect(page.get_by_role('heading', name='Jobs', exact=True)).to_be_visible()
                    route, response = held.pop()
                    with page.expect_response(lambda reply: reply.url.endswith('/settings')) as delivered:
                        route.fulfill(response=response)
                    delivered.value.finished()
                    page.evaluate("""async () => {
                        await new Promise(resolve => requestAnimationFrame(resolve));
                        await new Promise(resolve => requestAnimationFrame(resolve));
                    }""")
                    expect(page.get_by_role('heading', name='Jobs', exact=True)).to_be_visible()
                    expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_have_count(0)
                    page.unroute('**/api/sandboxes/example/settings')
                    navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                    page.route('**/api/sandboxes/example/settings', lambda route: route.fulfill(status=503,
                        json={'error': 'Synthetic settings read unavailable'}), times=1)
                    page.get_by_role('row').filter(has=page.get_by_text('example', exact=True)).get_by_role('button', name='Settings', exact=True).click()
                    expect(page.get_by_role('status').filter(has_text='Synthetic settings read unavailable')).to_be_visible()
                    expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
                    expect(page.get_by_role('button', name='Retry saving', exact=True)).to_have_count(0)
                    page.set_viewport_size({'width': 390, 'height': 844})
                    retry = page.get_by_role('button', name='Retry opening', exact=True)
                    retry.scroll_into_view_if_needed()
                    rectangle = retry.bounding_box()
                    assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(output / 'navigation-retry-narrow.png'))
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    page.get_by_role('button', name='Retry opening', exact=True).click()
                    expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
                    page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Resources & environment', exact=False).click()
                    page.locator('details.saved-drafts summary').click()
                    page.locator(f'[data-draft-id="{draft_id}"]').get_by_role('button', name='Resume draft', exact=True).click()
                    expect(page.get_by_label('Memory limit', exact=True)).to_have_value('9g')
                    navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_role('button', name='Expert', exact=True).click()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_be_visible()
                    page.get_by_role('button', name='Requests', exact=True).click()
                    expect(page.get_by_role('heading', name='Settings requests', exact=True)).to_be_visible()
                    navigation.get_by_role('button', name='Library', exact=True).click()
                    expect(page.get_by_role('tablist', name='Library areas')).to_be_visible()
                    expect(navigation.get_by_role('button', name='Browser access', exact=True)).to_have_count(0)
                    check_activity(page, navigation, http.activity, output)
                    assert not errors, errors
                    unexpected = [(text, url) for text, url in console_errors
                                  if not (url.endswith(('/draft', '/settings', '/activity/stream?limit=500')) and '503' in text)]
                    assert not unexpected, unexpected
                    assert (workspace / 'user.txt').read_text() == 'Keep navigation fixture work.'
                    result = {'status': 'passed', 'flows': ['failed save blocks navigation and retains input',
                        'retry flush preserves acknowledged draft', 'old settings response cannot replace newer page',
                        'settings load failure has its own working retry', 'saved draft recovery',
                        'narrow retry feedback has separated actions',
                        'exclusive creation/requests/Library views', 'activity paging, live focus recovery and details'],
                        'console_errors': errors,
                        'expected_transport_errors': console_errors}
            finally:
                server.should_exit = True
                thread.join(30)
                assert not thread.is_alive(), 'Navigation controller did not stop'
    finally:
        fixture.doCleanups()
    report.write_text(json.dumps(result) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

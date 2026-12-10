"""One-click Open through actual admission, with synthetic prepared-editor effects."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
from ai_sandbox_factory import browser_editor, browser_shell, editor_settings, manager_http, manager_jobs, manager_lifecycle, sandbox
from test_manager_lifecycle import Lifecycle
from manager_geometry import assert_action_groups, assert_page_width


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    fixture = Lifecycle()
    try:
        fixture.setUp()
        editor_settings.save(fixture.state, {'mode': 'browser'})
        launches = []
        terminal_attempts = {}
        running_workers = {}
        outcome = {'status': 'succeeded'}
        container = {'Id': 'synthetic-container', 'State': {'Running': True}}
        with ExitStack() as cleanup:
            cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(fixture.root / 'host-config'), SANDBOX_REGISTRY_DIR=str(fixture.root / 'registry')))
            cleanup.enter_context(patch.object(fixture.app.service, 'inventory', autospec=True, return_value=[{
                'name': 'example', 'workspace': fixture.config['workspace'], 'profile': 'base', 'config': fixture.config,
                'dev': 'running', 'settings_request': {}}]))
            def launch(store, job, fd, *, private_input=None):
                launches.append((job['id'], job['invocation']))
                if outcome['status'] == 'running':
                    running_workers[job['id']] = cleanup.enter_context(os.fdopen(os.dup(fd), 'rb'))
                    manager_jobs.publish(store, job['id'], {'status': 'running', 'steps': [
                        {'id': 'open', 'label': 'Prepare editor', 'status': 'running'}]})
                    return
                manager_jobs.publish(store, job['id'], {'status': outcome['status'], 'editor_ready': outcome['status'] == 'succeeded',
                    'editor_container': container['Id'], 'error': 'Synthetic interrupted Open' if outcome['status'] == 'uncertain' else '',
                    'steps': [{'id': 'open', 'label': 'Prepare editor', 'status': 'completed' if outcome['status'] == 'succeeded' else 'uncertain'}]})
            cleanup.enter_context(patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=launch))
            cleanup.enter_context(patch.object(sandbox, 'inspect', autospec=True, side_effect=lambda *args: container.copy()))
            cleanup.enter_context(patch.object(browser_editor, 'runtime', autospec=True, side_effect=lambda state: {'container': container['Id']}))
            proof_socket = socket.socket()
            proof_socket.bind(('127.0.0.1', 0))
            cleanup.callback(proof_socket.close)
            editor_origin = f'http://127.0.0.1:{proof_socket.getsockname()[1]}'
            cleanup.enter_context(patch.object(browser_shell, 'origin', autospec=True, return_value=editor_origin))
            cleanup.enter_context(patch.object(browser_shell, 'control', autospec=True, return_value=editor_origin + '/#pair=' + 's' * 43))
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            http = manager_http.HTTP(fixture.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=fixture.app)
            server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < deadline, 'Open controller did not become ready'
                    time.sleep(.01)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        context = browser.new_context(viewport={'width': 1536, 'height': 1024}, reduced_motion='reduce')
                        context.route(editor_origin + '/**', lambda route: route.fulfill(status=200, content_type='text/html', body='<title>Prepared editor proof</title><p>Synthetic editor opened.</p>'))
                        page = context.new_page()
                        errors = []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        page.goto(http.pair())
                        navigation = page.get_by_role('navigation', name='Main navigation')
                        def inventory():
                            navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                            expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
                        def refresh_instance():
                            button = page.get_by_role('button', name='Refresh', exact=True)
                            with page.expect_response(lambda r: r.url.endswith('/api/inventory')) as refreshed:
                                button.click()
                            assert refreshed.value.json()['sandboxes'][0]['instance'] == fixture.app.instance(fixture.state)
                            expect(button).to_be_enabled()
                        def open_button():
                            return page.get_by_role('row').filter(has=page.get_by_text('example', exact=True)).get_by_role('button', name='Open', exact=True)
                        def start(button=None):
                            with page.expect_popup() as popup:
                                (button or open_button()).click()
                            expect(page.get_by_role('heading', name='What will happen', exact=True)).to_have_count(0)
                            return popup.value
                        def proof(popup):
                            expect(popup).to_have_title('Prepared editor proof', timeout=30000)
                            assert popup.url.startswith(editor_origin + '/'), 'Open did not reach the receiver-verified editor origin'
                            popup.close()
                        def error_geometry():
                            for width in (1536, 1024, 390):
                                page.set_viewport_size({'width': width, 'height': 1024 if width > 390 else 844})
                                assert_action_groups(page)
                                assert_page_width(page)
                            page.set_viewport_size({'width': 1536, 'height': 1024})
                        held = []
                        def hold(route):
                            held.append((route, route.fetch()))
                        def wait_held():
                            deadline = time.monotonic() + 30
                            while not held:
                                assert time.monotonic() < deadline, 'Open did not request its prepared editor link'
                                page.wait_for_timeout(10)
                        def release():
                            route, response = held.pop(0)
                            try:
                                route.fulfill(response=response)
                            except PlaywrightError as error:
                                assert any(word in str(error).lower() for word in ('closed', 'invalid interception', 'invalidinterception', 'already handled', 'canceled', 'cancelled')), str(error)
                        # A real lifecycle owner is ordinary progress, not a client error.
                        with manager_lifecycle.operation_locks.sandbox('example', 'hold the native fixture operation for'):
                            with page.expect_response(lambda r: r.url.endswith('/api/inventory')) as busy:
                                page.get_by_role('button', name='Refresh', exact=True).click()
                            record = busy.value.json()['sandboxes'][0]
                            assert record['client_busy'] is True and 'client_error' not in record
                            row = page.get_by_role('row').filter(has=page.get_by_text('example',exact=True))
                            expect(row.get_by_role('status')).to_have_text('Working…')
                            expect(row.locator('.row-error')).to_have_count(0)
                            for label in ('Open', 'Stop', 'Settings'):
                                expect(row.get_by_role('button', name=label, exact=True)).to_be_disabled()
                        refresh_instance()
                        expect(open_button()).to_be_enabled()

                        # A dismissed polling error stays hidden until a new user attempt.
                        page.route('**/api/inventory', lambda route: route.fulfill(status=503, json={'error':'Synthetic inventory failure'}))
                        with page.expect_response(lambda r: r.url.endswith('/api/inventory')):
                            page.get_by_role('button', name='Refresh', exact=True).click()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic inventory failure')
                        page.get_by_role('button', name='Dismiss inventory error', exact=True).click()
                        with page.expect_response(lambda r: r.url.endswith('/api/inventory'), timeout=15000):
                            pass
                        expect(page.get_by_role('alert')).to_have_count(0)
                        with page.expect_response(lambda r: r.url.endswith('/api/inventory')):
                            page.get_by_role('button', name='Refresh', exact=True).click()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic inventory failure')
                        page.unroute('**/api/inventory')
                        refresh_instance()

                        page.evaluate('() => { window.fixtureOpen = window.open; window.open = () => null; }')
                        open_button().click()
                        expect(page.get_by_role('alert')).to_contain_text('Allow popups')
                        error_geometry()
                        assert not launches
                        page.evaluate('() => { window.open = window.fixtureOpen; delete window.fixtureOpen; }')
                        assert len(context.pages) == 1

                        # No receipt exists when preparing Open fails. Retry
                        # still belongs to the instance originally selected.
                        page.route('**/lifecycle-review', lambda route: route.fulfill(
                            status=503, json={'error': 'Synthetic interrupted review'}), times=1)
                        popup = start()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic interrupted review')
                        assert popup.is_closed() and not launches
                        earlier = fixture.app.instance(fixture.state)
                        (fixture.state / '.manager-instance').write_text(json.dumps(secrets.token_hex(16)))
                        with page.expect_request(lambda r: r.url.endswith('/lifecycle-review')) as retry:
                            popup = start(page.get_by_role('button', name='Try again', exact=True))
                        assert retry.value.post_data_json == {'action':'open', 'instance':earlier}
                        expect(page.get_by_role('alert')).to_contain_text('recreated')
                        assert popup.is_closed() and not launches
                        refresh_instance()

                        page.route('**/editor-link', hold)
                        popup = start()
                        wait_held()
                        progress = popup.get_by_role('status')
                        expect(progress).to_contain_text('Preparing the editor for example')
                        expect(progress).to_have_attribute('aria-busy', 'true')
                        spinner = progress.locator('svg')
                        expect(spinner).to_be_visible()
                        arc = spinner.locator('circle')
                        assert arc.evaluate('node => getComputedStyle(node).animationName') == 'none', 'Reduced-motion preference was ignored'
                        popup.emulate_media(reduced_motion='no-preference')
                        popup.wait_for_function('() => getComputedStyle(document.querySelector(".editor-opening-progress circle")).animationName !== "none"')
                        for width in (1440, 820, 390):
                            popup.set_viewport_size({'width': width, 'height': 900 if width > 390 else 844})
                            assert_page_width(popup)
                            box = spinner.bounding_box()
                            assert box and box['width'] == box['height'] == 24
                            assert popup.locator('body').evaluate('node => getComputedStyle(node).fontSize') == '15px'
                            assert popup.locator('body').evaluate('node => getComputedStyle(node).backgroundColor') == 'rgb(23, 26, 29)'
                            assert popup.locator('h1').evaluate('node => getComputedStyle(node).fontSize') == '24px'
                            popup.screenshot(path=str(output / f'opening-{width}.png'))
                        popup.emulate_media(reduced_motion='reduce')
                        assert arc.evaluate('node => getComputedStyle(node).animationName') == 'none'
                        assert popup.evaluate('window.opener === null')
                        assert popup.evaluate('sessionStorage.getItem("factory-manager-session-v1") === null'), 'Popup inherited the manager session'
                        assert page.evaluate('Boolean(sessionStorage.getItem("factory-manager-session-v1"))'), 'The original manager lost its session'
                        navigation.get_by_role('button', name='Library', exact=True).click()
                        release()
                        proof(popup)
                        expect(page.get_by_role('heading', name='Library', exact=True)).to_be_visible()
                        page.unroute('**/editor-link', hold)
                        assert len(launches) == 1
                        inventory()

                        # Terminal publication can precede the worker's lock
                        # release. Retry only that explicit refusal for the same
                        # completed job; never admit another Open.
                        contended_links = []
                        def contended_link(route):
                            if len(contended_links) < 2:
                                with manager_lifecycle.operation_locks.sandbox('example', 'finish the owned Open for'):
                                    response = route.fetch()
                                assert response.status == 409 and response.json().get('busy') is True, response.text()
                            else:
                                response = route.fetch()
                                assert response.status == 200, response.text()
                            contended_links.append(route.request.url)
                            route.fulfill(response=response)
                        page.route('**/editor-link', contended_link)
                        before = len(launches)
                        popup = start()
                        expect(popup.get_by_role('status')).to_contain_text('Preparing the editor for example')
                        proof(popup)
                        assert len(launches) == before + 1
                        assert len(contended_links) == 3 and len(set(contended_links)) == 1
                        page.unroute('**/editor-link', contended_link)

                        refused_links = []
                        def refused_link(route):
                            refused_links.append(route.request.url)
                            if len(refused_links) == 1:
                                with manager_lifecycle.operation_locks.sandbox('example', 'finish the owned Open for'):
                                    response = route.fetch()
                                assert response.status == 409 and response.json().get('busy') is True
                                route.fulfill(response=response)
                            else:
                                route.fulfill(status=503, json={'error': 'Synthetic editor link transport refusal'})
                        page.route('**/editor-link', refused_link)
                        before = len(launches)
                        popup = start()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic editor link transport refusal')
                        assert popup.is_closed() and len(launches) == before + 1
                        assert len(refused_links) == 2 and len(set(refused_links)) == 1
                        page.unroute('**/editor-link', refused_link)
                        inventory()

                        def lose_admission(route):
                            response = route.fetch()
                            assert response.status == 200
                            route.fulfill(status=503, content_type='application/json', body=json.dumps({'error': 'Synthetic lost admission reply'}))
                        page.route('**/lifecycle-apply', lose_admission)
                        popup = start()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic lost admission reply')
                        expect(page.locator('.opening-status .primary')).to_have_count(1)
                        assert popup.is_closed()
                        before = len(launches)
                        page.unroute('**/lifecycle-apply', lose_admission)
                        popup = start(page.get_by_role('button', name='Try again', exact=True))
                        proof(popup)
                        assert len(launches) == before, 'Retry repeated the accepted native Open'

                        # The worker finishes after the admission reply is lost. The first
                        # retry must show that outcome before a fresh Open can be requested.
                        outcome['status'] = 'running'
                        page.route('**/lifecycle-apply', lose_admission, times=1)
                        with page.expect_request(lambda r: r.url.endswith('/lifecycle-apply')) as unknown:
                            popup = start()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic lost admission reply')
                        assert popup.is_closed()
                        original = unknown.value.post_data_json
                        job_id = original['review']
                        assert fixture.app.store.get('jobs', job_id)['status'] == 'running'
                        manager_jobs.publish(fixture.app.store, job_id, {'status': 'uncertain',
                            'error': 'Synthetic worker stopped after admission.', 'steps': [
                                {'id': 'open', 'label': 'Prepare editor', 'status': 'uncertain'}]})
                        running_workers.pop(job_id).close()
                        terminal_attempts[job_id] = fixture.app.store.get('jobs', job_id)
                        before = len(launches)
                        outcome['status'] = 'succeeded'
                        notice = page.get_by_role('region', name='Open example', exact=True)
                        with page.expect_response(lambda r: r.url.endswith('/lifecycle-apply')) as recovered:
                            popup = start(notice.get_by_role('button', name='Try again', exact=True))
                        assert recovered.value.request.post_data_json == original
                        assert recovered.value.json()['status'] == 'uncertain'
                        expect(notice.get_by_role('alert')).to_have_text('See Jobs for details.')
                        assert popup.is_closed() and len(launches) == before
                        notice.get_by_role('button', name='Dismiss Open notice for example').click()
                        popup = start()
                        proof(popup)
                        assert len(launches) == before + 1 and launches[-1][0] != job_id
                        assert fixture.app.store.get('jobs', job_id) == terminal_attempts[job_id]

                        # Dismissal hides presentation, not an uncertain admission.
                        page.route('**/lifecycle-apply', lose_admission, times=1)
                        popup = start()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic lost admission reply')
                        assert popup.is_closed()
                        before = len(launches)
                        receipts = page.evaluate('JSON.stringify(Object.entries(sessionStorage).filter(([key]) => key.startsWith("factory-manager-open-v1:")))')
                        assert json.loads(receipts), 'Dismissal fixture has no accepted Open receipt'
                        jobs_before = fixture.app.store.list('jobs')
                        close_notice = page.get_by_role('button', name='Dismiss Open notice for example', exact=True)
                        close_notice.focus()
                        close_notice.press('Enter')
                        expect(page.get_by_role('region', name='Open example', exact=True)).to_have_count(0)
                        expect(open_button()).to_be_focused()
                        assert page.evaluate('JSON.stringify(Object.entries(sessionStorage).filter(([key]) => key.startsWith("factory-manager-open-v1:")))') == receipts
                        assert fixture.app.store.list('jobs') == jobs_before
                        popup = start()
                        proof(popup)
                        assert len(launches) == before, 'Dismissing the notice discarded its accepted receipt'

                        # An uncertain default Open keeps its own receipt while
                        # an explicit browser override targets the selected instance.
                        page.route('**/lifecycle-apply', lose_admission, times=1)
                        popup = start()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic lost admission reply')
                        assert popup.is_closed()
                        before = len(launches)
                        row = page.get_by_role('row').filter(has=page.get_by_text('example',exact=True))
                        row.get_by_label('More actions for example',exact=True).click()
                        page.get_by_role('menuitem',name='Troubleshooting',exact=True).click()
                        page.get_by_role('tab',name='Maintenance',exact=True).click()
                        explicit = page.get_by_role('button',name='Open with browser editor',exact=True)
                        with page.expect_response(lambda r: r.url.endswith('/lifecycle-review')) as response:
                            popup = start(explicit)
                        proof(popup)
                        received = response.value.json()
                        assert received['action'] == 'open-browser' and received['instance'] == fixture.app.instance(fixture.state)
                        assert len(launches) == before + 1
                        inventory()
                        popup = start()
                        proof(popup)
                        assert len(launches) == before + 1, 'The explicit override consumed the original default Open receipt'

                        row.get_by_label('More actions for example', exact=True).click()
                        page.get_by_role('menuitem', name='Troubleshooting', exact=True).click()
                        page.get_by_role('tab', name='Maintenance', exact=True).click()
                        outcome['status'] = 'failed'
                        popup = start(explicit)
                        override_notice = page.get_by_role('region', name='Open example', exact=True)
                        expect(override_notice.get_by_role('alert')).to_be_visible()
                        assert popup.is_closed()
                        override_id = launches[-1][0]
                        override = fixture.app.store.get('jobs', override_id)
                        terminal_attempts[override_id] = override
                        key, saved = page.evaluate('''instance => {
                            const key = Object.keys(sessionStorage).find(key => key.startsWith('factory-manager-open-v1:')
                                && key.endsWith(':example:open-browser:' + instance));
                            return [key, sessionStorage.getItem(key)];
                        }''', override['instance'])
                        assert key and json.loads(saved)['body']['review'] == override_id
                        inventory()
                        before = len(launches)
                        outcome['status'] = 'succeeded'
                        with page.expect_request(lambda r: r.url.endswith('/lifecycle-review')) as default_review:
                            popup = start()
                        assert default_review.value.post_data_json == {'action': 'open', 'instance': override['instance']}
                        proof(popup)
                        assert len(launches) == before + 1 and launches[-1][0] != override_id
                        assert page.evaluate('key => sessionStorage.getItem(key)', key) == saved
                        assert fixture.app.store.get('jobs', override_id) == override

                        page.route('**/editor-link', hold)
                        popup = start()
                        wait_held()
                        popup.reload()
                        popup.evaluate('document.body.textContent = "Keep the replacement blank document"')
                        release()
                        expect(page.get_by_role('alert')).to_contain_text('closed or changed')
                        assert not popup.is_closed()
                        expect(popup.locator('body')).to_have_text('Keep the replacement blank document')
                        popup.close()
                        page.unroute('**/editor-link', hold)
                        before = len(launches)
                        (fixture.state / '.manager-instance').write_text(json.dumps(secrets.token_hex(16)))
                        popup = start()
                        expect(page.get_by_role('alert')).to_contain_text('recreated')
                        assert popup.is_closed() and len(launches) == before
                        refresh_instance()
                        popup = start()
                        proof(popup)
                        assert len(launches) == before + 1

                        # A recreated sandbox has a new Open target. Wait for
                        # its authoritative inventory row before the next click.
                        refresh_instance()
                        for failed_status in ('failed', 'uncertain'):
                            outcome['status'] = failed_status
                            popup = start()
                            expect(page.get_by_role('alert')).to_be_visible()
                            assert popup.is_closed()
                            previous_id = launches[-1][0]
                            previous = fixture.app.store.get('jobs', previous_id)
                            assert previous['status'] == failed_status
                            terminal_attempts[previous_id] = previous
                            before = len(launches)
                            with page.expect_response(lambda r: r.url.endswith('/api/inventory')):
                                page.get_by_role('button', name='Refresh', exact=True).click()
                            assert len(launches) == before, 'Polling retried the finished operation'
                            error_geometry()
                            outcome['status'] = 'succeeded'
                            popup = start()
                            proof(popup)
                            assert len(launches) == before + 1, 'A new Open click did not make exactly one new attempt'
                            assert launches[-1][0] != previous_id
                            assert fixture.app.store.get('jobs', previous_id) == previous, 'Retry replaced the old result'

                        outcome['status'] = 'failed'
                        popup = start()
                        stale_notice = page.get_by_role('region', name='Open example', exact=True)
                        expect(stale_notice.get_by_role('alert')).to_be_visible()
                        assert popup.is_closed()
                        job_id = launches[-1][0]
                        terminal_attempts[job_id] = fixture.app.store.get('jobs', job_id)
                        old_instance = terminal_attempts[job_id]['instance']
                        new_instance = secrets.token_hex(16)
                        (fixture.state / '.manager-instance').write_text(json.dumps(new_instance))
                        refresh_instance()
                        before = len(launches)
                        outcome['status'] = 'succeeded'
                        with page.expect_request(lambda r: r.url.endswith('/lifecycle-review')) as stale_retry:
                            popup = start(stale_notice.get_by_role('button', name='Try again', exact=True))
                        assert stale_retry.value.post_data_json == {'action': 'open', 'instance': old_instance}
                        expect(stale_notice.get_by_role('alert')).to_contain_text('recreated')
                        assert popup.is_closed() and len(launches) == before
                        with page.expect_request(lambda r: r.url.endswith('/lifecycle-review')) as replacement:
                            popup = start()
                        assert replacement.value.post_data_json == {'action': 'open', 'instance': new_instance}
                        proof(popup)
                        assert len(launches) == before + 1
                        assert fixture.app.store.get('jobs', job_id) == terminal_attempts[job_id]

                        page.route('**/editor-link', hold)
                        popup = start()
                        wait_held()
                        before = len(launches)
                        # A cached page keeps its React state rather than remounting it.
                        page.evaluate('() => { window.dispatchEvent(new PageTransitionEvent("pagehide", {persisted: true})); window.dispatchEvent(new PageTransitionEvent("pageshow", {persisted: true})); }')
                        expect(open_button()).to_be_enabled()
                        assert popup.is_closed(), 'Cached navigation left its original placeholder open'
                        release()
                        page.unroute('**/editor-link', hold)
                        popup = start()
                        proof(popup)
                        assert len(launches) == before, 'Cached page restore repeated an accepted operation'

                        page.route('**/editor-link', hold)
                        popup = start()
                        wait_held()
                        before = len(launches)
                        page.reload()
                        expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
                        assert popup.is_closed(), 'Reload left the old placeholder open'
                        release()
                        page.unroute('**/editor-link', hold)
                        popup = start()
                        proof(popup)
                        assert len(launches) == before, 'Reload retried a confirmed operation with a new invocation'

                        page.route('**/editor-link', hold)
                        popup = start()
                        wait_held()
                        assert not errors, errors
                        page.screenshot(path=str(output / 'before-manager-close.png'))
                        with popup.expect_event('close'):
                            page.close(run_before_unload=True)
                        release()
                        assert popup.is_closed(), 'Closing the manager left an authorized placeholder alive'
                        for job in fixture.app.store.list('jobs'):
                            if job['id'] in terminal_attempts:
                                assert job == terminal_attempts[job['id']], 'A later Open changed a retained failure'
                            else:
                                assert job['status'] in ('succeeded', 'uncertain'), job['status']
                        report.write_text(json.dumps({'status': 'passed', 'native_admissions': len(launches),
                            'checks': ['one click; no review page', 'styled pending editor with visible spinner', 'blocked popup submits nothing', 'no copied manager session',
                            'pre-admission retry keeps the original instance', 'navigation continues delivery',
                            'completed Open retries explicit native lock contention without readmission; other link errors stop',
                            'lost admission exact retry', 'lost admission followed by worker uncertainty requires distinct recovery and fresh actions',
                            'failed-instance notice cannot target a same-name replacement', 'failed override cannot consume or block ordinary Open', 'dismissal keeps receipt and job with keyboard focus return', 'explicit browser override keeps the default Open receipt', 'replacement Document preserved',
                            'same-name recreation and explicit new Open', 'terminal uncertainty never auto-replays', 'explicit Open retries completed failures once and keeps the prior job', 'ordinary native ownership is a busy state', 'dismissed polling errors stay hidden until explicit retry',
                            'cached-page exact recovery', 'reload exact recovery', 'closing the manager invalidates delivery'],
                            'limits': 'Actual HTTP, native review/admission and editor-link validation; synthetic prepared-editor effects, no containers or external requests.',
                            'errors': errors}, indent=2))
                    finally:
                        browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=20)
                assert not thread.is_alive(), 'Open controller did not stop'
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

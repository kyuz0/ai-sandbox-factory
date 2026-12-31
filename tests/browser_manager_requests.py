"""Real browser request decisions against the production receiver and host owners.

Container inventory and receiver transport are isolated fixture boundaries. No
containers, credentials, model requests or settings worker effects are needed:
unrestricted networking already satisfies the approved request. Rejection also
covers a request that needs missing provider setup. Manual drafts must survive.
"""
from contextlib import ExitStack
import argparse
import hashlib
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager_application, manager_http, request_access, settings_requests
from ai_sandbox_factory.connectors.companion.request_broker import Receiver
from ai_sandbox_factory.connectors.companion.request_store import Store
from ai_sandbox_factory.containers.dev.shared import request_contract as contract
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_action_groups, assert_review_actions


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'request-result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-manager-request-browser-') as temporary, ExitStack() as cleanup:
        root = Path(temporary)
        state_root, workspace = root / 'state', root / 'workspace'
        workspace.mkdir()
        name = 'manager-request-' + secrets.token_hex(6)
        created = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root),
            'create', name, '--profile', 'base', '--workspace', str(workspace), '--engine', 'podman',
            '--network', 'unrestricted', '--editor', 'cli', '--no-browser', '--json'],
            cwd=ROOT, capture_output=True, text=True)
        assert created.returncode == 0, created.stderr or created.stdout
        state = state_root / name
        config = json.loads((state / 'config.json').read_text())
        enrollment, token = secrets.token_hex(16), secrets.token_urlsafe(32)
        request_access._write(request_access.directory(state) / 'enrollment.json', {
            'version': 1, 'root': request_access.identity(config, state_root), 'name': name,
            'instance': enrollment, 'token': token})
        store = Store(root / 'receiver.sqlite')
        cleanup.callback(store.close)
        store.register(enrollment, hashlib.sha256(token.encode()).hexdigest(), list(contract.INTENTS))
        receiver = Receiver(store)
        cleanup.enter_context(patch.object(request_access, 'control', side_effect=lambda config, root, frame, **kwargs: receiver.control(frame)))
        app = manager_application.Application(state_root)
        cleanup.callback(app.close)
        def inventory(**kwargs):
            current = store.get(enrollment)
            return [{'name': name, 'workspace': str(workspace), 'profile': 'base', 'config': config,
                     'dev': 'missing', 'settings_request': settings_requests.presentation({'name': name, **current}) if current else {}}]
        cleanup.enter_context(patch.object(app.service, 'inventory', side_effect=inventory))
        # Two independently grouped changes are already satisfied; approval still
        # exercises the exact immutable review, CAS and post-lock publication.
        key = store.submit(enrollment, {'version': 2, 'changes': [
            {'type': contract.DESTINATIONS, 'destinations': [{'host': 'docs.example.test', 'port': 443}]},
            {'type': contract.SEARCH, 'enabled': False}], 'reason': 'Read public documentation for this task.'})['id']
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(128)
        origin = f'http://127.0.0.1:{listener.getsockname()[1]}'
        http = manager_http.HTTP(state_root, origin, application=app)
        server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline, 'The fixture HTTP controller did not become ready'
                time.sleep(.01)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(http.pair())
                    row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                    row.get_by_role('button', name='Settings', exact=True).click()
                    page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Pi features', exact=False).click()
                    with page.expect_response(lambda response: response.url.endswith('/draft')) as saved:
                        page.get_by_role('switch', name='Goals', exact=True).set_checked(False)
                    assert saved.value.status == 200, saved.value.text()
                    draft_id = saved.value.json()['id']
                    before = app.store.get('drafts', draft_id)
                    page.get_by_role('button', name='Requests', exact=False).click()
                    page.get_by_role('button', name='Review request', exact=True).click()
                    expect(page.get_by_role('heading', name='Requested changes', exact=True)).to_be_visible()
                    expect(page.get_by_role('heading', name='Allowed destinations', exact=True)).to_be_visible()
                    expect(page.get_by_role('heading', name='Web Search', exact=True)).to_be_visible()
                    expect(page.get_by_text('Read public documentation for this task.', exact=True)).to_be_visible()
                    confirm = page.get_by_role('button', name='Confirm available', exact=True)
                    expect(confirm).to_be_enabled()
                    assert_review_actions(page, 'request-confirm', output)
                    expect(page.get_by_role('heading', level=1)).to_have_count(1)
                    page.screenshot(path=str(output / 'request-review.png'), full_page=True)
                    with page.expect_response(lambda response: response.url.endswith('/request-decision')) as approval:
                        confirm.click()
                    assert approval.value.status == 200, approval.value.text()
                    result = approval.value.json()
                    page.locator(f'[data-job-id="{result["id"]}"]').get_by_role('button', name='View details').click()
                    details = page.locator(f'[data-job-details="{result["id"]}"]')
                    expect(details).to_contain_text('delivered')
                    details.get_by_role('button', name='Close details').click()
                    assert store.get(enrollment)['state'] == 'already_satisfied'
                    assert app.store.get('drafts', draft_id) == before
                    # A second request deliberately lacks setup. Its reason is
                    # hostile text, never executable markup or browser content.
                    config['options']['web_access'] = {'enabled': False, 'providers': {}}
                    write_json(state / 'config.json', config)
                    hostile = '<img src=x onerror="window.fixtureReasonExecuted=true"> Keep the report draft.'
                    next_id = store.submit(enrollment, {'version': 1,
                        'intent': {'type': contract.SEARCH, 'enabled': True}, 'reason': hostile})['id']
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    with page.expect_response(lambda response: response.url.endswith('/api/inventory') and any(
                            row.get('request', {}).get('id') == next_id for row in response.json().get('sandboxes', []))):
                        page.get_by_role('button', name='Refresh', exact=True).click()
                    page.get_by_role('button', name='Requests', exact=False).click()
                    expect(page.get_by_text('Turn Web Search on', exact=True)).to_be_visible()
                    page.get_by_role('button', name='Review request', exact=True).click()
                    expect(page.get_by_text(hostile, exact=True)).to_be_visible()
                    expect(page.locator('.request-reason img')).to_have_count(0)
                    assert page.evaluate('window.fixtureReasonExecuted !== true')
                    expect(page.get_by_role('button', name='Open sandbox settings', exact=True)).to_be_visible()
                    expect(page.get_by_role('button', name='Approve changes', exact=True)).to_be_disabled()
                    page.set_viewport_size({'width': 390, 'height': 844})
                    expect(page.get_by_role('button', name='Reject request', exact=True)).to_be_visible()
                    assert_review_actions(page, 'request-reject', output)
                    assert_action_groups(page, selector='.request-actions')
                    assert page.locator('.request-detail').evaluate('''content => {
                        const actions = content.querySelector('.request-actions').getBoundingClientRect();
                        const body = content.querySelector('.form-section').getBoundingClientRect();
                        const gap = parseFloat(getComputedStyle(content).getPropertyValue('--space-section'));
                        return gap > 0 && actions.height > 0 && body.height > 0 && body.top >= actions.bottom + gap;
                    }''')
                    page.screenshot(path=str(output / 'request-narrow.png'))
                    overflow = page.evaluate('''() => [...document.querySelectorAll('body *')].map(element => ({tag:element.tagName, cls:element.className, text:element.textContent?.slice(0,90), right:element.getBoundingClientRect().right})).filter(item => item.right > innerWidth + 1)''')
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), overflow[:12]
                    with page.expect_response(lambda response: response.url.endswith('/request-decision')) as rejection:
                        page.get_by_role('button', name='Reject request', exact=True).click()
                    assert rejection.value.status == 200, rejection.value.text()
                    rejected = rejection.value.json()
                    rejected_card = page.locator(f'[data-job-id="{rejected["id"]}"]')
                    rejected_card.get_by_role('button', name='View details').click()
                    details = page.locator(f'[data-job-details="{rejected["id"]}"]')
                    expect(details).to_contain_text('rejected')
                    expect(details).to_contain_text('delivered')
                    assert store.get(enrollment)['state'] == 'rejected'
                    assert app.store.get('drafts', draft_id) == before
                    assert not errors, errors
                    report.write_text(json.dumps({'status': 'passed', 'requests': [key, next_id],
                        'flows': ['manual draft preserved', 'two-area immutable review', 'receiver CAS approval',
                                  'post-lock delivered outcome', 'missing setup', 'hostile reason as plain text',
                                  'narrow request layout', 'exact request rejection'],
                        'containers_started': 0, 'model_calls': 0, 'console_errors': errors}, indent=2) + '\n')
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(20)
            listener.close()
            assert not thread.is_alive(), 'The fixture controller did not finish its owned shutdown'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output.resolve())

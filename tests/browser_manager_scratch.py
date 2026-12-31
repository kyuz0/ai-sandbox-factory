"""Rendered scratch VM forms, status and reviews using a synthetic guest."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from ai_sandbox_factory import (host_platform, manager_http, manager_lifecycle, operation_locks,
                                request_access, scratch, scratch_dispatch, scratch_policy,
                                settings_jobs, settings_requests)
from ai_sandbox_factory.connectors.companion.request_broker import Receiver
from ai_sandbox_factory.connectors.companion.request_store import Store
from ai_sandbox_factory.containers.dev.shared import request_contract as contract
from manager_geometry import (assert_action_error_revealed, assert_action_groups, assert_page_width,
                              assert_review_actions, expand_creation_sections, settle_disclosures, stub_application_update)
from test_manager_scratch import ManagerScratch

WINDOWS = [(1440, 900), (834, 1112), (390, 844), (667, 320)]


def inspect(page, output, label, top):
    original = page.viewport_size
    for width, height in WINDOWS:
        page.set_viewport_size(dict(width=width, height=height))
        top.evaluate("el => el.scrollIntoView({block:'start', behavior:'instant'})")
        settle_disclosures(page)
        assert_page_width(page)
        assert_action_groups(page, selector='.group-actions,.scratch-buttons,.draft-footer,.review-actions')
        assert page.locator('.scratch-options').evaluate_all("""groups => groups.every(group => {
            const box = group.getBoundingClientRect();
            const inside = el => {
                const b = el.getBoundingClientRect();
                return !el.getClientRects().length || (b.left >= box.left && b.right <= box.right + 1
                     && b.height > 0 && b.width > 0);
            };
            return !group.getClientRects().length || (box.width > 0 && box.height > 0
                && Array.from(group.querySelectorAll('input, button, select, summary, table')).every(inside));
        })"""), (label, width)
        page.screenshot(path=str(output / f'{label}-{width}.png'))
    page.set_viewport_size(original)


def exercise(page, output, fixture, status, effects):
    def button(label):
        return page.get_by_role('button', name=label, exact=True)

    def toggle(text):
        page.locator('.scratch-options summary').filter(has_text=text).press('Enter')
        settle_disclosures(page)

    def policy(label):
        block = page.locator('[data-field="scratch_vm"]')
        switch = block.get_by_role('switch', name='Let the agent act without asking')
        expect(block).to_be_visible()
        expect(switch).to_be_hidden()
        expect(block.locator(':scope > summary')).to_contain_text('Off' if label == 'new' else 'Ask each time')
        toggle('Scratch VM')
        enable = block.get_by_role('switch', name='Enable Scratch VM')
        if label == 'new':
            expect(enable).not_to_be_checked()
            expect(switch).to_be_hidden()
            enable.press('Space')
        expect(enable).to_be_checked()
        expect(block.locator(':scope > summary')).to_contain_text('Ask each time')
        switch.press('Space')
        expect(switch).to_be_checked()
        expect(block).to_contain_text('erase the VM disk')
        toggle('Choose actions')
        button('Ask for all').click()
        expect(switch).not_to_be_checked()
        button('Allow all').click()
        block.get_by_role('radio', name='Delete · Ask first').check()
        switch.press('Space')
        switch.press('Space')
        expect(block.get_by_role('radio', name='Delete · Ask first')).to_be_checked()
        inspect(page, output, label + '-actions', block)
        toggle('Choose actions')
        toggle('VM limits')
        toggle('Network')
        block.get_by_label('RAM (GiB)', exact=True).fill('3')
        block.get_by_label('Internet access').select_option('off')
        ports = block.get_by_label('Workspace ports')
        ports.fill('3000, 5432, 6000, 7000, 8000, 9000, 10000, 11000')
        block.get_by_label('When the agent changes VM connections').select_option('allow')
        toggle('Scratch VM')
        expect(ports).to_be_hidden()
        toggle('Scratch VM')
        expect(ports).to_have_value('3000, 5432, 6000, 7000, 8000, 9000, 10000, 11000')
        inspect(page, output, label + '-network', block)
        return block

    button('New sandbox').click()
    button('Expert').click()
    page.get_by_label('Sandbox name', exact=True).fill(fixture.values['name'])
    page.get_by_label('Workspace folder', exact=True).fill(str(fixture.workspace))
    page.get_by_label('Coding agent', exact=True).select_option('pi')
    expand_creation_sections(page)
    page.get_by_label('Container engine', exact=True).select_option('podman')
    page.get_by_label('Image setup', exact=True).select_option('local')
    page.get_by_label('Open with', exact=True).select_option('browser')
    page.get_by_label('Network mode', exact=True).select_option('allowlist')
    page.get_by_label('Browser tools', exact=True).uncheck()
    policy('new')
    with page.expect_response(lambda r:r.url.endswith('/api/creation/review')) as reviewed:
        button('Review sandbox').click()
    assert reviewed.value.ok, reviewed.value.text()
    expect(page.get_by_role('heading', name='Review new sandbox')).to_be_visible()
    expect(page.locator('body')).to_contain_text('workspace:5432')
    assert_page_width(page)
    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes').click()
    row = page.get_by_role('row').filter(has=page.get_by_text(fixture.name, exact=True))
    row.get_by_role('button', name='Settings', exact=True).click()
    button('Resources & environment').click()
    block = policy('edit')
    ports = block.get_by_label('Workspace ports')
    ports.fill('3000,')
    button('Review all changes').click()
    issue = page.get_by_role('alert').filter(has_text='workspace ports')
    assert_action_error_revealed(page, issue)
    ports.fill('3000, 5432')
    button('Review all changes').click()
    expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
    expect(page.locator('body')).to_contain_text('workspace:5432')
    button('Back to editing').click()
    toggle('Scratch VM')
    toggle('Network')
    expect(ports).to_have_value('3000, 5432')
    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes').click()
    row.get_by_role('button', name='Settings', exact=True).click()
    button('Resources & environment').click()
    toggle('Scratch VM')
    page.route('**/scratch-status', lambda r:r.fulfill(status=503, json={'error':'Status temporarily unavailable'}), times=1)
    button('Create or manage VM…').click()
    assert_action_error_revealed(page, page.get_by_role('alert').filter(has_text='Status temporarily unavailable'))
    button('Refresh').click()
    button('Create VM…').click()
    expect(button('Create scratch VM')).to_be_enabled()
    button('Back').click()
    expect(button('Create VM…')).to_be_visible()
    button('Back').click()
    assert not effects
    status.update(state='running', ready=True)
    for width, height in WINDOWS:
        page.set_viewport_size(dict(width=width, height=height))
        button('More actions for ' + fixture.name).click()
        item = page.get_by_role('menuitem', name='Scratch VM…')
        expect(item).to_be_visible()
        # A short viewport scrolls the popover. Exercise every target while
        # focused, including the first VM action after wrapping from the end.
        menu = page.get_by_role('menu')
        if menu.evaluate('el => el.scrollHeight <= el.clientHeight'):
            assert_action_groups(page, selector='.action-menu')
        for target in menu.get_by_role('menuitem').all():
            expect(target).to_be_focused()
            assert target.evaluate("""el => {
                const menu = el.parentElement.getBoundingClientRect();
                const b = el.getBoundingClientRect();
                return menu.top >= 0 && menu.bottom <= innerHeight && menu.left >= 0 && menu.right <= innerWidth
                    && b.left >= menu.left && b.right <= menu.right && b.top >= menu.top && b.bottom <= menu.bottom
                    && b.width > 0 && b.height > 0 && el.contains(document.elementFromPoint(b.x + b.width/2,b.y + b.height/2));
            }"""), (width, target.inner_text())
            target.press('ArrowDown')
        item.press('Escape')
        expect(item).to_be_hidden()
        expect(button('More actions for ' + fixture.name)).to_be_focused()
    page.set_viewport_size(dict(width=1440, height=900))
    button('More actions for ' + fixture.name).click()
    page.get_by_role('menuitem', name='Scratch VM…').click()
    expect(page.get_by_text('ssh scratch', exact=True)).to_be_visible()
    expect(page.locator('.current-network')).to_have_text('Internet follows sandbox rules')
    inspect(page, output, 'running', page.locator('h1'))
    toggle('Connections')
    page.get_by_label('Internet access').select_option('off')
    expect(page.get_by_label('Workspace ports')).to_have_count(0)
    expect(page.locator('.current-network')).to_be_hidden()
    expect(page.locator('body')).not_to_contain_text('SSH only')
    inspect(page, output, 'connections', page.locator('.scratch-options').first)
    button('Review connections').click()
    expect(button('Change VM connections')).to_be_enabled()
    expect(page.locator('body')).to_contain_text('Internet off.')
    for noise in ('What is kept', 'Network scratch VM', 'Web drafts', 'Accepted jobs'):
        expect(page.locator('body')).not_to_contain_text(noise)
    button('Back').click()
    toggle('Connections')
    expect(page.get_by_label('Internet access')).to_have_value('off')
    expect(button('Delete VM…')).to_be_hidden()
    toggle('Reset or delete VM')
    expect(page.get_by_text('Both actions permanently erase the VM disk.')).to_be_visible()
    button('Delete VM…').click()
    expect(button('Delete scratch VM')).to_be_enabled()
    expect(page.get_by_text('This permanently erases the VM disk.', exact=False)).to_be_in_viewport()
    expect(button('Back')).to_be_focused()
    assert_review_actions(page, 'scratch-delete', output)
    status.update(state='uncertain', ready=False, error='Interrupted operation')
    button('Back').click()
    button('Recover VM…').click()
    expect(button('Recover scratch VM')).to_be_enabled()
    status.update(state='stopped', error='')
    button('Back').click()
    toggle('Resize VM')
    page.get_by_label('Disk (GiB)', exact=True).fill('20')
    inspect(page, output, 'resize', page.locator('.scratch-options').filter(has_text='Resize VM'))
    button('Review resize').click()
    expect(button('Resize scratch VM')).to_be_enabled()
    expect(page.locator('body')).to_contain_text('20 GiB disk')
    button('Back').click()
    button('Start VM').click()
    expect(button('Start scratch VM')).to_be_enabled()
    assert not effects
    with page.expect_response(lambda r:r.url.endswith('/lifecycle-apply')) as applied:
        button('Start scratch VM').click()
    assert applied.value.ok, applied.value.text()
    expect(page.locator('[data-job-id="' + applied.value.json()['id'] + '"]')).to_contain_text('Completed')
    assert effects == ['start']


def exercise_approval(page, output, fixture, effects, inventory, stack):
    """A synthetic stopped guest still requires an explicit, bound reset approval."""
    state, config = fixture.state, fixture.config
    enrollment, token = secrets.token_hex(16), secrets.token_urlsafe(32)
    request_access._write(request_access.directory(state) / 'enrollment.json', {
        'version': 1, 'root': request_access.identity(config, fixture.root), 'name': fixture.name,
        'instance': enrollment, 'token': token, 'committed': True,
        'capabilities': list(contract.INTENTS), 'scratch_epoch': secrets.token_hex(16)})
    request_access._write(request_access.directory(state) / 'availability.json', {'available': True})
    store = Store(fixture.root / 'receiver.sqlite')
    stack.callback(store.close)
    store.register(enrollment, hashlib.sha256(token.encode()).hexdigest(), list(contract.INTENTS))
    receiver = Receiver(store)
    stack.enter_context(patch.object(request_access, 'control',
        side_effect=lambda config, root, frame, **kwargs: receiver.control(frame)))
    stack.enter_context(patch.object(host_platform, 'private_runtime_dir', return_value=fixture.locks))
    scratch_dispatch.publish(config, state)
    snapshot = json.loads((request_access.runtime(state, config) / 'scratch-status.json').read_text())
    assert snapshot['state'] == 'stopped'
    reason = 'Rebuild in a clean VM.'
    key = store.submit(enrollment, {'version': 2, 'changes': [
        {'type': contract.SCRATCH_VM, 'action': 'reset', 'revision': snapshot['revision']}],
        'reason': reason})['id']
    inventory[0]['settings_request'] = settings_requests.presentation({'name':fixture.name, **store.get(enrollment)})
    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes').click()
    with page.expect_response(lambda response: response.url.endswith('/api/inventory') and any(
            row.get('request', {}).get('id') == key for row in response.json().get('sandboxes', []))):
        page.get_by_role('button', name='Refresh', exact=True).click()
    page.get_by_role('button', name='Requests', exact=False).click()
    waiting = []
    page.route('**/requests/' + key, lambda route: waiting.append(route), times=1)
    with page.expect_request('**/requests/' + key):
        page.get_by_role('button', name='Review request', exact=True).click()
    expect(page.get_by_text('Reading request…', exact=True)).to_be_visible()
    expect(page.get_by_text('This request is no longer awaiting a decision.')).to_have_count(0)
    expect(page.get_by_role('button', name='Reject request')).to_have_count(0)
    expect(page.get_by_role('button', name='Back', exact=True)).to_be_focused()
    waiting.pop().fulfill(status=503, json={'error': 'Request temporarily unavailable'})
    expect(page.get_by_text('Request temporarily unavailable')).to_be_visible()
    # A failed initial read must remain available for Retry across a polling interval.
    page.wait_for_timeout(2250)
    expect(page.get_by_text('Request temporarily unavailable')).to_be_visible()
    page.route('**/requests/' + key, lambda route: waiting.append(route), times=1)
    with page.expect_request('**/requests/' + key):
        page.get_by_role('button', name='Retry', exact=True).click()
    expect(page.get_by_text('Reading request…', exact=True)).to_be_visible()
    expect(page.get_by_text('Request temporarily unavailable')).to_have_count(0)
    waiting.pop().continue_()
    expect(page.get_by_role('heading', name='Scratch VM', exact=True)).to_be_visible()
    expect(page.get_by_role('button', name='Back', exact=True)).to_be_focused()
    expect(page.get_by_text(reason, exact=True)).to_be_visible()
    warning = page.locator('.request-consequences')
    expect(warning).to_contain_text('permanently erases the VM disk')
    expect(warning).not_to_contain_text('Internet')
    expect(warning).not_to_contain_text('vCPU')
    expect(page.get_by_role('button', name='Approve reset', exact=True)).to_be_visible()
    expect(warning).to_be_in_viewport()
    assert warning.locator('p').first.inner_text().startswith('This permanently erases')
    page.set_viewport_size(dict(width=390, height=844))
    expect(warning.locator('p').first).to_be_in_viewport(ratio=1)
    page.set_viewport_size(dict(width=1440, height=900))
    confirm = page.locator('.review-actions .primary')
    expect(confirm).to_be_enabled()
    assert_review_actions(page, 'request-reset', output)
    inspect(page, output, 'request', page.locator('h1'))
    assert store.get(enrollment)['state'] == 'pending'
    # A decision in another client can arrive while this review is open.
    def resolved(route):
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), 'state': 'rejected', 'status_label': 'Rejected'})
    confirm.focus()
    page.route('**/requests/' + key, resolved, times=1)
    expect(page.locator('.request-detail [role="status"]')).to_contain_text('Rejected')
    expect(page.get_by_text('Reset this sandbox’s scratch VM', exact=True)).to_be_visible()
    expect(page.get_by_role('button', name='Back', exact=True)).to_be_focused()
    expect(warning).to_have_count(0)
    expect(confirm).to_have_count(0)
    expect(page.get_by_role('button', name='Reject request')).to_have_count(0)
    page.get_by_role('button', name='Back', exact=True).click()
    page.get_by_role('button', name='Review request', exact=True).click()
    expect(confirm).to_be_enabled()
    expect(warning).to_contain_text('permanently erases the VM disk')
    def launch(state, plan, **values):
        return {'id': values['identifier'], 'status': 'running'}
    with patch.object(settings_jobs, 'start_job', side_effect=launch) as worker:
        with page.expect_response(lambda response: response.url.endswith('/request-decision')) as approval:
            confirm.click()
    assert approval.value.ok, approval.value.text()
    worker.assert_called_once()
    vm = worker.call_args.args[1]['scratch']
    binding = worker.call_args.kwargs['request_binding']
    assert vm['action'] == 'reset' and not vm['automatic']
    assert binding['id'] == key and binding['job'] == approval.value.json()['id']
    assert store.get(enrollment)['state'] == 'applying'
    # The browser can poll as soon as the approval reply arrives. Match the
    # worker's continuous ownership from execution through the durable receipt.
    with operation_locks.sandbox(fixture.name, 'run the synthetic VM request for', wait=True), settings_jobs.claim_slot(state):
        scratch_dispatch.execute(state, binding, vm)
        assert effects == ['start', 'reset']
        settings_requests.completed(state, binding, {'id': binding['job'], 'status': 'succeeded'})
    settings_requests.finish(state, binding, strict=True)
    assert store.get(enrollment)['state'] == 'applied'


def exercise_inventory(page, output, fixture, status):
    def button(name):
        return page.get_by_role('button', name=name, exact=True)

    def visit():
        page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Scratch VMs').press('Enter')

    entry = dict(status, name=fixture.name, instance=fixture.instance, ready=True, state='running',
                 ports=[], internet=True)
    records = [entry, *(dict(entry, name=f'dev-{i:02}-' + 'x'*28, ready=False, state='stopped')
                        for i in range(20))]
    with patch.object(scratch, 'inventory', return_value=records):
        page.route('**/api/scratch-vms', lambda route: route.fulfill(status=503, json={'error':'busy'}), times=1)
        visit()
        expect(page.get_by_text('Choose Refresh to retry.', exact=False)).to_be_visible()
        button('Refresh').press('Enter')
        expect(page.get_by_text('1–20 of 21 VMs')).to_be_visible()
        button('Next').press('Enter')
        expect(page.get_by_text('21–21 of 21 VMs')).to_be_visible()
        button('Previous').press('Enter')
        search = page.get_by_role('searchbox', name='Find a sandbox')
        search.fill('missing')
        expect(page.get_by_text('No matching VMs.')).to_be_visible()
        search.clear()
        for width, height in WINDOWS:
            page.set_viewport_size(dict(width=width, height=height))
            settle_disclosures(page)
            assert_page_width(page)
            assert_action_groups(page, selector='.row-actions')
            assert page.locator('.vm-table .sandbox-status, .global-rail nav button span').evaluate_all(
                'labels => labels.length > 0 && labels.every(label => label.getBoundingClientRect().height < 30 '
                '&& label.scrollWidth <= label.parentElement.clientWidth)')
            page.screenshot(path=str(output / f'vm-list-{width}.png'))
        page.set_viewport_size(dict(width=1440, height=900))
        search.fill(fixture.name)
        page.context.grant_permissions(['clipboard-read', 'clipboard-write'])
        button('Copy SSH command').press('Enter')
        expect(page.get_by_text('Copied.', exact=False)).to_be_visible()
        assert page.evaluate('navigator.clipboard.readText()').endswith('scratch ssh ' + fixture.name)
        page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes').click()


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        fixture = ManagerScratch()
        stack.callback(fixture.doCleanups)
        fixture.setUp()
        inventory = [{'name':fixture.name, 'config':{**fixture.config, 'scratch_vm':scratch.policy(fixture.config)},
                      'workspace':fixture.config['workspace'], 'profile':'base', 'dev':'running', 'settings_request':{}}]
        stack.enter_context(patch.object(fixture.app.service, 'inventory', return_value=inventory))
        status = scratch.status(fixture.state)
        effects = []
        stack.enter_context(patch.object(scratch_policy, 'admit'))
        stack.enter_context(patch.object(scratch, 'status', side_effect=lambda state:dict(status)))
        def execute(state, plan, *, delegated=False):
            assert not delegated
            effects.append(plan['action'])
        stack.enter_context(patch.object(scratch, 'execute', side_effect=execute))
        def launch(store, job, fd):
            manager_lifecycle.execute(store.root, job['id'], os.dup(fd))
        stack.enter_context(patch.object(manager_lifecycle, 'launch', side_effect=launch))
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        http = manager_http.HTTP(fixture.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=fixture.app)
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
                try:
                    page = browser.new_page(viewport=dict(width=1440, height=900))
                    errors = []
                    page.on('pageerror', lambda error:errors.append(str(error)))
                    stub_application_update(page)
                    page.goto(http.pair())
                    try:
                        exercise_inventory(page, output, fixture, status)
                        exercise(page, output, fixture, status, effects)
                        exercise_approval(page, output, fixture, effects, inventory, stack)
                    except BaseException:
                        page.screenshot(path=str(output/'failure.png'))
                        print(errors)
                        raise
                    assert not errors, errors
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(30)
            assert not thread.is_alive()
    (output/'result.json').write_text(json.dumps({'status':'passed', 'guest':'synthetic', 'sizes':WINDOWS})+'\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

"""Check the shipped Jobs collection against isolated, synthetic native receipts."""
import argparse
from contextlib import ExitStack
import json
import re
from pathlib import Path
import secrets
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_jobs, manager_lifecycle, manager_packages, updating
from ai_sandbox_factory.manager_store import Store
from manager_geometry import assert_modal_actions, assert_page_width, stub_application_update


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-jobs-') as tmp, ExitStack() as cleanup:
        state = Path(tmp) / 'state'
        store = Store(state)
        url = manager.start(state)
        cleanup.callback(manager.stop, state)
        driver = cleanup.enter_context(sync_playwright())
        browser = driver.chromium.launch()
        cleanup.callback(browser.close)
        page = browser.new_page(viewport={'width': 1440, 'height': 900})
        errors, writes = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: writes.append(request.url) if
                '/api/jobs/' in request.url and request.method == 'POST' else None)
        stub_application_update(page)
        page.goto(url)
        held = []
        page.route('**/api/jobs', lambda route: held.append(route))
        page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
        expect(page.get_by_text('Reading jobs…', exact=True)).to_be_visible()
        deadline = time.monotonic() + 10
        while not held:
            assert time.monotonic() < deadline, 'Initial jobs read was not issued'
            page.wait_for_timeout(10)
        held.pop().fulfill(status=503, json={'error': 'Synthetic initial read failed'})
        page.unroute('**/api/jobs')
        expect(page.get_by_role('alert')).to_contain_text('Synthetic initial read failed')
        expect(page.get_by_text('No web jobs yet', exact=True)).to_have_count(0)
        def refresh():
            page.get_by_role('button', name='Refresh jobs').click()
        refresh()
        expect(page.get_by_text('No web jobs yet', exact=True)).to_be_visible()

        # Active receipts keep their real native job ownership throughout reads.
        # No underlying worker, container or account is created.
        states = ['succeeded', 'running', 'admitted', 'failed', 'uncertain', 'cancelled']
        labels = ['Completed', 'Running', 'Queued', 'Failed', 'Failed', 'Cancelled']
        rows = []
        now = time.time()
        for i in range(32):
            status = states[i] if i < len(states) else 'succeeded'
            job = {'id': secrets.token_hex(16), 'root': store.identity, 'name': f'workspace-{i:02d}',
                   'title': f'Save service settings {i:02d}', 'kind': 'lifecycle',
                   'created': now - 1000, 'updated': now - i, 'status': status,
                   'steps': [{'id': 'settings', 'label': 'Save reviewed configuration',
                              'status': 'completed' if status == 'succeeded' else 'pending'}]}
            if i == 3:
                job['error'] = ("EACCES: permission denied, open '/opt/sandbox/provider-runner.mjs'\n"
                                + '    at Object.readFileSync (node:fs:491:35)\n' * 25)
                job['steps'] = [{'id': f'check-{n}', 'label': f'Check reviewed settings for fixture item {n}', 'status': 'completed'} for n in range(45)]
            if i == 0:
                job['editor_ready'] = True
            if i == 1:
                job.update(kind='creation', progress={'current': 1, 'total': 2, 'label': 'Preparing synthetic images'})
            if i in (2, 7):
                plan = {'action': manager_packages.ACTION, 'containers': [],
                        'installation': {'packages': ['hello'], 'container': 'synthetic-workspace'}}
                job.update(review=job['id'], instance=store.identity, package_install=True,
                           operation_digest=manager_lifecycle.digest(plan),
                           title=manager_packages.TITLE,
                           status='admitted' if i == 2 else 'running')
                store.put('reviews', job['id'], {'id': job['id'], 'kind': 'lifecycle',
                    'root': store.identity, 'name': job['name'], 'instance': job['instance'],
                    'operation_digest': job['operation_digest'], 'plan': plan})
                if i == 7:
                    # Model the native leaf having claimed APT, without a worker or engine.
                    assert updating.begin_apply(manager_packages._gate(store, job['id']))
            if i == 12:
                job.update(status='future-state', name='')
            if i in (13, 14, 15):
                results = {13: {'path': '/tmp/example settings.zip', 'sha256': 'a'*64,
                                'notices': ['Unapplied container profile edits are not included.']},
                           14: {'path': '/tmp/empty chats.zip', 'count': None},
                           15: {'path': '/tmp/import.zip', 'sha256': '2'*64, 'added': 0, 'skipped': 1}}
                job.update(kind='transfer', transfer_result=results[i])
            if i in (1, 2, 7, 12):
                cleanup.enter_context(manager_lifecycle.claim(store, job['id']))
            if i == 3:
                log = store.path / 'jobs' / (job['id'] + '.log')
                log.write_text('Synthetic worker diagnostic')
                log.chmod(0o600)
            if i == 10:
                job['title'] = 'Export settings and profile from ' + 'long-project-name-' * 8
            if i == 11:
                job['name'] = 'Workstation defaults'
                job.pop('updated')
            rows.append(job)
            store.put('jobs', job['id'], job)
        refresh()
        table = page.get_by_role('table', name='Jobs', exact=True)
        body = table.locator('tbody tr')
        expect(body).to_have_count(25)
        expect(page.locator('.job-count')).to_have_text('1–25 of 32 jobs')
        search = page.get_by_role('searchbox', name='Search jobs')
        status_filter = page.get_by_role('combobox', name='Status', exact=True)
        def row(i):
            return table.locator(f'[data-job-id="{rows[i]["id"]}"]')
        def details(i):
            return page.locator(f'[data-job-details="{rows[i]["id"]}"]')
        def show(i):
            row(i).get_by_role('button', name='View details').click()
            expect(details(i)).to_be_visible()
            return details(i)

        for i, label in enumerate(labels):
            marker = row(i).locator('.job-status')
            expect(marker).to_have_text(label)
            expect(marker).to_have_attribute('data-status', states[i])
            expect(marker.locator('svg[aria-hidden="true"]')).to_have_count(1)
        expect(row(12).locator('.job-status')).to_have_text('Unknown')
        for index, expected in ((13, ('/tmp/example settings.zip', 'a'*64, 'Unapplied container profile edits')),
                                (14, ('/tmp/empty chats.zip', 'Count unavailable')),
                                (15, ('/tmp/import.zip', '2'*64, 'Added conversations', 'Skipped conversations'))):
            transfer = show(index).get_by_role('region', name='Transfer result')
            for text in expected:
                expect(transfer).to_contain_text(text)
            if index == 15:
                expect(transfer.get_by_text('0', exact=True)).to_be_visible()
                expect(transfer.get_by_text('1', exact=True)).to_be_visible()
            page.keyboard.press('Escape')
        # Return to the top before checking which rows fit at ordinary zoom.
        page.locator('main').evaluate('element => { element.scrollTop = 0; window.scrollTo(0,0); }')
        expect(page.get_by_role('dialog')).to_have_count(0)
        expect(page.get_by_role('checkbox')).to_have_count(0)
        expect(page.get_by_text('Save reviewed configuration')).to_have_count(0)
        measurements = {}
        for width in (1440, 820, 390):
            page.set_viewport_size({'width': width, 'height': 900})
            assert_page_width(page)
            measures = body.evaluate_all('''rows => rows.slice(0,8).map(row => {
                const rect = row.getBoundingClientRect();
                const status = row.querySelector('.job-status').getBoundingClientRect();
                const action = row.querySelector('button').getBoundingClientRect();
                const padding = getComputedStyle(row.cells[0]);
                return {height:rect.height, top:rect.top, bottom:rect.bottom,
                    padding:Math.max(parseFloat(padding.paddingTop),parseFloat(padding.paddingBottom)),
                    statusWidth:status.width, actionWidth:action.width, gap:action.left-status.right,
                    right: action.right};
            })''')
            assert all(m['height'] > 0 and m['statusWidth'] > 0 and m['actionWidth'] > 0 and
                       m['gap'] >= 0 and m['right'] <= width for m in measures), (width, measures)
            assert row(0).locator('.job-status').bounding_box()['height'] <= 24, 'Single-word Completed label split across lines'
            if width == 1440:
                assert all(48 <= m['height'] <= 56 and 0 <= m['top'] < m['bottom'] <= 900
                           and m['padding'] <= 12 for m in measures), measures
            measurements[width] = measures
            page.screenshot(path=str(output / f'jobs-{width}.png'))

        search.fill('no matching operation')
        expect(page.get_by_text('No matching jobs. Change your search or status filter.')).to_be_visible()
        search.fill('workstation defaults')
        expect(body).to_have_count(1)
        show(11)
        expect(details(11)).to_contain_text('Workstation defaults')
        page.keyboard.press('Escape')
        search.fill('')
        status_filter.select_option(label='Failed (check changes)')
        expect(body).to_have_count(1)
        expect(row(4).locator('.job-status')).to_have_text('Failed')
        expect(row(4).locator('.job-status')).to_have_attribute('title', 'Check what changed')
        expect(row(4).locator('.job-status svg')).to_have_class(re.compile('lucide-triangle-alert'))
        expect(show(4)).to_contain_text('The job stopped. Some changes may already have been made.')
        page.keyboard.press('Escape')
        status_filter.select_option(label='Failed')
        expect(body).to_have_count(1)
        expect(row(3).locator('.job-status svg')).to_have_class(re.compile('lucide-circle-x'))
        expect(show(3)).not_to_contain_text('Some changes may already have been made.')
        page.keyboard.press('Escape')
        status_filter.select_option('')
        page.get_by_role('button', name='Next page').click()
        expect(page.locator('.job-count')).to_have_text('26–32 of 32 jobs')
        page.route('**/api/jobs', lambda route: route.fulfill(status=503, json={'error': 'Synthetic refresh unavailable'}))
        refresh()
        expect(page.get_by_role('alert')).to_contain_text('Synthetic refresh unavailable')
        expect(body).to_have_count(7)
        page.unroute('**/api/jobs')
        refresh()
        expect(page.get_by_role('alert')).to_have_count(0)
        expect(page.locator('.job-count')).to_have_text('26–32 of 32 jobs')
        page.get_by_role('button', name='Previous page').click()
        search.fill(rows[3]['id'])
        trigger = row(3).get_by_role('button', name='View details')
        trigger.focus()
        page.keyboard.press('Enter')
        detail = details(3)
        expect(detail.get_by_text('The editor can’t read', exact=False)).to_be_visible()
        trace = detail.get_by_text('Error details', exact=True)
        frames = detail.get_by_text('at Object.readFileSync', exact=False)
        expect(frames).to_be_hidden()
        trace.press('Enter')
        expect(frames).to_be_visible()
        expect(frames).to_contain_text('provider-runner.mjs')
        trace.press('Enter')
        expect(frames).to_be_hidden()
        diagnostic = detail.get_by_text('Worker diagnostic', exact=True)
        diagnostic.click()
        expect(detail.get_by_text('Synthetic worker diagnostic')).to_be_visible()
        assert_modal_actions(page, detail, detail.get_by_role('button', name='Close details', exact=True), output=output / 'job-detail', require_scroll=True)
        diagnostic.focus()
        store.put('jobs', rows[3]['id'], {**rows[3], 'updated': now + 60, 'error': 'New detail from native status'})
        expect(detail.get_by_text('New detail from native status')).to_be_visible(timeout=10000)
        expect(diagnostic).to_be_focused()
        expect(detail.get_by_text('Synthetic worker diagnostic')).to_be_visible()
        page.screenshot(path=str(output / 'jobs-details-390.png'))
        page.keyboard.press('Escape')
        expect(trigger).to_be_focused()
        expect(search).to_have_value(rows[3]['id'])
        search.fill('')
        page.set_viewport_size({'width': 1440, 'height': 900})
        # The selected ID remains stable even when it moves to another page.
        opened = show(0)
        expect(opened.get_by_role('button', name='Open editor')).to_be_enabled()
        store.put('jobs', rows[0]['id'], {**rows[0], 'updated': now - 4000, 'completion': 'Moved to another page'})
        expect(opened).to_contain_text('Moved to another page', timeout=10000)
        expect(row(0)).to_have_count(0)
        (store.path / 'jobs' / (rows[0]['id'] + '.json')).unlink()
        expect(opened.get_by_role('button', name='Open editor')).to_be_disabled(timeout=10000)
        expect(opened).to_contain_text('Moved to another page')
        opened.get_by_role('button', name='Close details').click()
        expect(search).to_be_focused()
        assert not writes, writes
        # Keep the polling consumer unchanged while native POST acknowledgements
        # are held. A background read must not settle the deliberately delayed reply.
        poll_snapshot = {'jobs': [manager_jobs.public(job) for job in store.list('jobs')]}
        page.route('**/api/jobs', lambda route: route.fulfill(json=poll_snapshot))
        # Delay the actual explicit native cancel acknowledgement across close/reopen.
        creation = show(1)
        cancellations = []
        def cancellation_reply():
            deadline = time.monotonic() + 15
            while not cancellations:
                assert time.monotonic() < deadline, 'Native cancellation did not return its acknowledgement'
                page.wait_for_timeout(10)
            return cancellations.pop()
        page.route('**/api/jobs/*/cancel', lambda route: cancellations.append((route,route.fetch())))
        creation.get_by_role('button', name='Cancel creation').click()
        expect(creation.get_by_role('button', name='Requesting cancellation…')).to_be_disabled()
        page.keyboard.press('Escape')
        creation = show(1)
        route, response = cancellation_reply()
        assert response.ok and response.json()['cancel_requested']
        route.fulfill(response=response)
        expect(creation).to_contain_text('Cancellation requested.')
        page.keyboard.press('Escape')
        page.route('**/api/jobs/*/cancel-packages', lambda route: cancellations.append((route,route.fetch())))
        for index, status, message in ((2, 'accepted', 'Cancellation accepted. APT will not start.'),
                                       (7, 'too_late', 'APT has started. Its result will appear here.')):
            packages = show(index)
            packages.get_by_role('button', name='Cancel package installation').click()
            expect(packages.get_by_role('button', name='Requesting cancellation…')).to_be_disabled()
            page.keyboard.press('Escape')
            packages = show(index)
            expect(packages.get_by_role('button', name='Requesting cancellation…')).to_be_disabled()
            expect(packages.get_by_text(message, exact=True)).to_have_count(0)
            route, response = cancellation_reply()
            assert response.ok and response.json()['cancel_status'] == status
            route.fulfill(response=response)
            expect(packages.get_by_text(message, exact=True)).to_be_visible()
            expect(packages.get_by_role('button', name='Cancel package installation')).to_have_count(0)
            page.screenshot(path=str(output / f'jobs-package-cancel-{status}.png'))
            page.keyboard.press('Escape')
        assert len(writes) == 3, writes
        for request, index, endpoint in zip(writes, (1, 2, 7), ('cancel', 'cancel-packages', 'cancel-packages')):
            assert request.endswith(rows[index]['id']+'/'+endpoint), writes
        assert not errors, errors
        assert len(store.list('jobs')) == 31
        report.write_text(json.dumps({'status': 'passed', 'seeded_receipts': 32, 'workers_started': 0,
            'explicit_cancel_requests': len(writes), 'viewports': measurements, 'page_errors': errors},indent=2))


if __name__ == '__main__':
    arguments = argparse.ArgumentParser(description=__doc__)
    arguments.add_argument('--output', type=Path, required=True)
    check(arguments.parse_args().output)

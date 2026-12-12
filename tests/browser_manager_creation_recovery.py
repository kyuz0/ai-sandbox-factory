"""Recover an exact creation submission and preserve a stale New draft through the built manager."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright

from ai_sandbox_factory import creation_defaults, manager, manager_jobs, manager_lifecycle, operation_locks, operations
from ai_sandbox_factory.manager_store import Store
from manager_geometry import check_recovery_notice_dismissal, assert_action_groups, assert_page_width, stub_application_update


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    name = 'manager-recovery-' + uuid4().hex[:10]
    with tempfile.TemporaryDirectory(prefix='factory-create-recovery-') as directory, ExitStack() as cleanup:
        root = Path(directory).resolve()
        cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'host-config'),
                                         SANDBOX_REGISTRY_DIR=str(root / 'registry')))
        state = root / 'state'
        project = root / 'Project chosen before workstation defaults changed'
        project.mkdir()
        user_file = project / 'work.txt'
        user_file.write_text('Keep these project files.')
        operations.save_defaults({'image_source': 'prebuilt', 'engine': 'podman', 'memory': '4g'})
        store = Store(state)
        url = manager.start(state)

        def remove_fixture():
            for job in store.list('jobs'):
                if job.get('kind') != 'creation' or job.get('name') != name:
                    continue
                while manager_jobs.observe(store, job['id'])['status'] not in manager_jobs.TERMINAL:
                    time.sleep(.1)
                # A worker publishes its terminal receipt before releasing its ownership.
                while True:
                    try:
                        with manager_lifecycle.claim(store, job['id']):
                            break
                    except operation_locks.LockBusy:
                        time.sleep(.1)
            if (state / name).is_dir():
                subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state),
                                'delete', name], cwd=ROOT, check=True)
            assert user_file.read_text() == 'Keep these project files.'
        cleanup.callback(remove_fixture)
        cleanup.callback(manager.stop, state)
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                page.set_default_timeout(15000)
                errors, external, requests = [], [], []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('request', lambda request: external.append(request.url) if urlsplit(request.url).scheme in
                        ('http', 'https') and urlsplit(request.url).netloc != urlsplit(url).netloc else None)
                page.on('request', lambda request: requests.append((urlsplit(request.url).path, request.post_data_json))
                        if request.url.endswith(('/api/creation/review','/api/creation/apply')) else None)
                stub_application_update(page)
                page.goto(url)
                expect(page).to_have_title('AI Sandbox Factory')

                def button(label):
                    return page.get_by_role('button', name=label, exact=True)
                def response(path):
                    return page.expect_response(lambda reply: urlsplit(reply.url).path == path)
                def values(draft_id):
                    return store.get('drafts', draft_id)['sections'][0]['values']
                def screen(width, label):
                    page.set_viewport_size({'width': width, 'height': 850})
                    assert_page_width(page)
                    assert_action_groups(page)
                    page.screenshot(path=str(output / f'{label}-{width}.png'))

                button('New sandbox').click()
                name_field = page.get_by_label('Sandbox name', exact=True)
                expect(name_field).to_be_enabled()
                first_receipt = creation_defaults.snapshot()['receipt']
                # Force a defaults edit between loading the form and its first autosave.
                operations.save_defaults({'subagents': True})
                with response('/api/creation/draft') as first:
                    name_field.fill(name)
                original = first.value.json()['id']
                assert json.loads(values(original)['defaults_receipt']) == first_receipt
                with response('/api/creation/draft'):
                    page.get_by_label('Workspace folder', exact=True).fill(str(project))
                original_row = store.get('drafts', original)
                page.get_by_role('button', name='Continue to settings', exact=True).click()
                with response('/api/creation/review') as rejected:
                    button('Review sandbox').click()
                assert rejected.value.status == 409
                clone = button('Copy edits into current defaults')
                expect(clone).to_be_visible()
                screen(390, 'stale')
                screen(820, 'stale')
                screen(1440, 'stale')
                clone.focus()
                with response('/api/creation/draft') as copied:
                    clone.press('Enter')
                new = copied.value.json()['id']
                assert new != original and store.get('drafts', original) == original_row
                assert values(new)['workspace'] == str(project)
                assert json.loads(values(new)['defaults_receipt']) == creation_defaults.snapshot()['receipt']
                with response('/api/creation/review') as reviewed:
                    button('Review sandbox').click()
                review = reviewed.value.json()['id']
                expect(page.get_by_role('heading', name='Review new sandbox')).to_be_visible()
                applied = '/api/creation/apply'
                save = button('Create and start sandbox')
                page.evaluate("""() => {
                    window.fixtureStorageWrite = Storage.prototype.setItem;
                    Storage.prototype.setItem = function(key, value) {
                        if (key.startsWith('factory-manager-creation-submission-v1:')) throw Error('fixture storage unavailable');
                        return window.fixtureStorageWrite.call(this, key, value);
                    };
                }""")
                save.click()
                expect(page.get_by_role('alert')).to_contain_text('fixture storage unavailable')
                assert not any(path == applied for path, _ in requests)
                assert not store.list('jobs') and store.get('drafts', original) == original_row
                page.evaluate('() => { Storage.prototype.setItem = window.fixtureStorageWrite; delete window.fixtureStorageWrite; }')
                # The confirmed plan keeps its operational values after an unrelated host edit.
                operations.save_defaults({'subagents': False})
                def lose_reply(route):
                    admitted = route.fetch()
                    assert admitted.ok, admitted.text()
                    route.fulfill(status=503, json={'error':'Fixture lost the admitted reply.'})
                page.route('**' + applied, lose_reply, times=1)
                save.click()
                expect(page.get_by_role('alert')).to_contain_text('Fixture lost the admitted reply')
                expect(button('Retry same submission')).to_be_visible()
                exact = [body for path, body in requests if path == applied]
                assert len(exact) == 1 and exact[0]['review'] == review
                page.reload()
                notice = page.get_by_role('region', name='Unconfirmed creation submission')
                expect(notice).to_contain_text(name)
                check_recovery_notice_dismissal(page, 'creation', output)
                notice.get_by_role('button', name='Check creation submission').click()
                expect(page.get_by_role('heading', name='Check creation submission')).to_be_visible()
                expect(page.get_by_text(name, exact=False).first).to_be_visible()
                screen(390, 'recovery')
                with response(applied) as retried:
                    button('Retry same submission').click()
                job = retried.value.json()
                assert job['id'] == review and job['invocation'] == exact[0]['invocation']
                assert [body for path, body in requests if path == applied] == [exact[0], {**exact[0], 'lookup_only': True}]
                assert sum(path == '/api/creation/review' for path, _ in requests) == 2
                card = page.locator(f'[data-job-id="{review}"]')
                expect(card).to_contain_text('Completed', timeout=600000)
                assert store.get('jobs', review)['status'] == 'succeeded'
                config = json.loads((state / name / 'config.json').read_text())
                assert config['subagents'] and Path(config['workspace']) == project
                assert len(store.list('jobs')) == 1 and store.get('drafts', original) == original_row
                page.reload()
                expect(button('New sandbox')).to_be_visible()
                expect(notice).to_have_count(0)
                legacy_values = {**values(original), 'name': 'older-creation-draft'}
                del legacy_values['defaults_receipt']
                legacy = store.save_draft(uuid4().hex, name='@creation', instance=store.identity, revision=0,
                    sections=[{'section':'creation', 'values':legacy_values}])
                button('New sandbox').click()
                page.get_by_text('Saved creation drafts', exact=True).click()
                button('Resume older-creation-draft').click()
                expect(clone).to_be_visible()
                with response('/api/creation/draft') as replacement:
                    clone.click()
                assert values(replacement.value.json()['id'])['name'] == legacy_values['name']
                assert store.get('drafts', legacy['id']) == legacy
                assert not errors and not external and not page.locator('vite-error-overlay').count(), (errors, external)
                report.write_text(json.dumps({'status':'passed', 'source_draft':original, 'clone':new,
                    'job':job['id'], 'apply_requests':2, 'creates':1, 'viewports':[1440,820,390]}, indent=2) + '\n')
            except BaseException:
                page.screenshot(path=str(output / 'failure.png'), full_page=True)
                (output / 'failure.txt').write_text(page.locator('body').inner_text())
                raise
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

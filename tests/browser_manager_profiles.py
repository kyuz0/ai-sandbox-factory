"""Editable profile fork, stale review and rebuild through the shipped web manager."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright

from ai_sandbox_factory import manager, manager_store, operation_locks, operations, profile_edit, sandbox
from browser_manager_runtime import engine
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-manager-profiles-') as temporary, ExitStack() as resources:
        root = Path(temporary)
        resources.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'),
                                           SANDBOX_REGISTRY_DIR=str(root / 'library')))
        state, workspace = root / 'state', root / 'project'
        workspace.mkdir()
        sentinel = workspace / 'keep.txt'
        sentinel.write_text('Preserve workspace data.\n')
        destination = root / 'source folders' / 'maintained team profile with a long folder name'
        name = 'manager-profile-' + uuid.uuid4().hex[:8]
        service = operations.Service(state)
        resources.callback(service.close)

        def idle():
            deadline = time.monotonic() + 60
            while operation_locks.in_use(name):
                assert time.monotonic() < deadline, 'Profile worker retained its lifecycle lock after completion'
                time.sleep(.05)

        def cleanup():
            if (state / name / 'config.json').exists():
                idle()
                service.run(['delete', name], lambda line: None)

        resources.callback(cleanup)
        created = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state),
            'create', name, '--workspace', str(workspace), '--profile', 'base', '--engine', 'podman',
            '--network', 'allowlist', '--editor', 'cli', '--no-browser', '--memory', '4g', '--start', '--json'],
            cwd=ROOT, capture_output=True, text=True)
        assert created.returncode == 0, created.stderr or created.stdout
        container = sandbox.names(service.config(name))[0]
        engine('exec', container, 'sh', '-c', 'printf keep-private-home > /home/node/manager-profile-fixture')
        url = manager.start(state)
        resources.callback(manager.stop, state)
        store = manager_store.Store(state)
        errors, jobs = [], []
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                page.on('pageerror', lambda error: errors.append(str(error)))
                stub_application_update(page)
                page.goto(url)
                expect(page).to_have_title('AI Sandbox Factory')
                nav = page.get_by_role('navigation', name='Main navigation')
                profile = page.locator('[data-control="profile"]')
                review = page.get_by_role('button', name='Review all changes', exact=True)
                apply = page.get_by_role('button', name='Apply all changes', exact=True)

                def settings():
                    nav.get_by_role('button', name='Sandboxes', exact=True).click()
                    row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                    row.get_by_role('button', name='Settings', exact=True).click()
                    page.get_by_role('navigation', name='Settings areas').get_by_role(
                        'button', name='Resources & environment', exact=False).click()
                    expect(profile).to_be_visible()

                def submit():
                    with page.expect_response(lambda response: response.url.endswith('/apply')) as reply:
                        apply.click()
                    assert reply.value.status == 200, reply.value.text()
                    job_id = reply.value.json()['id']
                    card = page.locator(f'[data-job-id="{job_id}"]')
                    expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain)$'), timeout=900000)
                    job = store.get('jobs', job_id)
                    assert job['status'] == 'succeeded' and [(step['id'], step['status']) for step in job['steps']] == [
                        ('configuration', 'completed')], job
                    jobs.append(job_id)
                    idle()

                settings()
                action = profile.get_by_role('button', name='Create editable copy', exact=True)
                action.focus()
                action.press('Enter')
                folder = profile.get_by_label('Folder for editable copy', exact=True)
                folder.fill(str(destination))
                page.get_by_label('Memory limit', exact=True).fill('6g')
                expect(review).to_be_enabled()
                nav.get_by_role('button', name='Sandboxes', exact=True).click()
                settings()
                page.get_by_text(re.compile('^Saved drafts')).click()
                page.get_by_role('button', name='Resume draft', exact=True).click()
                expect(folder).to_have_value(str(destination))
                expect(page.get_by_label('Memory limit', exact=True)).to_have_value('6g')
                for width, height in ((1440, 1000), (820, 1080), (390, 844)):
                    page.set_viewport_size({'width': width, 'height': height})
                    folder.scroll_into_view_if_needed()
                    assert_page_width(page)
                    assert_action_groups(page)
                review.click()
                expect(page.get_by_text(str(destination), exact=True)).to_be_visible()
                expect(page.get_by_text(re.compile('Project files, private home, saved chats'))).to_be_visible()
                assert not destination.exists()
                page.screenshot(path=str(output / 'fork-review-narrow.png'), full_page=True)
                submit()
                config = service.config(name)
                assert config['memory'] == '6g' and config[profile_edit.EDIT]['path'] == str(destination)
                assert engine('exec', container, 'cat', profile_edit.PATH + '/profile.md') == (destination / 'profile.md').read_text().strip()

                settings()
                profile.get_by_role('button', name='Review profile changes', exact=True).click()
                review.click()
                expect(page.get_by_text(re.compile('These files match the applied profile'))).to_be_visible()
                expect(apply).to_be_disabled()
                page.get_by_role('button', name='Back to editing', exact=True).click()
                document = destination / 'profile.md'
                document.write_text(document.read_text() + '\nReviewed profile change.\n')
                review.click()
                expect(page.get_by_text('Changed: profile.md', exact=True)).to_be_visible()
                detail = page.get_by_text('View profile diff', exact=True)
                detail.focus()
                detail.press('Enter')
                expect(page.locator('.worker-diagnostic').filter(has_text='+Reviewed profile change.')).to_be_visible()
                document.write_text(document.read_text() + 'Additional edit after review.\n')
                apply.click()
                expect(page.get_by_role('alert')).to_contain_text('changed after review')
                assert len(store.list('jobs')) == 1
                page.get_by_role('button', name='Back to editing', exact=True).click()
                page.set_viewport_size({'width': 1440, 'height': 1000})
                review.click()
                page.get_by_text('View profile diff', exact=True).click()
                expect(page.locator('.worker-diagnostic').filter(has_text='+Additional edit after review.')).to_be_visible()
                assert_page_width(page)
                assert_action_groups(page)
                page.screenshot(path=str(output / 'profile-diff.png'), full_page=True)
                submit()
                config = service.config(name)
                assert (Path(config['profile']['path']) / 'profile.md').read_bytes() == document.read_bytes()
                assert engine('exec', container, 'cat', '/home/node/manager-profile-fixture') == 'keep-private-home'
                assert engine('exec', container, 'cat', '/workspace/keep.txt') == sentinel.read_text().strip()
                assert not errors, errors
                report.write_text(json.dumps({'jobs': jobs, 'viewports': [1440, 820, 390], 'status': 'passed'}, indent=2) + '\n')
            except BaseException:
                page.screenshot(path=str(output / 'failure.png'), full_page=True)
                (output / 'failure.txt').write_text(page.locator('body').inner_text())
                raise
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output)

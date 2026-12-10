"""Real browser -> HTTP -> detached settings worker -> saved native preference.

Uses a fresh saved Codex configuration without starting containers, signing in,
calling a model or substituting the Apply implementation. The preference applies
on the next agent launch. All test state and workspace content are disposable.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_application


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'apply-result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-manager-apply-') as temporary:
        root = Path(temporary)
        state_root, workspace = root / 'state', root / 'workspace'
        workspace.mkdir()
        sentinel = workspace / 'user-work.txt'
        sentinel.write_text('Synthetic user work must stay intact.\n')
        name = 'manager-native-apply'
        command = [sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root),
                   'create', name, '--primary-agent', 'codex', '--primary-auth', 'login',
                   '--profile', 'base', '--workspace', str(workspace), '--engine', 'podman',
                   '--network', 'unrestricted', '--editor', 'cli', '--no-browser', '--json']
        created = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        if created.returncode:
            raise AssertionError(f'Saved fixture creation exited {created.returncode}: {created.stderr or created.stdout}')
        url = manager.start(state_root)
        errors = []
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(url)
                    row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                    row.get_by_role('button', name='Settings', exact=True).click()
                    page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Approvals & sandbox', exact=False).click()
                    approval = page.locator('select').filter(has=page.locator('option[value="manual"]'))
                    expect(approval).to_have_count(1)
                    with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/draft')) as saved:
                        approval.select_option('manual')
                    assert saved.value.status == 200, saved.value.text()
                    page.get_by_role('button', name='Review all changes', exact=True).click()
                    expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                    page.screenshot(path=str(output / 'apply-review.png'), full_page=True)
                    with page.expect_response(lambda response: response.url.endswith('/apply')) as admitted:
                        page.get_by_role('button', name='Apply all changes', exact=True).click()
                    assert admitted.value.status == 200, admitted.value.text()
                    job = admitted.value.json()
                    result = page.locator(f'[data-job-id="{job["id"]}"]')
                    expect(result).to_contain_text('Completed', timeout=30000)
                    result.get_by_role('button', name='View details').click()
                    details = page.locator(f'[data-job-details="{job["id"]}"]')
                    expect(details.locator('.job-steps')).to_contain_text('Completed')
                    state = state_root / name
                    config = json.loads((state / 'config.json').read_text())
                    assert config['options']['native_approval'] == 'manual', config['options']['native_approval']
                    assert sentinel.read_text() == 'Synthetic user work must stay intact.\n'
                    app = manager_application.Application(state_root)
                    try:
                        assert app.job(job['id'])['status'] == 'succeeded'
                    finally:
                        app.close()
                    step = details.locator('.job-steps > li').first
                    label, outcome = step.locator('strong').bounding_box(), step.locator('span').bounding_box()
                    assert label and outcome and outcome['x'] - (label['x'] + label['width']) >= 16, 'Step status is attached to its label'
                    details.get_by_role('button', name='Close details').click()
                    refresh_box = page.get_by_role('button', name='Refresh jobs', exact=True).bounding_box()
                    card_box = result.bounding_box()
                    assert refresh_box and card_box and card_box['y'] - (refresh_box['y'] + refresh_box['height']) >= 24, 'Job rows are attached to the refresh control'
                    page.screenshot(path=str(output / 'apply-complete.png'), full_page=True)
                    page.set_viewport_size({'width': 390, 'height': 844})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Jobs overflow the narrow viewport'
                    page.screenshot(path=str(output / 'apply-narrow.png'), full_page=True)
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    manager.stop(state_root)
                    page.goto(manager.start(state_root))
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    expect(page.locator(f'[data-job-id="{job["id"]}"]')).to_contain_text('Completed')
                    shutil.rmtree(state)
                    page.get_by_role('button', name='Refresh jobs', exact=True).click()
                    expect(page.locator(f'[data-job-id="{job["id"]}"]')).to_contain_text('Completed')
                    assert sentinel.is_file()
                    assert not errors, errors
                    report.write_text(json.dumps({'status': 'passed', 'job': job['id'],
                        'flows': ['actual CLI saved configuration', 'browser grouped review', 'HTTP admission',
                                  'real detached settings batch', 'saved preference', 'controller restart/new pairing',
                                  'root result after sandbox-state deletion', 'workspace preservation'],
                        'containers_started': 0, 'model_calls': 0, 'console_errors': errors}, indent=2) + '\n')
                finally:
                    browser.close()
        finally:
            manager.stop(state_root)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

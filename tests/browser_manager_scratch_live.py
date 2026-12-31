"""Drive the installed Linux manager and real scratch guest from a private browser profile."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time

from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
from scratch_linux_live import active_ssh
from manager_geometry import assert_review_actions, expand_creation_sections


def check(cli, output):
    output.mkdir(parents=True, exist_ok=True)
    name = 'vm-' + secrets.token_hex(6)
    # /tmp can be a RAM disk. Keep the guest on persistent local storage.
    root = Path(tempfile.mkdtemp(prefix='vm-', dir='/var/tmp'))
    state, workspace = root / 'state', root / 'project'
    workspace.mkdir()
    marker = workspace / 'project.txt'
    marker.write_text('Preserve the project.')
    env = dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'packages'))
    env.pop('PYTHONPATH', None)
    report = output / 'scratch-live.json'
    result = {'status': 'retained', 'root': str(root), 'name': name, 'steps': []}

    def record(label):
        result['steps'].append(label)
        report.write_text(json.dumps(result, indent=2) + '\n')
        print(label, flush=True)

    def run(*args):
        return subprocess.check_output([cli, '--state-dir', str(state), *args], env=env, cwd=root, text=True).strip()

    def status(expected):
        value = json.loads(run('scratch', 'status', name, '--json'))
        assert value['state'] == expected, value['error']
        assert value['ready'] == (expected == 'running')
        return value

    record('Isolated fixture ' + name)
    url = run('web', '--no-browser')
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            page = browser.new_page(viewport=dict(width=1440, height=900))
            page.set_default_timeout(30000)
            expect.set_options(timeout=30000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            try:
                page.goto(url)
                row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))

                def button(label):
                    return page.get_by_role('button', name=label, exact=True)

                def inventory():
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes').click()
                    with page.expect_response(lambda r:r.url.endswith('/api/inventory')):
                        button('Refresh').click()

                def menu(label):
                    row.get_by_label('More actions for ' + name, exact=True).click()
                    page.get_by_role('menuitem', name=label, exact=True).click()

                def apply(label, endpoint='/lifecycle-apply'):
                    with page.expect_response(lambda r:r.url.endswith(endpoint)) as response:
                        button(label).click()
                    assert response.value.ok, response.value.text()
                    job = response.value.json()
                    assert job['name'] == name
                    card = page.locator(f'[data-job-id="{job["id"]}"]')
                    badge = card.locator('.job-status')
                    expect(badge).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain|cancelled)$'),
                                                    timeout=1800000)
                    if badge.get_attribute('data-status') != 'succeeded':
                        card.get_by_role('button', name='View details').click()
                        raise AssertionError(page.locator(f'[data-job-details="{job["id"]}"]').inner_text())
                    expect(badge).to_contain_text('Completed')
                    record(label + ' · ' + job['id'])
                    inventory()

                def parent(action):
                    row.get_by_role('button', name=action, exact=True).click()
                    apply(action + ' sandbox')

                def open_client(starting):
                    with page.expect_popup() as popup, page.expect_response(
                            lambda r:r.url.endswith('/editor-link') and r.ok, timeout=300000):
                        row.get_by_role('button', name='Open', exact=True).click()
                    editor = popup.value
                    expect(editor.frame_locator('#editor').locator('.monaco-workbench')).to_be_visible(timeout=120000)
                    assert editor.evaluate('window.opener === null')
                    deadline = time.monotonic() + 90
                    while True:
                        try:
                            if any(frame.get_by_label('Message Pi', exact=True).count() or
                                   frame.get_by_role('heading', name='Start or resume a Pi session', exact=True).count()
                                   for frame in editor.frames):
                                break
                        except PlaywrightError as error:
                            if 'Frame was detached' not in str(error):
                                raise
                        assert time.monotonic() < deadline, 'Pi never finished opening in the saved editor'
                        page.wait_for_timeout(250)
                    editor.close()
                    record('Open saved browser client from ' + starting)
                    inventory()
                    expect(row.get_by_role('button', name='Stop', exact=True)).to_be_visible()

                def vm(label, expected):
                    menu('Scratch VM…')
                    if label in ('Reset', 'Delete'):
                        page.locator('summary').filter(has_text='Reset or delete VM').press('Enter')
                        expect(page.get_by_text('Both actions permanently erase the VM disk.')).to_be_visible()
                    button(label + ' VM' + ('…' if label in ('Create', 'Delete', 'Reset') else '')).click()
                    expect(button(label + ' scratch VM')).to_be_enabled()
                    if label == 'Delete':
                        assert_review_actions(page, 'scratch-delete', output)
                    apply(label + ' scratch VM')
                    return status(expected)

                button('New sandbox').click()
                button('Expert').click()
                page.get_by_label('Sandbox name', exact=True).fill(name)
                page.get_by_label('Workspace folder', exact=True).fill(str(workspace))
                page.get_by_label('Coding agent', exact=True).select_option('pi')
                expand_creation_sections(page)
                page.get_by_label('Container engine', exact=True).select_option('podman')
                page.get_by_label('Image setup', exact=True).select_option('local')
                page.get_by_label('Open with', exact=True).select_option('browser')
                page.get_by_label('Network mode', exact=True).select_option('allowlist')
                page.get_by_label('Browser tools', exact=True).uncheck()
                block = page.locator('[data-field="scratch_vm"]')
                block.locator(':scope > summary').click()
                enable = block.get_by_role('switch', name='Enable Scratch VM')
                expect(enable).not_to_be_checked()
                enable.press('Space')
                block.locator('summary').filter(has_text='Choose actions').click()
                block.get_by_role('radio', name='Start · Allow').check()
                block.locator('summary').filter(has_text='VM limits').click()
                block.get_by_label('Disk (GiB)', exact=True).fill('12')
                button('Review sandbox').click()
                expect(page.locator('body')).to_contain_text('12 GiB disk')
                apply('Create and start sandbox', '/api/creation/apply')
                assert status('absent')['policy']['allow'] == ['start']
                open_client('running')
                parent('Stop')
                open_client('stopped')
                parent('Stop')
                parent('Start')

                def settings():
                    row.get_by_role('button', name='Settings', exact=True).click()
                    button('Resources & environment').click()
                    block.locator(':scope > summary').click()
                    block.locator('summary').filter(has_text='Network').click()

                settings()
                block.get_by_label('Workspace ports').fill('3000')
                button('Review all changes').click()
                expect(page.locator('body')).to_contain_text('workspace:3000')
                apply('Apply all changes', f'/api/sandboxes/{name}/apply')
                assert status('absent')['policy']['ports'] == [3000]
                settings()
                expect(block.get_by_label('Workspace ports')).to_have_value('3000')
                inventory()
                assert vm('Create', 'running')['ports'] == [3000]
                menu('Scratch VM…')
                expect(page.get_by_text('ssh scratch', exact=True)).to_be_visible()
                page.screenshot(path=str(output / 'running.png'))
                page.locator('summary').filter(has_text='Connections').click()
                page.get_by_label('Internet access').select_option('off')
                button('Review connections').click()
                apply('Change VM connections')
                restricted = status('running')
                assert not restricted['internet'] and restricted['ports'] == [3000]
                page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Scratch VMs').click()
                page.context.grant_permissions(['clipboard-read', 'clipboard-write'])
                button('Copy SSH command').click()
                expect(page.get_by_text('Copied.', exact=False)).to_be_visible()
                copied = shlex.split(page.evaluate('navigator.clipboard.readText()'))
                assert copied == [str(cli), '--state-dir', str(state), 'scratch', 'ssh', name], copied
                inventory()
                # A new terminal does not inherit the manager's private provider PATH.
                with active_ssh(cli, state, name, dict(env, PATH=os.defpath), command=copied):
                    record('Opened the copied SSH command in a fresh terminal')
                    vm('Stop', 'stopped')
                menu('Scratch VM…')
                page.locator('summary').filter(has_text='Resize VM').click()
                page.get_by_label('RAM (GiB)', exact=True).fill('3')
                button('Review resize').click()
                apply('Resize scratch VM')
                assert status('stopped')['size']['memory_gib'] == 3
                assert not vm('Start', 'running')['internet']
                assert not vm('Reset', 'running')['internet']
                with active_ssh(cli, state, name, env):
                    vm('Delete', 'absent')
                parent('Stop')
                menu('Delete sandbox')
                expect(page.locator('#delete-summary')).not_to_contain_text('scratch VM')
                button('Back').click()
                parent('Start')
                vm('Create', 'running')
                with active_ssh(cli, state, name, env) as session:
                    menu('Delete sandbox')
                    warning = page.locator('#delete-summary > p > strong').filter(has_text='scratch VM and its disk')
                    expect(warning).to_be_visible()
                    expect(warning).to_contain_text('SSH sessions will close')
                    page.screenshot(path=str(output / 'delete-warning.png'))
                    button('Back').click()
                    assert status('running')['ready'] and session.poll() is None
                    menu('Delete sandbox')
                    page.get_by_label(f'Type {name} to confirm', exact=True).fill(name)
                    assert_review_actions(page, 'delete-with-vm', output)
                    assert session.poll() is None
                    apply('Delete sandbox')
                assert json.loads(run('scratch', 'list', '--json')) == []
                record('Closed active SSH and removed the VM with its parent')
                expect(row).to_have_count(0)
                assert not (state / name).exists()
                assert marker.read_text() == 'Preserve the project.'
                assert not errors, errors
            except BaseException:
                page.screenshot(path=str(output / 'failure.png'))
                raise
            finally:
                browser.close()
    finally:
        run('web', 'stop')
    shutil.rmtree(root)
    result['status'] = 'passed'
    record('Verified workspace retention and removed isolated fixture')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    check(args.cli.resolve(), args.output.resolve())

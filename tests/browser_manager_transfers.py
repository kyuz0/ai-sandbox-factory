"""Exercise the shipped transfer form and detached workers against disposable Pi chat storage."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_store, operations, sandbox, session_archive, settings_archive
from browser_manager_runtime import engine
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update


def check(image, output):
    output.mkdir(parents=True, exist_ok=True)
    engine('image', 'exists', image)
    with tempfile.TemporaryDirectory(prefix='factory-chat-transfer-') as temporary, ExitStack() as resources:
        folder = Path(temporary)
        state, workspace = folder / 'state', folder / 'workspace'
        workspace.mkdir()
        sentinel = workspace / 'keep.txt'
        sentinel.write_text('Keep the project.')
        resources.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(folder / 'config'),
                                           SANDBOX_REGISTRY_DIR=str(folder / 'library')))
        name = 'manager-transfer-' + secrets.token_hex(5)
        service = operations.Service(state)
        resources.callback(service.close)
        service.run(['create', name, '--workspace', str(workspace), '--profile', 'base', '--engine', 'podman',
                     '--network', 'allowlist', '--no-browser', '--editor', 'cli', '--json'], lambda _: None)
        cfg = service.config(name)
        container, _, _, volume = sandbox.names(cfg)
        engine('volume', 'create', '--label', f'{sandbox.LABEL}={name}', volume)
        resources.callback(engine, 'volume', 'rm', '-f', volume)
        engine('create', '--name', container, '--pull=never', '--network=none', '--label', f'{sandbox.LABEL}={name}',
               '--userns=keep-id:uid=1000,gid=1000', '-v', f'{volume}:/home/node',
               '--entrypoint=/bin/true', image)
        resources.callback(engine, 'rm', '-f', '--ignore', container)
        before = sandbox.inspect(cfg, container)
        store = manager_store.Store(state)
        instance = manager_store.sandbox_instance(state / name, create=True)
        for i in range(27):
            store.save_draft(secrets.token_hex(16), name='@transfers:' + name, instance=instance, revision=0,
                sections=[{'section': 'transfer', 'values': {'action': 'export-settings', 'directory': str(folder),
                    'filename': f'long-saved-filename-{i:02}-' + 'saved-' * 16 + '.zip'}}])
        source = folder / ('incoming-' + 'conversation-' * 7 + '.jsonl')
        source.symlink_to(folder / 'original-transcript')
        source.write_text('{"type":"session","version":3,"id":"transfer-receiver","cwd":"/before"}\n'
                          '{"type":"message","message":{"content":"synthetic retained chat"}}\n')
        original = source.read_bytes()
        url = manager.start(state)
        resources.callback(manager.stop, state)
        with sync_playwright() as driver, driver.chromium.launch() as browser:
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            errors, jobs = [], []
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            stub_application_update(page)
            page.goto(url)
            expect(page).to_have_title('AI Sandbox Factory')
            nav = page.get_by_role('navigation', name='Main navigation')
            def open_view():
                nav.get_by_role('button', name='Sandboxes', exact=True).click()
                row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                trigger = row.get_by_label(f'More actions for {name}', exact=True)
                trigger.focus()
                trigger.press('Enter')
                action = page.get_by_role('menuitem', name='Transfer settings and chats', exact=True)
                expect(action).to_be_visible()
                action.focus()
                action.press('Enter')
                expect(page.get_by_role('heading', name='Transfer settings and chats', exact=True)).to_be_visible()
            def review():
                page.get_by_role('button', name='Review transfer', exact=True).click()
                expect(page.get_by_role('heading', name='Review transfer', exact=True)).to_be_visible(timeout=30000)
            def details(key):
                row = page.locator(f'[data-job-id="{key}"]')
                row.get_by_role('button', name='View details', exact=True).click()
                panel = page.locator(f'[data-job-details="{key}"]')
                expect(panel.locator('.job-detail-meta .job-status')).to_have_text('Completed', timeout=90000)
                return panel
            def apply(label):
                with page.expect_response(lambda response: response.url.endswith('/transfers/apply')) as received:
                    page.get_by_role('button', name=label, exact=True).click()
                assert received.value.status == 200, received.value.text()
                key = received.value.json()['id']
                jobs.append(key)
                return details(key)
            def close_details(panel):
                panel.get_by_role('button', name='Close details', exact=True).click()

            page.route('**/transfers/metadata', lambda route: route.fulfill(status=503, json={'error':'Synthetic load interruption'}), times=1)
            open_view()
            expect(page.get_by_role('alert')).to_contain_text('Synthetic load interruption')
            page.get_by_role('button', name='Retry loading transfers').click()
            choice = page.get_by_role('combobox', name='Action', exact=True)
            expect(choice).to_have_value('export-settings')
            drafts = page.locator('details.transfer-drafts')
            drafts.locator('summary').click()
            drafts.get_by_role('button', name='Next page').click()
            expect(drafts.get_by_text('Page 2 of 2')).to_be_visible()
            drafts.get_by_label('Search transfer drafts').fill('long-saved-filename-03-')
            expect(drafts.get_by_role('table').get_by_role('row')).to_have_count(2)
            for width in (1440, 820, 390):
                page.set_viewport_size({'width': width, 'height': 900})
                assert_page_width(page)
                assert_action_groups(page)
                # A responsive footer must leave the focused draft search reachable after resizing.
                page.evaluate('''() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))''')
                search = drafts.get_by_label('Search transfer drafts')
                expect(search).to_be_focused()
                assert search.evaluate('''input => {
                    const field = input.getBoundingClientRect(), footer = document.querySelector('.draft-footer').getBoundingClientRect();
                    return field.width > 0 && field.height > 0 && field.bottom <= footer.top - 4;
                }''')
                for control in page.locator('.transfer-field input, .transfer-field select, .transfer-path button').all():
                    assert control.evaluate('''node => {
                        const box = node.getBoundingClientRect(), field = node.closest('.transfer-field').getBoundingClientRect();
                        return box.width > 0 && box.height > 0 && box.left >= field.left - 1 && box.right <= field.right + 1;
                    }''')
                if width == 1440:
                    rect = drafts.locator('tbody tr').first.bounding_box()
                    assert rect and 48 <= rect['height'] <= 56, rect
                page.screenshot(path=str(output / f'transfer-form-{width}.png'))
            page.set_viewport_size({'width': 1440, 'height': 900})
            row_name = drafts.get_by_role('button', name='Export settings, view details', exact=True)
            row_name.focus()
            row_name.press('Enter')
            info = page.get_by_role('dialog')
            expect(info).to_contain_text('long-saved-filename-03-')
            info.press('Escape')
            expect(row_name).to_be_focused()
            drafts.get_by_role('button', name='Resume', exact=True).click()
            expect(page.get_by_label('Backup filename')).to_have_value('long-saved-filename-03-' + 'saved-' * 16 + '.zip')
            page.route('**/transfers/metadata', lambda route: route.fulfill(status=503, json={'error':'Synthetic refresh interruption'}), times=1)
            drafts.get_by_role('button', name='Refresh drafts').click()
            expect(page.get_by_role('alert')).to_contain_text('Synthetic refresh interruption')
            expect(drafts.get_by_role('table').get_by_role('row')).to_have_count(2)
            expect(page.get_by_label('Backup filename')).to_have_value('long-saved-filename-03-' + 'saved-' * 16 + '.zip')
            page.get_by_role('button', name='Retry loading transfers').click()
            expect(page.get_by_role('alert')).to_have_count(0)
            drafts.locator('summary').click()
            destination = folder / ('settings-' + 'long-name-' * 9 + 'backup.zip')
            page.get_by_label('Backup filename').fill(destination.name)
            page.get_by_label('Destination folder').fill(str(folder))
            page.get_by_role('button', name='Browse folders…').click()
            dialog = page.get_by_role('dialog', name='Choose a folder')
            dialog.get_by_role('button', name='Use this folder').click()
            choice.select_option('import-chats')
            page.get_by_label('Source file').fill(str(source))
            choice.select_option('export-settings')
            expect(page.get_by_label('Backup filename')).to_have_value(destination.name)
            review()
            expect(page.get_by_text(str(destination), exact=True)).to_be_visible()
            for width in (1440, 820, 390):
                page.set_viewport_size({'width': width, 'height': 900})
                assert_page_width(page)
                assert_action_groups(page)
                facts = page.locator('.transfer-facts')
                assert facts.evaluate('node => node.scrollWidth <= node.clientWidth + 1')
                page.screenshot(path=str(output / f'transfer-review-{width}.png'))
            page.set_viewport_size({'width': 1440, 'height': 900})
            destination.write_bytes(b'keep existing backup')
            page.get_by_role('button', name='Export settings', exact=True).click()
            expect(page.get_by_role('alert')).to_contain_text('already exists')
            assert destination.read_bytes() == b'keep existing backup'
            destination = folder / 'settings.zip'
            page.get_by_label('Backup filename').fill(destination.name)
            review()
            def lost(route):
                response = route.fetch()
                assert response.status == 200, response.text()
                jobs.append(response.json()['id'])
                route.fulfill(status=503, json={'error':'Synthetic lost transfer reply'})
            page.route('**/transfers/apply', lost, times=1)
            page.get_by_role('button', name='Export settings', exact=True).click()
            expect(page.get_by_role('alert')).to_contain_text('Synthetic lost transfer reply')
            open_view()
            expect(page.get_by_role('button', name='Check transfer submission')).to_be_enabled()
            expect(page.get_by_role('button', name='Review transfer', exact=True).and_(page.locator('button:enabled'))).to_have_count(0)
            with page.expect_response(lambda response: response.url.endswith('/transfers/apply')) as recovered:
                page.get_by_role('button', name='Check transfer submission').click()
            assert recovered.value.json()['id'] == jobs[0], recovered.value.text()
            panel = details(jobs[0])
            expect(panel.get_by_text(str(destination), exact=True)).to_be_visible()
            with settings_archive.open_settings(destination) as opened:
                assert opened.settings['primary_agent'] == 'pi'
            receipt = store.get('jobs', jobs[0])
            assert receipt['transfer_result']['sha256'] == hashlib.sha256(destination.read_bytes()).hexdigest()
            close_details(panel)
            open_view()
            choice.select_option('import-chats')
            page.get_by_label('Source file').fill(str(source))
            page.get_by_role('button', name='Browse files…').click()
            file_dialog = page.get_by_role('dialog', name='Choose a file')
            use_file = file_dialog.get_by_role('button', name='Use this file')
            expect(use_file).to_be_enabled()
            for width in (1440, 820, 390):
                page.set_viewport_size({'width': width, 'height': 900})
                assert_page_width(page)
                assert file_dialog.evaluate('''dialog => {
                    const outer = dialog.getBoundingClientRect();
                    const rects = [...dialog.querySelectorAll('button')].filter(el => el.offsetParent !== null)
                        .map(el => el.getBoundingClientRect());
                    return outer.width > 0 && outer.height > 0 && outer.left >= -1 && outer.right <= innerWidth + 1
                        && rects.every(rect => rect.width > 0 && rect.height > 0 && rect.right <= outer.right + 1);
                }''')
            page.set_viewport_size({'width': 1440, 'height': 900})
            use_file.focus()
            use_file.press('Enter')
            expect(page.get_by_role('button', name='Browse files…')).to_be_focused()
            expect(page.get_by_label('Source file')).to_have_value(str(source))
            review()
            expect(page.get_by_text('1 saved chat', exact=True)).to_be_visible()
            panel = apply('Import chats')
            expect(panel.get_by_text(str(source), exact=True)).to_be_visible()
            assert store.get('jobs', jobs[-1])['transfer_result']['added'] == 1
            close_details(panel)
            open_view()
            choice.select_option('export-chats')
            archive = folder / 'chats.zip'
            page.get_by_label('Destination folder').fill(str(folder))
            page.get_by_label('Backup filename').fill(archive.name)
            review()
            # Hold the browser's reply after the host has durably accepted the export.
            # A later acknowledgement still belongs to Jobs after navigation.
            page.evaluate('''() => {
                const original = window.fetch;
                const gate = new Promise(resolve => { window.releaseTransfer = resolve });
                window.restoreTransferFetch = () => { window.fetch = original };
                window.fetch = async (...args) => {
                    const response = await original(...args);
                    if (String(args[0]).endsWith('/transfers/apply')) {
                        document.documentElement.dataset.acceptedTransfer = (await response.clone().json()).id;
                        await gate;
                    }
                    return response;
                };
            }''')
            with page.expect_response(lambda response: response.url.endswith('/transfers/apply')) as accepted:
                page.get_by_role('button', name='Export chats', exact=True).click()
            assert accepted.value.status == 200, accepted.value.text()
            jobs.append(accepted.value.json()['id'])
            expect(page.locator('html')).to_have_attribute('data-accepted-transfer', jobs[-1])
            nav.get_by_role('button', name='Sandboxes', exact=True).click()
            expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
            page.evaluate('''() => { window.restoreTransferFetch(); window.releaseTransfer(); }''')
            page.evaluate('''async () => {
                const deadline = performance.now() + 10000;
                while (Object.keys(sessionStorage).some(key => key.startsWith('factory-manager-transfer-v1:'))) {
                    if (performance.now() > deadline) throw new Error('Confirmed transfer receipt did not settle');
                    await new Promise(requestAnimationFrame);
                }
            }''')
            expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
            nav.get_by_role('button', name='Jobs', exact=True).click()
            panel = details(jobs[-1])
            expect(panel.get_by_text(str(archive), exact=True)).to_be_visible()
            assert store.get('jobs', jobs[-1])['transfer_result'] == {'count': 1, 'path': str(archive)}
            with ZipFile(archive) as contents:
                member, = session_archive.archive_members(contents)
                restored = contents.read(member).splitlines()
                assert json.loads(restored[0])['cwd'] == '/workspace'
                assert b'synthetic retained chat' in restored[1]
            assert len(jobs) == len(set(jobs)) == len(store.list('jobs')) == 3
            assert source.read_bytes() == original and sentinel.read_text() == 'Keep the project.'
            assert not list((store.path / 'transfers').iterdir())
            after = sandbox.inspect(cfg, container)
            assert after['Id'] == before['Id'] and after['State']['Status'] == before['State']['Status']
            assert not errors, errors
            (output / 'result.json').write_text(json.dumps({'jobs': len(jobs), 'widths': [1440, 820, 390],
                'settings_sha256': receipt['transfer_result']['sha256'], 'import_added': 1, 'export_count': 1}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, help='Prepared local Pi workspace image')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    check(args.image, args.output.resolve())

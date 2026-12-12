"""Import an inspected native settings archive into an independent browser-created sandbox."""
import argparse
import hashlib
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_store, operations, sandbox, settings_transfer
from manager_geometry import assert_action_groups, assert_page_width, expand_creation_sections, stub_application_update


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-archive-creation-') as temporary, ExitStack() as resources:
        root = Path(temporary)
        state = root / 'state'
        resources.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'host-config'),
                                           SANDBOX_REGISTRY_DIR=str(root / 'library')))
        service = operations.Service(state)
        resources.callback(service.close)
        suffix = secrets.token_hex(5)
        source, target = 'manager-export-' + suffix, 'manager-import-' + suffix
        first, second, reports = root / 'sender', root / 'recipient', root / 'reports'
        for directory in (first, second, reports):
            directory.mkdir()
            (directory / 'keep.txt').write_text(directory.name)
        def cleanup():
            for name in (target, source):
                if (state / name).is_dir():
                    service.run(['delete', name], lambda _: None)
        resources.callback(cleanup)
        sender_reports = root / 'sender-reports'
        sender_reports.mkdir()
        folders_file = root / 'folders.json'
        folders_file.write_text(json.dumps([{'name':'reports', 'source':str(sender_reports), 'read_only':True}]))
        service.run(['create', source, '--workspace', str(first), '--profile', 'base', '--engine', 'podman',
                     '--network', 'allowlist', '--folders-file', str(folders_file), '--no-browser', '--editor', 'cli', '--json'], lambda _: None)
        archive = root / 'Shared settings from a project with a longer descriptive name.zip'
        original = settings_transfer.export(state / source, archive)['sha256']
        receipt = manager_store.Store(state)
        with sync_playwright() as driver, driver.chromium.launch() as browser:
            page = browser.new_page(viewport={'width':1440, 'height':900})
            errors = []
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            stub_application_update(page)
            url = manager.start(state)
            resources.callback(manager.stop, state)
            page.add_init_script("""{
              const original = window.fetch;
              const waiting = new Promise(resolve => { window.releaseCreationMetadata = resolve; });
              window.fetch = async (...args) => {
                const response = await original(...args);
                if (new URL(response.url, location.href).pathname === '/api/creation') await waiting;
                return response;
              };
            }""")
            page.goto(url)
            button = lambda label: page.get_by_role('button', name=label, exact=True)
            button('New sandbox').click()
            archive_summary = page.locator('summary').filter(has_text=re.compile(r'^Import settings from a ZIP$'))
            archive_summary.focus()
            archive_summary.press('Enter')
            expect(page.get_by_label('Settings ZIP on this computer')).to_be_visible()
            page.get_by_label('Settings ZIP on this computer').fill(str(archive))
            # An accepted inspect with a lost reply must keep the original ZIP and draft.
            def lose_reply(route):
                reply = route.fetch()
                assert reply.ok, reply.text()
                route.abort()
            page.route('**/api/creation/import', lose_reply, times=1)
            button('Inspect settings ZIP').click()
            expect(page.get_by_role('alert').first).to_be_visible()
            expect(button('Inspect source in a new draft')).to_be_visible()
            page.evaluate('() => { window.releaseCreationMetadata(); }')
            expect(page.get_by_label('Sandbox name',exact=True)).to_be_enabled()
            expect(page.get_by_label('Settings ZIP on this computer')).to_have_value(str(archive))
            held = archive.rename(root / 'retained-original.zip')
            button('Inspect settings ZIP').click()
            imported_summary = page.locator('summary').filter(has_text=re.compile('^' + re.escape('Imported settings · ' + archive.name) + '$'))
            expect(imported_summary).to_be_visible()
            expect(page.get_by_label('Settings ZIP on this computer')).to_have_value(str(archive))
            imported_summary.focus()
            imported_summary.press('Enter')
            expect(page.locator('.creation-archive-digest code')).to_be_visible()
            page.screenshot(path=str(output / 'import-default.png'))
            saved_summary = page.locator('summary').filter(has_text=re.compile(r'^Saved creation drafts$'))
            saved_summary.focus()
            saved_summary.press('Enter')
            expect(page.get_by_role('table', name='Saved creation drafts', exact=True)).to_be_visible()
            page.get_by_label('Sandbox name',exact=True).fill(target)
            page.get_by_label('Workspace folder',exact=True).fill(str(second))
            expand_creation_sections(page)
            page.get_by_label('Image setup',exact=True).select_option('local')
            binding = page.get_by_label('Folder on your computer', exact=True)
            expect(binding).to_have_value('')
            binding.fill(str(reports))
            expect(page.get_by_label('Container profile',exact=True)).to_have_value('@archive')
            folders = page.locator('details.creation-group').filter(has=page.get_by_role('heading', name='Folders', exact=True))
            folders.locator(':scope > summary').focus()
            folders.locator(':scope > summary').press('Enter')
            expect(binding).not_to_be_visible()
            folders.locator(':scope > summary').press('Enter')
            expect(binding).to_have_value(str(reports))
            for width in (1440, 820, 390):
                page.set_viewport_size({'width':width, 'height':900})
                try:
                    assert_page_width(page)
                except AssertionError:
                    page.screenshot(path=str(output / f'import-form-overflow-{width}.png'))
                    overflow = page.evaluate('''() => [...document.querySelectorAll("main *")].filter(e => {
                      const r=e.getBoundingClientRect(); return r.width && r.right>innerWidth+1;
                    }).map(e => [e.tagName,e.className,e.getAttribute("data-field"),Math.round(e.getBoundingClientRect().right),e.outerHTML.slice(0,500)]).slice(0,50)''')
                    raise AssertionError(f'Import form at {width}px extends outside the viewport: {overflow}') from None
                assert_action_groups(page)
                button('Back').click()
                assert_page_width(page)
                assert_action_groups(page)
                imported_summary.scroll_into_view_if_needed()
                page.screenshot(path=str(output / f'import-form-{width}.png'))
                button('Continue to settings').click()
                expect(binding).to_have_value(str(reports))
            page.set_viewport_size({'width':1440, 'height':900})
            button('Review sandbox').click()
            expect(page.get_by_role('heading', name='Review new sandbox', exact=True)).to_be_visible()
            for width in (1440, 820, 390):
                page.set_viewport_size({'width':width, 'height':900})
                assert_page_width(page)
                assert_action_groups(page)
                page.screenshot(path=str(output / f'import-review-{width}.png'))
            with page.expect_response(lambda reply: reply.url.endswith('/api/creation/apply')) as response:
                button('Create and start sandbox').click()
            assert response.value.ok, response.value.text()
            job = response.value.json()
            row = page.locator(f'[data-job-id="{job["id"]}"]')
            expect(row.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|cancelled|uncertain)$'), timeout=900000)
            final = receipt.get('jobs', job['id'])
            assert final['status'] == 'succeeded' and all(step['status'] == 'completed' for step in final['steps']), final
            cfg = service.config(target)
            assert cfg['profile']['digest'] == service.config(source)['profile']['digest']
            assert cfg['workspace'] == str(second)
            assert cfg['extra_folders'] == [{'name':'reports','source':str(reports),'read_only':True}]
            assert sandbox.inspect(cfg, sandbox.names(cfg)[0])['State']['Running']
            assert hashlib.sha256(held.read_bytes()).hexdigest() == original
            for directory in (first, second, reports):
                assert (directory / 'keep.txt').read_text() == directory.name
            # A partial capture can be left behind while a separate inspection
            # keeps the original public draft and its exact request identity.
            page.set_viewport_size({'width':1440, 'height':900})
            page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
            button('New sandbox').click()
            page.get_by_label('Sandbox name',exact=True).fill('unfinished-recipient')
            page.locator('summary').filter(has_text=re.compile(r'^Import settings from a ZIP$')).click()
            page.get_by_label('Settings ZIP on this computer').fill(str(held))
            interrupted = {}
            def partial_reply(route):
                reply = route.fetch()
                assert reply.ok, reply.text()
                key = reply.json()['draft']['id']
                record = receipt.get('transfers', key)
                record.pop('sha256')
                receipt.put('transfers', key, record)
                path = receipt.path / 'transfers' / (key + '.zip')
                path.chmod(0o600)
                path.write_bytes(b'Interrupted private settings copy')
                interrupted.update(id=key, path=path, content=path.read_bytes())
                route.abort()
            page.route('**/api/creation/import', partial_reply, times=1)
            button('Inspect settings ZIP').click()
            expect(page.get_by_role('alert').first).to_be_visible()
            original_draft = next(row for row in receipt.list('drafts') if
                row['sections'][0]['values'].get('name') == 'unfinished-recipient'
                and row['sections'][0]['values'].get('archive_request') == interrupted['id'])
            button('Inspect settings ZIP').click()
            expect(page.get_by_role('alert').first).to_contain_text('interrupted settings copy could not be verified')
            for width in (1440, 820, 390):
                page.set_viewport_size({'width':width, 'height':900})
                assert_page_width(page)
                assert_action_groups(page)
                page.screenshot(path=str(output / f'import-partial-{width}.png'))
            button('Inspect source in a new draft').click()
            expect(page.get_by_text('Imported settings · ' + held.name,exact=True)).to_be_visible()
            assert receipt.get('drafts', original_draft['id']) == original_draft
            assert interrupted['path'].read_bytes() == interrupted['content']
            assert 'sha256' not in receipt.get('transfers', interrupted['id'])
            assert hashlib.sha256(held.read_bytes()).hexdigest() == original
            assert not errors, errors
            (output / 'result.json').write_text(json.dumps({'status':final['status'],'steps':final['steps'],
                'sha256':original, 'profile':cfg['profile']['name'], 'workspace_preserved':True,
                'partial_copy_preserved':True, 'original_draft_preserved':True}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output)

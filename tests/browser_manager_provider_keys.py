"""Built provider-key forms with native credential owners and synthetic storage."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from manager_geometry import assert_confirmation_spacing
from ai_sandbox_factory import manager_connections, manager_http, manager_lifecycle, provider_credentials
from test_manager_provider_keys import ProviderKeys


def check(output):
    from playwright.sync_api import expect, sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    fixture = ProviderKeys()
    try:
        fixture.setUp()
        app = fixture.app
        ref = provider_credentials.save(fixture.local_binding, 'Existing key', 'synthetic-existing-key')
        other = provider_credentials.save({**fixture.local_binding, 'provider': 'old-plugin', 'endpoint': 'https://old.example.invalid/v1'}, 'Old plugin key', 'synthetic-old-key')
        with ExitStack() as cleanup:
            cleanup.enter_context(patch.object(app.service, 'inventory', return_value=[{'name': 'example',
                'workspace': fixture.config['workspace'], 'profile': 'base', 'config': fixture.config,
                'dev': 'missing', 'settings_request': {}}]))
            def launch(store, job, fd, *, private_input):
                try:
                    manager_connections.execute(store.root, job['id'], os.dup(fd), json.loads(private_input))
                except ValueError:
                    pass  # Detached workers expose their terminal result through Jobs.
            cleanup.enter_context(patch.object(manager_lifecycle, 'launch', side_effect=launch))
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            http = manager_http.HTTP(fixture.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=app)
            server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < deadline, 'Provider-key controller did not become ready'
                    time.sleep(.01)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    try:
                        page.goto(http.pair())
                        def open_keys():
                            page.get_by_role('button', name='Sandboxes', exact=True).click()
                            row = page.get_by_role('row').filter(has=page.get_by_text('example', exact=True))
                            row.get_by_label('More actions for example').click()
                            page.get_by_role('menuitem', name='Provider keys', exact=True).click()
                            expect(page.get_by_role('heading', name='Provider keys', exact=True)).to_be_visible()
                            expect(page.get_by_label('Model provider', exact=True)).to_have_count(0)
                            page.get_by_role('button', name='Assign key…', exact=True).click()
                            expect(page.get_by_label('Model provider', exact=True)).to_be_focused()
                            expect(page.get_by_label('Model provider', exact=True)).to_have_value('local-18080')
                        def submit(button, suffix='/provider-keys/apply'):
                            with page.expect_response(lambda response: response.url.endswith(suffix)) as response:
                                page.get_by_role('button', name=button, exact=True).click()
                            assert response.value.status == 200, response.value.text()
                            result = response.value.json()
                            assert result['status'] == 'succeeded', result
                            return result
                        open_keys()
                        expect(page.get_by_label('Azure / Foundry endpoint', exact=True)).to_have_count(0)
                        expect(page.get_by_label('AWS authentication', exact=True)).to_have_count(0)
                        page.get_by_label('API key or bearer token', exact=True).fill('synthetic-retained-entry')
                        with page.expect_response(lambda response: response.url.endswith('/provider-keys/draft')) as draft_reply:
                            page.get_by_label('Save entered key on this computer as · optional', exact=True).fill('Retained key name')
                        assert draft_reply.value.status == 200, draft_reply.value.text()
                        draft_id = draft_reply.value.json()['id']
                        before = app.draft(draft_id)
                        page.get_by_role('button', name='Forget Existing key…', exact=True).click()
                        expect(page.get_by_text('Only the saved workstation key is removed.', exact=False)).to_be_visible()
                        assert_confirmation_spacing(page, page.get_by_label('Type Existing key to forget this saved workstation key', exact=True))
                        page.get_by_label('Type Existing key to forget this saved workstation key', exact=True).fill('Existing key')
                        page.set_viewport_size({'width': 390, 'height': 844})
                        assert page.evaluate('() => document.documentElement.scrollWidth <= innerWidth')
                        page.screenshot(path=str(output / 'forget-review-narrow.png'), full_page=True)
                        page.route('**/provider-keys', lambda route: route.fulfill(status=409,
                            json={'error': 'Synthetic worker still owns lifecycle', 'busy': True}), times=1)
                        with page.expect_response(lambda response: response.url.endswith('/provider-keys/keys')) as refreshed:
                            submit('Forget saved key')
                        assert refreshed.value.status == 200, refreshed.value.text()
                        expect(page.get_by_role('heading', name='Provider keys', exact=True)).to_be_visible()
                        expect(page.get_by_label('API key or bearer token', exact=True)).to_have_value('synthetic-retained-entry')
                        expect(page.get_by_label('Save entered key on this computer as · optional', exact=True)).to_have_value('Retained key name')
                        expect(page.get_by_role('button', name='Forget Existing key…', exact=True)).to_have_count(0)
                        expect(page.get_by_label('API key source', exact=True).locator(f'option[value="{ref}"]')).to_have_count(0)
                        assert app.draft(draft_id) == before
                        assert ref not in provider_credentials.entries() and other in provider_credentials.entries()
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        page.get_by_role('button', name='Hosted connections', exact=True).click()
                        expect(page.get_by_role('dialog', name='Leave entered credentials behind?', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Keep editing', exact=True).click()
                        expect(page.get_by_label('API key or bearer token', exact=True)).to_have_value('synthetic-retained-entry')
                        page.get_by_role('button', name='Review save on this computer', exact=True).click()
                        expect(page.get_by_text('Saving here does not verify the key', exact=False)).to_be_visible()
                        submit('Save workstation key')
                        assert fixture.runtime == {}, 'Save-only changed an active assignment'
                        saved_ref = next(ref for ref, row in provider_credentials.entries(fixture.local_binding).items() if row['label'] == 'Retained key name')
                        open_keys()
                        page.get_by_label('API key source', exact=True).select_option(saved_ref)
                        page.get_by_role('button', name='Review assignment', exact=True).click()
                        expect(page.get_by_text('Use saved key “Retained key name”.', exact=True)).to_be_visible()
                        def lose_reply(route):
                            response = route.fetch()
                            assert response.status == 200, response.text()
                            route.abort('failed')
                        page.route('**/provider-keys/apply', lose_reply, times=1)
                        page.get_by_role('button', name='Assign key', exact=True).click()
                        expect(page.get_by_role('alert')).to_contain_text('Check this same operation')
                        count = sum('credentials' in request and not request.get('check') for request in fixture.requests)
                        submit('Retry submission')
                        assert sum('credentials' in request and not request.get('check') for request in fixture.requests) == count
                        assert fixture.runtime['local-18080']['assignment']['ref'] == saved_ref
                        open_keys()
                        page.get_by_label('Model provider', exact=True).select_option('fixture-plugin')
                        page.get_by_label('API key or bearer token', exact=True).fill('synthetic-plugin-key')
                        page.get_by_role('checkbox', name='Refresh the catalogue when connecting this provider’s first key', exact=True).uncheck()
                        page.get_by_role('button', name='Review assignment', exact=True).click()
                        page.get_by_role('button', name='Back to editing', exact=True).click()
                        expect(page.get_by_label('API key or bearer token', exact=True)).to_have_value('synthetic-plugin-key')
                        page.get_by_role('button', name='Review assignment', exact=True).click()
                        submit('Assign key')
                        assert fixture.runtime['fixture-plugin']['key'] == 'synthetic-plugin-key'
                        open_keys()
                        page.get_by_label('Model provider', exact=True).select_option('fixture-plugin')
                        page.get_by_role('button', name='Review disconnection', exact=True).click()
                        assert_confirmation_spacing(page, page.get_by_label('Type fixture-plugin to disconnect this sandbox’s assigned key', exact=True))
                        page.get_by_label('Type fixture-plugin to disconnect this sandbox’s assigned key', exact=True).fill('fixture-plugin')
                        submit('Disconnect key')
                        assert 'fixture-plugin' not in fixture.runtime
                        assert fixture.runtime['local-18080']['key'] == 'synthetic-retained-entry'
                        persisted = json.dumps([app.store.list(kind) for kind in ('drafts', 'reviews', 'jobs')])
                        assert not any(key in persisted for key in ('synthetic-retained-entry', 'synthetic-plugin-key', 'synthetic-existing-key'))
                        assert not errors, errors
                        result = {'status': 'passed', 'external_inference_calls': 0,
                            'flows': ['managed source entry point', 'scoped local/plugin fields', 'explicit exact-key Forget',
                            'Forget preserves password and draft', 'post-result busy read retries without another operation',
                            'saved-key selectors refresh', 'password navigation guard retained',
                            'native save-only', 'native saved local-key assignment', 'lost reply no redispatch',
                            'native ephemeral plugin assignment', 'Back preserves password', 'native disconnect',
                            'unrelated assignment preserved', 'persistent secret exclusion', 'narrow review'], 'console_errors': errors}
                    except Exception:
                        (output / 'failure.txt').write_text(page.locator('body').inner_text()[:18000])
                        page.screenshot(path=str(output / 'failure.png'), full_page=True)
                        raise
                    finally:
                        browser.close()
            finally:
                server.should_exit = True
                thread.join(20)
                listener.close()
                assert not thread.is_alive(), 'Provider-key controller did not finish shutdown'
    finally:
        assert fixture.doCleanups(), 'Provider-key fixture cleanup did not complete successfully'

    report.write_text(json.dumps(result, indent=2) + chr(10))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output.resolve())

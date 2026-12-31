"""Workstation defaults through the built manager, private drafts and native save worker."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.parse import urlsplit
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright

from ai_sandbox_factory import manager, operations, registry
from ai_sandbox_factory.manager_store import Store
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_network_comparison, assert_action_groups, assert_action_error_revealed, assert_page_width, expand_creation_sections, stub_application_update


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-defaults-browser-') as directory, ExitStack() as cleanup:
        root = Path(directory).resolve()
        runtime = root / 'runtime'
        runtime.mkdir(mode=0o700)
        cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'),
            XDG_DATA_HOME=str(root / 'data'), XDG_RUNTIME_DIR=str(runtime), SANDBOX_REGISTRY_DIR=str(root / 'library')))
        state = root / 'state'
        store = Store(state)
        previous_key = 'synthetic-unchanged-defaults-brave'
        first_key = 'synthetic-abandoned-defaults-key'
        final_key = 'synthetic-reentered-defaults-key'
        endpoint = 'https://search.example.test/v1/responses'
        workspace = str(root / 'Workspace parent for shared engineering projects')
        plugin = root / 'defaults-provider'
        plugin.mkdir()
        (plugin / 'adapter.mjs').write_text("export async function run() { return {state:'ready'}; }\n")
        write_json(plugin / 'provider.json', {'name':'defaults-fixture', 'entry':'adapter.mjs',
            'description':'Defaults fixture plugin', 'settings':{'region':{'type':'text',
            'label':'Default plugin region', 'default':'initial-region'}}})
        registry.add('provider', 'defaults-fixture', str(plugin))
        operations.save_defaults({'model_providers':{'local':{}, 'defaults-fixture':{'region':'source-region'}}})
        operations.save_web_defaults({'enabled': True, 'providers': {'brave': {}}}, {'brave': previous_key})
        url = manager.start(state)
        cleanup.callback(manager.stop, state)
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                page.set_default_timeout(15000)
                errors, external, console = [], [], []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('console', lambda message: console.append((message.text, urlsplit(message.location['url']).path))
                        if message.type in ('warning', 'error') else None)
                page.on('request', lambda request: external.append(request.url) if urlsplit(request.url).scheme in
                        ('http', 'https') and urlsplit(request.url).netloc != urlsplit(url).netloc else None)
                stub_application_update(page)
                page.goto(url)
                expect(page).to_have_title('AI Sandbox Factory')
                nav = page.get_by_role('navigation', name='Main navigation')
                areas = page.get_by_role('navigation', name='Defaults areas')
                def button(name):
                    return page.get_by_role('button', name=name, exact=True)
                def open_defaults():
                    nav.get_by_role('button', name='Defaults', exact=True).click()
                    expect(areas).to_be_visible()
                def area(name):
                    areas.get_by_role('button', name=name, exact=True).click()
                def resume(identifier):
                    disclosure = page.locator('details.saved-drafts')
                    if disclosure.get_attribute('open') is None:
                        disclosure.locator('summary').click()
                    disclosure.locator(f'[data-draft-id="{identifier}"]').get_by_role('button').click()
                def reply(path):
                    return page.expect_response(lambda response: urlsplit(response.url).path == path)
                def payload(draft):
                    return draft['sections'][0]['values']
                def check_private():
                    for file in store.path.rglob('*'):
                        if file.is_file():
                            raw = file.read_bytes()
                            assert not any(key.encode() in raw for key in (previous_key, first_key, final_key)), file.name
                    browser_data = page.evaluate('() => JSON.stringify([sessionStorage,localStorage])')
                    assert not any(key in browser_data for key in (previous_key, first_key, final_key))

                open_defaults()
                area('Model Providers')
                providers = page.get_by_role('table', name='configured provider plugins', exact=True)
                expect(providers.get_by_role('row')).to_have_count(2)
                expect(providers).to_contain_text('Defaults fixture plugin')
                expect(page.get_by_label('Default plugin region', exact=True)).to_have_count(0)
                button('Edit Defaults fixture plugin').click()
                region = page.get_by_label('Default plugin region', exact=True)
                expect(region).to_have_value('source-region')
                for width in (1440,820,390):
                    page.set_viewport_size({'width':width,'height':1000})
                    region.scroll_into_view_if_needed()
                    assert_page_width(page)
                    assert_action_groups(page)
                    box = region.bounding_box()
                    assert box and box['width'] > 0 and box['x'] >= 0 and box['x'] + box['width'] <= width + 1
                    page.screenshot(path=str(output / f'defaults-selected-provider-{width}.png'))
                page.set_viewport_size({'width':1440,'height':1000})
                area('New sandboxes')
                # The page can still show a different baseline when a saved
                # draft's original defaults have been restored on the host.
                starting_memory = operations.load_defaults()['memory']
                with reply('/api/defaults/draft') as seeded:
                    page.get_by_label('Workspace parent folder', exact=True).fill(str(root / 'resume fixture'))
                seed = seeded.value.json()['id']
                nav.get_by_role('button', name='Sandboxes', exact=True).click()
                operations.save_defaults({'memory':'11g'})
                open_defaults()
                area('Resources & environment')
                memory = page.get_by_label('Memory limit', exact=True)
                expect(memory).to_have_value('11g')
                operations.save_defaults({'memory':starting_memory})
                with reply('/api/defaults') as resumed:
                    resume(seed)
                assert resumed.value.json()['receipt'] == payload(store.get('drafts', seed))['receipt']
                expect(memory).to_have_value(starting_memory)
                with reply('/api/defaults/draft'):
                    memory.fill('11g')
                assert {'section':'resources','values':{'memory':'11g'}} in payload(store.get('drafts', seed))['sections']
                with reply('/api/defaults'):
                    button('New draft from current defaults').click()
                area('New sandboxes')
                original_receipt = operations.defaults_snapshot()['receipt']
                operations.save_defaults({'memory': '10g'})
                # The host changed after the form opened, before its first public draft write.
                with reply('/api/defaults/draft') as saved:
                    page.get_by_label('Workspace parent folder', exact=True).fill(workspace)
                assert saved.value.status == 200, saved.value.text()
                original = saved.value.json()['id']
                assert payload(store.get('drafts', original))['receipt'] == original_receipt
                area('Resources & environment')
                memory = page.get_by_label('Memory limit', exact=True)
                memory.fill('12g')
                area('Network and Web Search')
                mode = page.get_by_label('Network mode', exact=True)
                initial_mode = mode.input_value()
                categories = page.get_by_label('Search Website categories', exact=True)
                mode.select_option('allowlist')
                expect(categories).to_be_visible()
                mode.select_option('public-web')
                expect(categories).not_to_be_visible()
                assert_network_comparison(page)
                expect(mode).to_have_value('public-web')
                mode.select_option('unrestricted')
                expect(categories).not_to_be_visible()
                mode.select_option(initial_mode)
                button('Add provider…').click()
                button('Add OpenAI').focus()
                button('Add OpenAI').press('Enter')
                provider = page.locator('[data-control="search-provider:openai"]')
                key = provider.get_by_label('API key', exact=True)
                expect(key).to_have_attribute('type', 'password')
                provider.get_by_label('Responses endpoint').fill(endpoint)
                page.get_by_label('Search mode', exact=True).select_option('openai')
                key.fill(first_key)
                review = button('Review defaults')
                expect(review).to_be_enabled()
                for width in (1440, 820, 390):
                    page.set_viewport_size({'width': width, 'height': 850})
                    for attempt in range(2):
                        page.evaluate('window.scrollTo(0, document.documentElement.scrollHeight)')
                        with reply('/api/defaults/review'):
                            review.focus()
                            review.press('Enter')
                        expect(page.locator('.action-error')).to_contain_text('changed after this draft')
                        assert_action_error_revealed(page, page.locator('.action-error'))
                        expect(key).to_have_value(first_key)
                    page.screenshot(path=str(output / f'defaults-validation-{width}.png'))
                page.set_viewport_size({'width': 1440, 'height': 1000})
                assert not store.list('jobs')
                original_record = store.get('drafts', original)
                assert payload(original_record)['search_key_providers'] == ['openai']
                check_private()

                nav.get_by_role('button', name='Sandboxes', exact=True).click()
                button('Keep editing').click()
                expect(key).to_have_value(first_key)
                nav.get_by_role('button', name='Sandboxes', exact=True).click()
                button('Leave without passwords').click()
                open_defaults()
                resume(original)
                with reply('/api/defaults/draft') as copied:
                    button('Copy saved edits into a new draft').click()
                assert copied.value.status == 200, copied.value.text()
                rebased = copied.value.json()['id']
                assert rebased != original
                assert store.get('drafts', original) == original_record
                assert payload(store.get('drafts', rebased))['receipt'] == operations.defaults_snapshot()['receipt']
                area('Network and Web Search')
                expect(key).to_have_value('')
                expect(provider.get_by_label('Responses endpoint')).to_have_value(endpoint)
                expect(page.get_by_label('Search mode', exact=True)).to_have_value('openai')
                review.click()
                expect(page.get_by_role('alert')).to_contain_text('Reenter the Web Search keys')
                retained = store.get('drafts', rebased)

                # Discarding unsaved local edits must keep the last successfully saved draft.
                area('Resources & environment')
                page.route('**/api/defaults/draft', lambda route: route.fulfill(
                    status=503, json={'error':'Fixture private draft storage temporarily unavailable.'}))
                memory.fill('14g')
                expect(page.get_by_role('alert').filter(has_text='storage temporarily unavailable')).to_be_visible()
                expect(memory).to_have_value('14g')
                button('Discard draft').click()
                button('Discard unsaved edits').click()
                expect(page.get_by_role('dialog')).to_have_count(0)
                assert store.get('drafts', rebased) == retained
                page.unroute('**/api/defaults/draft')
                page.reload()
                open_defaults()
                resume(rebased)
                area('Resources & environment')
                expect(memory).to_have_value('12g')
                area('Network and Web Search')
                expect(key).to_have_value('')
                key.fill(final_key)
                for width, height in ((1440,1000), (820,1080), (390,844)):
                    page.set_viewport_size({'width':width, 'height':height})
                    key.scroll_into_view_if_needed()
                    key.click(trial=True)
                    assert_page_width(page)
                    assert_action_groups(page)
                    rect = key.bounding_box()
                    panel = provider.bounding_box()
                    assert rect and panel and rect['width'] > 0 and rect['height'] > 0
                    assert panel['x'] <= rect['x'] and rect['x'] + rect['width'] <= panel['x'] + panel['width'] + 1
                    if width != 820:
                        page.screenshot(path=str(output / f'defaults-{width}.png'))
                page.set_viewport_size({'width':1440, 'height':1000})
                area('Resources & environment')

                # Hold a completed review response, edit its source, then deliver the stale result.
                held = []
                page.route('**/api/defaults/review', lambda route: held.append((route, route.fetch())))
                def hold_review():
                    review.click()
                    deadline = time.monotonic() + 30
                    while not held:
                        assert time.monotonic() < deadline, 'The defaults review did not reach its held response'
                        page.wait_for_timeout(20)
                    route, response = held.pop()
                    assert response.status == 200, response.text()
                    return route, response
                route, response = hold_review()
                memory.fill('16g')
                route.fulfill(response=response)
                expect(page.get_by_role('alert')).to_contain_text('newer edits')
                expect(memory).to_have_value('16g')
                # The superseded owner must also leave the user's selected page alone.
                route, response = hold_review()
                nav.get_by_role('button', name='Jobs', exact=True).click()
                button('Leave without passwords').click()
                expect(page.get_by_role('heading', name='Jobs', exact=True)).to_be_visible()
                with reply('/api/defaults/review'):
                    route.fulfill(response=response)
                page.unroute('**/api/defaults/review')
                expect(page.get_by_role('heading', name='Jobs', exact=True)).to_be_visible()

                open_defaults()
                resume(rebased)
                area('Network and Web Search')
                expect(key).to_have_value('')
                key.fill(final_key)
                review.click()
                expect(page.get_by_role('heading', name='Review defaults', exact=True)).to_be_visible()
                expect(page.get_by_text('16g', exact=True)).to_be_visible()
                expect(page.get_by_text(workspace, exact=True)).to_be_visible()
                expect(page.get_by_text(endpoint, exact=True).first).to_be_visible()
                expect(page.get_by_text('Only OpenAI', exact=True)).to_be_visible()
                assert final_key not in page.locator('body').inner_text()
                page.screenshot(path=str(output / 'defaults-review.png'), full_page=True)
                lost = []
                def lose_reply(route):
                    response = route.fetch()
                    assert response.status == 200, response.text()
                    lost.append(response.json())
                    route.fulfill(status=503, json={'error':'Fixture lost defaults Apply reply.'})
                page.route('**/api/defaults/apply', lose_reply)
                button('Save defaults').click()
                expect(page.get_by_role('alert')).to_contain_text('Fixture lost defaults Apply reply')
                assert len(lost) == 1
                check_private()
                page.unroute('**/api/defaults/apply')
                page.reload()
                open_defaults()
                with reply('/api/defaults/apply') as retried:
                    button('Check original save').click()
                result = retried.value.json()
                assert result['id'] == lost[0]['id'] and result['invocation'] == lost[0]['invocation']
                assert set(retried.value.request.post_data_json) == {'invocation','review'}
                expect(page.locator(f'[data-job-id="{result["id"]}"]')).to_contain_text('Completed', timeout=60000)
                assert len(store.list('jobs')) == 1 and store.get('jobs', result['id'])['kind'] == 'defaults'
                settings = operations.load_defaults()
                search = settings['options']['web_access']
                assert settings['memory'] == '16g' and settings['workspace_parent'] == workspace
                assert settings['model_providers']['defaults-fixture'] == {'region':'source-region'}
                assert search['mode'] == 'openai' and search['providers']['openai']['endpoint'] == endpoint
                assert operations.default_search_keys(search) == {'brave':previous_key, 'openai':final_key}
                assert store.get('drafts', original) == original_record
                nav.get_by_role('button', name='Sandboxes', exact=True).click()
                button('New sandbox').click()
                button('Expert').click()
                expand_creation_sections(page)
                expect(page.get_by_label('Memory limit', exact=True)).to_have_value('16g')
                check_private()
                assert not errors and not external, (errors, external)
                # Only the two intentional review refusals and the two injected
                # transport errors may appear in Chromium's resource diagnostics.
                expected = {'/api/defaults/review':'409', '/api/defaults/draft':'503', '/api/defaults/apply':'503'}
                for message, path in console:
                    assert path in expected and message.startswith('Failed to load resource:') and expected[path] in message, (message, path)
                assert not page.locator('vite-error-overlay').count()
                report.write_text(json.dumps({'status':'passed','job':result['id'], 'viewports':[1440,820,390],
                    'original_draft':original,'rebased_draft':rebased,'confirmed_native_defaults':True,
                    'new_sandbox_memory':'16g','browser_external_requests':external,'page_errors':errors,
                    'expected_http_diagnostics':console},indent=2)+'\n')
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

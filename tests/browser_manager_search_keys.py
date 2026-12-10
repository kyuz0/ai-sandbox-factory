"""Built Web Search key controls through native settings jobs and a real sandbox.

Only uniquely named disposable resources and synthetic credentials are used.
No search provider or inference request is made.
"""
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
from urllib.parse import urlsplit
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright
from manager_geometry import assert_action_groups, assert_page_width
from ai_sandbox_factory import browser_features, manager, manager_application, operation_locks, operations, sandbox, web_access


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-web-search-keys-') as temporary, ExitStack() as cleanup:
        root = Path(temporary).resolve()
        cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'library')))
        state, workspace = root / 'state', root / 'workspace'
        workspace.mkdir()
        sentinel = workspace / 'user.txt'
        sentinel.write_text('Keep this project and its saved conversation.')
        name = 'manager-search-' + uuid.uuid4().hex[:8]
        service = operations.Service(state)
        cleanup.callback(service.close)
        def idle():
            deadline = time.monotonic() + 30
            while operation_locks.in_use(name):
                assert time.monotonic() < deadline, 'The owned job retained lifecycle protection after completion'
                time.sleep(.02)
        def remove():
            if (state / name / 'config.json').exists():
                idle()
                service.run(['delete', name], lambda line: None)
                for command in (['podman', 'ps', '-a', '--filter', 'name=' + name, '--format', '{{.Names}}'],
                                ['podman', 'volume', 'ls', '--filter', 'name=' + name, '--format', '{{.Name}}']):
                    result = subprocess.run(command, capture_output=True, text=True)
                    assert result.returncode == 0 and not result.stdout.strip(), result.stderr or result.stdout
        cleanup.callback(remove)
        created = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state), 'create', name,
            '--workspace', str(workspace), '--profile', 'base', '--engine', 'podman', '--network', 'allowlist',
            '--editor', 'cli', '--no-browser', '--memory', '4g', '--start', '--json'], cwd=ROOT, capture_output=True, text=True)
        assert created.returncode == 0, created.stderr or created.stdout
        chat = state / name / 'fixture-chat.jsonl'
        chat.write_text('Keep this saved conversation.')
        app = manager_application.Application(state)
        try:
            metadata = app.settings(name)
            destination_b = 'https://search-b.example.test/v1/responses'
            search_revision = browser_features.revision(web_access.settings(service.config(name).get('options', {}).get('web_access')))
            saved_b = app.save_draft(name, {'id':uuid.uuid4().hex, 'revision':0, 'instance':metadata['instance'],
                'sections':[{'section':'web-search', 'values':{'enabled':True, 'settings_revision':search_revision}},
                            {'section':'search-provider:openai', 'values':{'included':True, 'endpoint':destination_b,
                             'settings_revision':search_revision}}]})
        finally:
            app.close()
        url = manager.start(state)
        cleanup.callback(manager.stop, state)
        first, newer, rotated = 'synthetic-search-first', 'synthetic-search-newer', 'synthetic-search-rotated'
        jobs, errors, external = [], [], []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={'width':1536, 'height':1024})
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
            page.on('request', lambda request: external.append(request.url) if urlsplit(request.url).scheme in ('http','https') and urlsplit(request.url).netloc != urlsplit(url).netloc else None)
            try:
                page.goto(url)
                expect(page).to_have_title('AI Sandbox Factory')
                navigation = page.get_by_role('navigation', name='Main navigation')
                def settings():
                    navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                    page.get_by_role('row').filter(has=page.get_by_text(name, exact=True)).get_by_role('button', name='Settings', exact=True).click()
                    expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
                def key_input():
                    return page.locator('[data-control="search-provider:brave"]').get_by_label('API key', exact=True)
                def result(job):
                    jobs.append(job['id'])
                    card = page.locator(f'[data-job-id="{job["id"]}"]')
                    expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain)$'), timeout=600000)
                    application = manager_application.Application(state)
                    try:
                        saved = application.job(job['id'])
                        assert saved['status'] == 'succeeded', saved
                    finally:
                        application.close()
                    idle()
                    return saved
                def apply():
                    with page.expect_response(lambda response: response.url.endswith('/apply')) as response:
                        page.get_by_role('button', name='Apply all changes', exact=True).click()
                    assert response.value.status == 200, response.value.text()
                    return result(response.value.json())
                # Resuming a different public draft cannot carry a key from
                # this form to that draft's credential destination.
                settings()
                page.get_by_role('switch', name='Enable Web Search', exact=True).check()
                page.get_by_role('button', name='Add provider…', exact=True).click()
                page.get_by_role('button', name='Add OpenAI', exact=True).click()
                openai = page.locator('[data-control="search-provider:openai"]')
                destination_a = 'https://search-a.example.test/v1/responses'
                openai.get_by_label('Responses endpoint', exact=True).fill(destination_a)
                openai.get_by_label('API key', exact=True).fill('synthetic-cross-a')
                page.get_by_role('switch', name='Enable Web Search', exact=True).uncheck()
                expect(openai).to_have_count(0)
                expect(page.get_by_role('button', name='Add provider…', exact=True)).to_have_count(0)
                page.get_by_role('switch', name='Enable Web Search', exact=True).check()
                expect(openai.get_by_label('Responses endpoint', exact=True)).to_have_value(destination_a)
                expect(openai.get_by_label('API key', exact=True)).to_have_value('synthetic-cross-a')
                page.locator('.saved-drafts > summary').click()
                resume = page.locator(f'[data-draft-id="{saved_b["id"]}"]').get_by_role('button', name='Resume draft', exact=True)
                resume.click()
                expect(page.get_by_role('dialog')).to_contain_text('Web Search API keys will be cleared')
                page.get_by_role('button', name='Keep editing', exact=True).click()
                expect(openai.get_by_label('Responses endpoint', exact=True)).to_have_value(destination_a)
                expect(openai.get_by_label('API key', exact=True)).to_have_value('synthetic-cross-a')
                resume.click()
                page.get_by_role('button', name='Leave without passwords', exact=True).click()
                expect(openai.get_by_label('Responses endpoint', exact=True)).to_have_value(destination_b)
                expect(openai.get_by_label('API key', exact=True)).to_have_value('')
                openai.get_by_label('API key', exact=True).fill('synthetic-cross-b')
                with page.expect_response(lambda response:response.url.endswith('/preview')) as crossed:
                    page.get_by_role('button', name='Review all changes', exact=True).click()
                assert crossed.value.status == 200, crossed.value.text()
                assert crossed.value.request.post_data_json['search_private'] == {'openai':'synthetic-cross-b'}
                expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                expect(page.get_by_text('Credential destination', exact=True)).to_be_visible()
                expect(page.get_by_text(destination_b, exact=True)).to_be_visible()
                navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                page.get_by_role('button', name='Leave without passwords', exact=True).click()
                settings()
                page.get_by_role('switch', name='Enable Web Search', exact=True).check()
                page.get_by_role('button', name='Add provider…', exact=True).click()
                page.get_by_role('button', name='Add Brave Search', exact=True).click()
                expect(key_input()).to_have_attribute('type', 'password')
                key_input().fill(first)
                expect(page.get_by_role('status').filter(has_text='API keys remain only in this tab')).to_be_visible()
                navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                expect(page.get_by_role('dialog')).to_contain_text('Web Search API keys will be cleared')
                page.get_by_role('button', name='Keep editing', exact=True).click()
                expect(key_input()).to_have_value(first)
                areas = page.get_by_role('navigation', name='Settings areas')
                areas.get_by_role('button', name='Editor', exact=True).click()
                page.get_by_label('Client', exact=True).select_option('browser')
                page.get_by_text('Browser connection', exact=True).click()
                page.get_by_label('Editor password', exact=True).select_option('set')
                page.get_by_label('New editor password', exact=True).fill('synthetic-unused-editor-password')
                page.get_by_label('Editor password', exact=True).select_option('keep')
                page.get_by_label('Client', exact=True).select_option('pi')
                areas.get_by_role('button', name='Resources & environment', exact=False).click()
                page.get_by_label('Memory limit', exact=True).fill('6g')
                areas.get_by_role('button', name='Network and Web Search', exact=False).click()
                expect(key_input()).to_have_value(first)
                pending = []
                page.route('**/api/sandboxes/*/preview', lambda route: pending.append(route))
                page.get_by_role('button', name='Review all changes', exact=True).click()
                deadline = time.monotonic() + 30
                while not pending:
                    assert time.monotonic() < deadline, 'Preview did not reach its held request'
                    page.wait_for_timeout(20)
                key_input().fill(newer)
                route = pending.pop()
                route.fulfill(response=route.fetch())
                expect(page.get_by_role('alert')).to_contain_text('Your newer edits were kept')
                expect(key_input()).to_have_value(newer)
                page.unroute('**/api/sandboxes/*/preview')
                page.get_by_role('button', name='Review all changes', exact=True).click()
                expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                assert newer not in page.locator('body').inner_text()
                page.screenshot(path=str(output / 'search-review.png'), full_page=True)
                lost = []
                def lost_reply(route):
                    response = route.fetch()
                    assert response.status == 200, response.text()
                    lost.append(response.json())
                    route.fulfill(status=503, json={'error':'Synthetic lost search-key Apply reply.'})
                page.route('**/api/sandboxes/*/apply', lost_reply)
                page.get_by_role('button', name='Apply all changes', exact=True).click()
                expect(page.get_by_role('dialog')).to_contain_text('Clear unused editor password?')
                page.get_by_role('button', name='Keep editing', exact=True).click()
                expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                page.get_by_role('button', name='Apply all changes', exact=True).click()
                page.get_by_role('button', name='Clear unused password and apply', exact=True).click()
                expect(page.get_by_role('alert')).to_contain_text('Synthetic lost search-key Apply reply')
                assert len(lost) == 1
                page.unroute('**/api/sandboxes/*/apply')
                saved = apply()
                assert saved['id'] == lost[0]['id']
                config = service.config(name)
                assert config['memory'] == '6g'
                assert web_access.matching_keys(service.search_keys(name), config['options']['web_access']) == {'brave':newer}
                container = sandbox.names(config)[0]
                def identity():
                    response = subprocess.run(['podman','inspect','--format','{{.Id}}',container],capture_output=True,text=True,check=True)
                    return response.stdout.strip()
                original_container = identity()
                settings()
                key_input().fill(rotated)
                provider = page.locator('[data-control="search-provider:brave"]')
                included = provider.get_by_role('switch', name='Include this provider', exact=True)
                included.uncheck()
                expect(included).not_to_be_checked()
                expect(key_input()).to_have_count(0)
                expect(provider.get_by_role('switch', name='Remove saved API key', exact=True)).to_have_count(0)
                included.check()
                expect(key_input()).to_have_value(rotated)
                page.set_viewport_size({'width':390,'height':844})
                key_input().scroll_into_view_if_needed()
                assert_page_width(page)
                assert_action_groups(page)
                page.screenshot(path=str(output / 'search-key-narrow.png'), full_page=True)
                page.get_by_role('button', name='Review all changes', exact=True).click()
                expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                rotation = apply()
                assert [(row['id'],row['status']) for row in rotation['steps']] == [('save-keys','completed')], rotation
                assert identity() == original_container
                assert web_access.matching_keys(service.search_keys(name), service.config(name)['options']['web_access']) == {'brave':rotated}
                settings()
                provider = page.locator('[data-control="search-provider:brave"]')
                provider.get_by_role('switch', name='Remove saved API key', exact=True).check()
                page.get_by_role('button', name='Review all changes', exact=True).click()
                expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                apply()
                assert identity() == original_container
                assert not web_access.matching_keys(service.search_keys(name), service.config(name)['options']['web_access'])
                for file in state.rglob('*'):
                    if file.is_file():
                        raw = file.read_bytes()
                        assert not any(value.encode() in raw for value in (first,newer,rotated,'synthetic-cross-a','synthetic-cross-b','synthetic-unused-editor-password')), f'Private input persisted at {file}'
                assert sentinel.read_text() == 'Keep this project and its saved conversation.'
                assert chat.read_text() == 'Keep this saved conversation.'
                injected = 'Failed to load resource: the server responded with a status of 503 (Service Unavailable)'
                assert errors.count(injected) == 1, errors
                errors.remove(injected)
                assert not errors, errors
                assert not external, external
                report.write_text(json.dumps({'status':'passed', 'jobs':jobs, 'console_errors':errors,
                    'browser_external_requests':external, 'external_inference_requests':0,
                    'expected_injected_http_errors':[503],
                    'flows':['combined memory and provider/key Apply','private navigation and area retention',
                             'distinct-endpoint draft Resume confirmation','new credential destination in review',
                             'unused editor password discard preserves reviewed search key',
                             'newer key during held preview','lost reply exact invocation retry',
                             'key-only rotation and removal preserve container','private draft/review/job exclusion',
                             'desktop and narrow layout','project and conversation preservation']},indent=2)+'\n')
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

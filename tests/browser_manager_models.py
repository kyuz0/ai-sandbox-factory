"""Built web model selection through real Factory/Pi owners, with metadata only."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import uuid

# A wheel installed into a private target must own both imports and CLI children.
PRIVATE = os.environ.get('FACTORY_TEST_PRIVATE_INSTALL')
ROOT = Path(PRIVATE).resolve(strict=True) if PRIVATE else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import expect, sync_playwright
from manager_geometry import expand_creation_sections
from ai_sandbox_factory import manager, manager_application, operations, sandbox


def check(output, unrestricted=False):
    if PRIVATE:
        runner = ROOT / 'ai_sandbox_factory/providers/provider-runner.mjs'
        assert Path(sandbox.__file__).resolve().parent == runner.parent.parent
        assert runner.stat().st_mode & 0o777 == 0o600, 'Install the test wheel with umask 077'
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'models-result.json'
    report.unlink(missing_ok=True)
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            requests.append(('GET', self.path))
            if self.path == '/v1/models':
                value = {'data': [{'id': 'factory-fixture-one', 'context_length': 32768},
                                  {'id': 'factory-fixture-two', 'context_length': 32768}]}
            elif self.path == '/props':
                value = {'modalities': {'vision': False}}
            else:
                self.send_error(404)
                return
            payload = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        def do_POST(self):
            requests.append(('POST', self.path))
            self.send_error(405, 'Inference is disabled in this metadata-only fixture')
    with tempfile.TemporaryDirectory(prefix='factory-browser-models-') as temporary, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(temporary)
        state_root, workspace = root / 'state', root / 'project'
        def check_network(config):
            assert config['network'] == ('unrestricted' if unrestricted else 'allowlist')
            if unrestricted:
                assert not (state_root / name / 'allowlist.txt').read_text().strip()
                workspace_info = sandbox.inspect(config, sandbox.names(config)[0])
                assert workspace_info['HostConfig']['NetworkMode'] == 'bridge'
                assert all(m['Destination'] != '/run/egress' for m in workspace_info['Mounts'])

        workspace.mkdir()
        sentinel = workspace / 'user.txt'
        sentinel.write_text('Keep this project.')
        name = 'manager-models-' + uuid.uuid4().hex[:8]
        manager_started = False
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        def milestone(text):
            print(text, flush=True)
            with (output / 'progress.log').open('a') as log:
                log.write(text + '\n')
        def command(*args):
            reply = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root), *args],
                                   cwd=ROOT, capture_output=True, text=True)
            if reply.returncode:
                raise AssertionError(f'Fixture {args[0]} exited {reply.returncode}: {reply.stderr or reply.stdout}')
            return reply
        try:
            url = manager.start(state_root)
            manager_started = True
            errors = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(url)
                    expect(page).to_have_title('AI Sandbox Factory')
                    milestone('Creating a disposable local-model sandbox through the browser')
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_label('Sandbox name', exact=True).fill(name)
                    page.get_by_label('Coding agent', exact=True).select_option('pi')
                    page.get_by_label('Workspace folder', exact=True).fill(str(workspace))
                    expand_creation_sections(page)
                    for label, value in (('Memory limit', '4g'), ('Local model ports', str(server.server_port))):
                        page.get_by_label(label, exact=True).fill(value)
                    for label, value in (('Container profile', 'base'), ('Container engine', 'podman'),
                                         ('Image setup', 'prebuilt'), ('Network mode', 'allowlist'), ('Editor', 'browser')):
                        page.get_by_role('combobox', name=label, exact=True).select_option(value)
                    page.get_by_label('Browser tools', exact=True).uncheck()
                    network = page.get_by_label('Network mode', exact=True)
                    network.select_option('unrestricted')
                    expect(page.get_by_role('button', name='Use Restricted networking')).to_have_count(0)
                    if not unrestricted:
                        network.select_option('allowlist')
                    expect(network).to_have_value('unrestricted' if unrestricted else 'allowlist')
                    expect(page.get_by_label('Local model ports', exact=True)).to_have_value(str(server.server_port))
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    expect(page.get_by_role('heading', name='Review new sandbox', exact=True)).to_be_visible()
                    if not unrestricted:
                        expect(page.get_by_text(f'local-model.internal:{server.server_port}', exact=False)).to_be_visible()
                    with page.expect_response(lambda response: response.url.endswith('/api/creation/apply')) as creation_reply:
                        page.get_by_role('button', name='Create and start sandbox', exact=True).click()
                    assert creation_reply.value.status == 200, creation_reply.value.text()
                    creation_job = creation_reply.value.json()
                    creation_card = page.locator(f'[data-job-id="{creation_job["id"]}"]')
                    expect(creation_card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|cancelled|uncertain)$'), timeout=600000)
                    app = manager_application.Application(state_root)
                    try:
                        receipt = app.job(creation_job['id'])
                        assert receipt['status'] == 'succeeded', receipt.get('error', receipt)
                    finally:
                        app.close()
                    config = json.loads((state_root / name / 'config.json').read_text())
                    check_network(config)
                    service = operations.Service(state_root)
                    try:
                        catalogue = service.local_models(name)
                        assert {model['id'] for model in catalogue['models']} >= {'factory-fixture-one', 'factory-fixture-two'}, catalogue
                    finally:
                        service.close()
                    milestone('Browser-created local-model sandbox is ready')
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    created = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                    with page.expect_popup() as popup:
                        created.get_by_role('button', name='Open', exact=True).click()
                    editor = popup.value
                    expect(editor.frame_locator('#editor').locator('.monaco-workbench')).to_be_visible(timeout=120000)
                    editor.close()
                    milestone('Opened the browser editor with the local provider enabled')
                    def open_models():
                        page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                        row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                        row.get_by_label('More actions for ' + name).click()
                        page.get_by_role('menuitem', name='Models', exact=True).click()
                        expect(page.get_by_role('heading', name='Models', exact=True)).to_be_visible()
                    pending, seen = {}, set()
                    pattern = '**/models/catalogue'
                    def gate_catalogue(route):
                        source = route.request.post_data_json['source']
                        if source in ('local', 'approval') and source not in seen:
                            seen.add(source)
                            pending[source] = route
                            page.evaluate('(source) => { window.fixtureHeldCatalogues ??= {}; window.fixtureHeldCatalogues[source] = true; }', source)
                        else:
                            route.continue_()
                    page.route(pattern, gate_catalogue)
                    try:
                        open_models()
                        page.wait_for_function('() => window.fixtureHeldCatalogues?.local === true')
                        page.get_by_label('Model source', exact=True).select_option('approval')
                        pending.pop('local').fulfill(json={'models': [{'provider': 'old', 'id': 'old', 'name': 'Delayed local result must not appear'}]})
                        # The current request starts only after the old response's
                        # consumer finishes. Gate that new response independently
                        # so fresh data cannot hide a stale-render bug.
                        page.wait_for_function('() => window.fixtureHeldCatalogues?.approval === true')
                        expect(page.get_by_text('Delayed local result must not appear', exact=True)).to_have_count(0)
                        expect(page.get_by_role('button', name='Reload saved list', exact=True)).to_be_disabled()
                        with page.expect_response(lambda response: response.url.endswith('/models/catalogue') and response.request.post_data_json['source'] == 'approval'):
                            pending.pop('approval').continue_()
                        expect(page.get_by_role('button', name='Reload saved list', exact=True)).to_be_enabled()
                    finally:
                        for route in pending.values():
                            route.continue_()
                        page.unroute(pattern, gate_catalogue)
                    page.get_by_label('Model source', exact=True).select_option('local')
                    first = page.get_by_role('radio', name=re.compile('factory-fixture-one'))
                    expect(first).to_be_visible(timeout=30000)
                    first.check()
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    open_models()
                    page.get_by_text('Saved model drafts', exact=True).click()
                    page.get_by_role('button', name=re.compile('^Resume draft')).first.click()
                    expect(page.get_by_role('radio', name=re.compile('factory-fixture-one'))).to_be_checked()
                    def complete(action='Review model choice'):
                        page.get_by_role('button', name=action, exact=True).click()
                        expect(page.get_by_role('button', name='Apply model operation', exact=True)).to_be_enabled()
                        with page.expect_response(lambda response: response.url.endswith('/models/apply')) as response:
                            page.get_by_role('button', name='Apply model operation', exact=True).click()
                        assert response.value.status == 200, response.value.text()
                        job = response.value.json()
                        card = page.locator(f'[data-job-id="{job["id"]}"]')
                        expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain)$'), timeout=120000)
                        app = manager_application.Application(state_root)
                        try:
                            receipt = app.job(job['id'])
                            assert receipt['status'] == 'succeeded', receipt.get('error')
                        finally:
                            app.close()
                        return job
                    jobs = [complete()]
                    check_network(config)
                    service = operations.Service(state_root)
                    try:
                        assert service.current_model(name)['model'] == 'factory-fixture-one'
                    finally:
                        service.close()
                    milestone('Browser default-model selection completed')
                    open_models()
                    page.get_by_role('radio', name=re.compile('factory-fixture-two')).check()
                    jobs.append(complete())
                    check_network(config)
                    service = operations.Service(state_root)
                    try:
                        assert service.current_model(name)['model'] == 'factory-fixture-two'
                    finally:
                        service.close()
                    open_models()
                    previous_fetches = requests.count(('GET', '/v1/models'))
                    jobs.append(complete('Refresh from server…'))
                    assert requests.count(('GET', '/v1/models')) > previous_fetches, 'Catalogue refresh did not fetch current model metadata'
                    open_models()
                    page.get_by_label('Model source', exact=True).select_option('approval')
                    page.get_by_role('radio', name=re.compile('Use current chat model')).check()
                    jobs.append(complete())
                    assert json.loads((state_root / name / 'config.json').read_text())['options']['approval_model'] == 'current'
                    open_models()
                    page.set_viewport_size({'width': 390, 'height': 844})
                    expect(page.get_by_role('radio', name=re.compile('factory-fixture-one'))).to_be_visible(timeout=30000)
                    assert page.evaluate('() => document.documentElement.scrollWidth <= innerWidth'), 'Model choices overflow a narrow screen'
                    expect(page.get_by_role('heading', name='Chat models', exact=True)).to_be_visible()
                    # The fixed actions may cover content while scrolling. Every
                    # model must still be positionable above them, including the
                    # final row; positive geometry verifies actual reachability.
                    choices = page.locator('label.model-choice')
                    for index in range(choices.count()):
                        choice = choices.nth(index)
                        choice.evaluate('(element) => element.scrollIntoView({block:"start", behavior:"instant"})')
                        rectangle = choice.bounding_box()
                        footer = page.locator('footer.draft-footer').bounding_box()
                        assert rectangle and footer and rectangle['width'] > 0 and rectangle['height'] > 0
                        assert rectangle['y'] >= 0 and rectangle['y'] + rectangle['height'] <= footer['y'], 'A model remains hidden beneath the fixed actions'
                    page.screenshot(path=str(output / 'models-narrow.png'), full_page=True)
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    command('down', name)
                    with page.expect_response(lambda response: response.url.endswith('/models/catalogue') and response.request.post_data_json['source'] == 'approval'):
                        page.get_by_label('Model source', exact=True).select_option('approval')
                    page.get_by_label('Model source', exact=True).select_option('local')
                    expect(page.get_by_role('alert')).to_contain_text('Start the sandbox', timeout=30000)
                    stopped = sandbox.inspect(config, sandbox.names(config)[0])
                    assert stopped and not stopped['State']['Running'], 'Model catalogue silently started the stopped sandbox'
                    assert not errors, errors
                    assert not any(method == 'POST' for method, _ in requests), requests
                    report.write_text(json.dumps({'status': 'passed', 'network': config['network'],
                        'flows': ['New with reviewed host-local ports and selected network mode',
                        'real local metadata discovery', 'Open loads the editor workbench', 'forced old/new catalogue consumers', 'saved model draft across navigation',
                        'two default-model selections through actual Pi', 'explicit catalogue refresh', 'reviewer uses current chat model',
                        'narrow models layout', 'offline diagnostic preserves stopped container'],
                        'jobs': [job['id'] for job in jobs], 'inference_calls': 0, 'console_errors': errors}, indent=2) + '\n')
                except Exception:
                    (output / 'failure.txt').write_text(page.locator('body').inner_text()[:16000] + '\nConsole: ' + json.dumps(errors))
                    page.screenshot(path=str(output / 'failure.png'), full_page=True)
                    raise
                finally:
                    browser.close()
        finally:
            if manager_started:
                manager.stop(state_root)
            if (state_root / name).is_dir():
                command('delete', name)
            server.shutdown()
            thread.join()
            assert sentinel.read_text() == 'Keep this project.'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--unrestricted', action='store_true')
    args = parser.parse_args()
    check(args.output.resolve(), args.unrestricted)

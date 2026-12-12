"""Native web key assignment through a real companion and installed Pi client."""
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
sys.path.insert(0, str(ROOT))
from manager_geometry import expand_creation_sections, stub_application_update
from ai_sandbox_factory import inference, manager, manager_application, operation_locks, operations, registry, sandbox
from ai_sandbox_factory.sandbox_options import write_json
from local_model_keys import model_server


def check_editor_selection_before_review(page, name):
    from playwright.sync_api import expect
    editor = page.get_by_role('combobox', name='Editor', exact=True)
    review = page.get_by_role('button', name='Review sandbox', exact=True)
    expect(editor).to_have_value('browser')
    expect(page.get_by_text('Draft saved on this computer', exact=True)).to_be_visible()
    held_save, held_choices = [], []
    page.route('**/api/creation/draft', lambda route: held_save.append(route), times=1)
    page.route('**/api/creation/choices', lambda route: held_choices.append(route), times=1)
    page.get_by_role('button', name='Back', exact=True).click()
    with page.expect_request(lambda r: r.url.endswith('/api/creation/draft') and r.post_data_json['values']['name'] == name):
        page.get_by_role('textbox', name='Sandbox name', exact=True).fill(name)
    page.get_by_role('button', name='Continue to settings', exact=True).click()
    editor.select_option('pi')
    expect(review).to_be_disabled()
    assert len(held_save) == 1
    with page.expect_request(lambda r: r.url.endswith('/api/creation/choices') and r.post_data_json['values']['editor'] == 'pi'):
        held_save[0].continue_()
    expect(page.get_by_text('Loading choices for this coding agent and profile…', exact=True)).to_be_visible()
    expect(review).to_be_disabled()
    assert len(held_choices) == 1
    held_choices[0].continue_()
    with page.expect_response(lambda r: r.url.endswith('/api/creation/review')) as reviewed:
        review.click()
    assert reviewed.value.ok, reviewed.value.text()
    assert [('Editor', 'Pi CLI')] == [
        (row['label'], row['value']) for group in reviewed.value.json()['groups']
        for row in group['rows'] if row['label'] == 'Editor'
    ]
    expect(page.get_by_text('Pi CLI', exact=True)).to_be_visible()
    page.get_by_role('button', name='Back to editing', exact=True).click()
    with page.expect_response(lambda r: r.url.endswith('/api/creation/choices') and r.request.post_data_json['values']['editor'] == 'browser') as restored:
        editor.select_option('browser')
    assert restored.value.ok, restored.value.text()
    expect(editor).to_have_value('browser')


def check(output):
    from playwright.sync_api import expect, sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    def log(message):
        with (output / 'progress.log').open('a') as stream:
            stream.write(message + '\n')
    with tempfile.TemporaryDirectory(prefix='factory-web-key-runtime-') as temporary, ExitStack() as cleanup:
        root = Path(temporary).resolve()
        cleanup.enter_context(patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(root / 'library')}))
        plugin = root / 'provider'
        plugin.mkdir()
        (plugin / 'adapter.mjs').write_text("import {writeFile} from 'node:fs/promises';\nexport async function run({settings}) { await writeFile('/home/node/plugin-settings-observed.json', JSON.stringify(settings)); return {state:'ready', message:'Synthetic plugin configured'}; }\n")
        write_json(plugin / 'provider.json', {'name': 'fixture-plugin', 'entry': 'adapter.mjs', 'description': 'Fixture plugin',
            'settings': {'region': {'type': 'text', 'label': 'Plugin region', 'default': 'default-region'}},
            'network': ['fixture-plugin.test:443']})
        registry.add('provider', 'fixture-plugin', str(plugin))
        state, workspace = root / 'state', root / 'workspace'
        workspace.mkdir()
        (workspace / 'demo-start').mkdir()
        reference = root / 'reference'
        reference.mkdir(mode=0o775)
        reference.chmod(0o775)
        (reference / 'keep.txt').write_text('Keep these reference files.')
        sentinel = workspace / 'user.txt'
        sentinel.write_text('Keep this project.')
        name = 'manager-key-runtime-' + uuid.uuid4().hex[:8]
        key = 'synthetic-managed-local-key'
        model_id = 'fixture-managed-key'
        server = cleanup.enter_context(model_server(model_id, key))
        service = operations.Service(state)
        cleanup.callback(service.close)
        def idle():
            deadline = time.monotonic() + 30
            while operation_locks.in_use(name):
                if time.monotonic() >= deadline:
                    raise AssertionError('The owned test sandbox retained lifecycle ownership after its terminal job')
                time.sleep(.02)
        def remove():
            if (state / name / 'config.json').exists():
                idle()
                service.run(['delete', name], log)
                for command in (['podman', 'ps', '-a', '--filter', 'name=' + name, '--format', '{{.Names}}'],
                                ['podman', 'volume', 'ls', '--filter', 'name=' + name, '--format', '{{.Name}}']):
                    remaining = subprocess.run(command, capture_output=True, text=True)
                    assert remaining.returncode == 0, remaining.stderr
                    assert not remaining.stdout.strip(), 'Owned key-test resources remain: ' + remaining.stdout
        cleanup.callback(remove)
        url = manager.start(state)
        cleanup.callback(manager.stop, state)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={'width': 1536, 'height': 1024})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            try:
                stub_application_update(page)
                page.goto(url)
                page.get_by_role('button', name='New sandbox', exact=True).click()
                page.get_by_label('Sandbox name', exact=True).fill(name + '-draft')
                page.get_by_role('combobox', name='Coding agent', exact=True).select_option('pi')
                page.get_by_role('button', name='Browse for Workspace folder', exact=True).click()
                page.get_by_label('Folder path', exact=True).fill(str(workspace))
                with page.expect_response(lambda response: response.url.endswith('/api/folders/list') and response.request.post_data_json.get('path') == str(workspace)) as listed:
                    page.get_by_role('button', name='Go', exact=True).click()
                assert listed.value.status == 200, listed.value.text()
                expect(page.get_by_role('button', name='demo-start', exact=True)).to_be_visible()
                page.get_by_role('button', name='Use this folder', exact=True).click()
                expect(page.get_by_label('Workspace folder', exact=True)).to_have_value(str(workspace))
                expand_creation_sections(page)
                page.get_by_label('Memory limit', exact=True).fill('4g')
                page.get_by_label('Host-local model ports', exact=True).fill('')
                page.get_by_role('button', name='Add host folder', exact=True).click()
                grant = page.locator('.folder-grant').first
                grant.get_by_label('Folder on your computer', exact=True).fill(str(reference))
                grant.get_by_label('Name under /mnt', exact=True).fill('reference')
                expect(grant.get_by_role('switch', name='Read-only', exact=True)).to_be_checked()
                for label, value in (('Container profile', 'base'), ('Container engine', 'podman'),
                                     ('Image setup', 'prebuilt'), ('Network mode', 'allowlist'), ('Editor', 'browser')):
                    control = page.get_by_role('combobox', name=label, exact=True)
                    if control.input_value() != value:
                        if label in ('Coding agent', 'Container profile', 'Editor'):
                            with page.expect_response(lambda response: response.url.endswith('/api/creation/choices')) as choices:
                                control.select_option(value)
                            assert choices.value.status == 200, choices.value.text()
                        else:
                            control.select_option(value)
                    expect(control).to_have_value(value)
                page.get_by_label('Browser tools', exact=True).uncheck()
                check_editor_selection_before_review(page, name)
                page.get_by_role('button', name='Review sandbox', exact=True).click()
                expect(page.get_by_role('heading', name='Review new sandbox', exact=True)).to_be_visible()
                def submit(button, suffix):
                    with page.expect_response(lambda response: response.url.endswith(suffix)) as response:
                        page.get_by_role('button', name=button, exact=True).click()
                    assert response.value.status == 200, response.value.text()
                    job = response.value.json()
                    log('Accepted ' + job['title'])
                    card = page.locator(f'[data-job-id="{job["id"]}"]')
                    expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|cancelled|uncertain)$'), timeout=600000)
                    application = manager_application.Application(state)
                    try:
                        result = application.job(job['id'])
                        assert result['status'] == 'succeeded', result.get('error', result)
                    finally:
                        application.close()
                    idle()
                    return result
                submit('Create and start sandbox', '/api/creation/apply')
                initial_config = service.config(name)
                def container_command(*command):
                    return subprocess.run([initial_config['engine'], 'exec', sandbox.names(initial_config)[0], *command], capture_output=True, text=True)
                read = container_command('cat', '/mnt/reference/keep.txt')
                assert read.returncode == 0 and read.stdout == 'Keep these reference files.', read.stderr
                denied = container_command('sh', '-c', 'printf blocked > /mnt/reference/blocked.txt')
                assert denied.returncode != 0 and 'Read-only file system' in denied.stderr, denied.stderr
                assert not (reference / 'blocked.txt').exists()
                home = container_command('sh', '-c', 'printf keep-home > /home/node/keep-home.txt')
                assert home.returncode == 0, home.stderr
                original_rules = set(sandbox.parse_rules((state / name / 'allowlist.txt').read_text()))
                def open_model_settings():
                    page.get_by_role('button', name='Sandboxes', exact=True).click()
                    row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                    row.get_by_role('button', name='Settings', exact=True).click()
                    page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Model Providers', exact=False).click()
                    expect(page.get_by_label('Host-local model ports', exact=True)).to_be_visible()
                    expect(page.get_by_role('switch', name='Enable voice input in FrostPi', exact=True)).not_to_be_visible()
                open_model_settings()
                page.get_by_text('Voice input', exact=True).click()
                page.get_by_label('Host-local model ports', exact=True).fill(str(server.server_port))
                expect(page.get_by_role('switch', name='Enable voice input in FrostPi', exact=True)).to_be_visible()
                page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Resources & environment', exact=False).click()
                page.get_by_label('Memory limit', exact=True).fill('5g')
                page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Network and Web Search', exact=False).click()
                destinations = page.get_by_label('Additional allowed destinations', exact=True)
                destinations.fill(destinations.input_value() + '\nfixture-preserved.example:443')
                page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Folders', exact=False).click()
                page.get_by_role('button', name='Browse for Starting directory', exact=True).click()
                page.get_by_role('button', name='demo-start', exact=True).click()
                expect(page.get_by_text('Selected folder:', exact=False)).to_contain_text('demo-start')
                page.get_by_role('button', name='Use this folder', exact=True).click()
                expect(page.get_by_role('textbox', name='Starting directory', exact=True)).to_have_value('demo-start')
                page.locator('.folder-grant').first.get_by_role('switch', name='Read-only', exact=True).uncheck()
                page.get_by_role('button', name='Review all changes', exact=True).click()
                expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                expect(page.get_by_text('Connects selected host-local model ports', exact=False)).to_be_visible()
                source_job = submit('Apply all changes', f'/api/sandboxes/{name}/apply')
                assert sum(step['id'] == 'configuration' and step['status'] == 'completed' for step in source_job['steps']) == 1
                config = service.config(name)
                assert config['local_model_ports'] == str(server.server_port)
                assert config['memory'] == '5g'
                assert config['working_directory'] == 'demo-start'
                assert config['extra_folders'] == [{'source': str(reference), 'name': 'reference', 'read_only': False}]
                written = container_command('sh', '-c', 'printf allowed > /mnt/reference/allowed.txt')
                assert written.returncode == 0, written.stderr
                assert (reference / 'allowed.txt').read_text() == 'allowed'
                assert any(row['name'] == 'local' for row in config['model_providers'])
                updated_rules = set(sandbox.parse_rules((state / name / 'allowlist.txt').read_text()))
                assert original_rules <= updated_rules and ('local-model.internal', server.server_port) in updated_rules
                assert ('fixture-preserved.example', 443) in updated_rules
                dev, worker = sandbox.names(config)[0], inference.names(config)[0]
                before = {container: sandbox.inspect(config, container)['Id'] for container in (dev, worker)}
                def open_keys():
                    page.get_by_role('button', name='Sandboxes', exact=True).click()
                    row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                    row.get_by_label('More actions for ' + name).click()
                    page.get_by_role('menuitem', name='Provider keys', exact=True).click()
                    expect(page.get_by_role('heading', name='Provider keys', exact=True)).to_be_visible()
                    expect(page.get_by_label('Model provider', exact=True)).to_have_count(0)
                    page.get_by_role('button', name='Assign key…', exact=True).click()
                    expect(page.get_by_label('Model provider', exact=True)).to_be_focused()
                open_keys()
                provider = 'local-' + str(server.server_port)
                page.get_by_label('Model provider', exact=True).select_option(provider)
                page.get_by_label('API key or bearer token', exact=True).fill(key)
                page.get_by_role('button', name='Review assignment', exact=True).click()
                expect(page.get_by_text('Assign the entered API key', exact=True)).to_be_visible()
                submit('Assign key', '/provider-keys/apply')
                status = service.provider_key_status(name, local=True)
                assert provider in status['configured']
                catalogue = service.local_models(name)
                selected = next(model for model in catalogue['models'] if model['id'] == model_id)
                reply = subprocess.run([config['engine'], 'exec', dev, 'pi', '--no-session', '--provider', selected['provider'],
                    '--model', selected['id'], '-p', 'Return the synthetic response.'], capture_output=True, text=True, timeout=90)
                assert reply.returncode == 0, reply.stderr
                assert 'LOCAL_MODEL_KEY_OK_' + model_id in reply.stdout, reply.stdout
                assert any(header == 'Bearer ' + key for _, header in server.requests)
                environment = subprocess.run([config['engine'], 'exec', dev, 'env'], capture_output=True, text=True)
                assert environment.returncode == 0, environment.stderr
                assert key not in environment.stdout
                open_keys()
                page.get_by_role('button', name='Review disconnection', exact=True).click()
                page.get_by_label(f'Type {provider} to disconnect this sandbox’s assigned key', exact=True).fill(provider)
                submit('Disconnect key', '/provider-keys/apply')
                assert provider not in service.provider_key_status(name)['configured']
                assert before == {container: sandbox.inspect(config, container)['Id'] for container in (dev, worker)}, 'Changing a key replaced a running container'
                assert sentinel.read_text() == 'Keep this project.'
                saved = ''.join(path.read_text(errors='replace') for path in (state / '.manager').rglob('*') if path.is_file() and path.suffix in ('.json', '.log'))
                assert key not in saved, 'The entered key reached a manager record or log'
                open_model_settings()
                expect(page.get_by_label('Plugin region', exact=True)).to_have_count(0)
                page.get_by_role('button', name='Add provider plugin…', exact=True).click()
                page.get_by_role('button', name='Add Fixture plugin', exact=True).click()
                expect(page.get_by_role('switch', name='Enable Fixture plugin', exact=True)).to_be_checked()
                page.get_by_label('Plugin region', exact=True).fill('selected-region')
                page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Resources & environment', exact=False).click()
                page.get_by_label('Memory limit', exact=True).fill('6g')
                page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Model Providers', exact=False).click()
                page.get_by_role('button', name='Edit Fixture plugin', exact=True).click()
                expect(page.get_by_label('Plugin region', exact=True)).to_have_value('selected-region')
                region = page.get_by_label('Plugin region', exact=True)
                region.scroll_into_view_if_needed()
                page.screenshot(path=str(output / 'provider-settings.png'))
                page.set_viewport_size({'width': 390, 'height': 844})
                region.scroll_into_view_if_needed()
                rectangle = region.bounding_box()
                assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0 and rectangle['x'] >= 0 and rectangle['x'] + rectangle['width'] <= 390
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(output / 'provider-settings-narrow.png'))
                page.set_viewport_size({'width': 1536, 'height': 1024})
                page.get_by_role('button', name='Review all changes', exact=True).click()
                expect(page.get_by_text('selected-region', exact=True)).to_be_visible()
                expect(page.get_by_text('fixture-plugin.test:443', exact=False)).to_be_visible()
                plugin_job = submit('Apply all changes', f'/api/sandboxes/{name}/apply')
                assert sum(step['id'] == 'configuration' and step['status'] == 'completed' for step in plugin_job['steps']) == 1
                enabled = service.config(name)
                assert enabled['memory'] == '6g'
                selected_plugin = next(row for row in enabled['model_providers'] if row['name'] == 'fixture-plugin')
                assert selected_plugin['settings'] == {'region': 'selected-region'}
                assert 'expected_model_providers' not in enabled
                page.get_by_role('button', name='Sandboxes', exact=True).click()
                row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                row.get_by_label(f'More actions for {name}').click()
                page.get_by_role('menuitem', name='Models', exact=True).click()
                page.get_by_label('Model source', exact=True).select_option('plugin:fixture-plugin')
                expect(page.get_by_role('heading', name='Custom adapter setup', exact=True)).to_be_visible()
                expect(page.get_by_role('button', name='Review catalogue refresh', exact=True)).to_have_count(0)
                expect(page.get_by_label('Find a model', exact=True)).to_have_count(0)
                page.get_by_role('button', name='Review adapter setup', exact=True).click()
                expect(page.get_by_role('heading', name='Configure custom adapter', exact=True)).to_be_visible()
                expect(page.get_by_text('It can contact its configured service', exact=False)).to_be_visible()
                accepted = []
                def lose_adapter_reply(route):
                    response = route.fetch()
                    assert response.status == 200, response.text()
                    accepted.append(response.json())
                    route.abort()
                page.route('**/models/apply', lose_adapter_reply, times=1)
                page.get_by_role('button', name='Apply model operation', exact=True).click()
                expect(page.get_by_role('button', name='Retry same submission', exact=True)).to_be_visible()
                adapter_job = submit('Retry same submission', f'/api/sandboxes/{name}/models/apply')
                assert adapter_job['id'] == accepted[0]['id']
                observed = container_command('cat', '/home/node/plugin-settings-observed.json')
                assert observed.returncode == 0 and json.loads(observed.stdout) == {'region': 'selected-region'}, observed.stderr
                updated_rules.add(('fixture-plugin.test', 443))
                assert set(sandbox.parse_rules((state / name / 'allowlist.txt').read_text())) == updated_rules
                open_model_settings()
                page.get_by_role('button', name='Edit Fixture plugin', exact=True).click()
                enabled_plugin = page.get_by_role('switch', name='Enable Fixture plugin', exact=True)
                expect(enabled_plugin).to_be_checked()
                enabled_plugin.focus()
                enabled_plugin.press('Space')
                expect(enabled_plugin).to_have_count(0)
                expect(page.get_by_role('button', name='Add provider plugin…', exact=True)).to_be_focused()
                page.get_by_label('Host-local model ports', exact=True).fill('')
                page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Folders', exact=False).click()
                page.get_by_role('button', name='Remove /mnt/reference, folder 1', exact=True).click()
                page.get_by_role('button', name='Review all changes', exact=True).click()
                expect(page.get_by_text('Turns off local chat-model discovery.', exact=False)).to_be_visible()
                disabled_job = submit('Apply all changes', f'/api/sandboxes/{name}/apply')
                assert sum(step['id'] == 'configuration' and step['status'] == 'completed' for step in disabled_job['steps']) == 1
                disabled = service.config(name)
                assert disabled['local_model_ports'] is None
                assert not any(row['name'] == 'local' for row in disabled['model_providers'])
                assert not any(row['name'] == 'fixture-plugin' for row in disabled['model_providers'])
                absent = container_command('test', '-e', '/opt/sandbox/providers/fixture-plugin/adapter.mjs')
                assert absent.returncode == 1, absent.stderr
                retained_plugin_data = container_command('cat', '/home/node/plugin-settings-observed.json')
                assert retained_plugin_data.returncode == 0 and json.loads(retained_plugin_data.stdout) == {'region': 'selected-region'}, retained_plugin_data.stderr
                assert disabled['extra_folders'] == []
                removed = container_command('test', '-e', '/mnt/reference/keep.txt')
                assert removed.returncode == 1, removed.stderr
                kept_home = container_command('cat', '/home/node/keep-home.txt')
                assert kept_home.returncode == 0 and kept_home.stdout == 'keep-home', kept_home.stderr
                assert (reference / 'keep.txt').read_text() == 'Keep these reference files.'
                assert (reference / 'allowed.txt').read_text() == 'allowed'
                assert set(sandbox.parse_rules((state / name / 'allowlist.txt').read_text())) == updated_rules
                assert sentinel.read_text() == 'Keep this project.'
                assert not errors, errors
                result = {'status': 'passed', 'sandbox': name, 'flows': ['New through actual creation owner',
                    'native web key assignment', 'actual credential companion', 'authenticated local model discovery',
                    'installed Pi inference through gateway', 'native web disconnect', 'container identity preserved',
                    'workspace preserved', 'workspace environment and manager storage exclude key',
                    'local ports and memory changed in one existing-sandbox Apply', 'required gateway rule and local adapter included',
                    'host workspace picker used by actual creation owner', 'relative folder selection applied with other settings',
                    'New includes read-only extra folder and rejects actual writes', 'combined Apply grants actual write access',
                    'removing mount preserves host files and sandbox home',
                    'provider plugin settings and memory share one actual replacement', 'installed provider receives selected settings',
                    'custom adapter setup through Models and native worker with lost-reply exact retry',
                    'disabling plugin removes executable package and preserves saved home data',
                    'local and voice grouping and open state preserved', 'disabling discovery keeps unrelated network rules'],
                    'external_inference_calls': 0, 'synthetic_http_requests': len(server.requests), 'console_errors': errors}
            except Exception:
                (output / 'failure.txt').write_text(page.locator('body').inner_text()[:18000])
                page.screenshot(path=str(output / 'failure.png'), full_page=True)
                raise
            finally:
                browser.close()

    report.write_text(json.dumps(result, indent=2) + chr(10))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output.resolve())

"""Native web key assignment through a real companion and installed Pi client."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import inference, manager, manager_application, operation_locks, operations, sandbox
from local_model_keys import model_server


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
                page.goto(url)
                page.get_by_role('button', name='New sandbox', exact=True).click()
                for label, value in (('Sandbox name', name),
                                     ('Memory limit', '4g'), ('Host-local model ports', '')):
                    page.get_by_label(label, exact=True).fill(value)
                page.get_by_role('button', name='Browse workspace folder…', exact=True).click()
                page.get_by_label('Folder path', exact=True).fill(str(workspace))
                with page.expect_response(lambda response: response.url.endswith('/api/folders/list') and response.request.post_data_json.get('path') == str(workspace)) as listed:
                    page.get_by_role('button', name='Go', exact=True).click()
                assert listed.value.status == 200, listed.value.text()
                expect(page.get_by_role('button', name='demo-start', exact=True)).to_be_visible()
                page.get_by_role('button', name='Use this folder', exact=True).click()
                expect(page.get_by_label('Workspace folder', exact=True)).to_have_value(str(workspace))
                page.get_by_role('button', name='Add host folder', exact=True).click()
                grant = page.locator('.folder-grant').first
                grant.get_by_label('Folder on your computer', exact=True).fill(str(reference))
                grant.get_by_label('Name under /mnt', exact=True).fill('reference')
                expect(grant.get_by_role('switch', name='Read-only', exact=True)).to_be_checked()
                for label, value in (('Coding agent', 'pi'), ('Container profile', 'base'), ('Container engine', 'podman'),
                                     ('Image setup', 'prebuilt'), ('Network mode', 'allowlist'), ('Editor', 'browser')):
                    page.get_by_label(label, exact=True).select_option(value)
                page.get_by_label('Browser tools', exact=True).uncheck()
                page.get_by_role('button', name='Review sandbox', exact=True).click()
                expect(page.get_by_role('heading', name='Review new sandbox', exact=True)).to_be_visible()
                def submit(button, suffix):
                    with page.expect_response(lambda response: response.url.endswith(suffix)) as response:
                        page.get_by_role('button', name=button, exact=True).click()
                    assert response.value.status == 200, response.value.text()
                    job = response.value.json()
                    log('Accepted ' + job['title'])
                    card = page.locator(f'[data-job-id="{job["id"]}"]')
                    expect(card.locator('p').first).to_contain_text(re.compile(r'\b(succeeded|failed|cancelled|uncertain)\b'), timeout=600000)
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
                page.get_by_role('button', name='Browse starting directory…', exact=True).click()
                page.get_by_role('button', name='demo-start', exact=True).click()
                expect(page.get_by_text('Selected folder:', exact=False)).to_contain_text('demo-start')
                page.get_by_role('button', name='Use this folder', exact=True).click()
                expect(page.get_by_label('Starting directory', exact=True)).to_have_value('demo-start')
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
                    row.get_by_role('button', name='Provider keys', exact=True).click()
                    expect(page.get_by_role('heading', name='Provider keys', exact=True)).to_be_visible()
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

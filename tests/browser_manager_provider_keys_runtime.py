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
        root = Path(temporary)
        state, workspace = root / 'state', root / 'workspace'
        workspace.mkdir()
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
                for label, value in (('Sandbox name', name), ('Workspace folder', str(workspace)),
                                     ('Memory limit', '4g'), ('Host-local model ports', str(server.server_port))):
                    page.get_by_label(label, exact=True).fill(value)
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
                config = service.config(name)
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
                assert not errors, errors
                result = {'status': 'passed', 'sandbox': name, 'flows': ['New through actual creation owner',
                    'native web key assignment', 'actual credential companion', 'authenticated local model discovery',
                    'installed Pi inference through gateway', 'native web disconnect', 'container identity preserved',
                    'workspace preserved', 'workspace environment and manager storage exclude key'],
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

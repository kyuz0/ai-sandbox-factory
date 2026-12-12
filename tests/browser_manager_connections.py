"""Opt-in native hosted-connection browser check with one supplied test key.

Uses Hugging Face credential verification and metadata only, never inference.
Creates and deletes its own sandbox; it does not remember a workstation key.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from manager_geometry import assert_confirmation_spacing, assert_action_error_revealed, assert_action_groups, assert_page_width, expand_creation_sections, stub_application_update
from ai_sandbox_factory import manager, manager_application, model_providers, operations, sandbox
from ai_sandbox_factory.sandbox_options import write_json


def read_key(path):
    text = path.read_text().strip()
    if text.startswith('hf_') and '\n' not in text:
        return text
    for line in text.splitlines():
        name, separator, value = line.removeprefix('export ').partition('=')
        if separator and name.strip() in ('HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN', 'HUGGINGFACE_TOKEN'):
            token = value.strip().strip('\"\'')
            if token:
                return token
    raise ValueError('The supplied test-key file must contain a Hugging Face token or a named HF_TOKEN value.')


def check(output, key):
    from playwright.sync_api import expect, sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'connections-result.json'
    report.unlink(missing_ok=True)
    def milestone(message):
        print(message, flush=True)
        with (output / 'progress.log').open('a') as stream:
            stream.write(message + '\n')
    with tempfile.TemporaryDirectory(prefix='factory-browser-connections-') as temporary:
        root = Path(temporary)
        state_root, workspace = root / 'state', root / 'project'
        workspace.mkdir()
        sentinel = workspace / 'user.txt'
        sentinel.write_text('Keep this project.')
        name = 'manager-connections-' + uuid.uuid4().hex[:8]
        url = manager.start(state_root)
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                errors = []
                page.on('pageerror', lambda error: errors.append(model_providers.diagnostic(str(error), key)))
                try:
                    page.goto(url)
                    expect(page).to_have_title('AI Sandbox Factory')
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_label('Sandbox name', exact=True).fill(name)
                    page.get_by_label('Coding agent', exact=True).select_option('pi')
                    page.get_by_label('Workspace folder', exact=True).fill(str(workspace))
                    expand_creation_sections(page)
                    for label, value in (('Memory limit', '4g'), ('Local model ports', '')):
                        page.get_by_label(label, exact=True).fill(value)
                    for label, value in (('Container profile', 'base'), ('Container engine', 'podman'),
                                         ('Image setup', 'prebuilt'), ('Network mode', 'allowlist'), ('Editor', 'browser')):
                        page.get_by_role('combobox', name=label, exact=True).select_option(value)
                    page.get_by_label('Browser tools', exact=True).uncheck()
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    def submit(button, suffix):
                        with page.expect_response(lambda response: response.url.endswith(suffix)) as reply:
                            page.get_by_role('button', name=button, exact=True).click()
                        assert reply.value.status == 200, model_providers.diagnostic(reply.value.text(), key)
                        job = reply.value.json()
                        card = page.locator(f'[data-job-id="{job["id"]}"]')
                        expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|cancelled|uncertain)$'), timeout=600000)
                        application = manager_application.Application(state_root)
                        try:
                            result = application.job(job['id'])
                            assert result['status'] == 'succeeded', model_providers.diagnostic(result.get('error', json.dumps(result)), key)
                        finally:
                            application.close()
                        return job
                    milestone('Creating owned connection-test sandbox')
                    submit('Create and start sandbox', '/api/creation/apply')
                    def open_connections():
                        page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                        row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                        row.get_by_label('More actions for ' + name).click()
                        page.get_by_role('menuitem', name='Model connections', exact=True).click()
                        expect(page.get_by_role('heading', name='Model connections', exact=True)).to_be_visible()
                    open_connections()
                    expect(page.get_by_label('Model provider', exact=True)).to_have_count(0)
                    page.get_by_role('button', name='Connect hosted provider…', exact=True).click()
                    expect(page.get_by_label('Model provider', exact=True)).to_be_focused()
                    page.get_by_label('Model provider', exact=True).select_option('huggingface')
                    password = page.get_by_label('API key or bearer token', exact=True)
                    password.fill(key)
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    dialog = page.get_by_role('dialog')
                    expect(dialog).to_contain_text('Leave entered credentials behind?')
                    dialog.get_by_role('button', name='Keep editing', exact=True).click()
                    expect(password).to_have_value(key)
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    page.get_by_role('dialog').get_by_role('button', name='Leave without passwords', exact=True).click()
                    open_connections()
                    page.get_by_text('Saved connection drafts', exact=True).click()
                    page.get_by_role('button', name=re.compile('^Resume draft')).first.click()
                    expect(page.get_by_label('Model provider', exact=True)).to_have_value('huggingface')
                    expect(page.get_by_label('API key or bearer token', exact=True)).to_have_value('')
                    page.get_by_label('API key or bearer token', exact=True).fill(key)
                    page.get_by_role('button', name='Review connection', exact=True).click()
                    expect(page.get_by_role('heading', name='Review connection', exact=True)).to_be_visible()
                    pattern = '**/connections/apply'
                    def refuse(route):
                        route.fulfill(status=409, json={'error': 'Synthetic reviewed assignment changed.', 'admission': 'not-admitted'})
                    page.route(pattern, refuse)
                    page.get_by_role('button', name='Save connection', exact=True).click()
                    expect(page.get_by_role('alert')).to_contain_text('Synthetic reviewed assignment changed.')
                    expect(page.get_by_role('button', name='Back to editing', exact=True)).to_be_enabled()
                    page.unroute(pattern, refuse)
                    page.get_by_role('button', name='Back to editing', exact=True).click()
                    expect(page.get_by_label('API key or bearer token', exact=True)).to_have_value(key)
                    page.get_by_role('button', name='Review connection', exact=True).click()
                    def unknown(route):
                        route.fulfill(status=503, json={'error': 'Synthetic lost admission response.'})
                    page.route(pattern, unknown)
                    page.get_by_role('button', name='Save connection', exact=True).click()
                    expect(page.get_by_role('alert')).to_contain_text('Synthetic lost admission response.')
                    expect(page.get_by_role('button', name='Back to editing', exact=True)).to_be_disabled()
                    expect(page.get_by_role('button', name='Retry submission', exact=True)).to_be_enabled()
                    page.unroute(pattern, unknown)
                    page.set_viewport_size({'width': 390, 'height': 844})
                    assert page.evaluate('() => document.documentElement.scrollWidth <= innerWidth'), 'Connection review overflows a narrow screen'
                    page.screenshot(path=str(output / 'connection-review-narrow.png'), full_page=True)
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    milestone('Saving supplied Hugging Face key through the reviewed native worker')
                    saved = submit('Retry submission', '/connections/apply')
                    service = operations.Service(state_root)
                    try:
                        providers = service.hosted_request(name, 'status')['providers']
                        assert any(row['provider'] == 'huggingface' and row['configured'] for row in providers), 'Native companion did not confirm the assigned key'
                        config = service.config(name)
                    finally:
                        service.close()
                    # Input carries the test key privately; never put it in argv.
                    probe = subprocess.run(['podman', 'exec', '-i', sandbox.names(config)[0], 'node', '-e', '''
                        const fs=require('node:fs'),path=require('node:path');let key='';
                        process.stdin.on('data',chunk=>key+=chunk);process.stdin.on('end',()=>{
                            const dir=process.env.PI_CODING_AGENT_DIR;
                            if(!dir){console.log(JSON.stringify({status:'not-run',cause:'PI_CODING_AGENT_DIR is unset'}));process.exit(2);}
                            for(const file of ['auth.json','models.json','settings.json']){
                                const target=path.join(dir,file);if(fs.existsSync(target)&&fs.readFileSync(target,'utf8').includes(key)){console.log(JSON.stringify({status:'leaked',location:'configuration'}));process.exit(3);}
                            }
                            if(Object.values(process.env).some(value=>value.includes(key))){console.log(JSON.stringify({status:'leaked',location:'environment'}));process.exit(4);}
                            console.log(JSON.stringify({status:'passed'}));
                        });
                    '''], input=key, capture_output=True, text=True)
                    check_probe(probe, key)
                    open_connections()
                    page.get_by_role('button', name='Edit Hugging Face', exact=True).click()
                    page.get_by_role('button', name='Review removal', exact=True).click()
                    assert_confirmation_spacing(page, page.get_by_label('Type huggingface to remove its connection and current credential', exact=True))
                    page.get_by_label('Type huggingface to remove its connection and current credential', exact=True).fill('huggingface')
                    removed = submit('Remove connection', '/connections/apply')
                    service = operations.Service(state_root)
                    try:
                        current = service.config(name)
                        assert 'huggingface' not in current.get('hosted_connections', {}), 'Provider removal did not update saved routing'
                        from ai_sandbox_factory.manager_connections import companion_running
                        if companion_running(current):
                            assert 'huggingface' not in service.provider_key_status(name)['configured'], 'Companion retained the removed provider key'
                    finally:
                        service.close()
                    for path in (state_root / '.manager').rglob('*'):
                        if path.is_file():
                            assert key not in path.read_text(errors='replace'), f'A credential reached manager storage: {path.name}'
                    assert not errors, errors
                    report.write_text(json.dumps({'status': 'passed', 'flows': ['native New', 'password navigation keep and explicit clear',
                        'nonsecret draft recovery', 'known refusal preserves editable form', 'unknown result retries same review',
                        'reviewed credential companion assignment', 'editor credential exclusion',
                        'reviewed provider removal', 'narrow review', 'manager storage excludes credential'],
                        'jobs': [saved['id'], removed['id']], 'inference_calls': 0, 'console_errors': errors}, indent=2) + '\n')
                except Exception:
                    (output / 'failure.txt').write_text(model_providers.diagnostic(page.locator('body').inner_text()[:20000], key))
                    page.screenshot(path=str(output / 'failure.png'), full_page=True)
                    raise
                finally:
                    browser.close()
        finally:
            manager.stop(state_root)
            if (state_root / name).is_dir():
                result = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root), 'delete', name],
                                        cwd=ROOT, capture_output=True, text=True)
                if result.returncode:
                    raise AssertionError('Owned connection fixture cleanup failed: ' + model_providers.diagnostic(result.stderr or result.stdout, key))
            assert sentinel.read_text() == 'Keep this project.'


def check_probe(reply, key):
    try:
        value = json.loads(reply.stdout)
    except (ValueError, TypeError):
        value = {}
    if reply.returncode in (3, 4) and value.get('status') == 'leaked':
        raise AssertionError('An upstream credential reached editor ' + str(value.get('location', 'configuration')))
    if reply.returncode or value.get('status') != 'passed':
        raise AssertionError(f'Editor credential-exclusion probe could not complete (exit {reply.returncode}): '
                             + model_providers.diagnostic(reply.stderr or reply.stdout or 'No diagnostic output.', key))


def check_render(output):
    """Exercise actual forms/reviews without a provider key or container creation."""
    from playwright.sync_api import expect, sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'render-result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-render-connections-') as temporary:
        root = Path(temporary) / 'state'
        name = 'manager-render-' + uuid.uuid4().hex[:8]
        state = root / name
        state.mkdir(parents=True, mode=0o700)
        config = {'name': name, 'engine': 'podman', 'network': 'allowlist', 'options': {}, 'model_providers': [],
                  'workspace': str(state.parent / 'project'), 'subagents': False, 'memory': '4g', 'profile': {'name': 'base'}}
        write_json(state / 'config.json', config)
        (state / 'allowlist.txt').write_text('')
        url = manager.start(root)
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                inventory = {'sandboxes': [{'name': name, 'workspace': config['workspace'], 'agent': 'pi', 'profile': 'base',
                    'status': 'configured', 'creation': None, 'error': None, 'request': {}}], 'jobs': [], 'capabilities': {}}
                page.route('**/api/inventory', lambda route: route.fulfill(json=inventory))
                try:
                    stub_application_update(page)
                    page.goto(url)
                    expect(page).to_have_title('AI Sandbox Factory')
                    row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
                    row.get_by_label('More actions for ' + name).click()
                    page.get_by_role('menuitem', name='Model connections', exact=True).click()
                    expect(page.get_by_label('Model provider', exact=True)).to_have_count(0)
                    connect = page.get_by_role('button', name='Connect hosted provider…', exact=True)
                    expect(connect).to_be_visible()
                    for width, height in ((1536, 1024), (768, 1024), (390, 844)):
                        page.set_viewport_size({'width': width, 'height': height})
                        connect.scroll_into_view_if_needed()
                        rect = connect.bounding_box()
                        assert rect and 0 < rect['width'] <= width and rect['height'] > 0 and rect['x'] >= 0 and rect['x'] + rect['width'] <= width
                        assert_page_width(page)
                        page.screenshot(path=str(output / f'hosted-connections-{width}.png'))
                    connect.focus()
                    connect.press('Enter')
                    selector = page.get_by_label('Model provider', exact=True)
                    expect(selector).to_be_focused()
                    selector.select_option('azure')
                    azure = page.get_by_label('Azure / Foundry endpoint', exact=True)
                    with page.expect_response(lambda reply: reply.url.endswith('/connections/draft') and
                            reply.request.post_data_json['values'].get('endpoint') == 'unfinished Azure endpoint') as invalid:
                        azure.fill('unfinished Azure endpoint')
                    assert 400 <= invalid.value.status < 500, invalid.value.status
                    selector.select_option('huggingface')
                    expect(azure).to_have_count(0)
                    page.get_by_role('button', name='Review connection', exact=True).click()
                    assert_action_error_revealed(page, page.locator('p.action-error'))
                    page.get_by_role('button', name='Edit Azure endpoint', exact=True).click()
                    expect(azure).to_be_focused()
                    expect(azure).to_have_value('unfinished Azure endpoint')
                    azure.fill('https://first.example.test')
                    with page.expect_response(lambda reply: reply.url.endswith('/connections/draft') and
                            reply.request.post_data_json['values'].get('endpoint') == 'https://first.example.test') as corrected:
                        page.get_by_role('button', name='Retry saving', exact=True).click()
                    assert corrected.value.status == 200, corrected.value.text()
                    api_key = page.get_by_label('API key or bearer token', exact=True)
                    api_key.fill('synthetic-azure-buffer')
                    page.get_by_role('button', name='Hide setup', exact=True).click()
                    expect(api_key).to_have_count(0)
                    connect.click()
                    expect(api_key).to_have_value('synthetic-azure-buffer')
                    for width, height in ((390, 844), (768, 1024), (1536, 1024)):
                        page.set_viewport_size({'width': width, 'height': height})
                        assert_action_groups(page)
                        assert_page_width(page)
                    azure.fill('https://second.example.test')
                    expect(api_key).to_have_value('')
                    azure.fill('https://first.example.test')
                    expect(api_key).to_have_value('synthetic-azure-buffer')
                    selector.select_option('huggingface')
                    expect(azure).to_have_count(0)
                    expect(api_key).to_have_value('')
                    selector.select_option('azure')
                    expect(azure).to_have_value('https://first.example.test')
                    expect(api_key).to_have_value('synthetic-azure-buffer')
                    selector.select_option('amazon-bedrock')
                    expect(azure).to_have_count(0)
                    expect(api_key).to_have_value('')
                    expect(page.get_by_text('This authentication method uses a sandbox-only key.', exact=False)).to_be_visible()
                    expect(page.get_by_label('Save entered key on this computer as · optional', exact=True)).to_be_disabled()
                    expect(page.get_by_label('Replace a saved key · optional', exact=True)).to_be_disabled()
                    page.get_by_label('API key or bearer token', exact=True).fill('synthetic-retained-bearer')
                    page.get_by_label('AWS authentication', exact=True).select_option('iam')
                    page.get_by_label('AWS access key ID', exact=True).fill('synthetic-retained-access')
                    page.get_by_label('AWS secret access key', exact=True).fill('synthetic-retained-secret')
                    page.get_by_label('AWS authentication', exact=True).select_option('bearer')
                    expect(page.get_by_label('API key or bearer token', exact=True)).to_have_value('synthetic-retained-bearer')
                    with page.expect_request(lambda request: request.url.endswith('/connections/review')) as request:
                        page.get_by_role('button', name='Review connection', exact=True).click()
                    expect(page.get_by_role('heading', name='Review connection', exact=True)).to_be_visible()
                    assert request.value.post_data_json['credentials'] == {'key': 'synthetic-retained-bearer', 'access_key': '', 'secret_key': '', 'session_token': ''}
                    page.get_by_role('button', name='Back to editing', exact=True).click()
                    page.get_by_label('AWS authentication', exact=True).select_option('iam')
                    expect(page.get_by_label('AWS access key ID', exact=True)).to_have_value('synthetic-retained-access')
                    expect(page.get_by_label('AWS secret access key', exact=True)).to_have_value('synthetic-retained-secret')
                    with page.expect_request(lambda request: request.url.endswith('/connections/review')) as request:
                        page.get_by_role('button', name='Review connection', exact=True).click()
                    expect(page.get_by_role('heading', name='Review connection', exact=True)).to_be_visible()
                    assert request.value.post_data_json['credentials'] == {'key': '', 'access_key': 'synthetic-retained-access', 'secret_key': 'synthetic-retained-secret', 'session_token': ''}
                    page.set_viewport_size({'width': 390, 'height': 844})
                    assert page.evaluate('() => document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(output / 'iam-review-narrow.png'), full_page=True)
                    application = manager_application.Application(root)
                    try:
                        assert application.store.list('jobs') == []
                        contents = json.dumps([application.store.list(kind) for kind in ('drafts', 'reviews')])
                        for value in ('synthetic-azure-buffer', 'synthetic-retained-bearer', 'synthetic-retained-access', 'synthetic-retained-secret'):
                            assert value not in contents, 'A password field entered a persistent form or review'
                    finally:
                        application.close()
                    assert not errors, errors
                    report.write_text(json.dumps({'status': 'passed', 'flows': ['native connection entry point',
                        'explicit hosted connection setup, hide and reopen', 'provider and endpoint changes isolate password inputs',
                        'desktop, tablet and narrow setup controls', 'Bedrock disables unsupported workstation keys', 'authentication changes preserve passwords',
                        'only selected credential fields enter the actual review API', 'nonsecret storage', 'narrow review'],
                        'native_effects': 0, 'inference_calls': 0, 'console_errors': errors}, indent=2) + '\n')
                except Exception:
                    (output / 'failure.txt').write_text(page.locator('body').inner_text()[:18000])
                    page.screenshot(path=str(output / 'failure.png'), full_page=True)
                    raise
                finally:
                    browser.close()
        finally:
            manager.stop(root)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--test-key-file', type=Path)
    parser.add_argument('--render-only', action='store_true', help='Use synthetic form data without creating a sandbox or contacting a provider')
    args = parser.parse_args()
    if args.render_only:
        if args.test_key_file:
            parser.error('--render-only does not use a provider key; omit --test-key-file')
        check_render(args.output.resolve())
        raise SystemExit(0)
    if not args.test_key_file:
        parser.error('Supply --test-key-file for the opt-in native provider test, or choose --render-only')
    key = read_key(args.test_key_file)
    try:
        check(args.output.resolve(), key)
    except Exception as error:
        print(model_providers.diagnostic(str(error), key), file=sys.stderr)
        raise SystemExit(1) from None

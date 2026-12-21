"""Built web New/Copy through the real creation workers and container engine."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import host_platform, manager, manager_application, prompt_library, sandbox, editor_settings, operations
from ai_sandbox_factory.sandbox_options import write_json


def check_prompt_request(config, expected, excluded, output):
    """Observe installed Pi's actual request using only container loopback."""
    script = r'''
        import fs from 'node:fs';
        import os from 'node:os';
        import path from 'node:path';
        import http from 'node:http';
        import {spawn} from 'node:child_process';
        const file=path.join(process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(),'.pi/agent'),'models.json');
        const previous=fs.existsSync(file) ? fs.readFileSync(file) : null;
        const observed=[];
        const server=http.createServer(async(req,res)=>{
            try {
                let body=''; for await(const chunk of req) body+=chunk;
                observed.push(JSON.parse(body));
                res.writeHead(200,{'content-type':'text/event-stream'});
                res.end('data: '+JSON.stringify({id:'prompt-fixture',object:'chat.completion.chunk',
                    choices:[{index:0,delta:{role:'assistant',content:'PROMPT_FIXTURE_OK'},finish_reason:'stop'}]})+'\n\ndata: [DONE]\n\n');
            } catch(error) {
                res.writeHead(500,{'content-type':'application/json'});
                res.end(JSON.stringify({error:{message:'Synthetic prompt fixture: '+error.message}}));
            }
        });
        await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
        try {
            const saved=previous ? JSON.parse(previous) : {};
            fs.mkdirSync(path.dirname(file),{recursive:true});
            fs.writeFileSync(file,JSON.stringify({...saved,providers:{...saved.providers,'prompt-fixture':{
                baseUrl:`http://127.0.0.1:${server.address().port}/v1`,apiKey:'synthetic',api:'openai-completions',
                models:[{id:'prompt-fixture',name:'Prompt fixture',reasoning:false,input:['text'],contextWindow:8192,maxTokens:1024,
                    cost:{input:0,output:0,cacheRead:0,cacheWrite:0}}]}}}));
            const child=spawn('pi',['--no-session','--provider','prompt-fixture','--model','prompt-fixture','-p','Return the synthetic response.'],{stdio:['ignore','pipe','pipe']});
            let out='',err='';child.stdout.on('data',chunk=>out+=chunk);child.stderr.on('data',chunk=>err+=chunk);
            const code=await new Promise((resolve,reject)=>{child.once('error',reject);child.once('close',resolve)});
            if(code!==0 || !out.includes('PROMPT_FIXTURE_OK'))throw new Error(`Installed Pi exited ${code}: ${err} ${out}`);
            if(!observed.length)throw new Error('Installed Pi did not send its prompt to the synthetic server');
            console.log(JSON.stringify(observed));
        } finally {
            if(previous)fs.writeFileSync(file,previous);else fs.rmSync(file,{force:true});
            server.closeAllConnections();
            await new Promise(resolve=>server.close(resolve));
        }
    '''
    result = subprocess.run([config['engine'], 'exec', sandbox.names(config)[0], 'node', '--input-type=module', '-e', script],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, f'Installed Pi prompt fixture exited {result.returncode}: {result.stderr}'
    requests = json.loads(result.stdout)
    (output / ('pi-prompt-' + str(len(list(output.glob('pi-prompt-*.json')))) + '.json')).write_text(json.dumps(requests, indent=2))
    matching = [request for request in requests if any(row['role'] == 'user' and row['content'] in (
                'Return the synthetic response.', [{'type':'text','text':'Return the synthetic response.'}]) for row in request['messages'])]
    assert len(matching) == 1, 'Expected one primary Pi prompt request; inspect the retained synthetic requests'
    system = '\n'.join(str(row['content']) for row in matching[0]['messages'] if row['role'] in ('system', 'developer'))
    assert expected in system, 'The installed Pi request omitted the selected prompt instructions'
    assert excluded not in system, 'An unselected custom draft leaked into Pi’s request'
    return len(requests)


@contextmanager
def fixture_directory(output, *, names):
    """Retain interrupted creation workers and their exact native recovery state."""
    root = Path(tempfile.mkdtemp(prefix='factory-browser-creation-'))
    receipt = output / 'fixture-recovery.json'
    record = {'root': str(root), 'status': 'active', 'names': names,
              'state_root': str(root / 'state'), 'states': [str(root / 'state' / name) for name in names]}
    write_json(receipt, record)
    try:
        yield root
    except BaseException:
        write_json(receipt, {**record, 'status': 'retained'})
        raise
    else:
        shutil.rmtree(root)
        write_json(receipt, {**record, 'status': 'removed'})


def fixture_environment(root):
    """Isolate Factory defaults without hiding the Mac's existing Podman VM."""
    values = {'SANDBOX_REGISTRY_DIR': str(root / 'library'), 'XDG_CONFIG_HOME': str(root / 'host-config')}
    if host_platform.is_mac():
        config_home = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))
        values['PODMAN_CONNECTIONS_CONF'] = os.environ.get('PODMAN_CONNECTIONS_CONF') or str(
            config_home / 'containers/podman-connections.json')
    return values


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'creation-result.json'
    report.unlink(missing_ok=True)
    errors = []
    suffix = uuid.uuid4().hex[:8]
    names = ['manager-create-' + suffix, 'manager-copy-' + suffix]
    with fixture_directory(output, names=names) as root, ExitStack() as cleanup:
        cleanup.enter_context(patch.dict(os.environ, fixture_environment(root)))
        defaults = operations.load_defaults()
        defaults['options']['scheduling'] = False
        search = {'enabled': False, 'mode': 'openai', 'providers': {
            'openai': {'endpoint': 'https://search.fixture.test/v1', 'has_key': True}}}
        operations.save_defaults_with_search(defaults, search, {'openai': 'synthetic-browser-search-credential'})
        key = prompt_library.save('Research fixture', 'Use original sources.\nInclude publication dates.')
        selected_prompt = prompt_library.entries()[key]
        choice = 'library:' + key + ':' + prompt_library.revision(selected_prompt)
        custom_prompt = {'name':'Retained draft', 'text':'Keep this custom first line.\nKeep this custom second line.'}
        seed = root / 'pi-seed'
        seed.mkdir()
        (seed / 'AGENTS.md').write_text('Synthetic selected seed instructions.')
        (seed / 'models.json').write_text('{"providers":{}}')
        env = root / 'service.env'
        env.write_text('FACTORY_EDITOR_FIXTURE=initial-value\n')
        env_next = root / 'next-service.env'
        env_next.write_text('FACTORY_EDITOR_FIXTURE=reviewed-value\n')
        state_root = root / 'state'
        first, second = root / 'project', root / 'copy-project'
        first.mkdir()
        second.mkdir()
        (first / 'user.txt').write_text('Keep source project.')
        (second / 'user.txt').write_text('Keep copy project.')
        def milestone(label):
            with (output / 'progress.log').open('a') as log:
                log.write(label + '\n')
            print(label, flush=True)
        def command(*args):
            result = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state_root), *args],
                                    cwd=ROOT, capture_output=True, text=True)
            if result.returncode:
                raise AssertionError(f'Fixture command {args[0]} exited {result.returncode}: {result.stderr or result.stdout}')
            return result
        url = manager.start(state_root)
        completed = False
        try:
            from playwright.sync_api import expect, sync_playwright
            from manager_geometry import expand_creation_sections
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(url)
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_label('Sandbox name', exact=True).fill(names[0])
                    page.get_by_label('Workspace folder', exact=True).fill(str(first))
                    page.get_by_label('Coding agent', exact=True).select_option('pi')
                    expand_creation_sections(page)
                    page.get_by_label('Container profile', exact=True).select_option('base')
                    page.get_by_label('Memory limit', exact=True).fill('4g')
                    page.get_by_label('Container engine', exact=True).select_option('podman')
                    page.get_by_label('Image setup', exact=True).select_option('prebuilt')
                    network = page.get_by_label('Network mode', exact=True)
                    network.select_option('allowlist')
                    destinations = page.get_by_label('Additional allowed destinations', exact=True)
                    destinations.fill('unfinished:')
                    network.select_option('unrestricted')
                    expect(destinations).not_to_be_visible()
                    page.get_by_role('combobox', name='Open with', exact=True).select_option('browser')
                    page.get_by_label('Allow file uploads', exact=True).check()
                    page.get_by_label('Environment file on this computer', exact=True).fill(str(env))
                    page.get_by_label('Pi settings folder on this computer', exact=True).fill(str(seed))
                    page.get_by_label('Browser tools', exact=True).uncheck()
                    page.get_by_label('Local model ports', exact=True).fill('')
                    page.get_by_label('Prompt add-on', exact=True).select_option('custom')
                    page.get_by_label('Custom add-on name', exact=True).fill(custom_prompt['name'])
                    page.get_by_label('Custom instructions', exact=True).fill(custom_prompt['text'])
                    page.get_by_label('Prompt add-on', exact=True).select_option(choice)
                    expect(page.get_by_text(selected_prompt['text'], exact=True)).to_be_visible()
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_text('Saved creation drafts', exact=True).click()
                    page.get_by_role('button', name='Resume ' + names[0], exact=True).click()
                    expand_creation_sections(page)
                    expect(page.get_by_label('Workspace folder', exact=True)).to_have_value(str(first))
                    expect(page.get_by_label('Prompt add-on', exact=True)).to_have_value(choice)
                    page.get_by_label('Prompt add-on', exact=True).select_option('custom')
                    expect(page.get_by_label('Custom instructions', exact=True)).to_have_value(custom_prompt['text'])
                    page.get_by_label('Prompt add-on', exact=True).select_option(choice)
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    expect(page.get_by_role('heading', name='Review new sandbox', exact=True)).to_be_visible()
                    expect(page.get_by_text(selected_prompt['text'], exact=True)).to_be_visible()
                    page.set_viewport_size({'width': 390, 'height': 844})
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Creation review overflows a narrow screen'
                    page.screenshot(path=str(output / 'creation-review-narrow.png'), full_page=True)
                    expect(page.get_by_text('unfinished:', exact=False)).to_have_count(0)
                    page.get_by_role('button', name='Edit Network and Web Search', exact=True).press('Enter')
                    expect(page.locator('details[data-category-id="network-settings"] > summary')).to_be_focused()
                    expect(network).to_have_value('unrestricted')
                    network.select_option('allowlist')
                    expect(destinations).to_have_value('unfinished:')
                    host_rules = ['host.docker.internal:4280', '192.0.2.10:8080', '[2001:db8::5]:8443']
                    destinations.fill('\n'.join(host_rules))
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    page.get_by_role('button', name='Back to editing', exact=True).click()
                    page.get_by_role('button', name='Back', exact=True).click()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value(names[0])
                    page.get_by_role('button', name='Continue to settings', exact=True).click()
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    def submit():
                        with page.expect_response(lambda response: response.url.endswith('/api/creation/apply')) as response:
                            page.get_by_role('button', name='Create and start sandbox', exact=True).click()
                        assert response.value.status == 200, response.value.text()
                        job = response.value.json()
                        card = page.locator(f'[data-job-id="{job["id"]}"]')
                        expect(card).to_be_visible()
                        milestone('Accepted creation job for ' + job['name'])
                        # Builds/downloads can take minutes; keep the actual job and
                        # its diagnostics rather than turning an observation into a retry.
                        expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|cancelled|uncertain)$'), timeout=1200000)
                        receipt = manager_application.Application(state_root)
                        try:
                            result = receipt.job(job['id'])
                            assert result['status'] == 'succeeded', result.get('error', result)
                        finally:
                            receipt.close()
                        milestone('Completed creation job for ' + job['name'])
                        return job
                    jobs = [submit()]
                    config = json.loads((state_root / names[0] / 'config.json').read_text())
                    saved_rules = (state_root / names[0] / 'allowlist.txt').read_text().splitlines()
                    assert set(host_rules) <= set(saved_rules), saved_rules
                    assert not config.get('local_model_ports')
                    context = json.loads((state_root / names[0] / 'runtime-config/sandbox-state.json').read_text())
                    assert 'host.docker.internal:PORT' in context['securityGuidance']
                    assert config['options']['scheduling'] is False, 'New omitted the saved workstation choice'
                    service = operations.Service(state_root)
                    try:
                        assert service.search_status(names[0]) == {'openai': True}, 'New did not install its selected saved search key'
                    finally:
                        service.close()
                    defaults['options']['scheduling'] = True
                    write_json(operations.defaults_path(), defaults)
                    assert prompt_library.selection(state_root / names[0]) == selected_prompt
                    model_calls = check_prompt_request(config, selected_prompt['text'], custom_prompt['text'], output)
                    dev = sandbox.names(config)[0]
                    assert subprocess.check_output(['podman','exec',dev,'printenv','FACTORY_EDITOR_FIXTURE'],text=True).strip() == 'initial-value'
                    assert 'Synthetic selected seed instructions.' in subprocess.check_output(['podman','exec',dev,'cat','/home/node/.pi/agent/AGENTS.md'],text=True)
                    assert editor_settings.load(state_root/names[0])['allow_uploads']
                    subprocess.run(['podman', 'exec', dev, 'sh', '-c', 'printf synthetic > /home/node/.copy-sentinel'], check=True)
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    row = page.get_by_role('row').filter(has=page.get_by_text(names[0], exact=True))
                    row.get_by_label('More actions for ' + names[0]).click()
                    page.get_by_role('menuitem', name='Copy settings', exact=True).click()
                    expand_creation_sections(page)
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value('')
                    expect(page.get_by_label('Workspace folder', exact=True)).to_have_value('')
                    expect(page.get_by_label('Prompt add-on', exact=True)).to_have_value('saved:' + prompt_library.revision(selected_prompt))
                    expect(page.get_by_label('Environment file on this computer',exact=True)).to_have_value('')
                    expect(page.get_by_label('Pi settings folder on this computer',exact=True)).to_have_value('')
                    expect(page.get_by_label('Allow file uploads',exact=True)).to_be_checked()
                    page.get_by_role('button', name='Back', exact=True).click()
                    page.get_by_label('Sandbox name', exact=True).fill(names[1])
                    page.get_by_label('Workspace folder', exact=True).fill(str(second))
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_text('Saved creation drafts', exact=True).click()
                    page.get_by_role('button', name='Resume ' + names[1], exact=True).click()
                    expand_creation_sections(page)
                    expect(page.get_by_label('Container profile', exact=True)).to_have_value(config['profile']['path'])
                    page.get_by_role('button', name='Review sandbox', exact=True).click()
                    expect(page.get_by_role('heading', name='Review new sandbox', exact=True)).to_be_visible()
                    jobs.append(submit())
                    copied = json.loads((state_root / names[1] / 'config.json').read_text())
                    assert copied['options']['scheduling'] is False, 'Copy replaced source settings with workstation defaults'
                    service = operations.Service(state_root)
                    try:
                        assert service.search_status(names[1]) == {'openai': False}, 'Copy inherited a workstation search key'
                    finally:
                        service.close()
                    subprocess.run(['podman', 'exec', sandbox.names(copied)[0], 'test', '!', '-e', '/home/node/.copy-sentinel'], check=True)
                    assert copied['workspace'] == str(second)
                    assert not copied.get('env_file')
                    copy_dev=sandbox.names(copied)[0]
                    assert subprocess.run([copied['engine'],'exec',copy_dev,'printenv','FACTORY_EDITOR_FIXTURE'],capture_output=True).returncode == 1
                    assert 'Synthetic selected seed instructions.' not in subprocess.check_output([copied['engine'],'exec',copy_dev,'cat','/home/node/.pi/agent/AGENTS.md'],text=True)
                    assert copied.get('pi_config') != str(seed)
                    assert editor_settings.load(state_root/names[1])['allow_uploads']
                    assert copied['profile']['digest'] == config['profile']['digest']
                    assert prompt_library.selection(state_root / names[1]) == selected_prompt
                    # Save prompt and approval settings together through the actual
                    # detached worker, then clear only the source's sandbox copy.
                    settings_drafts = set()
                    def prompt_settings():
                        page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                        row = page.get_by_role('row').filter(has=page.get_by_text(names[0], exact=True))
                        row.get_by_role('button', name='Settings', exact=True).click()
                        page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Custom system prompt add-on', exact=False).click()
                    def apply_settings():
                        page.get_by_role('button', name='Review all changes', exact=True).click()
                        expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                        with page.expect_response(lambda response: response.url.endswith('/api/sandboxes/' + names[0] + '/apply')) as response:
                            page.get_by_role('button', name='Apply all changes', exact=True).click()
                        assert response.value.status == 200, response.value.text()
                        job = response.value.json()
                        card = page.locator(f'[data-job-id="{job["id"]}"]')
                        expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain)$'), timeout=1200000)
                        app = manager_application.Application(state_root)
                        try:
                            receipt = app.job(job['id'])
                            assert receipt['status'] == 'succeeded', receipt
                        finally:
                            app.close()
                        jobs.append(job)
                        return receipt
                    prompt_settings()
                    with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/draft')) as saved_settings:
                        page.get_by_label('Prompt add-on', exact=True).select_option('custom')
                    assert saved_settings.value.status == 200, saved_settings.value.text()
                    settings_drafts.add(saved_settings.value.json()['id'])
                    page.get_by_label('Custom add-on name', exact=True).fill(custom_prompt['name'])
                    page.get_by_label('Custom instructions', exact=True).fill(custom_prompt['text'])
                    for source in ('none', choice, 'custom'):
                        page.get_by_label('Prompt add-on', exact=True).select_option(source)
                    expect(page.get_by_label('Custom instructions', exact=True)).to_have_value(custom_prompt['text'])
                    page.set_viewport_size({'width':390, 'height':844})
                    instructions = page.get_by_label('Custom instructions', exact=True)
                    instructions.scroll_into_view_if_needed()
                    rectangle, footer = instructions.bounding_box(), page.locator('footer.draft-footer').bounding_box()
                    assert rectangle and footer and rectangle['width'] > 0 and rectangle['height'] > 0
                    assert rectangle['y'] + rectangle['height'] <= footer['y'], 'Prompt editor overlaps the fixed actions'
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(output / 'prompt-settings-narrow.png'))
                    page.set_viewport_size({'width':1536, 'height':1024})
                    page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Approvals & sandbox', exact=False).click()
                    approval = page.get_by_label('Approval mode', exact=True)
                    approval.select_option('manual')
                    areas=page.get_by_role('navigation',name='Settings areas')
                    areas.get_by_role('button',name='Resources & environment',exact=False).click()
                    page.get_by_label('Environment file on this computer',exact=True).fill(str(env_next))
                    areas.get_by_role('button',name='Editor',exact=False).click()
                    page.get_by_label('Allow file uploads',exact=True).uncheck()
                    receipt = apply_settings()
                    assert [(step['id'],step['status']) for step in receipt['steps']] == [('configuration','completed'),('prompt','completed'),('editor','completed')]
                    assert prompt_library.selection(state_root / names[0]) == custom_prompt
                    assert subprocess.check_output(['podman','exec',dev,'printenv','FACTORY_EDITOR_FIXTURE'],text=True).strip() == 'reviewed-value'
                    assert not editor_settings.load(state_root/names[0])['allow_uploads']
                    assert json.loads((state_root/names[0]/'config.json').read_text())['options']['approval'] == 'manual'
                    assert 'Synthetic selected seed instructions.' in subprocess.check_output(['podman','exec',dev,'cat','/home/node/.pi/agent/AGENTS.md'],text=True)
                    assert env.read_text() == 'FACTORY_EDITOR_FIXTURE=initial-value\n'
                    model_calls += check_prompt_request(config, custom_prompt['text'], selected_prompt['text'], output)
                    command('down', names[0])
                    container_id = sandbox.inspect(config, dev)['Id']
                    prompt_settings()
                    with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/draft')) as saved_settings:
                        page.get_by_label('Prompt add-on', exact=True).select_option('none')
                    assert saved_settings.value.status == 200, saved_settings.value.text()
                    settings_drafts.add(saved_settings.value.json()['id'])
                    receipt = apply_settings()
                    assert [(step['id'],step['status']) for step in receipt['steps']] == [('prompt','completed')]
                    unchanged = sandbox.inspect(config, dev)
                    assert unchanged['Id'] == container_id and not unchanged['State']['Running']
                    assert prompt_library.selection(state_root / names[0]) is None
                    assert prompt_library.selection(state_root / names[1]) == selected_prompt
                    assert prompt_library.entries()[key] == selected_prompt
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                    page.get_by_role('button', name='New sandbox', exact=True).click()
                    page.get_by_label('Sandbox name', exact=True).fill('disposable-draft')
                    page.get_by_role('button', name='Discard draft…', exact=True).click()
                    dialog = page.get_by_role('dialog')
                    expect(dialog).to_contain_text('disposable-draft')
                    dialog.get_by_role('button', name='Keep editing', exact=True).click()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value('disposable-draft')
                    page.get_by_role('button', name='Discard draft…', exact=True).click()
                    page.get_by_role('dialog').get_by_role('button', name='Discard this draft', exact=True).click()
                    expect(page.get_by_label('Sandbox name', exact=True)).to_have_value('')
                    app = manager_application.Application(state_root)
                    try:
                        assert all(app.job(job['id'])['status'] == 'succeeded' for job in jobs)
                        drafts = app.store.list('drafts')
                        (output / 'draft-owners.json').write_text(json.dumps([
                            {key:draft[key] for key in ('id','name')} for draft in drafts], indent=2))
                        assert len(settings_drafts) == 2
                        assert len(drafts) == 2 + len(settings_drafts)
                        assert sum(draft['name'] == '@creation' for draft in drafts) == 2
                        assert {draft['id'] for draft in drafts if draft['name'] == names[0]} == settings_drafts
                    finally:
                        app.close()
                    # The actual worker/cancellation owner is exercised in the
                    # process suite. Pause its UI status feed here to prove the
                    # action's own HTTP response supplies immediate feedback.
                    fake = {'id': 'a' * 32, 'name': 'synthetic-cancellation', 'title': 'Create sandbox',
                            'kind': 'creation', 'status': 'running', 'created': 1,
                            'progress': {'current': 1, 'total': 2, 'label': 'Preparing synthetic images'}}
                    finished = {**fake, 'id': 'b' * 32, 'name': 'synthetic-finished'}
                    page.route('**/api/jobs', lambda route: route.fulfill(json={'jobs': [fake, finished]}))
                    page.route('**/api/jobs/' + fake['id'] + '/cancel', lambda route: route.fulfill(
                        json={**fake, 'cancel_requested': True, 'cancel_status': 'accepted'}))
                    page.route('**/api/jobs/' + finished['id'] + '/cancel', lambda route: route.fulfill(
                        json={**finished, 'status': 'succeeded', 'cancel_requested': False}))
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Jobs', exact=True).click()
                    card = page.locator(f'[data-job-id="{fake["id"]}"]')
                    card.get_by_role('button', name='View details').click()
                    details = page.locator(f'[data-job-details="{fake["id"]}"]')
                    expect(details).to_contain_text('Preparing synthetic images')
                    details.get_by_role('button', name='Cancel creation', exact=True).click()
                    expect(details).to_contain_text('Cancellation accepted.')
                    # A scheduled poll can deliver an older cancellation state.
                    with page.expect_response(lambda response: response.url.endswith('/api/jobs')):
                        pass
                    expect(details).to_contain_text('Cancellation accepted.')
                    details.get_by_role('button', name='Close details').click()
                    final_card = page.locator(f'[data-job-id="{finished["id"]}"]')
                    final_card.get_by_role('button', name='View details').click()
                    details = page.locator(f'[data-job-details="{finished["id"]}"]')
                    details.get_by_role('button', name='Cancel creation', exact=True).click()
                    expect(details).to_contain_text('Creation has finished (Completed).')
                    expect(details.get_by_role('button', name='Cancel creation', exact=True)).to_have_count(0)
                    page.screenshot(path=str(output / 'creation-complete.png'), full_page=True)
                    assert not errors, errors
                    report.write_text(json.dumps({'status': 'passed', 'flows': ['autosaved creation draft across navigation',
                        'grouped review and back', 'narrow review', 'real creation and container readiness',
                        'copy applied profile to fresh workspace', 'separate private home', 'durable jobs and drafts',
                        'prompt selection and custom buffer recovery', 'copied prompt snapshot',
                        'environment and Pi seed initialization', 'Copy excludes environment and seed paths',
                        'combined environment/prompt/approval/editor Apply', 'installed Pi selected prompt with unselected drafts excluded',
                        'stopped prompt-only clear without replacement preserves Library and copied sandbox',
                        'explicit draft discard preserves other drafts', 'immediate cancellation acknowledgement with paused status feed'],
                        'jobs': [job['id'] for job in jobs], 'synthetic_model_calls': model_calls,
                        'external_model_calls': 0, 'console_errors': errors}, indent=2) + '\n')
                except BaseException:
                    page.screenshot(path=str(output/'failure.png'),full_page=True)
                    (output/'failure.txt').write_text(page.locator('body').inner_text())
                    raise
                finally:
                    browser.close()
            completed = True
        finally:
            manager.stop(state_root)
            if completed:
                for name in names:
                    if (state_root / name).is_dir():
                        command('delete', name)
                assert (first / 'user.txt').read_text() == 'Keep source project.'
                assert (second / 'user.txt').read_text() == 'Keep copy project.'
                for path in (state_root / '.manager').rglob('*'):
                    if path.is_file():
                        assert b'synthetic-browser-search-credential' not in path.read_bytes(), 'A manager record exposed the private search key'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

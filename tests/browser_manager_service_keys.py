"""Service setup through the shipped manager and disposable, synthetic private stores."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_application, operation_locks, repositories
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update


def capture_review(page, output):
    measures = {}
    for width in (1440, 820, 390):
        page.set_viewport_size({'width': width, 'height': 900})
        assert_page_width(page)
        assert_action_groups(page)
        panel = page.locator('.settings-panel').filter(has=page.locator('.facts'))
        expect(panel).to_be_visible()
        geometry = panel.evaluate('''panel => {
            const rect = element => element.getBoundingClientRect().toJSON();
            const rows = Array.from(panel.querySelectorAll('.facts > div'));
            return {
                panel: rect(panel), subtitle: rect(panel.parentElement.querySelector('.subtitle')),
                labels: rows.map(row => rect(row.querySelector('dt'))),
                values: rows.map(row => rect(row.querySelector('dd'))),
                rows: rows.map(rect),
                labelWeight: getComputedStyle(rows[0].querySelector('dt')).fontWeight,
                valueWeight: getComputedStyle(rows[0].querySelector('dd')).fontWeight
            };
        }''')
        labels, values, rows = (geometry[key] for key in ('labels', 'values', 'rows'))
        assert len(labels) == len(values) == len(rows) == 2
        panel_gap = geometry['panel']['top'] - geometry['subtitle']['bottom']
        row_gap = rows[1]['top'] - rows[0]['bottom']
        assert panel_gap >= 12 and row_gap >= 8, geometry
        assert geometry['labelWeight'] != geometry['valueWeight'], geometry
        for label, value in zip(labels, values):
            assert min(label['width'], label['height'], value['width'], value['height']) > 0
            assert label['left'] - geometry['panel']['left'] >= 12, geometry
            assert geometry['panel']['right'] - value['right'] >= 12, geometry
            if width == 390:
                assert value['top'] > label['bottom'] and abs(value['left'] - label['left']) < 1, geometry
            else:
                assert value['left'] > label['right'] and abs(value['top'] - label['top']) < 1, geometry
        measures[width] = {'panel_gap': panel_gap, 'row_gap': row_gap}
        page.screenshot(path=str(output / f'review-{width}.png'), full_page=True)
    return measures


def check(output, *, review_layout=False):
    output.mkdir(parents=True, exist_ok=True)
    result = output / 'result.json'
    result.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-manager-service-') as temporary, ExitStack() as cleanup:
        root = Path(temporary)
        workspace, state, host = root / 'project', root / 'state', root / 'synthetic-codex'
        workspace.mkdir()
        host.mkdir()
        secret = 'synthetic-advisor-' + secrets.token_hex(12)
        (host / 'auth.json').write_text(json.dumps({'tokens': {'access_token': secret}}))
        cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root/'config'), CODEX_HOME=str(host),
                                         SANDBOX_REGISTRY_DIR=str(root/'registry')))
        name = 'manager-keys-' + secrets.token_hex(4)
        cli = [sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state)]
        project_url = 'https://git.example.test/Engineering/Project-With-A-Long-Name'
        projects = [{'forge': forge, 'url': project_url} for forge in ('github','gitlab')]
        repo_file, ssh_file = root/'repositories.json', root/'ssh.json'
        repo_file.write_text(json.dumps(projects))
        host_key = root / 'fixture-ssh-host'
        subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(host_key)],check=True)
        public_host_key = ' '.join(host_key.with_suffix('.pub').read_text().split()[:2])
        ssh_file.write_text(json.dumps({'hosts': [{'alias':'example','user':'git','hostname':'git.example.test',
                                       'port':22,'host_keys':[public_host_key]}]}))

        def idle():
            deadline = time.monotonic() + 90
            while operation_locks.in_use(name):
                assert time.monotonic() < deadline, 'Private worker did not release lifecycle ownership'
                time.sleep(.05)

        def remove():
            if (state / name / 'config.json').is_file():
                idle()
                subprocess.run([*cli,'delete',name],check=True,stdout=subprocess.DEVNULL)
        if not review_layout:
            cleanup.callback(remove)
        created = subprocess.run([*cli,'create',name,'--workspace',str(workspace),'--profile','base','--engine','podman',
            '--network','allowlist','--editor','cli','--no-browser','--memory','4g',*(['--start'] if not review_layout else []),'--json',
            '--repositories-file',str(repo_file),'--ssh-file',str(ssh_file),'--advisor','codex'],
            cwd=ROOT,text=True,capture_output=True)
        assert created.returncode == 0, created.stderr or created.stdout
        app = manager_application.Application(state)
        cleanup.callback(app.close)
        instance = app.service_setup_metadata(name)['instance']
        alternate = app.service_setup_draft(name, {'id':secrets.token_hex(16),'instance':instance,'revision':0,
                                         'values':{'action':'slack-set','target':'botToken'}})
        url = manager.start(state)
        cleanup.callback(manager.stop,state)
        errors, external, jobs = [], [], []
        bot, repo = 'xoxb-synthetic-' + secrets.token_hex(8), 'synthetic-repository-' + secrets.token_hex(8)
        with sync_playwright() as driver:
            browser=driver.chromium.launch()
            try:
                page=browser.new_page(viewport={'width':1440,'height':1000})
                page.on('pageerror', lambda exc: errors.append(str(exc)))
                page.on('request',lambda request: external.append(request.url) if urlsplit(request.url).scheme in ('http','https')
                    and urlsplit(request.url).netloc != urlsplit(url).netloc else None)
                stub_application_update(page)
                page.goto(url)
                expect(page).to_have_title('AI Sandbox Factory')
                buttons=page.get_by_role
                def button(label): return buttons('button',name=label,exact=True)
                def settings():
                    page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Sandboxes',exact=True).click()
                    page.get_by_role('row').filter(has=page.get_by_text(name,exact=True)).get_by_role('button',name='Settings',exact=True).click()
                def area(label):
                    page.get_by_role('navigation',name='Settings areas').get_by_role('button',name=label,exact=False).click()
                def wait_job():
                    panel=page.get_by_role('region',name='Service job')
                    expect(panel.get_by_role('status')).to_have_text(re.compile('succeeded|failed|uncertain'),timeout=180000)
                    expect(panel.get_by_role('status')).to_have_text('succeeded')
                    idle()
                def applied():
                    with page.expect_response(lambda r:r.url.endswith('/service-setup/apply')) as reply:
                        button('Apply service setup').click()
                    job=reply.value.json()
                    assert reply.value.ok and job['kind']=='service-key'
                    jobs.append(job['id'])
                    wait_job()
                    return job
                def refresh_status(text):
                    expect(page.get_by_role('tabpanel').get_by_role('status')).to_contain_text(text,timeout=30000)
                if review_layout:
                    expect(page.get_by_text('Local computer', exact=True)).to_be_visible()
                    expect(page.get_by_text('Prototype', exact=True)).to_have_count(0)
                    expect(page.get_by_text('Development preview', exact=False)).to_have_count(0)
                settings()
                if review_layout:
                    expect(page.locator('.prototype-note')).to_have_count(0)
                    area('Communications')
                    expect(button('Manage Slack tokens')).to_be_visible()
                    area('Advisors')
                    expect(button('Manage advisor sign-ins')).to_be_visible()
                    area('Connectors')
                    expect(button('Manage SSH key')).to_be_visible()
                    button('Manage repository tokens').click()
                    page.get_by_label('Git project',exact=True).select_option(repositories.identifier(projects[1]))
                    expect(page.locator('.prototype-note')).to_have_count(0)
                    refresh_status('No token is saved')
                    page.get_by_label('New token',exact=True).fill(repo)
                    button('Review service setup').click()
                    expect(page.get_by_text('GitLab · '+project_url,exact=True)).to_be_visible()
                    expect(page.locator('.prototype-note')).to_have_count(0)
                    measures = capture_review(page, output)
                    assert not app.store.list('jobs')
                    assert not errors and not external, (errors, external)
                    result.write_text(json.dumps({'status': 'passed', 'viewports': measures, 'jobs': [],
                                                  'external_requests': external, 'page_errors': errors}, indent=2))
                    return
                area('Communications')
                enabled=page.get_by_label('Enable Slack tools',exact=True)
                enabled.check()
                button('Manage Slack tokens').click()
                refresh_status('No token is saved')
                token=page.get_by_label('New token',exact=True)
                token.fill(bot)
                target=page.get_by_label('Slack credential',exact=True)
                target.select_option('userToken')
                button('Keep editing').click()
                expect(target).to_have_value('botToken')
                expect(token).to_have_value(bot)
                page.get_by_text(re.compile('Saved service drafts')).click()
                saved=page.locator(f'[data-draft-id="{alternate["id"]}"]')
                saved.get_by_role('button',name='Resume service draft').click()
                button('Keep editing').click()
                expect(token).to_have_value(bot)
                saved.get_by_role('button',name='Resume service draft').click()
                button('Leave and clear token').click()
                expect(token).to_have_value('')
                peer=app.service_setup_draft(name,{'id':alternate['id'],'instance':instance,'revision':alternate['revision'],
                    'values':{'action':'slack-remove','target':'botToken'}})
                target.select_option('userToken')
                expect(button('Save as new draft')).to_be_visible()
                token.fill('xoxp-synthetic-conflicting-draft')
                button('Save as new draft').click()
                button('Keep editing').click()
                expect(token).to_have_value('xoxp-synthetic-conflicting-draft')
                button('Save as new draft').click()
                button('Leave and clear token').click()
                expect(token).to_have_value('')
                expect(button('Save as new draft')).to_have_count(0)
                assert app.draft(alternate['id'])==peer
                target.select_option('botToken')
                refresh_status('No token is saved')
                token.fill(bot)
                held=[]
                page.route('**/service-setup/review',lambda route:held.append(route))
                button('Review service setup').click()
                expect(button('Preparing review…')).to_be_visible()
                token.fill(bot+'new')
                assert held
                held[0].fulfill(response=held[0].fetch())
                page.unroute('**/service-setup/review')
                expect(token).to_have_value(bot+'new')
                expect(page.get_by_role('heading',name='Review service setup')).to_have_count(0)
                button('Review service setup').click()
                expect(page.get_by_role('heading',name='Review service setup')).to_be_visible()
                expect(page.get_by_text('Slack bot token',exact=True)).to_be_visible()
                assert bot not in page.locator('main').inner_text()
                capture_review(page, output)
                lost=[]
                def lose(route):
                    reply=route.fetch()
                    assert reply.ok
                    lost.append(reply.json())
                    route.fulfill(status=503,json={'error':'Synthetic lost service reply'})
                page.route('**/service-setup/apply',lose)
                button('Apply service setup').click()
                expect(page.get_by_role('alert')).to_contain_text('Synthetic lost service reply')
                assert len(lost)==1
                page.unroute('**/service-setup/apply')
                assert bot not in page.evaluate('JSON.stringify(sessionStorage)')
                page.once('dialog',lambda dialog:dialog.accept())
                page.reload()
                # The lost reply may arrive before the worker releases the
                # lifecycle lock needed to re-open Settings in the new page.
                idle()
                settings()
                area('Communications')
                button('Manage Slack tokens').click()
                refresh_status('A token is saved')
                busy_reads=[]
                def worker_releasing(route):
                    busy_reads.append(1)
                    if len(busy_reads)==1:
                        route.fulfill(status=409,json={'error':'Synthetic worker still releasing its lock','busy':True})
                    else:
                        route.continue_()
                page.route('**/service-setup/status',worker_releasing)
                with page.expect_request(lambda r:r.url.endswith('/service-setup/apply')) as request:
                    button('Check exact submission').click()
                stored=request.value.post_data_json
                assert set(stored)=={'instance','review','invocation'} and stored['review']==lost[0]['id']
                jobs.append(lost[0]['id'])
                wait_job()
                refresh_status('A token is saved')
                deadline=time.monotonic()+15
                while len(busy_reads)<2:
                    assert time.monotonic()<deadline, 'Service status was not refreshed after the worker released ownership'
                    page.wait_for_timeout(25)
                page.unroute('**/service-setup/status')
                refresh_status('A token is saved')
                token.fill(bot+'unsubmitted')
                button('View job').click()
                button('Keep editing').click()
                expect(token).to_have_value(bot+'unsubmitted')
                page.get_by_label('Action',exact=True).select_option('slack-remove')
                button('Leave and clear token').click()
                button('Review service setup').click()
                applied()
                refresh_status('No token is saved')
                page.set_viewport_size({'width':1440,'height':1000})
                tabs=page.get_by_role('tablist',name='Private service setup')
                tabs.get_by_role('tab',name='Slack',exact=True).focus()
                page.keyboard.press('ArrowRight')
                expect(tabs.get_by_role('tab',name='Repository tokens')).to_be_focused()
                page.keyboard.press('Enter')
                project=page.get_by_label('Git project',exact=True)
                ids=[repositories.identifier(p) for p in projects]
                delayed=[]
                def delay_status(route):
                    if route.request.post_data_json['service']=='repositories':
                        delayed.append(route)
                    else:
                        route.continue_()
                page.route('**/service-setup/status',delay_status)
                project.select_option(ids[0])
                expect(page.get_by_text('Checking service status…')).to_be_visible()
                project.select_option(ids[1])
                expect(project).to_have_value(ids[1])
                project.select_option(ids[0])
                expect(project).to_have_value(ids[0])
                deadline=time.monotonic()+30
                while len(delayed)<3:
                    assert time.monotonic()<deadline
                    page.wait_for_timeout(20)
                delayed[-1].fulfill(response=delayed[-1].fetch())
                for route in delayed[:-1]:
                    route.fulfill(status=503,json={'error':'Superseded project status'})
                page.unroute('**/service-setup/status')
                refresh_status('No token is saved')
                assert 'Superseded project status' not in page.locator('main').inner_text()
                page.route('**/service-setup/status',lambda route:route.fulfill(status=503,json={'error':'Private store offline'}))
                button('Refresh status').click()
                expect(page.get_by_role('alert')).to_contain_text('Status unavailable')
                assert 'No token is saved' not in page.locator('main').inner_text()
                page.unroute('**/service-setup/status')
                button('Refresh status').click()
                refresh_status('No token is saved')
                token.fill(repo)
                project.select_option(ids[1])
                button('Keep editing').click()
                expect(project).to_have_value(ids[0]); expect(token).to_have_value(repo)
                project.select_option(ids[1])
                button('Leave and clear token').click()
                expect(project).to_have_value(ids[1]); expect(token).to_have_value('')
                refresh_status('No token is saved')
                for width in (1440,820,390):
                    page.set_viewport_size({'width':width,'height':900})
                    assert_page_width(page)
                    assert_action_groups(page)
                    page.screenshot(path=str(output/f'repository-form-{width}.png'),full_page=True)
                page.set_viewport_size({'width':1440,'height':1000})
                token.fill(repo)
                button('Review service setup').click()
                expect(page.get_by_text('GitLab · '+project_url,exact=True)).to_be_visible()
                applied()
                metadata=app.service_setup_status(name,{'instance':instance,'service':'repositories'})
                assert set(metadata['tokens'])=={ids[1]} and metadata['tokens'][ids[1]]['revision']
                page.get_by_label('Action',exact=True).select_option('repository-forget')
                button('Review service setup').click()
                applied()
                assert not app.service_setup_status(name,{'instance':instance,'service':'repositories'})['tokens']
                tabs.get_by_role('tab',name='SSH public key').click()
                button('Review service setup').click()
                applied()
                expect(page.get_by_role('textbox',name='Public key',exact=True)).to_have_value(re.compile(r'^ssh-ed25519 '),timeout=45000)
                tabs.get_by_role('tab',name='Advisor sign-in').click()
                page.get_by_label('Enabled advisor',exact=True).select_option('codex')
                refresh_status('No credential is present')
                button('Sign in in terminal').click()
                expect(page.locator('pre')).to_contain_text('advisor-login '+name+' codex')
                button('Check status after returning').click()
                button('Review service setup').click()
                expect(page.get_by_text('Codex (OpenAI) advisor',exact=True)).to_be_visible()
                applied()
                refresh_status('A credential is present')
                page.screenshot(path=str(output/'advisor-result.png'),full_page=True)
                button('Back to sandbox settings').click()
                area('Communications')
                page.get_by_text(re.compile('^Saved drafts')).click()
                button('Resume draft').first.click()
                expect(enabled).to_be_checked()
                assert not app.service.config(name)['options']['communications']['slack']
                for item in app.store.path.rglob('*'):
                    if item.is_file():
                        value=item.read_bytes()
                        for private in (bot,repo,secret):
                            assert private.encode() not in value, item.name
                assert len(set(jobs))==len(jobs)==6
                assert not errors,errors
                assert not external,external
                result.write_text(json.dumps({'status':'passed','jobs':jobs,'viewports':[1440,820,390],
                    'external_requests':external,'page_errors':errors},indent=2))
            finally:
                browser.close()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--review-layout',action='store_true',help='Capture the native review without starting a sandbox or submitting a job')
    args = parser.parse_args()
    check(args.output, review_layout=args.review_layout)

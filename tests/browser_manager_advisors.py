"""Advisor grant review and actual companion configuration without sign-in or inference."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from playwright.sync_api import expect,sync_playwright
from ai_sandbox_factory import manager,manager_application,operations,sandbox_advisors


def check(output):
    output.mkdir(parents=True,exist_ok=True)
    report=output/'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-web-advisors-') as temporary,ExitStack() as cleanup:
        root=Path(temporary)
        state,workspace=root/'state',root/'project'
        workspace.mkdir()
        sentinel=workspace/'user.txt'
        sentinel.write_text('Keep advisor fixture work.')
        name='manager-advisors-'+uuid.uuid4().hex[:8]
        service=operations.Service(state)
        cleanup.callback(service.close)
        def log(line):
            with (output/'progress.log').open('a') as file:file.write(line+'\n')
        def remove():
            if (state/name/'config.json').exists():service.run(['delete',name],log)
        cleanup.callback(remove)
        creation=root/'creation.json'
        creation.write_text(json.dumps({'workspace':str(workspace),'profile':'base','primary_agent':'pi',
            'engine':'podman','memory':'4g','image_source':'prebuilt','editor':'pi',
            'options':{'browser':False},'local_model_ports':'','model_providers':{}}))
        service.run(['create',name,'--config',str(creation),'--start','--json'],log)
        url=manager.start(state)
        cleanup.callback(manager.stop,state)
        errors=[]
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch()
            page=browser.new_page(viewport={'width':1536,'height':1024})
            page.on('pageerror',lambda error:errors.append(str(error)))
            try:
                page.goto(url)
                expect(page).to_have_title('AI Sandbox Factory')
                def settings():
                    page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Sandboxes',exact=True).click()
                    page.get_by_role('row').filter(has=page.get_by_text(name,exact=True)).get_by_role('button',name='Settings',exact=True).click()
                    page.get_by_role('navigation',name='Settings areas').get_by_role('button',name='Advisors (Codex/Claude/Antigravity)',exact=False).click()
                settings()
                expect(page.get_by_role('navigation',name='Settings areas').get_by_role('button',name='Advisors (Codex/Claude/Antigravity)',exact=False)).to_have_count(1)
                page.locator('summary').filter(has_text=re.compile(r'^Available advisors')).click()
                page.get_by_label('Codex',exact=True).check()
                page.get_by_text('Claude model preferences',exact=True).click()
                page.get_by_label('Preferred Claude model',exact=True).fill('claude-fixture')
                page.get_by_label('Claude thinking effort',exact=True).select_option('high')
                page.get_by_text('Usage and network',exact=True).click()
                page.get_by_label('Advisor calls per chat',exact=True).fill('3')
                page.get_by_label('Additional advisor destinations',exact=True).fill('advisor-docs.example.test:443')
                areas=page.get_by_role('navigation',name='Settings areas')
                areas.get_by_role('button',name='Resources & environment',exact=False).click()
                page.get_by_label('Memory limit',exact=True).fill('5g')
                areas.get_by_role('button',name='Advisors (Codex/Claude/Antigravity)',exact=False).click()
                expect(page.get_by_label('Preferred Claude model',exact=True)).to_have_value('claude-fixture')
                page.set_viewport_size({'width':390,'height':844})
                page.get_by_label('Advisor calls per chat',exact=True).scroll_into_view_if_needed()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(output/'advisors-narrow.png'))
                page.set_viewport_size({'width':1536,'height':1024})
                def apply():
                    page.get_by_role('button',name='Review all changes',exact=True).click()
                    expect(page.get_by_role('heading',name='Review changes',exact=True)).to_be_visible()
                    page.screenshot(path=str(output/'advisors-review.png'),full_page=True)
                    with page.expect_response(lambda response:response.url.endswith('/apply')) as response:
                        page.get_by_role('button',name='Apply all changes',exact=True).click()
                    assert response.value.status==200,response.value.text()
                    job=response.value.json()
                    card=page.locator(f'[data-job-id="{job["id"]}"]')
                    expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain)$'),timeout=600000)
                    app=manager_application.Application(state)
                    try:
                        receipt=app.job(job['id'])
                        assert receipt['status']=='succeeded',receipt
                    finally:app.close()
                    return job
                jobs=[apply()]
                config=service.config(name)
                assert config['memory']=='5g'
                assert config['advisors']=={'providers':['codex'],'claude_model':'claude-fixture','claude_effort':'high',
                    'max_calls':3,'extra_hosts':'advisor-docs.example.test:443'}
                actual=json.loads((state/name/'advisor/config.json').read_text())
                assert actual==sandbox_advisors.provider_config(config['advisors'])
                assert actual['provider']=='codex' and set(actual['providers'])=={'codex'}
                assert actual['maxCallsPerSession']==3
                no_signin=subprocess.run([config['engine'],'exec',sandbox_advisors.names(config)[0],
                    'test','!','-e','/home/node/.codex/auth.json'],capture_output=True,text=True)
                assert no_signin.returncode==0,no_signin.stderr
                settings()
                page.locator('.multi-field').filter(has=page.get_by_text('Enabled advisors',exact=True)).get_by_role('button',name='Clear',exact=True).click()
                jobs.append(apply())
                assert not sandbox_advisors.enabled(service.config(name))
                assert sentinel.read_text()=='Keep advisor fixture work.'
                assert not errors,errors
                report.write_text(json.dumps({'status':'passed','jobs':[job['id'] for job in jobs],
                    'flows':['one mapped advisor category','retained optional model preferences','combined resources/advisors Apply',
                             'actual native companion provider configuration','explicit disable','narrow layout','project preservation'],
                    'console_errors':errors,'external_inference':0,'sign_ins_copied':0},indent=2)+'\n')
            except BaseException:
                page.screenshot(path=str(output/'failure.png'),full_page=True)
                (output/'failure.txt').write_text(page.locator('body').inner_text())
                raise
            finally:browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    check(parser.parse_args().output.resolve())

"""Native connector-row drafts, review and worker Apply against a disposable Pi sandbox."""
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
from ai_sandbox_factory import manager,manager_application,operations,sandbox


def check(output):
    output.mkdir(parents=True,exist_ok=True)
    report=output/'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-web-connector-rows-') as temporary, ExitStack() as cleanup:
        root=Path(temporary)
        state,workspace=root/'state',root/'project'
        workspace.mkdir()
        sentinel=workspace/'user.txt'
        sentinel.write_text('Keep connector fixture work.')
        name='manager-connectors-'+uuid.uuid4().hex[:8]
        service=operations.Service(state)
        cleanup.callback(service.close)
        log_file=output/'progress.log'
        def log(line):
            with log_file.open('a') as stream:stream.write(line+'\n')
        def remove():
            if (state/name/'config.json').exists():
                service.run(['delete',name],log)
        cleanup.callback(remove)
        config_file=root/'creation.json'
        config_file.write_text(json.dumps({'workspace':str(workspace),'profile':'base','primary_agent':'pi',
            'engine':'podman','memory':'4g','image_source':'prebuilt','editor':'pi','options':{'browser':False},'local_model_ports':''}))
        service.run(['create',name,'--config',str(config_file),'--start','--json'],log)
        host_key=root/'host-key'
        subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(host_key)],check=True)
        public=' '.join(host_key.with_suffix('.pub').read_text().split()[:2])
        known=root/'known_hosts'
        known.write_text('build.example.test '+public+'\n')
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
                page.get_by_role('row').filter(has=page.get_by_text(name,exact=True)).get_by_role('button',name='Settings',exact=True).click()
                areas=page.get_by_role('navigation',name='Settings areas')
                areas.get_by_role('button',name='Connectors',exact=False).click()
                page.get_by_role('button',name='Add repository',exact=True).click()
                repo=page.get_by_role('group',name='Repository 1',exact=True)
                repo.get_by_label('Repository URL',exact=True).fill('https://github.com/example/fixture')
                expect(repo.get_by_label('Hosting service',exact=True)).to_have_value('github')
                repo.get_by_label('Repository URL',exact=True).fill('https://gitlab.com/example/fixture')
                expect(repo.get_by_label('Hosting service',exact=True)).to_have_value('gitlab')
                repo.get_by_label('Hosting service',exact=True).select_option('github')
                repo.get_by_label('Repository URL',exact=True).fill('https://gitlab.com/example/changed')
                expect(repo.get_by_label('Hosting service',exact=True)).to_have_value('github')
                repo.get_by_label('Repository URL',exact=True).fill('https://github.com/example/fixture')
                repo.get_by_text('Advanced options',exact=True).click()
                repo.get_by_label('Create and update issues',exact=True).check()
                repo.get_by_label('Access',exact=True).select_option('read')
                expect(repo.get_by_label('Create and update issues',exact=True)).to_have_count(0)
                repo.get_by_label('Access',exact=True).select_option('contribute')
                expect(repo.get_by_label('Create and update issues',exact=True)).to_be_checked()
                repo.get_by_label('Access',exact=True).select_option('read')
                page.get_by_text('SSH destinations · 0',exact=True).click()
                page.get_by_role('button',name='Add destination',exact=True).click()
                destination=page.get_by_role('group',name='Destination 1',exact=True)
                for label,value in [('Alias','build'),('Username','developer'),('Hostname or IP','build.example.test'),('Port','22')]:
                    destination.get_by_label(label,exact=True).fill(value)
                port=destination.get_by_label('Port',exact=True)
                port.evaluate('(node)=>{node.dataset.fixtureOwner="kept";}')
                port.fill('')
                with page.expect_response(lambda response:response.url.endswith('/draft') and any(
                        form['section']=='connector:ssh' and any(host.get('port')==22 for host in form['values'].get('hosts',[]))
                        for form in json.loads(response.request.post_data or '{}').get('sections',[]))) as port_save:
                    port.press_sequentially('22')
                assert port_save.value.status==200,port_save.value.text()
                expect(port).to_have_attribute('data-fixture-owner','kept')
                expect(port).to_be_focused()
                page.get_by_label('Trusted known_hosts file',exact=True).fill(str(known))
                page.get_by_text('Git commit identity · not set',exact=True).click()
                page.get_by_label('Set Git commit identity',exact=True).check()
                page.get_by_label('Commit author name',exact=True).fill('Synthetic Author')
                page.get_by_label('Commit author email',exact=True).fill('author@example.test')
                # Include a complete AWS review, then retain its public buffer
                # while declining that grant before the real Apply.
                page.get_by_label('AWS access',exact=True).select_option('custom')
                for label,value in [('AWS profile on this computer','research'),('IAM role ARN','arn:aws:iam::123456789012:role/Sandbox'),('AWS region','eu-west-1')]:
                    page.get_by_label(label,exact=True).fill(value)
                page.get_by_role('button',name='Add permission',exact=True).click()
                permission=page.get_by_role('group',name='Permission 1',exact=True)
                permission.get_by_label('AWS action',exact=True).fill('ec2:DescribeRegions')
                permission.get_by_label('Resource',exact=True).fill('*')
                page.get_by_role('button',name='Review all changes',exact=True).click()
                expect(page.get_by_role('heading',name='Review changes',exact=True)).to_be_visible()
                expect(page.get_by_text('ec2:DescribeRegions *',exact=True)).to_be_visible()
                page.screenshot(path=str(output/'all-grants-review.png'),full_page=True)
                page.get_by_role('button',name='Back to editing',exact=True).click()
                page.get_by_label('AWS access',exact=True).select_option('off')
                areas.get_by_role('button',name='Resources & environment',exact=False).click()
                areas.get_by_role('button',name='Connectors',exact=False).click()
                expect(repo.get_by_label('Repository URL',exact=True)).to_have_value('https://github.com/example/fixture')
                repo.get_by_label('Repository URL',exact=True).fill('https://user:synthetic-private-url-password@github.com/example/fixture')
                expect(page.get_by_role('alert')).to_contain_text('without sign-in details')
                expect(page.get_by_label('Commit author name',exact=True)).to_have_value('Synthetic Author')
                for file in (state/'.manager'/'drafts').glob('*.json'):
                    assert 'synthetic-private-url-password' not in file.read_text()
                repo.get_by_label('Repository URL',exact=True).fill('https://github.com/example/fixture')
                page.get_by_role('button',name='Retry saving',exact=True).click()
                expect(page.get_by_role('alert')).to_have_count(0)
                page.set_viewport_size({'width':390,'height':844})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                destination.get_by_label('Alias',exact=True).scroll_into_view_if_needed()
                page.screenshot(path=str(output/'connector-rows-narrow.png'))
                page.set_viewport_size({'width':1536,'height':1024})
                page.get_by_role('button',name='Review all changes',exact=True).click()
                expect(page.get_by_role('heading',name='Review changes',exact=True)).to_be_visible()
                with page.expect_response(lambda response:response.url.endswith('/apply')) as applied:
                    page.get_by_role('button',name='Apply all changes',exact=True).click()
                assert applied.value.status==200,applied.value.text()
                job=applied.value.json()
                card=page.locator(f'[data-job-id="{job["id"]}"]')
                expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain)$'),timeout=600000)
                app=manager_application.Application(state)
                try:
                    receipt=app.job(job['id'])
                    assert receipt['status']=='succeeded',receipt
                    config=app.service.config(name)
                finally:app.close()
                assert config['ssh']['hosts'][0]['port']==22
                assert config['ssh']['hosts'][0]['host_keys']==[public]
                assert config['repositories'][0]['mode']=='read'
                assert not config['repositories'][0]['issues']
                assert config['options']['git_identity']['name']=='Synthetic Author'
                assert not config.get('aws_access')
                assert sentinel.read_text()=='Keep connector fixture work.'
                assert subprocess.check_output([config['engine'],'exec',sandbox.names(config)[0],'git','config','--get','user.name'],text=True).strip()=='Synthetic Author'
                assert not errors,errors
                report.write_text(json.dumps({'status':'passed','job':job['id'],'flows':['repository inference and advanced retained input',
                    'numeric SSH destinations and trusted keys','AWS grant combined review without sign-in',
                    'retained cross-area drafts','narrow layout','real SSH/Git/repository worker Apply','installed Git identity'],
                    'console_errors':errors,'external_inference':0},indent=2)+'\n')
            except BaseException:
                page.screenshot(path=str(output/'failure.png'),full_page=True)
                (output/'failure.txt').write_text(page.locator('body').inner_text())
                raise
            finally:browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    check(parser.parse_args().output.resolve())

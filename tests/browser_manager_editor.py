"""Built manager editor preferences through real HTTP and detached native workers.

Uses only disposable saved Codex state, synthetic credentials and local requests.
No sandbox containers or external services are started.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from argon2 import PasswordHasher
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import editor_settings, manager, manager_application


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report=output/'editor-result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-browser-editor-') as temporary:
        root=Path(temporary)
        state_root,workspace=root/'state',root/'project'
        workspace.mkdir()
        sentinel=workspace/'user.txt'
        sentinel.write_text('Keep the project and saved conversation.')
        name='manager-editor-fixture'
        command=[sys.executable,'-m','ai_sandbox_factory','--state-dir',str(state_root),
                 'create',name,'--primary-agent','codex','--primary-auth','login','--profile','base',
                 '--workspace',str(workspace),'--engine','podman','--network','unrestricted',
                 '--editor','cli','--no-browser','--json']
        created=subprocess.run(command,cwd=ROOT,capture_output=True,text=True)
        assert created.returncode == 0, created.stderr or created.stdout
        state=state_root/name
        editor_settings.save(state,{'mode':'browser'})
        chat=state/'saved-chat.jsonl'
        chat.write_text('Keep the saved conversation.')
        password='synthetic-private-editor-password'
        newer='synthetic-newer-editor-password'
        errors,external,jobs=[],[],[]
        url=manager.start(state_root)
        try:
            with sync_playwright() as playwright:
                browser=playwright.chromium.launch()
                page=browser.new_page(viewport={'width':1536,'height':1024})
                page.on('pageerror',lambda error:errors.append(str(error)))
                page.on('request',lambda request:external.append(request.url) if urlsplit(request.url).scheme in ('http','https') and urlsplit(request.url).netloc != urlsplit(url).netloc else None)
                try:
                    page.goto(url)
                    expect(page).to_have_title('AI Sandbox Factory')
                    def open_settings():
                        page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Sandboxes',exact=True).click()
                        page.get_by_role('row').filter(has=page.get_by_text(name,exact=True)).get_by_role('button',name='Settings',exact=True).click()
                        page.get_by_role('navigation',name='Settings areas').get_by_role('button',name='Editor',exact=False).click()
                        page.get_by_text('Browser connection',exact=True).click()
                    open_settings()
                    page.get_by_label('Editor password',exact=True).select_option('set')
                    secret=page.get_by_label('New editor password',exact=True)
                    secret.fill(password)
                    page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Sandboxes',exact=True).click()
                    expect(page.get_by_role('dialog')).to_contain_text('Entered editor passwords and Web Search API keys will be cleared')
                    page.get_by_role('button',name='Keep editing',exact=True).click()
                    expect(secret).to_have_value(password)
                    page.get_by_label('Allow file uploads',exact=True).check()
                    page.get_by_role('navigation',name='Settings areas').get_by_role('button',name='Resources & environment',exact=False).click()
                    env=workspace/'service.env'
                    env.write_text('SYNTHETIC_ENV_VALUE=not-returned-by-picker\n')
                    page.get_by_role('button',name='Browse for Environment file on this computer',exact=True).click()
                    picker=page.get_by_role('dialog')
                    picker.get_by_label('File or folder path',exact=True).fill(str(env))
                    picker.get_by_role('button',name='Go',exact=True).click()
                    expect(picker.get_by_role('button',name='Use this file',exact=True)).to_be_enabled()
                    assert 'not-returned-by-picker' not in picker.inner_text()
                    picker.get_by_role('button',name='Use this file',exact=True).click()
                    expect(page.get_by_label('Environment file on this computer',exact=True)).to_have_value(str(env))
                    # Keep the env edit as a draft, then remove it so this no-engine fixture
                    # exercises the real editor-only owner rather than replacing a container.
                    page.get_by_label('Environment file on this computer',exact=True).fill('')
                    page.get_by_role('navigation',name='Settings areas').get_by_role('button',name='Editor',exact=False).click()
                    expect(secret).to_have_value(password)
                    pending=[]
                    def hold(route):
                        pending.append(route)
                    page.route('**/api/sandboxes/*/preview',hold)
                    page.get_by_role('button',name='Review all changes',exact=True).click()
                    expect(page.get_by_role('button',name='Preparing review…',exact=True)).to_be_visible()
                    deadline=time.monotonic()+30
                    while not pending:
                        assert time.monotonic()<deadline,'Preview route was not reached'
                        page.wait_for_timeout(20)
                    secret.fill(newer)
                    route=pending.pop()
                    route.fulfill(response=route.fetch())
                    expect(page.get_by_role('alert')).to_contain_text('Your newer edits were kept')
                    expect(secret).to_have_value(newer)
                    page.unroute('**/api/sandboxes/*/preview')
                    page.get_by_role('button',name='Review all changes',exact=True).click()
                    expect(page.get_by_role('heading',name='Review changes',exact=True)).to_be_visible()
                    assert newer not in page.locator('main').inner_text()
                    expect(page.get_by_text('Set a new password',exact=True)).to_be_visible()
                    page.screenshot(path=str(output/'editor-review.png'),full_page=True)
                    lost=[]
                    def lose_reply(route):
                        response=route.fetch()
                        assert response.status == 200, response.text()
                        lost.append(response.json())
                        route.fulfill(status=503,json={'error':'Synthetic lost Apply reply; check the same submission.'})
                    page.route('**/api/sandboxes/*/apply',lose_reply)
                    page.get_by_role('button',name='Apply all changes',exact=True).click()
                    expect(page.get_by_role('alert')).to_contain_text('Synthetic lost Apply reply')
                    assert len(lost)==1
                    page.unroute('**/api/sandboxes/*/apply')
                    with page.expect_response(lambda response:response.url.endswith('/apply')) as reply:
                        page.get_by_role('button',name='Apply all changes',exact=True).click()
                    assert reply.value.status == 200,reply.value.text()
                    job=reply.value.json()
                    assert job['id']==lost[0]['id']
                    jobs.append(job['id'])
                    card=page.locator(f'[data-job-id="{job["id"]}"]')
                    expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain)$'),timeout=30000)
                    app=manager_application.Application(state_root)
                    try:
                        saved=app.job(job['id'])
                        assert saved['status']=='succeeded',saved
                        assert [(step['id'],step['status']) for step in saved['steps']]==[('editor','completed')],saved
                    finally:
                        app.close()
                    prefs=editor_settings.load(state)
                    assert prefs['allow_uploads']
                    assert PasswordHasher().verify(prefs['password_hash'],newer)
                    assert (state/'editor.json').stat().st_mode & 0o777 == 0o600
                    # Password and salted password hash belong only in editor.json.
                    for file in state_root.rglob('*'):
                        if not file.is_file():
                            continue
                        data=file.read_bytes()
                        assert password.encode() not in data and newer.encode() not in data, str(file)
                        if file != state/'editor.json':
                            assert prefs['password_hash'].encode() not in data,str(file)
                    # Discard is explicit about clearing the private field; cancel preserves it.
                    open_settings()
                    page.get_by_label('Editor password',exact=True).select_option('set')
                    secret.fill(password)
                    page.get_by_role('button',name='Discard draft',exact=True).click()
                    expect(page.get_by_role('dialog')).to_contain_text('clears entered credentials')
                    page.get_by_role('button',name='Keep editing',exact=True).click()
                    expect(secret).to_have_value(password)
                    page.get_by_role('button',name='Discard draft',exact=True).click()
                    page.get_by_role('button',name='Discard this draft',exact=True).click()
                    expect(page.get_by_text('No changes',exact=True)).to_be_visible()
                    page.get_by_label('Editor password',exact=True).select_option('set')
                    expect(secret).to_have_value('')
                    page.set_viewport_size({'width':390,'height':844})
                    secret.scroll_into_view_if_needed()
                    expect(secret).to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(output/'editor-narrow.png'),full_page=True)
                    assert sentinel.read_text()=='Keep the project and saved conversation.'
                    assert chat.read_text()=='Keep the saved conversation.'
                    assert not errors,errors
                    assert not external,external
                    report.write_text(json.dumps({'status':'passed','jobs':jobs,'containers_started':0,
                        'external_requests':external,'console_errors':errors,
                        'flows':['real detached credential worker','argon2 private preference','lost Apply reply exact retry',
                                 'private navigation guard','newer password during held preview','metadata-only file picker',
                                 'explicit private discard/cancel','desktop and narrow layout','project/chat preservation']},indent=2)+'\n')
                except BaseException:
                    page.screenshot(path=str(output/'failure.png'),full_page=True)
                    (output/'failure.txt').write_text(page.locator('body').inner_text())
                    raise
                finally:
                    browser.close()
        finally:
            manager.stop(state_root)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    check(parser.parse_args().output.resolve())

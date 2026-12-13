"""Review actual orphan resources and recover exact cleanup submissions in the built manager."""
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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import creation, manager, manager_store, operations, sandbox
from manager_geometry import assert_confirmation_spacing, assert_action_groups, assert_page_width, stub_application_update


def check(output, image):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-cleanup-browser-') as temporary, ExitStack() as stack:
        root = Path(temporary)
        stack.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root/'config'), SANDBOX_REGISTRY_DIR=str(root/'library')))
        state, workspace = root/'state', root/'Project with files to preserve'
        workspace.mkdir()
        (workspace/'keep.txt').write_text('Retain user-authored work')
        operations.save_defaults({'engine':'podman','image_source':'prebuilt','model_providers':{}, 'memory':'4g'})
        suffix=secrets.token_hex(5)
        name, partial, unrelated = 'cleanup-'+suffix, 'partial-'+suffix, 'unrelated-'+suffix
        container, _, _, volume = sandbox.names({'name':name})
        partial_container = sandbox.names({'name':partial})[0]
        def podman(*args, check=True):
            return subprocess.run(['podman',*args],text=True,capture_output=True,check=check)
        def remove_owned():
            for target in (container,partial_container,unrelated): podman('rm','-f',target,check=False)
            for target in (volume,unrelated): podman('volume','rm',target,check=False)
        stack.callback(remove_owned)
        podman('volume','create',volume)
        podman('create','--pull=never','--name',container,'--volume',volume+':/retained',image,'/bin/true')
        podman('volume','create',unrelated)
        podman('create','--pull=never','--name',unrelated,image,'/bin/true')
        podman('create','--pull=never','--name',partial_container,image,'/bin/true')
        path=state/partial
        path.mkdir(parents=True,mode=0o700)
        (path/creation.MARKER).write_text(secrets.token_hex(24))
        (path/'profiles'/'source').mkdir(parents=True)
        (path/'profiles'/'source'/'README.md').write_text('Unfinished native package capture')
        unknown=state/('unknown-'+suffix)
        unknown.mkdir()
        (unknown/'keep.txt').write_text('Unknown state must be retained')
        store=manager_store.Store(state)
        url=manager.start(state)
        stack.callback(manager.stop,state)
        secret='synthetic-private-editor-password'
        results=[]
        with sync_playwright() as driver,driver.chromium.launch() as browser:
            page=browser.new_page(viewport={'width':1440,'height':900})
            page.set_default_timeout(30000)
            errors=[]
            page.on('pageerror',lambda exc:errors.append(str(exc)))
            stub_application_update(page)
            page.goto(url)
            button=lambda label: page.get_by_role('button',name=label,exact=True)
            button('New sandbox').click()
            page.get_by_label('Sandbox name',exact=True).fill(name)
            page.get_by_label('Workspace folder',exact=True).fill(str(workspace))
            page.get_by_role('button', name='Continue to settings', exact=True).click()
            editor=page.locator('details[data-category-id="editor-settings"]')
            if editor.get_attribute('open') is None: editor.locator(':scope > summary').click()
            editor.get_by_label('Require a password',exact=True).check()
            password=editor.get_by_label('New editor password',exact=True)
            password.fill(secret)
            page.get_by_role('button', name='Back', exact=True).click()
            with page.expect_response(lambda r:r.url.endswith('/api/creation/cleanup-review')) as reviewed:
                button('Review name conflicts…').click()
            assert reviewed.value.ok,reviewed.value.text()
            review=reviewed.value.json()
            assert {row['kind'] for row in review['groups']}=={'containers','volumes'},review
            assert review['name']==name
            dialog=page.locator('dialog.cleanup-dialog')
            expect(dialog).to_be_visible()
            def status_in_view(control):
                expect(control).to_be_visible()
                rect, content = control.bounding_box(), dialog.locator('.cleanup-content').bounding_box()
                assert rect and content and rect['width'] > 0 and rect['height'] > 0
                assert rect['y'] >= content['y']-1 and rect['y']+rect['height'] <= content['y']+content['height']+1, 'New operation feedback must be visible inside the dialog scroll viewport'
            for tab in dialog.get_by_role('tab').all():
                tab.click()
                dialog.get_by_role('checkbox').check()
            assert_confirmation_spacing(page, dialog.get_by_label('Type '+name+' to confirm deletion',exact=True))
            dialog.get_by_label('Type '+name+' to confirm deletion',exact=True).fill(name)
            for width in (1440,820,390):
                page.set_viewport_size({'width':width,'height':900})
                assert_page_width(page);assert_action_groups(page)
                page.screenshot(path=str(output/f'conflicts-{width}.png'))
            # Lose the accepted reply, then explicitly retry the exact persisted body.
            submissions=[]
            def lose(route):
                submissions.append(route.request.post_data_json)
                reply=route.fetch()
                assert reply.ok,reply.text()
                route.abort()
            page.route('**/api/creation/cleanup-apply',lose,times=1)
            dialog.get_by_role('button',name='Delete listed resources',exact=True).click()
            expect(dialog.get_by_role('button',name='Retry exact cleanup',exact=True)).to_be_enabled()
            expect(dialog.get_by_role('alert')).to_be_visible()
            for width in (1440,820,390):
                page.set_viewport_size({'width':width,'height':900});assert_action_groups(page);assert_page_width(page)
                status_in_view(dialog.get_by_role('alert'))
                page.screenshot(path=str(output/f'pending-{width}.png'))
            serialized=json.dumps(page.evaluate('() => Object.fromEntries(Object.entries(sessionStorage))'))
            assert secret not in serialized
            expect(password).to_have_value(secret)
            def capture(request):
                if request.url.endswith('/api/creation/cleanup-apply'): submissions.append(request.post_data_json)
            page.on('request',capture)
            dialog.get_by_role('button',name='Retry exact cleanup',exact=True).click()
            expect(dialog.locator('.job-status')).to_contain_text('Completed',timeout=60000)
            assert len(submissions)==2 and submissions[0]==submissions[1],submissions
            job=store.get('jobs',review['id'])
            assert job['status']=='succeeded',job
            assert podman('container','exists',container,check=False).returncode==1
            assert podman('volume','exists',volume,check=False).returncode==1
            assert podman('container','exists',unrelated,check=False).returncode==0
            assert podman('volume','exists',unrelated,check=False).returncode==0
            assert not (state/name).exists(),'Cleanup must never create the draft automatically'
            assert (workspace/'keep.txt').read_text()=='Retain user-authored work'
            for width in (1440,820,390):
                page.set_viewport_size({'width':width,'height':900});assert_page_width(page);assert_action_groups(page)
                status_in_view(dialog.locator('.job-status'))
                page.screenshot(path=str(output/f'completed-{width}.png'))
            dialog.get_by_role('button',name='Return to draft',exact=True).click()
            expect(password).to_have_value(secret)
            expect(page.get_by_label('Sandbox name',exact=True)).to_have_value(name)
            results.append('Actual native conflict deletion preserved private form, workspace, unrelated resources and draft')
            # Leave only after the explicit private-value dialog; no cleanup navigation consumes buffers.
            page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Sandboxes',exact=True).click()
            page.get_by_role('dialog').get_by_role('button',name='Leave without passwords',exact=True).click()
            row=page.get_by_role('row').filter(has=page.get_by_role('cell',name=partial,exact=True))
            expect(row).to_be_visible()
            expect(row).to_contain_text('Not configured')
            row.get_by_role('button',name=re.compile('More|Actions')).click()
            page.get_by_role('menuitem',name='Delete incomplete creation…',exact=True).click()
            expect(dialog.get_by_role('heading',name='Delete incomplete creation',exact=True)).to_be_visible()
            dialog.press('Escape')
            expect(dialog).not_to_be_visible()
            expect(row.get_by_role('button',name='More actions for '+partial,exact=True)).to_be_focused()
            row.get_by_role('button',name='More actions for '+partial,exact=True).click()
            page.get_by_role('menuitem',name='Delete incomplete creation…',exact=True).click()
            expect(dialog.get_by_role('heading',name='Delete incomplete creation',exact=True)).to_be_visible()
            assert_confirmation_spacing(page, dialog.get_by_label('Type '+partial+' to confirm deletion',exact=True))
            dialog.get_by_label('Type '+partial+' to confirm deletion',exact=True).fill(partial)
            # Lose the response and reload. Recovery must remain possible after state deletion.
            def lose_partial(route):
                reply=route.fetch();assert reply.ok,reply.text();route.abort()
            page.route('**/api/sandboxes/*/incomplete-cleanup-apply',lose_partial,times=1)
            dialog.get_by_role('button',name='Delete incomplete creation',exact=True).click()
            expect(dialog.get_by_role('button',name='Retry exact cleanup',exact=True)).to_be_enabled()
            page.reload()
            receipt=page.get_by_role('region',name='Unconfirmed cleanup submissions')
            expect(receipt).to_be_visible()
            receipt.get_by_role('button',name='Check cleanup',exact=True).click()
            expect(dialog.get_by_role('button',name='Retry exact cleanup',exact=True)).to_be_enabled()
            dialog.get_by_role('button',name='Retry exact cleanup',exact=True).click()
            expect(dialog.locator('.job-status')).to_contain_text('Completed',timeout=60000)
            assert not path.exists()
            assert podman('container','exists',partial_container,check=False).returncode==0,'Partial-state cleanup must never delete container resources'
            assert (unknown/'keep.txt').read_text()=='Unknown state must be retained'
            assert podman('container','exists',unrelated,check=False).returncode==0
            results.append('Cold browser recovery reused exact partial cleanup job after state removal; unknown state retained')
            assert secret not in json.dumps({kind:store.list(kind) for kind in ('drafts','reviews','jobs')})
            assert not errors,errors
            (output/'result.json').write_text(json.dumps({'checks':results,'job':job['status'],'private_buffers_preserved':True},indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--image',required=True,help='An already cached image with /bin/true; never pulled')
    args=parser.parse_args()
    check(args.output,args.image)

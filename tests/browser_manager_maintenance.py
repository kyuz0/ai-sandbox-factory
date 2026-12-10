"""Exercise packaged maintenance with a disposable Pi sandbox, cached images and editor archive."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import (browser_editor, container_updates, editor_settings, image_sources, manager,
                                manager_store, operation_locks, operations, profile_runtime, sandbox)
from ai_sandbox_factory.sandbox_options import write_json
from browser_manager_runtime import engine
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update


def check(image, archive, output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    engine('image', 'exists', image)
    with tempfile.TemporaryDirectory(prefix='factory-maintenance-') as temp, ExitStack() as resources:
        root = Path(temp)
        resources.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root/'config'), SANDBOX_REGISTRY_DIR=str(root/'library')))
        state_root, workspace = root/'state root', root/'workspace'
        workspace.mkdir()
        sentinel = workspace/'keep.txt'
        sentinel.write_text('Keep the project.')
        name = 'manager-maint-' + secrets.token_hex(5)
        state = state_root/name
        service = operations.Service(state_root)
        resources.callback(service.close)
        def idle():
            deadline = time.monotonic() + 60
            while operation_locks.in_use(name):
                assert time.monotonic() < deadline, 'The worker retained lifecycle ownership after completion'
                time.sleep(.05)
        def cleanup():
            if (state/'config.json').exists():
                idle()
                service.run(['delete', name], lambda _: None)
        resources.callback(cleanup)
        service.run(['create', name, '--workspace', str(workspace), '--profile', 'base', '--engine', 'podman',
                     '--network', 'allowlist', '--no-browser', '--editor', 'cli', '--json'], lambda _: None)
        cfg = service.config(name)
        gateway_recipe = image_sources.recipe(cfg, 'gateway')
        platform = image_sources._platform('podman', cfg.get('podman_connection'))
        reference = image_sources.index()[gateway_recipe][platform]
        image_id = engine('image', 'inspect', '--format', '{{.Id}}', reference)
        cfg['image_source'] = 'prebuilt'
        cfg['image_refs'] = {'workspace': image, 'gateway': reference}
        cfg['image_artifacts'] = [{'role':'gateway', 'recipe':'synthetic-previous-recipe',
            'platform':platform, 'image_id':image_id, 'reference':reference, 'source':'prebuilt'}]
        # Create genuine applied build metadata for our container. Only the
        # gateway's previous recipe differs from the current installed recipe.
        with profile_runtime.recording(cfg, state):
            pass
        write_json(state/'config.json', cfg)
        cache = state_root/'.browser-editor-downloads'
        cache.mkdir(exist_ok=True)
        arch = engine('image', 'inspect', '--format', '{{.Architecture}}', image)
        archive_name = browser_editor.release({'amd64':'x86_64', 'arm64':'aarch64'}[arch])[0]
        (cache/archive_name).symlink_to(archive.resolve(strict=True))
        service.run(['up', name], lambda _: None)
        cfg = service.config(name)
        workspace_name, gateway_name = sandbox.names(cfg)[:2]
        old_workspace = sandbox.inspect(cfg, workspace_name)
        gateway = sandbox.inspect(cfg, gateway_name)
        plan = container_updates.plan(cfg, state)
        assert plan['status'] == 'available' and plan['roles'] == ['gateway'], plan
        secret = 'synthetic-private-transport'
        example = 'disabled-' + 'long-local-server-name-'*4
        config = {'mcpServers':{server:{'enabled':False, 'command':'/bin/false','args':[secret]} for server in (example,'local-server-b')}}
        engine('exec', workspace_name, 'sh', '-c', 'mkdir -p /home/node/.pi/agent && printf keep-private >/home/node/maintenance-marker')
        engine('exec','-i',workspace_name,'sh','-c','cat > /home/node/.pi/agent/mcp.json', input=json.dumps(config))
        store = manager_store.Store(state_root)
        instance = manager_store.sandbox_instance(state, create=True)
        draft = store.save_draft(secrets.token_hex(16), name=name, instance=instance, revision=0,
                                 sections=[{'section':'resources','values':{'memory':'6g'}}])
        url = manager.start(state_root)
        resources.callback(manager.stop,state_root)
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            context = browser.new_context(viewport={'width':1440,'height':1000}, permissions=['clipboard-read','clipboard-write'])
            page = context.new_page()
            errors, noisy, jobs = [], [], []
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.on('console', lambda msg: noisy.append(msg.text) if msg.type == 'error' else None)
            stub_application_update(page)
            page.goto(url)
            expect(page).to_have_title('AI Sandbox Factory')
            nav = page.get_by_role('navigation', name='Main navigation')
            panel = page.get_by_role('tabpanel')
            def maintenance(*, retry=False):
                nav.get_by_role('button',name='Sandboxes',exact=True).click()
                row = page.get_by_role('row').filter(has=page.get_by_text(name,exact=True))
                row.get_by_label(f'More actions for {name}',exact=True).click()
                page.get_by_role('menuitem',name='Troubleshooting',exact=True).click()
                tab = page.get_by_role('tab',name='Containers',exact=True)
                if retry:
                    page.route('**/maintenance', lambda route: route.fulfill(status=503, json={'error':'Fixture interrupted the status read.'}), times=1)
                tab.focus(); tab.press('End'); page.keyboard.press('Enter')
                expect(page.get_by_role('tab',name='Maintenance',exact=True)).to_have_attribute('aria-selected','true')
                if retry:
                    expect(panel.get_by_role('alert')).to_contain_text('interrupted the status read')
                    panel.get_by_role('button', name='Retry maintenance').click()
                expect(panel.get_by_role('heading',name='Clients and shell')).to_be_visible()
            def success(action, *, lose_reply=False, timeout=240000):
                apply = page.get_by_role('button',name=action,exact=True)
                if lose_reply:
                    def interrupted(route):
                        response = route.fetch()
                        assert response.status == 200, response.text()
                        jobs.append(response.json()['id'])
                        route.fulfill(status=503,json={'error':'Fixture lost the admission reply.'})
                    page.route('**/lifecycle-apply',interrupted,times=1)
                    apply.click()
                    expect(page.get_by_role('alert')).to_contain_text('lost the admission reply')
                    apply = page.get_by_role('button',name='Retry same submission')
                with page.expect_response(lambda r: r.url.endswith('/lifecycle-apply')) as admission:
                    apply.click()
                assert admission.value.status == 200, admission.value.text()
                ident = admission.value.json()['id']
                if lose_reply:
                    assert jobs[-1] == ident
                else:
                    jobs.append(ident)
                card = page.locator(f'[data-job-id="{ident}"]')
                expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain|cancelled)$'), timeout=timeout)
                terminal = store.get('jobs',ident)
                assert terminal['status'] == 'succeeded', terminal.get('error')
                idle()
                return terminal
            try:
                row = page.get_by_role('row').filter(has=page.get_by_text(name,exact=True))
                trigger = row.get_by_role('button', name='Open', exact=True)
                paths = []
                def received(request):
                    paths.append(request.url.rsplit('/',1)[-1])
                page.on('request', received)
                with page.expect_response(lambda r: r.url.endswith('/terminal-handoff')) as handoff:
                    trigger.click()
                assert handoff.value.status == 200, handoff.value.text()
                saved = handoff.value.json()
                assert (saved['action'], saved['instance'], saved['name']) == ('saved-cli', instance, name)
                modal = page.get_by_role('dialog')
                expect(modal.locator('pre')).to_have_text(saved['command'])
                assert shlex.split(saved['command'])[-6:] == ['--state-dir', str(state_root), 'open', name, '--editor', 'cli']
                page.keyboard.press('Escape')
                expect(trigger).to_be_focused()
                page.remove_listener('request', received)
                assert len(context.pages) == 1 and not store.list('jobs')
                assert 'lifecycle-review' not in paths and 'lifecycle-apply' not in paths
                maintenance(retry=True)
                for width in (1440,820,390):
                    page.set_viewport_size({'width':width,'height':900})
                    assert_page_width(page)
                    assert_action_groups(page)
                    tab = page.get_by_role('tab', name='Maintenance', exact=True)
                    assert tab.evaluate('''el => {
                        const rect = el.getBoundingClientRect(), parent = el.parentElement.getBoundingClientRect();
                        return rect.width > 0 && rect.height > 0 && rect.left >= parent.left - 1 && rect.right <= parent.right + 1;
                    }'''), 'Selected maintenance tab is clipped'
                    groups = page.locator('.maintenance-buttons')
                    for group in groups.all():
                        assert group.evaluate('''el => {
                          const area=el.getBoundingClientRect(), boxes=[...el.querySelectorAll('button')].map(b=>b.getBoundingClientRect());
                          return boxes.every((b,i)=>b.width>0 && b.height>0 && b.left>=area.left-1 && b.right<=area.right+1 && boxes.slice(i+1).every(c=>b.right<=c.left+1 || c.right<=b.left+1 || b.bottom<=c.top+1 || c.bottom<=b.top+1));
                        }'''), 'Maintenance actions overlap or spill outside their group'
                    page.screenshot(path=str(output/f'maintenance-{width}.png'),full_page=True)
                for action, suffix in [('Container shell',['shell',name]),('Open agent CLI',['open',name,'--editor','cli'])]:
                    trigger=panel.get_by_role('button',name=action,exact=True)
                    trigger.focus(); trigger.press('Enter')
                    modal=page.get_by_role('dialog')
                    command=modal.locator('pre')
                    expect(command).to_be_visible()
                    text=command.inner_text()
                    assert shlex.split(text.split(' && ')[-1])[-len(suffix)-2:]==['--state-dir',str(state_root),*suffix]
                    modal.get_by_role('button',name='Copy command').click()
                    expect(modal.get_by_role('status')).to_have_text('Command copied.')
                    assert page.evaluate('navigator.clipboard.readText()') == text
                    modal.get_by_role('button',name='Check sandbox status').click()
                    expect(modal.get_by_role('status')).to_contain_text('Sandbox is running.')
                    assert_page_width(page)
                    page.keyboard.press('Escape'); expect(trigger).to_be_focused()
                disclosure=panel.get_by_text('Pi MCP connections',exact=True)
                disclosure.click()
                page.route('**/mcp-list', lambda route: route.fulfill(status=409, json={'error':'Fixture interrupted the Pi connection check.'}), times=1)
                panel.get_by_role('button',name='Check connections').click()
                expect(panel.get_by_role('alert')).to_contain_text('interrupted the Pi connection check')
                with page.expect_response(lambda r: r.url.endswith('/mcp-list')) as listed:
                    panel.get_by_role('button',name='Check connections').click()
                assert listed.value.status == 200, listed.value.text()
                assert listed.value.json()['container_id']==old_workspace['Id']
                assert secret not in listed.value.text()
                expect(panel.get_by_role('status')).to_contain_text(example+': disabled (0 tools)')
                expect(panel.get_by_role('status')).to_contain_text('local-server-b: disabled (0 tools)')
                assert_page_width(page)
                # Invalidate the rebuild review after it has reached the browser.
                panel.get_by_role('button',name='Update sources and recreate').click()
                expect(page.get_by_role('heading',name='What will happen')).to_be_visible()
                rules=state/'allowlist.txt'
                previous=rules.read_bytes()
                try:
                    rules.write_bytes(previous+b'\nexample.test:443\n')
                    page.get_by_role('button',name='Update sources and recreate',exact=True).click()
                    expect(page.get_by_role('alert')).to_contain_text('changed after review')
                    assert not store.list('jobs')
                finally:
                    rules.write_bytes(previous)
                page.get_by_role('button',name='Review current state').click()
                expect(page.get_by_role('button',name='Update sources and recreate',exact=True)).to_be_enabled()
                maintenance()
                panel.get_by_role('button',name='Review container updates').click()
                expect(page.get_by_role('heading',name='What will happen')).to_be_visible()
                expect(page.get_by_text('Only the listed Factory helper containers restart.',exact=True)).to_be_visible()
                assert_action_groups(page); assert_page_width(page)
                success('Update containers',lose_reply=True)
                assert sandbox.inspect(cfg,gateway_name)['Id'] != gateway['Id']
                assert sandbox.inspect(cfg,workspace_name)['State']['StartedAt'] == old_workspace['State']['StartedAt']
                maintenance()
                expect(panel.get_by_role('button',name='Review container updates')).to_have_count(0)
                previous_jobs = len(store.list('jobs'))
                with page.expect_popup() as opened, page.expect_response(lambda r: r.url.endswith('/editor-link'),timeout=240000) as link:
                    panel.get_by_role('button',name='Open with browser editor').click()
                assert link.value.status == 200, link.value.text()
                destination = link.value.json()['url'].split('#')[0]
                opened.value.wait_for_url(lambda u: str(u).split('#')[0] == destination,timeout=45000)
                assert opened.value.evaluate('window.opener === null')
                opened.value.close()
                expect(panel.get_by_role('heading',name='Clients and shell')).to_be_visible()
                assert len(store.list('jobs')) == previous_jobs + 1
                completed = [j for j in store.list('jobs') if j.get('editor_ready')]
                assert len(completed) == 1 and completed[0]['status'] == 'succeeded'
                jobs.append(completed[0]['id'])
                idle()
                assert editor_settings.load(state)['mode']=='pi'
                assert browser_editor.runtime(state)['container']==old_workspace['Id']
                panel.get_by_role('button',name='Stop browser editor').click()
                success('Stop browser editor')
                assert browser_editor.runtime(state) is None
                assert sandbox.inspect(cfg,workspace_name)['Id']==old_workspace['Id']
                assert engine('exec',workspace_name,'cat','/home/node/maintenance-marker')=='keep-private'
                service.run(['down', name], lambda _: None)
                before_rebuild = sandbox.inspect(cfg, workspace_name)
                assert before_rebuild['Id'] == old_workspace['Id'] and not before_rebuild['State']['Running']
                maintenance()
                panel.get_by_role('button', name='Update sources and recreate').click()
                expect(page.get_by_role('heading', name='What will happen')).to_be_visible()
                rebuilt = success('Update sources and recreate', timeout=900000)
                assert [(step['id'], step['status']) for step in rebuilt['steps']] == [('lifecycle', 'completed')]
                final = service.config(name)
                replaced = sandbox.inspect(final, workspace_name)
                assert replaced['Id'] != old_workspace['Id'] and not replaced['State']['Running']
                assert replaced['Image'].removeprefix('sha256:') == final['image_refs']['workspace'].removeprefix('sha256:')
                assert not sandbox.inspect(final, gateway_name)['State']['Running']
                assert final['model_providers'] == cfg['model_providers']
                assert manager_store.sandbox_instance(state) == instance
                assert editor_settings.load(state)['mode'] == 'pi'
                # Explicitly start the already-verified stopped replacement to
                # read the workspace and its private volume through the actual client.
                service.run(['up', name], lambda _: None)
                assert sandbox.inspect(final, workspace_name)['Id'] == replaced['Id']
                assert engine('exec',workspace_name,'cat','/home/node/maintenance-marker') == 'keep-private'
                assert engine('exec',workspace_name,'cat','/workspace/keep.txt') == 'Keep the project.'
                assert sentinel.read_text()=='Keep the project.'
                assert store.get('drafts',draft['id'])==draft
                assert len(store.list('jobs'))==len(jobs)==4
                assert not errors, errors
                assert not [s for s in noisy if '409' not in s and '503' not in s], noisy
                report.write_text(json.dumps({'jobs':4,'selective_gateway':True,'open_and_stop_editor':True,'rebuild_stopped_workspace':True,
                    'saved_cli_open':True,'terminal_commands':2,'mcp_connections':2,'widths':[1440,820,390],'console_errors':errors},indent=2))
            except BaseException:
                (output/'failure-dom.txt').write_text(page.locator('body').inner_text())
                (output/'failure-jobs.json').write_text(json.dumps([{'title':j['title'],'status':j['status'],'error':j.get('error')} for j in store.list('jobs')],indent=2))
                page.screenshot(path=str(output/'failure.png'),full_page=True)
                raise
            finally:
                browser.close()


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image',required=True,help='Prepared local Pi workspace image')
    parser.add_argument('--editor-archive',required=True,type=Path,help='Local code-server archive matching the installed Factory version')
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    check(args.image,args.editor_archive,args.output.resolve())

"""Exercise native cross-agent chat copy through the shipped browser entry point."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_store, operations, sandbox, session_transfer
from browser_manager_runtime import engine
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update


def check(image, output, *, render_only=False):
    output.mkdir(parents=True, exist_ok=True)
    engine('image', 'exists', image)
    with tempfile.TemporaryDirectory(prefix='factory-web-chat-copy-') as temporary, ExitStack() as resources:
        root = Path(temporary)
        resources.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'library')))
        state = root / 'state'
        service = operations.Service(state)
        resources.callback(service.close)
        names, configs, before = {}, {}, {}
        for agent in ('pi', 'codex'):
            name = 'web-chat-' + agent + '-' + secrets.token_hex(5)
            workspace = root / agent
            workspace.mkdir()
            (workspace / 'keep.txt').write_text('Keep the original project.')
            service.run(['create', name, '--primary-agent', agent, '--primary-auth', 'login', '--workspace', str(workspace), '--profile', 'base',
                         '--engine', 'podman', '--network', 'allowlist', '--no-browser', '--editor', 'cli', '--json'], lambda _: None)
            config = service.config(name)
            container, _, _, volume = sandbox.names(config)
            engine('volume', 'create', '--label', f'{sandbox.LABEL}={name}', volume)
            resources.callback(engine, 'volume', 'rm', '-f', volume)
            engine('create', '--name', container, '--pull=never', '--network=none', '--label', f'{sandbox.LABEL}={name}',
                   '--userns=keep-id:uid=1000,gid=1000', '-v', volume + ':/home/node', '--entrypoint=/bin/true', image)
            resources.callback(engine, 'rm', '-f', '--ignore', container)
            names[agent], configs[agent], before[agent] = name, config, sandbox.inspect(config, container)['Id']
        source_volume = sandbox.names(configs['pi'])[3]
        payload = []
        titles = [f'Synthetic conversation {index:02}' for index in range(28)]
        titles[-1] += ' · ' + 'A detailed selection title ' * 5
        titles[-1] = titles[-1].rstrip()
        for index in range(28):
            payload.append([
                {'type':'session','version':3,'id':str(uuid4()),'cwd':'/workspace','timestamp':'2026-12-10T12:00:00Z'},
                {'type':'session_info','id':'n1','parentId':None,'timestamp':'2026-12-10T12:00:00Z','name':titles[index]},
                {'type':'message','id':'u1','parentId':'n1','timestamp':'2026-12-10T12:00:01Z',
                 'message':{'role':'user','content':[{'type':'text','text':f'Synthetic conversation {index:02} user message'}],'timestamp':1796904001000}},
                {'type':'message','id':'a1','parentId':'u1','timestamp':'2026-12-10T12:00:02Z',
                 'message':{'role':'assistant','content':[{'type':'text','text':'Earlier synthetic answer'}],
                            'api':'openai-responses','provider':'fixture','model':'fixture-model','stopReason':'stop','timestamp':1796904002000}}])
        engine('run', '--rm', '-i', '--network=none', '--userns=keep-id:uid=1000,gid=1000', '--security-opt=label=disable',
               '-v', source_volume + ':/home/node', '--entrypoint=python3', image, '-c',
               'from pathlib import Path;import json,sys;rows=json.load(sys.stdin);p=Path("/home/node/.pi/agent/sessions/--workspace--");p.mkdir(parents=True,exist_ok=True);'
               '[(p/f"chat-{i:02}.jsonl").write_text("".join(json.dumps(row)+"\\n" for row in chat)) for i,chat in enumerate(rows)]', input=json.dumps(payload))
        store = manager_store.Store(state)
        url = manager.start(state)
        resources.callback(manager.stop, state)
        with sync_playwright() as driver, driver.chromium.launch() as browser:
            page = browser.new_page(viewport={'width':1440,'height':900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            stub_application_update(page)
            page.goto(url)
            expect(page).to_have_title('AI Sandbox Factory')
            def open_view():
                page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Sandboxes',exact=True).click()
                row = page.get_by_role('row').filter(has=page.get_by_text(names['pi'],exact=True))
                row.get_by_label(f'More actions for {names["pi"]}',exact=True).press('Enter')
                action = page.get_by_role('menuitem',name='Continue in another sandbox',exact=True)
                expect(action).to_be_visible()
                action.focus(); action.press('Enter')
                expect(page.get_by_role('heading',name='Continue in another sandbox',exact=True)).to_be_visible()
            page.route('**/chat-copy/metadata',lambda route: route.fulfill(status=503,json={'error':'Synthetic metadata read failure'}),times=1)
            open_view()
            expect(page.get_by_role('alert')).to_contain_text('Synthetic metadata read failure')
            expect(page.get_by_role('button',name='Read saved chats',exact=True)).to_be_disabled()
            page.get_by_role('button',name='Reload chat copy',exact=True).click()
            page.get_by_role('button',name='Read saved chats',exact=True).click()
            table = page.get_by_role('table',name='saved chats',exact=True)
            expect(table.get_by_role('row')).to_have_count(26,timeout=90000)
            for row in table.locator('tbody tr').all()[:8]:
                box = row.bounding_box()
                assert box and box['width'] > 0 and 48 <= box['height'] <= 56, box
            page.get_by_role('button',name='Next page',exact=True).click()
            expect(table.get_by_role('row')).to_have_count(4)
            page.get_by_label('Search saved chats',exact=True).fill('chat-27.jsonl')
            expect(table.get_by_role('row')).to_have_count(2)
            selected = table.get_by_role('row').nth(1)
            selected.get_by_role('button',name='Select',exact=True).press('Enter')
            expect(selected.get_by_role('button',name='Selected',exact=True)).to_be_visible()
            details = selected.get_by_role('button',name=titles[-1] + ', view details',exact=True)
            expect(details).to_be_visible()
            details.press('Enter')
            dialog = page.get_by_role('dialog')
            expect(dialog).to_contain_text('sessions/--workspace--/chat-27.jsonl')
            dialog.press('Escape')
            expect(details).to_be_focused()
            target = page.get_by_role('combobox',name='Destination sandbox',exact=True)
            target.select_option(names['codex'])
            target.select_option('')
            expect(page.get_by_role('button',name='Preview copy',exact=True)).to_be_disabled()
            target.select_option(names['codex'])
            for width in (1440,820,390):
                page.set_viewport_size({'width':width,'height':900})
                assert_page_width(page); assert_action_groups(page)
                last_control = page.locator('summary').filter(has_text='Saved chat selections')
                expect(last_control).to_be_visible()
                page.evaluate("() => window.scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'})")
                assert last_control.evaluate('''node => {
                    const control = node.getBoundingClientRect();
                    const footer = node.closest('.settings-page').querySelector('.draft-footer').getBoundingClientRect();
                    return control.width > 0 && control.height > 0 && footer.height > 0 &&
                        control.top >= 0 && control.bottom <= footer.top - 4;
                }'''), width
                if width == 1440:
                    assert selected.bounding_box()['height'] <= 56, selected.bounding_box()
                page.screenshot(path=str(output/f'chat-selection-{width}.png'))
            page.get_by_role('button',name='Back',exact=True).click()
            open_view()
            drafts = page.locator('details').filter(has=page.get_by_text('Saved chat selections',exact=False)).last
            drafts.locator('summary').press('Enter')
            drafts.get_by_role('button',name='Resume',exact=True).click()
            expect(page.get_by_role('combobox',name='Destination sandbox',exact=True)).to_have_value(names['codex'])
            page.get_by_role('button',name='Preview copy',exact=True).click()
            expect(page.get_by_role('heading',name='Review chat copy',exact=True)).to_be_visible(timeout=90000)
            expect(page.locator('.chat-copy-title')).to_have_text(titles[-1])
            conversation = page.locator('details').filter(has=page.get_by_text('Conversation details',exact=True))
            conversation.locator('summary').press('Enter')
            expect(conversation).to_contain_text('sessions/--workspace--/chat-27.jsonl')
            expect(conversation).to_contain_text(titles[-1])
            conversation.locator('summary').press('Enter')
            review = store.list('reviews')[0]
            assert review['kind']=='chat-copy',review['kind']
            assert review['plan']['request']['expected_preferences']=={'model_provider':'openai','model':None}
            for width in (1440,820,390):
                page.set_viewport_size({'width':width,'height':900})
                assert_page_width(page); assert_action_groups(page)
                page.screenshot(path=str(output/f'chat-review-{width}.png'))
            if render_only:
                assert not errors, errors
                (output/'result.json').write_text(json.dumps({'status':'passed','mode':'render-only',
                    'chats':28,'native_jobs':0,'viewports':[1440,820,390]},indent=2)+'\n')
                return
            def lose_reply(route):
                route.fetch(timeout=90000)
                route.abort('failed')
            page.route('**/chat-copy/apply',lose_reply,times=1)
            page.get_by_role('button',name='Copy chat',exact=True).click()
            expect(page.get_by_role('button',name='Check chat copy submission',exact=True)).to_be_visible()
            expect(page.get_by_role('alert')).to_be_visible()
            page.reload(); open_view()
            page.get_by_role('button',name='Check chat copy submission',exact=True).click()
            row = page.locator(f'[data-job-id="{review["id"]}"]')
            expect(row).to_contain_text('Completed',timeout=90000)
            assert len([job for job in store.list('jobs') if job.get('kind')=='chat-copy'])==1
            result = engine('run','--rm','--network=none','--userns=keep-id:uid=1000,gid=1000','--security-opt=label=disable',
                            '-v',sandbox.names(configs['codex'])[3]+':/home/node:ro','--entrypoint=python3',image,'-c',
                            'from pathlib import Path;import json;p=Path("/home/node/.codex/sessions");files=list(p.rglob("*.jsonl"));'
                            'assert len(files)==1,files;text=files[0].read_text();assert "Synthetic conversation 27" in text;assert "Earlier synthetic answer" in text;print("native codex transcript verified")')
            assert result=='native codex transcript verified',result
            for agent, config in configs.items():
                current=sandbox.inspect(config,sandbox.names(config)[0])
                assert current['Id']==before[agent] and current['State']['Status']=='created'
                assert (Path(config['workspace'])/'keep.txt').read_text()=='Keep the original project.'
            assert not errors,errors
    (output/'result.json').write_text(json.dumps({'status':'passed','chats':28,'native_jobs':1,'viewports':[1440,820,390]},indent=2)+'\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image',required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--render-only',action='store_true',help='Check selection and review layout without copying into the destination')
    args=parser.parse_args()
    check(args.image,args.output.resolve(),render_only=args.render_only)

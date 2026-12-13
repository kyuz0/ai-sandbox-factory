"""Rendered request reviews through the production authenticated host routes.

Uses a synthetic editor and receiver ledger; container effects have separate gates.
"""
import argparse
import asyncio
import copy
from contextlib import AsyncExitStack
import hashlib
import json
from pathlib import Path
import secrets
import sys
import tempfile
import time
from unittest.mock import patch
from threading import Event
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright, expect
from ai_sandbox_factory import browser_shell, operations, request_access, settings_controls, settings_jobs, settings_requests, system_packages
from ai_sandbox_factory.connectors.companion.request_broker import Receiver
from ai_sandbox_factory.connectors.companion.request_store import Store
from browser_geometry import optional_boxes, visible_box_async
from ai_sandbox_factory.containers.dev.shared import request_contract as contract
from ai_sandbox_factory.sandbox_options import options, write_json


async def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-browser-requests-') as temporary:
        async with AsyncExitStack() as cleanup:
            root = Path(temporary); state = root / 'project-development'; state.mkdir()
            locks = root / 'locks'; locks.mkdir()
            config = {'name': state.name, 'engine': 'podman', 'network': 'allowlist', 'memory': '8g',
                      'primary_agent': 'pi', 'model_providers': [], 'options': options()}
            write_json(state / 'config.json', config)
            (state / 'allowlist.txt').write_text('existing.example:443\n')
            instance, token = secrets.token_hex(16), secrets.token_urlsafe(32)
            request_access._write(request_access.directory(state) / 'enrollment.json', {
                'version':1, 'name':state.name, 'root':request_access.identity(config, root),
                'instance':instance, 'token':token})
            store = Store(root / 'requests.sqlite'); receiver = Receiver(store)
            cleanup.callback(store.close)
            store.register(instance, hashlib.sha256(token.encode()).hexdigest(), list(contract.INTENTS))
            editor_loads = [0]; editor_revision = ["initial-editor"]; editor_available = [True]
            async def editor(reader, writer):
                try:
                    head = await reader.readuntil(b'\r\n\r\n')
                    if head.startswith(b'GET / HTTP/'): editor_loads[0] += 1
                    body = b'<html><head><title>Synthetic workspace</title></head><body style="margin:0;background:#1e1e1e;color:#ddd;font:14px monospace"><div style="padding:14px;border-bottom:1px solid #444">Workspace - main.py</div><pre>def main():\n    print("Hello")</pre></body></html>'
                    writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: '+str(len(body)).encode()+b'\r\nConnection: close\r\n\r\n'+body)
                    await writer.drain()
                finally:
                    writer.close(); await writer.wait_closed()
            async def close_server(server, shell=None):
                server.close(); await server.wait_closed()
                if shell:
                    await asyncio.gather(*list(shell.tasks), return_exceptions=True)
            editor_server = await asyncio.start_server(editor, '127.0.0.1', 0)
            cleanup.push_async_callback(close_server, editor_server)
            editor_url = f'http://127.0.0.1:{editor_server.sockets[0].getsockname()[1]}'
            write_json(state / 'browser-editor-runtime.json', {'url':editor_url})
            shell = browser_shell.Shell(state)
            cleanup.callback(shell.request_service.close)
            notice_override = [None]
            snapshot_gate = [None]
            async def snapshot():
                if snapshot_gate[0]:
                    entered,release=snapshot_gate[0]
                    entered.set()
                    await release.wait()
                value = store.get(instance)
                if value and value['state'] == 'applying' and job[0] and job[0]['status'] != 'running':
                    await asyncio.to_thread(settings_requests.Requests(shell.request_service).show, state.name, value['id'])
                    value = store.get(instance)
                return {'name':state.name,'network':'allowlist','controls':settings_controls.describe(config,state),
                        'editor':editor_url if editor_available[0] else None,'editor_revision':editor_revision[0] if editor_available[0] else None,'job':job[0], 'settings_request':notice_override[0] or settings_requests.presentation(store.public(value))}
            shell.snapshot = snapshot
            job = [None]; launches = []
            def start(location, plan, **kw):
                launches.append(copy.deepcopy(plan))
                job[0] = {'id':kw['identifier'], 'request_id':kw['request_binding']['id'], 'title':'Settings request',
                          'status':'running', 'effect':plan['runtime_effect']}
                return job[0]
            server = await asyncio.start_server(shell.handle,'127.0.0.1',0)
            cleanup.push_async_callback(close_server, server, shell)
            shell.url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
            submitted = {'version':1,'intent':{'type':contract.DESTINATIONS,'destinations':[{'host':'docs.python.org','port':443}]},
                         'reason':'Read the Python API documentation needed for this task. <img src=x onerror=alert(1)>'}
            with patch.object(request_access, 'control', side_effect=lambda config,root,value,**kw:receiver.control(value)), \
                 patch.object(settings_jobs, 'start_job', side_effect=start), \
                 patch.object(system_packages, 'repository_destinations', autospec=True,
                              return_value=[{'host':'existing.example','port':443}]), \
                 patch.object(operations.operation_locks, 'private_runtime_dir', return_value=locks):
                async with async_playwright() as p:
                    browser = await p.chromium.launch()
                    page = await browser.new_page(viewport={'width':1440,'height':900})
                    errors = []; page.on('pageerror', lambda error:errors.append(str(error)))
                    console = []
                    page.on('console', lambda message: console.append((message.type, message.text, message.location.get('url','')))
                            if message.type in ('warning','error') else None)
                    page.on('dialog', lambda dialog: asyncio.create_task(dialog.dismiss()))
                    async def geometry():
                        width,height = await page.evaluate('[innerWidth,innerHeight]')
                        assert await page.locator('#editor').bounding_box() == {'x':0,'y':0,'width':width,'height':height}
                        assert await page.evaluate('[document.scrollingElement.scrollWidth,document.scrollingElement.scrollHeight]') == [width,height]
                    async def shot(name):
                        await page.screenshot(path=str(output / (name+'.png')))
                        await geometry()
                        for selector, bounds in (await optional_boxes(page, ['#cancel','#request-approve','#request-reject'])).items():
                            if bounds is not None:
                                identifier = selector.removeprefix('#')
                                assert bounds['width'] > 0 and bounds['x'] >= 0 and bounds['x']+bounds['width'] <= page.viewport_size['width'], (identifier,bounds)
                                assert bounds['y']+bounds['height'] <= page.viewport_size['height'], (identifier,bounds)
                    try:
                        await page.goto(shell.pair())
                        await expect(page.locator('#handle')).to_be_visible()
                        await expect(page).to_have_title(state.name + ' · Factory')
                        await expect(page.locator('#request-alert')).to_be_hidden()
                        await geometry()
                        initial_focus = await page.evaluate('document.activeElement.tagName')
                        store.submit(instance, submitted)
                        await expect(page.locator('#request-alert')).to_be_visible()
                        assert await page.evaluate('document.activeElement.tagName') == initial_focus
                        await expect(page.locator('#drawer')).to_be_hidden()
                        await expect(page.locator('#request-alert')).to_have_accessible_name('Settings request · Awaiting review. Open details.')
                        for width,height in ((1440,900),(390,844),(320,640)):
                            await page.set_viewport_size({'width':width,'height':height})
                            bell = page.locator('#request-alert')
                            box = await visible_box_async(bell)
                            assert box['width'] >= 28 and box['height'] >= 28, box
                            assert box['y'] == 0, box
                            icon = await visible_box_async(bell.locator('svg'))
                            assert icon['width'] == 18 and icon['height'] == 18, icon
                            assert await page.locator('#request-dot').count() == 0
                            await expect(page.locator('#request-alert-label')).to_have_text('Request')
                            before_hover = await bell.evaluate('(node) => getComputedStyle(node).backgroundColor')
                            await bell.hover()
                            await expect(bell).not_to_have_css('background-color',before_hover)
                            await expect(page.locator('#toolbar')).to_be_hidden()
                            await expect(page.locator('#drawer')).to_be_hidden()
                            dock = await visible_box_async(page.locator('#handle-dock'))
                            for x in (dock['x']-1,dock['x']+dock['width']+1):
                                assert await page.evaluate('x => document.elementFromPoint(x,1).id',x) == 'editor'
                            await shot(f'request-bell-{width}')
                            if width == 1440:
                                await page.locator('#handle-dock').screenshot(path=str(output/'request-bell-detail.png'))
                            await page.mouse.move(0,height-1)
                        notice_override[0] = {'attention':True,'state':'unavailable','status_label':'Connection unavailable'}
                        await expect(page.locator('#request-alert-label')).to_have_text('Check request')
                        await expect(page.locator('#request-alert')).to_have_accessible_name('Check request · Settings request · Connection unavailable. Open details.')
                        await shot('request-bell-unavailable-320')
                        notice_override[0] = {'attention':True,'state':'unavailable'}
                        await expect(page.locator('#request-announcement')).to_have_text('Settings request: Review request.')
                        notice_override[0] = None
                        await expect(page.locator('#request-alert-label')).to_have_text('Request')
                        await page.emulate_media(reduced_motion='reduce')
                        await expect(page.locator('#handle')).to_have_css('transition-duration','0s')
                        await page.emulate_media(reduced_motion='no-preference')
                        await page.set_viewport_size({'width':1440,'height':900})
                        await page.locator('#request-alert').focus()
                        await page.keyboard.press('Enter')
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        await expect(page.locator('#toolbar')).to_be_hidden()
                        await geometry()
                        await page.keyboard.press('Escape')
                        await expect(page.locator('#drawer')).to_be_hidden()
                        await expect(page.locator('#handle')).to_be_focused()
                        await page.keyboard.press('Enter')
                        await expect(page.locator('#toolbar')).to_be_visible()
                        await expect(page.locator('#request-alert')).to_be_hidden()
                        await expect(page.locator('#request-open')).to_be_visible()
                        await shot('request-bell-expanded')
                        await page.locator('#request-open').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        await page.locator('#request-reject').click()
                        await expect(page.locator('#request-alert')).to_be_hidden()
                        await page.locator('#cancel').click()
                        cancelled = store.submit(instance,submitted)
                        await expect(page.locator('#request-alert')).to_be_visible()
                        await page.locator('#request-alert').focus()
                        store.decide(instance,cancelled['id'],'cancelled')
                        await expect(page.locator('#request-alert')).to_be_hidden()
                        await expect(page.locator('#handle')).to_be_focused()
                        idle = await visible_box_async(page.locator('#handle'))
                        assert idle['width'] == 80 and idle['height'] == 16, idle
                        await page.locator('#handle').click(); await page.locator('#settings').click()
                        await page.locator('[data-section=resources]').click(); await page.locator('#memory').fill('4g')
                        selected = await page.evaluate('document.activeElement.id')
                        store.submit(instance, submitted)
                        await expect(page.locator('#request-alert')).to_be_visible()
                        assert await page.evaluate('document.activeElement.id') == selected
                        await expect(page.locator('#memory')).to_have_value('4g')
                        await page.locator('#request-alert').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        await expect(page.locator('#request-changes')).to_contain_text('docs.python.org:443')
                        await expect(page.locator('#request-reason')).to_contain_text('<img src=x')
                        assert await page.locator('#request-reason img').count() == 0
                        assert await page.evaluate('document.activeElement.id') == 'request-title'
                        await shot('request-pending-desktop')
                        await page.locator('[data-section=resources]').click()
                        await expect(page.locator('#memory')).to_have_value('4g')
                        await page.locator('[data-request-nav]').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        await page.locator('#request-approve').click()
                        await expect(page.locator('#request-state')).to_contain_text('Applying')
                        await expect(page.locator('#request-alert-label')).to_have_text('Applying')
                        assert launches[-1]['changes'] == {'allowlist':'existing.example:443\ndocs.python.org:443\n'}
                        current = store.get(instance)
                        store.settle(instance,current['id'],current['job_id'],'applied','Destinations updated.')
                        job[0] = {**job[0],'status':'succeeded','completion':'Destinations updated.'}
                        await expect(page.locator('#request-state')).to_contain_text('Applied')
                        await expect(page.locator('#request-approve')).to_be_hidden()
                        await shot('request-applied-desktop')
                        await page.locator('#cancel').click()
                        store.submit(instance,{**submitted,'reason':'Another task needs documentation.'})
                        await expect(page.locator('#request-alert')).to_be_visible()
                        await page.locator('#handle').click(); await page.locator('#request-open').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        await page.locator('#request-reject').click()
                        await expect(page.locator('#request-state')).to_contain_text('Rejected')
                        await expect(page.locator('#request-alert')).to_be_hidden()
                        await page.locator('#cancel').click()
                        config['options']['web_access'] = {'enabled':False,'mode':'auto','providers':{}}
                        write_json(state / 'config.json',config)
                        store.submit(instance,{'version':1,'intent':{'type':contract.SEARCH,'enabled':True},'reason':'Search for task documentation.'})
                        await expect(page.locator('#request-alert')).to_be_visible()
                        await page.locator('#handle').click(); await page.locator('#request-open').click()
                        await expect(page.locator('#request-setup')).to_be_visible()
                        await expect(page.locator('#request-approve')).to_be_disabled()
                        await shot('request-setup-desktop')
                        await page.locator('#request-setup').click()
                        await expect(page.locator('#section-title')).to_have_text('Web Search')
                        await page.locator('[data-request-nav]').click()
                        await expect(page.locator('#request-setup')).to_be_visible()
                        for width,height in ((700,800),(390,844),(320,640)):
                            await page.set_viewport_size({'width':width,'height':height})
                            await shot(f'request-setup-{width}')
                        await page.set_viewport_size({'width':1440,'height':900})
                        await page.locator('#request-reject').click()
                        await expect(page.locator('#request-state')).to_contain_text('Rejected')
                        await page.locator('#cancel').click()
                        store.submit(instance,{**submitted,'reason':'Exercise review ownership.'})
                        await expect(page.locator('#request-alert')).to_be_visible()
                        original_review = settings_requests.Requests.review
                        for failure in (False,True):
                            entered,release = Event(),Event()
                            def delayed(manager,*args):
                                entered.set(); release.wait()
                                if failure: raise ValueError('Late review failure must stay with its original view.')
                                return original_review(manager,*args)
                            try:
                                with patch.object(settings_requests.Requests,'review',delayed):
                                    await page.locator('#handle').click()
                                    async with page.expect_response(lambda response:response.url.endswith('/request-review')) as response:
                                        await page.locator('#request-open').click()
                                        assert await asyncio.to_thread(entered.wait,10)
                                        await expect(page.locator('#request-reject')).to_be_disabled()
                                        await page.locator('[data-section=resources]').click()
                                        release.set()
                                    await (await response.value).finished()
                                    await expect(page.locator('#memory')).to_have_value('4g')
                                    await expect(page.locator('#request-panel')).to_be_hidden()
                                    await expect(page.locator('#status')).not_to_contain_text('Late review failure')
                                    await page.locator('#cancel').click()
                            finally:
                                release.set()
                        await page.locator('#handle').click(); await page.locator('#request-open').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        (state/'allowlist.txt').write_text('existing.example:443\nchanged-elsewhere.example:443\n')
                        before = len(launches)
                        await page.locator('#request-approve').click()
                        await expect(page.locator('#request-message')).to_contain_text('changed after review')
                        await expect(page.locator('#request-approve')).to_be_disabled()
                        assert len(launches) == before
                        await shot('request-stale-desktop')
                        await page.locator('#request-refresh').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        entered,release = Event(),Event()
                        original_approve = settings_requests.Requests.approve
                        def delayed_approve(manager,*args):
                            entered.set(); release.wait(); return original_approve(manager,*args)
                        try:
                            with patch.object(settings_requests.Requests,'approve',delayed_approve):
                                async with page.expect_response(lambda response:response.url.endswith('/request-approve')) as response:
                                    await page.locator('#request-approve').click()
                                    assert await asyncio.to_thread(entered.wait,10)
                                    await expect(page.locator('#request-approve')).to_be_disabled()
                                    await page.locator('[data-request-nav]').click()
                                    await expect(page.locator('#request-state')).to_contain_text('Awaiting review')
                                    await page.locator('#close').click()
                                    release.set()
                                await (await response.value).finished()
                            await expect(page.locator('#drawer')).to_be_hidden()
                            current = store.get(instance)
                            assert current['state'] == 'applying'
                            store.settle(instance,current['id'],current['job_id'],'failed','The gateway update failed (exit 125); previous rules were restored.')
                            job[0] = {**job[0],'status':'failed','error':'The gateway update failed (exit 125).'}
                            await expect(page.locator('#request-alert')).to_be_visible()
                            await expect(page.locator('#request-alert-label')).to_have_text('Failed')
                            await shot('request-bell-failed')
                            # Receiving an accepted job's result cannot reopen a
                            # dismissed request or replace an unrelated form.
                            await page.locator('#handle').click(); await page.locator('#settings').click()
                            await page.locator('[data-section=resources]').click()
                            await expect(page.locator('#memory')).to_have_value('4g')
                            await expect(page.locator('#request-panel')).to_be_hidden()
                            await page.locator('[data-request-nav]').click()
                            await expect(page.locator('#request-state')).to_contain_text('Update failed')
                            await expect(page.locator('#request-message')).to_contain_text('exit 125')
                            await shot('request-failed-desktop')
                        finally:
                            release.set()
                        # A newly submitted request stays separate from the displayed
                        # terminal result until the user chooses to review it.
                        store.submit(instance,{**submitted,'reason':'Check interrupted-worker recovery.'})
                        await expect(page.locator('#request-refresh')).to_have_text('Review current request')
                        await page.locator('#request-refresh').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        await page.locator('#request-approve').click()
                        await expect(page.locator('#request-state')).to_contain_text('Applying')
                        job[0] = {**job[0],'status':'failed','error':'The worker process died.'}
                        # No settlement RPC: the status path must recover this
                        # without requiring a manual Refresh.
                        await expect(page.locator('#request-state')).to_contain_text('Update interrupted')
                        await expect(page.locator('#request-alert-label')).to_have_text('Interrupted')
                        await expect(page.locator('#status')).not_to_contain_text('applying')
                        # Editor lifetime changes must reconnect independently
                        # from request feedback, even across job rotation or an
                        # already-completed replacement between polls.
                        await page.locator('[data-section=resources]').click()
                        await page.locator('#memory').fill('6g')
                        await page.locator('#memory').focus()
                        for phase in ('success','rollback','fast-completion','rotated-live-job'):
                            before = editor_loads[0]
                            previous_document = await page.frames[1].evaluate('performance.timeOrigin')
                            if phase == 'rotated-live-job':
                                job[0] = {'id':'rotated-live-job','status':'running','effect':'live','request_id':'synthetic'}
                            else:
                                job[0] = {'id':phase,'status':'failed' if phase=='rollback' else 'succeeded','effect':'replace','request_id':'synthetic'}
                            editor_available[0] = False
                            await expect(page.locator('#connection')).to_contain_text('not running' if phase!='rotated-live-job' else '')
                            assert editor_loads[0] == before
                            if phase == 'fast-completion':
                                entered,release=asyncio.Event(),asyncio.Event()
                                snapshot_gate[0]=(entered,release)
                            editor_revision[0] = phase
                            editor_available[0] = True
                            if phase == 'fast-completion':
                                try:
                                    await asyncio.wait_for(entered.wait(),10)
                                    # Host completion does not make the paired
                                    # browser's outgoing document current.
                                    ready=asyncio.create_task(page.frames[1].wait_for_function(
                                        'previous => performance.timeOrigin !== previous',arg=previous_document))
                                    assert await page.frames[1].evaluate('performance.timeOrigin') == previous_document
                                    assert not ready.done()
                                    release.set()
                                    await ready
                                finally:
                                    release.set()
                                    snapshot_gate[0]=None
                            deadline = time.monotonic()+10
                            while editor_loads[0] == before and time.monotonic()<deadline: await asyncio.sleep(.05)
                            assert editor_loads[0] == before+1,(phase,editor_loads,before)
                            await expect(page.locator('#memory')).to_have_value('6g')
                            if phase != 'rotated-live-job':
                                assert await page.evaluate('document.activeElement.id') == 'memory'
                            else:
                                # A running job owns Apply, not the user's next draft.
                                await expect(page.locator('#memory')).to_be_enabled()
                                await expect(page.locator('#apply')).to_be_disabled()
                                await page.locator('#memory').fill('10g')
                            assert await page.locator('#review').is_hidden()
                            await asyncio.sleep(1.1)
                            assert editor_loads[0] == before+1,(phase,editor_loads,before)
                        job[0] = None
                        await expect(page.locator('#apply')).to_be_enabled()
                        await expect(page.locator('#memory')).to_have_value('10g')
                        await page.locator('#close').click()
                        store.submit(instance,{'version':1,'intent':{'type':contract.PACKAGES,'packages':['jq','poppler-utils']},
                            'reason':'Extract text from the supplied PDFs and read JSON results.'})
                        await expect(page.locator('#request-alert')).to_be_visible()
                        await page.locator('#request-alert').click()
                        await expect(page.locator('#request-refresh')).to_have_text('Review current request')
                        await page.locator('#request-refresh').click()
                        await expect(page.locator('#request-approve')).to_have_text('Approve installation')
                        await expect(page.locator('#request-change-heading')).to_have_text('Packages to install')
                        await expect(page.locator('#request-changes li')).to_have_text(['jq','poppler-utils'])
                        await expect(page.locator('#request-effects')).to_contain_text('root inside this sandbox')
                        await expect(page.locator('#request-effect-block h3')).to_have_text('What will happen')
                        await expect(page.locator('#request-information ul')).to_be_hidden()
                        await page.locator('#request-information summary').click()
                        await expect(page.locator('#request-information ul')).to_contain_text('Edit the profile')
                        await page.locator('#request-refresh').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        assert await page.locator('#request-information').evaluate('node=>node.open')
                        await page.locator('#request-information summary').click()
                        await expect(page.locator('#request-information ul')).to_be_hidden()
                        await expect(page.locator('#request-changes li')).to_have_text(['jq','poppler-utils'])
                        for width,height in ((1440,900),(390,844),(320,640)):
                            await page.set_viewport_size({'width':width,'height':height})
                            await shot(f'request-packages-{width}')
                        assert launches[-1].get('operation') != 'install-system-packages'
                        await page.locator('#request-approve').click()
                        await expect(page.locator('#request-state')).to_contain_text('Applying')
                        assert launches[-1]['operation']=='install-system-packages' and launches[-1]['packages']==['jq','poppler-utils']
                        assert not launches[-1].get('changes')
                        current=store.get(instance)
                        store.settle(instance,current['id'],current['job_id'],'applied','Packages installed.')
                        job[0]={**job[0],'status':'succeeded'}
                        await expect(page.locator('#request-state')).to_contain_text('Applied')
                        # Reused review panels keep help collapsed for a new
                        # request even if it was open on an earlier request.
                        await page.locator('#request-information').evaluate('node=>node.open=true')
                        store.submit(instance,{'version':1,'intent':{'type':contract.PACKAGES,'packages':['hello']},'reason':'A separate package task.'})
                        await expect(page.locator('#request-refresh')).to_have_text('Review current request')
                        await page.locator('#request-refresh').click()
                        await expect(page.locator('#request-approve')).to_be_enabled()
                        assert not await page.locator('#request-information').evaluate('node=>node.open')
                        print('PASS package review shows names and root/dependency/persistence effects at desktop and narrow widths; approval dispatches only the reviewed installation.')
                        print('PASS same-address editor restart/rollback, fast completion and job rotation reconnect once without changing the settings draft or focus.')
                        print('PASS delayed state delivery keeps document readiness pending until the completed replacement reaches the browser.')
                        assert not errors, errors
                        # The trusted shell inserts an initially blank sandboxed
                        # iframe. Chromium warns about its script/same-origin flags;
                        # the populated editor must have a distinct origin, so it
                        # cannot access the shell or remove the sandbox attribute.
                        assert urlsplit(editor_url).netloc != urlsplit(shell.url).netloc
                        assert await page.locator('#editor').get_attribute('src') == editor_url
                        unexpected = [(kind,text,url) for kind,text,url in console
                            if not (('status of 400 (' in text and
                                     url.split('?')[0].endswith(('/request-review','/request-approve'))) or
                                    (kind == 'warning' and url == 'about:blank' and
                                     text == 'An iframe which has both allow-scripts and allow-same-origin for its sandbox attribute can escape its sandboxing.'))]
                        assert not unexpected, unexpected
                        print('Expected console diagnostics: HTTP 400 for deliberate stale/failed reviews; initial blank-iframe warning with editor/shell origins verified distinct.')
                        print('PASS: request indicator, drafts/focus, exact approval/rejection, stale review, late success/failure, accepted work after dismissal, plain reason, setup and desktop/narrow overlays.')
                    finally:
                        await browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    asyncio.run(check(parser.parse_args().output))

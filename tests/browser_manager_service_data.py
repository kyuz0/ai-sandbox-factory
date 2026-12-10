"""Exercise retained-data selection and native lifecycle admission through the built browser."""
import argparse
import copy
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
import uvicorn
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager_http, manager_lifecycle, operations, service_data
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update
from test_manager_service_data import ServiceDataActions


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    (output/'result.json').unlink(missing_ok=True)
    fixture = ServiceDataActions()
    try:
        fixture.setUp()
        for index in range(1,30):
            fixture.config['profile_service_recovery'].append({**copy.deepcopy(fixture.saved),
                'id':secrets.token_hex(16), 'service':f'source-{index:02d}',
                'image':'localhost/' + 'long-source-image-'*12 + ':retained',
                'time':f'2026-12-{index:02d}T12:00:00+00:00'})
        fixture.config.update(primary_agent='codex')
        write_json(fixture.state/'config.json',fixture.config)
        with ExitStack() as cleanup:
            cleanup.enter_context(patch.object(fixture.app.service,'inventory',autospec=True,return_value=[{
                'name':'example','workspace':fixture.config['workspace'],'profile':'base','config':fixture.config,
                'dev':'running','settings_request':{}}]))
            dispatched = []
            def native(service, args, log, update):
                assert update is None
                dispatched.append(args)
                if args[0] == 'service-data-export':
                    return service_data.export(service.config('example'),fixture.state,args[3],args[5],args[7])
                assert args == ['service-data-restore','example','--saved',fixture.config['profile_service_recovery'][-1]['id'],
                                '--service','target-database'], args
            cleanup.enter_context(patch.object(operations.Service,'run_update',autospec=True,side_effect=native))
            fixture.launch.side_effect = lambda store, job, fd: manager_lifecycle.execute(store.root,job['id'],os.dup(fd))
            listener=socket.socket(); listener.bind(('127.0.0.1',0))
            http=manager_http.HTTP(fixture.root,f'http://127.0.0.1:{listener.getsockname()[1]}',application=fixture.app)
            server=uvicorn.Server(uvicorn.Config(http.app(),log_level='warning',access_log=False))
            thread=threading.Thread(target=lambda: server.run(sockets=[listener]));thread.start()
            def stop():
                server.should_exit=True;thread.join(15);assert not thread.is_alive()
            cleanup.callback(stop)
            deadline=time.monotonic()+15
            while not server.started:
                assert thread.is_alive() and time.monotonic()<deadline
                time.sleep(.01)
            driver=cleanup.enter_context(sync_playwright())
            browser=driver.chromium.launch();cleanup.callback(browser.close)
            page=browser.new_page(viewport={'width':1440,'height':900},reduced_motion='reduce')
            errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
            stub_application_update(page)
            page.goto(http.pair())
            def open_data():
                page.get_by_role('button',name='More actions for example',exact=True).click()
                option=page.get_by_role('menuitem',name='Saved service data',exact=True)
                option.focus();expect(option).to_be_focused();page.keyboard.press('Enter')
                expect(page.get_by_role('heading',name='Saved service data in example',exact=True)).to_be_visible()
            def back():
                page.get_by_role('button',name='Sandboxes',exact=True).last.click()
                expect(page.get_by_role('heading',name='Sandboxes',exact=True)).to_be_visible()
            def geometry(stem):
                for width,height in ((1440,900),(820,900),(390,844)):
                    page.set_viewport_size({'width':width,'height':height})
                    page.evaluate('''async () => {
                        await new Promise(requestAnimationFrame);
                        await new Promise(requestAnimationFrame);
                    }''')
                    assert_page_width(page);assert_action_groups(page)
                    for control in page.locator('.settings-panel input, .settings-panel select').all():
                        if not control.is_visible():
                            continue
                        rect=control.bounding_box()
                        panel=control.locator('xpath=ancestor::section[1]').bounding_box()
                        assert rect and panel and rect['width']>0 and rect['height']>0
                        assert panel['x']<=rect['x'] and rect['x']+rect['width']<=panel['x']+panel['width']+1
                    focused=page.locator('.settings-panel input:focus, .settings-panel select:focus')
                    if focused.count() and not page.get_by_role('dialog').count():
                        rect=focused.bounding_box();bar=page.locator('.draft-footer').bounding_box()
                        assert rect and bar and rect['height']>0 and rect['y']+rect['height']<=bar['y']-1
                    page.screenshot(path=str(output/f'{stem}-{width}.png'))
                page.set_viewport_size({'width':1440,'height':900})
            try:
                held=[]
                page.route('**/saved-service-data',lambda route:held.append((route,route.fetch())))
                open_data()
                expect(page.get_by_role('status').filter(has_text='Reading saved service data').locator('svg')).to_be_visible()
                deadline=time.monotonic()+15
                while not held:
                    assert time.monotonic()<deadline;page.wait_for_timeout(10)
                route,response=held.pop()
                route.fulfill(status=503,json={'error':'Synthetic retained-data read unavailable'})
                expect(page.get_by_role('alert')).to_contain_text('Synthetic retained-data read unavailable')
                page.unroute('**/saved-service-data')
                page.route('**/saved-service-data',lambda route:route.fulfill(json={**response.json(),'entries':[]}))
                page.get_by_role('button',name='Read saved data again',exact=True).click()
                expect(page.get_by_text('No previous service data has been kept for this sandbox.',exact=True)).to_be_visible()
                expect(page.get_by_role('button',name='Review service-data operation',exact=True)).to_be_disabled()
                page.unroute('**/saved-service-data')
                back();open_data()
                table=page.get_by_role('table',name='Saved service data',exact=True)
                expect(table.locator('tbody tr')).to_have_count(25)
                page.get_by_role('navigation',name='Saved service data pages').get_by_role('button',name='Next page').click()
                expect(table.locator('tbody tr')).to_have_count(5)
                page.get_by_role('navigation',name='Saved service data pages').get_by_role('button',name='Previous page').click()
                geometry('collection')
                search=page.get_by_role('searchbox',name='Search Saved service data')
                search.fill('source-29')
                expect(table.locator('tbody tr')).to_have_count(1)
                details=page.get_by_role('button',name='source-29, view details',exact=True)
                details.focus();page.keyboard.press('Enter')
                dialog=page.get_by_role('dialog')
                expect(dialog).to_contain_text('retained-data')
                expect(dialog).to_contain_text('long-source-image-'*12)
                geometry('details')
                page.keyboard.press('Escape');expect(details).to_be_focused()
                table.get_by_role('button',name='Choose source-29 saved at 2026-12-29T12:00:00+00:00').click()
                selection=page.get_by_role('region',name='Selected service data')
                expect(selection).to_be_focused()
                directory=page.get_by_label('Archive folder on this computer',exact=True)
                filename=page.get_by_label('New archive filename',exact=True)
                directory.fill(str(fixture.output));filename.fill('retained copy.tar')
                search.fill('no matching copy');expect(table.locator('tbody tr')).to_have_count(0)
                expect(filename).to_have_value('retained copy.tar')
                search.fill('source-29')
                geometry('export')
                back();open_data()
                page.get_by_text('Saved service-data drafts',exact=True).click()
                page.get_by_role('button',name='Resume draft',exact=True).click()
                expect(filename).to_have_value('retained copy.tar')
                page.get_by_role('button',name='Review service-data operation',exact=True).click()
                expect(page.get_by_text('Saved volumes and running services stay unchanged. Existing files are never overwritten.',exact=True)).to_be_visible()
                geometry('export-review')
                receipt={}
                def lose_reply(route):
                    response=route.fetch();assert response.ok,response.text()
                    receipt.update(body=route.request.post_data_json,job=response.json())
                    route.fulfill(response=response,json={**response.json(),'invocation':'bad-reply'})
                page.route('**/lifecycle-apply',lose_reply)
                page.get_by_role('button',name='Apply reviewed operation',exact=True).click()
                expect(page.get_by_role('alert').filter(has_text='did not confirm this exact')).to_be_visible()
                page.unroute('**/lifecycle-apply')
                page.reload();open_data()
                retry=page.locator('.draft-footer').get_by_role('button',name='Retry exact submission',exact=True)
                expect(retry).to_be_enabled()
                expect(page.get_by_role('button',name='Discard this draft…')).to_have_count(0)
                with page.expect_response(lambda response:response.url.endswith('/lifecycle-apply')) as retried:
                    retry.click()
                assert retried.value.request.post_data_json==receipt['body']
                assert retried.value.json()['id']==receipt['job']['id']
                row=page.locator(f'[data-job-id="{receipt["job"]["id"]}"]')
                expect(row).to_contain_text('Completed')
                assert len(dispatched)==1 and (fixture.output/'retained copy.tar').read_bytes()==b'synthetic retained volume'
                page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Sandboxes',exact=True).click()
                open_data();page.get_by_text('Saved service-data drafts',exact=True).click()
                page.get_by_role('button',name='Resume draft',exact=True).click()
                page.get_by_label('Action',exact=True).select_option('service-data-restore')
                page.get_by_role('button',name='Review service-data operation',exact=True).click()
                expect(page.get_by_text('Factory stops this service during restore and keeps its current data as a new saved recovery copy.',exact=True)).to_be_visible()
                expect(page.get_by_text('data: saved /old-data → target-database /data',exact=True)).to_be_visible()
                geometry('restore-review')
                page.get_by_role('button',name='Apply reviewed operation',exact=True).click()
                expect(page.get_by_role('table',name='Jobs',exact=True).locator('tbody tr')).to_have_count(2)
                assert len(dispatched)==2 and fixture.launch.call_count==2
                assert all(job['status']=='succeeded' for job in fixture.app.store.list('jobs'))
                page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Sandboxes',exact=True).click()
                open_data();page.get_by_text('Saved service-data drafts',exact=True).click()
                page.get_by_role('button',name='Resume draft',exact=True).click()
                with page.expect_response(lambda response:response.url.endswith('/service-data-draft')) as saved:
                    page.get_by_label('Action',exact=True).select_option('service-data-export')
                assert saved.value.ok
                original=copy.deepcopy(fixture.app.store.list('drafts'))
                page.route('**/service-data-draft',lambda route:route.fulfill(status=409,json={'error':'Synthetic draft conflict'}))
                filename.fill('local correction.tar')
                expect(page.get_by_role('alert').filter(has_text='Synthetic draft conflict')).to_be_visible()
                page.get_by_role('button',name='Sandboxes',exact=True).last.click()
                expect(page.get_by_role('heading',name='Saved service data in example',exact=True)).to_be_visible()
                expect(filename).to_have_value('local correction.tar')
                page.get_by_role('button',name='Discard this draft…',exact=True).click()
                discard=page.get_by_role('dialog')
                expect(discard).to_contain_text('Saved drafts and settings are kept.')
                discard.get_by_role('button',name='Discard unsaved edits',exact=True).click()
                expect(selection).to_have_count(0)
                assert fixture.app.store.list('drafts')==original, 'Discarding the local conflict changed the saved host draft'
                page.unroute('**/service-data-draft')
                back()
                assert not errors,errors
                (output/'result.json').write_text(json.dumps({'status':'passed','records':30,'admitted_jobs':2,
                    'export_native_leaf_calls':1,'restore_native_dispatch_calls':1,'model_calls':0,
                    'page_errors':errors,'viewports':[1440,820,390]},indent=2)+'\n')
            except BaseException:
                (output/'failure-dom.txt').write_text(page.locator('body').inner_text())
                page.screenshot(path=str(output/'failure.png'))
                raise
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    check(parser.parse_args().output.resolve())

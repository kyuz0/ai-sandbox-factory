"""Rendered browser settings: every section, responsive layout and draft/review flows.

Uses the production host shell with synthetic settings; no engine or sign-ins.
"""
import argparse
import asyncio
import copy
from pathlib import Path
import re
import tempfile
import threading
from unittest.mock import patch

from playwright.async_api import async_playwright, expect
from ai_sandbox_factory import browser_shell, settings_controls, settings_batch, sandbox, settings_archive, settings_transfer, operation_locks
from ai_sandbox_factory.sandbox_options import options, write_json
from browser_geometry import optional_boxes, visible_box_async


async def check(output):
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-toolbar-visual-') as temporary:
        state=Path(temporary)/'project-development'; state.mkdir()
        config={'name':state.name,'primary_agent':'pi','network':'allowlist','memory':'8g',
                'subagents':False,'options':options(), 'engine':'podman', 'workspace':str(Path(temporary)/'project'),
                'profile':sandbox.snapshot_profile(sandbox.load_profile(str(sandbox.ROOT/'profiles/base')),state)}
        write_json(state/'config.json',config)
        (state/'allowlist.txt').write_text('example.test:443')
        shell=browser_shell.Shell(state)
        current={'name':state.name,'network':'allowlist','controls':settings_controls.describe(config,state),
                 'editor':None,'job':None}
        async def snapshot(): return copy.deepcopy(current)
        shell.snapshot=snapshot
        async def preview(body):
            return {'id':'preview','operation':'update','runtime_effect':'replace','notes':['The main agent sandbox restarts. Project files and saved chats are kept.'],
                    'summary':[{'label':'Network mode','type':'select','choices':[], 'before':'Restricted','after':'Unrestricted'}]}
        shell.preview=preview
        server=await asyncio.start_server(shell.handle,'127.0.0.1',0)
        shell.url=f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        async with async_playwright() as p:
            browser=await p.chromium.launch()
            page=await browser.new_page(viewport={'width':1440,'height':900})
            errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            async def open_panel():
                if await page.locator('#drawer').is_hidden():
                    if await page.locator('#toolbar').is_hidden(): await page.locator('#handle').click()
                    await page.locator('#settings').click()
            async def select(name):
                await open_panel()
                if not await page.locator('[data-section='+name+']').is_visible():
                    if await page.locator('#review').is_visible(): await page.locator('#edit-change').click()
                    await page.locator('#section-back').click()
                await page.locator('[data-section='+name+']').click()
            async def capture(name):
                await page.screenshot(path=str(output/(name+'.png')))
                assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                for target, box in (await optional_boxes(page, ['#close','#cancel','#apply','#export-settings'])).items():
                    if box is not None:
                        assert box['x']>=0 and box['y']>=0 and box['y']+box['height']<=page.viewport_size['height'],(target,box)
                # Navigation and fields must be actual content, not an empty panel.
                assert await page.locator('#drawer').inner_text()
            try:
                await page.goto(shell.pair())
                handle = page.locator('#handle')
                await expect(handle).to_be_visible()
                async def check_viewport():
                    width, height = await page.evaluate('[innerWidth, innerHeight]')
                    frame = await page.locator('#editor').bounding_box()
                    assert frame == {'x':0, 'y':0, 'width':width, 'height':height}, frame
                    document = await page.evaluate('[document.scrollingElement.scrollWidth, document.scrollingElement.scrollHeight]')
                    assert document == [width, height], document
                    assert await page.evaluate("document.elementFromPoint(1,innerHeight-1).id") == 'editor'

                for width, height in ((1440,900),(390,844)):
                    await page.set_viewport_size({'width':width, 'height':height})
                    await check_viewport()
                    await handle.hover()
                    await check_viewport()
                    grip = await visible_box_async(handle)
                    assert grip['width'] == 80 and grip['height'] == 16, grip
                    for x in (grip['x'] - 1, grip['x'] + grip['width'] + 1):
                        assert await page.evaluate('x => document.elementFromPoint(x,1).id', x) == 'editor'
                    await handle.focus()
                    await page.keyboard.press('Enter')
                    await expect(page.locator('#toolbar')).to_be_visible()
                    await check_viewport()
                    await page.locator('#fullscreen').click()
                    await expect(page.locator('#fullscreen')).to_have_text('Exit full screen')
                    await check_viewport()
                    await page.locator('#fullscreen').click()
                    await expect(page.locator('#fullscreen')).to_have_text('Full screen')
                    await page.keyboard.press('Escape')
                    await expect(page.locator('#toolbar')).to_be_hidden()
                    await expect(handle).to_be_focused()
                    await check_viewport()
                await page.set_viewport_size({'width':1440, 'height':900})
                await page.locator('#handle').click()
                await page.screenshot(path=str(output/'toolbar.png'))
                await open_panel()
                await expect(page.locator('#network')).to_be_visible()
                for width,height in ((1440,900),(1024,768),(701,768),(700,768),(390,844),(320,568)):
                    await page.set_viewport_size({'width':width,'height':height})
                    for group in current['controls']:
                        await select(group['id'])
                        await expect(page.locator('#section-title')).to_have_text(group['label'])
                        if group['id'] == 'profile':
                            await expect(page.locator('[data-section=profile]')).not_to_have_class(re.compile(r'nav-dirty'))
                        await capture(f'{width}-{group["id"]}')
                locks=Path(temporary)/'locks'; locks.mkdir()
                with patch.object(operation_locks,'private_runtime_dir',return_value=locks):
                    for width,height in ((1440,900),(320,568)):
                        await page.set_viewport_size({'width':width,'height':height})
                        with patch.object(browser_shell.operations.Service,'export_settings',side_effect=ValueError('Cannot read software file: fixture permission denied. Restore access and retry.')):
                            await page.locator('#export-settings').click()
                            await expect(page.locator('#export-status')).to_contain_text('fixture permission denied')
                            await expect(page.locator('#export-settings')).to_be_enabled()
                            await capture(f'{width}-export-error')
                        async with page.expect_download() as pending_download:
                            await page.locator('#export-settings').click()
                        download=await pending_download.value
                        assert download.suggested_filename == state.name+'-settings.zip'
                        downloaded=Path(temporary)/f'download-{width}.zip'
                        await download.save_as(downloaded)
                        with settings_archive.open_settings(downloaded) as opened:
                            assert settings_transfer.inspect(opened)['software']=='base'
                        await expect(page.locator('#export-status')).to_have_text('Settings exported.')
                        await capture(f'{width}-exported')
                await page.set_viewport_size({'width':1440,'height':900})
                started, release = threading.Event(), threading.Event()
                export = browser_shell.operations.Service.export_settings
                def delayed(service, name, destination):
                    started.set()
                    release.wait()
                    result = export(service, name, destination)
                    result['notices'].append('Unapplied container profile edits are not included.')
                    return result
                with patch.object(operation_locks,'private_runtime_dir',return_value=locks), patch.object(browser_shell.operations.Service,'export_settings',delayed):
                    try:
                        async with page.expect_download():
                            await page.locator('#export-settings').click()
                            await asyncio.to_thread(started.wait)
                            await expect(page.locator('#export-settings')).to_be_disabled()
                            await select('network')
                            await page.locator('#network').select_option('unrestricted')
                            await page.locator('#close').click()
                            release.set()
                    finally:
                        release.set()
                await open_panel()
                await expect(page.locator('#export-status')).to_contain_text('Unapplied container profile edits are not included.')
                await expect(page.locator('#network')).to_have_value('unrestricted')
                await page.locator('#discard').click()
                await select('destinations')
                search=page.get_by_role('searchbox',name='Search website categories')
                await search.fill('python')
                await expect(page.locator('#apply')).to_be_disabled()
                row=page.locator('.choice-row').filter(has_text='Python').first
                check=row.locator('input')
                before=await check.is_checked()
                await check.set_checked(not before)
                await search.fill('NO MATCH SYNTHETIC')
                await expect(page.locator('.no-results')).to_be_visible()
                assert await check.is_checked() != before
                await search.press('Escape')
                await expect(search).to_have_value('')
                await expect(page.locator('#drawer')).to_be_visible()
                await expect(page.locator('#apply')).to_be_enabled()
                await page.locator('#close').click()
                await open_panel(); await select('destinations')
                assert await page.locator('.choice-row').filter(has_text='Python').first.locator('input').is_checked()!=before
                await capture('categories-edited')
                await page.set_viewport_size({'width':320,'height':568})
                await capture('320-dirty-destinations')
                await page.set_viewport_size({'width':1440,'height':900})
                await page.locator('#discard').click()
                await expect(page.locator('#apply')).to_be_disabled()
                await select('network')
                await page.locator('#network').select_option('unrestricted')
                await page.locator('#apply').click()
                await expect(page.locator('#review')).to_be_visible()
                await capture('review')
                await page.keyboard.press('Escape')
                await expect(page.locator('#network')).to_have_value('unrestricted')
                await page.locator('#discard').click()
                # A section visited without edits must refresh from current state.
                await select('resources')
                config['network']='unrestricted'; current['network']='unrestricted'
                current['controls']=settings_controls.describe(config,state)
                await expect(page.locator('#mode')).to_have_text('Unrestricted',timeout=10000)
                await select('network')
                await expect(page.locator('#network')).to_have_value('unrestricted')
                config['profile_edit']={'path':'/home/example/sandbox-profiles/project-development','origin_name':'base','origin_revision':'synthetic'}
                from ai_sandbox_factory import profile_edit
                config[profile_edit.EDIT]=config.pop('profile_edit')
                current['controls']=settings_controls.describe(config,state)
                # Wait on the exact descriptor publication, not a guessed poll delay.
                await expect(page.locator('[data-section=profile] .nav-value')).to_have_text('Editable',timeout=10000)
                await select('profile')
                await capture('profile-editable')
                async def profile_preview(body):
                    assert body == {'sections': [{'section': 'profile', 'values': {}}]}, body
                    profile = {'operation':'profile-apply','title':'Container profile','runtime_effect':'replace',
                            'summary':[{'label':'Profile files','before':'Applied profile','after':'Modified Dockerfile'}],
                            'changes':['Modified Dockerfile'],'diff':'--- applied/Dockerfile\n+++ edited/Dockerfile\n@@ -1 +1 @@\n-RUN apt-get install curl\n+RUN apt-get install curl jq\n',
                            'added_services':['database'],'removed_services':[],'replaced_services':[],
                            'notes':['The main agent sandbox restarts. Project files and saved chats are kept.']}
                    return {**settings_batch.compose(config,state,[('profile',profile)]),'id':'profile',
                            'notes':profile['notes'],'runtime_effect':'replace'}
                shell.preview=profile_preview
                await page.locator('#section-action').click()
                await expect(page.locator('#apply')).to_be_enabled()
                await page.locator('#apply').click()
                await page.locator('#review-files summary').click()
                await expect(page.locator('.diff-add')).to_have_count(1)
                await capture('profile-review')
                await page.locator('#edit-change').click()
                await page.emulate_media(forced_colors='active')
                await select('approvals'); await capture('forced-colors')
                await page.emulate_media(forced_colors='none')
                # A 1440×900 browser at 200% zoom has a 720×450 CSS viewport.
                await page.set_viewport_size({'width':720,'height':450})
                await capture('zoom-200')
                await page.set_viewport_size({'width':390,'height':844})
                await page.locator('#close').click()
                await page.locator('#handle').click()
                await expect(page.locator('#mode')).to_be_visible()
                await page.screenshot(path=str(output/'390-toolbar.png'))
                config.pop(profile_edit.EDIT)
                config['network']='allowlist'; current['network']='allowlist'
                current['controls']=settings_controls.describe(config,state)
                current['name']='a-long-sandbox-name-for-project-and-service-development'
                await expect(page.locator('#mode')).to_have_text('Restricted',timeout=10000)
                await open_panel(); await select('profile')
                await page.locator('#destination').fill('/home/example/profiles/a-long-editable-profile-folder-for-development')
                await page.set_viewport_size({'width':320,'height':568})
                await capture('320-dirty-profile')
                await page.set_viewport_size({'width':390,'height':844})
                await select('destinations')
                await page.locator('#help summary').click()
                await page.locator('#help-content').scroll_into_view_if_needed()
                await capture('390-help')
                await select('features')
                await page.locator('#browser').uncheck()
                await expect(page.locator('#protect_browser_credentials')).to_be_disabled()
                await page.locator('#protect_browser_credentials-dependency').scroll_into_view_if_needed()
                await capture('390-dependency')
                current['job']={'id':'visual-job','status':'running','title':'Profile','effect':'replace'}
                await expect(page.locator('#status')).to_contain_text('applying',timeout=10000)
                await expect(page.locator('#export-settings')).to_be_disabled()
                await capture('390-applying')
                current['job']={**current['job'],'status':'failed','error':'Profile build failed (exit 100): package example-tools was not found. Correct the package name in the Dockerfile and review again.', 'output':'Synthetic build diagnostic: unable to locate package example-tools.'}
                await expect(page.locator('#status')).to_contain_text('exit 100',timeout=10000)
                await page.locator('#job-output summary').click()
                await page.locator('#job-output').scroll_into_view_if_needed()
                await capture('390-failure')
                current['job']={'id':'visual-retry','status':'running','title':'Profile','effect':'replace'}
                await expect(page.locator('#status')).to_contain_text('applying',timeout=10000)
                current['job']={**current['job'],'status':'succeeded','completion':'Profile changes applied.'}
                await expect(page.locator('#status')).to_have_text('Profile changes applied.',timeout=10000)
                await capture('390-success')
                for agent in ('codex','claude','agy'):
                    config['primary_agent']=agent
                    current['controls']=settings_controls.describe(config,state)
                    current['job']=None
                    await page.reload()
                    await page.set_viewport_size({'width':1440,'height':900})
                    await open_panel()
                    nav=await visible_box_async(page.locator('#categories'))
                    last_button=page.locator('#categories button').last
                    await last_button.scroll_into_view_if_needed()
                    last=await visible_box_async(last_button)
                    # Scroll/layout use fractional CSS pixels; compare the
                    # painted device pixels, not a subpixel rounding residual.
                    scale=await page.evaluate('devicePixelRatio')
                    assert round((last['y']+last['height'])*scale) <= round((nav['y']+nav['height'])*scale),(nav,last)
                    for group in ('approvals','web-search','browser'):
                        await select(group)
                        await capture(f'{agent}-{group}')
                    await page.set_viewport_size({'width':390,'height':844})
                    await capture(f'390-{agent}-browser')
                # Export remains usable if the initial settings summary fails.
                async def unavailable():
                    raise ValueError('Synthetic settings summary unavailable. Retry the summary.')
                shell.snapshot=unavailable
                await page.goto('about:blank')
                await page.goto(shell.pair())
                await expect(page.locator('#status')).to_contain_text('Synthetic settings summary unavailable')
                with patch.object(operation_locks,'private_runtime_dir',return_value=locks):
                    async with page.expect_download() as pending_download:
                        await page.locator('#export-settings').click()
                    download=await pending_download.value
                    assert download.suggested_filename == state.name+'-settings.zip'
                    await expect(page.locator('#export-status')).to_have_text('Settings exported.')
                assert not errors,errors
                print('PASS every settings screen at six sizes, toolbar, searchable selections, drafts, review, live state, profiles, forced colors and 200% zoom viewport',flush=True)
            finally:
                await browser.close(); server.close(); await server.wait_closed()
                await asyncio.gather(*list(shell.tasks))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    asyncio.run(check(parser.parse_args().output))

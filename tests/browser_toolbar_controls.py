"""Browser form, asynchronous-result and agent-visibility checks without an engine."""
import argparse
import asyncio
import copy
import json
from pathlib import Path
import re
import tempfile
from unittest.mock import patch

from playwright.async_api import async_playwright, expect
from ai_sandbox_factory import browser_shell, settings_controls
from ai_sandbox_factory.sandbox_options import options, write_json


async def check(output):
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-toolbar-controls-') as folder:
        state=Path(folder)/'example'; state.mkdir()
        config={'name':'example','primary_agent':'pi','network':'allowlist','subagents':False,'options':options()}
        write_json(state/'config.json',config)
        (state/'allowlist.txt').write_text('example.test:443')
        shell=browser_shell.Shell(state)
        current={'name':'example','network':'allowlist','controls':settings_controls.describe(config,state),'editor':None,'job':None}
        async def snapshot(): return copy.deepcopy(current)
        shell.snapshot=snapshot
        server=await asyncio.start_server(shell.handle,'127.0.0.1',0)
        shell.url=f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        async with async_playwright() as p:
            browser=await p.chromium.launch()
            page=await browser.new_page(viewport={'width':1200,'height':800})
            errors=[]
            page.on('pageerror',lambda error: errors.append(str(error)))
            try:
                pairing = shell.pair()
                unavailable = await browser.new_page()
                await unavailable.add_init_script("""{
                    Object.defineProperty(crypto, 'randomUUID', {value: undefined});
                    Object.defineProperty(crypto, 'getRandomValues', {value() { throw Error('No fixture entropy'); }});
                }""")
                await unavailable.goto(pairing)
                await expect(unavailable.locator('#status')).to_contain_text('No fixture entropy')
                assert shell.pair_code is not None, 'Pairing code was consumed before a window binding existed'
                await unavailable.close()

                await page.context.add_init_script("Object.defineProperty(crypto, 'randomUUID', {value: undefined});")
                async with page.expect_response(lambda response: response.url == shell.url + '/state') as state_reply:
                    await page.goto(pairing)
                assert (await state_reply.value).status == 200
                binding = await page.evaluate('window.name')
                assert re.fullmatch(r'factory-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}', binding)
                assert await page.evaluate("sessionStorage.getItem('factory-window') === window.name")
                # A new tab may inherit the session storage, but it has its own window name.
                async with page.expect_popup() as opened:
                    await page.evaluate("() => { window.open('about:blank', '_blank'); }")
                popup = await opened.value
                assert await popup.evaluate("Boolean(sessionStorage.getItem('factory-control'))")
                await popup.goto(shell.url)
                await expect(popup.locator('#status')).to_contain_text('not connected')
                assert await popup.evaluate("sessionStorage.getItem('factory-control') === null")
                await popup.close()
                async with page.expect_response(lambda response: response.url == shell.url + '/state') as state_reply:
                    await page.reload()
                assert (await state_reply.value).status == 200
                assert await page.evaluate('window.name') == binding
                print('PASS cryptographic window binding before pairing, retained on reload and isolated from a copied tab',flush=True)
                await page.locator('#handle').click()
                await page.locator('#settings').click()
                for agent in ('pi','codex','claude','agy'):
                    config['primary_agent']=agent
                    current['controls']=settings_controls.describe(config,state)
                    # Poll only delivers state; a deliberate reload also checks
                    # pairing survives within the same top-level browser tab.
                    await page.reload()
                    await page.locator('#handle').click()
                    await page.locator('#settings').click()
                    await page.locator('[data-section=approvals]').click()
                    key='approval' if agent=='pi' else 'native_approval'
                    await expect(page.locator('#'+key)).to_be_visible()
                    await expect(page.locator('#protect_credentials')).to_have_count(1 if agent=='pi' else 0)
                    await page.screenshot(path=str(output/(agent+'-approvals.png')))
                    if agent=='pi':
                        label=await page.locator('label[for=protect_credentials]').inner_text()
                        await page.locator('#protect_credentials').uncheck()
                        assert await page.locator('label[for=protect_credentials]').inner_text()==label
                        await page.locator('#help summary').click()
                        await expect(page.locator('#help-content')).to_contain_text('Blocks file tools')
                    await expect(page.locator('[data-section=features]')).to_have_count(1 if agent=='pi' else 0)
                    await expect(page.locator('[data-section=web-search]')).to_have_count(1)
                    await expect(page.locator('[data-section=skills]')).to_have_count(1)
                print('PASS current-agent controls, stable checkbox copy, contextual help and reload pairing',flush=True)

                config['primary_agent']='pi'
                current['controls']=settings_controls.describe(config,state)
                await page.reload()
                await page.locator('#handle').click()
                await page.locator('#settings').click()
                await page.locator('[data-section=approvals]').click()
                # Another interface changes an untouched choice after this form
                # opens. Only the user's edited field may be sent for review.
                config['options']['inner_sandbox']=False
                current['controls']=settings_controls.describe(config,state)
                received=[]
                async def capture(body):
                    received.append(body)
                    return {'id':'partial','runtime_effect':'replace','notes':[]}
                shell.preview=capture
                await page.locator('#approval').select_option('manual')
                await page.locator('#apply').click()
                await expect(page.locator('#review')).to_be_visible()
                assert received==[{'sections':[{'section':'approvals','values':{'approval':'manual'}}]}],received
                print('PASS an open form sends only edited fields, preserving changes made elsewhere',flush=True)
                from ai_sandbox_factory import network_groups
                config['options']['website_groups']=list(network_groups.catalog())[:2][::-1]
                current['controls']=settings_controls.describe(config,state)
                await page.reload()
                await page.locator('#handle').click()
                await page.locator('#settings').click()
                await page.locator('[data-section=destinations]').click()
                await expect(page.locator('#apply')).to_be_disabled()
                print('PASS saved category order does not create a spurious change',flush=True)
                await page.locator('[data-section=network]').click()
                await page.locator('#network').select_option('unrestricted')
                entered,release=asyncio.Event(),asyncio.Event()
                async def delayed(body):
                    entered.set(); await release.wait()
                    raise ValueError('Synthetic upstream preview failed (exit 7): repository unavailable. Retry.')
                shell.preview=delayed
                await page.locator('#apply').click()
                await asyncio.wait_for(entered.wait(),10)
                await page.locator('[data-section=resources]').click()
                await page.locator('#memory').fill('4g')
                release.set()
                await expect(page.locator('#memory')).to_have_value('4g')
                await expect(page.locator('#review')).to_be_hidden()
                await expect(page.locator('#status')).not_to_contain_text('repository unavailable')
                print('PASS a dismissed preview cannot overwrite another form or its feedback',flush=True)

                async def failed(body): raise ValueError('Synthetic upstream preview failed (exit 7): repository unavailable. Retry.')
                shell.preview=failed
                await page.locator('#apply').click()
                await expect(page.locator('#status')).to_contain_text('exit 7')
                await expect(page.locator('#memory')).to_have_value('4g')
                async def good(body):
                    return {'id':'review','revision':'synthetic','title':'Resources','notes':['Changes the memory limit.'],
                            'runtime_effect':'replace','summary':[],'changes':{'memory':'4g'}}
                shell.preview=good
                await page.locator('#apply').click()
                await expect(page.locator('#review')).to_be_visible()
                with patch('ai_sandbox_factory.settings_plan.check'), patch.object(browser_shell,'start_job') as start:
                    job={'id':'job','status':'running','title':'Resources','effect':'replace'}
                    start.return_value=job
                    current['job']=job
                    await page.locator('#apply').click()
                    await expect(page.locator('#status')).to_contain_text('applying')
                    await page.locator('#cancel').click()
                    await page.reload()
                    await page.locator('#handle').click()
                    await page.locator('#settings').click()
                    await expect(page.locator('#status')).to_contain_text('applying')
                    await page.locator('#cancel').click()
                    current['job']={**job,'status':'failed','error':'Candidate startup failed (exit 9). Previous sandbox restored.',
                                    'output':'Synthetic readiness check failed: connection refused.'}
                    await expect(page.locator('#status')).to_contain_text('Previous sandbox restored',timeout=10000)
                    await expect(page.locator('#drawer')).to_be_visible()
                    await page.locator('#job-output summary').click()
                    await expect(page.locator('#job-output pre')).to_contain_text('connection refused')
                    await page.screenshot(path=str(output/'rollback-error.png'))
                    await page.reload()
                    await page.locator('#handle').click()
                    await page.locator('#settings').click()
                    await expect(page.locator('#status')).to_have_text('')
                print('PASS preview failure/retry, accepted-job reload and actionable rollback diagnostics',flush=True)
                await check_profile_and_job_interactions(page, shell, config, state, current)
                await check_poll_and_apply(page, shell, config, state, current)
                assert not errors,errors
            finally:
                await browser.close()
                server.close(); await server.wait_closed()
                await asyncio.gather(*list(shell.tasks))


async def check_profile_and_job_interactions(page, shell, config, state, current):
    # Keep the old preview's response pending while a different review is submitted.
    # Signal after the old response has been consumed and its promise handlers ran.
    await page.evaluate("""() => {
        const fetch = window.fetch;
        window.fetch = async (...args) => {
            const response = await fetch(...args);
            if (args[0] === '/preview' && JSON.parse(args[1].body).sections?.length === 1 && JSON.parse(args[1].body).sections[0].section === 'network') {
                const text = response.text.bind(response);
                response.text = async () => {
                    const body = await text();
                    setTimeout(() => { document.documentElement.dataset.oldPreviewHandled = 'true'; }, 0);
                    return body;
                };
            }
            return response;
        };
    }""")
    preview_started, release_preview = asyncio.Event(), asyncio.Event()
    apply_started, release_apply = asyncio.Event(), asyncio.Event()
    async def preview(body):
        if [row['section'] for row in body['sections']] == ['network']:
            preview_started.set()
            await release_preview.wait()
            raise ValueError('Obsolete network preview.')
        return {'id':'resources-review', 'title':'Resources', 'notes':['Changes memory.'],
                'runtime_effect':'replace', 'operation':'update', 'revision':'synthetic'}
    shell.preview = preview
    job = {'id':'local-resources', 'title':'Resources', 'effect':'replace', 'status':'running'}
    original_route = shell.route
    async def gated_route(target, body):
        if target != '/apply':
            return await original_route(target, body)
        apply_started.set()
        await release_apply.wait()
        current['job'] = job
        return {'job':job}
    shell.route = gated_route
    try:
        await page.locator('[data-section=network]').click()
        await page.locator('#network').select_option('unrestricted')
        await page.locator('#apply').click()
        await asyncio.wait_for(preview_started.wait(), 10)
        await page.locator('[data-section=resources]').click()
        await page.locator('#memory').fill('5g')
        await page.locator('#apply').click()
        await expect(page.locator('#review')).to_be_visible()
        await page.locator('#apply').click()
        await asyncio.wait_for(apply_started.wait(), 10)
        release_preview.set()
        await expect(page.locator('html')).to_have_attribute('data-old-preview-handled','true')
        await expect(page.locator('#cancel')).to_be_disabled()
        await expect(page.locator('[data-section=directory]')).to_be_disabled()
        await expect(page.locator('#status')).not_to_contain_text('Obsolete network preview')
        release_apply.set()
        await expect(page.locator('#status')).to_contain_text('applying')
    finally:
        release_preview.set()
        release_apply.set()
        shell.route = original_route
    print('PASS an abandoned preview cannot unlock a newer Apply request', flush=True)

    current['job'] = {**job, 'status':'failed', 'error':'Synthetic resources update failed.'}
    await expect(page.locator('#status')).to_contain_text('Synthetic resources update failed.')
    await expect(page.locator('#memory')).to_have_value('5g')
    await page.locator('[data-section=directory]').click()
    await page.locator('#working_directory').fill('draft-directory')
    other_job = {'id':'external-network', 'status':'running', 'title':'Network mode', 'effect':'live'}
    current['job'] = other_job
    await expect(page.locator('#status')).to_contain_text('applying')
    current['job'] = {**other_job, 'status':'succeeded', 'completion':'External network update completed.'}
    await expect(page.locator('#status')).to_contain_text('External network update completed.')
    await expect(page.locator('#working_directory')).to_have_value('draft-directory')
    await page.locator('[data-section=resources]').click()
    await expect(page.locator('#memory')).to_have_value('5g')
    print('PASS an unrelated completion preserves the active draft and a previous failed job’s draft', flush=True)

    await page.locator('[data-section=profile]').click()
    await expect(page.locator('#destination')).to_be_visible()
    config['editable_profile'] = {'path':'/host/synthetic/editable'}
    current['controls'] = settings_controls.describe(config, state)
    await expect(page.locator('#section-action')).to_have_text('Add profile changes to review')
    await expect(page.locator('#destination')).to_have_count(0)
    await expect(page.locator('#fields')).to_contain_text('/host/synthetic/editable')

    async def profile_review(body):
        assert {'section':'profile', 'values':{}} in body['sections'], body
        assert {'resources','directory','profile'} <= {row['section'] for row in body['sections']}, body
        return {'id':'profile-review', 'title':'Apply profile changes', 'notes':[],
                'runtime_effect':'replace', 'operation':'profile-apply', 'changes':['Added: empty.txt'],
                'diff':'', 'added_services':[], 'replaced_services':['database'], 'removed_services':[],
                'retained_volumes':['synthetic-database-data'], 'shared_with':[]}
    shell.preview = profile_review
    await page.locator('#section-action').click()
    await page.locator('#apply').click()
    await expect(page.locator('#review')).to_be_visible()
    files = page.locator('#review-files details').filter(has=page.get_by_text('File changes (1)', exact=True))
    if not await files.evaluate('(node) => node.open'):
        await files.locator('summary').click()
    await expect(page.get_by_text('Added: empty.txt', exact=True)).to_be_visible()
    await page.get_by_text('Service data kept for recovery', exact=True).click()
    await expect(page.get_by_text('synthetic-database-data', exact=True)).to_be_visible()
    await page.locator('#edit-change').click()
    await page.locator('[data-section=destinations]').click()
    await expect(page.locator('#allowlist')).to_be_visible()
    config['network'] = current['network'] = 'unrestricted'
    current['controls'] = settings_controls.describe(config, state)
    await expect(page.locator('[data-section=destinations]')).to_have_count(0)
    await expect(page.locator('#allowlist')).not_to_be_visible()
    print('PASS external changes refresh clean forms, remove unavailable controls and show all reviewed files and retained volumes', flush=True)


async def check_poll_and_apply(page, shell, config, state, current):
    # Start this ordering scenario with a fresh browser draft. The previous
    # scenario deliberately retains unrelated failed and unsubmitted sections.
    await page.reload()
    await page.locator('#handle').click()
    await page.locator('#settings').click()
    # Hold the body of one real HTTP response after it reaches the browser.
    # The marker runs after the request and its UI handler have consumed it.
    await page.evaluate("""() => {
        const fetch = window.fetch;
        window.fetch = async (...args) => {
            const response = await fetch(...args);
            const read = response.text.bind(response);
            response.text = async () => {
                const body = await read();
                const status = JSON.parse(body).job?.status || 'idle';
                if (window.holdResponse === args[0]) {
                    window.holdResponse = null;
                    document.documentElement.dataset.held = args[0];
                    await new Promise(resolve => {window.releaseResponse = resolve;});
                }
                if (args[0] === '/state' || args[0] === '/apply') setTimeout(() => {
                    document.documentElement.setAttribute('data-' + args[0].slice(1) + '-' + status, 'true');
                }, 0);
                return body;
            };
            return response;
        };
    }""")
    async def hold(path):
        await page.evaluate("""path => {
            delete document.documentElement.dataset.held;
            document.documentElement.removeAttribute('data-apply-running');
            for (const state of ['idle','running','succeeded'])
                document.documentElement.removeAttribute('data-state-' + state);
            window.holdResponse = path;
        }""", path)
    async def preview(body):
        return {'id':'resources-review', 'title':'Resources', 'runtime_effect':'live', 'notes':[],
                'section_steps':{row['section']:['configuration'] for row in body['sections']}}
    original_route = shell.route
    job = {'status':'running', 'title':'Resources', 'effect':'live'}
    async def route(target, body):
        if target == '/apply':
            current['job'] = job.copy()
            return {'job':current['job']}
        return await original_route(target, body)
    shell.preview, shell.route = preview, route
    html, apply = page.locator('html'), page.locator('#apply')
    try:
        current['job'] = None
        job['id'] = 'first-apply'
        await page.locator('[data-section=resources]').click()
        await page.locator('#memory').fill('6g')
        await apply.click()
        await expect(page.locator('#review')).to_be_visible()
        await hold('/state')
        await expect(html).to_have_attribute('data-held','/state')
        await apply.click()
        await expect(apply).to_have_text('Applying…')
        await page.locator('#cancel').click()
        await page.locator('#handle').click()
        await page.locator('#settings').click()
        await page.locator('[data-section=resources]').click()
        await page.evaluate('window.releaseResponse()')
        await expect(html).to_have_attribute('data-state-idle','true')
        assert await apply.text_content() == 'Applying…'
        # Edits remain available for the next draft while the submitted review runs.
        await expect(page.locator('#memory')).to_be_enabled()
        current['job'] = {**job, 'status':'failed', 'error':'Memory update failed. Retry.'}
        await expect(page.locator('#status')).to_have_text('Memory update failed. Retry.')
        await expect(page.locator('#memory')).to_have_value('6g')

        job['id'] = 'retry-apply'
        await apply.click()
        await expect(page.locator('#review')).to_be_visible()
        await hold('/apply')
        await apply.click()
        await expect(html).to_have_attribute('data-held','/apply')
        await expect(html).to_have_attribute('data-state-running','true')
        config['memory'] = '6g'
        current['controls'] = settings_controls.describe(config, state)
        current['job'] = {**job, 'status':'succeeded', 'completion':'Memory update completed.',
                          'steps':[{'id':'configuration','label':'Apply settings','status':'completed'}]}
        await expect(html).to_have_attribute('data-state-succeeded','true')
        await page.evaluate('window.releaseResponse()')
        await expect(html).to_have_attribute('data-apply-running','true')
        await expect(page.locator('#status')).to_have_text('Memory update completed.')
        await expect(apply).to_have_text('Review changes')
        await expect(apply).to_be_disabled()
        assert await page.evaluate("['factory-job-owner','factory-watched-job'].map(k=>sessionStorage.getItem(k))") == [None,None]
        await page.locator('#memory').fill('7g')
        await page.locator('#cancel').click()
        await page.locator('#handle').click()
        await page.locator('#settings').click()
        await page.locator('[data-section=resources]').click()
        await expect(page.locator('#memory')).to_have_value('7g')
        await expect(apply).to_be_enabled()
    finally:
        await page.evaluate('window.releaseResponse?.()')
        shell.route = original_route
    print('PASS an older poll cannot unlock an accepted job, and an early completion clears only its own draft', flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    asyncio.run(check(parser.parse_args().output))

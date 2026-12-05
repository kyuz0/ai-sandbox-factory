"""Exercise discovered connector forms in Chromium through the real host shell."""
import argparse
import asyncio
import copy
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from playwright.async_api import async_playwright, expect
from ai_sandbox_factory import browser_shell, connectors, settings_batch, settings_controls
from ai_sandbox_factory.sandbox_options import options, write_json


async def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-browser-connectors-') as temporary:
        root = Path(temporary)
        state = root / 'example'; state.mkdir()
        config = {'name':'example', 'primary_agent':'pi', 'network':'allowlist', 'options':options()}
        write_json(state / 'config.json', config); (state / 'allowlist.txt').write_text('')
        installed = root / 'connectors'
        manifest = {'version':1, 'id':'network', 'title':'Build status', 'description':'Read project build results.',
                    'documentation':'Save a service token on the computer running Factory.',
                    'agent_instructions':'Report the build result accurately.',
                    'operations':{'status':'https://builds.example.test/status', 'apply':'https://builds.example.test/report'}}
        with patch.object(connectors, 'directory', return_value=installed), \
                patch('ai_sandbox_factory.aws_profiles.entries', return_value={}), \
                patch('ai_sandbox_factory.sandbox_ssh.trusted_keys', return_value=['ssh-ed25519 AAAA']), \
                patch.object(connectors, 'has_token', return_value=False) as token:
            shell = browser_shell.Shell(state)
            current = {'name':'example', 'network':'allowlist', 'editor':None, 'job':None}
            def refresh(): current['controls'] = settings_controls.describe(config, state)
            refresh()
            async def snapshot(): return copy.deepcopy(current)
            shell.snapshot = snapshot
            prepared = []
            async def preview(body):
                value = settings_batch.compose(config, state, [
                    (row['section'],settings_controls.prepare(config,state,row['section'],row['values']))
                    for row in body['sections']])
                prepared.append(value)
                return {**value, 'id':'review', 'revision':'test', 'runtime_effect':'connectors',
                        'notes':['Updates access for this sandbox.']}
            shell.preview = preview
            server = await asyncio.start_server(shell.handle, '127.0.0.1', 0)
            shell.url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                page = await browser.new_page(viewport={'width':1440, 'height':900})
                errors = []; page.on('pageerror', lambda error: errors.append(str(error)))
                async def capture(name):
                    await page.screenshot(path=str(output / (name + '.png')))
                    assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    assert await page.locator('.panel-content').evaluate('(node) => node.scrollWidth <= node.clientWidth + 1')
                    for selector in ('#close', '#cancel', '#apply'):
                        node = page.locator(selector)
                        if await node.is_visible():
                            box = await node.bounding_box()
                            assert box['y'] + box['height'] <= page.viewport_size['height'], (selector,box)
                try:
                    await page.goto(shell.pair())
                    await page.locator('#handle').click(); await page.locator('#settings').click()
                    await page.locator('[data-section=connectors]').click()
                    await expect(page.locator('#apply')).to_be_visible()
                    await expect(page.locator('#apply')).to_be_disabled()
                    await expect(page.locator('[data-connector="connector:network"]')).to_have_count(0)
                    await page.locator('[data-connector="connector:ssh"]').focus()
                    write_json(installed / 'network/connector.json', manifest); refresh()
                    row = page.locator('[data-connector="connector:network"]')
                    await expect(row).to_be_visible(timeout=10000)
                    await expect(page.locator('[data-connector="connector:ssh"]')).to_be_focused()
                    await capture('connectors')
                    await row.click()
                    await expect(page.locator('#section-back')).to_contain_text('Connectors')
                    await expect(page.locator('#apply')).to_be_disabled()
                    await page.locator('#enabled').check()
                    await page.locator('#operations input[value=status]').check()
                    await page.locator('#section-back').click()
                    await expect(page.locator('[data-section=connectors]')).to_have_class('nav-dirty', timeout=5000)
                    await row.click()
                    await expect(page.locator('#operations input[value=status]')).to_be_checked()
                    await page.locator('#apply').click()
                    await expect(page.locator('#status')).to_contain_text('connector-login network')
                    await expect(page.locator('#enabled')).to_be_checked()
                    await capture('missing-token')
                    token.return_value = True
                    await page.locator('#apply').click()
                    await expect(page.locator('#review')).to_be_visible()
                    await expect(page.locator('#review-help')).to_contain_text('Instructions for the coding agent')
                    await page.locator('#change summary').filter(has_text='Allowed requests').click()
                    await expect(page.locator('#change')).to_contain_text('https://builds.example.test/status')
                    assert prepared[-1]['changes']['connector_operations'] == {'network':['status']}
                    await capture('connector-review')
                    job = {'id':'grant', 'status':'running', 'title':'Build status', 'effect':'connectors'}
                    with patch.object(browser_shell, 'start_job', return_value=job), patch('ai_sandbox_factory.settings_plan.check'):
                        await page.locator('#apply').click()
                    await expect(page.locator('#status')).to_contain_text('applying')
                    connectors.snapshot(['network'], state)
                    config.update(connector_ids=['network'], connector_operations={'network':['status']})
                    current['job'] = {**job, 'status':'succeeded', 'completion':'Build status access saved.',
                        'steps':[{'id':'configuration','label':'Apply settings','status':'completed'}]}; refresh()
                    await expect(page.locator('#status')).to_contain_text('access saved', timeout=10000)
                    await expect(page.locator('#apply')).to_be_disabled()
                    # Installed changes do not rewrite a sandbox's saved manifest.
                    manifest['operations']['status'] = 'https://changed.example.test/status'
                    write_json(installed / 'network/connector.json', manifest); refresh()
                    await page.locator('#section-back').click(); await row.click()
                    await expect(page.locator('#operations')).to_contain_text('https://builds.example.test/status')
                    await page.locator('#enabled').uncheck(); await page.locator('#apply').click()
                    assert prepared[-1]['changes']['connector_ids'] == []
                    await expect(page.locator('#change')).to_contain_text('Off')
                    await page.locator('#edit-change').click(); await page.locator('#discard').click()
                    print('PASS dynamic discovery, reserved names, nested drafts, missing token/retry, exact grants, saved snapshot and disconnect', flush=True)

                    # Built-in adapters use the same renderer, including rows and conditional fields.
                    await page.locator('#section-back').click()
                    await page.locator('[data-connector="connector:ssh"]').click()
                    await page.locator('[data-field-group=ssh-destinations] > summary').click()
                    await page.get_by_role('button', name='Add destination').click()
                    for key,value in {'alias':'build', 'user':'developer', 'hostname':'build.example.test', 'port':'2222'}.items():
                        await page.locator(f'#hosts [data-column={key}]').fill(value)
                    await page.locator('[data-field-group=git-identity] > summary').click()
                    await page.locator('#git_enabled').check()
                    await page.locator('#git_name').fill('Example Developer'); await page.locator('#git_email').fill('developer@example.test')
                    await page.get_by_role('button', name='Add destination').click()
                    for key,value in {'alias':'staging', 'user':'developer', 'hostname':'staging.example.test', 'port':'22'}.items():
                        await page.locator(f'#hosts [data-column={key}]').last.fill(value)
                    await page.locator('.panel-content').evaluate('(node) => node.scrollTop = 0')
                    await capture('ssh-git')
                    with patch('ai_sandbox_factory.sandbox_ssh.trusted_keys', return_value=['ssh-ed25519 AAAA']):
                        await page.locator('#apply').click()
                        await expect(page.locator('#review')).to_be_visible()
                    await capture('ssh-review')
                    await page.set_viewport_size({'width':320,'height':568}); await capture('320-ssh-review')
                    await page.set_viewport_size({'width':1440,'height':900})
                    await page.locator('#edit-change').click()
                    await page.locator('#section-back').click(); await page.locator('[data-connector="connector:aws"]').click()
                    await expect(page.locator('#role')).to_be_hidden()
                    await page.locator('#access_profile').select_option('custom')
                    await page.locator('#profile').fill('development')
                    await page.locator('#role').fill('arn:aws:iam::123456789012:role/Development')
                    await page.locator('#region').fill('eu-west-1')
                    await page.get_by_role('button', name='Add permission').click()
                    await page.locator('#grants [data-column=action]').fill('ec2:DescribeRegions')
                    await page.locator('#grants [data-column=resource]').fill('*')
                    await page.get_by_role('button', name='Add permission').click()
                    await page.locator('#grants [data-column=action]').last.fill('logs:DescribeLogStreams')
                    await page.locator('#grants [data-column=resource]').last.fill('arn:aws:logs:eu-west-1:123456789012:log-group:project-development-long-name-for-rendering-checks:*')
                    await capture('aws-custom')
                    await page.locator('#apply').click()
                    await expect(page.locator('#review')).to_be_visible()
                    assert prepared[-1]['changes']['aws_access']['grants'][0] == {'Action':'ec2:DescribeRegions', 'Resource':'*'}
                    await capture('aws-review')
                    await page.set_viewport_size({'width':320,'height':568}); await capture('320-aws-review')
                    await page.locator('#change details').last.scroll_into_view_if_needed()
                    await capture('320-aws-permissions')
                    await page.set_viewport_size({'width':1440,'height':900})
                    await page.locator('#edit-change').click()
                    await page.locator('#access_profile').select_option('off')
                    await expect(page.locator('#role')).to_be_hidden()
                    # SSH edits remain in the global draft after reverting AWS.
                    await expect(page.locator('#apply')).to_be_enabled()
                    await page.locator('#section-back').click()
                    await expect(page.locator('[data-connector="connector:aws"]')).not_to_have_class('connector-row nav-dirty')
                    await page.locator('[data-connector="connector:ssh"]').click()
                    await expect(page.locator('#hosts [data-column=hostname]').first).to_have_value('build.example.test')
                    for width,height in ((390,844),(320,568)):
                        await page.set_viewport_size({'width':width,'height':height})
                        await capture(f'{width}-ssh')
                        await page.locator('#hosts .data-row').first.scroll_into_view_if_needed()
                        await capture(f'{width}-ssh-row')
                        await page.locator('#section-back').click(); await capture(f'{width}-connectors')
                        await page.locator('[data-connector="connector:aws"]').click()
                        await page.locator('#access_profile').select_option('custom'); await capture(f'{width}-aws')
                        await page.locator('#section-back').click()
                        await page.locator('[data-connector="connector:network"]').click(); await capture(f'{width}-external')
                        await page.locator('#section-back').click(); await page.locator('[data-connector="connector:ssh"]').click()
                    assert not errors, errors
                    print('PASS shared row controls, conditional AWS fields, hidden-field submission, independent drafts and narrow layouts', flush=True)
                    await page.set_viewport_size({'width':1440,'height':900})
                    # Isolate the completion-order scenario from deliberately
                    # retained connector drafts exercised above.
                    await page.reload()
                    await page.locator('#handle').click()
                    await page.locator('#settings').click()
                    await page.locator('[data-section=resources]').click()
                    current['editor'] = 'data:text/html,<p>Editor fixture</p>'
                    current['editor_revision'] = 'fixture-before-replacement'
                    await expect(page.locator('#editor')).to_have_attribute('src',current['editor'],timeout=10000)
                    await page.evaluate("""() => {
                        window.editorReloads = 0;
                        new MutationObserver(entries => { window.editorReloads += entries.length; })
                            .observe(document.querySelector('#editor'), {attributes:true, attributeFilter:['src']});
                    }""")
                    for index,outcome in enumerate(('succeeded','failed')):
                        await page.locator('#memory').fill(f'{index + 2}g')
                        await page.locator('#apply').click()
                        await expect(page.locator('#review')).to_be_visible()
                        terminal = {'id':f'immediate-{index}', 'status':outcome, 'effect':'replace',
                                    'title':'Resources', 'completion':'Resources saved.',
                                    'steps':[{'id':'configuration','label':'Apply settings',
                                              'status':'completed' if outcome == 'succeeded' else 'failed'}],
                                    'error':'Synthetic update failed (exit 7). Previous sandbox restored.'}
                        def finish(*args):
                            if outcome == 'succeeded': config['memory'] = f'{index + 2}g'
                            current['editor_revision'] = f'fixture-after-replacement-{index}'
                            current['job'] = terminal; refresh(); return terminal
                        with patch.object(browser_shell, 'start_job', side_effect=finish), patch('ai_sandbox_factory.settings_plan.check'):
                            await page.locator('#apply').click()
                        await expect(page.locator('#status')).to_contain_text('Resources saved.' if outcome == 'succeeded' else 'Previous sandbox restored')
                        await page.wait_for_function('expected => window.editorReloads >= expected',arg=index + 1)
                        if outcome == 'succeeded':
                            await expect(page.locator('#memory')).to_have_value('2g',timeout=10000)
                            await expect(page.locator('#apply')).to_be_disabled()
                            await expect(page.locator('#status')).to_have_text('Resources saved.')
                        else: await expect(page.locator('#memory')).to_have_value('3g')
                    assert not errors, errors
                    print('PASS immediately completed success/failure receipts show their result and reconnect the editor', flush=True)
                    config['ssh'] = {'hosts':[{'alias':'build', 'user':'developer', 'hostname':'build.example.test',
                                              'port':22, 'host_keys':['ssh-ed25519 AAAA']}]}
                    current['job'] = None; refresh()
                    await page.reload(); await page.locator('#handle').click(); await page.locator('#settings').click()
                    await page.locator('[data-section=connectors]').click()
                    await page.locator('[data-connector="connector:ssh"]').click()
                    await expect(page.locator('#refresh_host_keys')).not_to_be_checked()
                    await capture('ssh-existing')
                    await page.locator('#refresh_host_keys').check()
                    with patch('ai_sandbox_factory.sandbox_ssh.trusted_keys', return_value=['ssh-ed25519 BBBB']):
                        await page.locator('#apply').click()
                        await expect(page.locator('#review')).to_be_visible()
                    await expect(page.locator('#change')).to_contain_text('Trusted SSH host keys')
                    await expect(page.locator('#change')).to_contain_text('ssh-ed25519 BBBB')
                    await capture('ssh-key-review')
                    print('PASS explicit host-key refresh has a visible before-and-after review', flush=True)
                finally:
                    await browser.close(); server.close(); await server.wait_closed()
                    await asyncio.gather(*list(shell.tasks))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('--output', type=Path, required=True)
    asyncio.run(check(parser.parse_args().output))

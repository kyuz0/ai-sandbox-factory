"""Rendered combined settings drafts and owned job results, without live containers."""
import argparse
import asyncio
import copy
from pathlib import Path
import tempfile
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from ai_sandbox_factory import browser_shell, sandbox, settings_controls
from ai_sandbox_factory.sandbox_options import options, write_json


async def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-combined-browser-') as temporary:
        root = Path(temporary)
        state = root / 'demo'
        state.mkdir()
        locks = root / 'locks'
        locks.mkdir()
        config = {'name': 'demo', 'engine': 'podman', 'workspace': str(root), 'network': 'allowlist',
                  'options': options(), 'memory': '8g', 'subagents': False}
        write_json(state / 'config.json', config)
        (state / 'allowlist.txt').write_text('example.test:443\n')
        shell = browser_shell.Shell(state)
        job, launched = None, []

        async def snapshot():
            return {'name': 'demo', 'network': config['network'], 'editor': None,
                    'controls': settings_controls.describe(config, state), 'job': copy.deepcopy(job)}

        def start(_state, plan):
            nonlocal job
            launched.append(copy.deepcopy(plan))
            job = {'id': f'{len(launched):032x}', 'status': 'running', 'operation': 'batch',
                   'title': plan['title'], 'effect': plan['runtime_effect'], 'completion': plan['completion'],
                   'steps': [{'id': 'configuration', 'label': 'Apply settings', 'status': 'running'}]}
            return copy.deepcopy(job)

        def finish(*, package_failure=False):
            plan = launched[-1]
            changes = copy.deepcopy(plan['changes'])
            if 'allowlist' in changes:
                (state / 'allowlist.txt').write_text(changes.pop('allowlist'))
            config.update(changes)
            write_json(state / 'config.json', config)
            job['steps'][0]['status'] = 'completed'
            job['status'] = 'failed' if package_failure else 'succeeded'
            if package_failure:
                job['error'] = 'Package installation failed (exit 100): synthetic repository unavailable. Review the remaining packages.'
                job['steps'].append({'id': 'packages', 'label': 'Install system packages', 'status': 'failed',
                                     'error': job['error']})

        shell.snapshot = snapshot
        server = await asyncio.start_server(shell.handle, '127.0.0.1', 0)
        shell.url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        with patch.object(browser_shell.operation_locks, 'private_runtime_dir', return_value=locks), \
                patch.object(browser_shell, 'start_job', side_effect=start), \
                patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}):
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                page = await browser.new_page(viewport={'width': 1200, 'height': 800})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                try:
                    async def check_dismissal():
                        await page.locator('#dismiss-status').click()
                        # Wait for a full polling cycle. An unchanged job must stay dismissed.
                        await page.wait_for_event('response', predicate=lambda reply: reply.url.endswith('/state'))
                        await page.wait_for_event('request', predicate=lambda request: request.url.endswith('/state'))
                        await expect(page.locator('#status')).to_be_empty()

                    await page.goto(shell.pair())
                    await expect(page).to_have_title('demo · Factory')
                    await page.locator('#handle').click()
                    await page.locator('#settings').click()
                    search = page.locator('[data-section=web-search]')
                    await search.click()
                    await page.locator('#enabled').check()
                    await expect(search.locator('.nav-value')).to_have_text('On')
                    await page.locator('[data-section=destinations]').click()
                    await page.get_by_role('checkbox', name='Allow all Developer services', exact=True).check()
                    await page.get_by_role('checkbox', name='Allow all Topics', exact=True).check()
                    destinations = page.locator('[data-section=destinations]')
                    await expect(destinations.locator('.nav-value')).to_have_text('22 categories · 1 custom')
                    await expect(search.locator('.nav-value')).to_have_text('On')
                    await page.screenshot(path=str(output / 'pending-categories.png'))
                    await page.locator('#discard').click()
                    await expect(destinations.locator('.nav-value')).to_have_text('0 categories · 1 custom')
                    await search.click()
                    await page.locator('#discard').click()
                    await expect(search.locator('.nav-value')).to_have_text('Off')
                    await page.locator('[data-section=features]').click()
                    await page.locator('#subagents').check()
                    await page.locator('[data-section=resources]').click()
                    await page.locator('#memory').fill('16g')
                    await page.locator('[data-section=directory]').click()
                    await expect(page.locator('#apply')).to_be_enabled()
                    await expect(page.locator('[data-section=features] .changed-label')).to_have_text('Changed')
                    await expect(page.locator('[data-section=resources] .changed-label')).to_have_text('Changed')
                    await page.locator('#apply').click()
                    await expect(page.locator('#review')).to_be_visible()
                    await expect(page.locator('#change .review-group h3')).to_have_text(['Pi features', 'Resources'])
                    await expect(page.locator('#change')).to_contain_text('16g')
                    await page.screenshot(path=str(output / 'combined-review-desktop.png'))
                    await page.locator('#edit-change').click()
                    await page.locator('[data-section=resources]').click()
                    await expect(page.locator('#memory')).to_have_value('16g')
                    await page.locator('#discard').click()
                    await expect(page.locator('#memory')).to_have_value('8g')
                    await expect(page.locator('#apply')).to_be_enabled()
                    await page.locator('#memory').fill('16g')
                    await page.locator('#apply').click()
                    await expect(page.locator('#review')).to_be_visible()
                    await page.locator('#apply').click()
                    await expect(page.locator('#memory')).to_be_enabled()
                    await page.locator('#memory').fill('24g')
                    finish()
                    await expect(page.locator('#status')).to_have_text('All reviewed settings changes applied.')
                    await expect(page.locator('#memory')).to_have_value('24g')
                    assert len(launched) == 1
                    assert launched[0]['changes']['subagents'] is True
                    assert launched[0]['changes']['memory'] == '16g'
                    await expect(page.locator('#apply')).to_be_enabled()

                    await page.locator('[data-section=packages]').click()
                    await page.locator('#packages').fill('jq poppler-utils')
                    await page.locator('#apply').click()
                    await expect(page.locator('#change .review-group h3')).to_have_text(['Resources', 'Install system packages'])
                    for group in await page.locator('#change .review-group').all():
                        await expect(group).not_to_contain_text('Package scripts can run')
                    information = page.locator('#review-help details').filter(has=page.get_by_text('More information', exact=True))
                    await expect(information.locator('ul')).not_to_be_visible()
                    await information.locator('summary').click()
                    await expect(information.locator('ul')).to_be_visible()
                    await information.locator('summary').click()
                    await expect(page.locator('#effect')).to_contain_text('Package scripts can run as root')
                    await page.locator('#apply').click()
                    await expect(page.locator('#status')).to_contain_text('applying')
                    await check_dismissal()
                    finish(package_failure=True)
                    await expect(page.locator('#status')).to_contain_text('exit 100')
                    await expect(page.locator('#job-steps')).to_contain_text('Apply settings: Completed')
                    await expect(page.locator('#job-steps')).to_contain_text('Install system packages: Failed')
                    await expect(page.locator('#packages')).to_have_value('jq poppler-utils')
                    await page.locator('[data-section=resources]').click()
                    await expect(page.locator('#memory')).to_have_value('24g')
                    await expect(page.locator('#apply')).to_be_enabled()
                    await page.locator('#apply').click()
                    await expect(page.locator('#change .review-group h3')).to_have_text(['Install system packages'])
                    await page.set_viewport_size({'width': 390, 'height': 844})
                    await expect(page.locator('#apply')).to_be_visible()
                    await page.screenshot(path=str(output / 'remaining-packages-narrow.png'))
                    assert len(launched) == 2, 'A failed install must wait for another explicit Apply.'

                    await page.set_viewport_size({'width':1200,'height':800})
                    await page.locator('#edit-change').click()
                    await page.locator('[data-section=packages]').click()
                    await page.locator('#discard').click()
                    await page.locator('[data-section=web-search]').click()
                    await page.locator('[data-connector=search-add]').click()
                    await page.locator('[data-connector="search-provider:openai"]').click()
                    await page.locator('#endpoint').fill('https://a.example/v1/responses')
                    await page.locator('#api_key').fill('synthetic-a')
                    await page.locator('#apply').click()
                    await expect(page.locator('#review')).to_be_visible()
                    await page.locator('#apply').click()
                    await expect(page.locator('#endpoint')).to_be_enabled()
                    await page.locator('#endpoint').fill('https://b.example/v1/responses')
                    await expect(page.locator('#api_key')).to_have_value('')
                    await page.locator('#api_key').fill('synthetic-b')
                    finish()
                    job.update(status='failed',error='Synthetic key save failed (exit 8): helper unavailable. Retry.')
                    job['steps'].append({'id':'save-keys','label':'Save search keys','status':'failed'})
                    await expect(page.locator('#status')).to_contain_text('exit 8')
                    await expect(page.locator('#api_key')).to_have_value('synthetic-b')
                    await expect(page.locator('#endpoint')).to_have_value('https://b.example/v1/responses')
                    await page.locator('#apply').click()
                    await expect(page.locator('#review')).to_be_visible()
                    await expect(page.locator('#change')).to_contain_text('https://b.example/v1/responses')
                    assert len(launched) == 3, 'A failed key save must wait for another explicit Apply.'
                    await page.locator('#apply').click()
                    await expect(page.locator('#status')).to_contain_text('applying')
                    diagnostic = 'Error: EACCES: permission denied, open /opt/sandbox/provider-runner.mjs' + '\n  at node:fs:625' * 50
                    job.update(status='failed', error="Command ['podman', 'build', '" + 'x'*500 + "'] returned exit status 2.",
                               steps=[{'id':'configuration','label':'Apply settings','status':'failed','error':diagnostic}])
                    await expect(page.locator('#status')).to_contain_text('failed to apply')
                    await expect(page.locator('#status')).not_to_contain_text('podman')
                    await expect(page.locator('#job-steps')).not_to_contain_text('node:fs')
                    await expect(page.locator('#job-output summary')).to_be_focused()
                    await page.keyboard.press('Enter')
                    await expect(page.locator('#job-output pre')).to_contain_text('node:fs')
                    await expect(page.locator('#job-output pre')).to_contain_text('podman')
                    for width in (1440, 820, 390):
                        await page.set_viewport_size({'width': width, 'height': 844})
                        for fraction in (0, 0.5, 1):
                            await page.locator('.panel-content').evaluate('(el, f) => {el.scrollTop = el.scrollHeight*f}', fraction)
                            for selector in ('#close', '#cancel', '#apply', '#dismiss-status'):
                                await expect(page.locator(selector)).to_be_in_viewport(ratio=1)
                            assert await page.locator('.panel-content').evaluate('el => el.scrollWidth <= el.clientWidth + 1')
                        await page.screenshot(path=str(output / f'failure-{width}.png'))
                    await expect(page.locator('#job-output pre')).to_contain_text('node:fs')
                    await expect(page.locator('#api_key')).to_have_value('synthetic-b')
                    await check_dismissal()
                    for width in (1440, 820, 390):
                        await page.set_viewport_size({'width': width, 'height': 844})
                        await page.keyboard.press('Escape')
                        await expect(page.locator('#drawer')).to_be_hidden()
                        await expect(page.locator('#handle')).to_be_focused()
                        await page.keyboard.press('Enter')
                        await page.locator('#settings').press('Enter')
                        await search.click()
                        await page.locator('[data-connector="search-provider:openai"]').click()
                        await expect(page.locator('#api_key')).to_have_value('synthetic-b')
                        await expect(page.locator('#status')).to_be_empty()
                    assert len(launched) == 4
                    assert not errors, errors
                    print('PASS grouped multi-section review, Back, section discard, owned drafts, partial results, endpoint-bound keys and narrow actions', flush=True)
                finally:
                    await browser.close()
                    server.close()
                    await server.wait_closed()
                    await asyncio.gather(*list(shell.tasks))
                    shell.request_service.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    arguments = parser.parse_args()
    asyncio.run(check(arguments.output))

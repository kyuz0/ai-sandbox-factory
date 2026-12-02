"""Repository browser forms and drafts with synthetic host settings; no account access."""
import argparse
import asyncio
import copy
from pathlib import Path
import tempfile

from playwright.async_api import async_playwright, expect
from ai_sandbox_factory import browser_shell, repositories, settings_controls
from ai_sandbox_factory.sandbox_options import options, write_json


async def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-repository-web-') as folder:
        state = Path(folder) / 'example'
        state.mkdir()
        config = {'name':'example', 'primary_agent':'pi', 'network':'allowlist', 'subagents':False,
                  'options':options(), 'repositories':repositories.settings([{'url':'https://github.com/example/project'}])}
        write_json(state / 'config.json', config)
        (state / 'allowlist.txt').write_text('')
        shell = browser_shell.Shell(state)
        current = {'name':'example', 'network':'allowlist', 'controls':settings_controls.describe(config, state), 'editor':None, 'job':None}
        async def snapshot():
            return copy.deepcopy(current)
        shell.snapshot = snapshot
        server = await asyncio.start_server(shell.handle, '127.0.0.1', 0)
        shell.url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        async with async_playwright() as runtime:
            browser = await runtime.chromium.launch()
            page = await browser.new_page(viewport={'width':1440, 'height':900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
            try:
                await page.goto(shell.pair())
                assert page.url.startswith(shell.url)
                assert await page.title()
                await page.locator('#handle').click()
                await page.locator('#settings').click()
                await page.locator('[data-section=connectors]').click()
                await page.locator('[data-connector="connector:ssh"]').click()
                await expect(page.locator('#apply')).to_be_disabled()
                await expect(page.locator('#repositories .data-row')).to_have_count(1)
                await expect(page.locator('input[type=password]')).to_have_count(0)
                await expect(page.locator('#known_hosts')).to_be_hidden()
                await expect(page.locator('#git_name')).to_be_hidden()
                row = page.locator('#repositories .data-row').first
                await expect(row.locator('[data-column=forge]')).to_be_hidden()
                await row.locator('[data-column=url]').fill('https://github.com./example/project')
                await expect(row.locator('[data-column=forge]')).to_be_hidden()
                await expect(row.locator('[data-column=forge]')).to_have_value('github')
                await row.locator('[data-column=url]').fill('https://github.com/example/project')
                await row.locator('[data-column=mode]').select_option('read')
                await expect(page.locator('#apply')).to_be_enabled()
                await row.locator('.row-advanced summary').click()
                await expect(row.locator('[data-column=issues]')).to_be_hidden()
                await row.locator('[data-column=mode]').select_option('contribute')
                await row.locator('[data-column=issues]').check()
                await row.locator('[data-column=branch_prefix]').fill('agent/')
                assert await row.locator('[data-column=issues]').is_checked()
                await page.screenshot(path=str(output / 'repository-edited.png'))
                await page.locator('.credential-setup summary').click()
                await expect(page.locator('.credential-setup')).to_contain_text('repository-login example https://github.com/example/project')
                await page.set_viewport_size({'width':390, 'height':844})
                await page.screenshot(path=str(output / 'repository-narrow.png'))
                assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                await page.locator('#section-back').click()
                await page.locator('[data-connector="connector:ssh"]').click()
                row = page.locator('#repositories .data-row').first
                await expect(row.locator('[data-column=branch_prefix]')).to_have_value('agent/')
                await expect(row.locator('[data-column=issues]')).to_be_checked()
                # A distinct self-hosted service requires a choice instead of a guess.
                await row.locator('[data-column=url]').fill('https://code.example.test/team/project')
                await expect(row.locator('[data-column=forge]')).to_be_visible()
                await expect(row.locator('[data-column=forge]')).to_have_value('')
                await row.locator('[data-column=forge]').select_option('gitlab')
                await page.locator('#help summary').click()
                await expect(page.locator('#help-content')).to_contain_text('protect branches and tags')
                await expect(page.locator('#help-content')).to_contain_text('GitLab')
                await expect(page.locator('#help-content')).to_contain_text('Reporter')
                await page.screenshot(path=str(output / 'repository-help.png'))
                assert not errors, errors
                print('PASS browser identity, populated form, no phantom draft, typed row values, service detection, retained draft, token command, narrow layout and console', flush=True)
            finally:
                await browser.close()
                server.close()
                await server.wait_closed()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    asyncio.run(check(parser.parse_args().output))

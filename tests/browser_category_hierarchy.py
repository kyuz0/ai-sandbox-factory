"""Website category hierarchy, bulk selection and drafts through the production browser shell."""
import argparse
import asyncio
import copy
from pathlib import Path
import tempfile

from playwright.async_api import async_playwright, expect
from ai_sandbox_factory import browser_shell, network_groups, settings_controls
from ai_sandbox_factory.sandbox_options import options, write_json
from browser_geometry import visible_box_async


def exercise_real_categories(state, page, section, apply, editor, output, chat, passed):
    """Use the normal reviewed worker to select and clear an entire category group."""
    import json
    from playwright.sync_api import expect as expect_sync
    from ai_sandbox_factory import browser_editor
    composer = next(frame.get_by_label('Message Pi', exact=True) for frame in page.frames
                    if frame.get_by_label('Message Pi', exact=True).count())
    draft = composer.evaluate('(node)=>node.value ?? node.textContent')
    section('destinations')
    for row in network_groups.category_sections():
        expect_sync(page.get_by_role('button', name=row['label'], exact=True)).to_be_visible()
    authentication = page.get_by_role('checkbox', name='Allow all Authentication', exact=True)
    authentication.check()
    page.screenshot(path=str(output / 'category-groups-selected.png'))
    before = browser_editor.runtime(state)['container']
    document = page.frames[1].evaluate('performance.timeOrigin')
    apply('Allowed destinations updated.')
    saved = json.loads((state / 'config.json').read_text())
    expected = {value for row in network_groups.category_sections() if row['id'] == 'auth' for _, value in row['choices']}
    assert set(saved['options']['website_groups']) == expected
    assert set(saved['website_groups']) == expected
    assert browser_editor.runtime(state)['container'] == before
    assert composer.evaluate('(node)=>node.value ?? node.textContent') == draft
    assert browser_editor.runtime(state)['url'] == editor
    assert page.frames[1].evaluate('performance.timeOrigin') == document
    authentication.uncheck()
    apply('Allowed destinations updated.')
    assert json.loads((state / 'config.json').read_text())['options']['website_groups'] == []
    assert browser_editor.runtime(state)['container'] == before
    # Show partial, complete and empty groups together, including nested choices.
    page.get_by_role('button', name='Developer services', exact=True).click()
    page.locator('[data-choice-group=dev] input[data-choice-value]').first.check()
    page.get_by_role('button', name='Developer services', exact=True).click()
    authentication.check()
    page.get_by_role('button', name='Authentication', exact=True).click()
    page.locator('#website_groups').scroll_into_view_if_needed()
    page.screenshot(path=str(output / 'category-groups-hierarchy.png'))
    page.set_viewport_size({'width': 390, 'height': 844})
    page.screenshot(path=str(output / 'category-groups-narrow.png'))
    page.set_viewport_size({'width': 1440, 'height': 900})
    page.locator('#discard').click()
    page.locator('#close').click(); chat()
    passed('group select-all and clear-all apply exact category rules through the real worker; original editor and FrostPi draft preserved')


async def check(output):
    output.mkdir(parents=True, exist_ok=True)
    sections = network_groups.category_sections()
    names = {row['id']: [value for _, value in row['choices']] for row in sections}
    baseline = [names['dev'][0], names['auth'][0]]
    with tempfile.TemporaryDirectory(prefix='factory-category-hierarchy-') as temporary:
        state = Path(temporary) / 'example'; state.mkdir()
        config = {'name': 'example', 'primary_agent': 'pi', 'engine': 'podman', 'network': 'allowlist',
                  'options': options({'website_groups': baseline}), 'memory': '8g'}
        write_json(state / 'config.json', config)
        (state / 'allowlist.txt').write_text('example.test:443')
        shell = browser_shell.Shell(state)
        async def snapshot():
            return {'name': 'example', 'network': 'allowlist', 'controls': settings_controls.describe(config, state), 'editor': None, 'job': None}
        received = []
        async def preview(body):
            received.append(copy.deepcopy(body))
            return {'id': 'category-review', 'runtime_effect': 'live-network', 'notes': [], 'summary': []}
        shell.snapshot = snapshot; shell.preview = preview
        server = await asyncio.start_server(shell.handle, '127.0.0.1', 0)
        shell.url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page(viewport={'width': 1440, 'height': 900})
            errors = []; page.on('pageerror', lambda error: errors.append(str(error)))
            async def open_categories():
                if await page.locator('#toolbar').is_hidden(): await page.locator('#handle').click()
                if await page.locator('#drawer').is_hidden(): await page.locator('#settings').click()
                if await page.locator('#categories').is_hidden(): await page.locator('#section-back').click()
                await page.locator('[data-section=destinations]').click()
            def category(key): return page.locator(f'[data-choice-group={key}]')
            def members(key): return category(key).locator('input[data-choice-value]')
            def bulk(key): return category(key).get_by_role('checkbox', name='Allow all ' + next(row['label'] for row in sections if row['id'] == key))
            async def selected(): return await page.locator('#website_groups input[data-choice-value]:checked').evaluate_all('(nodes)=>nodes.map(node=>node.value)')
            try:
                await page.goto(shell.pair()); await open_categories()
                assert await page.locator('.choice-group-disclosure').evaluate_all('(nodes)=>nodes.map(node=>node.getAttribute("aria-label"))') == [row['label'] for row in sections]
                assert set(await selected()) == set(baseline)
                for key in ('dev', 'auth'):
                    assert await bulk(key).evaluate('(node)=>node.indeterminate')
                    await expect(bulk(key)).not_to_be_checked()
                await expect(bulk('ut1')).not_to_be_checked()
                await expect(page.locator('#apply')).to_be_disabled()
                dev_toggle = category('dev').get_by_role('button', name='Developer services', exact=True)
                await dev_toggle.focus(); await page.keyboard.press('Enter')
                await expect(dev_toggle).to_have_attribute('aria-expanded', 'true')
                await members('dev').nth(1).focus(); await page.keyboard.press('Space')
                await expect(page.locator('#apply')).to_be_enabled()
                await bulk('dev').check()
                assert set(await selected()) == set(names['dev'] + [baseline[1]])
                await expect(bulk('dev')).to_be_checked()
                assert not await bulk('dev').evaluate('(node)=>node.indeterminate')
                await members('dev').first.uncheck()
                assert await bulk('dev').evaluate('(node)=>node.indeterminate')
                await bulk('dev').click(); await bulk('dev').uncheck()
                assert await selected() == [baseline[1]]
                search = page.get_by_role('searchbox', name='Search website categories')
                await search.fill('python')
                await expect(category('dev')).to_be_visible()
                await expect(category('auth')).to_be_hidden()
                await bulk('dev').check()
                assert set(await selected()) == set(names['dev'] + [baseline[1]])
                await search.fill('NO MATCH SYNTHETIC')
                await expect(page.locator('.no-results')).to_be_visible()
                assert set(await selected()) == set(names['dev'] + [baseline[1]])
                await search.fill('')
                await expect(dev_toggle).to_have_attribute('aria-expanded', 'true')
                await search.fill('   ')
                await dev_toggle.click()
                await expect(dev_toggle).to_have_attribute('aria-expanded', 'false')
                await search.fill('')
                await page.locator('#discard').click()
                assert set(await selected()) == set(baseline)
                await expect(page.locator('#apply')).to_be_disabled()
                await search.fill('Authentication')
                await expect(category('auth')).to_be_visible()
                assert await members('auth').count() == len(names['auth'])
                await bulk('auth').check()
                expected = set(names['auth'] + [baseline[0]])
                assert set(await selected()) == expected
                await page.locator('[data-section=resources]').click()
                await page.locator('[data-section=destinations]').click()
                await expect(page.get_by_role('searchbox', name='Search website categories')).to_have_value('Authentication')
                await expect(bulk('auth')).to_be_checked()
                assert set(await selected()) == expected
                await page.locator('#apply').click()
                await expect(page.locator('#review')).to_be_visible()
                assert len(received) == 1
                assert set(received[0]) == {'sections'}, received[0]
                change, = received[0]['sections']
                assert change['section'] == 'destinations', change
                assert set(change['values']) == {'website_groups'}, change
                selected_groups = change['values']['website_groups']
                assert set(selected_groups) == expected, selected_groups
                assert len(selected_groups) == len(expected), selected_groups
                assert 'on' not in selected_groups
                await page.locator('#edit-change').click()
                assert set(await selected()) == expected
                await page.locator('#close').click(); await open_categories()
                assert set(await selected()) == expected
                await page.locator('#discard').click()
                assert set(await selected()) == set(baseline)
                await expect(page.locator('#apply')).to_be_disabled()
                print('PASS hierarchy, keyboard, partial/all/none, filtered bulk selection, draft navigation, review payload and discard', flush=True)
                for width, height in ((1440, 900), (768, 900), (390, 844), (320, 568)):
                    await page.set_viewport_size({'width': width, 'height': height})
                    await page.reload(); await open_categories()
                    await page.locator('#website_groups').scroll_into_view_if_needed()
                    assert await page.locator('.choice-group').count() == 4
                    await page.screenshot(path=str(output / f'{width}-groups.png'))
                    for row in sections:
                        await category(row['id']).get_by_role('button', name=row['label'], exact=True).click()
                        await expect(category(row['id']).locator('.choice-group-members')).to_be_visible()
                        assert await members(row['id']).count() == len(names[row['id']])
                    marketplace = category('hermes').get_by_role('checkbox', name='Hermes Marketplace', exact=True)
                    clawhub = category('hermes').get_by_role('checkbox', name='ClawHub', exact=True)
                    await marketplace.check()
                    await expect(clawhub).not_to_be_checked()
                    assert await bulk('hermes').evaluate('(node)=>node.indeterminate')
                    assert set(await selected()) == {*baseline, 'hermes-marketplace'}
                    await bulk('hermes').check()
                    await expect(clawhub).to_be_checked()
                    await bulk('hermes').uncheck()
                    assert set(await selected()) == set(baseline)
                    await category('dev').locator('.choice-group-heading').scroll_into_view_if_needed()
                    await page.locator('.choice-groups').evaluate('(node)=>node.scrollTop=0')
                    parent = await visible_box_async(bulk('dev'))
                    child = await visible_box_async(members('dev').first)
                    assert child['x'] > parent['x'], (width, parent, child)
                    assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    await page.screenshot(path=str(output / f'{width}-expanded.png'))
                await page.emulate_media(forced_colors='active', reduced_motion='reduce')
                await page.set_viewport_size({'width': 390, 'height': 844})
                await page.reload(); await open_categories()
                await page.locator('#website_groups').scroll_into_view_if_needed()
                assert await bulk('dev').evaluate('(node)=>node.indeterminate')
                await bulk('auth').check()
                await page.screenshot(path=str(output / 'forced-colors.png'))
                assert not errors, errors
                print('PASS desktop/tablet/mobile hierarchy, expansion, indentation and no page errors', flush=True)
            finally:
                await browser.close()
                server.close(); await server.wait_closed()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    asyncio.run(check(parser.parse_args().output))

"""Compact native manager layouts, bounded menus and realistic Library cards."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager_http, registry, sandbox, settings_plan, web_access
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_action_groups, assert_page_width
from test_manager import ManagerFixture


class Fixture(ManagerFixture, unittest.TestCase):
    pass


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    fixture = Fixture()
    try:
        fixture.setUp()
        with ExitStack() as cleanup:
            cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(fixture.root / 'host-config'), SANDBOX_REGISTRY_DIR=str(fixture.root / 'registry')))
            fixture.config['profile'] = sandbox.load_profile('base')
            fixture.config['options'] = {'web_access': web_access.settings({'enabled': True, 'providers': {'exa': {'has_key': True}}})}
            write_json(fixture.state / 'config.json', fixture.config)
            cleanup.enter_context(patch.object(fixture.app.service, 'preview_settings', autospec=True,
                return_value={'revision': settings_plan.revision(fixture.state), 'notes': [], 'runtime_effect': 'replace'}))
            source = fixture.root / 'source'
            source.mkdir()
            write_json(source / 'profile.json', {'name': 'fixture-profile', 'description': 'Development tools, reference libraries and presentation conversion tools for a realistic long Library description.'})
            (source / 'profile.md').write_text('Use synthetic fixtures.')
            (source / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
            registry.add('profile', 'long-profile-name-for-layout', str(source))
            cleanup.enter_context(patch.object(fixture.app.service, 'inventory', autospec=True, return_value=[{
                'name': name, 'workspace': str(fixture.root / ('project-' + name)), 'profile': 'base',
                'config': {**fixture.config, 'name': name}, 'dev': 'running', 'settings_request': {},
            } for name in ('example', 'another-sandbox')]))
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            http = manager_http.HTTP(fixture.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=fixture.app)
            server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < deadline, 'Layout controller did not become ready'
                    time.sleep(.01)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        page = browser.new_page(viewport={'width': 1536, 'height': 1024}, reduced_motion='reduce')
                        errors = []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
                        page.goto(http.pair())
                        expect(page).to_have_title('AI Sandbox Factory')
                        expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
                        navigation = page.get_by_role('navigation', name='Main navigation')
                        row = page.get_by_role('row').filter(has=page.get_by_text('example', exact=True))
                        trigger = row.get_by_role('button', name='More actions for example', exact=True)
                        before = row.bounding_box()
                        assert before and before['height'] > 0
                        trigger.click()
                        menu = page.get_by_role('menu', name='Actions for example', exact=True)
                        expect(menu).to_be_visible()
                        expect(menu.get_by_role('menuitem')).to_have_count(6)
                        after = row.bounding_box()
                        assert after and abs(after['height'] - before['height']) <= 1, 'Opening actions changed the row layout'
                        assert_action_groups(page)
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'dashboard-menu-desktop.png'))
                        page.keyboard.press('End')
                        expect(menu.get_by_role('menuitem', name='Delete sandbox', exact=True)).to_be_focused()
                        page.keyboard.press('Home')
                        expect(menu.get_by_role('menuitem', name='Troubleshooting', exact=True)).to_be_focused()
                        page.keyboard.press('Escape')
                        expect(menu).not_to_be_visible()
                        expect(trigger).to_be_focused()
                        trigger.press('ArrowUp')
                        expect(page.get_by_role('menuitem', name='Delete sandbox', exact=True)).to_be_focused()
                        page.get_by_role('heading', name='Sandboxes', exact=True).click()
                        expect(menu).not_to_be_visible()
                        page.get_by_role('button', name='More actions for another-sandbox', exact=True).click()
                        peer_menu = page.get_by_role('menu', name='Actions for another-sandbox', exact=True)
                        expect(peer_menu).to_be_visible()
                        # The upper trigger remains outside the lower menu's overlay.
                        trigger.click()
                        expect(peer_menu).not_to_be_visible()
                        expect(menu).to_be_visible()
                        expect(page.get_by_role('menu')).to_have_count(1)
                        page.keyboard.press('Escape')
                        page.set_viewport_size({'width': 390, 'height': 844})
                        trigger.click()
                        expect(menu).to_be_visible()
                        rect = menu.bounding_box()
                        assert rect and rect['width'] > 0 and 0 <= rect['x'] and rect['x'] + rect['width'] <= 390
                        assert rect['y'] >= 0 and rect['y'] + rect['height'] <= 844
                        assert_action_groups(page)
                        page.keyboard.press('Escape')
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        trigger.click()
                        menu.get_by_role('menuitem', name='Copy settings', exact=True).click()
                        expect(page.get_by_role('heading', name='Copy sandbox settings', exact=True)).to_be_visible()
                        expect(page.get_by_role('menu')).to_have_count(0)
                        expect(page.get_by_role('heading', name='Sandbox', exact=True)).to_have_count(1)
                        name = page.get_by_label('Sandbox name', exact=True)
                        agent = page.get_by_label('Coding agent', exact=True)
                        expect(name).to_be_visible()
                        expect(agent).to_be_visible()
                        page.set_viewport_size({'width': 1920, 'height': 1080})
                        name_box, agent_box = name.bounding_box(), agent.bounding_box()
                        assert name_box and agent_box and name_box['width'] > 0 and agent_box['width'] > 0
                        assert name_box['width'] < 400 and agent_box['width'] < 500, 'Short fields stretched across the page'
                        assert abs(name_box['y'] - agent_box['y']) <= 1, 'Related short fields did not share their desktop row'
                        assert float(page.locator('body').evaluate('element => getComputedStyle(element).fontSize').removesuffix('px')) <= 16
                        assert float(page.get_by_role('heading', level=1).evaluate('element => getComputedStyle(element).fontSize').removesuffix('px')) <= 32
                        assert_action_groups(page)
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'creation-desktop.png'))
                        page.set_viewport_size({'width': 390, 'height': 844})
                        name_box, agent_box = name.bounding_box(), agent.bounding_box()
                        assert name_box and agent_box and agent_box['y'] > name_box['y'], 'Narrow fields did not stack'
                        name.fill('retained-layout-draft')
                        group = page.locator('details.creation-group').filter(has=name)
                        group.locator(':scope > summary').click()
                        expect(name).not_to_be_visible()
                        expect(group.locator(':scope > summary')).to_contain_text('retained-layout-draft')
                        group.locator(':scope > summary').click()
                        expect(name).to_have_value('retained-layout-draft')
                        editor_group = page.locator('details.creation-group').filter(has=page.get_by_role('heading', name='Editor & browser', exact=True))
                        editor_group.locator(':scope > summary').click()
                        page.get_by_role('switch', name='Browser tools', exact=True).set_checked(True)
                        editor_group.locator(':scope > summary').click()
                        expect(editor_group.locator(':scope > summary')).to_contain_text('Browser tools: On')
                        assert_action_groups(page)
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'creation-narrow.png'))
                        navigation.get_by_role('button', name='Library', exact=True).click()
                        expect(page.get_by_role('heading', name='Profiles', exact=True)).to_be_visible()
                        card = page.locator('.library-package').filter(has=page.get_by_role('heading', name='long-profile-name-for-layout', exact=True))
                        expect(card).to_be_visible()
                        assert_action_groups(page)
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'library-narrow.png'), full_page=True)
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        assert_action_groups(page)
                        page.screenshot(path=str(output / 'library-desktop.png'))
                        navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                        row.get_by_role('button', name='Settings', exact=True).click()
                        expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
                        exa = page.locator('[data-control="search-provider:exa"]')
                        expect(exa.get_by_role('switch', name='Include this provider', exact=True)).to_be_checked()
                        help = exa.locator(':scope > details.explanation')
                        help.locator('summary').click()
                        expect(help.locator('p')).to_be_visible()
                        assert help.evaluate('element => getComputedStyle(element).borderTopWidth') == '0px', 'Help is separated from its own provider'
                        add = page.get_by_role('button', name='Add provider…', exact=True)
                        add.focus()
                        add.press('Enter')
                        choices = page.get_by_role('group', name='Available search providers', exact=True)
                        expect(choices).to_be_visible()
                        choices.get_by_role('button', name='Add SearXNG', exact=True).click()
                        provider = page.locator('[data-control="search-provider:searxng"]')
                        expect(provider.get_by_role('switch', name='Include this provider', exact=True)).to_be_focused()
                        expect(choices).to_have_count(0)
                        endpoint = provider.get_by_role('textbox', name='Server URL', exact=True)
                        expect(endpoint).to_have_accessible_description('Enter your SearXNG server URL.')
                        with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/draft')) as saved:
                            endpoint.fill('https://search.example.test')
                        assert saved.value.status == 200, saved.value.text()
                        areas = page.get_by_role('navigation', name='Settings areas')
                        areas.get_by_role('button', name='Resources & environment', exact=False).click()
                        areas.get_by_role('button', name='Network and Web Search', exact=False).click()
                        expect(endpoint).to_have_value('https://search.example.test')
                        for width in (1536, 1024, 390):
                            page.set_viewport_size({'width': width, 'height': 1024 if width > 390 else 844})
                            endpoint.scroll_into_view_if_needed()
                            assert_action_groups(page)
                            assert_page_width(page)
                            if width == 390:
                                footer = page.locator('.draft-footer')
                                first, last = footer.get_by_role('button').first.bounding_box(), footer.get_by_role('button').last.bounding_box()
                                assert first and last and first['width'] > 0 and last['width'] > 0 and abs(first['y'] - last['y']) <= 1, 'Narrow footer separates related actions into different rows'
                                status = footer.locator('.draft-summary').bounding_box()
                                assert status and status['height'] > 0 and status['y'] + status['height'] <= first['y'], 'Narrow draft status is not above its action row'
                            page.screenshot(path=str(output / f'search-providers-{width}.png'))
                        page.get_by_role('button', name='Review all changes', exact=True).click()
                        expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                        expect(page.get_by_text('Include SearXNG', exact=True)).to_be_visible()
                        reviews = fixture.app.store.list('reviews')
                        candidate = reviews[-1]['plan']['changes']['options']['web_access']['providers']
                        assert candidate['searxng']['endpoint'] == 'https://search.example.test'
                        assert candidate['exa']['has_key'], 'Adding a provider overwrote an existing provider'
                        assert 'searxng' not in json.loads((fixture.state / 'config.json').read_text())['options']['web_access']['providers'], 'Review applied settings without the user'
                        navigation.get_by_role('button', name='Browser access', exact=True).click()
                        expect(page.get_by_role('heading', name='This browser is connected', exact=True)).to_be_visible()
                        expect(page.get_by_role('button', name='Disconnect this browser', exact=True)).to_be_visible()
                        assert not errors, errors
                        report.write_text(json.dumps({'status': 'passed', 'browser': 'Chromium; Browser plugin not available',
                            'viewports': [1536, 1920, 1024, 390], 'checks': ['menu containment and unchanged row', 'keyboard and outside dismissal',
                            'one menu and correct Copy selection', 'single headings', 'short field width and responsive grouping',
                            'card/footer action containment', 'compact typography', 'accordion draft retention', 'provider Add action and keyboard focus',
                            'provider navigation retention and actual serialized review', 'clear browser access'],
                            'limits': 'Native draft/compiler/review; runtime-effect measurement simulated, no settings Apply or containers.', 'errors': errors}, indent=2))
                    finally:
                        browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=20)
                assert not thread.is_alive(), 'Layout controller did not stop'
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

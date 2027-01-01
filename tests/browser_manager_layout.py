"""Compact layouts, bounded menus, accessible tabs and scalable Library lists."""
import argparse
from collections import Counter
from contextlib import ExitStack
import json
import os
import re
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import host_platform, manager_http, prompt_library, registry, sandbox, settings_catalog, settings_plan, web_access
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_action_groups, assert_action_error_revealed, assert_modal_actions, assert_page_width, settle_disclosures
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
            fixture.config.update(local_model_ports='18080', hosted_connections={
                'azure': {'endpoint': 'https://fixture.services.ai.azure.com/openai/v1'},
                'amazon-bedrock': {'region': 'eu-west-1', 'method': 'bearer'}})
            write_json(fixture.state / 'config.json', fixture.config)
            cleanup.enter_context(patch.object(fixture.app.service, 'preview_settings', autospec=True,
                return_value={'revision': settings_plan.revision(fixture.state), 'notes': [], 'runtime_effect': 'replace'}))
            cleanup.enter_context(patch.object(fixture.app.service, 'local_models', autospec=True,
                return_value={'models': [{'id': 'fixture-local-model', 'provider': 'fixture-provider', 'name': 'Fixture local model'}]}))
            cleanup.enter_context(patch.object(fixture.app.service, 'hosted_request', autospec=True,
                side_effect=lambda name, action, **fields: {'models': [{'id': 'fixture-hosted-model', 'provider': fields['provider']}]}))
            cleanup.enter_context(patch.object(fixture.app.service, 'current_model', autospec=True,
                return_value={'provider': 'fixture-provider', 'model': 'previous-model'}))
            source = fixture.root / 'source'
            source.mkdir()
            write_json(source / 'profile.json', {'name': 'fixture-profile', 'description': 'Development tools, reference libraries and presentation conversion tools for a realistic long Library description.'})
            (source / 'profile.md').write_text('Use synthetic fixtures.')
            (source / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
            registry.add('profile', 'long-profile-name-for-layout', str(source))
            prompt_text = 'Keep complete reusable instructions. ' * 200 + 'Distinct final instruction.'
            prompt_library.save('Complete add-on', prompt_text)
            skill_rows = [{'id': f'skill-{index:02}', 'name': f'fixture-skill-{index:02}',
                'description': 'A complete long skill description. ' * (220 if index == 0 else 12),
                'source': f'https://example.test/skills/{index:02}', 'folder': f'skills/fixture-{index:02}',
                'ref': 'main', 'commit': 'a' * 40, 'digest': 'b' * 64, 'context_digest': 'c' * 64,
                **({'error': 'Synthetic source needs correction.'} if index == 0 else {})}
                for index in range(61)]
            cleanup.enter_context(patch.object(fixture.app, 'skill_library', autospec=True,
                side_effect=lambda: {'skills': skill_rows.copy(), 'discoveries': [], 'drafts': [], 'discovery_errors': []}))
            fixture.update_check.return_value = '2099.12.31.102532'
            cleanup.enter_context(patch('ai_sandbox_factory.updates.installed_version', autospec=True, return_value='2099.12.30.225858'))
            pipx = cleanup.enter_context(patch('ai_sandbox_factory.updates.pipx_install', autospec=True, return_value=True))
            cleanup.enter_context(patch.object(fixture.app.service, 'inventory', autospec=True, return_value=[{
                'name': name, 'workspace': str(fixture.root / ('project-' + name)), 'profile': 'base',
                'factory_updates': {'status': 'current'},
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
                        console_errors = []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        page.on('console', lambda message: console_errors.append((urlsplit(message.location['url']).path, message.text)) if message.type == 'error' else None)
                        page.goto(http.pair())
                        expect(page).to_have_title('AI Sandbox Factory')
                        expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
                        expect(page.get_by_role('row').filter(has_text='another-sandbox')).to_be_visible()
                        expect(page.locator('.factory-summary')).to_have_count(0)
                        expect(page.get_by_text('1–2 of 2 sandboxes')).to_have_count(0)
                        expect(page.locator('.requests-list')).to_have_count(0)
                        page.get_by_role('button', name='Requests', exact=True).press('Enter')
                        expect(page.get_by_text('No settings requests need your attention.')).to_be_visible()
                        expect(page.get_by_text('Needs your review')).to_have_count(0)
                        page.get_by_role('button', name='Sandboxes', exact=True).press('Enter')
                        expect(page.get_by_role('row').filter(has_text='another-sandbox')).to_be_visible()
                        inventory = fixture.app.service.inventory.return_value
                        records = [{**inventory[0], 'name': f'project-{i:02d}'} for i in range(28)]
                        inventory.extend(records)
                        page.reload()
                        search_box = page.get_by_role('textbox', name='Find a sandbox')
                        pager = page.get_by_role('navigation', name='Sandbox pages')
                        for width in (1440, 834, 390):
                            page.set_viewport_size({'width': width, 'height': 900})
                            expect(page.get_by_text('1–25 of 30 sandboxes')).to_be_visible()
                            pager.get_by_role('button', name='Next page').press('Enter')
                            expect(page.get_by_text('26–30 of 30 sandboxes')).to_be_visible()
                            assert_page_width(page)
                            pager.get_by_role('button', name='Previous page').click()
                            expect(page.get_by_text('1–25 of 30 sandboxes')).to_be_visible()
                            pager.get_by_role('button', name='Next page').click()
                            search_box.fill('project-00')
                            expect(page.get_by_role('row').filter(has_text='project-00')).to_be_visible()
                            expect(pager).to_have_count(0)
                            search_box.fill('')
                            state = page.get_by_label('Sandbox state', exact=True)
                            state.select_option('stopped')
                            expect(page.get_by_text('No sandboxes match these filters.')).to_be_visible()
                            state.select_option('all')
                        del inventory[-len(records):]
                        page.reload()
                        expect(page.get_by_role('row').filter(has_text='another-sandbox')).to_be_visible()
                        guidance = ['Cannot connect to Podman Machine. Run: podman machine start.\n'
                            + 'Synthetic engine diagnostic with a long path: /Users/example/Projects/' + 'nested-folder/' * 18,
                            'Git was not found. Run: brew install git.']
                        with patch.object(host_platform, 'is_mac', return_value=True), \
                                patch.object(host_platform, 'setup_issues', return_value=guidance.copy()) as setup:
                            for width, height in ((1440, 900), (834, 1112), (390, 844)):
                                page.set_viewport_size({'width': width, 'height': height})
                                page.reload()
                                notice = page.get_by_role('region', name='Mac setup', exact=True)
                                expect(page.get_by_role('status', name='Factory update', exact=True)).to_be_visible()
                                expect(notice).to_be_visible()
                                expect(notice).to_contain_text('podman machine start')
                                diagnostic = notice.locator('pre')
                                expect(diagnostic).not_to_be_visible()
                                notice.get_by_text('Technical details', exact=True).click()
                                expect(diagnostic).to_be_visible()
                                assert_action_groups(page)
                                assert_page_width(page)
                                page.screenshot(path=str(output / f'mac-setup-{width}.png'))
                                close = notice.get_by_role('button', name='Dismiss Mac setup guidance', exact=True)
                                close.focus()
                                page.keyboard.press('Enter')
                                expect(notice).not_to_be_visible()
                                with page.expect_response(lambda response: response.url.endswith('/api/inventory')):
                                    page.get_by_role('button', name='Refresh', exact=True).click()
                                expect(notice).not_to_be_visible()
                                page.screenshot(path=str(output / f'mac-setup-dismissed-{width}.png'))
                            page.reload()
                            notice = page.get_by_role('region', name='Mac setup', exact=True)
                            expect(page.get_by_role('status', name='Factory update', exact=True)).to_be_visible()
                            expect(notice).to_be_visible()
                            setup.return_value = []
                            notice.get_by_role('button', name='Check again', exact=True).click()
                            expect(notice).not_to_be_visible()
                            setup.return_value = guidance.copy()
                            with page.expect_response(lambda response: response.url.endswith('/api/inventory')):
                                page.get_by_role('button', name='Refresh', exact=True).click()
                            expect(notice).to_be_visible()
                        with page.expect_response(lambda response: response.url.endswith('/api/inventory')):
                            page.get_by_role('button', name='Refresh', exact=True).click()
                        expect(page.get_by_role('region', name='Mac setup', exact=True)).not_to_be_visible()
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        for platform, label in [('linux', 'Linux'), ('windows', 'Windows')]:
                            with patch.object(host_platform, 'setup_platform', return_value=platform), \
                                    patch.object(host_platform, 'setup_issues', return_value=['Install rootless Podman — run sudo apt install podman uidmap passt']) as probe:
                                page.reload()
                                notice = page.get_by_role('region', name=label + ' setup', exact=True)
                                expect(page.get_by_role('status', name='Factory update', exact=True)).to_be_visible()
                                expect(notice).to_contain_text('sudo apt install podman')
                                expect(notice.get_by_role('link')).to_have_attribute('href', 'https://github.com/kyuz0/ai-sandbox-factory/blob/main/docs/platforms.md#' + platform)
                                for width, height in ((1440, 900), (834, 1112), (390, 844)):
                                    page.set_viewport_size({'width': width, 'height': height})
                                    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))')
                                    assert_action_groups(page)
                                    assert_page_width(page)
                                probe.return_value = []
                                notice.get_by_role('button', name='Check again', exact=True).press('Enter')
                                expect(notice).not_to_be_visible()
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        update = page.get_by_role('status', name='Factory update', exact=True)
                        expect(update).to_contain_text('Factory 2099.12.31.102532 is available')
                        expect(page.locator('.application-update code')).to_have_text(['pipx upgrade ai-sandbox-factory',
                                                                    'ai-sandbox-factory web'])
                        banner = page.locator('.application-update')
                        expect(banner.get_by_role('link')).to_have_count(1)
                        release = banner.get_by_role('link', name='Release notes')
                        expect(release).to_have_attribute('href',
                            'https://github.com/kyuz0/ai-sandbox-factory/releases/tag/v2099.12.31.102532')
                        expect(release).to_have_attribute('rel', 'noreferrer')
                        expect(banner).not_to_contain_text('Container updates')
                        expect(banner.locator('summary')).to_have_count(0)
                        page.context.grant_permissions(['clipboard-read', 'clipboard-write'], origin=http.origin)
                        for width in (1440, 834, 390, 320):
                            page.set_viewport_size(dict(width=width, height=800))
                            expect(release).to_be_visible()
                            assert_page_width(page)
                            assert banner.evaluate("""box => [...box.querySelectorAll('.update-command')].every(row => {
                                const code = row.querySelector('code'), copy = row.querySelector('button');
                                const r = row.getBoundingClientRect(), b = box.getBoundingClientRect();
                                const c = code.getBoundingClientRect(), k = copy.getBoundingClientRect();
                                return getComputedStyle(row).backgroundColor !== getComputedStyle(box).backgroundColor
                                    && getComputedStyle(row).backgroundColor !== 'rgba(0, 0, 0, 0)'
                                    && parseInt(getComputedStyle(code).fontWeight) >= 600
                                    && r.left >= b.left && r.right <= b.right && c.right <= k.left + 1
                                    && k.width >= 32 && k.height >= 32 && k.right <= r.right
                                    && document.elementFromPoint(k.x+k.width/2, k.y+k.height/2).closest('button') === copy;
                            })""")
                            banner.screenshot(path=str(output / f'notice-{width}.png'))
                        for command in ('pipx upgrade ai-sandbox-factory', 'ai-sandbox-factory web'):
                            button = banner.get_by_role('button', name='Copy ' + command, exact=True)
                            button.press('Enter')
                            expect(button.locator('..').locator('..')).to_contain_text('Copied')
                            assert page.evaluate('navigator.clipboard.readText()') == command
                            expect(button).to_be_focused()
                        page.evaluate("() => { navigator.clipboard.writeText = async () => { throw Error('denied'); }; }")
                        button.press('Space')
                        expect(banner).to_contain_text('copy it manually')
                        page.evaluate("delete navigator.clipboard.writeText")
                        button.press('Enter')
                        expect(banner).not_to_contain_text('copy it manually')
                        expect(banner).not_to_contain_text('Copied', timeout=5000)
                        page.set_viewport_size(dict(width=1536, height=1024))
                        banner.get_by_role('button', name='Dismiss Factory update').press('Enter')
                        expect(banner).to_have_count(0)
                        release_footer = page.locator('.factory-releases')
                        release_footer.locator('summary').press('Enter')
                        expect(release_footer.get_by_role('link')).to_have_count(5)
                        expect(release_footer.locator('code').first).to_have_text('pipx upgrade ai-sandbox-factory')
                        release_footer.locator('summary').press('Enter')
                        page.evaluate('window.scrollTo(0,0)')
                        with page.expect_response('**/api/inventory*'):
                            page.get_by_role('button', name='Refresh', exact=True).click()
                        expect(banner).to_have_count(0)
                        navigation = page.get_by_role('navigation', name='Main navigation')
                        row = page.get_by_role('row').filter(has=page.get_by_text('example', exact=True))
                        trigger = row.get_by_role('button', name='More actions for example', exact=True)
                        before = row.bounding_box()
                        assert before and before['height'] > 0
                        trigger.click()
                        menu = page.get_by_role('menu', name='Actions for example', exact=True)
                        expect(menu).to_be_visible()
                        expect(menu.get_by_role('menuitem')).to_have_text([
                            'Activity', 'Troubleshooting', 'Copy settings', 'CLI commands', 'Install system packages', 'Saved service data',
                            'Transfer settings and chats', 'Continue in another sandbox',
                            'Models', 'Model connections', 'Provider keys', 'Delete sandbox'])
                        after = row.bounding_box()
                        assert after and abs(after['height'] - before['height']) <= 1, 'Opening actions changed the row layout'
                        assert_action_groups(page)
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'dashboard-menu-desktop.png'))
                        page.keyboard.press('End')
                        expect(menu.get_by_role('menuitem', name='Delete sandbox', exact=True)).to_be_focused()
                        page.keyboard.press('Home')
                        expect(menu.get_by_role('menuitem', name='Activity', exact=True)).to_be_focused()
                        page.keyboard.press('ArrowDown')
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
                        expect(peer_menu.get_by_role('menuitem', name='Continue in another sandbox', exact=True)).to_have_count(0)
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
                        name = page.get_by_label('Sandbox name', exact=True)
                        agent = page.get_by_label('Coding agent', exact=True)
                        expect(name).to_be_visible()
                        expect(agent).to_be_visible()
                        sections = page.locator('details.creation-group')
                        ids = sections.evaluate_all('elements => elements.map(element => element.dataset.categoryId)')
                        self_order = list(settings_catalog.categories('pi'))
                        assert ids == [key for key in self_order if key in ids], 'Creation sections differ from the terminal category order'
                        labels = sections.locator(':scope > summary h2').all_text_contents()
                        assert labels == [settings_catalog.CATEGORIES[key].label for key in ids], 'Creation labels differ from the terminal categories'
                        name.fill('retained-agent-order-draft')
                        workspace = page.get_by_label('Workspace folder', exact=True)
                        expect(workspace).to_have_value('')
                        page.get_by_role('button', name='Continue to settings', exact=True).click()
                        review_creation = page.get_by_role('button', name='Review sandbox', exact=True)
                        for width in (1440, 820, 390):
                            page.set_viewport_size({'width': width, 'height': 850})
                            for attempt in range(2):
                                page.evaluate('window.scrollTo(0, document.documentElement.scrollHeight)')
                                assert page.evaluate('scrollY > 0'), 'The error fixture did not start below the form heading'
                                with page.expect_response(lambda r: r.url.endswith('/api/creation/review')) as rejected:
                                    review_creation.focus()
                                    review_creation.press('Enter')
                                assert rejected.value.status == 409, rejected.value.text()
                                problem = page.locator('.action-error')
                                expect(problem).to_contain_text('Choose a workspace folder')
                                assert_action_error_revealed(page, problem)
                                expect(name).to_have_value('retained-agent-order-draft')
                            page.screenshot(path=str(output / f'creation-validation-{width}.png'))
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        for selected_agent in ('codex', 'claude', 'agy', 'pi'):
                            held_choices = []
                            if selected_agent == 'pi':
                                page.route('**/api/creation/choices', lambda route: held_choices.append(route))
                            page.get_by_role('button', name='Back', exact=True).click()
                            with page.expect_response(lambda response: response.url.endswith('/api/creation/choices')
                                    and response.request.post_data_json['values']['primary_agent'] == selected_agent) as choices:
                                agent.select_option(selected_agent)
                                if selected_agent == 'pi':
                                    expect(page.get_by_text('Loading choices for this coding agent and profile…', exact=True)).to_be_visible()
                                    expect(sections.locator('[data-category-id="primary-approvals"]')).to_have_count(0)
                                    expect(page.locator('details.creation-group[data-category-id="primary-approvals"]')).to_have_count(0)
                                    expect(name).to_have_value('retained-agent-order-draft')
                                    deadline = time.monotonic() + 10
                                    while not held_choices:
                                        assert time.monotonic() < deadline, 'Current agent choices request did not reach its gate'
                                        page.wait_for_timeout(10)
                                    held_choices.pop().continue_()
                            assert choices.value.status == 200, choices.value.text()
                            if selected_agent == 'pi':
                                page.unroute('**/api/creation/choices')
                            expect(page.get_by_text('Loading choices for this coding agent and profile…', exact=True)).to_have_count(0)
                            page.get_by_role('button', name='Continue to settings', exact=True).click()
                            expected_categories = settings_catalog.categories(selected_agent)
                            if selected_agent != 'pi':
                                expect(sections.filter(has=page.get_by_role('heading', name='Sign-in', exact=True))).to_be_visible()
                                expect(page.get_by_role('combobox', name='Sign-in', exact=True)).to_be_visible()
                            else:
                                expect(sections.filter(has=page.get_by_role('heading', name='Model Providers', exact=True))).to_be_visible()
                            current_ids = sections.evaluate_all('elements => elements.map(element => element.dataset.categoryId)')
                            assert current_ids == [key for key in expected_categories if key in current_ids], f'{selected_agent} creation sections differ from the terminal order: {current_ids}; expected {list(expected_categories)}'
                            assert sections.locator(':scope > summary h2').all_text_contents() == [expected_categories[key].label for key in current_ids]
                            expect(name).to_have_value('retained-agent-order-draft')
                        expect(page.get_by_label('Local model ports', exact=True)).to_have_value('18080')
                        panel = page.locator('details.creation-group[data-category-id=models]')
                        header = panel.locator(':scope > summary')
                        colors = panel.evaluate('element => ({panel:getComputedStyle(element).backgroundColor, header:getComputedStyle(element.querySelector(":scope > summary")).backgroundColor, page:getComputedStyle(document.body).backgroundColor})')
                        assert colors['panel'] != colors['page'] and colors['header'] != colors['panel'] and colors['header'] != 'rgba(0, 0, 0, 0)', 'Accordion header and body do not establish separate colored surfaces'
                        page.get_by_role('button', name='Back', exact=True).click()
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
                        page.get_by_role('button', name='Continue to settings', exact=True).click()
                        expect(name).not_to_be_visible()
                        page.get_by_role('button', name='Back', exact=True).click()
                        expect(name).to_have_value('retained-layout-draft')
                        group = page.locator('.workspace-step')
                        page.get_by_role('heading', name='Copy sandbox settings', exact=True).click()
                        for width in (1536, 1024, 390):
                            page.set_viewport_size({'width': width, 'height': 1024 if width > 390 else 844})
                            settle_disclosures(page)
                            group.scroll_into_view_if_needed()
                            outer, inner = group.bounding_box(), name.bounding_box()
                            assert outer and inner and outer['x'] < inner['x'] and inner['x'] + inner['width'] < outer['x'] + outer['width'], 'Accordion controls escaped their padded panel'
                            assert_page_width(page)
                            page.screenshot(path=str(output / f'accordion-panels-{width}.png'))
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        folders = page.locator('.workspace-step')
                        browse = folders.get_by_role('button', name='Browse for Workspace folder', exact=True)
                        directory = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix='factory-layout-projects-')))
                        for number in range(50):
                            (directory / f'example-project-with-a-long-name-{number:02}').mkdir()
                        folders.get_by_label('Workspace folder', exact=True).fill(str(directory))
                        with page.expect_response(lambda r: r.url.endswith('/api/folders/list')):
                            browse.press('Enter')
                        chooser = page.get_by_role('dialog', name='Choose a folder', exact=True)
                        expect(chooser.get_by_text('example-project-with-a-long-name-00', exact=True)).to_be_visible()
                        assert_modal_actions(page, chooser, chooser.get_by_role('button', name='Cancel', exact=True),
                                             scroll=chooser.locator('.directory-list'), output=output / 'folder-picker', require_scroll=True)
                        page.keyboard.press('Escape')
                        expect(browse).to_be_focused()
                        page.get_by_role('button', name='Continue to settings', exact=True).click()
                        settle_disclosures(page)
                        page.get_by_role('heading', name='Copy sandbox settings', exact=True).scroll_into_view_if_needed()
                        page.screenshot(path=str(output / 'accordion-grouping-desktop.png'))
                        page.set_viewport_size({'width': 390, 'height': 844})
                        editor_group = page.locator('details.creation-group').filter(has=page.get_by_role('heading', name='Pi features', exact=True))
                        editor_group.locator(':scope > summary').click()
                        page.get_by_role('switch', name='Browser tools', exact=True).set_checked(True)
                        editor_group.locator(':scope > summary').click()
                        expect(editor_group.locator(':scope > summary')).to_contain_text('Browser tools: On')
                        resource_title = page.locator('[data-category-id="resources"] > summary h2')
                        resource_title.scroll_into_view_if_needed()
                        expect(resource_title).to_be_visible()
                        assert resource_title.evaluate('element => { const node = element.firstChild; const range = document.createRange(); range.selectNodeContents(node); range.setStart(node, node.textContent.lastIndexOf(" ") + 1); return range.getClientRects().length === 1; }'), 'Narrow accordion title splits a word to make room for its summary'
                        assert_action_groups(page)
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'creation-narrow.png'))
                        navigation.get_by_role('button', name='Library', exact=True).click()
                        expect(page.get_by_role('heading', name='Profiles', exact=True)).to_be_visible()
                        card = page.get_by_role('row').filter(has=page.get_by_role('button', name='long-profile-name-for-layout, view details', exact=True))
                        expect(card).to_be_visible()
                        assert_action_groups(page)
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'library-narrow.png'), full_page=True)
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        assert_action_groups(page)
                        page.screenshot(path=str(output / 'library-desktop.png'))
                        tabs = page.get_by_role('tablist', name='Library areas')
                        profiles = tabs.get_by_role('tab', name='Profiles', exact=True)
                        skills = tabs.get_by_role('tab', name='Skills', exact=True)
                        # Manual activation avoids saving/loading while merely moving focus.
                        profiles.focus()
                        profiles.press('ArrowRight')
                        page.keyboard.press('Tab')
                        page.keyboard.press('Shift+Tab')
                        expect(profiles).to_be_focused()
                        profiles.press('End')
                        expect(tabs.get_by_role('tab', name='Updates', exact=True)).to_be_focused()
                        page.keyboard.press('ArrowLeft')
                        expect(tabs.get_by_role('tab', name='System prompt add-ons', exact=True)).to_be_focused()
                        page.keyboard.press('ArrowRight')
                        expect(tabs.get_by_role('tab', name='Updates', exact=True)).to_be_focused()
                        expect(profiles).to_have_attribute('aria-selected', 'true')
                        page.keyboard.press('ArrowRight')
                        expect(profiles).to_be_focused()
                        profiles.press('ArrowRight')
                        expect(tabs.get_by_role('tab', name='Provider plugins', exact=True)).to_be_focused()
                        page.keyboard.press('Enter')
                        expect(page.get_by_role('tabpanel', name='Provider plugins', exact=True)).to_be_visible()
                        skills.focus()
                        skills.press('Space')
                        panel = page.get_by_role('tabpanel', name='Skills', exact=True)
                        expect(panel).to_be_visible()
                        expect(skills).to_have_attribute('aria-controls', panel.get_attribute('id'))
                        expect(panel).to_have_attribute('aria-labelledby', skills.get_attribute('id'))
                        search = panel.get_by_role('searchbox', name='Search Skills', exact=True)
                        table = panel.get_by_role('table', name='Skills', exact=True)
                        expect(table.locator('tbody tr')).to_have_count(25)
                        expect(panel.get_by_text('1–25 of 61 items', exact=True)).to_be_visible()
                        panel.get_by_role('button', name='Next page', exact=True).click()
                        expect(panel.get_by_text('26–50 of 61 items', exact=True)).to_be_visible()
                        panel.get_by_role('button', name='Next page', exact=True).click()
                        expect(table.locator('tbody tr')).to_have_count(11)
                        expect(panel.get_by_role('button', name='Next page', exact=True)).to_be_disabled()
                        search.fill('https://example.test/skills/00')
                        expect(table.locator('tbody tr')).to_have_count(1)
                        expect(panel.get_by_text('Needs attention', exact=True)).to_be_visible()
                        detail_button = table.get_by_role('button', name='fixture-skill-00, view details', exact=True)
                        detail_button.click()
                        details = page.get_by_role('dialog', name='fixture-skill-00', exact=True)
                        expect(details).to_be_visible()
                        expect(details).to_contain_text(skill_rows[0]['description'])
                        expect(details).to_contain_text('https://example.test/skills/00')
                        expect(details).to_contain_text('skills/fixture-00')
                        expect(details).to_contain_text('a' * 40)
                        expect(details).to_contain_text('Synthetic source needs correction.')
                        assert_modal_actions(page, details, details.get_by_role('button', name='Close details'), output=output / 'skill-detail', require_scroll=True)
                        page.screenshot(path=str(output / 'skill-details-desktop.png'))
                        page.set_viewport_size({'width': 390, 'height': 844})
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'skill-details-narrow.png'))
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        page.keyboard.press('Escape')
                        expect(details).to_have_count(0)
                        expect(detail_button).to_be_focused()
                        # Refreshes must reconcile a visible dialog without discarding it.
                        detail_button.click()
                        skill_rows[0]['description'] = 'Updated complete description from the current source.'
                        def refresh_skills():
                            page.evaluate("""async () => {
                                const button = [...document.querySelectorAll('button')].find(item => item.textContent.trim() === 'Refresh Skills');
                                button.click();
                            }""")
                        with page.expect_response(lambda response: response.url.endswith('/api/library/skills')):
                            refresh_skills()
                        expect(details).to_contain_text(skill_rows[0]['description'])
                        skill_rows.pop(0)
                        with page.expect_response(lambda response: response.url.endswith('/api/library/skills')):
                            refresh_skills()
                        expect(details).to_contain_text('no longer in the current collection')
                        expect(details).to_contain_text('Updated complete description from the current source.')
                        details.get_by_role('button', name='Close details', exact=True).click()
                        expect(search).to_be_focused()
                        expect(panel.get_by_text('No matching items. Change your search to see more.', exact=True)).to_be_visible()
                        search.fill('fixture-skill')
                        expect(table.locator('tbody tr')).to_have_count(25)
                        for width in (1536, 1024, 390):
                            page.set_viewport_size({'width': width, 'height': 1024 if width > 390 else 844})
                            skills.scroll_into_view_if_needed()
                            tab_box, panel_box = tabs.bounding_box(), panel.bounding_box()
                            assert tab_box and panel_box and abs(tab_box['y'] + tab_box['height'] - panel_box['y']) <= 1, 'Tabs are detached from their content'
                            assert_page_width(page)
                            assert_action_groups(page)
                            assert table.get_by_role('columnheader', name='Name', exact=True).evaluate('element => { const range = document.createRange(); range.selectNodeContents(element); return range.getClientRects().length === 1; }'), 'The short Name header wraps letter by letter'
                            page.screenshot(path=str(output / f'skills-list-{width}.png'))
                        # Package search state must not leak into an unrelated collection.
                        profiles.click()
                        page.get_by_role('searchbox', name='Search Profiles', exact=True).fill('does-not-exist')
                        tabs.get_by_role('tab', name='Provider plugins', exact=True).click()
                        expect(page.get_by_role('searchbox', name='Search Provider plugins', exact=True)).to_have_value('')
                        tabs.get_by_role('tab', name='System prompt add-ons', exact=True).click()
                        expect(page.get_by_role('table', name='System prompt add-ons', exact=True)).to_contain_text('Saved instructions')
                        page.get_by_role('button', name='Complete add-on, view details', exact=True).click()
                        prompt_details = page.get_by_role('dialog', name='Complete add-on', exact=True)
                        expect(prompt_details).to_contain_text(prompt_text)
                        close_prompt = prompt_details.get_by_role('button', name='Close details', exact=True)
                        assert_modal_actions(page, prompt_details, close_prompt, output=output / 'prompt-detail', require_scroll=True)
                        expect(close_prompt).to_be_focused()
                        page.keyboard.press('Tab')
                        expect(prompt_details.get_by_role('region', name='Item details')).to_be_focused()
                        page.keyboard.press('End')
                        prompt_scroll = prompt_details.get_by_role('region', name='Item details')
                        deadline = time.monotonic() + 5
                        while not prompt_scroll.evaluate('node => node.scrollTop > 0'):
                            assert time.monotonic() < deadline, 'End did not scroll the focused dialog body'
                            page.wait_for_timeout(10)
                        close_prompt.click()
                        expect(page.get_by_role('button', name='Complete add-on, view details', exact=True)).to_be_focused()
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                        row.get_by_role('button', name='Settings', exact=True).click()
                        expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
                        setup_areas = page.get_by_role('navigation', name='Settings areas')
                        setup_areas.get_by_role('button', name='Connectors', exact=False).click()
                        expect(page.get_by_role('button', name='Manage SSH key', exact=True)).to_have_count(0)
                        expect(page.get_by_role('button', name='Manage repository tokens', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Configure SSH & Git', exact=True).click()
                        page.get_by_text('Git commit identity · not set', exact=True).click()
                        expect(page.get_by_label('Set Git commit identity', exact=True)).to_be_visible()
                        setup_areas.get_by_role('button', name='Advisors', exact=False).click()
                        expect(page.get_by_role('button', name='Manage advisor sign-ins', exact=True)).to_have_count(0)
                        setup_areas.get_by_role('button', name='Network and Web Search', exact=False).click()
                        mode = page.get_by_role('combobox', name='Network mode', exact=True)
                        destinations = page.get_by_label('Additional allowed destinations', exact=True)
                        page.set_viewport_size({'width': 390, 'height': 850})
                        expect(setup_areas.locator('[aria-current="page"]')).to_be_in_viewport(ratio=0.99)
                        page.set_viewport_size({'width': 1440, 'height': 900})
                        original_text = destinations.input_value()
                        destinations.fill('unfinished:')
                        mode.select_option('unrestricted')
                        expect(destinations).not_to_be_visible()
                        mode.select_option('allowlist')
                        expect(destinations).to_have_value('unfinished:')
                        destinations.fill(original_text)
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
                        discard = page.get_by_role('button', name='Discard draft', exact=True)
                        expect(discard).to_be_enabled()
                        discard.click()
                        confirmation = page.get_by_role('dialog', name='Discard this settings draft?')
                        keep = confirmation.get_by_role('button', name='Keep editing', exact=True)
                        expect(keep).to_be_focused()
                        assert_modal_actions(page, confirmation, keep, output=output / 'discard-confirmation')
                        page.keyboard.press('Escape')
                        expect(discard).to_be_focused()
                        key = exa.get_by_label('API key', exact=True)
                        key.fill('synthetic-key-for-dismissal')
                        library = navigation.get_by_role('button', name='Library', exact=True)
                        library.press('Enter')
                        leave = page.get_by_role('dialog')
                        keep = leave.get_by_role('button', name='Keep editing', exact=True)
                        expect(keep).to_be_focused()
                        assert_modal_actions(page, leave, keep, output=output / 'credential-confirmation')
                        page.keyboard.press('Escape')
                        expect(library).to_be_focused()
                        expect(key).to_have_value('synthetic-key-for-dismissal')
                        key.fill('')
                        areas = page.get_by_role('navigation', name='Settings areas')
                        areas.get_by_role('button', name='Resources & environment', exact=False).click()
                        areas.get_by_role('button', name='Network and Web Search', exact=False).click()
                        expect(endpoint).to_have_value('https://search.example.test')
                        endpoint.fill('')
                        review_settings = page.get_by_role('button', name='Review all changes', exact=True)
                        for width in (1440, 820, 390):
                            page.set_viewport_size({'width': width, 'height': 850})
                            for attempt in range(2):
                                page.evaluate('window.scrollTo(0, document.documentElement.scrollHeight)')
                                with page.expect_response(lambda r: r.url.endswith('/api/sandboxes/example/preview')) as rejected:
                                    review_settings.focus()
                                    review_settings.press('Enter')
                                assert rejected.value.status == 409, rejected.value.text()
                                problem = page.locator('.action-error')
                                expect(problem).to_contain_text('Enter the SearXNG server URL before including this provider.')
                                assert_action_error_revealed(page, problem)
                                expect(endpoint).to_have_value('')
                            page.screenshot(path=str(output / f'settings-validation-{width}.png'))
                        endpoint.fill('https://search.example.test')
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
                        navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                        row.get_by_role('button', name='Settings', exact=True).click()
                        areas.get_by_role('button', name='Connectors', exact=False).click()
                        page.get_by_role('button', name='Configure SSH & Git', exact=True).click()
                        page.get_by_role('button', name='Add repository', exact=True).click()
                        repository = page.get_by_role('group', name='Repository 1', exact=True)
                        advanced = repository.locator('details.expand-group')
                        advanced_header = advanced.locator(':scope > summary')
                        expect(advanced_header.locator('svg')).to_be_visible()
                        advanced_header.click()
                        prefix = repository.get_by_label('Branch prefix for agent instructions', exact=True)
                        expect(prefix).to_be_visible()
                        prefix.fill('demo/')
                        advanced_header.click()
                        expect(prefix).not_to_be_visible()
                        advanced_header.focus()
                        advanced_header.press('Enter')
                        expect(prefix).to_have_value('demo/')
                        for width in (1536, 390):
                            page.set_viewport_size({'width': width, 'height': 1024 if width > 390 else 844})
                            settle_disclosures(page)
                            advanced_header.scroll_into_view_if_needed()
                            assert_page_width(page)
                            assert_action_groups(page)
                            page.screenshot(path=str(output / f'advanced-panel-{width}.png'))
                        expect(navigation.get_by_role('button', name='Browser access', exact=True)).to_have_count(0)
                        navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                        trigger.click()
                        menu.get_by_role('menuitem', name='Models', exact=True).click()
                        model_source = page.get_by_role('combobox', name='Model source', exact=True)
                        def choose_source(value):
                            with page.expect_response(lambda r: r.url.endswith('/models/catalogue') and r.request.post_data_json['source'] == value):
                                model_source.select_option(value)
                        for width in (1440, 820, 390):
                            page.set_viewport_size({'width': width, 'height': 850})
                            choose_source('hosted:azure')
                            page.get_by_label('Deployment name', exact=True).fill('Retained Azure deployment')
                            expect(page.get_by_label('Profile ID or ARN · optional', exact=True)).to_have_count(0)
                            choose_source('hosted:amazon-bedrock')
                            page.get_by_label('Profile ID or ARN · optional', exact=True).fill('Retained Bedrock profile')
                            expect(page.get_by_label('Deployment name', exact=True)).to_have_count(0)
                            choose_source('local')
                            expect(page.get_by_label('Deployment name', exact=True)).to_have_count(0)
                            expect(page.get_by_label('Profile ID or ARN · optional', exact=True)).to_have_count(0)
                            expect(page.get_by_role('radio', name=re.compile('Fixture local model'))).to_be_visible()
                            assert_page_width(page)
                            assert_action_groups(page)
                            commands = page.locator('.model-catalogue-actions').bounding_box()
                            search_model = page.locator('.models-detail .search-box').bounding_box()
                            assert commands and search_model and min(commands['height'], commands['width'], search_model['width'], search_model['height']) > 0
                            assert search_model['y'] - commands['y'] - commands['height'] >= 10
                            page.screenshot(path=str(output / f'model-source-relevance-{width}.png'))
                        page.get_by_role('radio', name=re.compile('Fixture local model')).check()
                        with page.expect_response(lambda r: r.url.endswith('/models/review')) as reviewed_model:
                            page.get_by_role('button', name='Review model choice', exact=True).click()
                        assert reviewed_model.value.ok, reviewed_model.value.text()
                        reviewed = reviewed_model.value.json()
                        assert reviewed['deployment'] == reviewed['profile_id'] == ''
                        saved_choice = fixture.app.store.get('drafts', reviewed_model.value.request.post_data_json['draft'])['sections'][0]['values']
                        assert saved_choice['deployment'] == 'Retained Azure deployment'
                        assert saved_choice['profile_id'] == 'Retained Bedrock profile'
                        page.get_by_role('button', name='Back to models', exact=True).click()
                        choose_source('hosted:azure')
                        expect(page.get_by_label('Deployment name', exact=True)).to_have_value('Retained Azure deployment')
                        choose_source('hosted:amazon-bedrock')
                        expect(page.get_by_label('Profile ID or ARN · optional', exact=True)).to_have_value('Retained Bedrock profile')
                        navigation.get_by_role('button', name='Sandboxes', exact=True).click()
                        trigger.click()
                        menu.get_by_role('menuitem', name='Troubleshooting', exact=True).click()
                        cleanup.enter_context(patch('ai_sandbox_factory.manager_maintenance.workspace_status', autospec=True,
                            return_value={'status': 'running', 'container_id': 'synthetic-workspace'}))
                        cleanup.enter_context(patch('ai_sandbox_factory.manager_maintenance.container_updates.plan', autospec=True,
                            return_value={'status': 'current', 'changes': []}))
                        page.get_by_role('tab', name='Maintenance', exact=True).click()
                        shell = page.get_by_role('button', name='Container shell', exact=True)
                        def long_handoff(route):
                            response = route.fetch()
                            assert response.ok, response.text()
                            data = response.json()
                            data['explanation'] += (' Verify the selected workspace path before running the command.' * 160)
                            route.fulfill(response=response, json=data)
                        page.route('**/terminal-handoff', long_handoff)
                        shell.press('Enter')
                        handoff = page.get_by_role('dialog', name='Container shell', exact=True)
                        expect(handoff.locator('pre')).to_contain_text('shell')
                        assert_modal_actions(page, handoff, handoff.get_by_role('button', name='Close', exact=True), output=output / 'terminal-command', require_scroll=True)
                        page.keyboard.press('Escape')
                        expect(shell).to_be_focused()
                        page.reload()
                        expect(banner).to_be_visible()
                        page.route('**/api/inventory', lambda route: route.abort('internetdisconnected'), times=1)
                        page.get_by_role('button', name='Refresh', exact=True).click()
                        disconnected = page.get_by_role('alert').filter(has_text='Can’t reach the web manager')
                        expect(disconnected).to_be_visible()
                        expect(banner).to_have_count(0)
                        release_footer.locator('summary').press('Enter')
                        expect(release_footer.locator('code')).to_have_count(0)
                        disconnected.get_by_role('button', name='Copy ai-sandbox-factory web').press('Enter')
                        expect(disconnected).to_contain_text('Copied')
                        assert page.evaluate('navigator.clipboard.readText()') == 'ai-sandbox-factory web'
                        disconnected.get_by_role('button', name='Retry').press('Enter')
                        expect(disconnected).to_have_count(0)
                        expect(banner).to_be_visible()
                        pipx.return_value = False
                        http.update_checked -= 901
                        page.reload()
                        expect(banner.get_by_role('link', name='upgrade guide')).to_be_visible()
                        expect(banner.get_by_role('link', name='Release notes')).to_be_visible()
                        expect(banner.locator('code')).to_have_text(['ai-sandbox-factory web'])
                        expect(banner).not_to_contain_text('pipx')
                        fixture.update_check.return_value = None
                        http.update_checked -= 901
                        page.reload()
                        expect(release_footer.locator('summary')).to_be_visible()
                        expect(banner).to_have_count(0)
                        release_footer.locator('summary').press('Enter')
                        expect(release_footer.locator('code')).to_have_count(0)
                        expect(release_footer.get_by_role('link', name='Installed release')).to_have_attribute(
                            'href', 'https://github.com/kyuz0/ai-sandbox-factory/releases/tag/v2099.12.30.225858')
                        assert not errors, errors
                        expected_validation_console = Counter({
                            ('/api/inventory', 'Failed to load resource: net::ERR_INTERNET_DISCONNECTED'): 1,
                            ('/api/creation/review', 'Failed to load resource: the server responded with a status of 409 (Conflict)'): 6,
                            ('/api/sandboxes/example/preview', 'Failed to load resource: the server responded with a status of 409 (Conflict)'): 6,
                        })
                        assert Counter(console_errors) == expected_validation_console, console_errors
                        report.write_text(json.dumps({'status': 'passed', 'browser': 'Chromium; Browser plugin not available',
                            'viewports': [1536, 1920, 1024, 390], 'checks': ['menu containment and unchanged row', 'keyboard and outside dismissal',
                            'one menu and correct Copy selection', 'single headings', 'short field width and responsive grouping',
                            'Pi/Codex/Claude/Antigravity creation labels and order match actual terminal categories; draft retained on switching',
                            'table/footer action containment', 'compact typography', 'accordion draft retention', 'provider Add action and keyboard focus',
                            'manual keyboard tabs and attached panels', '61 skill pagination and metadata search',
                            'visible item errors, complete details, refresh/removal reconciliation and focus recovery',
                            'modal body scroll, persistent dismissal, focus containment/return across six entry points',
                            'independent package searches', 'native update command notice',
                            'provider navigation retention and actual serialized review', 'no redundant browser access screen'],
                            'limits': 'Native draft/compiler/review; runtime-effect measurement simulated, no settings Apply or containers.',
                            'expected_validation_responses': 12, 'errors': errors}, indent=2))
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

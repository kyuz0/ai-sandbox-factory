"""Exercise agent-specific Settings and skill discovery through the shipped manager."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import socket
import threading
import time
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright

from browser_manager_layout import Fixture, manager_http, settings_catalog, write_json
from manager_geometry import assert_action_groups, assert_modal_actions, assert_page_width, stub_application_update


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        f = Fixture()
        cleanup.callback(f.doCleanups)
        f.setUp()
        cleanup.enter_context(patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(f.root / 'registry'),
                                         XDG_CONFIG_HOME=str(f.root / 'host-config')))
        agents = ('codex', 'claude', 'agy', 'pi')
        inventory = []
        for agent in agents:
            name = 'test-' + agent
            state = f.root / name
            state.mkdir()
            config = {**f.config, 'name': name, 'primary_agent': agent}
            write_json(state / 'config.json', config)
            (state / 'allowlist.txt').write_text('example.test:443\n')
            inventory.append(dict(name=name, config=config, profile='base', dev='exited', workspace=config['workspace']))
        cleanup.enter_context(patch.object(f.app.service, 'inventory', autospec=True, return_value=inventory))
        source = f.root / 'skills'
        for index in range(30):
            folder = source / f'example-{index:02}'
            folder.mkdir(parents=True)
            (folder / 'SKILL.md').write_text(f'---\nname: {folder.name}\ndescription: Test {folder.name}\n---\nUse this skill.\n')
        listener = cleanup.enter_context(socket.socket())
        listener.bind(('127.0.0.1', 0))
        http = manager_http.HTTP(f.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=f.app)
        server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
        thread.start()
        cleanup.callback(thread.join, 10)
        cleanup.callback(setattr, server, 'should_exit', True)
        deadline = time.monotonic() + 15
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(.01)
        pw = cleanup.enter_context(sync_playwright())
        browser = pw.chromium.launch()
        cleanup.callback(browser.close)
        page = browser.new_page(reduced_motion='reduce')
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        stub_application_update(page)
        page.goto(http.pair())
        nav = page.get_by_role('navigation', name='Settings areas')
        def button(text):
            return page.get_by_role('button', name=text, exact=True)
        def area(text):
            return nav.get_by_role('button', name=text, exact=True)
        def geometry():
            for width, height in ((1440, 900), (820, 700), (390, 650)):
                page.set_viewport_size({'width': width, 'height': height})
                assert_page_width(page)
                assert_action_groups(page)
        for agent in agents:
            page.set_viewport_size({'width': 1440, 'height': 900})
            name = 'test-' + agent
            page.get_by_role('row').filter(has_text=name).get_by_role('button', name='Settings', exact=True).click()
            expect(nav.get_by_role('button')).to_have_text([c.label for c in settings_catalog.categories(agent).values()])
            if agent == 'pi':
                break
            for section in ('Approvals', 'Browser', 'Sign-in'):
                area(section).press('Enter')
                expect(page.locator('.settings-form').get_by_role('heading', level=2)).to_have_text(section)
                expect(page.get_by_text('Available in the terminal manager')).to_have_count(0)
                geometry()
            trigger = button('Sign in')
            trigger.press('Enter')
            dialog = page.get_by_role('dialog')
            expect(dialog.locator('pre')).to_contain_text('settings-login')
            assert_modal_actions(page, dialog, button('Close'), output=output / agent)
            page.keyboard.press('Escape')
            expect(trigger).to_be_focused()
            if agent == 'codex':
                button('Copy sign-in from this computer').click()
                expect(page.get_by_role('heading', name='Copy sign-in from this computer')).to_be_visible()
                expect(page.get_by_text('Start test-codex if needed', exact=False)).to_be_visible()
                geometry()
            page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes').click()
        area('Skills').click()
        page.get_by_text('Add skills from source', exact=True).press('Enter')
        field = page.get_by_label('Git repository URL or folder on this computer')
        field.fill('temporary')
        field.clear()
        expect(field).to_be_visible()
        expect(field).to_be_focused()
        field.fill(str(source))
        button('Find skills').click()
        first = page.get_by_role('checkbox', name='example-00')
        expect(first).to_be_visible(timeout=60000)
        first.check()
        geometry()
        page.get_by_label('Filter found skills').fill('example-29')
        page.get_by_role('checkbox', name='example-29').check()
        area('Folders').click()
        nav.get_by_role('button', name='Skills').click()
        expect(first).to_be_checked()
        button('Review all changes').click()
        expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
        for name in ('example-00', 'example-29'):
            expect(page.locator('main')).to_contain_text(name)
        geometry()
        assert not errors, errors
        print('PASS agent menus, sign-in handoff, sign-in copy review, selected skills and combined review')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output)

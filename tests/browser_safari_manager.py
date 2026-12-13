"""Check the shipped Mac setup notice in native Safari with synthetic diagnostics."""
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
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
from ai_sandbox_factory import host_platform, manager_http
from test_manager import ManagerFixture


class Fixture(ManagerFixture, unittest.TestCase):
    pass


def check(output):
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.safari.service import Service
    from selenium.webdriver.support.ui import WebDriverWait
    import uvicorn

    assert host_platform.is_mac(), 'Run this fixture in native macOS Safari'
    output.mkdir(parents=True, exist_ok=True)
    fixture = Fixture()
    driver = server = thread = None
    rows = []
    try:
        fixture.setUp()
        with ExitStack() as cleanup:
            cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(fixture.root / 'host-config')))
            inventory = cleanup.enter_context(patch.object(fixture.app.service, 'inventory', autospec=True, return_value=[{
                'name': name, 'workspace': str(fixture.root / ('project-' + name)), 'profile': 'base',
                'config': {**fixture.config, 'name': name}, 'dev': 'running', 'settings_request': {},
            } for name in ('example', 'second-example')]))
            diagnostics = ['Cannot connect to Podman Machine. Run: podman machine start.\n'
                + 'Synthetic diagnostic: /Users/example/Projects/' + 'nested-folder/' * 24,
                'Git was not found. Run: brew install git.']
            setup = cleanup.enter_context(patch.object(host_platform, 'setup_issues', return_value=diagnostics.copy()))
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            http = manager_http.HTTP(fixture.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=fixture.app)
            server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
            thread.start()
            deadline = time.monotonic() + 20
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline, 'The manager did not start'
                time.sleep(.01)
            driver = webdriver.Safari(service=Service(executable_path='/usr/bin/safaridriver'))
            wait = WebDriverWait(driver, 60)
            driver.get(http.pair())
            notice_selector = 'section[aria-label="Mac setup"]'
            def notice():
                return driver.execute_script('''const element=document.querySelector(arguments[0]);
                    return element && element.getClientRects().length ? element : null;''', notice_selector)
            def button(label):
                return next(element for element in driver.find_elements(By.TAG_NAME, 'button')
                            if element.is_displayed() and (element.get_attribute('aria-label') or element.text) == label)
            # Pairing is single-use. Wait for its response and inventory before
            # reloading, so the fixture never repeats an unfinished pairing.
            wait.until(lambda d: notice() and len(d.find_elements(By.CSS_SELECTOR, '.sandbox-table tbody tr')) == 2
                       and d.execute_script('return location.hash') == '')
            for width, height in ((1440, 900), (834, 1112), (390, 844)):
                driver.set_window_size(width, height)
                driver.refresh()
                current = wait.until(lambda d: notice())
                wait.until(lambda d: len(d.find_elements(By.CSS_SELECTOR, '.sandbox-table tbody tr')) == 2)
                assert 'podman machine start' in current.text
                assert not current.find_element(By.TAG_NAME, 'pre').is_displayed()
                current.find_element(By.TAG_NAME, 'summary').click()
                wait.until(lambda d: current.find_element(By.TAG_NAME, 'pre').is_displayed())
                geometry = driver.execute_script('''const region=arguments[0], bounds=region.getBoundingClientRect();
                    const buttons=[...region.querySelectorAll('button')].map(button=>{
                        const r=button.getBoundingClientRect();return {label:button.getAttribute('aria-label')||button.textContent,
                            x:r.x,y:r.y,width:r.width,height:r.height,
                            hit:button.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))};});
                    return {width:innerWidth,height:innerHeight,scrollWidth:document.documentElement.scrollWidth,
                        region:{x:bounds.x,y:bounds.y,width:bounds.width,height:bounds.height},buttons};''', current)
                assert geometry['scrollWidth'] <= geometry['width'] + 1, geometry
                if width == 390:
                    assert geometry['width'] <= 640, 'Safari did not enter the narrow layout'
                for item in geometry['buttons']:
                    assert item['width'] > 0 and item['height'] > 0 and item['hit'], item
                    assert 0 <= item['x'] and item['x'] + item['width'] <= geometry['width'] + 1, item
                for index, item in enumerate(geometry['buttons']):
                    for other in geometry['buttons'][index + 1:]:
                        overlap_x = min(item['x'] + item['width'], other['x'] + other['width']) - max(item['x'], other['x'])
                        overlap_y = min(item['y'] + item['height'], other['y'] + other['height']) - max(item['y'], other['y'])
                        assert overlap_x <= 1 or overlap_y <= 1, (item, other)
                driver.save_screenshot(str(output / f'setup-{width}.png'))
                close = button('Dismiss Mac setup guidance')
                driver.execute_script('arguments[0].focus()', close)
                assert driver.execute_script('return document.activeElement===arguments[0]', close)
                close.send_keys(Keys.ENTER)
                wait.until(lambda d: notice() is None)
                previous = inventory.call_count
                button('Refresh').click()
                wait.until(lambda d: inventory.call_count > previous and button('Refresh').is_enabled())
                assert notice() is None, 'An unchanged dismissed notice returned on refresh'
                rows.append(geometry)
                print('PASS native Safari setup disclosure, containment and keyboard dismissal:', geometry['width'], flush=True)
            driver.refresh()
            wait.until(lambda d: notice())
            setup.return_value = []
            button('Check again').click()
            wait.until(lambda d: notice() is None)
            setup.return_value = diagnostics.copy()
            button('Refresh').click()
            wait.until(lambda d: notice())
            print('PASS native Safari setup recovery and subsequent recurrence', flush=True)
            (output / 'result.json').write_text(json.dumps({'status': 'passed', 'viewports': rows}, indent=2) + '\n')
    except BaseException:
        if driver:
            driver.save_screenshot(str(output / 'failure.png'))
            (output / 'failure-document.txt').write_text(driver.find_element(By.TAG_NAME, 'body').text)
        raise
    finally:
        if driver:
            driver.quit()
        if server:
            server.should_exit = True
        if thread:
            thread.join(timeout=20)
            assert not thread.is_alive(), 'The owned manager did not stop'
        fixture.doCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output.resolve())

"""Compact AWS and troubleshooting collections through the shipped browser UI.

Uses native AWS metadata and isolated synthetic container observations. No engine,
account, worker or model is started; native log ownership has separate coverage.
"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import uvicorn
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import aws_profiles, manager_http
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
            cleanup.enter_context(patch.dict(os.environ,
                XDG_CONFIG_HOME=str(fixture.root / 'host-config'),
                SANDBOX_REGISTRY_DIR=str(fixture.root / 'library')))
            for i in range(31):
                aws_profiles.save(f'Research {i:02}', {
                    'profile': f'host-profile-{i:02}',
                    'role': f'arn:aws:iam::123456789012:role/Research{i:02}',
                    'region': 'eu-west-1',
                    'grants': [{'Action': 'ec2:DescribeRegions', 'Resource': '*'}]})
                fixture.app.library_draft({'id': secrets.token_hex(16), 'revision': 0,
                    'values': {'kind': 'aws', 'name': f'Draft {i:02}'}})
            cleanup.enter_context(patch.object(fixture.app.service, 'inventory', autospec=True,
                return_value=[{'name': 'example', 'workspace': '/fixture/project',
                    'profile': 'base', 'config': fixture.config, 'dev': 'exited', 'settings_request': {}}]))
            containers = [{'name': f'fixture-container-{i:02}', 'role': f'Service {i:02}',
                'status': ['running', 'exited', 'paused', 'future-state'][i % 4],
                'purpose': 'Full service purpose. ' * 30 + 'Final detail.'} for i in range(31)]
            diagnostic = {'name': 'example', 'instance': fixture.generation(), 'engine': 'podman',
                'containers': containers, 'inspection_error': '',
                'alerts': [{'title': 'SSH service unavailable', 'description': 'Check this sandbox’s containers.',
                    'action': 'containers', 'blocking': True},
                    {'title': 'Settings request', 'description': 'A retained request awaits review.',
                     'action': 'settings-request', 'blocking': False}],
                'request_id': 'a' * 32,
                'profile': {'name': 'base', 'description': '', 'information': [],
                    'information_error': '', 'guide': '', 'guide_error': ''}}
            cleanup.enter_context(patch.object(fixture.app, 'diagnostics', autospec=True,
                side_effect=lambda name: diagnostic))
            async def logs(name, body):
                return {'instance': diagnostic['instance'], 'container': body['container'],
                    'container_id': 'b' * 64, 'tail': body['tail'], 'exit_status': 0,
                    'truncated': False, 'display_bytes': 128, 'output': 'Preserved native-shaped log output.'}
            cleanup.enter_context(patch.object(fixture.app, 'container_logs', autospec=True, side_effect=logs))
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            http = manager_http.HTTP(fixture.root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=fixture.app)
            server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
            thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < deadline, 'Collection controller did not become ready'
                    time.sleep(.01)
                with sync_playwright() as driver:
                    browser = driver.chromium.launch()
                    try:
                        page = browser.new_page(viewport={'width': 1440, 'height': 900}, reduced_motion='reduce')
                        errors, console_errors = [], []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        page.on('console', lambda message: console_errors.append(message.text) if message.type == 'error' else None)
                        page.goto(http.pair())
                        expect(page).to_have_title('AI Sandbox Factory')
                        nav = page.get_by_role('navigation', name='Main navigation')
                        nav.get_by_role('button', name='Library', exact=True).click()
                        page.get_by_role('tab', name='AWS access', exact=True).click()
                        table = page.get_by_role('table', name='AWS profiles', exact=True)
                        expect(table.locator('tbody tr')).to_have_count(25)
                        expect(page.get_by_role('dialog')).to_have_count(0)
                        page.get_by_text('Saved AWS profile drafts', exact=True).click()
                        drafts = page.get_by_role('table', name='AWS profile drafts', exact=True)
                        expect(drafts.locator('tbody tr')).to_have_count(25)
                        pages = page.get_by_role('navigation', name='AWS profile drafts pages', exact=True)
                        pages.get_by_role('button', name='Next page', exact=True).click()
                        expect(drafts.locator('tbody tr')).to_have_count(6)
                        page.get_by_role('searchbox', name='Search AWS profile drafts', exact=True).fill('Draft 30')
                        expect(drafts.locator('tbody tr')).to_have_count(1)
                        drafts.get_by_role('button', name='Save AWS access profile · Draft 30', exact=True).click()
                        expect(page.get_by_label('Profile name', exact=True)).to_have_value('Draft 30')
                        page.get_by_role('button', name='All AWS profiles', exact=True).click()
                        expect(table.locator('tbody tr')).to_have_count(25)
                        measurements = {}
                        for width in (1440, 820, 390):
                            page.set_viewport_size({'width': width, 'height': 900})
                            selected = page.get_by_role('tab', name='AWS access', exact=True)
                            expect(selected).to_be_in_viewport(ratio=.99)
                            assert_page_width(page)
                            assert_action_groups(page)
                            boxes = table.locator('tbody tr').evaluate_all('rows => rows.slice(0,8).map(row => row.getBoundingClientRect().height)')
                            assert all(height > 0 for height in boxes), boxes
                            if width == 1440:
                                assert all(48 <= height <= 56 for height in boxes), boxes
                            measurements[f'aws-{width}'] = boxes
                            page.screenshot(path=str(output / f'aws-{width}.png'))
                        search = page.get_by_role('searchbox', name='Search AWS profiles', exact=True)
                        search.fill('Research30')
                        expect(table.locator('tbody tr')).to_have_count(1)
                        trigger = table.get_by_role('button', name='Research 30, view details', exact=True)
                        trigger.focus()
                        page.keyboard.press('Enter')
                        dialog = page.get_by_role('dialog')
                        expect(dialog).to_contain_text('arn:aws:iam::123456789012:role/Research30')
                        expect(dialog).to_contain_text('ec2:DescribeRegions · *')
                        page.keyboard.press('Escape')
                        expect(trigger).to_be_focused()
                        page.route('**/api/library/aws', lambda route: route.fulfill(status=503, json={'error': 'Synthetic AWS refresh unavailable'}))
                        page.get_by_role('button', name='Refresh profiles', exact=True).click()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic AWS refresh unavailable')
                        expect(table.locator('tbody tr')).to_have_count(1)
                        expect(table.get_by_role('button', name='More actions for Research 30', exact=True)).to_be_disabled()
                        page.unroute('**/api/library/aws')
                        page.get_by_role('button', name='Refresh profiles', exact=True).click()
                        expect(page.get_by_role('alert')).to_have_count(0)
                        search.fill('')
                        page.get_by_role('navigation', name='AWS profiles pages', exact=True).get_by_role('button', name='Next page', exact=True).click()
                        expect(table.locator('tbody tr')).to_have_count(6)
                        table.get_by_role('button', name='More actions for Research 30', exact=True).click()
                        page.get_by_role('menuitem', name='Edit Research 30…', exact=True).click()
                        expect(page.get_by_label('Profile name', exact=True)).to_have_value('Research 30')
                        page.get_by_role('button', name='All AWS profiles', exact=True).click()
                        page.get_by_role('searchbox', name='Search AWS profiles', exact=True).fill('Research30')
                        table.get_by_role('button', name='More actions for Research 30', exact=True).click()
                        page.get_by_role('menuitem', name='Duplicate Research 30…', exact=True).click()
                        expect(page.get_by_label('Profile name', exact=True)).to_have_value('Research 30 copy')
                        nav.get_by_role('button', name='Sandboxes', exact=True).click()
                        row = page.get_by_role('row').filter(has=page.get_by_text('example', exact=True))
                        row.get_by_role('button', name='More actions for example', exact=True).click()
                        page.get_by_role('menuitem', name='Troubleshooting', exact=True).click()
                        table = page.get_by_role('table', name='Sandbox containers', exact=True)
                        expect(table.locator('tbody tr')).to_have_count(25)
                        for width in (1440, 820, 390):
                            page.set_viewport_size({'width': width, 'height': 900})
                            assert_page_width(page)
                            assert_action_groups(page)
                            marker = table.locator('.container-status').first
                            expect(marker).to_have_text('Running')
                            expect(marker.locator('svg[aria-hidden="true"]')).to_have_count(1)
                            rect = marker.bounding_box()
                            assert rect and rect['width'] > 0 and rect['height'] <= 24, (width, rect)
                            boxes = table.locator('tbody tr').evaluate_all('rows => rows.slice(0,8).map(row => row.getBoundingClientRect().height)')
                            if width == 1440:
                                assert all(48 <= height <= 56 for height in boxes), boxes
                            measurements[f'containers-{width}'] = boxes
                            page.screenshot(path=str(output / f'containers-{width}.png'))
                        search = page.get_by_role('searchbox', name='Search Sandbox containers', exact=True)
                        search.fill('exited')
                        expect(table.locator('tbody tr')).to_have_count(8)
                        expect(table.locator('.container-status').first).to_have_text('Stopped')
                        search.fill('fixture-container-00')
                        table.get_by_role('button', name='Service 00, view details', exact=True).click()
                        dialog = page.get_by_role('dialog')
                        expect(dialog).to_contain_text('Final detail.')
                        expect(dialog).to_contain_text('fixture-container-00')
                        page.keyboard.press('Escape')
                        # A failed refresh preserves the exact table, search and details.
                        page.route('**/api/sandboxes/example/diagnostics', lambda route: route.fulfill(status=503, json={'error': 'Synthetic refresh unavailable'}))
                        page.get_by_role('button', name='Refresh details', exact=True).click()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic refresh unavailable')
                        expect(search).to_have_value('fixture-container-00')
                        expect(table.locator('tbody tr')).to_have_count(1)
                        expect(table.get_by_role('button', name='Read logs', exact=True)).to_be_disabled()
                        table.get_by_role('button', name='Service 00, view details', exact=True).click()
                        expect(page.get_by_role('dialog')).to_contain_text('Final detail.')
                        page.get_by_role('button', name='Close details', exact=True).click()
                        page.unroute('**/api/sandboxes/example/diagnostics')
                        page.get_by_role('button', name='Refresh details', exact=True).click()
                        expect(page.get_by_role('alert')).to_have_count(0)
                        table.get_by_role('button', name='Read logs', exact=True).click()
                        expect(page.get_by_label('Container', exact=True)).to_have_value('fixture-container-00')
                        page.get_by_role('button', name='Read logs', exact=True).click()
                        expect(page.get_by_role('region', name='Container log output')).to_contain_text('Preserved native-shaped log output.')
                        page.route('**/api/sandboxes/example/diagnostics', lambda route: route.fulfill(status=503, json={'error': 'Synthetic failed log refresh'}))
                        page.get_by_role('button', name='Refresh details', exact=True).click()
                        expect(page.get_by_role('alert')).to_contain_text('Synthetic failed log refresh')
                        expect(page.get_by_role('region', name='Container log output')).to_contain_text('Preserved native-shaped log output.')
                        page.unroute('**/api/sandboxes/example/diagnostics')
                        diagnostic['containers'] = None
                        diagnostic['inspection_error'] = 'Synthetic engine inspection failed'
                        page.get_by_role('button', name='Refresh details', exact=True).click()
                        expect(page.get_by_text('Showing previously loaded details.', exact=False)).to_be_visible()
                        expect(page.get_by_role('region', name='Container log output')).to_contain_text('Preserved native-shaped log output.')
                        expect(page.get_by_role('button', name='Read logs', exact=True)).to_be_disabled()
                        diagnostic['containers'] = containers
                        diagnostic['inspection_error'] = ''
                        page.get_by_role('button', name='Refresh details', exact=True).click()
                        expect(page.get_by_role('button', name='Read logs', exact=True)).to_be_enabled()
                        page.get_by_role('tab', name='Alerts', exact=True).click()
                        alerts = page.locator('.diagnostic-alerts')
                        expect(alerts.locator('details[open]')).to_have_count(0)
                        expect(alerts).to_contain_text('Action required')
                        alerts.locator('summary').filter(has_text='SSH service unavailable').focus()
                        page.keyboard.press('Enter')
                        expect(alerts.get_by_text('Check this sandbox’s containers.', exact=True)).to_be_visible()
                        alerts.locator('summary').filter(has_text='Settings request').click()
                        expect(alerts.get_by_role('button', name='View settings request', exact=True)).to_be_visible()
                        assert_page_width(page)
                        page.screenshot(path=str(output / 'alerts-390.png'))
                        assert not errors, errors
                        assert not [error for error in console_errors if '503' not in error], console_errors
                        report.write_text(json.dumps({'status': 'passed', 'browser': 'Chromium; Browser plugin not available',
                            'measurements': measurements, 'errors': errors, 'engine_calls': 0, 'worker_calls': 0}, indent=2))
                    except BaseException:
                        page.screenshot(path=str(output / 'failure.png'), full_page=True)
                        (output / 'failure-dom.txt').write_text(page.locator('body').inner_text())
                        raise
                    finally:
                        browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=20)
                assert not thread.is_alive(), 'Collection controller did not stop'
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

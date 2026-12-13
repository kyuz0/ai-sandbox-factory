"""Reproduce stale local port policy and a stopped gateway independently."""
import argparse
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from ai_sandbox_factory import manager, sandbox
from browser_provider_replacement import Catalogue
from browser_toolbar import _run
from manager_geometry import assert_action_error_revealed, assert_page_width, stub_application_update


def exercise(state, output, launcher):
    config = json.loads((state / 'config.json').read_text())
    name = config['name']
    workspace, gateway = sandbox.names(config)[:2]
    original = sandbox.inspect(config, workspace)
    proxy = sandbox.inspect(config, gateway)
    assert original and proxy and name.startswith('toolbar-test-')
    policy = state / 'squid.conf'
    expected = sandbox.network_policy(config, [])
    assert config['options']['web_access']['enabled']
    assert expected == sandbox.squid_config([('local-model.internal', int(config['local_model_ports']))])
    assert policy.read_text() == expected
    command = [sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state.parent)]

    def diagnose(*options, status=0):
        r = subprocess.run([*command, 'diagnose', name, '--json', *options], text=True, capture_output=True)
        assert r.returncode == status, (r.stdout, r.stderr)
        report = json.loads(r.stdout)
        if not status:
            assert not report['issues'] and any('catalogue' in item for item in report['checks'])
        return report

    diagnose()
    # Previous launchers wrote the website rules to a local-only gateway.
    policy.write_text(sandbox.squid_config([('example.org', 443)]))
    subprocess.run(['podman', 'restart', proxy['Id']], check=True)
    sandbox.wait_gateway(config)
    assert diagnose(status=1)['repair'] == ['policy']
    subprocess.run([*command, 'up', name], check=True)
    assert policy.read_text() == expected
    diagnose()
    subprocess.run(['podman', 'stop', proxy['Id']], check=True)
    assert diagnose(status=1)['repair'] == ['gateway']
    diagnose('--repair')
    subprocess.run(['podman', 'stop', proxy['Id']], check=True)
    url = manager.start(state.parent)
    try:
        with sync_playwright() as client:
            browser = client.chromium.launch()
            page = browser.new_page()
            stub_application_update(page)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(url)
            shortcut = page.get_by_role('button', name='Check connections')
            for width in (1440, 820, 390):
                page.set_viewport_size({'width': width, 'height': 900})
                expect(shortcut).to_be_visible()
                shortcut.focus()
                assert_page_width(page)
                expect(shortcut).to_be_in_viewport()
                assert shortcut.evaluate('''button => {
                    const warning = button.previousElementSibling.getBoundingClientRect();
                    const action = button.getBoundingClientRect();
                    return warning.width > 0 && warning.height > 0 && action.width > 0 && action.height > 0
                        && (action.left - warning.right >= 12 || action.top - warning.bottom >= 8);
                }'''), 'The gateway alert must not touch its action or focus outline'
                page.screenshot(path=output / f'offline-{width}.png')
            page.keyboard.press('Enter')
            health = page.get_by_role('region', name='Sandbox health')
            button = health.get_by_role('button', name='Diagnose')
            # Hold just the first response to inspect pending state and a
            # recoverable failure. Subsequent checks use the actual engine.
            def unavailable(route):
                expect(health.get_by_role('button', name='Checking…')).to_be_disabled()
                route.fulfill(status=503, json={'error': 'Container engine is busy. Try again.'})

            page.route('**/diagnose', unavailable, times=1)
            button.focus()
            page.keyboard.press('Enter')
            error = health.get_by_role('alert')
            assert_action_error_revealed(page, error)
            error.get_by_role('button', name='Dismiss').click()
            expect(error).to_have_count(0)
            button.focus()
            page.keyboard.press('Enter')
            expect(health).to_contain_text('gateway is stopped', timeout=30000)
            repair = health.get_by_role('button', name='Repair connections')
            for width in (1440, 820, 390):
                page.set_viewport_size({'width': width, 'height': 900})
                repair.focus()
                repair.scroll_into_view_if_needed()
                assert_page_width(page)
                bounds = health.bounding_box()
                rect = repair.bounding_box()
                assert bounds and rect and rect['width'] > 0 and rect['height'] > 0
                assert bounds['x'] <= rect['x'] and rect['x'] + rect['width'] <= bounds['x'] + bounds['width']
                expect(repair).to_be_in_viewport()
                page.screenshot(path=output / f'diagnosis-{width}.png')
            page.keyboard.press('Enter')
            confirm = page.get_by_role('button', name='Repair connections', exact=True)
            expect(page.get_by_role('heading', name='What will happen')).to_be_visible()
            with page.expect_response(lambda r: r.url.endswith('/lifecycle-apply')) as result:
                confirm.click()
            assert result.value.ok, result.value.text()
            job = result.value.json()['id']
            expect(page.locator(f'[data-job-id="{job}"] .job-status')).to_contain_text('Completed', timeout=90000)
            assert not errors, errors
            browser.close()
    finally:
        manager.stop(state.parent)
    diagnose()
    after = sandbox.inspect(config, workspace)
    assert (after['Id'], after['State']['StartedAt']) == (original['Id'], original['State']['StartedAt'])
    assert launcher.poll() is None
    return ['Saved ports restored on startup', 'CLI and browser repaired a stopped gateway',
            'Model catalogue responded', 'Original workspace and editor stayed open']


def check(output):
    with ThreadingHTTPServer(('127.0.0.1', 0), Catalogue) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            _run(output, create_options={'web_access': {'enabled': True}},
                 create_configuration={'network': 'unrestricted', 'local_model_ports': str(server.server_port)},
                 exercise_check=exercise)
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output.resolve())

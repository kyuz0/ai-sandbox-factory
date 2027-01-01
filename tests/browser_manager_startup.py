"""Exercise first launch through the installed CLI, including the printed fallback."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from manager_geometry import assert_action_groups, assert_page_width, settle_disclosures


def creation_steps(page):
    def button(label):
        return page.get_by_role('button', name=label, exact=True)

    button('Expert').press('Enter')
    workspace = page.locator('[data-field="workspace"]')
    mkdir = page.locator('[data-field="mkdir"]')
    ports = page.get_by_label('Local model ports', exact=True)
    page.get_by_label('Sandbox name', exact=True).fill('first-project')
    workspace.locator('input').fill('~/projects/first-project')
    mkdir.get_by_role('switch').check()
    for width in (1440, 834, 390):
        page.set_viewport_size({'width': width, 'height': 900})
        expect(ports).not_to_be_visible()
        folder, toggle = workspace.bounding_box(), mkdir.bounding_box()
        assert folder and toggle and min(folder['width'], toggle['width'], folder['height'], toggle['height']) > 0
        assert abs(folder['x'] - toggle['x']) <= 1
        assert 8 <= toggle['y'] - folder['y'] - folder['height'] <= 24
        assert_action_groups(page)
        assert_page_width(page)
        button('Continue to settings').press('Enter')
        expect(ports).to_be_editable()
        expect(workspace).not_to_be_visible()
        assert ports.evaluate("e => !e.closest('details').parentElement.closest('details')")
        field = page.locator('[data-field="local_model_ports"]').bounding_box()
        assert field and min(field['width'], field['height']) > 0
        expect(button('Update key options')).to_have_count(0)
        expect(page.get_by_text('More actions → Models',exact=True)).to_be_visible()
        ports.fill('8000')
        auth = page.get_by_label('API key for port 8000', exact=True)
        expect(auth).to_have_value('later')
        assert auth.evaluate('''node => {
            const a = document.querySelector('[data-field="local_model_ports"]').getBoundingClientRect();
            const b = node.closest('[data-control]').getBoundingClientRect();
            return b.width > 0 && b.height > 0 && Math.abs(a.left - b.left) <= 1 && b.top - a.bottom >= 8;
        }''')
        ports.fill('')
        expect(auth).to_have_count(0)
        assert_action_groups(page)
        assert_page_width(page)
        button('Back').press('Enter')
        expect(workspace.locator('input')).to_have_value('~/projects/first-project')
        expect(mkdir.get_by_role('switch')).to_be_checked()
    button('Continue to settings').click()
    network = page.locator('details[data-category-id="network-settings"]')
    network.locator(':scope > summary').press('Enter')
    network.get_by_label('Network mode', exact=True).select_option('allowlist')
    services = network.locator('.choice-group details').filter(has_text='Developer services')
    services.locator('summary').press('Enter')
    search = network.get_by_label('Search Website categories', exact=True)
    topics = network.locator('.choice-group details').filter(has_text='Topics')
    credit = topics.locator('.curlie-credit')
    boxes = services.get_by_role('checkbox')
    for width in (1440, 834, 390):
        page.set_viewport_size({'width': width, 'height': 900})
        settle_disclosures(page)
        topics.locator('summary').press('Enter')
        settle_disclosures(page)
        expect(credit).to_be_visible()
        source = credit.get_by_role('link', name='Curlie.org')
        expect(source).to_have_attribute('href', 'https://curlie.org/')
        expect(credit.get_by_role('link', name='CC BY 3.0')).to_have_attribute(
            'href', 'https://creativecommons.org/licenses/by/3.0/')
        page.keyboard.press('Tab')
        expect(source).to_be_focused()
        assert credit.evaluate('''node => {
            const rect = node.getBoundingClientRect(), parent = node.parentElement.getBoundingClientRect();
            const actions = node.nextElementSibling.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0 && rect.left >= parent.left && rect.right <= parent.right
                && rect.bottom <= actions.top && node.scrollWidth <= node.clientWidth;
        }''')
        assert_page_width(page)
        topics.locator('summary').press('Enter')
        expect(credit).not_to_be_visible()
        if services.get_by_role('button', name='Clear all').is_enabled():
            services.get_by_role('button', name='Clear all').click()
        expect(services.locator('input:checked')).to_have_count(0)
        boxes.first.check()
        count = boxes.count()
        assert count > 1
        expect(services.locator('summary')).to_contain_text(f'1 of {count} selected')
        services.get_by_role('button', name='Select all').press('Enter')
        expect(services.locator('input:checked')).to_have_count(count)
        search.fill('Python')
        expect(boxes).to_have_count(1)
        services.get_by_role('button', name='Clear shown').click()
        search.fill('')
        expect(services.locator('input:checked')).to_have_count(count - 1)
        search.fill('Python')
        services.get_by_role('button', name='Select shown').press('Enter')
        search.fill('')
        expect(services.locator('input:checked')).to_have_count(count)
        services.locator('summary').press('Enter')
        expect(services.get_by_role('button', name='Clear all')).not_to_be_visible()
        services.locator('summary').press('Enter')
        expect(services.locator('input:checked')).to_have_count(count)
        assert_action_groups(page)
        assert_page_width(page)
    hermes = network.locator('.choice-group details').filter(has=page.locator('summary').filter(has_text='Hermes'))
    hermes.locator('summary').press('Enter')
    marketplace = hermes.get_by_label('Hermes Marketplace', exact=True)
    clawhub = hermes.get_by_label('ClawHub', exact=True)
    expect(marketplace).not_to_be_checked()
    expect(clawhub).not_to_be_checked()
    marketplace.press('Space')
    search.fill('ClawHub')
    hermes.get_by_role('button', name='Select shown').click()
    search.fill('')
    expect(marketplace).to_be_checked()
    expect(clawhub).to_be_checked()
    clawhub.press('Space')
    expect(hermes.locator('summary')).to_contain_text('1 of 2 selected')
    button('Back').click()
    button('Continue to settings').click()
    expect(services.locator('input:checked')).to_have_count(count)
    expect(marketplace).to_be_checked()
    expect(clawhub).not_to_be_checked()


def check(cli):
    with tempfile.TemporaryDirectory(prefix='factory-first-launch-') as temporary:
        root = Path(temporary)
        # Capture the OS handoff. Open its exact URL in a real, empty browser context.
        opener = root / 'xdg-open'
        opener.write_text('#!/bin/sh\numask 077\nprintf "%s" "$1" > "$HANDOFF.tmp" && mv "$HANDOFF.tmp" "$HANDOFF"\n')
        opener.chmod(0o700)
        for name in ('open', 'wslview'):
            (root / name).symlink_to(opener)
        handoff = root / 'handoff'
        env = dict(os.environ, HANDOFF=str(handoff), DISPLAY=':0', PATH=str(root)+os.pathsep+os.environ['PATH'],
                   XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'packages'))
        env.pop('PYTHONPATH', None)

        def run(*args):
            return subprocess.check_output([str(cli), '--state-dir', str(root / 'state'), *args],
                                           cwd=root, env=env, text=True).strip()

        def visit(browser, url, *, replay=False, configure=False):
            page = browser.new_page()
            try:
                assert urlsplit(url).hostname == '127.0.0.1' and '#pair=' in url
                with page.expect_response(lambda r: r.url.endswith('/api/pair')) as pairing:
                    page.goto(url)
                status = pairing.value.status
                if replay:
                    assert status == 403, 'One-use link accepted twice'
                    expect(page.get_by_role('alert')).to_contain_text('expired or was already used')
                    expect(page.get_by_text('ai-sandbox-factory web --no-browser', exact=True)).to_be_visible()
                    expect(page.get_by_text('No saved sandboxes', exact=False)).to_have_count(0)
                    return
                assert status == 200, f'Fresh browser pairing returned HTTP {status}'
                new = page.get_by_role('button', name='New sandbox', exact=True)
                expect(new).to_be_enabled(timeout=30000)
                assert not urlsplit(page.url).fragment
                with page.expect_response(lambda r: r.url.endswith('/api/inventory')) as inventory:
                    page.reload()
                assert inventory.value.ok and inventory.value.json()['sandboxes'] == []
                if configure:
                    summary = page.locator('.factory-releases summary')
                    expect(summary).to_be_visible(timeout=30000)
                    summary.press('Enter')
                    notes = page.locator('.factory-releases')
                    expect(notes).not_to_contain_text('Container updates')
                    expect(notes.get_by_role('link', name='All releases')).to_have_attribute(
                        'href', 'https://github.com/kyuz0/ai-sandbox-factory/releases')
                    guide = notes.get_by_role('link', name='Upgrade guide', exact=False)
                    expect(guide).to_be_visible()
                    assert guide.get_attribute('href').endswith('/docs/usage.md#update-factory-and-sandboxes')
                    expect(guide).to_have_attribute('rel', 'noreferrer')
                    for width in (1440, 834, 390):
                        page.set_viewport_size({'width': width, 'height': 900})
                        assert_page_width(page)
                        assert notes.evaluate('''box => [...box.querySelectorAll("a")].every(link => {
                            const r = link.getBoundingClientRect(), b = box.getBoundingClientRect();
                            return r.width > 0 && r.height > 0 && r.left >= b.left-1 && r.right <= b.right+1;
                        })''')
                    summary.press('Space')
                    expect(guide).to_be_hidden()
                    page.set_viewport_size({'width': 1280, 'height': 720})
                new.click()
                expect(page.get_by_label('Sandbox name', exact=True)).to_be_editable(timeout=30000)
                if configure:
                    creation_steps(page)
            finally:
                page.close()

        try:
            with sync_playwright() as pw:
                for engine in (pw.chromium, pw.firefox):
                    browser = engine.launch()
                    try:
                        printed = run('--web-ui')
                        deadline = time.monotonic() + 10
                        while not handoff.exists():
                            if time.monotonic() >= deadline:
                                raise RuntimeError('No browser URL reached the desktop opener')
                            time.sleep(.05)
                        automatic = handoff.read_text()
                        handoff.unlink()
                        visit(browser, automatic)
                        visit(browser, printed)
                        visit(browser, automatic, replay=True)
                        visit(browser, printed, replay=True)
                        visit(browser, run('web', '--no-browser'), configure=True)
                        assert not handoff.exists(), 'Manual link also launched a browser'
                        print(engine.name, 'paired, reloaded, checked workspace, ports and filtered selections')
                    finally:
                        browser.close()
        finally:
            run('web', 'stop')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cli', type=Path)
    check(parser.parse_args().cli.resolve(strict=True))

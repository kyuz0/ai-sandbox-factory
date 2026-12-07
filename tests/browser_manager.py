"""Local real-browser manager checks against a disposable saved configuration.

Use --state-root only for a fixture whose saved config may be read. This test
edits/discards its own settings draft and asserts the sandbox config is unchanged.
It never starts, stops, builds or updates a sandbox.
"""
import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def run(url, state_root, name, output, *, browser_name="chromium", smoke=False):
    output.mkdir(parents=True, exist_ok=True)
    report = output / ("firefox-smoke.json" if smoke else "result.json")
    report.unlink(missing_ok=True)
    config = state_root / name / 'config.json'
    before = config.read_bytes()
    memory = "6g" if json.loads(before).get("memory") == "8g" else "8g"
    existing = (state_root / name / "allowlist.txt").read_text()
    destination = "docs.python.org:443" if existing.strip() != "docs.python.org:443" else "pypi.org:443"
    errors = []
    saved_id = None
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        try:
            page = browser.new_page(viewport={'width': 1536, 'height': 1024}, reduced_motion='reduce')
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
            page.goto(url)
            expect(page).to_have_title('AI Sandbox Factory')
            expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
            row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
            expect(row).to_have_count(1)
            page.screenshot(path=str(output / 'dashboard.png'), full_page=True)
            page.get_by_role('textbox', name='Find a sandbox').fill('no-such-sandbox')
            expect(page.get_by_text('No sandboxes match your search.')).to_be_visible()
            page.get_by_role('textbox', name='Find a sandbox').fill('')
            row.get_by_role('button', name='Settings', exact=True).click()
            expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
            if smoke:
                page.set_viewport_size({'width': 390, 'height': 844})
                expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                assert config.read_bytes() == before
                assert not errors, errors
                page.screenshot(path=str(output / 'firefox-smoke.png'), full_page=True)
                report.write_text(json.dumps({'status': 'passed', 'browser': browser_name,
                    'flows': ['pair', 'inventory', 'filter', 'settings', 'narrow layout'], 'console_errors': errors}) + '\n')
                return
            areas = page.get_by_role('navigation', name='Settings areas')

            def save(action):
                nonlocal saved_id
                with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/draft')) as pending:
                    action()
                response = pending.value
                assert response.status == 200, response.text()
                saved_id = response.json()['id']
                expect(page.locator('.draft-footer').get_by_role('status')).to_contain_text('Draft saved on this computer')

            areas.get_by_role('button', name='Resources & environment', exact=False).click()
            save(lambda: page.get_by_role('textbox', name='Memory limit', exact=True).fill(memory))
            areas.get_by_role('button', name='Network and Web Search', exact=False).click()
            save(lambda: page.get_by_role('textbox', name='Additional allowed destinations', exact=True).fill(destination))
            areas.get_by_role('button', name='Pi features', exact=False).click()
            goals = page.get_by_role('switch', name='Goals', exact=True)
            save(lambda: goals.set_checked(not goals.is_checked()))
            expect(page.get_by_text('3 changes across 3 areas', exact=True)).to_be_visible()
            page.screenshot(path=str(output / 'settings.png'), full_page=True)
            page.get_by_role('button', name='Review all changes', exact=True).click()
            expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
            expect(page.get_by_text(memory, exact=True)).to_be_visible()
            expect(page.get_by_text(destination, exact=True)).to_be_visible()
            page.screenshot(path=str(output / 'review.png'), full_page=True)
            page.get_by_role('button', name='Back to editing', exact=True).click()
            page.reload()
            expect(page.get_by_role('heading', name='Sandboxes', exact=True)).to_be_visible()
            row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
            row.get_by_role('button', name='Settings', exact=True).click()
            page.locator('.saved-drafts > summary').click()
            page.locator(f'[data-draft-id="{saved_id}"]').get_by_role('button', name='Resume draft', exact=True).click()
            expect(page.get_by_text('3 changes across 3 areas', exact=True)).to_be_visible()
            page.get_by_role('button', name='Discard draft', exact=True).click()
            expect(page.get_by_role('dialog')).to_contain_text('Discard this settings draft?')
            expect(page.get_by_role('button', name='Keep editing', exact=True)).to_be_focused()
            page.keyboard.press('Escape')
            expect(page.get_by_role('dialog')).to_have_count(0)
            expect(page.get_by_role('button', name='Discard draft', exact=True)).to_be_focused()
            expect(page.get_by_text('3 changes across 3 areas', exact=True)).to_be_visible()
            page.set_viewport_size({'width': 390, 'height': 844})
            page.screenshot(path=str(output / 'narrow.png'), full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'The document overflows the narrow viewport'
            page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
            last_control = page.locator('.settings-form > *').last
            footer = page.locator('.draft-footer')
            expect(last_control).to_be_visible()
            assert last_control.bounding_box()['y'] + last_control.bounding_box()['height'] < footer.bounding_box()['y'], 'Footer hides the last settings group'
            assert not errors, 'Unexpected browser errors before fault injection: ' + '\n'.join(errors)
            # Force a save error: navigation must keep both the view and edits.
            page.set_viewport_size({'width': 1536, 'height': 1024})
            areas.get_by_role('button', name='Resources & environment', exact=False).click()
            draft_route = '**/api/sandboxes/*/draft'
            page.route(draft_route, lambda route: route.fulfill(status=503, json={'error': 'Synthetic disk failure; retry saving.'}))
            page.get_by_role('textbox', name='Memory limit', exact=True).fill('10g')
            expect(page.get_by_role('alert')).to_contain_text('Synthetic disk failure')
            page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
            expect(page.get_by_role('heading', name='Sandbox settings', exact=True)).to_be_visible()
            expect(page.get_by_role('textbox', name='Memory limit', exact=True)).to_have_value('10g')
            page.unroute(draft_route)
            save(lambda: page.get_by_role('button', name='Retry saving', exact=True).click())
            # A rejected discard keeps the draft and exposes its cause inside the dialog.
            discard_route = '**/api/drafts/*/discard'
            page.route(discard_route, lambda route: route.fulfill(status=503, json={'error': 'Synthetic discard failure; retry.'}))
            page.get_by_role('button', name='Discard draft', exact=True).click()
            page.get_by_role('button', name='Discard this draft', exact=True).click()
            expect(page.get_by_role('dialog').get_by_role('alert')).to_contain_text('Synthetic discard failure')
            page.keyboard.press('Escape')
            page.unroute(discard_route)
            page.get_by_role('button', name='Discard draft', exact=True).click()
            with page.expect_response(lambda response: response.url.endswith('/discard')) as deletion:
                page.get_by_role('button', name='Discard this draft', exact=True).click()
            assert deletion.value.status == 200, deletion.value.text()
            expect(page.get_by_text('No changes', exact=True)).to_be_visible()
            assert config.read_bytes() == before, 'Draft/review changed the saved sandbox configuration'
            assert errors == ['Failed to load resource: the server responded with a status of 503 (Service Unavailable)'] * 2, 'Unexpected errors during the two synthetic HTTP failures: ' + '\n'.join(errors)
            report.write_text(json.dumps({'status': 'passed', 'viewports': ['1536x1024', '390x844'],
                'flows': ['pair', 'inventory', 'filter', 'three-area draft', 'actual combined preview', 'reload recovery', 'cancel discard', 'failed save recovery', 'failed discard recovery', 'explicit discard', 'footer occlusion'],
                'console_errors': [], 'intentional_http_503_errors': 2, 'saved_config_unchanged': True}, indent=2) + '\n')
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--state-root', type=Path, required=True)
    parser.add_argument('--name', default='project-dev')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', choices=('chromium', 'firefox'), default='chromium')
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    run(args.url, args.state_root, args.name, args.output, browser_name=args.browser, smoke=args.smoke)


if __name__ == '__main__':
    main()

"""Built AWS Library forms with native detached profile saves and recovered drafts."""
import argparse
import json
import os
import re
import secrets
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from manager_geometry import stub_application_update
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import aws_profiles, manager, manager_application, sandbox
from ai_sandbox_factory.sandbox_options import SANDBOX_NAME, write_json


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-browser-aws-') as temporary:
        root = Path(temporary)
        state = root / 'state'
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(root / 'library'), XDG_CONFIG_HOME=str(root / 'config')):
            url = manager.start(state)
            errors = []
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    try:
                        stub_application_update(page)
                        page.goto(url)
                        nav = page.get_by_role('navigation', name='Main navigation')
                        areas = page.get_by_role('tablist', name='Library areas')
                        def profiles():
                            nav.get_by_role('button', name='Library', exact=True).click()
                            areas.get_by_role('tab', name='AWS access', exact=True).click()
                            expect(page.get_by_role('button', name='New AWS profile…', exact=True)).to_be_visible()
                        def accepted(label):
                            with page.expect_response(lambda response: response.url.endswith('/api/library/apply')) as response:
                                page.get_by_role('button', name=label, exact=True).click()
                            assert response.value.status == 200, response.value.text()
                            result = response.value.json()
                            card = page.locator(f'[data-job-id="{result["id"]}"]')
                            expect(card).to_contain_text('succeeded', timeout=30000)
                            return result
                        profiles()
                        page.get_by_role('button', name='New AWS profile…', exact=True).click()
                        page.get_by_label('Profile name', exact=True).fill('Research')
                        page.get_by_label('AWS profile on this computer', exact=True).fill('fixture-work')
                        page.get_by_label('IAM role ARN', exact=True).fill('arn:aws:iam::123456789012:role/Research')
                        page.get_by_label('AWS region', exact=True).fill('eu-west-1')
                        page.get_by_role('button', name='Add permission', exact=True).click()
                        page.get_by_label('AWS action', exact=True).fill('ec2:DescribeRegions')
                        page.get_by_label('Resource', exact=True).fill('*')
                        areas.get_by_role('tab', name='Skills', exact=True).click()
                        expect(page.get_by_role('button', name='Add skills…', exact=True)).to_be_visible()
                        areas.get_by_role('tab', name='AWS access', exact=True).click()
                        page.get_by_text('Saved AWS profile drafts', exact=True).click()
                        page.get_by_role('button', name='Save AWS access profile · Research', exact=True).click()
                        expect(page.get_by_label('AWS region', exact=True)).to_have_value('eu-west-1')
                        expect(page.get_by_label('AWS action', exact=True)).to_have_value('ec2:DescribeRegions')
                        page.get_by_role('button', name='Review AWS changes', exact=True).click()
                        expect(page.get_by_role('heading', name='Review AWS changes', exact=True)).to_be_visible()
                        expect(page.get_by_text('arn:aws:iam::123456789012:role/Research', exact=True)).to_be_visible()
                        page.set_viewport_size({'width': 390, 'height': 844})
                        button = page.get_by_role('button', name='Save profile', exact=True)
                        expect(button).to_be_visible()
                        box = button.bounding_box()
                        assert box and box['width'] > 0 and box['height'] > 0
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                        page.screenshot(path=str(output / 'aws-review-narrow.png'), full_page=True)
                        page.set_viewport_size({'width': 1440, 'height': 1000})
                        first = accepted('Save profile')
                        saved = next(iter(aws_profiles.entries().values()))
                        assert saved['profile_name'] == 'Research' and saved['region'] == 'eu-west-1'
                        profiles()
                        page.get_by_role('button', name='Edit Research…', exact=True).click()
                        page.get_by_label('AWS region', exact=True).fill('eu-west-2')
                        page.get_by_role('button', name='Review AWS changes', exact=True).click()
                        second = accepted('Save profile')
                        current = aws_profiles.entries()[saved['profile_id']]
                        assert current['region'] == 'eu-west-2'
                        profiles()
                        page.get_by_role('button', name='Duplicate Research…', exact=True).click()
                        expect(page.get_by_label('Profile name', exact=True)).to_have_value('Research copy')
                        page.get_by_role('button', name='Review AWS changes', exact=True).click()
                        third = accepted('Save profile')
                        assert len(aws_profiles.entries()) == 2
                        profiles()
                        page.get_by_role('button', name='Edit Research…', exact=True).click()
                        page.get_by_label('AWS region', exact=True).fill('eu-central-1')
                        page.get_by_role('button', name='Review AWS changes', exact=True).click()
                        held = []
                        page.route('**/api/library/apply', lambda route: held.append((route, route.fetch())))
                        page.get_by_role('button', name='Save profile', exact=True).click()
                        deadline = time.monotonic() + 15
                        while not held:
                            assert time.monotonic() < deadline, 'AWS submission did not reach admission'
                            page.wait_for_timeout(10)
                        areas.get_by_role('tab', name='Provider plugins', exact=True).click()
                        expect(page.get_by_role('button', name='Install provider…', exact=True)).to_be_visible()
                        route, response = held.pop()
                        assert response.status == 200, response.text()
                        fourth = response.json()
                        with page.expect_response(lambda reply: reply.url.endswith('/api/library/apply')) as lost:
                            route.fulfill(status=503, content_type='application/json', body=json.dumps({'error': 'Synthetic lost AWS admission reply'}))
                        lost.value.finished()
                        page.unroute('**/api/library/apply')
                        expect(page.get_by_role('button', name='Install provider…', exact=True)).to_be_visible()
                        areas.get_by_role('tab', name='AWS access', exact=True).click()
                        page.get_by_role('button', name='New AWS profile…', exact=True).click()
                        page.get_by_label('Profile name', exact=True).fill('Newer typed work')
                        notice = page.get_by_role('region', name='Unconfirmed Library submission')
                        notice.get_by_role('button', name='Retry exact submission', exact=True).click()
                        expect(notice).to_have_count(0)
                        expect(page.get_by_label('Profile name', exact=True)).to_have_value('Newer typed work')
                        nav.get_by_role('button', name='Jobs', exact=True).click()
                        expect(page.locator(f'[data-job-id="{fourth["id"]}"]')).to_contain_text('succeeded', timeout=30000)
                        assert len(aws_profiles.entries()) == 2
                        current = aws_profiles.entries()[saved['profile_id']]
                        assert current['region'] == 'eu-central-1'
                        profiles()
                        page.get_by_role('button', name='Edit Research…', exact=True).click()
                        page.get_by_label('Profile name', exact=True).fill('Retained stale edit')
                        aws_profiles.save('Concurrent research', {**current, 'region': 'eu-west-3'}, original=current)
                        page.get_by_role('button', name='Review AWS changes', exact=True).click()
                        expect(page.get_by_role('alert')).to_contain_text('changed after you opened')
                        expect(page.get_by_label('Profile name', exact=True)).to_have_value('Retained stale edit')
                        page.reload()
                        profiles()
                        page.get_by_text('Saved AWS profile drafts', exact=True).click()
                        page.get_by_role('button', name='Save AWS access profile · Retained stale edit', exact=True).click()
                        expect(page.get_by_label('Profile name', exact=True)).to_have_value('Retained stale edit')
                        app = manager_application.Application(state)
                        try:
                            assert all(app.job(item['id'])['status'] == 'succeeded' for item in (first, second, third, fourth))
                            assert any(draft['sections'][0]['values']['name'] == 'Retained stale edit' for draft in app.store.list('drafts'))
                        finally:
                            app.close()
                        # Simulate only the installed AWS client capability; the real
                        # producer compiles and serializes the multi-sandbox preview.
                        workspace = root / 'workspace'
                        workspace.mkdir()
                        nonce = secrets.token_hex(4)
                        names = ['aws-ui-' + nonce + '-' + suffix for suffix in ('a', 'b', 'c')]
                        assert all(SANDBOX_NAME.fullmatch(name) for name in names)
                        for name in names:
                            config = {'name': name, 'engine': 'podman', 'network': 'allowlist', 'options': {},
                                      'model_providers': [], 'workspace': str(workspace), 'subagents': False,
                                      'memory': '4g', 'profile': {'name': 'base'}, 'aws_access': saved}
                            write_json(state / name / 'config.json', config)
                            (state / name / 'allowlist.txt').write_text('example.test:443\n')
                        page.get_by_role('button', name='All AWS profiles', exact=True).click()
                        apply_update = page.get_by_role('button', name='Apply saved update · 3 sandboxes…', exact=True)
                        expect(apply_update).to_be_visible()
                        assert page.locator('.aws-library .library-package').evaluate_all('cards => cards.every(card => { const outer = card.getBoundingClientRect(); return [...card.querySelectorAll("button")].every(button => { const box = button.getBoundingClientRect(); return box.width > 0 && box.height > 0 && box.left >= outer.left && box.right <= outer.right + 1; }); })'), 'Profile actions overflowed their cards'
                        apply_update.click()
                        page.get_by_role('button', name='Select all', exact=True).click()
                        expect(page.get_by_text('3 selected', exact=True)).to_be_visible()
                        page.get_by_role('checkbox', name=names[2], exact=True).uncheck()
                        areas.get_by_role('tab', name='Skills', exact=True).click()
                        expect(page.get_by_role('button', name='Add skills…', exact=True)).to_be_visible()
                        areas.get_by_role('tab', name='AWS access', exact=True).click()
                        page.get_by_text('Saved AWS profile drafts', exact=True).click()
                        page.get_by_role('button', name='Apply saved AWS update · Concurrent research', exact=True).click()
                        expect(page.get_by_role('checkbox', name=names[0], exact=True)).to_be_checked()
                        expect(page.get_by_role('checkbox', name=names[1], exact=True)).to_be_checked()
                        expect(page.get_by_role('checkbox', name=names[2], exact=True)).not_to_be_checked()
                        (state / names[0] / 'config.json').unlink()
                        page.get_by_role('button', name='Refresh assignments', exact=True).click()
                        removed = page.get_by_role('checkbox', name=re.compile('^' + re.escape(names[0]) + '.*no longer listed'))
                        expect(removed).to_be_checked()
                        removed.click()
                        expect(removed).to_have_count(0)
                        expect(page.get_by_text('1 selected', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Clear all', exact=True).click()
                        expect(page.get_by_text('0 selected', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Select all', exact=True).click()
                        expect(page.get_by_text('2 selected', exact=True)).to_be_visible()
                        def review_prepared(route):
                            app = manager_application.Application(state)
                            try:
                                with patch.object(sandbox, 'aws_installation', return_value=('ready', {})):
                                    value = app.library_review(route.request.post_data_json, route.request.headers['authorization'].removeprefix('Bearer '))
                                assert [target['name'] for target in value['targets']] == names[1:]
                                assert all(set(target) == {'name', 'notes'} for target in value['targets'])
                                route.fulfill(status=200, content_type='application/json', body=json.dumps(value))
                            finally:
                                app.close()
                        deferred_reviews = []
                        def defer_review(route):
                            app = manager_application.Application(state)
                            try:
                                with patch.object(sandbox, 'aws_installation', return_value=('ready', {})):
                                    value = app.library_review(route.request.post_data_json, route.request.headers['authorization'].removeprefix('Bearer '))
                                deferred_reviews.append((route, value))
                            finally:
                                app.close()
                        page.route('**/api/library/review', defer_review)
                        page.get_by_role('button', name='Review AWS changes', exact=True).click()
                        deadline = time.monotonic() + 15
                        while not deferred_reviews:
                            assert time.monotonic() < deadline, 'AWS review did not reach its producer'
                            page.wait_for_timeout(10)
                        areas.get_by_role('tab', name='Skills', exact=True).click()
                        expect(page.get_by_role('button', name='Add skills…', exact=True)).to_be_visible()
                        route, value = deferred_reviews.pop()
                        with page.expect_response(lambda response: response.url.endswith('/api/library/review')) as delivered:
                            route.fulfill(status=200, content_type='application/json', body=json.dumps(value))
                        delivered.value.finished()
                        expect(page.get_by_role('button', name='Add skills…', exact=True)).to_be_visible()
                        expect(page.get_by_role('heading', name='Review AWS changes', exact=True)).to_have_count(0)
                        page.unroute('**/api/library/review')
                        areas.get_by_role('tab', name='AWS access', exact=True).click()
                        page.get_by_text('Saved AWS profile drafts', exact=True).click()
                        page.get_by_role('button', name='Apply saved AWS update · Concurrent research', exact=True).click()
                        page.route('**/api/library/review', review_prepared)
                        page.get_by_role('button', name='Review AWS changes', exact=True).click()
                        expect(page.get_by_role('heading', name='Selected sandboxes', exact=True)).to_be_visible()
                        for name in names[1:]:
                            expect(page.get_by_role('heading', name=name, exact=True)).to_be_visible()
                        expect(page.get_by_role('heading', name=names[0], exact=True)).to_have_count(0)
                        page.set_viewport_size({'width': 390, 'height': 844})
                        expect(page.get_by_role('button', name='Apply to selected sandboxes', exact=True)).to_be_visible()
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                        role = page.get_by_text('arn:aws:iam::123456789012:role/Research', exact=True)
                        role.scroll_into_view_if_needed()
                        assert role.evaluate('(element) => { const box = element.getBoundingClientRect(); const top = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2); return box.width > 0 && box.height > 0 && (top === element || element.contains(top)); }'), 'Grant was covered by the fixed action footer'
                        page.screenshot(path=str(output / 'aws-target-review-narrow.png'), full_page=True)
                        page.screenshot(path=str(output / 'aws-target-review-viewport.png'))
                        assert not errors, errors
                        result = {'status': 'passed', 'jobs': 4, 'model_calls': 0, 'aws_calls': 0,
                                  'flows': ['native detached create/edit/duplicate', 'native shared permission rows', 'draft across Library areas and reload',
                                            'lost admission reply and exact retry preserve newer edits', 'late reply cannot steal Library navigation', 'late review cannot replace a newer Library area', 'stale Edit-open baseline refuses overwrite', 'narrow review with full IAM role and permission', 'saved job and draft receipts preserved', 'multi-sandbox selection and recovered unavailable targets', 'native prepared-target preview with simulated client capability']}
                    except BaseException:
                        (output / 'failure-dom.txt').write_text(page.locator('body').inner_text())
                        page.screenshot(path=str(output / 'failure.png'), full_page=True)
                        raise
                    finally:
                        browser.close()
            finally:
                manager.stop(state)
    (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

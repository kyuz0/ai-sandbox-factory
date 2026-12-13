"""Packaged Skills Library with native detached jobs and a synthetic local Git source."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from manager_geometry import assert_confirmation_spacing, assert_action_groups, assert_page_width, settle_disclosures, stub_application_update
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import manager, manager_application, skill_library


def inspect_collection(page, label, output, stem):
    table = page.get_by_role('table', name=label, exact=True)
    rows = table.locator('tbody tr')
    measurements = {}
    for width, height in ((1440, 900), (820, 900), (390, 844)):
        page.set_viewport_size({'width': width, 'height': height})
        settle_disclosures(page)
        table.locator('thead').evaluate("element => element.scrollIntoView({block:'start', behavior:'instant'})")
        assert_page_width(page)
        assert_action_groups(page)
        # The active source draft contains a full local path and can wrap across several lines.
        row = rows.filter(has_text='fixture-25').first if label == 'Skill drafts' else rows.first
        box = row.bounding_box()
        assert box and box['width'] > 0 and box['height'] > 0
        for control in row.get_by_role('button').all():
            rect = control.bounding_box()
            assert rect and rect['height'] > 0 and rect['width'] > 0
            assert box['x'] - 1 <= rect['x'] and rect['x'] + rect['width'] <= box['x'] + box['width'] + 1
            assert box['y'] - 1 <= rect['y'] and rect['y'] + rect['height'] <= box['y'] + box['height'] + 1
        if label == 'Reviewed skills' and width == 390:
            change = row.locator('.skill-version-change').inner_text()
            assert 'Current · Not installed' in change and re.search(r'Proposed · Git [0-9a-f]{8}(?![0-9a-f])', change), change
            assert box['height'] <= 90, box
        if width == 1440 and rows.count() >= 8:
            assert 48 <= box['height'] <= 56, (label, box)
            eighth = rows.nth(7).bounding_box()
            footer = page.locator('.draft-footer:visible')
            limit = footer.bounding_box()['y'] if footer.count() else height
            assert eighth and eighth['y'] + eighth['height'] < limit, (label, eighth, limit)
        measurements[str(width)] = round(box['height'], 1)
        page.screenshot(path=str(output / f'{stem}-{width}.png'))
        footer = page.locator('.draft-footer:visible')
        if footer.count():
            page.evaluate("() => window.scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'})")
            pager = page.get_by_role('navigation', name=f'{label} pages')
            last = pager.get_by_role('button').last.bounding_box()
            footer_box = footer.bounding_box()
            assert last and footer_box and last['y'] + last['height'] < footer_box['y'], (label, width, last, footer_box)
    page.set_viewport_size({'width': 1440, 'height': 900})
    return measurements


def inspect_detail(page, trigger, *metadata):
    trigger.focus()
    page.keyboard.press('Enter')
    details = page.get_by_role('dialog')
    expect(details).to_be_visible()
    for value in metadata:
        expect(details).to_contain_text(value)
    page.keyboard.press('Escape')
    expect(details).to_have_count(0)
    expect(trigger).to_be_focused()


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-browser-skills-') as temporary:
        root = Path(temporary)
        state, source = root / 'state', root / 'source'
        source.mkdir()
        names = ['first', 'second', *(f'zz-example-{index:02}' for index in range(26))]
        first_description = 'Synthetic first skill. ' + 'Instructions for preserving exact selected entries. ' * 8
        for name in names:
            folder = source / name
            folder.mkdir()
            description = first_description.strip() if name == 'first' else f'Synthetic {name} skill.'
            (folder / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: {description}\n---\nKeep these instructions.\n')
        invalid = source / 'invalid'
        invalid.mkdir()
        (invalid / 'SKILL.md').write_text('Missing frontmatter\n')
        marker = root / 'must-not-execute'
        (source / 'setup.py').write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\n')
        def git(*args):
            value = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
                '-c', 'user.name=Factory Fixture', '-c', 'user.email=fixture@example.test', '-C', str(source), *args], capture_output=True, text=True)
            assert value.returncode == 0, value.stderr
            return value.stdout.strip()
        git('init', '-q', '-b', 'main'); git('add', '.'); git('commit', '-qm', 'First synthetic skills')
        first_commit = git('rev-parse', 'HEAD')
        with patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(root / 'registry'), 'XDG_CONFIG_HOME': str(root / 'config')}):
            app = manager_application.Application(state)
            try:
                for index in range(26):
                    app.library_draft({'id': secrets.token_hex(16), 'revision': 0,
                        'values': {'kind': 'skill', 'action': 'discover', 'source': f'fixture-{index:02}'}})
            finally:
                app.close()
            url = manager.start(state)
            errors, console_errors, jobs = [], [], []
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        page = browser.new_page(viewport={'width': 1536, 'height': 1024}, reduced_motion='reduce')
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        page.on('console', lambda message: console_errors.append(message.text) if message.type == 'error' else None)
                        stub_application_update(page)
                        page.goto(url)
                        expect(page).to_have_title('AI Sandbox Factory')
                        nav = page.get_by_role('navigation', name='Main navigation')
                        areas = page.get_by_role('tablist', name='Library areas')
                        def skills():
                            nav.get_by_role('button', name='Library', exact=True).click()
                            areas.get_by_role('tab', name='Skills', exact=True).click()
                            expect(page.get_by_role('button', name='Add skills…', exact=True)).to_be_visible()
                        def accepted(label):
                            with page.expect_response(lambda response: response.url.endswith('/api/library/apply')) as response:
                                page.get_by_role('button', name=label, exact=True).click()
                            assert response.value.status == 200, response.value.text()
                            job = response.value.json(); jobs.append(job['id'])
                            card = page.locator(f'[data-job-id="{job["id"]}"]')
                            expect(card).to_contain_text('Completed', timeout=30000)
                            card.get_by_role('button', name='View details').click()
                            return page.locator(f'[data-job-details="{job["id"]}"]')
                        skills()
                        page.get_by_role('button', name='Add skills…', exact=True).click()
                        page.get_by_label('Git URL or local folder', exact=True).fill(str(source))
                        page.get_by_label('Git ref (optional)', exact=True).fill('main')
                        areas.get_by_role('tab', name='Profiles', exact=True).click()
                        expect(page.get_by_role('button', name='Install profile…', exact=True)).to_be_visible()
                        areas.get_by_role('tab', name='Skills', exact=True).click()
                        page.get_by_text('Saved skill drafts', exact=True).click()
                        drafts = page.get_by_role('table', name='Skill drafts', exact=True)
                        expect(drafts.locator('tbody tr')).to_have_count(25)
                        sizes = {'drafts': inspect_collection(page, 'Skill drafts', output, 'drafts')}
                        pages = page.get_by_role('navigation', name='Skill drafts pages')
                        pages.get_by_role('button', name='Next page').click()
                        expect(drafts.locator('tbody tr')).to_have_count(2)
                        page.get_by_label('Search Skill drafts', exact=True).fill(str(source))
                        expect(drafts.locator('tbody tr')).to_have_count(1)
                        inspect_detail(page, drafts.get_by_role('button', name=re.compile('view details$')), str(source), 'Draft reference', 'Revision')
                        drafts.get_by_role('button', name=f'Find and validate skills · {source}', exact=True).click()
                        expect(page.get_by_label('Git URL or local folder', exact=True)).to_have_value(str(source))
                        expect(page.get_by_label('Git ref (optional)', exact=True)).to_have_value('main')
                        card = accepted('Find and validate skills')
                        expect(card).to_contain_text(f'{len(names)} valid skills and 1 invalid')
                        card.get_by_role('button', name='View found skills', exact=True).click()
                        expect(page.get_by_role('heading', name='Choose skills to install', exact=True)).to_be_visible()
                        expect(page.get_by_role('checkbox', name='invalid', exact=True)).to_be_disabled()
                        candidates = page.get_by_role('table', name='Found skills', exact=True)
                        expect(candidates.locator('tbody tr')).to_have_count(25)
                        expect(page.get_by_text('1–25 of 29 skills', exact=True)).to_be_visible()
                        expect(page.get_by_role('dialog')).to_have_count(0)
                        sizes['candidates'] = inspect_collection(page, 'Found skills', output, 'candidates')
                        first = candidates.get_by_role('row').filter(has=page.get_by_role('checkbox', name='first', exact=True))
                        invalid_row = candidates.get_by_role('row').filter(has=page.get_by_role('checkbox', name='invalid', exact=True))
                        inspect_detail(page, first.get_by_role('button'), first_description.strip(), str(source), first_commit)
                        inspect_detail(page, invalid_row.get_by_role('button'), 'frontmatter', str(source))
                        page.get_by_role('button', name='Select this page', exact=True).click()
                        expect(page.get_by_text('24 selected', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Next page', exact=True).click()
                        expect(candidates.locator('tbody tr')).to_have_count(4)
                        page.get_by_role('button', name='Select this page', exact=True).click()
                        expect(page.get_by_text('28 selected', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Review skill changes', exact=True).click()
                        reviewed = page.get_by_role('table', name='Reviewed skills', exact=True)
                        expect(reviewed.locator('tbody tr')).to_have_count(25)
                        sizes['review'] = inspect_collection(page, 'Reviewed skills', output, 'review')
                        page.get_by_role('button', name='Next page', exact=True).click()
                        expect(reviewed.locator('tbody tr')).to_have_count(3)
                        expect(page.get_by_text('26–28 of 28 skills', exact=True)).to_be_visible()
                        page.get_by_label('Filter reviewed skills', exact=True).fill('first')
                        expect(reviewed.locator('tbody tr')).to_have_count(1)
                        inspect_detail(page, reviewed.get_by_role('button'), 'Not installed', first_commit, first_description.strip())
                        page.get_by_role('button', name='Back to editing', exact=True).click()
                        expect(page.get_by_text('26–29 of 29 skills', exact=True)).to_be_visible()
                        expect(page.get_by_text('28 selected', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Clear this page', exact=True).click()
                        expect(page.get_by_text('24 selected', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Previous page', exact=True).click()
                        expect(page.get_by_role('checkbox', name='first', exact=True)).to_be_checked()
                        page.get_by_role('button', name='Clear this page', exact=True).click()
                        page.get_by_role('checkbox', name='first', exact=True).check()
                        page.get_by_label('Filter found skills', exact=True).fill('second')
                        page.get_by_role('button', name='Select this page', exact=True).click()
                        expect(page.get_by_text('2 selected', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Clear this page', exact=True).click()
                        expect(page.get_by_text('1 selected', exact=True)).to_be_visible()
                        page.get_by_label('Filter found skills', exact=True).fill('')
                        expect(page.get_by_role('checkbox', name='first', exact=True)).to_be_checked()
                        expect(page.get_by_role('checkbox', name='second', exact=True)).not_to_be_checked()
                        page.get_by_role('checkbox', name='second', exact=True).check()
                        areas.get_by_role('tab', name='Provider plugins', exact=True).click()
                        areas.get_by_role('tab', name='Skills', exact=True).click()
                        expect(page.get_by_role('button', name='Add skills…', exact=True)).to_be_visible()
                        page.get_by_text('Saved skill drafts', exact=True).click()
                        page.get_by_label('Search Skill drafts', exact=True).fill('Install selected skills')
                        drafts.get_by_role('button', name=f'Install selected skills · {source}', exact=True).click()
                        expect(page.get_by_role('checkbox', name='first', exact=True)).to_be_checked()
                        expect(page.get_by_role('checkbox', name='second', exact=True)).to_be_checked()
                        page.get_by_role('button', name='Review skill changes', exact=True).click()
                        expect(page.get_by_role('heading', name='Selected action', exact=True)).to_be_visible()
                        page.screenshot(path=str(output / 'skills-review-desktop.png'), full_page=True)
                        page.set_viewport_size({'width': 390, 'height': 844})
                        rectangle = page.get_by_role('button', name='Install selected skills', exact=True).bounding_box()
                        assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        page.screenshot(path=str(output / 'skills-review-narrow.png'), full_page=True)
                        page.set_viewport_size({'width': 1536, 'height': 1024})
                        (source / 'first' / 'SKILL.md').write_text('---\nname: first\ndescription: New unreviewed version.\n---\n')
                        git('add', '.'); git('commit', '-qm', 'Second synthetic skills')
                        second_commit = git('rev-parse', 'HEAD')
                        held_apply = []
                        page.route('**/api/library/apply', lambda route: held_apply.append((route, route.fetch())))
                        page.get_by_role('button', name='Install selected skills', exact=True).click()
                        deadline = time.monotonic() + 10
                        while not held_apply:
                            assert time.monotonic() < deadline
                            page.wait_for_timeout(10)
                        route, original_reply = held_apply.pop()
                        exact_body = route.request.post_data_json
                        original_job = original_reply.json()
                        jobs.append(original_job['id'])
                        areas.get_by_role('tab', name='Profiles', exact=True).click()
                        expect(page.get_by_role('button', name='Install profile…', exact=True)).to_be_visible()
                        with page.expect_response(lambda reply: reply.url.endswith('/api/library/apply')) as lost:
                            route.fulfill(status=200, json={**original_job, 'invocation': 'f' * 32})
                        lost.value.finished()
                        expect(page.get_by_role('button', name='Install profile…', exact=True)).to_be_visible()
                        page.unroute('**/api/library/apply')
                        nav.get_by_role('button', name='Jobs', exact=True).click()
                        expect(page.locator(f'[data-job-id="{original_job["id"]}"]')).to_contain_text('Completed', timeout=30000)
                        page.reload()
                        pending = page.get_by_role('region', name='Unconfirmed Library submission', exact=True)
                        expect(pending).to_be_visible()
                        # Exact retry must not unmount a newer, actively edited form.
                        nav.get_by_role('button', name='Library', exact=True).click()
                        page.get_by_role('button', name='Install profile…', exact=True).click()
                        page.get_by_label('Library name', exact=True).fill('keep-new-draft')
                        page.get_by_label('Git URL or local folder', exact=True).fill(str(source))
                        page.get_by_role('button', name='Review package action', exact=True).click()
                        sent = []
                        def record_apply(request):
                            if request.url.endswith('/api/library/apply'):
                                sent.append(request)
                        page.on('request', record_apply)
                        page.get_by_role('button', name='Install package', exact=True).click()
                        expect(page.get_by_text(re.compile('A previous Library submission is not confirmed'))).to_be_visible()
                        expect(page.get_by_role('button', name='Back to editing', exact=True)).to_be_enabled()
                        assert not sent, 'Sent a second operation while the first admission was uncertain'
                        page.remove_listener('request', record_apply)
                        page.get_by_role('button', name='Back to editing', exact=True).click()
                        with page.expect_response(lambda reply: reply.url.endswith('/api/library/apply')) as retried:
                            pending.get_by_role('button', name='Retry exact submission', exact=True).click()
                        assert retried.value.request.post_data_json == exact_body
                        assert retried.value.json()['id'] == original_job['id']
                        expect(page.get_by_label('Library name', exact=True)).to_have_value('keep-new-draft')
                        expect(pending).to_have_count(0)
                        nav.get_by_role('button', name='Jobs', exact=True).click()
                        installed = skill_library.entries()
                        assert len(installed) == 2 and all(row['commit'] == first_commit for row in installed.values())
                        saved = skill_library.snapshot(list(installed), root / 'saved-sandbox')
                        assert not marker.exists(), 'Skill code executed during import'
                        first_id = next(key for key, row in installed.items() if row['name'] == 'first')
                        second_id = next(key for key, row in installed.items() if row['name'] == 'second')
                        skills()
                        page.locator(f'[data-skill-id="{first_id}"]').get_by_role('button', name='Find updates…', exact=True).click()
                        expect(page.get_by_label('Git ref (optional)', exact=True)).to_have_value('main')
                        card = accepted('Find and validate skills')
                        card.get_by_role('button', name='View found skills', exact=True).click()
                        page.get_by_role('checkbox', name='first', exact=True).check()
                        page.get_by_role('button', name='Review skill changes', exact=True).click()
                        expect(reviewed.get_by_text('Current · Git commit ' + first_commit[:12], exact=True)).to_be_visible()
                        expect(reviewed.get_by_text('Proposed · Git commit ' + second_commit[:12], exact=True)).to_be_visible()
                        inspect_detail(page, reviewed.get_by_role('button'), first_commit, second_commit)
                        page.route('**/api/library/apply', lambda route: held_apply.append((route, route.fetch())))
                        page.get_by_role('button', name='Install selected skills', exact=True).click()
                        deadline = time.monotonic() + 10
                        while not held_apply:
                            assert time.monotonic() < deadline
                            page.wait_for_timeout(10)
                        route, updated_reply = held_apply.pop()
                        updated_job = updated_reply.json()
                        jobs.append(updated_job['id'])
                        with page.expect_response(lambda reply: reply.url.endswith('/api/library/apply')) as uncertain:
                            route.fulfill(status=200, json={**updated_job, 'invocation': 'f' * 32})
                        uncertain.value.finished()
                        pending = page.get_by_role('region', name='Unconfirmed Library submission', exact=True)
                        expect(pending).to_be_visible()
                        expect(page.get_by_role('button', name='Back to editing', exact=True)).to_be_disabled()
                        page.unroute('**/api/library/apply')
                        with page.expect_response(lambda reply: reply.url.endswith('/api/library/apply')) as resumed:
                            pending.get_by_role('button', name='Retry exact submission', exact=True).click()
                        assert resumed.value.json()['id'] == updated_job['id']
                        expect(pending).to_have_count(0)
                        expect(page.get_by_role('button', name='Back to editing', exact=True)).to_be_enabled()
                        assert page.evaluate('() => { const event = new Event("beforeunload", {cancelable: true}); window.dispatchEvent(event); return !event.defaultPrevented; }')
                        page.get_by_role('button', name='Back to editing', exact=True).click()
                        expect(page.get_by_role('checkbox', name='first', exact=True)).to_be_checked()
                        nav.get_by_role('button', name='Jobs', exact=True).click()
                        expect(page.locator(f'[data-job-id="{updated_job["id"]}"]')).to_contain_text('Completed', timeout=30000)
                        assert skill_library.entries()[first_id]['commit'] == second_commit
                        assert skill_library.entries()[second_id] == installed[second_id]
                        skills()
                        page.locator(f'[data-skill-id="{first_id}"]').get_by_role('button', name='Remove…', exact=True).click()
                        page.get_by_role('button', name='Review skill changes', exact=True).click()
                        expect(page.get_by_role('button', name='Remove Library skill', exact=True)).to_be_disabled()
                        assert_confirmation_spacing(page, page.get_by_label('Type first to remove this exact Library entry', exact=True))
                        page.get_by_label('Type first to remove this exact Library entry', exact=True).fill('first')
                        page.route('**/api/library/apply', lambda route: held_apply.append((route, route.fetch())))
                        page.get_by_role('button', name='Remove Library skill', exact=True).click()
                        deadline = time.monotonic() + 10
                        while not held_apply:
                            assert time.monotonic() < deadline
                            page.wait_for_timeout(10)
                        route, confirmed = held_apply.pop()
                        removed_job = confirmed.json()
                        jobs.append(removed_job['id'])
                        areas.get_by_role('tab', name='Profiles', exact=True).click()
                        expect(page.get_by_role('button', name='Install profile…', exact=True)).to_be_visible()
                        with page.expect_response(lambda reply: reply.url.endswith('/api/library/apply')) as settled:
                            route.fulfill(response=confirmed)
                        settled.value.finished()
                        expect(page.get_by_role('button', name='Install profile…', exact=True)).to_be_visible()
                        expect(page.get_by_role('region', name='Unconfirmed Library submission', exact=True)).to_have_count(0)
                        page.unroute('**/api/library/apply')
                        nav.get_by_role('button', name='Jobs', exact=True).click()
                        expect(page.locator(f'[data-job-id="{removed_job["id"]}"]')).to_contain_text('Completed', timeout=30000)
                        assert first_id not in skill_library.entries() and second_id in skill_library.entries()
                        assert all(Path(row['path']).is_dir() for row in saved)
                        skills()
                        page.get_by_text('Found sources', exact=True).click()
                        found = page.get_by_role('table', name='Found sources', exact=True)
                        expect(found.locator('tbody tr')).to_have_count(2)
                        sizes['sources'] = inspect_collection(page, 'Found sources', output, 'sources')
                        inspect_detail(page, found.get_by_role('button', name=re.compile('view details$')).first, str(source), 'main')
                        held = []
                        page.route('**/api/library/skills/discoveries/*', lambda route: held.append((route, route.fetch())))
                        page.get_by_role('button', name='View found skills', exact=True).first.click()
                        deadline = time.monotonic() + 10
                        while not held:
                            assert time.monotonic() < deadline
                            page.wait_for_timeout(10)
                        areas.get_by_role('tab', name='Profiles', exact=True).click()
                        expect(page.get_by_role('button', name='Install profile…', exact=True)).to_be_visible()
                        route, response = held.pop()
                        with page.expect_response(lambda reply: '/skills/discoveries/' in reply.url) as delivered:
                            route.fulfill(response=response)
                        delivered.value.finished()
                        page.evaluate('async () => { await new Promise(resolve => requestAnimationFrame(resolve)); await new Promise(resolve => requestAnimationFrame(resolve)); }')
                        expect(page.get_by_role('heading', name='Choose skills to install', exact=True)).to_have_count(0)
                        page.unroute('**/api/library/skills/discoveries/*')
                        assert not errors and not console_errors, (errors, console_errors)
                        app = manager_application.Application(state)
                        try:
                            assert all(app.job(key)['status'] == 'succeeded' for key in jobs)
                            assert len(app.skill_library()['discoveries']) == 2
                        finally:
                            app.close()
                        result = {'status': 'passed', 'jobs': len(jobs), 'model_calls': 0, 'ordinary_row_height': sizes,
                            'flows': ['native local Git discovery', 'invalid candidates disabled', 'source/selection drafts across Library areas',
                                'filtered select-all/clear preserves other selections', 'reviewed commit retained after branch update',
                                'native detached install/update/remove', 'unrelated entries and sandbox copies preserved',
                                'named removal confirmation', 'stale discovery ignored', 'narrow grouped review',
                                'mismatched reply retained across tabs and reload', 'exact retry preserves another active draft'], 'console_errors': errors}
                    except BaseException:
                        (output / 'failure-dom.txt').write_text(page.locator('body').inner_text())
                        page.screenshot(path=str(output / 'failure.png'), full_page=True)
                        raise
                    finally:
                        browser.close()
            finally:
                manager.stop(state)
    report.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

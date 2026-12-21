"""Built Library UI and real registry workers using local packages and Git only."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from manager_geometry import assert_confirmation_spacing, stub_application_update, assert_action_error_revealed, assert_action_groups, assert_page_width
from ai_sandbox_factory import manager, manager_application, prompt_library, registry, sandbox
from ai_sandbox_factory.sandbox_options import write_json


def check(output):
    from playwright.sync_api import expect, sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-browser-library-') as temporary, ExitStack() as cleanup:
        root = Path(temporary).resolve()
        cleanup.enter_context(patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(root / 'registry')}))
        state = root / 'state'
        provider = root / 'provider'
        provider.mkdir()
        write_json(provider / 'provider.json', {'name': 'fixture-provider', 'description': 'Synthetic provider package', 'entry': 'adapter.mjs'})
        adapter = provider / 'adapter.mjs'
        adapter.write_text('export async function run(){return {state:"ready",message:"first"}}\n')
        source = root / 'profile-repo'
        tools = source / 'tools'
        tools.mkdir(parents=True)
        write_json(tools / 'profile.json', {'name': 'fixture-profile', 'description': 'Synthetic Git profile'})
        (tools / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nUSER node\n')
        (tools / 'profile.md').write_text('First profile guidance.')
        sentinel = source / 'keep-user-file.txt'
        sentinel.write_text('Keep this source file.')
        def git(*args):
            return subprocess.run(['git', '-C', str(source), *args], check=True, capture_output=True, text=True).stdout.strip()
        git('init', '-q', '-b', 'main')
        def commit():
            git('add', '.')
            git('-c', 'user.name=Synthetic Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'Synthetic profile revision')
            return git('rev-parse', 'HEAD')
        first = commit()
        application = manager_application.Application(state)
        cleanup.callback(application.close)
        url = manager.start(state)
        cleanup.callback(manager.stop, state)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={'width': 1536, 'height': 1024})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.add_init_script('''
                window.__libraryStarted = 0; window.__libraryFinished = {};
                const originalFetch = window.fetch.bind(window);
                window.fetch = async (...args) => {
                    const id = String(args[0]).endsWith('/api/library') ? ++window.__libraryStarted : null;
                    const response = await originalFetch(...args);
                    if (id !== null) {
                        const originalText = response.text.bind(response);
                        response.text = async () => {
                            const text = await originalText();
                            setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(() => {
                                window.__libraryFinished[id] = true;
                            })), 0);
                            return text;
                        };
                    }
                    return response;
                };
            ''')
            try:
                stub_application_update(page)
                page.goto(url)
                expect(page).to_have_title('AI Sandbox Factory')
                def library(kind):
                    page.get_by_role('button', name='Library', exact=True).click()
                    page.get_by_role('tablist', name='Library areas').get_by_role('tab', name={'profile':'Profiles', 'provider':'Provider plugins', 'prompt':'System prompt add-ons'}[kind], exact=True).click()
                    expect(page.get_by_role('button', name='Refresh Library', exact=True)).to_be_enabled()
                def submit(label):
                    with page.expect_response(lambda response: response.url.endswith('/api/library/apply')) as response:
                        page.locator('.library-detail > footer').get_by_role('button', name=label, exact=True).click()
                    assert response.value.status == 200, response.value.text()
                    accepted = response.value.json()
                    card = page.locator(f'[data-job-id="{accepted["id"]}"]')
                    expect(card.locator('.job-status')).to_contain_text('Completed', timeout=60000)
                    page.wait_for_function('() => !Number.parseFloat(getComputedStyle(document.documentElement).scrollPaddingBottom)')
                    result = application.job(accepted['id'])
                    assert result['status'] == 'succeeded', result
                    return result
                library('provider')
                areas = page.get_by_role('tablist', name='Library areas')
                for label in ('Profiles', 'Provider plugins', 'Skills', 'AWS access', 'System prompt add-ons'):
                    expect(areas.get_by_role('tab', name=label, exact=True)).to_be_visible()
                page.get_by_role('button', name='Install provider…', exact=True).click()
                page.get_by_label('Library name', exact=True).fill('browser-provider')
                page.get_by_label('Git URL or local folder', exact=True).fill('unfinished folder')
                page.get_by_role('button', name='Review package action', exact=True).click()
                expect(page.get_by_role('alert')).to_contain_text('Git HTTPS/SSH')
                expect(page.get_by_label('Git URL or local folder', exact=True)).to_have_value('unfinished folder')
                page.locator('.library-page .breadcrumb').click()
                areas.get_by_role('tab', name='Profiles', exact=True).click()
                expect(page.get_by_role('heading', name='Profiles', exact=True)).to_be_visible()
                expect(page.get_by_text('Saved Library drafts', exact=True)).to_have_count(0)
                areas.get_by_role('tab', name='Provider plugins', exact=True).click()
                page.get_by_text('Saved Library drafts', exact=True).click()
                page.get_by_role('button', name='Install provider · browser-provider', exact=True).click()
                expect(page.get_by_label('Git URL or local folder', exact=True)).to_have_value('unfinished folder')
                page.get_by_role('button', name='Browse source folder…', exact=True).click()
                page.get_by_label('Folder path', exact=True).fill(str(provider))
                with page.expect_response(lambda response: response.url.endswith('/api/folders/list') and response.request.post_data_json.get('path') == str(provider)):
                    page.get_by_role('button', name='Go', exact=True).click()
                page.get_by_role('button', name='Use this folder', exact=True).click()
                expect(page.get_by_label('Git URL or local folder', exact=True)).to_have_value(str(provider))
                page.set_viewport_size({'width':390, 'height':844})
                field = page.get_by_label('Library name', exact=True)
                field.scroll_into_view_if_needed()
                rectangle = field.bounding_box()
                assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0 and rectangle['x'] >= 0 and rectangle['x'] + rectangle['width'] <= 390
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                footer = page.locator('.library-detail > footer')
                page.wait_for_function('''() => {
                    const form = document.querySelector('.library-detail');
                    const footer = form?.querySelector('footer');
                    return footer && parseFloat(getComputedStyle(form).paddingBottom) >= footer.getBoundingClientRect().height;
                }''')
                for label in ('Discard this draft…', 'Review package action'):
                    control = page.get_by_role('button', name=label, exact=True)
                    expect(control).to_be_in_viewport()
                    rectangle = control.bounding_box()
                    assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0 and rectangle['y'] >= 0 and rectangle['y'] + rectangle['height'] <= 844
                assert_action_groups(page)
                assert_page_width(page)
                last_field = page.get_by_label('Package subdirectory', exact=True)
                last_field.scroll_into_view_if_needed()
                rectangle, actions = last_field.bounding_box(), footer.bounding_box()
                assert rectangle and actions and rectangle['height'] > 0 and actions['height'] > 0 and rectangle['y'] + rectangle['height'] <= actions['y']
                page.screenshot(path=str(output / 'install-narrow.png'))
                page.set_viewport_size({'width':1536, 'height':1024})
                page.get_by_role('button', name='Review package action', exact=True).click()
                expect(page.get_by_text('Requested action', exact=True)).to_be_visible()
                expect(page.get_by_text('What is kept', exact=True)).to_be_visible()
                attempts = []
                accepted = []
                def lose_reply(route):
                    attempts.append(route.request.post_data_json)
                    if len(attempts) == 1:
                        response = route.fetch()
                        assert response.status == 200, response.text()
                        accepted.append(response.json())
                        route.abort()
                    else:
                        route.continue_()
                page.route('**/api/library/apply', lose_reply)
                page.get_by_role('button', name='Install package', exact=True).click()
                expect(page.get_by_role('alert')).to_contain_text('Failed to fetch')
                expect(page.locator('.library-detail > footer').get_by_role('button', name='Retry exact submission', exact=True)).to_be_visible()
                result = submit('Retry exact submission')
                assert attempts[0] == attempts[1]
                assert accepted[0]['id'] == result['id']
                page.unroute('**/api/library/apply', lose_reply)
                installed = registry.installed('provider')['browser-provider']
                applied = sandbox.snapshot_profile(installed, root / 'applied-provider')
                old_adapter = (Path(applied['path']) / 'adapter.mjs').read_text()
                adapter.write_text('export async function run(){return {state:"ready",message:"second"}}\n')
                library('provider')
                assert_action_groups(page)
                page.screenshot(path=str(output / 'packages-desktop.png'))
                page.get_by_role('button', name='Fetch update for browser-provider', exact=True).click()
                page.get_by_role('button', name='Review package action', exact=True).click()
                submit('Fetch update')
                assert registry.installed('provider')['browser-provider']['digest'] != installed['digest']
                assert (Path(applied['path']) / 'adapter.mjs').read_text() == old_adapter
                library('provider')
                page.get_by_role('button', name='Unregister browser-provider', exact=True).click()
                expect(page.get_by_role('heading', name='Unregister browser-provider', exact=True)).to_be_visible()
                expect(page.get_by_role('heading', name='Package source', exact=True)).to_have_count(0)
                page.get_by_role('button', name='Review package action', exact=True).click()
                expect(page.get_by_role('button', name='Unregister package', exact=True)).to_be_disabled()
                assert_confirmation_spacing(page, page.get_by_label('Type browser-provider to unregister this package', exact=True))
                page.get_by_label('Type browser-provider to unregister this package', exact=True).fill('browser-provider')
                submit('Unregister package')
                assert 'browser-provider' not in registry.installed('provider')
                assert (Path(applied['path']) / 'adapter.mjs').read_text() == old_adapter
                library('profile')
                page.get_by_role('button', name='Install profile…', exact=True).click()
                for label, value in (('Library name', 'browser-profile'), ('Git URL or local folder', str(source)), ('Git ref (optional)', 'main'), ('Package subdirectory', 'tools')):
                    page.get_by_label(label, exact=True).fill(value)
                page.get_by_role('button', name='Review package action', exact=True).click()
                submit('Install package')
                installed_profile = registry.installed('profile')['browser-profile']
                assert installed_profile['commit'] == first
                assert installed_profile['subdir'] == 'tools'
                profile_snapshot = sandbox.snapshot_profile(installed_profile, root / 'applied-profile')
                (tools / 'profile.md').write_text('Second profile guidance.')
                second = commit()
                library('profile')
                schedule = page.get_by_label('Check every (hours)', exact=True)
                updates = areas.get_by_role('tab', name='Updates', exact=True)
                updates.focus()
                updates.press('Enter')
                expect(schedule).to_have_value('8', timeout=15000)
                schedule.fill('6')
                schedule.press('Enter')
                expect(page.locator('#library-frequency')).to_contain_text('Every 6 hours', timeout=15000)
                check_now = page.get_by_role('button', name='Check now', exact=True)
                check_now.click(timeout=20000)
                expect(check_now).to_be_enabled(timeout=20000)
                table = page.get_by_role('table', name='Library updates')
                expect(table).to_contain_text('Source update available', timeout=20000)
                for width in (1440, 820, 390):
                    page.set_viewport_size({'width': width, 'height': 620})
                    assert_page_width(page)
                    buttons = [check_now, page.get_by_role('button', name='Save interval', exact=True),
                               page.get_by_role('button', name='Fetch…', exact=True)]
                    for button in buttons:
                        expect(button).to_be_visible()
                        button.scroll_into_view_if_needed()
                        rect = button.bounding_box()
                        assert rect and rect['width'] > 0 and rect['height'] > 0 and rect['x'] >= 0
                        assert rect['x'] + rect['width'] <= width, rect
                    page.screenshot(path=str(output / f'library-updates-{width}.png'))
                page.set_viewport_size({'width': 1536, 'height': 1024})
                table.get_by_role('button', name='Fetch…', exact=True).click()
                page.get_by_role('button', name='Review package action', exact=True).click()
                submit('Fetch update')
                assert registry.installed('profile')['browser-profile']['commit'] == second
                assert (Path(profile_snapshot['path']) / 'profile.md').read_text() == 'First profile guidance.'
                library('profile')
                page.get_by_role('button', name='Unregister browser-profile', exact=True).click()
                page.get_by_role('button', name='Review package action', exact=True).click()
                assert_confirmation_spacing(page, page.get_by_label('Type browser-profile to unregister this package', exact=True))
                page.get_by_label('Type browser-profile to unregister this package', exact=True).fill('browser-profile')
                submit('Unregister package')
                assert registry.installed('profile') == {}
                assert sentinel.read_text() == 'Keep this source file.'
                assert len(application.store.list('drafts')) == 6
                library('prompt')
                page.get_by_role('button', name='New add-on…', exact=True).click()
                instructions = ('Use primary sources.\n\nTreat <script> and {{braces}} as literal text.\n'
                    + '\n'.join(f'For chapter {n}, record the author, publication date and cited source.' for n in range(1, 25)))
                field = page.get_by_label('Instructions', exact=True)
                field.fill(instructions)
                review_addon = page.get_by_role('button', name='Review add-on changes', exact=True)
                for width in (1440, 820, 390):
                    page.set_viewport_size({'width': width, 'height': 600})
                    for _ in range(2):
                        page.evaluate('window.scrollTo(0, document.documentElement.scrollHeight)')
                        assert page.evaluate('scrollY > 0'), 'The Library validation fixture must start below the top of the form'
                        with page.expect_response(lambda r: r.url.endswith('/api/library/review')) as rejected:
                            review_addon.focus()
                            review_addon.press('Enter')
                        assert rejected.value.status == 409 and 'Enter a name' in rejected.value.json()['error']
                        problem = page.locator('.library-page .action-error')
                        expect(problem).to_contain_text('Enter a name')
                        assert_action_error_revealed(page, problem)
                        expect(field).to_have_value(instructions)
                    assert_page_width(page)
                    page.screenshot(path=str(output / f'library-validation-{width}.png'))
                request = rejected.value.request.post_data_json
                saved = application.store.get('drafts', request['draft'])
                assert saved['revision'] == request['revision'] and saved['sections'][0]['values']['text'] == instructions
                # Another tab saves the draft before this tab confirms Discard.
                latest = application.library_draft({'id': saved['id'], 'revision': saved['revision'], 'values': saved['sections'][0]['values']})
                page.get_by_role('button', name='Discard this draft…', exact=True).click()
                dialog = page.get_by_role('dialog', name='Discard this library draft?', exact=True)
                with page.expect_response(lambda r: r.url.endswith('/discard')) as refused:
                    dialog.get_by_role('button', name='Discard this draft', exact=True).click()
                assert refused.value.status == 409, refused.value.text()
                expect(dialog.get_by_role('alert')).to_contain_text('newer saved edits')
                expect(page.locator('.library-page > .action-error')).to_have_count(0)
                dialog.get_by_role('button', name='Keep editing', exact=True).click()
                expect(field).to_have_value(instructions)
                page.locator('.library-page .breadcrumb').click()
                page.get_by_text('Saved Library drafts', exact=True).click()
                saved_drafts = page.locator('details').filter(has=page.get_by_text('Saved Library drafts', exact=True))
                expect(saved_drafts.get_by_role('button')).to_have_count(1)
                with page.expect_response(lambda response: '/api/drafts/' in response.url) as resumed:
                    saved_drafts.get_by_role('button', name='Save add-on · Untitled add-on', exact=True).click()
                resumed_draft = resumed.value.json()
                assert resumed_draft['id'] == resumed.value.url.rsplit('/', 1)[-1]
                assert (resumed_draft['id'], resumed_draft['revision']) == (latest['id'], latest['revision'])
                assert resumed_draft['sections'][0]['values']['text'] == instructions
                expect(page.get_by_label('Instructions', exact=True)).to_have_value(instructions)
                page.get_by_label('Add-on name', exact=True).fill('Browser notes <literal>')
                page.set_viewport_size({'width':390, 'height':844})
                field = page.get_by_label('Instructions', exact=True)
                field.scroll_into_view_if_needed()
                rectangle = field.bounding_box()
                assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0 and rectangle['x'] >= 0 and rectangle['x'] + rectangle['width'] <= 390
                actions = page.locator('.library-detail > footer').bounding_box()
                assert actions and actions['height'] > 0 and rectangle['y'] + rectangle['height'] <= actions['y'], (rectangle, actions)
                expect(page.get_by_role('button', name='Review add-on changes', exact=True)).to_be_in_viewport()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(output / 'prompt-narrow.png'))
                page.set_viewport_size({'width':1536, 'height':1024})
                page.get_by_role('button', name='Review add-on changes', exact=True).click()
                expect(page.locator('pre')).to_have_text(instructions)
                submit('Save add-on')
                saved_prompt = next(iter(prompt_library.entries().values()))
                copied_prompt = root / 'applied-prompt-copy'
                prompt_library.assign(copied_prompt, saved_prompt)
                library('prompt')
                page.get_by_role('button', name='Edit add-on Browser notes <literal>', exact=True).click()
                page.get_by_label('Add-on name', exact=True).fill('Edited browser notes')
                page.get_by_label('Instructions', exact=True).fill('New instructions.\nKeep this second line.')
                page.get_by_role('button', name='Review add-on changes', exact=True).click()
                expect(page.locator('pre').first).to_have_text(instructions)
                expect(page.locator('pre').nth(1)).to_have_text('New instructions.\nKeep this second line.')
                submit('Save add-on')
                library('prompt')
                page.get_by_role('button', name='Remove add-on Edited browser notes', exact=True).click()
                expect(page.get_by_role('heading', name='Add-on instructions', exact=True)).to_be_visible()
                expect(page.get_by_text('Review the saved instructions before confirming removal.', exact=False)).to_be_visible()
                expect(page.locator('pre')).to_have_text('New instructions.\nKeep this second line.')
                expect(page.get_by_role('heading', name='Package source', exact=True)).to_have_count(0)
                page.get_by_role('button', name='Review add-on changes', exact=True).click()
                expect(page.get_by_role('button', name='Remove add-on', exact=True)).to_be_disabled()
                assert_confirmation_spacing(page, page.get_by_label('Type Edited browser notes to remove this add-on', exact=True))
                page.get_by_label('Type Edited browser notes to remove this add-on', exact=True).fill('Edited browser notes')
                submit('Remove add-on')
                assert prompt_library.entries() == {}
                assert prompt_library.selection(copied_prompt) == saved_prompt
                assert len(application.store.list('drafts')) == 9
                # A known admission refusal restores editing, without suggesting an unknown job.
                library('provider')
                page.get_by_role('button', name='Install provider…', exact=True).click()
                page.get_by_label('Library name', exact=True).fill('competing-provider')
                page.get_by_label('Git URL or local folder', exact=True).fill(str(provider))
                page.get_by_role('button', name='Review package action', exact=True).click()
                expect(page.get_by_role('button', name='Install package', exact=True)).to_be_enabled()
                registry.add('provider', 'competing-provider', str(provider))
                with page.expect_response(lambda response: response.url.endswith('/api/library/apply')) as refusal:
                    page.get_by_role('button', name='Install package', exact=True).click()
                assert refusal.value.status == 409, refusal.value.text()
                expect(page.get_by_role('alert')).to_contain_text('already installed')
                expect(page.get_by_role('alert')).not_to_contain_text('Check Jobs')
                expect(page.get_by_role('button', name='Back to editing', exact=True)).to_be_enabled()
                expect(page.get_by_role('button', name='Retry exact submission', exact=True)).to_have_count(0)
                assert len(application.store.list('jobs')) == 9
                page.get_by_role('button', name='Back to editing', exact=True).click()
                expect(page.get_by_label('Library name', exact=True)).to_have_value('competing-provider')
                registry.remove('provider', 'competing-provider')
                # Completion of a covered read cannot alter a newer Library view.
                for failure in (False, True):
                    page.get_by_role('button', name='Jobs', exact=True).click()
                    held = []
                    def delay(route):
                        if not held:
                            held.append(route)
                        else:
                            route.continue_()
                    page.route('**/api/library', delay)
                    page.get_by_role('button', name='Library', exact=True).click()
                    expect(page.get_by_text('Reading Library…', exact=True)).to_be_visible()
                    old_id = page.evaluate('window.__libraryStarted')
                    page.get_by_role('button', name='Jobs', exact=True).click()
                    library('provider')
                    if failure:
                        held[0].fulfill(status=409, json={'error':'Obsolete covered Library failure'})
                    else:
                        held[0].fulfill(json={'packages':[], 'drafts':[]})
                    page.wait_for_function('id => window.__libraryFinished[id] === true', arg=old_id)
                    expect(page.get_by_role('alert')).to_have_count(0)
                    expect(page.get_by_text('Saved Library drafts', exact=True)).to_be_visible()
                    page.unroute('**/api/library', delay)
                assert not errors, errors
                result = {'status':'passed', 'flows':['real provider install/update/unregister', 'local Git profile saved branch and subdirectory',
                    'lost Apply reply reuses one exact job', 'incomplete draft survives failed preview and navigation', 'directory picker selects source',
                    'profile/provider snapshots and host source files preserved', 'removal needs exact package confirmation',
                    '390px form and fixed footer geometry', 'known admission refusal preserves editable draft',
                    'multiline prompt draft recovery, complete before/after and confirmed removal preserve assigned copy',
                    'obsolete success/failure after view replacement ignored'], 'console_errors':errors,
                    'external_git_sources':[], 'external_inference_calls':0, 'jobs':len(application.store.list('jobs'))}
            except Exception:
                (output / 'failure.txt').write_text(page.locator('body').inner_text()[:20000])
                page.screenshot(path=str(output / 'failure.png'), full_page=True)
                raise
            finally:
                browser.close()
    report.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output.resolve())

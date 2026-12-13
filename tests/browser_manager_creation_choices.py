"""Exercise the built New and Copy choice controls through native creation jobs."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright

from ai_sandbox_factory import manager, operations, settings_catalog, skill_library
from ai_sandbox_factory.manager_store import Store
from manager_geometry import assert_action_groups, assert_page_width, stub_application_update


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    suffix = uuid4().hex[:9]
    names = ['choices-new-' + suffix, 'choices-copy-' + suffix]
    secret = 'synthetic-creation-choice-key'
    with tempfile.TemporaryDirectory(prefix='factory-creation-choices-') as temporary, ExitStack() as stack:
        root = Path(temporary)
        stack.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root/'config'), SANDBOX_REGISTRY_DIR=str(root/'library')))
        state = root/'state'
        work = [root/'First workspace with retained project files', root/'A different workspace with retained files']
        for path in work:
            path.mkdir()
            (path/'user.txt').write_text('Keep existing work.')
        source = root/'local-skill'
        source.mkdir()
        (source/'SKILL.md').write_text('---\nname: choice-fixture\ndescription: Preserve the reviewed version of the shared documentation skill.\n---\nUse the project documentation.\n')
        rows = skill_library.discover(str(source),root/'discovered')
        skill_library.install(rows)
        operations.save_defaults({'engine':'podman','image_source':'prebuilt','local_model_ports':None,'model_providers':{},
                                 'memory':'4g','library_skills':[], 'subagents':False})
        store = Store(state)
        service = operations.Service(state)
        stack.callback(service.close)
        url = manager.start(state)
        def remove_owned():
            for name in reversed(names):
                if (state/name).is_dir():
                    subprocess.run([sys.executable,'-m','ai_sandbox_factory','--state-dir',str(state),'delete',name],
                                   cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            assert all((path/'user.txt').read_text() == 'Keep existing work.' for path in work)
        stack.callback(remove_owned)
        stack.callback(manager.stop,state)
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            try:
                page = browser.new_page(viewport={'width':1440,'height':900})
                page.set_default_timeout(20000)
                errors = []
                page.on('pageerror',lambda error:errors.append(str(error)))
                stub_application_update(page)
                page.goto(url)
                def button(name):
                    return page.get_by_role('button',name=name,exact=True)
                def category(key):
                    if button('Continue to settings').is_visible():
                        button('Continue to settings').click()
                    target = page.locator(f'details[data-category-id="{key}"]')
                    expect(target).to_be_visible()
                    if target.get_attribute('open') is None:
                        target.locator(':scope > summary').click()
                    return target
                def form(name, project):
                    if button('Review sandbox').is_visible():
                        button('Back').click()
                    page.get_by_label('Sandbox name',exact=True).fill(name)
                    page.get_by_label('Workspace folder',exact=True).fill(str(project))
                    page.get_by_role('button', name='Continue to settings', exact=True).click()
                def submit(name):
                    with page.expect_response(lambda r:r.url.endswith('/api/creation/review')) as reviewed:
                        button('Review sandbox').click()
                    assert reviewed.value.ok, reviewed.value.text()
                    expect(page.get_by_role('heading',name='Review new sandbox')).to_be_visible()
                    assert secret not in page.locator('body').inner_text()
                    with page.expect_response(lambda r:r.url.endswith('/api/creation/apply')) as applied:
                        button('Create and start sandbox').click()
                    assert applied.value.ok, applied.value.text()
                    key = applied.value.json()['id']
                    row = page.locator(f'[data-job-id="{key}"]')
                    expect(row.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain|cancelled)$'),timeout=600000)
                    job = store.get('jobs',key)
                    assert job['status'] == 'succeeded', job.get('error')
                    return json.loads((state/name/'config.json').read_text())
                button('New sandbox').click()
                agent = page.get_by_label('Coding agent',exact=True)
                agent.select_option('codex')
                expect(category('primary-approvals').get_by_label(settings_catalog.CONTROL_LABELS['native_approval'],exact=True)).to_be_enabled()
                button('Discard draft…').click()
                page.get_by_role('dialog').get_by_role('button',name='Discard this draft',exact=True).click()
                expect(agent).to_have_value('pi')
                network = category('network-settings')
                expect(network.get_by_label('Enable Web Search',exact=True)).to_be_enabled()
                form(names[0], work[0])
                network.get_by_label('Enable Web Search',exact=True).check()
                network.get_by_role('button',name='Add provider…').click()
                network.get_by_role('button',name='Add Brave Search',exact=True).click()
                provider = network.locator('[data-control="search-provider:brave"]')
                key_field = provider.get_by_label('API key',exact=True)
                def draft_with_key_intent(response):
                    return response.url.endswith('/api/creation/draft') and any(
                        row['section'] == 'search-provider:brave' and row['values'].get('replace_key') is True
                        for row in response.request.post_data_json.get('sections', []))
                with page.expect_response(draft_with_key_intent) as saved_key:
                    key_field.fill(secret)
                network.get_by_label('Enable Web Search',exact=True).uncheck()
                expect(key_field).to_have_count(0)
                expect(network.get_by_role('button',name='Add provider…')).to_have_count(0)
                with page.expect_response(lambda response: response.url.endswith('/api/creation/draft') and any(
                        row['section'] == 'web-search' and row['values'].get('enabled') is True
                        for row in response.request.post_data_json.get('sections', []))):
                    network.get_by_label('Enable Web Search',exact=True).check()
                expect(key_field).to_have_value(secret)
                assert saved_key.value.ok, saved_key.value.text()
                expect(page.get_by_text('Draft saved on this computer',exact=True)).to_be_visible()
                original = store.get('drafts', saved_key.value.json()['id'])
                page.get_by_role('button', name='Back', exact=True).click()
                agent.select_option('codex')
                page.get_by_role('dialog').get_by_role('button',name='Keep editing',exact=True).click()
                expect(agent).to_have_value('pi')
                page.get_by_role('button', name='Continue to settings', exact=True).click()
                expect(key_field).to_have_value(secret)
                editor = category('editor-settings').get_by_role('combobox',name='Open with',exact=True)
                original_editor = editor.input_value()
                changed_editor = 'pi' if original_editor == 'browser' else 'browser'
                first = []
                def delayed(route):
                    if not first:
                        first.append(route)
                    else:
                        route.continue_()
                page.route('**/api/creation/choices',delayed)
                page.route('**/api/creation/draft',lambda route:route.fulfill(status=409,json={'error':'Synthetic draft conflict.'}),times=1)
                # Editor changes reload controls and keep entered credentials until a fork is confirmed.
                with page.expect_response(lambda r: r.url.endswith('/api/creation/draft') and
                        r.request.post_data_json['values']['editor'] == changed_editor and r.status == 409):
                    editor.select_option(changed_editor)
                button('Save as new draft').click()
                page.get_by_role('dialog').get_by_role('button',name='Keep editing',exact=True).click()
                button('Save as new draft').click()
                with page.expect_response(lambda r: r.url.endswith('/api/creation/choices') and
                        r.request.post_data_json['values']['editor'] == changed_editor and r.ok):
                    page.get_by_role('dialog').get_by_role('button',name='Leave without passwords',exact=True).click()
                expect(key_field).to_have_value('')
                expect(button('Review sandbox')).to_be_enabled()
                assert len(first) == 1
                with page.expect_response(lambda r: r.url.endswith('/api/creation/choices') and r.status == 409):
                    first[0].fulfill(status=409,json={'error':'Superseded fork response.'})
                page.unroute('**/api/creation/choices',delayed)
                expect(button('Review sandbox')).to_be_enabled()
                with page.expect_response(lambda r: r.url.endswith('/api/creation/choices') and
                        r.request.post_data_json['values']['editor'] == original_editor and r.ok):
                    editor.select_option(original_editor)
                page.get_by_role('button', name='Back', exact=True).click()
                agent.select_option('codex')
                expect(category('primary-approvals').get_by_label(settings_catalog.CONTROL_LABELS['native_approval'],exact=True)).to_be_enabled()
                page.get_by_role('button', name='Back', exact=True).click()
                agent.select_option('pi')
                page.get_by_role('button', name='Continue to settings', exact=True).click()
                expect(key_field).to_have_value('')
                expect(button('Review sandbox')).to_be_enabled()
                assert store.get('drafts',original['id']) == original
                button('Review sandbox').click()
                expect(page.get_by_role('alert')).to_contain_text('Reenter')
                held = []
                def hold(route):
                    if route.request.post_data_json['values']['primary_agent'] == 'codex':
                        held.append(route)
                    else:
                        route.continue_()
                page.route('**/api/creation/choices',hold)
                page.get_by_role('button', name='Back', exact=True).click()
                agent.select_option('codex')
                expect(page.get_by_text('Loading choices for this coding agent and profile…')).to_be_visible()
                with page.expect_response(lambda r:r.url.endswith('/api/creation/choices')) as response:
                    agent.select_option('pi')
                assert response.value.ok
                assert 'web-search' in [control['id'] for control in response.value.json()['controls']]
                assert response.value.request.post_data_json['values']['defaults_receipt']
                assert len(held)==1
                with page.expect_response(lambda r:r.url.endswith('/api/creation/choices') and r.status==409):
                    held.pop().fulfill(status=409,json={'error':'Superseded selection.'})
                page.unroute('**/api/creation/choices',hold)
                approvals = category('approval-settings')
                approvals.get_by_label(settings_catalog.CONTROL_LABELS['approval'],exact=True).select_option('manual')
                features = category('agent-tools')
                features.get_by_label(settings_catalog.CONTROL_LABELS['subagents'],exact=True).check()
                skills = category('skills')
                selected = skills.get_by_role('group',name='Selected skills',exact=True)
                selected.locator('summary').click()
                selected.get_by_text('choice-fixture · library version',exact=True).click()
                network = category('network-settings')
                network.get_by_label('Additional allowed destinations',exact=True).fill('docs.fixture.test:443')
                key_field.fill(secret)
                network.get_by_label('Enable Web Search',exact=True).check()
                network.get_by_label('Search mode',exact=True).select_option('brave')
                for width in (1440,820,390):
                    page.set_viewport_size({'width':width,'height':900})
                    key_field.scroll_into_view_if_needed()
                    assert_page_width(page)
                    assert_action_groups(page)
                    box = key_field.bounding_box()
                    assert box and box['width']>0 and box['x']>=0 and box['x']+box['width']<=width+1
                    page.screenshot(path=str(output/f'creation-choice-{width}.png'))
                page.set_viewport_size({'width':1440,'height':900})
                config = submit(names[0])
                assert config['options']['approval']=='manual' and config['subagents']
                assert config['options']['web_access']['mode']=='brave'
                assert [row['library_id'] for row in config['extra_skills']]==[rows[0]['id']]
                assert service.search_status(names[0])['brave']
                nav = page.get_by_role('navigation', name='Main navigation')
                nav.get_by_role('button',name='Sandboxes',exact=True).click()
                source_row = page.get_by_role('row').filter(has=page.get_by_text(names[0],exact=True))
                # Jobs can finish before inventory replaces the incomplete-creation actions.
                expect(source_row.get_by_role('button', name='Settings', exact=True)).to_be_visible(timeout=30000)
                source_row.get_by_role('button', name='More actions for '+names[0], exact=True).click()
                source_menu = page.get_by_role('menu', name='Actions for '+names[0], exact=True)
                source_menu.get_by_role('menuitem',name='Copy settings',exact=True).click()
                expect(page.get_by_role('heading', name='Copy sandbox settings', exact=True)).to_be_visible()
                form(names[1],work[1])
                network = category('network-settings')
                copy = network.get_by_label('Include matching Web Search API keys from the source sandbox',exact=True)
                expect(copy).not_to_be_checked()
                copy.focus()
                copy.press('Space')
                selected = category('skills').get_by_role('group',name='Selected skills',exact=True)
                selected.locator('summary').click()
                keep = selected.get_by_role('checkbox',name='choice-fixture · saved sandbox copy')
                expect(keep).to_be_checked()
                keep.uncheck()
                copied = submit(names[1])
                assert service.search_status(names[1])['brave'] and not copied['extra_skills']
                assert copied['options']['approval']=='manual' and copied['subagents']
                assert (state/names[0]/'allowlist.txt').read_text()==(state/names[1]/'allowlist.txt').read_text()
                for kind in ('drafts','reviews','jobs'):
                    assert secret not in json.dumps(store.list(kind))
                assert len(store.list('jobs'))==2 and not errors, errors
                (output/'result.json').write_text(json.dumps({'completed':names,'widths':[1440,820,390],
                    'selected_skill':rows[0]['id'],'source_key_copied':True})+'\n')
            finally:
                browser.close()


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    check(parser.parse_args().output)

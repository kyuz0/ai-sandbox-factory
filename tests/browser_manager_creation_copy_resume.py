"""Resume Copy from New using the exact source prompt and applied profile descriptors."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from playwright.sync_api import expect, sync_playwright

from ai_sandbox_factory import manager, manager_application, model_providers, prompt_library, registry, sandbox
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_page_width, expand_creation_sections, stub_application_update


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-copy-resume-') as temp, ExitStack() as cleanup:
        root = Path(temp)
        cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root/'config'),
                                         SANDBOX_REGISTRY_DIR=str(root/'library')))
        state = root/'state'
        source_name = 'source-' + uuid4().hex[:12]
        source = state/source_name
        source.mkdir(parents=True)
        plugin = root/'provider'
        plugin.mkdir()
        (plugin/'adapter.mjs').write_text("export async function run() { return {state:'ready'}; }\n")
        write_json(plugin/'provider.json', {'name':'copy-fixture', 'entry':'adapter.mjs',
            'description':'Copied fixture provider', 'settings':{'region':{'type':'text',
            'label':'Copy plugin region', 'default':'initial-region'}}})
        registry.add('provider', 'copy-fixture', str(plugin))
        providers = model_providers.prepare({'copy-fixture':{'region':'saved-region'}}, source)
        workspace = root/'project'
        workspace.mkdir()
        source_prompt = {'name':'Applied source instructions', 'text':'Use the source repository’s indexed specifications.'}
        write_json(source/'config.json', {'name':source_name, 'engine':'podman', 'network':'allowlist',
            'workspace':str(workspace), 'options':{}, 'model_providers':providers, 'memory':'4g', 'subagents':False,
            'hosted_connections':{'azure':{'endpoint':'https://source-team.openai.azure.com'}},
            'profile':sandbox.load_profile('base')})
        (source/'allowlist.txt').write_text('example.test:443\n')
        prompt_library.assign(source, source_prompt)
        app = manager_application.Application(state)
        cleanup.callback(app.close)
        draft = app.creation_template({'source':source_name})['values']
        draft.update(name='retained-copy', workspace=str(workspace), prompt_name='Independent custom buffer',
                     prompt_text='Do not use this buffer as the copied selection preview.')
        saved = app.creation_draft({'id':uuid4().hex, 'revision':0, 'values':draft})
        url = manager.start(state)
        cleanup.callback(manager.stop, state)
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            try:
                page = browser.new_page(viewport={'width':1280,'height':900})
                stub_application_update(page)
                page.goto(url)
                def button(name):
                    return page.get_by_role('button', name=name, exact=True)
                def resume():
                    button('New sandbox').click()
                    expand_creation_sections(page)
                    expect(page.get_by_label('Prompt add-on', exact=True)).to_have_value('none')
                    page.get_by_role('button', name='Back', exact=True).click()
                    page.get_by_text('Saved creation drafts', exact=True).click()
                    with page.expect_response(lambda r: r.url.endswith('/api/creation/template')):
                        button('Resume retained-copy').click()
                resume()
                expand_creation_sections(page)
                prompt = page.get_by_label('Prompt add-on', exact=True)
                expect(prompt.locator('option:checked')).to_have_text(source_prompt['name'] + ' · sandbox copy')
                expect(page.get_by_text(source_prompt['text'], exact=True)).to_be_visible()
                expect(page.get_by_label('Container profile').locator('option:checked')).to_have_text('Applied profile · base')
                expect(page.get_by_text(draft['prompt_text'], exact=True)).to_have_count(0)
                expect(page.get_by_role('table', name='configured hosted providers', exact=True)).to_have_count(0)
                providers = page.get_by_role('table', name='configured provider plugins', exact=True)
                expect(providers.get_by_role('row')).to_have_count(2)
                expect(providers).to_contain_text('Copied fixture provider')
                expect(page.get_by_role('button', name='Add OpenRouter', exact=True)).to_have_count(0)
                button('Edit Copied fixture provider').click()
                expect(page.get_by_label('Copy plugin region', exact=True)).to_have_value('saved-region')
                assert app.draft(saved['id']) == saved
                page.screenshot(path=str(output/'source-choices.png'))
                nav = page.get_by_role('navigation', name='Main navigation')
                nav.get_by_role('button',name='Sandboxes',exact=True).click()
                newer = {'name':'Later source', 'text':'A later version must not replace the reviewed source.'}
                prompt_library.assign(source, newer)
                resume()
                expect(page.get_by_role('alert')).to_contain_text('Could not verify the saved Copy source')
                page.get_by_role('button', name='Continue to settings', exact=True).click()
                expect(button('Review sandbox')).to_be_disabled()
                expect(prompt).to_have_count(0)
                expect(providers).to_have_count(0)
                expect(page.get_by_role('button', name='Add hosted provider…', exact=True)).to_have_count(0)
                page.get_by_role('button', name='Back', exact=True).click()
                assert app.draft(saved['id']) == saved
                page.set_viewport_size({'width':390,'height':844})
                assert_page_width(page)
                page.screenshot(path=str(output/'changed-source.png'))
                with page.expect_response(lambda r: r.url.endswith('/api/creation/draft')):
                    page.get_by_label('Sandbox name',exact=True).fill('edited-copy')
                edited = app.draft(saved['id'])
                assert edited['sections'][0]['values'] == {**draft, 'name':'edited-copy'}
                missing = root/'temporarily-moved-source'
                source.rename(missing)
                with page.expect_response(lambda r: r.url.endswith('/api/creation/template')) as absent:
                    button('Recheck Copy source').click()
                assert absent.value.status == 409
                expect(page.get_by_role('alert')).to_contain_text('not saved in this Factory state root')
                assert app.draft(saved['id']) == edited
                missing.rename(source)
                prompt_library.assign(source, source_prompt)
                button('Recheck Copy source').click()
                expand_creation_sections(page)
                expect(page.get_by_text(source_prompt['text'],exact=True)).to_be_visible()
                page.get_by_role('button', name='Back', exact=True).click()
                expect(page.get_by_label('Sandbox name',exact=True)).to_have_value('edited-copy')
                page.get_by_role('button', name='Continue to settings', exact=True).click()
                expect(providers).to_contain_text('Copied fixture provider')
                button('Edit Copied fixture provider').click()
                expect(page.get_by_label('Copy plugin region', exact=True)).to_have_value('saved-region')
                expect(button('Review sandbox')).to_be_enabled()
                assert app.draft(saved['id']) == edited and not app.store.list('jobs')
                (output/'result.json').write_text(json.dumps({'status':'passed','exact_source_shown':True,
                    'changed_and_missing_sources_preserved':True,'jobs':0})+'\n')
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())

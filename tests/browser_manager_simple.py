"""Guided creation and saved-setup navigation through the bundled web manager."""
import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from manager_geometry import assert_network_comparison, assert_action_groups, assert_page_width, expand_creation_sections, settle_disclosures, stub_application_update

ROOT = Path(os.environ.get('FACTORY_TEST_PRIVATE_INSTALL') or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import manager, simple_setup
from ai_sandbox_factory.sandbox_options import write_json


class Catalogue(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != '/v1/models':
            self.send_error(404)
            return
        names = ['Atlas Chat', 'Harbour Coder', 'A very long local language model name ' * 4 + 'Chat']
        payload = json.dumps({'data': [{'name': name, 'id': name.lower().replace(' ', '-'),
                                       'context_length': 32768} for name in names]}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='factory-simple-')))
        state = root / 'state'
        stack.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'),
                                      SANDBOX_REGISTRY_DIR=str(root / 'packages')))
        assert Path(simple_setup.__file__).resolve().parent.parent == ROOT.resolve()
        server = stack.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), Catalogue))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        port = str(server.server_port)
        url = manager.start(state)
        stack.callback(manager.stop, state)
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch()
        stack.callback(browser.close)
        page = browser.new_page()
        page.set_default_timeout(15000)
        stub_application_update(page)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(url)

        def button(name):
            return page.get_by_role('button', name=name, exact=True)

        def radio(name):
            return page.get_by_role('radio', name=re.compile('^' + re.escape(name)))

        def capture(step):
            for device, width, height in [('desktop', 1440, 900), ('tablet', 820, 1024), ('mobile', 390, 844)]:
                page.set_viewport_size({'width': width, 'height': height})
                settle_disclosures(page)
                page.evaluate('() => window.scrollTo(0, 0)')
                assert_page_width(page)
                assert_action_groups(page, selector='.guided-footer, .review-actions, .guided-pair, .setup-modes')
                page.screenshot(path=output / f'{device}-{step}.png', full_page=True)
            print('PASS desktop, tablet and mobile', step, flush=True)

        # Hold the very first response so a transient Expert layout cannot pass
        # just because the form eventually switches to Simple.
        pending = []
        page.route('**/api/creation', lambda route: pending.append(route), times=1)
        expect(button('New sandbox')).to_be_enabled()
        with page.expect_request('**/api/creation'):
            button('New sandbox').press('Enter')
        expect(page).to_have_title('AI Sandbox Factory')
        expect(page.get_by_text('Loading creation choices…', exact=True)).to_be_visible()
        expect(button('Simple')).to_have_attribute('aria-pressed', 'true')
        steps = page.locator('.creation-steps li')
        expect(steps).to_have_text(['1. Workspace', '2. Model', '3. Access', '4. Review'])
        expect(page.get_by_text('Import settings from a ZIP', exact=True)).to_have_count(0)
        expect(button('Continue to settings')).to_have_count(0)
        capture('loading')
        pending.pop().fulfill(status=503, json={'error': 'Creation choices unavailable'})
        failure = page.locator('.creation-detail [role=alert]')
        expect(failure).to_be_focused()
        expect(button('Simple')).to_have_attribute('aria-pressed', 'true')
        button('Retry loading choices').press('Enter')
        agent = page.get_by_label('Agent', exact=True)
        name = page.get_by_label('Sandbox name', exact=True)
        workspace = page.get_by_label('Workspace on this computer', exact=True)
        expect(agent).to_have_value('pi')
        expect(failure).to_have_count(0)
        expect(button('Simple')).to_have_attribute('aria-pressed', 'true')
        expect(steps).to_have_text(['1. Workspace', '2. Model', '3. Access', '4. Review'])
        name.fill('garden-notes')
        expect(workspace).to_have_value(re.compile('/Sandboxes/garden-notes$'))
        capture('workspace')
        button('Choose model').press('Enter')
        ports = page.get_by_label('Local model ports', exact=True)
        ports.fill('65536')
        button('Find models').click()
        expect(page.get_by_role('alert')).to_contain_text('65535')
        ports.fill(port)
        ports.press('Enter')
        radio('Harbour Coder').check()
        search = page.get_by_role('searchbox', name='Filter models')
        search.fill('atlas')
        expect(radio('Harbour Coder')).to_have_count(0)
        search.clear()
        expect(radio('Harbour Coder')).to_be_checked()
        capture('model')
        button('Choose access').click()
        news = page.get_by_role('checkbox', name='News & reference', exact=True)
        developer = page.get_by_role('checkbox', name='Developer sites', exact=True)
        expect(news).to_be_checked()
        expect(developer).not_to_be_checked()
        lists = page.locator('summary').filter(has_text='Included categories')
        expect(lists).to_contain_text('(3)')
        lists.click()
        page.get_by_role('combobox', name='Website category').select_option('ut1-press')
        expect(button('Next')).to_be_enabled()
        button('Next').click()
        expect(page.get_by_text(re.compile(r'websites .* Page 2 of'))).to_be_visible()
        site_search = page.get_by_role('searchbox', name='Filter websites')
        site_search.fill('empty-destination.example.invalid')
        expect(page.get_by_text(re.compile('No matches. Clear the filter'))).to_be_visible()
        site_search.clear()
        expect(button('Next')).to_be_enabled()
        assert_page_width(page)
        lists.click()
        web = page.get_by_role('checkbox', name='Use web search via Exa')
        expect(web).not_to_be_checked()
        summary = page.locator('.guided-summary')

        def verify_access(label):
            button('Review').click()
            expect(summary).to_contain_text(label)
            for other in ('News & reference', 'Developer sites', 'Model connections only'):
                if other not in label:
                    expect(summary).not_to_contain_text(other)
            expect(summary).to_contain_text('Search off')
            button('Back').click()
            expect(news).to_be_checked(checked='News & reference' in label)
            expect(developer).to_be_checked(checked='Developer sites' in label)

        public = page.get_by_role('checkbox', name='All public websites', exact=True)
        public.check()
        expect(news).not_to_be_visible()
        expect(web).to_be_enabled()
        assert_network_comparison(page)
        button('Review').click()
        expect(summary).to_contain_text('All public websites')
        button('Back').click()
        expect(public).to_be_checked()
        public.uncheck()
        verify_access('News & reference')
        web.check()
        news.press('Space')
        expect(lists).to_have_count(0)
        expect(web).not_to_be_checked()
        expect(web).to_be_disabled()
        verify_access('Model connections only')
        developer.check()
        expect(lists).to_contain_text('(6)')
        lists.click()
        page.get_by_role('combobox', name='Website category').select_option('dev-docker')
        expect(page.get_by_text('registry-1.docker.io', exact=True)).to_be_visible()
        lists.click()
        expect(web).to_be_enabled()
        verify_access('Developer sites')
        news.check()
        expect(lists).to_contain_text('(9)')
        button('Allow unrestricted access…').click()
        expect(button('Keep restrictions')).to_be_focused()
        button('Keep restrictions').press('Enter')
        expect(news).to_be_checked()
        expect(developer).to_be_checked()
        button('Allow unrestricted access…').click()
        button('Remove restrictions').click()
        button('Review').click()
        expect(summary).to_contain_text('Unrestricted')
        expect(summary).not_to_contain_text('Developer sites')
        button('Back').click()
        button('Restore restrictions').click()
        expect(news).to_be_checked()
        expect(developer).to_be_checked()
        capture('access')
        vm = page.locator('.guided-scratch')
        title = vm.locator('summary')
        expect(title).to_contain_text('Off')
        title.press('Enter')
        enable = vm.get_by_role('switch', name='Enable Scratch VM')
        expect(enable).not_to_be_checked()
        enable.press('Space')
        expect(title).to_contain_text('Ask each time')
        auto = vm.get_by_role('checkbox', name='Allow create, start and stop without asking')
        gateway = vm.get_by_role('checkbox', name='Let the VM use the sandbox’s web access')
        expect(auto).not_to_be_checked()
        expect(gateway).to_be_checked()
        auto.press('Space')
        gateway.press('Space')
        expect(title).to_contain_text('Agent may create, start and stop · Web off')
        capture('scratch')
        title.press('Space')
        expect(auto).to_be_hidden()
        page.get_by_role('combobox', name='When an action needs permission').select_option('manual')
        button('Review').click()
        expect(summary).to_contain_text('harbour-coder')
        expect(summary).to_contain_text('News & reference + Developer sites')
        expect(summary).not_to_contain_text('Unrestricted')
        expect(summary).to_contain_text('Sites can receive uploads')
        expect(summary).to_contain_text('Search off')
        expect(summary).to_contain_text('Manual')
        expect(summary).to_contain_text('Agent may create, start and stop · Web off')
        expect(summary).not_to_contain_text('erase VM files')
        expect(button('Create and start sandbox')).to_be_enabled()
        capture('review')
        button('Change Scratch VM').click()
        expect(title).to_be_focused()
        expect(auto).to_be_checked()
        expect(gateway).not_to_be_checked()
        button('Return to review').click()
        expect(summary).to_contain_text('Agent may create, start and stop · Web off')
        button('Change Model').click()
        expect(ports).to_have_value(port)
        button('Return to review').click()
        expect(summary).to_contain_text('harbour-coder')
        button('Back').click()
        expect(news).to_be_checked()
        expect(developer).to_be_checked()
        title.click()
        expect(auto).to_be_checked()
        expect(gateway).not_to_be_checked()
        button('Expert').click()
        expect(ports).to_have_value(port)
        expand_creation_sections(page)
        block = page.locator('[data-field="scratch_vm"]')
        block.locator(':scope > summary').click()
        block.locator('summary').filter(has_text='Choose actions').click()
        for action in ('Create', 'Start', 'Stop'):
            expect(block.get_by_role('radio', name=action + ' · Allow')).to_be_checked()
        reset = block.get_by_role('radio', name='Reset · Allow')
        expect(reset).not_to_be_checked()
        reset.check()
        button('Simple').click()
        expect(ports).to_have_value(port)
        button('Choose access').click()
        title.click()
        expect(vm).to_contain_text('agent can erase VM files without asking')
        expect(auto).to_have_count(0)
        expect(gateway).not_to_be_checked()
        button('Review').click()
        expect(summary).to_contain_text('Agent can erase VM files without asking')
        button('Back').click()
        button('Back').click()
        button('Back').click()
        expect(name).to_have_value('garden-notes')
        agent.select_option('hermes')
        button('Choose model').click()
        page.get_by_role('combobox', name='Model source').select_option('hosted')
        providers = page.get_by_role('combobox', name='Provider', exact=True)
        assert not providers.locator('option[value="hosted:amazon-bedrock"]').count()
        providers.select_option('hosted:openrouter')
        expect(page.get_by_label('API key', exact=True)).to_be_visible()
        capture('hosted')
        fake = 'synthetic-connection-for-review'
        page.get_by_label('API key', exact=True).fill(fake)
        button('Choose access').click()
        with page.expect_response('**/api/creation/review') as preview:
            button('Review').click()
        assert preview.value.ok and fake not in preview.value.text()
        expect(summary).to_contain_text('OpenRouter')
        expect(summary).to_contain_text('Choose model after starting')
        expect(summary).not_to_contain_text('harbour-coder')
        for _ in range(3):
            button('Back').click()
        button('Cancel').click()
        button('Leave without passwords').click()
        expect(button('New sandbox')).to_be_visible()
        drafts = list((state / '.manager' / 'drafts').glob('*.json'))
        assert drafts, 'Leaving the setup should retain a resumable draft'
        for draft in drafts:
            assert fake not in draft.read_text()

        # Only the saved setup projection is needed. No engine objects belong to this record.
        example = {**simple_setup.defaults(), 'name':'reference', 'local_model_ports':port,
                   'workspace':str(root/'existing-project'), 'primary_agent':'opencode'}
        # A previous Developer setup granted both lists.
        example['options']['website_groups'] += ['dev-github', 'dev-python', 'dev-npmjs', 'dev-rust', 'dev-readthedocs']
        (state / 'reference').mkdir()
        write_json(state/'reference'/'config.json', example)
        button('New sandbox').click()
        page.get_by_text('Use saved setup…', exact=True).click()
        button('Use setup from reference').click()
        expect(agent).to_have_value('opencode')
        expect(workspace).to_have_value('')
        name.fill('second-project')
        button('Choose model').click()
        expect(ports).to_have_value(port)
        button('Find models').click()
        radio('Atlas Chat').check()
        button('Review').click()
        expect(summary).to_contain_text('OpenCode')
        expect(summary).to_contain_text('atlas-chat')
        expect(summary).to_contain_text('News & reference + Developer sites')
        expect(summary).to_contain_text('without Docker Hub')
        expect(summary).not_to_contain_text('existing-project')
        button('Change Web access').click()
        expect(news).to_be_checked()
        expect(developer).to_be_checked()
        developer.uncheck()
        button('Return to review').click()
        expect(summary).to_contain_text('News & reference')
        expect(summary).not_to_contain_text('Developer sites')
        assert not errors, errors
        print('PASS reviewed shortcut, Expert round trip and provider choices')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output)

"""Built model-test UI, native admission and lost-reply recovery with synthetic owners."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from manager_geometry import assert_action_error_revealed, assert_action_groups, assert_page_width, settle_disclosures
from ai_sandbox_factory import manager_application, manager_http, manager_lifecycle, manager_models, operations, sandbox, voice_input
from ai_sandbox_factory.sandbox_options import write_json


def check(output):
    from playwright.sync_api import expect, sync_playwright
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-model-test-browser-') as temporary, ExitStack() as cleanup:
        root = Path(temporary)
        state = root / 'example'
        state.mkdir()
        locks = root / 'locks'
        locks.mkdir()
        cleanup.enter_context(patch('ai_sandbox_factory.operation_locks.private_runtime_dir', return_value=locks))
        config = {'name': 'example', 'engine': 'podman', 'network': 'allowlist', 'options': {},
                  'model_providers': [], 'local_model_ports': '18080', 'hosted_connections': {'openrouter': {}},
                  'workspace': str(root / 'workspace'), 'subagents': False, 'memory': '4g', 'profile': {'name': 'base'}}
        adapter = root / 'adapter'
        adapter.mkdir()
        manifest = {'name': 'custom', 'entry': 'adapter.mjs', 'settings': {}}
        write_json(adapter / 'provider.json', manifest)
        (adapter / 'adapter.mjs').write_text('export async function run(){return {state:"ready",message:"Synthetic custom adapter"}}\n')
        config['model_providers'] = [{'name': 'custom', 'manifest': manifest, 'path': str(adapter),
                                      'digest': sandbox.tree_digest(adapter), 'settings': {}}]
        write_json(state / 'config.json', config)
        (state / 'allowlist.txt').write_text('')
        app = manager_application.Application(root)
        cleanup.callback(app.close)
        cleanup.enter_context(patch.object(app.service, 'inventory', return_value=[{'name': 'example',
            'workspace': config['workspace'], 'profile': 'base', 'config': config, 'dev': 'missing', 'settings_request': {}}]))
        model = {'id': 'synthetic-model', 'name': 'Synthetic model', 'provider': 'openrouter'}
        cleanup.enter_context(patch.object(operations.Service, 'hosted_request', autospec=True, return_value={'models': [model]}))
        cleanup.enter_context(patch.object(operations.Service, 'local_models', autospec=True,
            return_value={'models': [{**model, 'provider': 'local-18080'}]}))
        owner = cleanup.enter_context(patch.object(operations.Service, 'hosted_test', autospec=True, return_value={'ok': True}))
        speech_entered, speech_release = threading.Event(), threading.Event()
        speech_removed, speech_removed_release = threading.Event(), threading.Event()
        def speech(source, *, port='', url=''):
            if port == '1111':
                speech_entered.set()
                if not speech_release.wait(30):
                    raise AssertionError('Old speech catalogue was not released')
                return ['old-speech-model']
            if port == '4444':
                speech_removed.set()
                if not speech_removed_release.wait(30):
                    raise AssertionError('Unmounted speech catalogue was not released')
                return ['removed-speech-model']
            if port == '3333':
                raise ValueError('Speech discovery HTTP503 fixture-speech-503: synthetic service unavailable')
            return ['new-speech-model']
        speech_owner = cleanup.enter_context(patch.object(voice_input, 'catalogue', autospec=True, side_effect=speech))
        cleanup.enter_context(patch.object(operations.Service, 'hosted_select', autospec=True,
            side_effect=AssertionError('A test must not select a model')))
        def launch(store, job, fd):
            try:
                manager_models.execute(store.root, job['id'], os.dup(fd))
            except ValueError:
                # Detached worker failures are observed through their durable result.
                pass
        cleanup.enter_context(patch.object(manager_lifecycle, 'launch', side_effect=launch))
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        http = manager_http.HTTP(root, f'http://127.0.0.1:{listener.getsockname()[1]}', application=app)
        server = uvicorn.Server(uvicorn.Config(http.app(), log_level='warning', access_log=False))
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]))
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline, 'Model fixture HTTP controller did not become ready'
                time.sleep(.01)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={'width': 1536, 'height': 1024})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.add_init_script('''
                    window.__catalogueConsumed = false;
                    const originalFetch = window.fetch.bind(window);
                    window.fetch = async (...args) => {
                        const response = await originalFetch(...args);
                        if (String(args[0]).endsWith('/models/catalogue')) {
                            const text = response.text.bind(response);
                            response.text = async () => {
                                const body = await text();
                                setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(() => {
                                    window.__catalogueConsumed = true;
                                })), 0);
                                return body;
                            };
                        }
                        return response;
                    };
                ''')
                try:
                    page.goto(http.pair())
                    held = []
                    def hold_catalogue(route):
                        held.append(route)
                    page.route('**/models/catalogue', hold_catalogue, times=1)
                    def models():
                        row = page.get_by_role('row').filter(has=page.get_by_text('example', exact=True))
                        row.get_by_label('More actions for example').click()
                        page.get_by_role('menuitem', name='Models', exact=True).click()
                        expect(page.get_by_label('Model source', exact=True)).to_be_visible()
                    models()
                    expect(page.get_by_text('Reading saved catalogue…', exact=False)).to_be_visible()
                    expect(page.get_by_role('button', name='Review model test', exact=True)).to_have_count(0)
                    page.get_by_label('Model source', exact=True).select_option('plugin:custom')
                    expect(page.get_by_role('heading', name='Custom adapter setup', exact=True)).to_be_visible()
                    held[0].fulfill(json={'models': [{'id': 'obsolete-model', 'provider': 'obsolete-provider'}]})
                    page.wait_for_function('() => window.__catalogueConsumed === true')
                    expect(page.get_by_label('Find a model', exact=True)).to_have_count(0)
                    expect(page.get_by_role('radio', name='obsolete-model', exact=False)).to_have_count(0)
                    expect(page.get_by_role('button', name='Review adapter setup', exact=True)).to_be_enabled()
                    page.set_viewport_size({'width': 390, 'height': 844})
                    setup = page.get_by_role('button', name='Review adapter setup', exact=True)
                    expect(setup).to_be_in_viewport()
                    rectangle = setup.bounding_box()
                    assert rectangle and rectangle['width'] > 0 and rectangle['height'] > 0 and rectangle['x'] >= 0 and rectangle['x'] + rectangle['width'] <= 390
                    assert page.evaluate('() => document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(output / 'custom-adapter-narrow.png'), full_page=True)
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    expect(page.get_by_role('button', name='Review model test', exact=True)).to_have_count(0)
                    page.get_by_label('Model source', exact=True).select_option('hosted:openrouter')
                    page.get_by_role('radio', name='Synthetic model', exact=False).check()
                    expect(page.get_by_role('button', name='Review model test', exact=True)).to_be_enabled()
                    page.get_by_role('button', name='Review model test', exact=True).click()
                    expect(page.get_by_role('heading', name='Test hosted model', exact=True)).to_be_visible()
                    expect(page.get_by_text('The provider may charge', exact=False)).to_be_visible()
                    expect(page.get_by_text('45-second response deadline', exact=False)).to_be_visible()
                    owner.assert_not_called()
                    drafts = app.store.list('drafts')
                    assert len(drafts) == 1
                    retained = drafts[0]
                    page.get_by_role('button', name='Back to models', exact=True).click()
                    expect(page.get_by_role('radio', name='Synthetic model', exact=False)).to_be_checked()
                    page.get_by_role('button', name='Review model test', exact=True).click()
                    expect(page.get_by_role('heading', name='Test hosted model', exact=True)).to_be_visible()
                    page.set_viewport_size({'width': 390, 'height': 844})
                    assert page.evaluate('() => document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(output / 'test-review-narrow.png'), full_page=True)
                    def lose_reply(route):
                        response = route.fetch()
                        assert response.status == 200, response.text()
                        route.abort('failed')
                    page.route('**/models/apply', lose_reply, times=1)
                    page.get_by_role('button', name='Send test request', exact=True).click()
                    expect(page.get_by_role('alert')).to_contain_text('Check Jobs or retry')
                    assert owner.call_count == 1
                    with page.expect_response(lambda response: response.url.endswith('/models/apply')) as reply:
                        page.get_by_role('button', name='Retry same submission', exact=True).click()
                    assert reply.value.status == 200, reply.value.text()
                    result = reply.value.json()
                    assert result['status'] == 'succeeded', result
                    assert owner.call_count == 1, 'Lost-reply retry submitted another model test'
                    assert app.draft(retained['id']) == retained, 'Model test consumed or changed the saved draft'
                    page.set_viewport_size({'width': 1536, 'height': 1024})
                    page.get_by_role('button', name='Sandboxes', exact=True).click()
                    row = page.get_by_role('row').filter(has=page.get_by_text('example', exact=True))
                    row.get_by_role('button', name='Settings', exact=True).click()
                    page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Model Providers', exact=False).click()
                    page.get_by_text('Voice input', exact=True).click()
                    expect(page.get_by_role('button', name='Find speech models', exact=True)).to_have_count(0)
                    page.get_by_role('switch', name='Enable voice input in FrostPi', exact=True).check()
                    page.get_by_label('Speech-to-text model ID', exact=True).fill('retained-manual-model')
                    port = page.get_by_label('Speech-to-text server port', exact=True)
                    def check_speech_layout(state):
                        for width in (1440, 820, 390):
                            page.set_viewport_size({'width': width, 'height': 960})
                            settle_disclosures(page)
                            if state == 'selected':
                                radio = page.get_by_role('radio', name='new-speech-model', exact=True)
                                radio.evaluate("el => el.scrollIntoView({block:'center'})")
                                expect(radio).to_be_checked()
                                assert radio.evaluate("""el => {
                                    const box = el.getBoundingClientRect();
                                    const text = el.nextElementSibling.getBoundingClientRect();
                                    return box.width === 20 && box.height === 20 && text.width > 0
                                        && text.left - box.right === 10;
                                }""")
                            else:
                                page.get_by_role('button', name='Find speech models', exact=True).press('Enter')
                                assert_action_error_revealed(page, page.get_by_role('alert'))
                            assert_page_width(page)
                            assert_action_groups(page)
                            page.screenshot(path=str(output / f'speech-{state}-{width}.png'))
                        page.set_viewport_size({'width': 1536, 'height': 1024})

                    port.fill('1111')
                    page.get_by_role('button', name='Find speech models', exact=True).click()
                    assert speech_entered.wait(5), 'First discovery did not enter its owned gate'
                    expect(page.get_by_role('button', name='Finding speech models…')).to_be_disabled()
                    # Returning to the first port cannot revive its cancelled request.
                    port.fill('2222')
                    expect(page.get_by_role('button', name='Find speech models', exact=True)).to_be_enabled()
                    port.fill('1111')
                    expect(page.get_by_role('button', name='Find speech models', exact=True)).to_be_enabled()
                    port.fill('2222')
                    page.get_by_role('button', name='Find speech models', exact=True).click()
                    expect(page.get_by_role('radio', name='new-speech-model', exact=True)).to_be_visible()
                    with page.expect_response(lambda response: response.url.endswith('/voice/catalogue')) as old:
                        speech_release.set()
                    assert old.value.status == 200, old.value.text()
                    expect(page.get_by_role('radio', name='old-speech-model', exact=True)).to_have_count(0)
                    expect(page.get_by_label('Speech-to-text model ID', exact=True)).to_have_value('retained-manual-model')
                    with page.expect_response(lambda response: response.url.endswith('/draft')) as saved:
                        page.get_by_role('radio', name='new-speech-model', exact=True).check()
                    assert saved.value.status == 200, saved.value.text()
                    expect(page.get_by_label('Speech-to-text model ID', exact=True)).to_have_value('new-speech-model')
                    check_speech_layout('selected')
                    port.fill('3333')
                    page.get_by_role('button', name='Find speech models', exact=True).click()
                    expect(page.get_by_role('alert')).to_contain_text('HTTP503 fixture-speech-503')
                    expect(page.get_by_label('Speech-to-text model ID', exact=True)).to_have_value('new-speech-model')
                    assert_action_error_revealed(page, page.get_by_role('alert'))
                    check_speech_layout('failed')
                    port.fill('4444')
                    page.get_by_role('button', name='Find speech models', exact=True).click()
                    assert speech_removed.wait(5), 'Discovery did not enter its unmount gate'
                    page.get_by_role('switch', name='Enable voice input in FrostPi', exact=True).uncheck()
                    with page.expect_response(lambda response: response.url.endswith('/voice/catalogue')) as removed:
                        speech_removed_release.set()
                    assert removed.value.status == 200, removed.value.text()
                    expect(page.get_by_role('radio', name='removed-speech-model', exact=True)).to_have_count(0)
                    expect(page.get_by_label('Speech-to-text model ID', exact=True)).to_have_count(0)
                    page.get_by_role('switch', name='Enable voice input in FrostPi', exact=True).check()
                    expect(page.get_by_label('Speech-to-text model ID', exact=True)).to_have_value('new-speech-model')
                    expect(page.get_by_role('radio', name='removed-speech-model', exact=True)).to_have_count(0)
                    assert speech_owner.call_count == 7
                    assert not errors, errors
                    report.write_text(json.dumps({'status': 'passed', 'synthetic_tests': owner.call_count,
                        'external_inference_calls': 0, 'flows': ['hosted-only test control', 'explicit cost and limits review',
                        'Back preserves draft', 'narrow review', 'actual API and durable admission',
                        'custom adapter ignores old catalogue completion and hides selection controls',
                        'lost reply retry returns original result without inference replay', 'saved draft retained',
                        'speech discovery from rendered settings', 'old speech result cannot replace current source',
                        'explicit discovered-model selection saves the draft', 'speech failure preserves manual input',
                        'disabling voice owns its in-flight result'],
                        'console_errors': errors}, indent=2) + '\n')
                except Exception:
                    (output / 'failure.txt').write_text(page.locator('body').inner_text()[:18000])
                    page.screenshot(path=str(output / 'failure.png'), full_page=True)
                    raise
                finally:
                    browser.close()
        finally:
            speech_release.set()
            speech_removed_release.set()
            server.should_exit = True
            thread.join(20)
            listener.close()
            assert not thread.is_alive(), 'Model fixture controller did not complete shutdown'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output.resolve())

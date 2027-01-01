"""Test microphone input and reply playback in a new Hermes Webapp from an installed Factory wheel."""
import argparse
from contextlib import contextmanager, ExitStack
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Event, Thread
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from local_model_keys import model_server
from manager_geometry import (assert_action_error_revealed, assert_action_groups, assert_field_spacing,
                              assert_page_width, settle_disclosures)


@contextmanager
def speech_service():
    uploads, replies, played = [], [], Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, value):
            data = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.headers.get('Authorization'):
                return self.send_error(400)
            if self.path == '/props':
                return self.reply({'voices': [f'voice-{i}' for i in range(12)]})
            if self.path != '/v1/models':
                return self.send_error(404)
            self.reply({'data': [{'id': 'qwen3-asr-fixture', 'capabilities': {'transcription': True}},
                                 {'id': 'qwen3-tts', 'architecture': {'output_modalities': ['audio']}},
                                 {'id': 'fixture-image', 'architecture': {'input_modalities': ['text'],
                                                                          'output_modalities': ['image']}},
                                 {'id': 'fixture-tts', 'architecture': {'output_modalities': ['audio']}}]})

        def do_POST(self):
            size = int(self.headers.get('Content-Length', 0))
            if self.path == '/v1/audio/speech' and not self.headers.get('Authorization') and 0 < size < 65536:
                replies.append(json.loads(self.rfile.read(size)))
                data = bytes(4800)  # Silent PCM fixture
                self.send_response(200)
                self.send_header('Content-Type', 'audio/pcm')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                played.set()
                return
            if self.path != '/v1/audio/transcriptions' or self.headers.get('Authorization') or not 0 < size < 10_000_000:
                return self.send_error(400)
            header = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
            form = BytesParser(policy=default).parsebytes(header + self.rfile.read(size))
            fields = {part.get_param('name', header='content-disposition'): part.get_payload(decode=True)
                      for part in form.iter_parts()}
            if fields.get('file', b'')[:4] != b'RIFF' or fields['file'][8:12] != b'WAVE':
                return self.send_error(400)
            uploads.append((fields.get('model'), fields.get('language'), len(fields.get('file', b''))))
            self.reply({'text': 'Synthetic voice draft'})

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as service:
        thread = Thread(target=service.serve_forever)
        thread.start()
        try:
            yield service.server_port, uploads, replies, played
        finally:
            service.shutdown()
            thread.join()


def native_actions(chat, app, draft, workspace):
    """Drive real tools from the Webapp, including a second call on the same Chromium page."""
    steps = [
        ('terminal', {'command': 'pwd'}),
        ('write_file', {'path': '/workspace/browser-test.txt', 'content': 'fixture-file'}),
        ('read_file', {'path': '/workspace/browser-test.txt'}),
        ('browser_exec', {'code': """new_tab('about:blank')
print(js("document.body.innerHTML='<button onclick=window.chosen=41>Pick</button>'; document.body.innerText"))"""}),
        ('browser_exec', {'code': """print(js("document.querySelector('button').click(); 'clicked-' + (window.chosen+1)"))"""}),
    ]
    outputs, ids, advertised = [], [], []

    def next_call(request):
        if not request.get('tools'):
            return
        last = request['messages'][-1]
        if last['role'] == 'tool':
            ids.append(last.get('tool_call_id'))
            outputs.append(str(last['content']))
        if len(outputs) < len(steps):
            name, args = steps[len(outputs)]
            advertised.append({tool['function']['name'] for tool in request['tools']})
            if name in advertised[-1]:
                return name, args, f'call_native_{len(outputs)}'

    chat.observe_chat = next_call
    draft.press_sequentially('Test the terminal, file tools and a browser click.')
    draft.press('Enter')
    expect(app.get_by_text('LOCAL_MODEL_KEY_OK_fixture-chat', exact=True)).to_have_count(2, timeout=90000)
    assert ids == [f'call_native_{i}' for i in range(len(steps))], (ids, advertised, outputs)
    assert '/workspace' in outputs[0] and 'fixture-file' in outputs[2], outputs
    assert (workspace / 'browser-test.txt').read_text() == 'fixture-file'
    assert 'Pick' in outputs[3] and 'clicked-42' in outputs[4], outputs
    print('Hermes Webapp ran terminal, file write/read and Chromium click across two browser_exec calls.')


def check(cli, output):
    name = 'hermes-voice-' + uuid4().hex[:10]
    output.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=name + '-'))
    print(f'Fixture {name} in {root}', flush=True)
    state = root / 'state'
    workspace = root / 'workspace'
    workspace.mkdir()
    env = dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'packages'))
    env.pop('PYTHONPATH', None)

    def run(*args):
        return subprocess.check_output([str(cli), '--state-dir', str(state), *args],
                                       cwd=root, env=env, text=True).strip()

    with ExitStack() as stack:
        chat = stack.enter_context(model_server('fixture-chat', None))
        second = stack.enter_context(model_server('fixture-second', None, vision=True))
        turns, titles = [], []

        def observe_chat(request):
            names = {tool['function']['name'] for tool in request.get('tools', [])}
            system = ' '.join(str(m['content']) for m in request['messages'] if m['role'] == 'system')
            if not names and 'title' in system.lower():
                titles.append(True)
            else:
                turns.append(names)

        chat.observe_chat = observe_chat
        port, uploads, replies, played = stack.enter_context(speech_service())
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(args=['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'])
        stack.callback(browser.close)
        page = browser.new_page()
        page.context.grant_permissions(['microphone'])
        page.set_default_timeout(30000)
        page.goto(run('web', '--no-browser'))
        stack.callback(run, 'web', 'stop')
        page.get_by_role('button', name='New sandbox', exact=True).click()
        page.get_by_role('button', name='Expert', exact=True).click()
        page.get_by_label('Sandbox name', exact=True).fill(name)
        page.locator('[data-field="workspace"] input').fill(str(workspace))
        page.locator('[data-field="primary_agent"] select').select_option('hermes')
        page.get_by_role('button', name='Continue to settings').click()
        page.get_by_label('Local model ports', exact=True).fill(f'{chat.server_port},{second.server_port}')
        page.locator('details[data-category-id="network-settings"] > summary').press('Enter')
        hosted = page.get_by_role('switch', name='Allow Nous-hosted connectors', exact=True)
        expect(hosted).not_to_be_checked()
        hosted.press('Space')
        expect(hosted).to_be_checked()
        hosted.press('Space')
        expect(hosted).not_to_be_checked()
        page.get_by_role('switch', name='Enable Web Search', exact=True).check()
        page.get_by_role('switch', name='Read pages with the search provider').check()
        page.get_by_role('button', name='Add provider…', exact=True).click()
        page.get_by_role('button', name='Add Tavily', exact=True).press('Enter')
        page.locator('[data-control="search-provider:tavily"]').get_by_label('API key', exact=True).fill('synthetic-tavily')
        page.get_by_role('button', name='Add provider…', exact=True).click()
        page.get_by_role('button', name='Add Brave Search', exact=True).press('Enter')
        brave = page.locator('[data-control="search-provider:brave"]').get_by_label('API key', exact=True)
        brave.fill('synthetic-brave')
        mode = page.get_by_label('Search mode', exact=True)
        for choice in ('Only Tavily', 'Only Brave Search', 'Only Exa', 'Automatic fallback'):
            mode.select_option(label=choice)
        expect(brave).to_have_value('synthetic-brave')
        page.get_by_role('button', name='Add provider…', exact=True).click()
        page.get_by_role('button', name='Add SearXNG', exact=True).press('Enter')
        page.locator('[data-control="search-provider:searxng"]').get_by_label('Server URL').fill('https://sx.example.org')
        mode.select_option('searxng')
        fallback = page.get_by_label('If search fails', exact=True)
        fallback.select_option('exa')
        page.get_by_label('Fallback 2', exact=True).select_option('brave')
        mode.select_option('brave')
        expect(fallback).to_have_value('exa')
        expect(page.get_by_label('Fallback 2', exact=True)).to_have_value('searxng')
        page.locator('[data-control="search-provider:searxng"]').get_by_role('switch').press('Space')
        expect(mode.locator('option[value="searxng"]')).to_have_count(0)
        expect(mode).to_have_value('brave')
        expect(fallback).to_have_value('exa')
        mode.select_option('auto')
        expect(fallback).to_have_count(0)
        images = page.locator('[data-control="image-generation"]')
        summary = images.locator('summary')
        expect(summary).to_have_text('Image generation · Off')
        expect(images.get_by_role('switch')).to_be_hidden()
        voice_box = page.locator('[data-control="voice-output"]').bounding_box()
        image_box = summary.bounding_box()
        assert voice_box and image_box and image_box['y'] >= voice_box['y'] + voice_box['height'] + 12
        summary.press('Enter')
        switch = images.get_by_role('switch', name='Generate and edit images locally')
        expect(switch).not_to_be_checked()
        expect(images.get_by_label('Image server port')).to_have_count(0)
        expect(summary).to_be_focused()
        page.keyboard.press('Tab')
        expect(switch).to_be_focused()
        page.keyboard.press('Space')
        page.keyboard.press('Tab')
        image_port = images.get_by_label('Image server port', exact=True)
        expect(image_port).to_be_focused()
        image_port.fill('0')
        images.get_by_label('Image model ID', exact=True).fill('manual-id')
        images.get_by_role('button', name='Find image models').press('Enter')
        assert_action_error_revealed(page, images.get_by_role('alert'))
        expect(images.get_by_label('Image model ID', exact=True)).to_have_value('manual-id')
        image_port.fill(str(port))
        find_image = images.get_by_role('button', name='Find image models')
        find_image.press('Enter')
        images.get_by_role('radio', name='fixture-image', exact=True).check()
        expect(images.get_by_role('radio')).to_have_count(1)
        for width in (390, 834, 1440):
            page.set_viewport_size({'width': width, 'height': 900})
            settle_disclosures(page)
            assert_page_width(page)
            assert_field_spacing(page)
            find_image.scroll_into_view_if_needed()
            page.screenshot(path=output / f'hermes-images-{width}.png')
        summary.press('Enter')
        expect(switch).to_be_hidden()
        summary.press('Enter')
        switch.press('Space')
        switch.press('Space')
        expect(images.get_by_label('Image model ID', exact=True)).to_have_value('fixture-image')
        expect(image_port).to_have_value(str(port))
        summary.press('Enter')
        page.get_by_role('switch', name='Enable voice input in Hermes').check()
        page.get_by_label('Speech-to-text server port', exact=True).fill(str(port))
        page.get_by_role('button', name='Find speech models').click()
        page.get_by_role('radio', name='qwen3-asr-fixture').check()
        page.get_by_label('Language (optional)', exact=True).fill('en')
        page.get_by_role('button', name='Test microphone').press('Enter')
        expect(page.get_by_role('meter', name='Microphone level')).to_be_visible()
        page.get_by_role('button', name='Stop microphone test').click()
        page.get_by_role('switch', name='Enable voice output in Hermes').check()
        speech_port = page.get_by_label('Text-to-speech server port', exact=True)
        speech_port.fill(str(port))
        find = page.get_by_role('button', name='Find speech output models')
        find.press('Enter')
        page.get_by_role('radio', name='qwen3-tts', exact=True).check()
        language = page.get_by_role('combobox', name='Speech language', exact=True)
        expect(language).to_have_value('')
        expect(page.get_by_role('button', name='Find voices')).to_have_count(0)
        expect(page.get_by_role('button', name='Test voice')).to_be_disabled()
        language.select_option(label='Italian')
        expect(language).to_have_value('it')
        for width in (390, 834, 1440):
            page.set_viewport_size({'width': width, 'height': 900})
            settle_disclosures(page)
            assert_page_width(page)
            assert_action_groups(page)
            assert_field_spacing(page)
        expect(page.get_by_role('button', name='Test voice')).to_be_enabled()
        page.get_by_role('radio', name='fixture-tts', exact=True).check()
        page.get_by_role('button', name='Find voices').click()
        search = page.get_by_role('searchbox', name='Search voices')
        search.fill('voice-9')
        page.get_by_role('radio', name='voice-9', exact=True).check()
        search.fill('voice-1')
        expect(page.get_by_label('Voice ID', exact=True)).to_have_value('voice-9')
        speech_port.fill('65536')
        for width in (390, 834, 1440):
            page.set_viewport_size({'width': width, 'height': 900})
            settle_disclosures(page)
            for _ in range(2):
                find.press('Enter')
                assert_action_error_revealed(page, page.get_by_text(re.compile('Your model ID is unchanged')))
        expect(page.get_by_label('Text-to-speech model ID', exact=True)).to_have_value('fixture-tts')
        speech_port.fill(str(port))
        page.get_by_role('button', name='Find voices').click()
        expect(page.get_by_role('radio', name='voice-1', exact=True)).to_be_visible()
        page.locator('details[data-category-id="editor-settings"] > summary').press('Enter')
        expect(page.get_by_label('Open with', exact=True)).to_have_value('browser')
        expect(page.get_by_text('Hermes Webapp', exact=True).first).to_be_attached()
        expect(page.get_by_role('button', name='Review sandbox', exact=True)).to_be_enabled(timeout=30000)
        for width in (390, 834, 1440):
            page.set_viewport_size({'width': width, 'height': 900})
            settle_disclosures(page)
            assert_page_width(page)
            assert_action_groups(page)
            assert_field_spacing(page)
            page.evaluate('() => { window.scrollTo(0, document.documentElement.scrollHeight); }')
            page.screenshot(path=output / f'hermes-setup-{width}.png', full_page=True)
        page.get_by_role('button', name='Review sandbox', exact=True).click()
        expect(page.get_by_text('qwen3-asr-fixture', exact=True).first).to_be_visible()
        with page.expect_response(lambda response: response.url.endswith('/api/creation/apply')) as response:
            page.get_by_role('button', name='Create and start sandbox').click()
        assert response.value.ok
        job = response.value.json()['id']
        status = page.locator(f'[data-job-id="{job}"] .job-status')
        expect(status).to_have_attribute('data-status', re.compile('^(succeeded|failed|cancelled|uncertain)$'),
                                         timeout=900000)
        assert status.get_attribute('data-status') == 'succeeded'
        assert json.loads(run('web-key', name, '--status')) == {'exa': False, 'tavily': True, 'brave': True}
        config = (state / name / 'config.json').read_text()
        assert 'synthetic-tavily' not in config and 'synthetic-brave' not in config
        assert json.loads(config)['options']['image_model'] == 'fixture-image'
        assert json.loads(config)['options']['hermes_read_pages']
        page.get_by_role('button', name='Sandboxes', exact=True).click()
        row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
        choose = row.get_by_role('button', name='Choose a model', exact=True)
        choose.click(timeout=90000)
        page.get_by_role('radio', name=re.compile('fixture-chat')).check(timeout=90000)
        page.get_by_role('button', name='Review model choice').click()
        with page.expect_response('**/models/apply') as chosen:
            page.get_by_role('button', name='Apply model operation').click()
        assert chosen.value.ok
        status = page.locator(f'[data-job-id="{chosen.value.json()["id"]}"] .job-status')
        expect(status).to_have_attribute('data-status', 'succeeded', timeout=120000)
        page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes').click()
        with page.expect_popup() as opened:
            row.get_by_role('button', name='Open', exact=True).click()
        editor = opened.value
        app = editor.frame_locator('#editor')
        app.get_by_role('button', name='Make it yours', exact=True).click(timeout=180000)
        app.get_by_role('button', name=re.compile('get to work', re.I)).click()
        picker = app.get_by_role('button', name=re.compile('^Model ·'))
        expect(picker).to_have_attribute('aria-label', re.compile(f'local-{chat.server_port}: fixture-chat'))
        picker.click()
        for server in (chat, second):
            expect(app.get_by_text(f'Local {server.server_port}', exact=True)).to_have_count(1)
        expect(app.get_by_text('Custom', exact=True)).to_have_count(0)
        editor.keyboard.press('Escape')
        app.get_by_role('button', name='Dictate', exact=True).click()
        stop = app.get_by_role('button', name='Turn off dictation', exact=True)
        expect(stop).to_be_visible()
        editor.wait_for_timeout(2000)  # Record two seconds of Chromium's synthetic audio.
        stop.click()
        expect(app.locator('textarea').first).to_have_value('Synthetic voice draft', timeout=30000)
        assert len(uploads) == 1 and uploads[0][:2] == (b'qwen3-asr-fixture', b'en') and uploads[0][2] > 1000, uploads
        draft = app.locator('[contenteditable=true]:visible').first
        draft.press('End')
        draft.press_sequentially(' edited')
        expect(draft).to_have_text('Synthetic voice draft edited')
        assert not any(path == '/v1/chat/completions' for path, _ in chat.requests)
        editor.screenshot(path=output / 'hermes-draft.png')
        draft.press('Enter')
        expect(app.get_by_text('LOCAL_MODEL_KEY_OK_fixture-chat', exact=True).first).to_be_visible(timeout=90000)
        # Hermes may also request an automatic title. Only one agent turn may be submitted.
        assert len(turns) == 1 and len(titles) <= 1, (turns, titles)
        assert {'memory', 'terminal', 'read_file', 'write_file', 'skill_view', 'web_search', 'web_extract'} <= turns[0]
        assert [key for path, key in chat.requests if path == '/v1/chat/completions'] == [None] * (1 + len(titles))
        editor.screenshot(path=output / 'hermes-sent.png')
        subprocess.run(['podman', 'exec', '-i', '-w', '/opt/hermes', '-e',
                        'HERMES_MANAGED_DIR=/home/node/.hermes/.factory', 'pi-sandbox-factory-' + name,
                        '/opt/hermes/.venv/bin/python', '-'], check=True,
                       input=Path(__file__).with_name('hermes_native_tools.py').read_bytes())
        assert not replies
        app.get_by_text('LOCAL_MODEL_KEY_OK_fixture-chat', exact=True).first.hover()
        app.get_by_role('button', name='Read aloud', exact=True).first.click()
        assert played.wait(30), 'Read aloud did not reach the selected service.'
        assert len(replies) == 1
        assert replies[0]['model'] == 'fixture-tts' and replies[0]['voice'] == 'voice-9'
        assert replies[0]['response_format'] == 'pcm' and 'fixture-chat' in replies[0]['input']
        native_actions(chat, app, draft, workspace)
        chat.observe_chat = None
        for server, label, count in ((second, 'Fixture Second', 1), (chat, 'Fixture Chat', 3)):
            picker.click()
            app.get_by_text(label, exact=True).last.click()
            expect(picker).to_have_attribute('aria-label', re.compile(f'local-{server.server_port}: {server.model}'))
            draft.fill('Test the selected model.')
            draft.press('Enter')
            expect(app.get_by_text('LOCAL_MODEL_KEY_OK_' + server.model, exact=True)).to_have_count(count, timeout=90000)
        chat.observe_chat = observe_chat
        # A visible locale alone does not prove that the private home can save preferences.
        app.get_by_role('button', name='Settings', exact=True).first.click()
        app.get_by_text('Appearance', exact=True).first.click()
        app.get_by_role('button', name=re.compile('Switch language')).first.click()
        search = app.locator('[cmdk-input]:visible')
        search.fill('Italiano')
        italy = app.get_by_role('option', name=re.compile('Italiano'))
        expect(italy).to_have_attribute('aria-selected', 'true')
        search.press('Enter')
        expect(app.get_by_text('Lingua', exact=True).first).to_be_visible()
        editor.reload()
        expect(app.get_by_role('button', name='Impostazioni', exact=True).first).to_be_visible(timeout=60000)
        assert len(turns) == 1 and len(titles) <= 1
        editor.close()
        saved = json.loads((state / name / 'config.json').read_text())
        assert saved['name'] == name and Path(saved['workspace']).resolve() == workspace.resolve()
        assert saved['primary_agent'] == 'hermes' and not saved.get('extra_folders')
        run('delete', name)
        assert workspace.is_dir() and not (state / name).exists()
        print('Hermes Webapp kept the edited draft until Send and received one voice reply.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cli', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    check(args.cli.resolve(strict=True), args.output.resolve())

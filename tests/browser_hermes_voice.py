"""Test microphone input in a new Hermes Webapp from an installed Factory wheel."""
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
from threading import Thread
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from local_model_keys import model_server
from manager_geometry import assert_action_groups, assert_field_spacing, assert_page_width, settle_disclosures


@contextmanager
def speech_service():
    uploads = []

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
            if self.path != '/v1/models' or self.headers.get('Authorization'):
                return self.send_error(400)
            self.reply({'data': [{'id': 'fixture-asr', 'capabilities': {'transcription': True}}]})

        def do_POST(self):
            size = int(self.headers.get('Content-Length', 0))
            if self.path != '/v1/audio/transcriptions' or self.headers.get('Authorization') or not 0 < size < 10_000_000:
                return self.send_error(400)
            header = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
            form = BytesParser(policy=default).parsebytes(header + self.rfile.read(size))
            fields = {part.get_param('name', header='content-disposition'): part.get_payload(decode=True)
                      for part in form.iter_parts()}
            uploads.append((fields.get('model'), fields.get('language'), len(fields.get('file', b''))))
            self.reply({'text': 'Synthetic voice draft'})

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as service:
        thread = Thread(target=service.serve_forever)
        thread.start()
        try:
            yield service.server_port, uploads
        finally:
            service.shutdown()
            thread.join()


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
        port, uploads = stack.enter_context(speech_service())
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(args=['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'])
        stack.callback(browser.close)
        page = browser.new_page()
        page.context.grant_permissions(['microphone'])
        page.set_default_timeout(30000)
        page.goto(run('web', '--no-browser'))
        stack.callback(run, 'web', 'stop')
        page.get_by_role('button', name='New sandbox', exact=True).click()
        page.get_by_label('Sandbox name', exact=True).fill(name)
        page.locator('[data-field="workspace"] input').fill(str(workspace))
        page.locator('[data-field="primary_agent"] select').select_option('hermes')
        page.get_by_role('button', name='Continue to settings').click()
        page.get_by_label('Local model ports', exact=True).fill(str(chat.server_port))
        page.get_by_role('switch', name='Enable voice input in Hermes').check()
        page.get_by_label('Speech-to-text server port', exact=True).fill(str(port))
        page.get_by_role('button', name='Find speech models').click()
        page.get_by_role('radio', name='fixture-asr').check()
        page.get_by_label('Language (optional)', exact=True).fill('en')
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
        expect(page.get_by_text('fixture-asr', exact=True).first).to_be_visible()
        with page.expect_response(lambda response: response.url.endswith('/api/creation/apply')) as response:
            page.get_by_role('button', name='Create and start sandbox').click()
        assert response.value.ok
        job = response.value.json()['id']
        status = page.locator(f'[data-job-id="{job}"] .job-status')
        expect(status).to_have_attribute('data-status', re.compile('^(succeeded|failed|cancelled|uncertain)$'),
                                         timeout=900000)
        assert status.get_attribute('data-status') == 'succeeded'
        page.get_by_role('button', name='Sandboxes', exact=True).click()
        row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
        with page.expect_popup() as opened:
            row.get_by_role('button', name='Open', exact=True).click()
        editor = opened.value
        app = editor.frame_locator('#editor')
        app.get_by_role('button', name='Make it yours', exact=True).click(timeout=180000)
        app.get_by_role('button', name=re.compile('get to work', re.I)).click()
        app.get_by_role('button', name='Dictate', exact=True).click()
        stop = app.get_by_role('button', name='Turn off dictation', exact=True)
        expect(stop).to_be_visible()
        editor.wait_for_timeout(2000)  # Record two seconds of Chromium's synthetic audio.
        stop.click()
        expect(app.locator('textarea').first).to_have_value('Synthetic voice draft', timeout=30000)
        assert len(uploads) == 1 and uploads[0][:2] == (b'fixture-asr', b'en') and uploads[0][2] > 1000, uploads
        draft = app.locator('[contenteditable=true]:visible').first
        draft.press('End')
        draft.press_sequentially(' edited')
        expect(draft).to_have_text('Synthetic voice draft edited')
        assert not any(path == '/v1/chat/completions' for path, _ in chat.requests)
        editor.screenshot(path=output / 'hermes-draft.png')
        draft.press('Enter')
        expect(app.get_by_text('LOCAL_MODEL_KEY_OK_fixture-chat', exact=True).first).to_be_visible(timeout=90000)
        assert [key for path, key in chat.requests if path == '/v1/chat/completions'] == [None]
        editor.screenshot(path=output / 'hermes-sent.png')
        editor.close()
        saved = json.loads((state / name / 'config.json').read_text())
        assert saved['name'] == name and Path(saved['workspace']).resolve() == workspace.resolve()
        assert saved['primary_agent'] == 'hermes' and not saved.get('extra_folders')
        run('delete', name)
        assert workspace.is_dir() and not (state / name).exists()
        print('Hermes Webapp kept the edited draft until Send and received one reply.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cli', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    check(args.cli.resolve(strict=True), args.output.resolve())

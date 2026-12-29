"""Verify Hermes Mobile with an installed Factory and a disposable Hermes home."""
import argparse
import asyncio
import base64
import hashlib
from urllib.parse import parse_qs, urlencode, urlsplit
from contextlib import contextmanager
import ssl
from threading import Thread
from contextlib import ExitStack
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import secrets
import socket
import shutil
import time
import subprocess
import tempfile
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from local_model_keys import model_server
from manager_geometry import assert_action_groups, assert_field_spacing, assert_page_width, settle_disclosures


@contextmanager
def local_https(root, port):
    """Terminate TLS only on loopback. Keep the public Host for the gateway."""
    cert, key = root / 'cert.pem', root / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=factory.example.test', '-keyout', str(key), '-out', str(cert)],
                   check=True, stderr=subprocess.DEVNULL)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)

    async def pump(reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except (OSError, ConnectionError):
            pass
        finally:
            writer.close()

    async def handle(reader, writer):
        upstream, output = await asyncio.open_connection('127.0.0.1', port)
        await asyncio.gather(pump(reader, output), pump(upstream, writer))

    loop = asyncio.new_event_loop()
    server = loop.run_until_complete(asyncio.start_server(handle, '127.0.0.1', 0, ssl=context))
    thread = Thread(target=loop.run_forever)
    thread.start()
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join()
        server.close()
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(server.wait_closed())
        loop.close()


def bounds(page, output, label, control):
    for width in (390, 834, 1440):
        page.set_viewport_size({'width': width, 'height': 850})
        control.scroll_into_view_if_needed()
        settle_disclosures(page)
        assert_page_width(page)
        assert_action_groups(page)
        assert_field_spacing(page)
        assert control.evaluate("""field => {
            const r = field.getBoundingClientRect();
            return r.width > 0 && r.height > 0 && r.left >= 0 && r.right <= innerWidth &&
                document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === field;
        }""")
        page.screenshot(path=output / f'{label}-{width}.png')


def closed(port):
    with socket.socket() as sock:
        assert sock.connect_ex(('127.0.0.1', port)) != 0


def native_sign_in(port, secret, clip=None):
    """Use Hermes' native client grant. Keep the synthetic tokens in memory."""
    def call(path, expected, body=None, cookie='', token=''):
        headers = {'Host': 'factory.example.test', 'X-Forwarded-Proto': 'https',
                   'X-Forwarded-Host': 'factory.example.test'}
        if cookie:
            headers.update(Cookie=cookie, Origin='https://factory.example.test')
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if body is not None:
            headers['Content-Type'] = 'application/json'
        client = HTTPConnection('127.0.0.1', port, timeout=30)
        try:
            client.request('GET' if body is None else 'POST', path, headers=headers,
                           body=json.dumps(body) if body is not None else None)
            reply = client.getresponse()
            assert reply.status == expected, (path.split('?')[0], reply.status)
            if expected == 302:
                return '; '.join(value.split(';')[0] for name, value in reply.getheaders() if name.lower() == 'set-cookie')
            return json.loads(reply.read())
        finally:
            client.close()

    provider, = call('/api/auth/providers', 200)['providers']
    assert provider['supports_password']
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    state = secrets.token_urlsafe(24)
    query = urlencode(dict(code_challenge=challenge, code_challenge_method='S256', state=state,
                           redirect_uri='http://127.0.0.1:49152/callback', provider=provider['name']))
    cookie = call('/auth/native/authorize?' + query, 302)
    assert cookie
    response = call('/auth/password-login', 200, dict(username='fixture', password=secret,
                                                       provider=provider['name']), cookie=cookie)
    params = parse_qs(urlsplit(response['next']).query)
    assert params['state'] == [state]
    grant = {'code': params['code'][0], 'code_verifier': verifier}
    token = call('/auth/native/token', 200, grant)['access_token']
    call('/api/sessions', 200, token=token)
    if clip:
        for mime in ('audio/aac', 'audio/mp4'):
            data_url = f'data:{mime};base64,' + base64.b64encode(clip).decode()
            result = call('/api/audio/transcribe', 200, {'data_url': data_url, 'mime_type': mime}, token=token)
            assert result['transcript'] == 'Synthetic voice draft'
    call('/auth/native/token', 400, grant)
    print('Native app sign-in, session access and single-use grant verified', flush=True)
    return call('/api/webapp/socket-ticket?socket=gateway', 200, {}, token=token)['ticket']


def voice_note(rpc, chat, clip, uploads):
    """Submit the Android fallback twice. Only one turn may reach ASR."""
    session = rpc('session.create', request_id=uuid4().hex, source='gui', client={'kind': 'mobile', 'name': 'mobile'})
    sid = session['session_id']
    upload = rpc('file.attach', session_id=sid, name=f'voice-message-{uuid4()}.m4a',
                 data_url='data:audio/mp4;base64,' + base64.b64encode(clip).decode())
    path = upload['path']
    text = (f'Listen to this voice message and respond to it.\nMEDIA:{path}\n@file:{path}\n\n'
            '[voice message could not be transcribed automatically; the audio is attached above]')
    submission = uuid4().hex
    requests = []
    chat.observe_chat = requests.append
    for _ in range(2):
        rpc('prompt.submit', session_id=sid, submission_id=submission, text=text)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        snapshot = rpc('session.resume', session_id=sid, display_projection=True)
        if not snapshot['pending'] and not snapshot['running'] and len(snapshot['messages']) >= 2:
            break
        time.sleep(.25)
    else:
        raise TimeoutError('Mobile recording did not complete')
    assert [row['role'] for row in snapshot['messages']] == ['user', 'assistant']
    assert len(uploads) == 1 and uploads[0][0] == b'qwen3-asr-fixture'
    transcript = 'Synthetic voice draft'
    visible = snapshot['messages'][0]['content']
    assert transcript in visible and path in visible and 'attached above' not in visible
    sent = next(req['messages'][-1]['content'] for req in requests if transcript in str(req['messages'][-1]))
    assert 'Attached Context' not in sent and 'attached above' not in sent and sent.count(transcript) == 1
    print('Mobile M4A reached local ASR once and delivered the transcript without file instructions', flush=True)


def silent_m4a(container):
    # Use the same AAC codec that ships in the Hermes image.
    return subprocess.check_output(['podman', 'exec', container, '/opt/hermes/.venv/bin/python', '-c', """
import av, io, sys
output = io.BytesIO()
with av.open(output, 'w', format='mp4') as f:
    stream = f.add_stream('aac', rate=44100)
    stream.layout = 'mono'
    frame = av.AudioFrame(format='s16', layout='mono', samples=22050)
    frame.sample_rate = 44100
    frame.planes[0].update(bytes(frame.planes[0].buffer_size))
    for packet in stream.encode(frame) + stream.encode():
        f.mux(packet)
sys.stdout.buffer.write(output.getvalue())
"""])


def mobile_image(port, ticket, jpeg, chat, change_network=None, *, resume=None, recording=None):
    """Replay the mobile file chip and inspect the actual chat-completions request."""
    from websockets.sync.client import connect

    requests = []
    chat.observe_chat = requests.append
    address = 'ws://factory.example.test/api/ws?' + urlencode({'ticket': ticket})
    with socket.create_connection(('127.0.0.1', port), timeout=30) as sock, connect(
            address, sock=sock, origin='https://factory.example.test', proxy=None) as ws:
        def rpc(method, **params):
            rid = uuid4().hex
            ws.send(json.dumps(dict(jsonrpc='2.0', id=rid, method=method, params=params)))
            while True:
                answer = json.loads(ws.recv(timeout=90))
                if answer.get('id') == rid:
                    assert 'result' in answer, method
                    return answer['result']

        client = {'name': 'mobile', 'kind': 'mobile'}
        rpc('client.capabilities', client=client)
        if resume:
            sid, prefix = resume
            prompts = [(4, 'Hello after restart.')]
        else:
            session = rpc('session.create', request_id=uuid4().hex, source='gui', client=client)
            sid, prefix = session['session_id'], []
            prompts = enumerate(('Say hello.', 'Describe the uploaded test image.',
                                 'Describe this new image.', 'Repeat the image description.'))
        section = 'You are Hermes in a Factory sandbox.'
        notice = 'Sandbox update: current Factory settings. ['
        if resume:
            snapshot = rpc('session.resume', session_id=sid, display_projection=True)
            assert all('@image:' in snapshot['messages'][j]['content'] for j in (2, 4))
        for i, prompt in prompts:
            if i == 2:
                change_network()
            text = prompt
            if i in (1, 2):
                name = f'Camera sample {i:02}.jpg'
                upload = rpc('file.attach', session_id=sid, name=name, data_url=jpeg)
                assert name in upload['ref_text']
                text = upload['ref_text'] + '\n' + prompt
            requests.clear()
            rpc('prompt.submit', session_id=sid, submission_id=uuid4().hex, text=text)
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                current = rpc('session.resume', session_id=sid, display_projection=True)
                rows = current['messages']
                if len(rows) >= 2 * (i + 1) and not current['pending'] and not current['running']:
                    break
                time.sleep(.25)
            else:
                raise TimeoutError('Mobile turn did not complete')
            assert [m['role'] for m in rows] == ['user', 'assistant'] * (i + 1)
            assert all(section not in m['content'] and notice not in m['content'] for m in rows)
            visible = rows[-2]['content']
            if i in (1, 2):
                # file.attach accepts the original name above. Hermes then stages a
                # unique private filename, addressed by the uploaded bytes' digest.
                digest = hashlib.sha256(base64.b64decode(jpeg.split(',', 1)[1])).hexdigest()
                assert visible.startswith(prompt + '\n@image:') and visible.endswith('.jpg'), repr(visible[:80])
                assert '/native-inputs/' + digest + '/' in visible
                assert current['display_messages'][-2]['text'] == visible
                assert '[screenshot]' not in visible and '[Image attached' not in visible
            else:
                assert visible == prompt
            messages = next(r['messages'] for r in requests if r['messages'][-1]['role'] == 'user'
                            and prompt in str(r['messages'][-1]['content']) and section in str(r['messages'][0]))
            assert messages[0]['role'] == 'system' and str(messages).count(section) == 1
            assert str(messages).count('Never offer a loopback link') == 1
            assert 'If desktop_preview is available' in str(messages[0])
            assert messages[:len(prefix)] == prefix, 'Previously sent messages changed'
            assert str(messages).count(notice) == int(i >= 2)
            assert ('changed.invalid:443' in str(messages[-1])) == (i == 2), (i, str(messages[-1])[-360:])
            if i in (1, 2):
                parts = messages[-1]['content']
                assert 'binary file, not inlined' not in str(parts)
                assert any(p.get('type') == 'image_url' and
                           p['image_url']['url'].startswith('data:image/jpeg;base64,') for p in parts)
            prefix = messages
        print('Mobile JPEG with spaces reached the selected model inline, prefix and updates verified',
              'after restart' if resume else 'during live session', flush=True)
        if recording:
            previous = chat.observe_chat
            try:
                voice_note(rpc, chat, *recording)
            finally:
                chat.observe_chat = previous
        return sid, prefix


def check(cli, output):
    name = 'hermes-mobile-' + uuid4().hex[:10]
    output.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        root = Path(tempfile.mkdtemp(prefix=name + '-'))
        print(f'Fixture {name} in {root}', flush=True)
        state = root / 'state'
        workspace = root / 'workspace'
        workspace.mkdir()
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'packages'))
        env.pop('PYTHONPATH', None)

        def run(*args):
            return subprocess.check_output([str(cli), '--state-dir', str(state), *args],
                                           cwd=root, env=env, text=True, start_new_session=True).strip()

        def cleanup():
            config = state / name / 'config.json'
            if config.exists():
                saved = json.loads(config.read_text())
                assert saved['name'] == name and Path(saved['workspace']).resolve() == workspace.resolve()
                assert saved['primary_agent'] == 'hermes' and not saved.get('extra_folders')
                deadline = time.monotonic() + 120
                while True:
                    proc = subprocess.run([str(cli), '--state-dir', str(state), 'delete', name],
                                          cwd=root, env=env, capture_output=True, text=True, start_new_session=True)
                    if proc.returncode == 0:
                        break
                    if 'another Factory operation' not in proc.stderr or time.monotonic() >= deadline:
                        raise RuntimeError(proc.stderr)
                    time.sleep(.5)
            if not (state / name).exists():
                shutil.rmtree(root)

        from browser_hermes_voice import speech_service
        speech_port, uploads, _, _ = stack.enter_context(speech_service())
        chat = stack.enter_context(model_server('fixture-chat', None, vision=True))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        https_port = stack.enter_context(local_https(root, port))
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(args=[
            f'--host-resolver-rules=MAP factory.example.test:443 127.0.0.1:{https_port}', '--no-proxy-server'])
        stack.callback(browser.close)
        page = browser.new_page(ignore_https_errors=True)
        stack.callback(cleanup)
        manager = stack.enter_context(ExitStack())

        def open_manager():
            url = run('web', '--no-browser')
            manager.callback(run, 'web', 'stop')
            page.goto(url)
            manager.callback(page.goto, 'about:blank')

        open_manager()
        page.get_by_role('button', name='New sandbox', exact=True).click()
        page.get_by_role('button', name='Expert', exact=True).click()
        page.get_by_label('Sandbox name', exact=True).fill(name)
        page.locator('[data-field="workspace"] input').fill(str(workspace))
        page.locator('[data-field="primary_agent"] select').select_option('hermes')
        page.get_by_role('button', name='Continue to settings').click()
        page.get_by_label('Local model ports', exact=True).fill(str(chat.server_port))
        network = page.locator('details[data-category-id="network-settings"] > summary')
        network.press('Enter')
        page.get_by_role('switch', name='Enable voice input in Hermes').check()
        page.get_by_label('Speech-to-text server port', exact=True).fill(str(speech_port))
        page.get_by_role('button', name='Find speech models').click()
        page.get_by_role('radio', name='qwen3-asr-fixture').check()
        network.press('Enter')
        editor = page.locator('details[data-category-id="editor-settings"] > summary')
        editor.press('Enter')
        enabled = page.get_by_role('switch', name='Enable Hermes Mobile')
        expect(enabled).not_to_be_checked()
        enabled.press('Space')
        field = page.get_by_label('Localhost port', exact=True)
        expect(field).to_have_value('9120')
        field.fill('65536')
        review = page.get_by_role('button', name='Review sandbox', exact=True)
        review.click()
        expect(page.get_by_text(re.compile('Enter a Hermes Mobile port')).first).to_be_visible()
        field.fill(str(port))
        editor.press('Enter')
        editor.press('Enter')
        expect(field).to_have_value(str(port))
        bounds(page, output, 'create', field)
        review.click()
        expect(page.get_by_text(f'127.0.0.1:{port}', exact=True).first).to_be_visible()

        def apply(label, endpoint):
            with page.expect_response(lambda response: response.url.endswith(endpoint)) as response:
                page.get_by_role('button', name=label, exact=True).click()
            assert response.value.ok
            job = response.value.json()['id']
            status = page.locator(f'[data-job-id="{job}"] .job-status')
            expect(status).to_have_attribute('data-status', re.compile('^(succeeded|failed|cancelled|uncertain)$'),
                                             timeout=900000)
            assert status.get_attribute('data-status') == 'succeeded'

        apply('Create and start sandbox', '/api/creation/apply')
        # Complete Expert setup before registering the mobile gateway.
        page.get_by_role('button', name='Sandboxes', exact=True).click()
        row = page.get_by_role('row').filter(has=page.get_by_text(name, exact=True))
        row.get_by_role('button', name='Choose a model', exact=True).click(timeout=90000)
        page.get_by_role('radio', name=re.compile('fixture-chat')).check(timeout=90000)
        page.get_by_role('button', name='Review model choice').click()
        apply('Apply model operation', '/models/apply')
        # End inventory polling before the CLI takes lifecycle ownership.
        manager.close()
        saved = state / name / 'editor.json'
        assert json.loads(saved.read_text())['hermes_mobile_port'] == str(port)
        closed(port)
        print('Private gateway pending registration', flush=True)
        assert not (state / name / 'browser-editor-runtime.json').exists()
        # Provision a disposable interactive login without a real OAuth account.
        secret = secrets.token_urlsafe(32)
        hermes = ['podman', 'exec', '-i', 'pi-sandbox-factory-' + name, 'hermes']
        subprocess.run([*hermes, 'webapp', 'password', '--username', 'fixture', '--password-stdin'],
                       input=secret + '\n', text=True, check=True, stdout=subprocess.DEVNULL)
        for key, value in (('webapp.enabled', 'true'), ('webapp.public_url', 'https://factory.example.test')):
            subprocess.run([*hermes, 'config', 'set', key, value], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, check=True)
        run('up', name)

        def sessions(expected, **headers):
            client = HTTPConnection('127.0.0.1', port, timeout=30)
            try:
                client.request('GET', '/api/sessions', headers={'Host': 'factory.example.test',
                               'X-Forwarded-Proto': 'https', **headers})
                assert client.getresponse().status == expected
            finally:
                client.close()

        sessions(401)
        sessions(403, Host='other.example.test')
        sessions(403, Origin='https://wrong.example.test')
        clip = silent_m4a('pi-sandbox-factory-' + name)
        ticket = native_sign_in(port, secret, clip)
        assert len(uploads) == 2
        uploads.clear()
        jpeg = page.evaluate("() => document.createElement('canvas').toDataURL('image/jpeg')")
        rules = root / 'changed.txt'
        rules.write_text((state / name / 'allowlist.txt').read_text() + '\nchanged.invalid:443\n')
        resume = mobile_image(port, ticket, jpeg, chat, lambda: run('network', name, '--allowlist', str(rules)),
                              recording=(clip, uploads))
        run('browser-editor', name, '--stop')
        closed(port)
        run('up', name)
        sessions(401)
        run('down', name)
        closed(port)
        run('up', name)
        sessions(401)
        mobile_image(port, native_sign_in(port, secret), jpeg, chat, resume=resume)
        assert secret not in saved.read_text()
        print('Denied anonymous session access, wrong Host and Origin', flush=True)
        open_manager()
        page.get_by_role('button', name='Sandboxes', exact=True).click()
        with page.expect_popup() as opened:
            row.get_by_role('button', name='Open', exact=True).click()
        shell = opened.value
        link = shell.get_by_role('link', name='Open https://factory.example.test in a new tab', exact=True)
        expect(link).to_be_visible(timeout=120000)
        expect(link).to_have_attribute('href', 'https://factory.example.test')
        bounds(shell, output, 'login', link)
        with shell.expect_popup() as signed_in:
            link.click()
        login = signed_in.value
        login.locator('input[name=username]').fill('fixture')
        login.locator('input[name=password]').fill(secret)
        with login.expect_response(lambda response: response.url.endswith('/auth/password-login')) as auth:
            login.get_by_role('button', name='Sign in', exact=True).click()
        assert auth.value.status == 200
        login.wait_for_url('https://factory.example.test/')
        assert login.evaluate("async () => (await fetch('/api/sessions')).status") == 200
        login.close()
        shell.close()
        print('Signed in through the browser and verified authenticated session access', flush=True)
        row.get_by_role('button', name='Settings', exact=True).click()
        page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Editor').click()
        page.get_by_text('Hermes Mobile', exact=True).first.click()
        expect(field).to_have_value(str(port))
        bounds(page, output, 'settings', field)
        enabled.press('Space')
        page.get_by_role('button', name='Review all changes', exact=True).click()
        apply('Apply all changes', '/apply')
        assert not json.loads(saved.read_text())['hermes_mobile']
        closed(port)
        page.get_by_role('button', name='Sandboxes', exact=True).click()
        with page.expect_popup() as reopened:
            row.get_by_role('button', name='Open', exact=True).click()
        expect(reopened.value.frame_locator('#editor').get_by_role('button', name='Make it yours',
               exact=True)).to_be_visible(timeout=120000)
        closed(port)
        reopened.value.close()
        manager.close()
        run('browser-editor', name, '--stop')
        print('Settings revocation closed the port and restored the private Webapp')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cli', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    check(args.cli.resolve(strict=True), args.output.resolve())

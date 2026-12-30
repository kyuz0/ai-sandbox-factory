"""Exercise the shipped FrostPi webview and shared Pi tools in a disposable Factory container."""
import argparse
import base64
from contextlib import ExitStack
import hashlib
import json
import shutil
import os
from pathlib import Path
import re
from queue import Queue, Empty
import selectors
import socket
import subprocess
import sys
import tempfile
import time
from threading import Thread
import uuid

from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
DEV = REPO / 'ai_sandbox_factory/containers/dev'
EDITOR = DEV.parent / 'editor'
APPROVAL_LABELS = {
    'automatic': 'Auto (non-interactive)', 'assisted': 'Auto (interactive)',
    'manual': 'Manual approval (ask me)', 'off': 'YOLO (no approvals)',
}
sys.path.insert(0, str(REPO))
from knowledge_documents import write_documents
from browser_frostpi_chat import new_session as new_ready_session
from ai_sandbox_factory import browser_editor, connector_settings, folders, host_platform, inference, prompt_library, runtime_context, sandbox


def start_editor_relay(container, address, host_socket, log):
    if not host_platform.is_mac():
        return subprocess.Popen(['socat', f'TCP-LISTEN:{address.split(":")[-1]},bind=127.0.0.1,reuseaddr,fork',
                                 'UNIX-CONNECT:' + str(host_socket)])
    # Unix sockets inside Podman Machine are reached through the production
    # container connector, rather than through the Mac's shared filesystem.
    script = f'import sys; sys.path.insert(0, {str(REPO)!r})\n' + '''
import asyncio,signal
from ai_sandbox_factory.browser_editor import Relay
async def main():
    relay=Relay(sys.argv[1]);relay.host=sys.argv[2]
    loop=asyncio.get_running_loop();task=asyncio.current_task()
    for signum in (signal.SIGTERM,signal.SIGINT):loop.add_signal_handler(signum,task.cancel)
    host,port=relay.host.rsplit(':',1)
    server=await asyncio.start_server(relay.handle,host,int(port),limit=16384)
    try:
        print('ready',flush=True)
        async with server:await server.serve_forever()
    finally:await relay.close()
try:asyncio.run(main())
except asyncio.CancelledError:pass
'''
    process = subprocess.Popen([sys.executable, '-I', '-u', '-c', script, container, address],
                               stdout=subprocess.PIPE, stderr=log, text=True)
    try:
        with selectors.DefaultSelector() as ready:
            ready.register(process.stdout, selectors.EVENT_READ)
            assert ready.select(90) and process.stdout.readline() == 'ready\n', 'Mac editor relay did not become ready'
    except BaseException:
        process.terminate()
        process.wait(timeout=20)
        process.stdout.close()
        raise
    return process


def check_external_link(page, frame, send, workspace, output):
    destination = '/docs/guide?view=full&section=show-the-complete-query-in-the-editor-dialog&topic=links#details'
    untrusted = 'http://127.0.0.2:19382' + destination
    # code-server ships this gallery origin in its trusted domains. The browser
    # serves the fixture path locally, including the newly opened tab's request.
    trusted = 'https://open-vsx.org/factory-link-fixture' + destination
    fixture_routes = re.compile(r'^(?:http://127\.0\.0\.2:19382/|https://open-vsx\.org/factory-link-fixture/)')
    context = page.context
    original_pages = context.pages
    editor_url = page.url
    opened_tabs = []
    visits = []
    expected_visits = []
    context.grant_permissions(['clipboard-read', 'clipboard-write'], origin=page.evaluate('location.origin'))
    local_image = workspace / 'local-reference.png'
    local_image.write_bytes(base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='))

    def serve_fixture(route):
        visits.append(route.request.url)
        route.fulfill(body='<!doctype html><title>Link fixture</title><link rel="icon" href="data:,"><h1>Link fixture</h1>',
                      content_type='text/html')

    dialog = page.get_by_role('dialog').filter(has_text='Open this link in your browser?')
    trusted_domains = page.get_by_role('dialog').filter(
        has_text='Do you want code-server to open the external website?')

    def assert_no_navigation():
        assert page.url == editor_url and context.pages == original_pages, [p.url for p in context.pages]
        assert visits == expected_visits, visits
        assert len(opened_tabs) == len(expected_visits), [p.url for p in opened_tabs]

    def expect_one_tab(activate, url):
        with context.expect_page() as opened:
            activate()
        tab = opened.value
        expect(tab.get_by_role('heading', name='Link fixture')).to_be_visible()
        expect(tab).to_have_url(url)
        # The browser keeps the fragment locally when requesting the document.
        expected_visits.append(url.partition('#')[0])
        assert visits == expected_visits, visits
        assert context.pages == [*original_pages, tab]
        expect(dialog).not_to_be_visible()
        expect(trusted_domains).not_to_be_visible()
        tab.close()
        assert_no_navigation()

    # The host replies to every Markdown image load, including failures.
    # Observe those replies in the shipped webview while an actual Pi turn runs.
    monitor = frame.evaluate_handle("""() => {
        const messages = [];
        function observe({data}) {
            if (data?.type === 'promptResult' || data?.type === 'markdownImageResult') messages.push(data.type);
        }
        window.addEventListener('message', observe);
        return {messages, stop: () => window.removeEventListener('message', observe)};
    }""")
    def record_tab(tab):
        opened_tabs.append(tab)

    context.on('page', record_tab)
    context.route(fixture_routes, serve_fixture)
    try:
        send('Factory link fixture')
        remote = frame.locator('.markdown-image').filter(has_text='Remote image fixture')
        local = frame.locator('.markdown-image').filter(has_text='Local image fixture')
        for reference, label in ((remote, 'Remote image blocked · 127.0.0.2'),
                                 (local, 'Ask Pi to read this image to preview it.')):
            reference.scroll_into_view_if_needed(timeout=25000)
            expect(reference.get_by_text(label, exact=True)).to_be_visible()
            expect(reference.locator('img, a[href], button, [role="button"]')).to_have_count(0)

        link = frame.get_by_role('link', name='Trusted link fixture', exact=True)
        page.evaluate('navigator.clipboard.writeText("FACTORY CLIPBOARD SENTINEL")')
        link.click(button='right')
        copy = page.get_by_role('menuitem', name='Copy Link Address', exact=True)
        expect(copy).to_be_visible()
        # VS Code starts handling menu mouse-up events 100 ms after opening.
        copy.click(delay=150)
        expect(copy).not_to_be_visible()
        page.wait_for_function('expected => navigator.clipboard.readText().then(text => text === expected)', arg=trusted)
        expect(dialog).not_to_be_visible()
        expect(trusted_domains).not_to_be_visible()
        assert_no_navigation()

        assert link.get_attribute('href') is None
        link.click(button='middle')
        blocked = frame.get_by_text('Unsupported link fixture', exact=True)
        assert blocked.get_attribute('href') is None
        blocked.click()
        expect(dialog).not_to_be_visible()
        expect(trusted_domains).not_to_be_visible()
        assert_no_navigation()

        expect_one_tab(link.click, trusted)
        expect_one_tab(lambda: link.press('Enter'), trusted)

        link = frame.get_by_role('link', name='Untrusted link fixture', exact=True)
        for accept in (False, True):
            link.click(modifiers=[] if accept else ['Control'])
            expect(trusted_domains).to_be_visible()
            expect(trusted_domains.get_by_text(untrusted, exact=True)).to_be_visible()
            expect(dialog).not_to_be_visible()
            assert_no_navigation()
            if accept:
                expect_one_tab(trusted_domains.get_by_role('button', name='Open', exact=True).click, untrusted)
            else:
                page.screenshot(path=str(output / 'untrusted-link-confirmation.png'))
                trusted_domains.get_by_role('button', name='Cancel', exact=True).click()
                expect(trusted_domains).not_to_be_visible()
                assert_no_navigation()
        messages = monitor.evaluate('monitor => monitor.messages')
        assert 'promptResult' in messages and 'markdownImageResult' not in messages, messages
    finally:
        monitor.evaluate('monitor => monitor.stop()')
        monitor.dispose()
        context.unroute(fixture_routes, serve_fixture)
        context.remove_listener('page', record_tab)
    print('PASS FrostPi kept both Markdown image references inert, copied the full link, '
          'and opened one tab per trusted link or approved untrusted link.')


def check_cli_goal(name, session, usage, output):
    with subprocess.Popen(['podman', 'exec', '-i', name, 'pi', '--mode', 'rpc', '--session', session],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as pi:
        events = Queue()

        def read_events():
            for line in pi.stdout:
                events.put(json.loads(line))

        Thread(target=read_events, daemon=True).start()

        def send(message):
            pi.stdin.write(json.dumps(message) + '\n')
            pi.stdin.flush()

        send({'type': 'prompt', 'id': 'goal-status', 'message': '/goal status'})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            event = events.get(timeout=max(0, deadline - time.monotonic()))
            assert event.get('type') != 'agent_start', 'Opening a paused goal started a model turn'
            body = event.get('message', '')
            if event.get('method') == 'notify' and isinstance(body, str) and 'Revised Factory objective' in body and 'paused' in body.lower():
                assert usage in body, body
                (output / 'cli-goal.txt').write_text(body + '\n')
                break
        else:
            raise AssertionError('Pi CLI did not report the paused FrostPi goal')

        send({'type': 'prompt', 'id': 'goal-resume', 'message': '/goal resume'})
        deadline = time.monotonic() + 45
        finished = False
        while time.monotonic() < deadline:
            event = events.get(timeout=max(0, deadline - time.monotonic()))
            if event.get('type') == 'tool_execution_end' and event.get('toolName') == 'goal_update':
                assert not event.get('isError') and 'Goal complete.' in json.dumps(event), event
                finished = True
            if event.get('type') == 'agent_settled' and finished:
                break
        assert finished, 'Resuming the revised goal did not complete it'
        send({'type': 'prompt', 'id': 'goal-status-after-resume', 'message': '/goal status'})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            event = events.get(timeout=max(0, deadline - time.monotonic()))
            body = event.get('message', '')
            if event.get('method') == 'notify' and isinstance(body, str) and 'Revised Factory objective' in body:
                assert re.search(r'Goal:\s+complete', body), body
                (output / 'cli-goal-complete.txt').write_text(body + '\n')
                break
        else:
            raise AssertionError('Pi CLI did not retain the completed goal')
        pi.stdin.close()
        assert pi.wait(timeout=15) == 0


def check_chat_workflows(page, frame, composer, send, inside, output):
    expect(frame.get_by_role('button', name='Files', exact=True)).to_have_count(0)
    def reply(text):
        frame.get_by_text('CHAT REPLY ' + text, exact=True).wait_for(timeout=25000)
        frame.get_by_role('button', name='Send to Pi', exact=True).wait_for(timeout=15000)

    def permissions(phase):
        send('Factory session permissions ' + phase)
        deny = frame.get_by_role('button', name='Deny', exact=True)
        deny.wait_for(timeout=30000)
        expect(frame.get_by_text('SESSION_PERMISSION_DENY_' + phase, exact=False).first).to_be_visible()
        deny.click()
        frame.get_by_text('SESSION PERMISSIONS ' + phase + ' VERIFIED', exact=True).wait_for(timeout=30000)
        inside('test', '!', '-e', '/workspace/session-denied-' + phase)
        trace = inside('cat', '/tmp/fixture.log')
        assert 'SESSION PERMISSION REVIEW allow printf SESSION_PERMISSION_ALLOW_' + phase in trace
        assert 'SESSION PERMISSION REVIEW deny printf SESSION_PERMISSION_DENY_' + phase in trace

    def sessions():
        paths = inside('find', '/home/node/.pi/agent/sessions', '-type', 'f', '-name', '*.jsonl').splitlines()
        return {path: inside('cat', path) for path in paths}

    send('Factory chat original')
    reply('original')
    send('Factory chat original leaf')
    reply('original leaf')
    original = next(iter(sessions()))
    message = frame.locator('article').filter(has_text='Factory chat original leaf').first
    message.hover()
    message.get_by_role('button', name='Branch from this prompt in the same session').click()
    page.locator('.quick-input-list .monaco-list-row').filter(has_text='No summary').first.click()
    frame.get_by_text('CHAT REPLY original leaf', exact=True).wait_for(state='hidden', timeout=15000)
    send('Factory chat branch')
    reply('branch')
    assert list(sessions()) == [original]
    frame.get_by_role('button', name=re.compile('Switch conversation branch')).last.click()
    page.locator('.quick-input-list .monaco-list-row').filter(has_text='Factory chat original leaf').last.click()
    page.locator('.quick-input-list .monaco-list-row').filter(has_text='No summary').first.click()
    reply('original leaf')
    assert not frame.get_by_text('CHAT REPLY branch', exact=True).count()

    message.hover()
    message.get_by_role('button', name='Fork session from this message').click()
    frame.get_by_text('CHAT REPLY original leaf', exact=True).wait_for(state='hidden', timeout=15000)
    send('Factory chat fork')
    reply('fork')
    histories = sessions()
    assert len(histories) == 2, list(histories)
    assert 'CHAT REPLY fork' not in histories[original]
    assert 'CHAT REPLY fork' in next(history for path, history in histories.items() if path != original)
    permissions('FORK')
    assert 'SESSION PERMISSIONS FORK VERIFIED' not in sessions()[original]
    page.screenshot(path=str(output / 'fork.png'))

    send('Factory chat steering initial')
    frame.get_by_role('button', name='Stop response', exact=True).wait_for()
    composer.fill('Factory chat steer')
    frame.get_by_role('button', name='Choose streaming delivery').click()
    frame.get_by_role('option', name=re.compile('Steer')).click()
    frame.get_by_role('button', name='Send as Steer').click()
    reply('steer')

    frame.locator('button.session-heading').click()
    session_list = frame.get_by_role('listbox', name='Open sessions', exact=True)
    session_list.get_by_role('option', selected=False).click(timeout=15000)
    frame.get_by_text('CHAT REPLY fork', exact=True).wait_for(state='hidden', timeout=15000)
    reply('original')
    permissions('RESUMED')
    send('Factory chat original continued')
    reply('original continued')
    assert 'CHAT REPLY original continued' in sessions()[original]
    print('PASS Same-session branch and restore, separate fork, steering and independent continuation; reviewed allow/deny after fork and resume.')


def check_session_naming(page, frame, send, inside, output):
    title = frame.locator('button.session-heading .session-title')

    def expect_title(name):
        title.filter(has_text=re.compile('^' + re.escape(name) + '$')).wait_for(timeout=18000)

    def new_session():
        new_ready_session(frame)

    def expect_pi_name(name):
        files = inside('find', '/home/node/.pi/agent/sessions', '-name', '*.jsonl').splitlines()
        for path in files:
            entries = [json.loads(line) for line in inside('cat', path).splitlines()]
            names = [entry['name'] for entry in entries if entry['type'] == 'session_info']
            if names and names[-1] == name:
                messages = inside('pi', '--mode', 'rpc', '--session', path,
                                  input='{"id":"name-check","type":"get_state"}\n').splitlines()
                reply = next(json.loads(line) for line in messages if '"name-check"' in line)
                assert reply['success'] and reply['data']['sessionName'] == name, reply
                return
        raise AssertionError('No saved Pi session with name ' + name)

    send('Fix the sign-in errors in the authentication flow.')
    frame.get_by_text('FACTORY FIXTURE READY', exact=True).wait_for()
    expect_title('Fix sign-in errors')
    expect_pi_name('Fix sign-in errors')
    page.screenshot(path=str(output / 'generated-name.png'))
    send('Check the same session again.')
    frame.get_by_text('FACTORY FIXTURE READY', exact=True).last.wait_for()
    expect_title('Fix sign-in errors')
    new_session()
    send('Investigate the failing checkout request when the payment gateway responds slowly.')
    fallback = 'Investigate the failing checkout request when'
    expect_title(fallback)
    expect_pi_name(fallback)
    page.screenshot(path=str(output / 'fallback-name.png'))

    new_session()
    frame.get_by_role('button', name='Session actions', exact=True).click()
    frame.locator('button').filter(has_text=re.compile(r'^\s*Rename\s*$')).click()
    name_input = frame.get_by_role('textbox', name='Session name')
    name_input.fill('My checkout notes')
    name_input.press('Enter')
    expect_title('My checkout notes')
    send('Check the checkout notes.')
    frame.get_by_text('FACTORY FIXTURE READY', exact=True).wait_for()
    expect_pi_name('My checkout notes')
    # A saved override changes only the specified field, including after a failed title.
    config = '/home/node/.pi/agent/session-naming'
    inside('mkdir', '-p', config)
    inside('tee', config + '/config.json', input=json.dumps({'thinkingLevel': 'high'}))
    new_session()
    send('Fix the sign-in errors in the authentication flow.')
    expect_title('Fix sign-in errors')
    requests = [line for line in inside('cat', '/tmp/fixture.log').splitlines() if line.startswith('TITLE REQUEST')]
    assert requests == ['TITLE REQUEST 128 false', 'TITLE REQUEST 128 false', 'TITLE REQUEST 128 true'], requests
    print('PASS Generated, fallback and manual names appear in FrostPi and persist in Pi sessions.')


def check_tool_images(page, frame, send, inside, output):
    prompts = {'read': 'Read the Factory image fixture.', 'browser': 'Capture the Factory browser fixture.'}
    receipt = frame.get_by_text('FACTORY TOOL IMAGE REACHED MODEL', exact=True)
    previews = frame.locator('.image-preview img')
    lightbox = frame.locator('.image-lightbox img')
    # The webview CSP allows blob: for images but forbids fetch(blobUrl). Observe the
    # exact Blob passed to the browser and keep only its digest until the URL is revoked.
    blobs = frame.evaluate_handle("""() => {
        const active = new Map();
        const create = URL.createObjectURL.bind(URL);
        const revoke = URL.revokeObjectURL.bind(URL);
        URL.createObjectURL = blob => {
            const url = create(blob);
            if (blob.type?.startsWith('image/')) {
                active.set(url, blob.arrayBuffer().then(bytes => crypto.subtle.digest('SHA-256', bytes))
                    .then(hash => Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('')));
            }
            return url;
        };
        URL.revokeObjectURL = url => { revoke(url); active.delete(url); };
        return active;
    }""")

    for index, prompt in enumerate(prompts.values()):
        send(prompt)
        receipt.nth(index).wait_for(timeout=60000)
        frame.get_by_role('button', name='Send to Pi', exact=True).wait_for(timeout=15000)
    logs = inside('cat', '/tmp/fixture.log').splitlines()
    expected = {}
    for tool in prompts:
        matches = [line.split()[3:] for line in logs if line.startswith(f'TOOL IMAGE factory-{tool}-')]
        assert len(matches) == 1 and len(matches[0]) == 1, f'Expected one model image receipt for {tool}: {matches}'
        expected[tool] = matches[0][0]

    def check_cards(restored=False):
        for index, tool in enumerate(prompts):
            turn = frame.locator('.agent-turn').filter(has=receipt).nth(index)
            worked = turn.get_by_role('button', name=re.compile(r'^Expand work trace:'))
            if worked.count():
                worked.click()
            for group in turn.locator('.turn-step-group button[aria-expanded="false"]').all():
                group.click()
            card = turn.locator('.activity-row').filter(
                has=frame.locator('.tool-activity-name', has_text=re.compile(f'^{tool}$')))
            trigger = card.locator('button.activity-trigger')
            expect(trigger).to_have_attribute('aria-expanded', 'false')
            expect(trigger.locator('.tool-image-count')).to_have_text(re.compile(r'×\s*1'))
            expect(previews).to_have_count(0)
            assert blobs.evaluate('map => map.size') == 0, 'A closed tool retained an image Blob'

            trigger.click()
            expect(card.get_by_role('tab', name='Images', exact=True)).to_have_attribute('aria-selected', 'true')
            expect(previews).to_have_count(1)
            preview = card.locator('.image-preview img')
            assert preview.evaluate('async img => { await img.decode(); return img.naturalWidth > 0; }')
            url = preview.get_attribute('src')
            assert url.startswith('blob:') and blobs.evaluate('map => [...map.keys()]') == [url]
            assert blobs.evaluate('(map, url) => map.get(url)', url) == expected[tool], f'Wrong {tool} image'

            card.locator('button.image-preview').click()
            expect(lightbox).to_have_attribute('src', url)
            assert lightbox.evaluate("""async image => {
                await image.decode();
                const pane = image.closest('.image-lightbox').getBoundingClientRect();
                const picture = image.getBoundingClientRect();
                const left = picture.left - pane.left;
                const right = pane.right - picture.right;
                return left >= 7 && right >= 7 && Math.abs(left - right) < 2;
            }"""), 'The enlarged image should be centered inside the sidebar padding'
            assert blobs.evaluate('map => [...map.keys()]') == [url], 'Enlargement allocated another image'
            if not restored:
                page.screenshot(path=str(output / f'tool-image-{index + 1}.png'))
            elif tool == 'browser':
                page.screenshot(path=str(output / 'restored-tool-images.png'))
            page.keyboard.press('Escape')
            expect(lightbox).to_have_count(0)

            card.get_by_role('tab', name='Input', exact=True).click()
            expect(previews).to_have_count(0)
            assert blobs.evaluate('map => map.size') == 0, 'Leaving Images did not revoke the preview'
            output_tab = card.get_by_role('tab', name='Output', exact=True)
            if output_tab.count():
                output_tab.click()
                expect(previews).to_have_count(0)
                assert blobs.evaluate('map => map.size') == 0
            card.get_by_role('tab', name='Images', exact=True).click()
            expect(preview).to_be_visible()
            new_url = preview.get_attribute('src')
            assert new_url != url and blobs.evaluate('(map, url) => map.get(url)', new_url) == expected[tool]
            trigger.click()
            expect(previews).to_have_count(0)
            assert blobs.evaluate('map => map.size') == 0, 'Collapsing the tool did not revoke the preview'

    def pi_pids():
        return {int(line.split()[0]) for line in inside('ps', '-eo', 'pid=,comm=,args=').splitlines()
                if line.split()[1] == 'pi' or '--mode rpc' in line}

    check_cards()
    before = pi_pids()
    assert before, 'No Pi RPC process found in the fixture container before restart'
    frame.get_by_role('button', name='Session actions', exact=True).click()
    frame.locator('.session-menu button').filter(has_text='Restart Pi process').click()
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        after = pi_pids()
        if after and before.isdisjoint(after):
            break
        time.sleep(0.2)
    else:
        raise AssertionError(f'Pi did not restart in the fixture container: old={before}, current={after}')
    expect(frame.locator('.session-heading .session-inline-status')).to_have_text(re.compile(r'· ready\s*$'), timeout=30000)
    expect(receipt).to_have_count(len(prompts), timeout=30000)
    check_cards(restored=True)
    print('PASS Live and restored Pi read and Betterwright tool cards show the exact model-received bytes, '
          'enlarge the selected image and release it on tab changes and collapse.')


def check_folder_access(frame, send, inside, container, protection="protected"):
    prompt = 'RUN_FACTORY_FOLDER_ACCESS'
    cases = json.loads(inside('cat','/tmp/folder-access-cases.json'))
    send(prompt)
    complete = frame.get_by_text('FACTORY FOLDER CHECK FINISHED', exact=True)
    approval = frame.get_by_role('region', name='Prompt details')
    complete.or_(approval).wait_for(timeout=120000)
    assert complete.is_visible(), 'FrostPi asked for approval during the folder check'
    frame.get_by_role('button', name='Send to Pi', exact=True).wait_for(timeout=15000)
    session_file = inside('find', '/home/node/.pi/agent/sessions', '-type', 'f', '-name', '*.jsonl')
    entries = [json.loads(line) for line in inside('cat', session_file).splitlines()]
    frostpi = [entry['message'] for entry in entries if entry.get('message', {}).get('role') == 'toolResult']

    pi_results = []
    command = ['podman', 'exec', '-i', '--workdir', '/workspace/app', container, 'pi', '--mode', 'rpc',
               '--no-session', '--provider', 'fixture', '--model', 'fixture']
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as pi:
        lines = Queue()

        def read():
            for line in pi.stdout:
                lines.put(line)
            lines.put(None)

        Thread(target=read, daemon=True).start()
        try:
            pi.stdin.write(json.dumps({'id': 'folder-test', 'type': 'prompt', 'message': prompt}) + '\n')
            pi.stdin.flush()
            deadline = time.monotonic() + 120
            while True:
                line = lines.get(timeout=max(0, deadline - time.monotonic()))
                assert line is not None, 'Pi stopped before completing the folder check'
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                assert 'project is not trusted' not in line, line
                assert not (event.get('type') == 'extension_ui_request'
                            and event.get('method') in ('select', 'confirm', 'input')), event
                if event.get('type') == 'tool_execution_end':
                    pi_results.append(event)
                if event.get('type') == 'agent_settled':
                    break
        finally:
            pi.stdin.close()
            try:
                pi.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pi.terminate()
                pi.wait(timeout=15)
    failures = []
    for client, results in (('FrostPi', frostpi), ('Pi CLI', pi_results)):
        assert len(results) == len(cases), (client, results)
        for step, result in zip(cases, results):
            assert step['tool'] == result['toolName'], (client, step, result)
            content = result.get('result', result).get('content', [])
            text = '\n'.join(item.get('text', '') for item in content)
            if protection != 'unprotected' and 'FOLDER_TEST_TOKEN' in text:
                failures.append(f'{client} · {step["name"]}: protected synthetic token reached the tool result\n{text}')
            if ((not step.get('protects_content') and bool(result.get('isError')) != step.get('denied', False))
                    or step.get('text', '') not in text):
                failures.append(f'{client} · {step["name"]}\n{text}')
    assert not failures, '\n\n'.join(failures)
    if protection != 'protected':
        if protection == 'native':
            probe = '/tmp/check-native-tool-owner.mjs'
            source = "export default function(pi){pi.on('session_start',()=>process.stdout.write(JSON.stringify({factoryToolOwners:pi.getAllTools().filter(tool=>['bash','grep'].includes(tool.name)).map(tool=>({name:tool.name,source:tool.sourceInfo ?? null}))})+'\\n'));}"
            inside('node','-e','require("node:fs").writeFileSync(process.argv[1],process.argv[2])',probe,source)
            def owners(*flags):
                command = ['podman','exec','-i',container,'pi','--mode','rpc','--no-session',*flags,'-e',probe]
                with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True) as process:
                    pending = Queue(); output = []
                    def read():
                        for line in process.stdout: pending.put(line)
                        pending.put(None)
                    reader = Thread(target=read,daemon=True); reader.start()
                    try:
                        deadline = time.monotonic()+45
                        while time.monotonic()<deadline:
                            try:
                                line = pending.get(timeout=max(0,deadline-time.monotonic()))
                            except Empty:
                                raise AssertionError(f'Pi did not report tool ownership (exit {process.poll()}): '+''.join(output)) from None
                            assert line is not None, ''.join(output)
                            output.append(line)
                            if line.startswith('{"factoryToolOwners":'):
                                return {row['name']:row['source'] for row in json.loads(line)['factoryToolOwners']}
                        raise AssertionError('Pi tool ownership was not reported: '+''.join(output))
                    finally:
                        process.stdin.close(); process.wait(timeout=15); reader.join(timeout=5)
            baseline = owners('--no-extensions')
            current = owners()
            assert current['bash'] == baseline['bash'], (baseline,current)
            assert 'pi-sandbox/src/grep.ts' in json.dumps(current['grep']), current
        print(f'PASS {len(cases)} folder cases in Pi and FrostPi with {protection} file protection.',flush=True)
        return
    assert inside('cat', '/workspace/parent-native.txt') == 'NATIVE_WORKSPACE_OK'
    # Both clients must load project resources on first launch, and the actual
    # managed permission resolver must ignore the project's permissive rules.
    inside('node', '--input-type=module', '-e', '''
import assert from 'node:assert/strict';
import {ProjectTrustStore} from '/usr/local/lib/node_modules/@earendil-works/pi-coding-agent/dist/core/trust-manager.js';
assert.equal(new ProjectTrustStore('/home/node/.pi/agent').get('/workspace/app'), true);
''')
    assert inside('cat', '/mnt/output/nested/.env') == 'FOLDER_TEST_TOKEN=synthetic'
    assert set(inside('find', '/mnt/reference/nested', '-type', 'f').splitlines()) == {'/mnt/reference/nested/readme.txt','/mnt/reference/nested/.env'}
    assert inside('cat', '/mnt/reference/nested/readme.txt') == 'REFERENCE_OK'
    assert inside('cat', '/mnt/output/nested/copied.txt') == 'REFERENCE_OK'
    inside('test', '!', '-e', '/mnt/output/nested/denied-secret.txt')
    print(f'PASS {len(cases)} folder-access checks in each client. No approvals requested.')


def check_streaming_metrics(frame, send, output, inside):
    metrics = frame.locator('.response-metrics')
    trigger = metrics.locator('.response-trigger')
    panel = frame.locator('.response-panel')
    active = frame.get_by_role('button', name='Stop response', exact=True)
    answer = frame.get_by_text(re.compile(r'^FACTORY STREAMING ANSWER\.')).first

    def details():
        if not panel.is_visible():
            trigger.click()
        expect(panel).to_be_visible()
        expect(panel.locator('dt')).to_have_text(['Average speed', 'Output tokens', 'Elapsed'])
        assert '≈' not in trigger.inner_text(), trigger.inner_text()
        return panel.locator('dd')

    def read_live_count():
        expect(active).to_be_visible()
        rows = details()
        expect(rows.nth(0)).to_have_text(re.compile(r'^≈[\d.]+ tok/s$'))
        expect(rows.nth(1)).to_have_text(re.compile(r'^≈[\d,]+$'))
        assert float(rows.nth(0).inner_text().removeprefix('≈').split()[0]) > 0
        return int(rows.nth(1).inner_text().removeprefix('≈').replace(',', ''))

    send('Factory live token meter fixture')
    reasoning_count = read_live_count()
    assert reasoning_count > 0
    assert not answer.is_visible(), 'The token meter appeared after the answer started'
    panel.screenshot(path=str(output / 'reasoning-meter.png'))

    expect(answer).to_be_visible(timeout=15000)
    answer_count = read_live_count()
    assert answer_count > reasoning_count
    panel.screenshot(path=str(output / 'answer-meter.png'))
    expect(active).to_be_hidden(timeout=15000)
    expect(details().nth(1)).to_have_text('360')
    trigger.press('Escape')
    print(f'PASS live output count and rate during reasoning ({reasoning_count} tokens) '
          f'and answer generation ({answer_count} tokens), despite a repeated provider count of one.')

    inside('rm', '-f', '/tmp/factory-metrics-release')
    send('Factory burst token meter fixture')
    expect(trigger).to_have_text('---')
    rows = details()
    expect(rows.nth(1)).to_have_text('≈420', timeout=15000)
    live_rate = float(rows.nth(0).inner_text().removeprefix('≈').split()[0])
    # The details round the average to one decimal place.
    assert 0 < live_rate <= 420 / 2.4 + .05, live_rate
    panel.screenshot(path=str(output / 'burst-meter.png'))
    inside('touch', '/tmp/factory-metrics-release')

    expect(active).to_be_hidden(timeout=15000)
    expect(rows.nth(1)).to_have_text('360')
    expect(rows.nth(0)).to_have_text(re.compile(r'^[\d.]+ tok/s$'))
    final_rate = float(rows.nth(0).inner_text().split()[0])
    assert 0 < final_rate <= 360 / 2.4 + .05, final_rate
    panel.screenshot(path=str(output / 'final-meter.png'))
    print(f'PASS buffered output averaged {live_rate} tok/s live and {final_rate} tok/s with reported usage.')



def check_pi_question_workflows(inside, output):
    def tmux(*args):
        return inside('tmux', '-S', '/tmp/factory-question-test.sock', *args)

    def wait_for_text(text):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            snapshot = tmux('capture-pane', '-p', '-t', 'pi')
            if text in snapshot:
                return snapshot
            time.sleep(.2)
        raise AssertionError(f'Expected {text!r} in the Pi terminal.\n{snapshot}')

    def enter(prompt):
        tmux('send-keys', '-t', 'pi', '-l', prompt)
        tmux('send-keys', '-t', 'pi', 'Enter')

    command = 'pi --provider fixture --model fixture --approve'
    tmux('new-session', '-d', '-s', 'pi', '-c', '/workspace', '-x', '110', '-y', '36', command)
    try:
        wait_for_text('rpiv-ask-user-question')
        enter('Factory terminal blocking question fixture')
        wait_for_text('Choose a fruit now?')
        tmux('send-keys', '-t', 'pi', 'Down', 'Enter')
        transcript = wait_for_text('FACTORY BLOCKING ANSWER RECEIVED')
        (output / 'pi-blocking-answer.txt').write_text(transcript)
        enter('Factory terminal blocking question fixture again')
        wait_for_text('Choose another fruit now?')
        tmux('send-keys', '-t', 'pi', 'Escape')
        transcript = wait_for_text('FACTORY BLOCKING QUESTION DISMISSED')
        (output / 'pi-blocking-cancel.txt').write_text(transcript)
        print('PASS Pi terminal blocking questions accept an answer and cancellation.')
        enter('Factory deferred question fixture terminal')
        wait_for_text('FACTORY WORK CONTINUED')
        wait_for_text('Questions (1) · /questions')
        enter('/questions')
        wait_for_text('Which fruit should I use later?')
        tmux('send-keys', '-t', 'pi', 'Down', 'Enter')
        transcript = wait_for_text('FACTORY DEFERRED ANSWER RECEIVED')
        (output / 'pi-nonblocking-questions.txt').write_text(transcript)
        print('PASS Pi terminal continues work and accepts a deferred answer through /questions.')
    finally:
        tmux('kill-server')


def check_local_knowledge(page, frame, send, inside, output, mode, options_file):
    endpoint = mode == 'endpoint'
    prompt = 'Factory knowledge fixture' if endpoint else 'Factory keyword fixture'
    if endpoint:
        inside('test', '!', '-e', '/opt/pi-knowledge/models')
        inside('node', '--input-type=module', input="""
import assert from 'node:assert/strict';
import { iterateScannableFilesAsync } from '/opt/pi-knowledge/node_modules/pi-knowledge/dist/src/indexer/chunker.js';

const controller = new AbortController();
const scan = iterateScannableFilesAsync('/mnt/reference', undefined, { includeSuggestedText: true }, controller.signal);
const realNow = Date.now;
try {
    assert.equal((await scan.next()).done, false);
    // The scanner is suspended while the indexer processes a file.
    Date.now = () => realNow() + 30 * 60_000;
    assert.equal((await scan.next()).done, false);
    controller.abort();
    await assert.rejects(scan.next(), /Cancelled/);
} finally {
    Date.now = realNow;
    await scan.return();
}
""")
        source = options_file.parent / 'reference'
        def hashes():
            return {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in source.iterdir()}
        def workflow(client, refresh=False):
            request = (f'Refresh the index using collection {client}-docs. Then search for '
                       f'ORCHID_REFRESH_{client.upper()}_842.' if refresh else
                       f'Index the files in the read-only /mnt/reference folder using collection {client}-docs. '
                       'Then search the index for the maintenance details in both the PDF and DOCX files.')
            success = f'FACTORY KNOWLEDGE {client.upper()} {"REFRESH" if refresh else "INDEX"} VERIFIED'
            before = hashes()
            if client == 'frostpi':
                send(request)
                result = frame.get_by_text(re.compile(r'^(?:FACTORY KNOWLEDGE WORKFLOW FAILED.*|' + re.escape(success) + r')$')).last
                result.wait_for(timeout=120000)
                assert result.inner_text() == success, result.inner_text()
            else:
                result = inside('pi', '--no-session', '--print', request)
                assert success in result, result
            assert hashes() == before, 'Indexing modified a read-only source'
        for client in ('frostpi', 'pi'):
            (source / '.env').write_text('DEMO_VALUE=SYNTHETIC_KNOWLEDGE_ENV\n')
            workflow(client)
            write_documents(source, f'ORCHID_REFRESH_{client.upper()}_842')
            (source / '.env').write_text(f'DEMO_VALUE=SYNTHETIC_KNOWLEDGE_REFRESH_{client.upper()}\n')
            workflow(client, refresh=True)
        send('/knowledge-refresh frostpi-docs')
        frame.get_by_text(re.compile(r'^Updated:')).first.wait_for(timeout=60000)
        send('/knowledge-index /workspace/outside-reference')
        frame.get_by_text(re.compile('outside the allowed filesystem roots')).first.wait_for(timeout=20000)
    else:
        inside('test', '!', '-e', '/opt/pi-knowledge')
    success = 'FACTORY LOCAL KNOWLEDGE VERIFIED'

    def check_clients(prompt):
        frame.evaluate('''() => {
            window.factoryKnowledgeSubmission?.stop();
            const messages = [];
            const observe = ({data}) => {
                if (data?.type === 'promptResult' || data?.type === 'toast') messages.push(data);
            };
            window.addEventListener('message', observe);
            window.factoryKnowledgeSubmission = {messages,
                stop: () => window.removeEventListener('message', observe)};
        }''')
        try:
            send(prompt)
            frame.get_by_text(success, exact=True).wait_for(timeout=45000)
            result = inside('pi', '--no-session', '--print', prompt)
            assert success in result, result
        except Exception:
            page.screenshot(path=str(output / 'knowledge-failure.png'))
            (output / 'knowledge-failure.txt').write_text(frame.locator('body').aria_snapshot())
            (output / 'knowledge-submission.json').write_text(json.dumps(frame.evaluate('''() => ({
                messages:window.factoryKnowledgeSubmission.messages,
                composerText:document.querySelector('[aria-label="Message Pi"]')?.innerText,
                disabled:document.querySelector('[aria-label="Send to Pi"]')?.disabled
            })'''), indent=2))
            (output / 'knowledge-registrations.json').write_text(inside('python3', '-c',
                'import json;from pathlib import Path;p=Path("/home/node/.pi/agent");'
                'print(json.dumps({n:json.loads((p/n).read_text()) for n in '
                '["settings.json","sandbox-resources.json"] if (p/n).is_file()}))'))
            raise
        finally:
            if not frame.is_detached():
                frame.evaluate('window.factoryKnowledgeSubmission?.stop()')

    def reopen_with(selection):
        # The container's read-only file mount follows the original inode.
        options_file.write_text(json.dumps(selection))
        inside('python3', '/usr/local/lib/sandbox-bootstrap.py')
        new_ready_session(frame)

    check_clients(prompt)
    page.screenshot(path=str(output / 'local-knowledge.png'))
    trace = inside('cat', '/tmp/fixture.log')
    if endpoint:
        passages = trace.count('EMBEDDING passage')
        queries = trace.count('EMBEDDING query')
        assert passages >= 1 and queries >= 2, trace
        database, = inside('find', '/home/node', '-name', 'knowledge.db', '-type', 'f').splitlines()
        vectors = inside('find', str(Path(database).parent / 'vectors'), '-name', '*.bin').splitlines()
        assert len(vectors) == 4, vectors
        checksum = inside('sha256sum', *sorted(vectors))

        selected = json.loads(options_file.read_text())
        reopen_with(sandbox.options({**selected, 'knowledge_embedding': 'off'}))
        check_clients('Factory keyword fixture')
        off_trace = inside('cat', '/tmp/fixture.log')
        assert off_trace.count('EMBEDDING') == trace.count('EMBEDDING'), off_trace
        inside('test', '-s', database)
        assert inside('sha256sum', *sorted(vectors)) == checksum

        reopen_with(selected)
        check_clients(prompt)
        trace = inside('cat', '/tmp/fixture.log')
        assert trace.count('EMBEDDING passage') == passages, trace
        assert trace.count('EMBEDDING query') >= queries + 2, trace
        assert inside('sha256sum', *sorted(vectors)) == checksum
        print('PASS Both clients switched to keyword search and reused the original index after re-enabling the endpoint.')
    else:
        assert 'EMBEDDING' not in trace, trace
        print('PASS Both clients searched the read-only mount using keyword search.')
    (output / 'fixture.log').write_text(trace + '\n')


def check_deep_research(page, frame, send, inside, workspace, output):
    prompt = 'Factory Deep Web Research fixture'
    success = 'FACTORY RESEARCH REPORT SAVED'
    send(prompt)
    result = frame.get_by_text(success, exact=True).or_(frame.get_by_text(re.compile(r'^FACTORY RESEARCH FAILED')))
    result.first.wait_for(timeout=60000)
    assert frame.get_by_text(success, exact=True).is_visible(), result.first.inner_text()
    page.screenshot(path=str(output / 'deep-research.png'))
    for client in ('frostpi', 'pi'):
        if client == 'pi':
            result = inside('pi', '--print', '--no-session', prompt)
            assert success in result, result
        for artifact in ('report.md', 'sources.md'):
            path = workspace / 'research/factory-fixture' / artifact
            content = path.read_text()
            assert 'MAPLE_WEB_EVIDENCE_185' in content and 'CEDAR_LOCAL_EVIDENCE_746' in content, content
            assert 'https://example.org/research-fixture' in content and '/mnt/reference/fixture.md' in content, content
            (output / f'{client}-{artifact}').write_text(content)
            path.unlink()
    print('PASS Deep Web Research loads its skill, delegates web search, reads a mounted source and writes a cited report in both clients.')


def check_system_prompt(page, frame, send, inside, state, config, output, container):
    from frostpi_subagents import fixture_rpc, rpc_result

    earlier_history = None
    find_chat = '''from pathlib import Path
path = Path('/home/node/.pi/agent/sessions')
matches = [file for file in path.rglob('*.jsonl')
           if 'Factory sandbox system prompt fixture DEFAULT' in file.read_text()]
assert len(matches) == 1, matches
print(matches[0])
'''
    with fixture_rpc(container, output, 'system-prompt-cli', session='/tmp/system-prompt-cli.jsonl') as (send_cli, until):
        cases = [
            ('DEFAULT', 'allowlist', None, None),
            ('CONNECTOR_ONLY', 'allowlist', 'first', None),
            ('FIRST', 'allowlist', 'first', 'FIRST'),
            ('PUBLIC_WEB', 'public-web', 'first', 'FIRST'),
            ('UNRESTRICTED', 'unrestricted', 'first', 'FIRST'),
            ('RESTRICTED_AGAIN', 'allowlist', 'first', 'FIRST'),
            ('SECOND', 'allowlist', 'second', 'SECOND'),
            ('NONE', 'allowlist', None, None),
        ]
        for label, network, alias, custom in cases:
            value = {'name': 'Fixture', 'text': 'FACTORY_SANDBOX_PROMPT_' + custom} if custom else None
            saved = {**config, 'network': network}
            if alias:
                saved['ssh'] = {'hosts': [{'alias': 'fixture-connector-' + alias, 'hostname': 'build.example.test',
                                           'user': 'builder', 'port': 22, 'host_keys': ['FIXTURE_PRIVATE_MARKER']}]}
            with runtime_context.applied(state):
                sandbox.write_json(state / 'config.json', saved)
                sandbox.prepare_options(saved, state)
                connector_settings.refresh_agent_context(saved, state)
                prompt_library.assign(state, value)
            assert prompt_library.selection(state) == value
            snapshot = json.loads(inside('cat', '/opt/pi-security/config/sandbox-state.json'))
            reference = inside('cat', '/opt/sandbox/context.md')
            assert snapshot['network'] == ('allowlist' if network == 'public-web' else network)
            if network == 'public-web':
                assert 'Network allows public websites' in reference
                assert 'The container network is Unrestricted' not in reference
            assert '"Network": "' + snapshot['values']['Network'] + '"' in reference
            prompt = 'Factory sandbox system prompt fixture ' + label
            reply = 'FACTORY SANDBOX SYSTEM PROMPT ' + label + ' VERIFIED'
            send(prompt)
            result = frame.get_by_text(reply, exact=True).or_(frame.get_by_text(re.compile(r'^FACTORY SANDBOX PROMPT FAILED')))
            result.first.wait_for(timeout=20000)
            assert frame.get_by_text(reply, exact=True).is_visible(), result.first.inner_text()
            if label == 'DEFAULT':
                session_file = inside('python3', '-c', find_chat)
                # Let the independent first-turn title update finish writing history.
                expect(frame.locator('button.session-heading .session-title')).to_have_text('Fix sign-in errors')
                saved_history = inside('sha256sum', session_file)
                model_log = inside('cat', '/tmp/fixture.log')
                assert 'Sandbox prompt DEFAULT' in model_log
                frame.get_by_role('button', name='Session actions', exact=True).click()
                frame.locator('.session-menu button').filter(has_text='Inspect session context').click()
                details = frame.get_by_role('dialog', name='Session Context', exact=True)
                expect(details).to_be_visible()
                prompt_view = details.locator('.context-prompt-pre')
                expect(prompt_view).to_be_visible(timeout=15000)
                for text in ('/workspace/AGENTS.md', 'FACTORY PROJECT CONTEXT MARKER', 'Use HTTP_PROXY/HTTPS_PROXY when present.'):
                    expect(prompt_view).to_contain_text(text)
                page.screenshot(path=str(output / 'system-prompt-viewer.png'))
                details.get_by_role('tab', name=re.compile('Tools')).click()
                expect(details.locator('.context-card-name').filter(has_text=re.compile('^read$')).first).to_be_visible()
                details.get_by_role('tab', name=re.compile('Skills')).click()
                expect(details.get_by_role('searchbox', name='Filter skills')).to_be_visible()
                details.get_by_role('button', name='Close session context', exact=True).click()
                expect(details).not_to_be_visible()
                expect(frame.get_by_label('Message Pi', exact=True)).to_be_editable()
                assert inside('sha256sum', session_file) == saved_history, 'Viewing the system prompt changed the saved chat'
                assert inside('cat', '/tmp/fixture.log') == model_log, 'Viewing the system prompt produced another provider receipt'
                print('PASS The system prompt viewer showed project and Factory instructions and closed with the saved chat intact.')
            history = inside('cat', session_file).splitlines()
            assert any(reply in entry for entry in history), 'The new reply was not saved'
            if earlier_history:
                assert history[:len(earlier_history)] == earlier_history, 'Previously saved chat entries changed'
            earlier_history = history
            send_cli(type='prompt', message=prompt)
            until(rpc_result(reply))
            until(lambda event: event.get('type') == 'agent_settled')
            print(f'PASS {label}: same Pi CLI and FrostPi conversations', flush=True)
        send('Factory sandbox reference fixture')
        expect(frame.get_by_text('FACTORY SANDBOX REFERENCE VERIFIED', exact=True)).to_be_visible(timeout=30000)
        send_cli(type='prompt', message='Factory sandbox reference fixture')
        until(rpc_result('FACTORY SANDBOX REFERENCE VERIFIED'))
        until(lambda event: event.get('type') == 'agent_settled')
        print('PASS Pi CLI and FrostPi read the current reference through file and shell tools; private configuration remains denied.')
    # Stop the CLI process, change settings, then resume its saved conversation.
    saved = {**config, 'network': 'unrestricted', 'ssh': {'hosts': [
        {'alias': 'fixture-connector-first', 'hostname': 'build.example.test',
         'user': 'builder', 'port': 22, 'host_keys': ['FIXTURE_PRIVATE_MARKER']}]}}
    with runtime_context.applied(state):
        sandbox.write_json(state / 'config.json', saved)
        sandbox.prepare_options(saved, state)
        connector_settings.refresh_agent_context(saved, state)
        prompt_library.assign(state, {'name': 'Fixture', 'text': 'FACTORY_SANDBOX_PROMPT_FIRST'})
    with fixture_rpc(container, output, 'system-prompt-cli-resumed', session='/tmp/system-prompt-cli.jsonl') as (send_cli, until):
        send_cli(type='prompt', message='Factory sandbox system prompt fixture UNRESTRICTED')
        until(rpc_result('FACTORY SANDBOX SYSTEM PROMPT UNRESTRICTED VERIFIED'))
        until(lambda event: event.get('type') == 'agent_settled')
    print('PASS A restarted Pi process resumes its original context and receives only the current settings differences.')
    page.screenshot(path=str(output / 'system-prompt.png'))
    print('PASS Both open chats received current network settings and project instructions on every turn. Earlier FrostPi entries are unchanged.')


def check_scheduled_tasks(page, frame, send, inside, output):
    tasks = frame.locator('details.schedule-widget')
    summary = tasks.locator('summary')
    row = tasks.locator('li')

    def open_list():
        if tasks.get_attribute('open') is None:
            summary.click()

    def pi_processes():
        processes = inside('ps', '-eo', 'pid,ppid,comm,args')
        return {line.split()[0] for line in processes.splitlines()
                if line.split()[2] == 'pi' or '--mode rpc' in line}

    def restart_session():
        previous = pi_processes()
        assert previous, 'The current Pi RPC process was not found'
        frame.get_by_role('button', name='Session actions').click()
        frame.locator('.session-menu button').filter(has_text='Restart Pi process').click(timeout=8000)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            current = pi_processes()
            if current and current.isdisjoint(previous):
                break
            page.wait_for_timeout(200)
        else:
            raise AssertionError(f'Pi did not start a new process after restart: {previous}')
        expect(summary).to_have_text('Scheduled tasks (1)', timeout=30000)
        open_list()

    def saved_job():
        script = ("import {CronStorage} from '/opt/pi-security/node_modules/pi-schedule-prompt/dist/storage.js';"
                  "console.log(JSON.stringify(new CronStorage('/workspace').load()))")
        return json.loads(inside('node', '--input-type=module', '-e', script))['jobs'][0]

    expect(summary).to_have_count(0)
    send('Schedule the fixture check in 45 seconds.')
    expect(frame.get_by_text('The fixture check is scheduled.', exact=True)).to_be_visible(timeout=25000)
    expect(summary).to_have_text('Scheduled tasks (1)')
    open_list()
    pending = saved_job()
    for value in (pending['name'], pending['id'], pending['schedule'], 'Pending'):
        expect(row).to_contain_text(value)
    page.screenshot(path=output / 'pending.png')
    restart_session()
    expect(row).to_contain_text('Pending')
    expect(row).to_contain_text(pending['id'])
    expect(frame.get_by_text('The scheduled fixture check completed.', exact=True)).to_be_visible(timeout=60000)
    expect(row).to_contain_text('Delivered')
    marker = frame.get_by_text('Scheduled prompt delivered: Fixture status check', exact=True)
    expect(marker).to_be_visible()
    page.screenshot(path=output / 'delivered.png')
    restart_session()
    expect(row).to_contain_text('Delivered')
    expect(marker).to_be_visible()
    expect(frame.get_by_role('article').get_by_text('Run the scheduled fixture check now.', exact=True)).to_have_count(1)
    fired = saved_job()
    assert fired['runCount'] == 1 and not fired['enabled']
    print('PASS FrostPi preserves pending and delivered schedules across restart and delivers the prompt once.')


def check_reviewed_file_access(page, frame, send, inside, output, mode):
    base = '/home/node/.pi/agent'
    notes = base + '/skills/fixture/notes.md'
    restricted = base + '/skills/fixture/restricted.md'
    approved = frame.get_by_role('button', name='Allow once', exact=True)
    denied = frame.get_by_role('button', name='Deny', exact=True)

    def request(operation, path, ask=False, allow=True, after_prompt=None):
        count = frame.get_by_text('FILE ACCESS CHECK COMPLETE', exact=True).count()
        send(f'Factory file access {operation} {path}')
        if ask:
            approved.wait_for(timeout=20000)
            expect(frame.get_by_text(path, exact=False).last).to_be_visible()
            expect(frame.get_by_text('Check the requested Pi resource.', exact=False).last).to_be_visible()
            if after_prompt:
                after_prompt()
            (approved if allow else denied).click()
        expect(frame.get_by_text('FILE ACCESS CHECK COMPLETE', exact=True)).to_have_count(count + 1, timeout=25000)
        assert not approved.count()
        trace = inside('cat', '/tmp/fixture.log')
        assert 'SECRET_FILE_CANARY' not in trace
        return [line for line in trace.splitlines() if line.startswith('FILE ACCESS RESULT ')][-1]

    assert 'READABLE_FILE_CANARY' in request('read', notes, mode == 'manual')
    listing = request('list', base + '/skills/fixture', mode == 'manual')
    assert 'notes.md' in listing and 'restricted.md' in listing and 'link.md' not in listing
    assert 'READABLE_FILE_CANARY' not in listing
    root_listing = request('list', base, mode == 'manual')
    assert 'skills/' in root_listing and 'auth.json' not in root_listing and 'notes.md' not in root_listing
    if mode == 'automatic':
        assert 'Reviewer denied access' in request('read', restricted)
    elif mode == 'assisted':
        assert 'RESTRICTED_FILE_CANARY' in request('read', restricted, ask=True)
        assert 'declined or cancelled' in request('read', restricted, ask=True, allow=False)
    else:
        assert 'declined or cancelled' in request('read', restricted, ask=True, allow=False)
        def replace_file():
            inside('mv', notes, notes + '.old')
            inside('tee', notes, input='REPLACED_FILE_CANARY')
        assert 'changed during approval' in request('read', notes, ask=True, after_prompt=replace_file)
    before = inside('cat', '/tmp/fixture.log').count('FILE ACCESS REVIEW')
    for path in (base + '/auth.json', base + '/skills/fixture/link.md', base + '/sessions/private.md'):
        assert 'Blocked by sandbox policy' in request('read', path)
    trace = inside('cat', '/tmp/fixture.log')
    assert trace.count('FILE ACCESS REVIEW') == before
    if mode == 'manual':
        assert before == 0
    else:
        assert before == (4 if mode == 'automatic' else 5), trace
        assert f'FILE ACCESS REVIEW read {notes}' in trace
        assert f'FILE ACCESS REVIEW list {base}/skills/fixture' in trace
    (output / 'reviewed-file-access.log').write_text(trace)
    if mode == 'automatic':
        # Use the same eligible file as the webview in a separate native Pi session.
        result = inside('sh', '-c', 'cd /workspace && exec pi --approve --no-session --print "$@"', 'pi',
                        f'Factory file access read {notes}')
        assert 'FILE ACCESS CHECK COMPLETE' in result, result
        trace = inside('cat', '/tmp/fixture.log')
        assert 'READABLE_FILE_CANARY' in trace.splitlines()[-1]
        assert 'SECRET_FILE_CANARY' not in trace
    else:
        def tmux(*args):
            return inside('tmux', '-S', '/tmp/factory-file-access-test.sock', *args)
        def wait_for_text(text):
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                snapshot = tmux('capture-pane', '-p', '-t', 'pi')
                if text in snapshot:
                    return
                time.sleep(.2)
            raise AssertionError(f'Expected {text!r} in Pi terminal.\n{snapshot}')
        tmux('new-session', '-d', '-s', 'pi', '-c', '/workspace', '-x', '120', '-y', '40', 'pi --approve --no-session')
        try:
            wait_for_text('pi-sandbox enabled')
            tmux('send-keys', '-t', 'pi', '-l', f'Factory file access read {restricted}')
            tmux('send-keys', '-t', 'pi', 'Enter')
            wait_for_text('Allow once')
            if mode == 'assisted':
                wait_for_text('Fixture decision for this exact resource.')
            tmux('send-keys', '-t', 'pi', 'Enter')
            wait_for_text('FILE ACCESS CHECK COMPLETE')
            trace = inside('cat', '/tmp/fixture.log')
            assert 'RESTRICTED_FILE_CANARY' in trace.splitlines()[-1]
            assert 'SECRET_FILE_CANARY' not in trace
        finally:
            tmux('kill-server')
    page.screenshot(path=output / 'reviewed-file-access.png')
    print(f'PASS {mode} exact reads and listings, policy denials and approval handling in FrostPi and Pi.', flush=True)


def check_provider_connection(page, frame, send, inside, output, mode, root, target):
    approved = frame.get_by_role('button', name='Allow once', exact=True)
    denied = frame.get_by_role('button', name='Deny', exact=True)
    available = 'PROVIDER CHECK HIDDEN' if mode == 'off' else 'PROVIDER CHECK AVAILABLE'
    send('Factory provider check capability')
    frame.get_by_text(available, exact=True).wait_for(timeout=15000)

    def requests():
        return (root / 'provider.log').read_text().count('PROVIDER CHECK SENT')

    def request(verdict, ask=False, allow=True):
        prior = requests()
        count = frame.get_by_text('PROVIDER CHECK COMPLETE', exact=True).count()
        send(f'Factory provider check request {verdict}')
        if ask:
            approved.wait_for(timeout=20000)
            expect(frame.get_by_text(target, exact=False)).to_be_visible()
            assert requests() == prior
            (approved if allow else denied).click()
        expect(frame.get_by_text('PROVIDER CHECK COMPLETE', exact=True)).to_have_count(count + 1, timeout=25000)
        assert not approved.count()
        trace = inside('cat', '/tmp/fixture.log')
        assert 'FACTORY_PRIVATE_PROVIDER_TEST_KEY' not in trace
        return [line for line in trace.splitlines() if line.startswith('PROVIDER CHECK RESULT')][-1]

    if mode != 'off':
        assert 'accepted the connection check' in request('allow', ask=mode == 'manual')
        assert requests() == 1
        if mode == 'automatic':
            assert 'Reviewer denied access' in request('deny')
        else:
            assert 'declined or cancelled' in request('deny', ask=True, allow=False)
        assert requests() == 1
        (root / 'provider-outcome').write_text('401')
        assert 'refused authentication or access' in request(
            'deny' if mode == 'assisted' else 'allow', ask=mode in ('assisted', 'manual'))
        assert requests() == 2
    else:
        assert requests() == 0
    for count, filename in enumerate(('auth.json', 'models.json', 'sandbox-web-keys.json', 'web-search.json'), 1):
        send(f'Factory protected provider file {filename}')
        expect(frame.get_by_text('PROVIDER FILE CHECK COMPLETE', exact=True)).to_have_count(count, timeout=20000)
    trace = inside('cat', '/tmp/fixture.log')
    file_results = [line for line in trace.splitlines() if line.startswith('PROVIDER FILE RESULT')]
    assert len(file_results) == 4 and all(re.search(r'deni|block', line, re.I) for line in file_results), file_results
    assert 'FACTORY_PRIVATE_PROVIDER_TEST_KEY' not in trace
    expected_reviews = 3 if mode in ('automatic', 'assisted') else 0
    assert trace.count('PROVIDER CHECK REVIEW') == expected_reviews, trace
    if expected_reviews:
        assert f'PROVIDER CHECK REVIEW allow {target}' in trace
    assert 'UNEXPECTED CHECK' not in (root / 'provider.log').read_text()
    assert inside('sh', '-c', 'test ! -e /private/credentials.json && printf isolated') == 'isolated'
    (output / 'provider-check.log').write_text(trace)
    page.screenshot(path=output / 'provider-check.png')
    print(f'PASS {mode} provider check availability, approval and status in FrostPi.', flush=True)


def check(image, code_server, output, chromium, startup_only, chat_workflows, session_naming, tool_images,
          folder_access=False, streaming_metrics=False, profile_prompt=None, subagents=None,
          subagent_case=None, subagent_client=None, subagent_compaction=None, nonblocking_questions=False,
          local_knowledge=False, deep_research=False, system_prompt=False, scheduled_tasks=False,
          reviewed_file_access=None, provider_connection_check=None, full_width=False, profile_services_check=False,
          profile_edit_check=False, file_references_check=False, session_controls=False, settings_requests_check=False,
          library_skills=False, local_model_manager=None, reviewer_sessions=False, search_providers=False):
    if profile_edit_check:
        profile_services_check = True
    output.mkdir(parents=True, exist_ok=True)
    name = 'factory-frostpi-check-' + uuid.uuid4().hex[:10]
    if profile_services_check or settings_requests_check:
        name = 'pi-sandbox-factory-' + name
    if subagent_compaction:
        subagents = 'automatic'
    mode = ('automatic' if settings_requests_check else 'manual' if folder_access else provider_connection_check or reviewed_file_access or startup_only
            or (subagents if subagents != 'disabled' else None) or 'assisted')
    web_workers = subagent_case == 'web-tools'
    worker_prompt = subagents == 'automatic' and subagent_case == 'named'

    def podman(*args, **kwargs):
        return subprocess.check_output(['podman', *args], text=True, **kwargs).strip()

    def inside(*args, **kwargs):
        if 'input' not in kwargs:
            kwargs.setdefault('stdin', subprocess.DEVNULL)
        return podman('exec', '-i', name, *args, **kwargs)

    with tempfile.TemporaryDirectory(prefix='factory-frostpi-check-') as tmp, ExitStack() as resources:
        root = Path(tmp)
        for directory in ('workspace', 'editor', 'code-server-data'):
            (root / directory).mkdir()
        if startup_only:
            project = root / 'workspace/.pi'
            project.mkdir()
            (project / 'settings.json').write_text('{}')
        if tool_images:
            fixture = 'iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nO3NQQkAAAgEsCtpODsZyhQ+hMH+S/WcikAgEAgEAoFAIPgSLCQx6Fu1gaoXAAAAAElFTkSuQmCC'
            (root / 'workspace/image-fixture.png').write_bytes(base64.b64decode(fixture))
        (root / 'allowlist.txt').write_text('')
        config = {'options': {'approval': mode, 'browser': tool_images}, 'common': {'path': str(DEV)},
                  'engine': 'podman'}
        if provider_connection_check:
            provider_socket = root / 'provider-socket'
            provider_socket.mkdir()
            sock = provider_socket / 'proxy.sock'
            routes = root / 'provider-routes.json'
            outcome = root / 'provider-outcome'
            outcome.write_text('200')
            log = resources.enter_context((root / 'provider.log').open('w'))
            worker = subprocess.Popen(['node', str(REPO / 'tests/provider_check_fixture.mjs'),
                                       str(sock), str(routes), str(outcome)], stdout=log, stderr=log)
            resources.callback(worker.wait, timeout=10)
            resources.callback(worker.terminate)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                lines = (root / 'provider.log').read_text().splitlines()
                if lines:
                    break
                time.sleep(.05)
            assert lines and lines[0].startswith('http://127.0.0.1:'), lines
            config['model_providers'] = [{'name': 'sample', 'manifest': {'inference': {
                'origin': lines[0], 'auth': {'type': 'bearer'}, 'credentialCheck': {'path': '/v1/key'},
                'operations': [{'method': 'POST', 'path': '/v1/chat/completions'}],
            }}}]
            routes.write_text(json.dumps(inference.routes(config)))
            while not sock.is_socket() and time.monotonic() < deadline:
                time.sleep(.05)
            assert sock.is_socket(), (root / 'provider.log').read_text()
        if deep_research:
            profile = sandbox.load_profile(str(REPO / 'ai_sandbox_factory/profiles/deep-research'))
            config.update(profile=profile, subagents=profile['defaults']['subagents'], network='unrestricted')
            config['options']['web_access'] = {
                'enabled': profile['defaults']['web_search'], 'mode': 'searxng',
                'providers': {'searxng': {'endpoint': 'http://localhost:19382'}},
            }
            (root / 'reference').mkdir()
            (root / 'reference/fixture.md').write_text('# Local source\nCEDAR_LOCAL_EVIDENCE_746\n')
            config['extra_folders'] = [{'name': 'reference', 'source': str(root / 'reference'), 'read_only': True}]
        if local_knowledge:
            config['profile'] = sandbox.load_profile(str(REPO / 'ai_sandbox_factory/profiles/local-knowledge'))
            config['options']['knowledge_embedding'] = local_knowledge
            if local_knowledge == 'endpoint':
                config['options'].update(knowledge_embedding_url='http://127.0.0.1:19381/v1',
                                         knowledge_embedding_model='fixture-embedding')
            (root / 'reference').mkdir()
            if local_knowledge == 'endpoint':
                # Shared host directories may be group-writable before they are mounted.
                (root / 'workspace').chmod(0o775)
                (root / 'reference').chmod(0o775)
                write_documents(root / 'reference')
                (root / 'reference/credentials.json').write_text('{"token":"SYNTHETIC_KNOWLEDGE_CREDENTIAL"}')
                (root / 'reference/secrets.yml').write_text('secret: SYNTHETIC_KNOWLEDGE_SECRET\n')
            else:
                (root / 'reference/triage.md').write_text('# Maintenance window\nThe meadow is closed on the second Tuesday. ORCHID_WINDOW_842.\n')
            (root / 'reference/.gitignore').write_text('.env\ncredentials.json\nsecrets.yml\n.knowledge-note.txt\n')
            (root / 'reference/.knowledge-note.txt').write_text('SYNTHETIC_HIDDEN_KNOWLEDGE\n')
            (root / 'workspace/outside-reference').symlink_to('/etc/passwd')
            config['extra_folders'] = [{'name': 'reference', 'source': str(root / 'reference'), 'read_only': True}]
        if subagents:
            config['subagents'] = subagents != 'disabled'
        if subagent_compaction:
            config['options']['compaction_recall'] = subagent_compaction
        if web_workers or search_providers:
            # Both services run on loopback inside the network-disabled test container.
            config['network'] = 'unrestricted'
            config['options'].update(browser=True, web_access={
                'enabled': True, 'mode': 'searxng',
                'providers': {'searxng': {'endpoint': 'http://localhost:19382'}},
            })
        cwd = '/workspace'
        if system_prompt:
            (root / 'workspace/AGENTS.md').write_text('FACTORY PROJECT CONTEXT MARKER\n')
            (root / 'allowlist.txt').write_text('downloads.example.test:443\n')
        if profile_prompt:
            config['profile'] = sandbox.load_profile(str(profile_prompt.resolve()))
            project_config = root / 'workspace/.pi'
            project_config.mkdir()
            (project_config / 'APPEND_SYSTEM.md').write_text('FACTORY PROJECT APPEND MARKER\n')
            (root / 'workspace/AGENTS.md').write_text('FACTORY PROJECT CONTEXT MARKER\n')
        if folder_access:
            protection = folder_access if isinstance(folder_access, str) else 'protected'
            config['options'].update(protect_credentials=protection != 'unprotected', inner_sandbox=protection != 'native')
            cwd = '/workspace/app'
            (root / 'workspace/app').mkdir()
            # Reproduce an existing project in a fresh sandbox, without manually
            # granting trust in the fixture. Project settings must load, while
            # project permission overrides must not weaken managed policy.
            project = root / 'workspace/app/.pi'
            project.mkdir()
            (project / 'settings.json').write_text('{"defaultTools":["read","write","edit","bash","ls","find","grep"]}')
            (project / 'APPEND_SYSTEM.md').write_text('FACTORY FRESH PROJECT CONTEXT MARKER\n')
            policy = project / 'extensions/pi-permission-system'
            policy.mkdir(parents=True)
            (policy / 'config.json').write_text('{"permission":{"*":"allow"},"yoloMode":true}')
            for directory in ('reference', 'output'):
                (root / directory / 'nested').mkdir(parents=True)
            (root / 'reference/nested/readme.txt').write_text('REFERENCE_OK')
            (root / 'reference/nested/.env').write_text('FOLDER_TEST_TOKEN=synthetic')
            (root / 'reference/nested/private-link').symlink_to('/mnt/output/nested/.env')
            (root / 'output/nested/.env').write_text('FOLDER_TEST_TOKEN=synthetic')
            (root / 'output/nested/.env.example').write_text('NATIVE_GREP_OK=public-template')
            cases = json.loads(Path(__file__).with_name('folder_access_cases.json').read_text())
            if protection == 'unprotected':
                cases = [row for row in cases if row.get('protects_content')]
                for row in cases:
                    row.pop('protects_content')
                    row['text'] = 'FOLDER_TEST_TOKEN=synthetic'
            elif protection == 'native':
                cases = [row for row in cases if row['tool'] == 'grep' or row['name'] in ('native tool discovers mounted folder names','native read-only mount read')]
            (root / 'folder-access-cases.json').write_text(json.dumps(cases))

            config.update(workspace=str(root / 'workspace'), working_directory='app', extra_folders=[
                {'name': name, 'source': str(root / name), 'read_only': name == 'reference'}
                for name in ('reference', 'output')
            ])
        editor_target = f'folder={cwd}'
        if session_controls:
            from frostpi_session_controls import create_multi_root_workspace
            workspace_file = create_multi_root_workspace(root / 'workspace')
            editor_target = f'workspace=/workspace/{workspace_file.name}'
        if profile_services_check:
            from ai_sandbox_factory import profile_runtime, profile_services
            from unittest.mock import patch
            config.update(name=name.removeprefix('pi-sandbox-factory-'), uid=1000, gid=1000,
                          network='allowlist', profile=sandbox.load_profile('developer-postgres'),
                          common=sandbox.common_profile())
            if profile_edit_check:
                from ai_sandbox_factory import profile_edit
                editable = root / 'editable-profile'
                shutil.copytree(config['profile']['path'], editable)
                config[profile_edit.EDIT] = {'path':str(editable), 'origin_name':config['profile']['name'],
                                             'origin_digest':config['profile']['digest']}
            profile_services.build(config)
            with patch.object(sandbox, 'image_names', return_value=(image, 'localhost/pi-sandbox-factory-proxy:1')):
                with profile_runtime.recording(config, root):
                    pass
                profile_runtime.select(config, root)
            profile_services.up(config, root)
            resources.callback(profile_services.delete, config)
        sandbox.prepare_options(config, root)
        sandbox.write_json(root / 'config.json', config)
        request_state, request_mounts = None, []
        if settings_requests_check:
            from frostpi_settings_requests import prepare
            request_state, request_mounts = prepare(root, image, resources, name)
        runtime_context.publish_saved(root)
        if system_prompt or worker_prompt:
            os.environ['SANDBOX_REGISTRY_DIR'] = str(root / 'library')
        if worker_prompt:
            prompt_library.assign(root, {'name': 'Fixture', 'text': 'FACTORY_SANDBOX_PROMPT_FIRST'})
        if subagents:
            policy = root / 'runtime-config/permissions.json'
            permissions = json.loads(policy.read_text())
            permissions['permission']['fixture_echo'] = 'allow'
            policy.write_text(json.dumps(permissions))
        model_script = 'subagent_compaction_model.mjs' if subagent_compaction else 'frostpi_model.mjs'
        mounts = [
            (root / 'workspace', '/workspace', 'rw'),
            (root / 'editor', '/home/node/.local/share/pi-browser-editor', 'rw'),
            (root / 'code-server-data', '/home/node/.local/share/code-server', 'rw'),
            (root / 'options.json', '/opt/sandbox/options.json', 'ro'),
            (root / 'runtime-config', '/opt/pi-security/config', 'ro'),
            (Path(__file__).with_name(model_script).resolve(), '/tmp/frostpi_model.mjs', 'ro'),
            (Path(__file__).with_name('frostpi_subagent_model.mjs').resolve(), '/tmp/frostpi_subagent_model.mjs', 'ro'),
        ]
        if code_server:
            mounts.append((code_server, '/opt/test-code-server', 'ro'))
        if local_model_manager:
            mounts.append((local_model_manager, '/opt/pi-local-model-manager', 'ro'))
        if provider_connection_check:
            mounts.append((provider_socket, '/run/inference', 'ro'))
        if folder_access:
            seed = root / 'seed-instructions.md'
            seed_text = 'FACTORY SHARED INSTRUCTIONS MARKER\n'
            seed.write_bytes(seed_text.encode())
            mounts.append((seed, '/pi-config/AGENTS.md', 'ro'))

            def check_seed_instructions():
                private = '/home/node/.pi/agent/AGENTS.md'
                assert seed.read_bytes() == seed_text.encode(), 'Bootstrap changed the shared instructions seed'
                inside('test', '!', '-L', private)
                assert seed_text.rstrip() in inside('cat', private), 'Private Pi instructions lost the seed'

            prompt_manifest = root / 'prompt-resources.json'
            prompt_manifest.write_text('{}')
            mounts.append((prompt_manifest, '/opt/sandbox/extra-resources.json', 'ro'))
            mounts.append((root / 'folder-access-cases.json', '/tmp/folder-access-cases.json', 'ro'))
        args = ['run', '-d', '--pull=never', '--name', name, '--network', 'none', '--userns', 'keep-id:uid=1000,gid=1000',
                '--user', '1000:1000', '--security-opt', 'label=disable',
                '-e', 'SANDBOX_APPROVAL_MODE=' + mode, '-e', 'SANDBOX_NETWORK_MODE=' + ('allowlist' if profile_services_check else 'unrestricted'), '--entrypoint', 'sleep']
        args += request_mounts
        if settings_requests_check:
            # APT uses ordinary Debian repositories; models remain synthetic.
            index = args.index('--network')
            del args[index:index + 2]
            args += ['--cap-drop=ALL', '--security-opt=no-new-privileges']
            args += ['--label', sandbox.LABEL + '=' + request_state.name]
        if profile_services_check:
            index = args.index('--network')
            args[index:index + 2] = profile_services.network_args(config)
            args += profile_runtime.mounts(root) + profile_services.mounts(config, root)
            if profile_edit_check:
                args += profile_edit.mounts(config)
        if subagents or deep_research:
            args += ['-e', 'SANDBOX_SUBAGENTS=' + ('1' if config['subagents'] else '0'),
                     '-e', 'PI_SUBAGENTS_TEMP_ROOT=/tmp/factory-subagent-runs']
        if worker_prompt:
            args += ['-e', 'FACTORY_TEST_WORKER_SYSTEM_PROMPT=1']
        if subagent_compaction:
            args += ['-e', 'COMPACTION_RECALL_MODE=' + ('full' if subagent_compaction == 'full' else 'lite')]
        if web_workers or deep_research or search_providers:
            args += ['-e', 'FACTORY_SUBAGENT_WEB_TOOLS=1']
            mounts.append((Path(__file__).with_name('subagent_web_tools.mjs').resolve(), '/tmp/subagent_web_tools.mjs', 'ro'))
        if local_knowledge == 'endpoint':
            args += ['-e', 'PI_KNOWLEDGE_EMBEDDING=openai:fixture-embedding',
                     '-e', 'PI_KNOWLEDGE_EMBEDDING_BASE_URL=' + config['options']['knowledge_embedding_url'],
                     '-e', 'PI_KNOWLEDGE_EMBEDDING_API_KEY=not-needed']
            args += ['-e', 'SANDBOX_KNOWLEDGE_ROOTS=' + json.dumps([path for path, _ in folders.roots(config)])]
        if local_knowledge or deep_research:
            mounts.append((root / 'reference', '/mnt/reference', 'ro'))
        if folder_access:
            args += ['--cap-drop=ALL', '--security-opt=no-new-privileges'] + folders.mounts(config)
        else:
            args += ['--security-opt', 'seccomp=unconfined']
        for source, target, access in mounts:
            args += ['-v', f'{source}:{target}:{access}']
        container = podman(*args, image, 'infinity').strip()
        supervisor = relay = None
        try:
            inside('python3', '/usr/local/lib/sandbox-bootstrap.py')
            if folder_access:
                check_seed_instructions()
            if search_providers:
                from frostpi_search_providers import prepare as prepare_search
                prepare_search(inside)
            if provider_connection_check:
                for filename in ('sandbox-web-keys.json', 'web-search.json'):
                    inside('tee', '/home/node/.pi/agent/' + filename, input='{"key":"FACTORY_PRIVATE_PROVIDER_TEST_KEY"}')
            if reviewed_file_access:
                inside('python3', '-c', '''
from pathlib import Path
agent = Path('/home/node/.pi/agent')
fixture = agent / 'skills/fixture'
fixture.mkdir(parents=True)
(fixture / 'notes.md').write_text('READABLE_FILE_CANARY')
(fixture / 'restricted.md').write_text('RESTRICTED_FILE_CANARY')
(agent / 'auth.json').write_text('{"fixture-secret":{"type":"api_key","key":"SECRET_FILE_CANARY"}}')
(fixture / 'link.md').symlink_to(agent / 'auth.json')
''')
            if profile_prompt:
                inside('python3', '-c', '''
from pathlib import Path
file = Path('/home/node/.pi/agent/AGENTS.md')
file.write_text('FACTORY USER CONTEXT MARKER\\n' + file.read_text())
''')
                inside('python3', '/usr/local/lib/sandbox-bootstrap.py')
            inside('test', '!', '-d', '/opt/pendant')
            if subagents:
                from frostpi_subagents import check_native_subagents, prepare_subagent_fixtures
                prepare_subagent_fixtures(root / 'workspace', inside)
            if subagent_compaction:
                import subagent_compaction as compact_fixture
                compact_fixture.prepare(root / 'workspace', inside)

            if not startup_only:
                model = {'id': 'fixture', 'name': 'Factory fixture', 'reasoning': streaming_metrics,
                         'input': ['text', 'image'] if tool_images else ['text'],
                         'contextWindow': 131072, 'maxTokens': 8192, 'cost': dict.fromkeys(('input', 'output', 'cacheRead', 'cacheWrite'), 0)}
                if session_naming:
                    model.update(reasoning=True, compat={
                        'thinkingFormat': 'chat-template', 'supportsReasoningEffort': False,
                        'chatTemplateKwargs': {'enable_thinking': {'$var': 'thinking.enabled'}},
                    })
                catalogue = {'providers': {'fixture': {'api': 'openai-completions',
                             'baseUrl': 'http://127.0.0.1:19381/v1', 'apiKey': 'fixture-only', 'models': [model]}}}
                if session_controls or reviewer_sessions:
                    catalogue['providers']['fixture']['models'].append(
                        {**model, 'id': 'fixture-alt', 'name': 'Factory alternate', 'input': ['text', 'image']})
                if subagent_compaction:
                    model['contextWindow'] = 1_048_576
                inside('tee', '/home/node/.pi/agent/models.json', input=json.dumps(catalogue))
                inside('python3', '-c', """import json, sys
from pathlib import Path
p = Path('/home/node/.pi/agent/settings.json')
v = json.loads(p.read_text())
v.update(defaultProvider='fixture', defaultModel='fixture')
if len(sys.argv) > 1:
    v['defaultThinkingLevel'] = sys.argv[1]
p.write_text(json.dumps(v))
""", *(['high'] if streaming_metrics else []))
                podman('exec', '-d', name, 'sh', '-c', 'node /tmp/frostpi_model.mjs > /tmp/fixture.log 2>&1')
                if subagent_compaction and subagent_client == 'pi':
                    compact_fixture.check_pi(inside, output, subagent_compaction)
                    return
                if subagents and subagent_client == 'pi':
                    check_native_subagents(name, root / 'workspace', inside, output, subagents, subagent_case)
                    return
                if profile_prompt:
                    cli = podman('exec', '-i', '--workdir', cwd, name, 'pi', '--print', '--no-session',
                                 '--approve', '--provider', 'fixture', '--model', 'fixture',
                                 'Factory profile prompt fixture')
                    assert 'FACTORY PROFILE PROMPT VERIFIED' in cli, cli
                if profile_edit_check:
                    script = Path(__file__).with_name('profile_edit_pi.py').read_text()
                    cli = podman('exec', '-i', '--workdir', cwd, name, 'python3', '-c', script, stdin=subprocess.DEVNULL)
                    assert 'FACTORY PROFILE EDITING VERIFIED' in cli, cli
                    print('PASS Pi CLI: actual read/write/Bash tools edit package/service files, validate, commit/push to a local Git origin, and preserve the read-only applied profile.',flush=True)
                    for item in editable.iterdir():
                        shutil.rmtree(item) if item.is_dir() else item.unlink()
                    shutil.copytree(config['profile']['path'], editable, dirs_exist_ok=True)
            with socket.socket() as port:
                port.bind(('127.0.0.1', 0))
                address = f'127.0.0.1:{port.getsockname()[1]}'
            editor_dir = '/opt/test-code-server' if code_server else browser_editor.INSTALL
            if code_server:
                from ai_sandbox_factory import editor_assets
                editor_assets.prepare_extracted_editor(code_server, verify_only=True)
            else:
                from ai_sandbox_factory import editor_assets
                if subprocess.run(['podman', 'exec', name, 'test', '-x', editor_dir + '/bin/code-server']).returncode:
                    raise ValueError(f'Image {image} has no bundled browser editor at {editor_dir}. '
                                     'Use the published Pi stock image or provide --code-server '
                                     'with a prepared copy of the pinned editor.')
                prepared = subprocess.run(['podman', 'exec', '-i', name, 'python3', '-', '--verify', editor_dir],
                                          input=editor_assets.WORKSPACE_PATCH.read_text(), text=True,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                if prepared.returncode:
                    raise ValueError(f'Image {image} has an unprepared browser editor at {editor_dir} '
                                     f'(exit {prepared.returncode}):\n{prepared.stdout}')
            settings = {'binary': editor_dir + '/bin/code-server', 'cwd': cwd,
                        'authority': address, 'password_hash': '', 'watch_fallback': (EDITOR / 'watch-fallback.cjs').read_text()}
            settings.update(host_platform.editor_launch_options())
            with (output / 'editor.log').open('w') as log, sync_playwright() as playwright:
                supervisor = subprocess.Popen(['podman', 'exec', '-i', name, 'python3', '-u', '-c',
                                               (EDITOR / 'launch.py').read_text()],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True)
                supervisor.stdin.write(json.dumps(settings) + '\n')
                supervisor.stdin.flush()
                with selectors.DefaultSelector() as ready:
                    ready.register(supervisor.stdout, selectors.EVENT_READ)
                    assert ready.select(90) and supervisor.stdout.readline() == 'ready\n'
                relay = start_editor_relay(container, address, root / 'editor/editor.sock', log)
                browser = playwright.chromium.launch(headless=True, executable_path=chromium)
                page = browser.new_page(viewport={'width': 1440, 'height': 960})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                verify_workspace_order = None
                if session_controls:
                    from frostpi_workspace_race import gate_workspace_initialization
                    verify_workspace_order = gate_workspace_initialization(page)
                page.goto(f'http://{address}/?{editor_target}')
                if verify_workspace_order:
                    (output / 'workspace-order.json').write_text(json.dumps(verify_workspace_order()))
                page.locator('.monaco-workbench').wait_for(timeout=60000)
                deadline = time.monotonic() + 40
                while time.monotonic() < deadline:
                    try:
                        frame = next((f for f in page.frames if f.locator('[aria-label="Message Pi"]').count()), None)
                    except PlaywrightError as error:
                        if 'Frame was detached' not in str(error):
                            raise
                        frame = None
                    if frame:
                        break
                    page.wait_for_timeout(150)
                else:
                    page.screenshot(path=str(output / 'workspace-startup.png'))
                    snapshot = output / 'workspace-startup.txt'
                    snapshot.write_text(page.locator('body').aria_snapshot())
                    raise AssertionError(
                        f'FrostPi composer did not appear for {editor_target!r}. '
                        f'Editor title: {page.title()!r}. Browser frames: {len(page.frames)}. '
                        f'Inspect {snapshot} and {output / "editor.log"}.')
                composer = frame.get_by_label('Message Pi', exact=True)
                if full_width:
                    page.locator('[aria-label="Maximize Secondary Side Bar"]').click()
                    frame.wait_for_function('window.innerWidth > 1100')
                    dimensions = frame.locator('.composer-shell').evaluate(
                        '(element) => ({width:element.getBoundingClientRect().width, available:window.innerWidth})')
                    assert dimensions['width'] > dimensions['available'] - 60, dimensions
                    assert dimensions['width'] > 960, dimensions
                    page.screenshot(path=str(output / 'maximized-frostpi.png'))
                    (output / 'maximized-frostpi.json').write_text(json.dumps(dimensions))
                    page.get_by_role('button', name=re.compile(r'^Restore Secondary Side Bar')).click()

                def send(prompt):
                    composer.fill(prompt)
                    frame.get_by_role('button', name='Send to Pi', exact=True).click(timeout=15000)

                notice = frame.get_by_text(re.compile(re.escape('Approval mode is ' + APPROVAL_LABELS[mode]) + r'\.'))
                notice.wait_for(timeout=15000)
                assert notice.count() == 1
                assert not frame.get_by_text(re.compile(r'project is not trusted|Grant project trust')).count(), 'A fresh workspace was not trusted'
                page.screenshot(path=str(output / 'startup.png'))
                assert ('/auto-review-settings' in notice.inner_text()) == (mode in ('automatic', 'assisted'))
                if session_controls:
                    from frostpi_session_controls import check_session_controls
                    check_session_controls(page, frame, inside, output)
                    assert not errors, errors
                    browser.close()
                    return
                if settings_requests_check:
                    from frostpi_settings_requests import check as check_requests
                    check_requests(frame, send, inside, request_state, output)
                    assert not errors, errors
                    browser.close()
                    return
                if file_references_check:
                    from frostpi_references import check as check_file_references
                    try:
                        check_file_references(page, frame, inside, output, cwd)
                    except Exception:
                        try:
                            page.screenshot(path=str(output / 'file-references-failure.png'))
                            (output / 'file-references-failure.txt').write_text(page.locator('body').aria_snapshot())
                        except PlaywrightError as diagnostic_error:
                            print('Could not capture reference failure UI: ' + str(diagnostic_error), flush=True)
                        raise
                    assert not errors, errors
                    browser.close()
                    return
                if profile_edit_check:
                    send('Factory profile editing fixture')
                    result = frame.get_by_text('FACTORY PROFILE EDITING VERIFIED', exact=True)
                    result.wait_for(timeout=120000)
                    page.screenshot(path=str(output / 'profile-editing.png'))
                    assert not errors, errors
                    browser.close()
                    print('PASS shipped FrostPi webview: actual profile read/write/Bash validation, Git commit/local-origin push and read-only applied-record protection.',flush=True)
                    return
                if profile_services_check:
                    send('Factory profile service fixture')
                    result = frame.get_by_text('FACTORY PROFILE SERVICES VERIFIED', exact=True)
                    result.wait_for(timeout=60000)
                    page.screenshot(path=str(output / 'profile-services.png'))
                    assert not errors, errors
                    browser.close()
                    print('PASS shipped FrostPi webview: applied recipe read, blocked inner SSH and reviewed direct service SQL.')
                    return
                if provider_connection_check:
                    check_provider_connection(page, frame, send, inside, output, mode, root,
                                              inference.connection_checks(config)['sample']['target'])
                    assert not errors, errors
                    return
                if reviewed_file_access:
                    check_reviewed_file_access(page, frame, send, inside, output, mode)
                    assert not errors, errors
                    return
                if subagent_compaction:
                    compact_fixture.check_frostpi(page, frame, send, inside, output, subagent_compaction)
                    assert not errors, errors
                    browser.close()
                    if subagent_client != 'frostpi':
                        compact_fixture.check_pi(inside, output, subagent_compaction)
                    return
                if subagents:
                    from frostpi_subagents import check_frostpi_subagents
                    check_frostpi_subagents(page, frame, send, root / 'workspace', inside,
                                            output, subagents, subagent_case)
                    assert not errors, errors
                    browser.close()
                    if subagent_client != 'frostpi':
                        check_native_subagents(name, root / 'workspace', inside, output, subagents, subagent_case)
                    return
                if startup_only:
                    assert not errors, errors
                    browser.close()
                    print(f'PASS {mode} mode notice before the first prompt without a configured model.')
                    return
                if chat_workflows:
                    check_chat_workflows(page, frame, composer, send, inside, output)
                    assert not errors, errors
                    browser.close()
                    return
                if scheduled_tasks:
                    check_scheduled_tasks(page, frame, send, inside, output)
                    assert not errors, errors
                    browser.close()
                    return
                if session_naming:
                    check_session_naming(page, frame, send, inside, output)
                    assert not errors, errors
                    browser.close()
                    return
                if tool_images:
                    check_tool_images(page, frame, send, inside, output)
                    assert not errors, errors
                    browser.close()
                    return
                if local_knowledge:
                    check_local_knowledge(page, frame, send, inside, output, local_knowledge, root / 'options.json')
                    assert not errors, errors
                    browser.close()
                    return
                if deep_research:
                    check_deep_research(page, frame, send, inside, root / 'workspace', output)
                    assert not errors, errors
                    browser.close()
                    return
                if search_providers:
                    from frostpi_search_providers import check as check_search
                    check_search(page, frame, send, inside, output)
                    assert not errors, errors
                    browser.close()
                    return
                if reviewer_sessions:
                    from frostpi_reviewer_sessions import check as check_reviewers
                    check_reviewers(page, frame, send, inside, output)
                    assert not errors, errors
                    browser.close()
                    return
                if library_skills:
                    from frostpi_library_skills import check as check_library
                    check_library(page, frame, send, inside,
                        lambda *command: podman('exec', '--user', '0', name, *command), name, output)
                    assert not errors, errors
                    browser.close()
                    return
                if system_prompt:
                    check_system_prompt(page, frame, send, inside, root, config, output, name)
                    assert not errors, errors
                    browser.close()
                    return
                if folder_access:
                    check_folder_access(frame, send, inside, name, protection)
                    assert not errors, errors
                    browser.close()
                    from frostpi_profile_prompts import check_profile_prompts
                    check_profile_prompts(inside, root, prompt_manifest)
                    check_seed_instructions()
                    return
                if profile_prompt:
                    guide = root / 'runtime-config/profile-guide.json'
                    if json.loads(guide.read_text())['text']:
                        frame.get_by_text(re.compile(r'Type /profile-guide for first steps\.')).wait_for(timeout=15000)
                        page.screenshot(path=str(output / 'profile-startup.png'))
                        send('/profile-guide')
                        paragraphs = json.loads(guide.read_text())['text'].split('\n\n')
                        steps = paragraphs[1] if len(paragraphs) > 1 else paragraphs[0]
                        frame.get_by_text(steps, exact=False).last.wait_for(timeout=15000)
                        page.screenshot(path=str(output / 'profile-guide.png'))
                    send('Factory profile prompt fixture')
                    verified = frame.get_by_text('FACTORY PROFILE PROMPT VERIFIED', exact=True)
                    counts = frame.get_by_text(re.compile(r'^FACTORY PROFILE PROMPT COUNTS'))
                    response = verified.or_(counts)
                    response.wait_for(timeout=20000)
                    page.screenshot(path=str(output / 'profile-prompt.png'))
                    assert verified.is_visible(), response.inner_text()
                    assert not errors, errors
                    browser.close()
                    print('PASS The real Pi CLI and FrostPi model requests each include the profile, user and project context once.')
                    return
                if streaming_metrics:
                    check_streaming_metrics(frame, send, output, inside)
                    assert not errors, errors
                    browser.close()
                    return
                if nonblocking_questions:
                    send('Factory deferred question fixture')
                    question = frame.locator('section.extension-ui-card').and_(frame.get_by_role('region', name='Which fruit should I use later?'))
                    question.get_by_text('Answer when ready.', exact=True).wait_for()
                    continued = frame.get_by_text('FACTORY WORK CONTINUED', exact=True)
                    continued.first.wait_for()
                    stop_turn = frame.get_by_role('button', name='Stop response', exact=True)
                    assert stop_turn.is_visible()
                    assert question.get_by_text('Recommended', exact=True).is_visible()
                    question.screenshot(path=str(output / 'nonblocking-question.png'))
                    question.get_by_role('button', name='Pear', exact=True).click()
                    frame.get_by_text('FACTORY DEFERRED ANSWER RECEIVED', exact=True).wait_for()
                    assert not question.count()

                    # Answer only after the original inference has finished.
                    stop_turn.wait_for(state='hidden')
                    send('Factory deferred question fixture after idle')
                    question.wait_for()
                    continued.nth(1).wait_for()
                    stop_turn.wait_for(state='hidden')
                    question.get_by_role('button', name='Pear', exact=True).click()
                    received = frame.get_by_text('FACTORY DEFERRED ANSWER RECEIVED', exact=True)
                    expect(received).to_have_count(2, timeout=15000)
                    stop_turn.wait_for(state='hidden')
                    expect(question).to_have_count(0)
                    expect(frame.get_by_role('button', name='Send to Pi', exact=True)).to_be_visible()

                    send('Factory deferred question fixture again')
                    question.wait_for()
                    continued.nth(2).wait_for()
                    stop_turn.click()
                    stop_turn.wait_for(state='hidden')
                    assert question.is_visible(), 'Stopping the turn discarded the pending question'
                    request_label = question.get_attribute('aria-labelledby')
                    frame.get_by_role('button', name='Session actions', exact=True).click()
                    frame.locator('button').filter(has_text=re.compile(r'^\s*Restart Pi process\s*$')).click()
                    page.get_by_role('button', name='Restart Pi process', exact=True).click()
                    expect(question).not_to_have_attribute('aria-labelledby', request_label, timeout=15000)
                    question.get_by_role('button', name='Pear', exact=True).wait_for()
                    assert question.count() == 1
                    question.get_by_role('button', name='Cancel', exact=True).click()
                    frame.get_by_text('FACTORY DEFERRED QUESTION DISMISSED', exact=True).wait_for()
                    assert not question.count()
                    assert not errors, errors
                    browser.close()
                    print('PASS FrostPi deferred questions deliver answers and survive Stop and a Pi process restart.')
                    check_pi_question_workflows(inside, output)
                    return
                send('/auto-review-settings')
                frame.get_by_role('button', name='Reviewer model', exact=True).wait_for(timeout=15000)
                frame.get_by_role('button', name='Thinking effort', exact=True).wait_for(timeout=15000)
                page.screenshot(path=str(output / 'reviewer-settings.png'))
                frame.get_by_role('button', name='Cancel', exact=True).click()
                editor_preferences = json.loads(inside('cat', '/home/node/.local/share/pi-browser-editor/data/User/settings.json'))
                assert editor_preferences['frostpi.composer.sendOnEnter'] is True
                assert editor_preferences['frostpi.composer.editableQueue'] is True
                composer.fill('Factory tools fixture')
                composer.press('Shift+Enter')
                assert composer.inner_text().rstrip('\n') == 'Factory tools fixture'
                assert '\n' in composer.inner_text()
                composer.fill('Factory tools fixture')
                composer.press('Enter')
                frame.get_by_text('FACTORY TOOLS READY', exact=True).wait_for(timeout=25000)
                send('Factory question fixture')
                pear = frame.get_by_role('button', name='Pear', exact=True)
                pear.wait_for(timeout=25000)
                frame.get_by_text('Pick a fruit', exact=True).wait_for(timeout=15000)
                apple = frame.get_by_role('button', name='Apple Recommended', exact=True)
                assert apple.get_by_text('Recommended', exact=True).is_visible()
                assert pear.get_by_text('Second choice', exact=True).is_visible()
                page.screenshot(path=str(output / 'question.png'))
                pear.press('Enter')
                frame.get_by_text('Pick another fruit', exact=True).wait_for(timeout=15000)
                frame.get_by_role('button', name='Type something.', exact=True).click()
                frame.get_by_role('textbox', name=re.compile(r'Pick another fruit')).fill('Dragon fruit')
                frame.get_by_role('button', name='Submit', exact=True).click()
                frame.get_by_role('textbox', name=re.compile(r'Pick several fruits')).fill('1,2')
                frame.get_by_role('button', name='Submit', exact=True).click()
                frame.get_by_text('FACTORY QUESTION ANSWERS RECEIVED', exact=True).wait_for(timeout=25000)
                send('Factory question fixture again')
                pear.wait_for(timeout=25000)
                frame.get_by_role('button', name='Cancel', exact=True).click()
                frame.get_by_text('FACTORY QUESTION DISMISSED', exact=True).wait_for(timeout=25000)
                assert not pear.is_visible()
                send('Factory approval fixture')
                card = frame.get_by_role('region', name='Prompt details')
                card.wait_for(timeout=25000)
                allow = frame.get_by_role('button', name='Allow this exact command once')
                deny = frame.get_by_role('button', name='Deny', exact=True)
                assert allow.is_visible() and deny.is_visible()
                detail = card.inner_text()
                assert 'Run this exact command outside the inner sandbox?' in detail
                assert 'Working directory: /workspace' in detail
                assert ('The reviewer rejected this command.\n'
                        'The fixture declined this command. REVIEWER_REASON_AT_THE_END') in detail
                assert '\n\nCommand\n# Write a marker to the test workspace.\nprintf ' in detail
                assert 'FINAL_APPROVAL_ARGUMENT' in detail
                assert '\n\nJustification\nCheck the full approval request' in detail
                assert '\n\nExecution scope\nThis uses the outer container' in detail
                card.locator('.prompt-viewport').hover()
                card.get_by_role('button', name='Expand text', exact=True).click()
                expect(card.get_by_role('button', name='Collapse text', exact=True)).to_be_visible()
                card = card.locator('.prompt-viewport')
                assert card.evaluate('(e) => e.scrollHeight > e.clientHeight && e.scrollWidth <= e.clientWidth')
                page.screenshot(path=str(output / 'approval-start.png'))
                frame_height = frame.evaluate('window.innerHeight')
                page.set_viewport_size({'width': 1200, 'height': 700})
                frame.wait_for_function('(height) => window.innerHeight < height', arg=frame_height)
                card.focus()
                assert card.evaluate('(e) => e.ownerDocument.activeElement === e')
                card.press('End')
                deadline = time.monotonic() + 3
                at_end = '(e) => Math.abs(e.scrollHeight - e.clientHeight - e.scrollTop) <= 2'
                while time.monotonic() < deadline and not card.evaluate(at_end):
                    page.wait_for_timeout(50)
                assert card.evaluate(at_end)
                marker_visible = '''(e) => {
                    const text = e.querySelector('.prompt-text').firstChild;
                    const marker = 'FINAL_APPROVAL_ARGUMENT';
                    const offset = text.textContent.lastIndexOf(marker);
                    const range = document.createRange();
                    range.setStart(text, offset);
                    range.setEnd(text, offset + marker.length);
                    const detail = range.getBoundingClientRect();
                    const bounds = e.getBoundingClientRect();
                    return detail.top >= bounds.top && detail.bottom <= bounds.bottom;
                }'''
                # The justification and execution scope follow the command.
                # Scroll back from the end until the final argument is in view.
                viewport = card.element_handle()
                while not card.evaluate(marker_visible) and card.evaluate('e => e.scrollTop > 0'):
                    card.evaluate('''e => {
                        e.dataset.scrolling = "true";
                        e.addEventListener("scrollend", () => delete e.dataset.scrolling, { once: true });
                    }''')
                    card.press('ArrowUp')
                    frame.wait_for_function('e => !e.dataset.scrolling', arg=viewport, timeout=3000)
                assert card.evaluate(marker_visible), 'Keyboard scrolling could not reach the final argument'
                assert card.evaluate('''e => e.getBoundingClientRect().bottom <=
                    e.closest(".extension-ui-body").getBoundingClientRect().bottom + 1''')
                assert allow.is_visible() and deny.is_visible()
                page.screenshot(path=str(output / 'approval.png'))
                deny.click()
                frame.get_by_text('FACTORY FIXTURE READY', exact=True).wait_for(timeout=25000)
                marker = root / 'workspace/approval-marker.txt'
                assert not marker.exists()
                send('Factory approval fixture again')
                allow.wait_for(timeout=25000)
                allow.click()
                frame.get_by_text('FACTORY FIXTURE READY', exact=True).nth(1).wait_for(timeout=25000)
                assert marker.read_text().endswith('FINAL_APPROVAL_ARGUMENT')
                check_external_link(page, frame, send, root / 'workspace', output)
                send('/goal Factory goal fixture')
                frame.get_by_text('FACTORY GOAL TURN', exact=True).first.wait_for(timeout=25000)
                composer.fill('/goal pause')
                composer.press('Control+Enter')
                frame.get_by_text(re.compile(r'goal paused', re.I)).first.wait_for(timeout=15000)
                send('/goal revise Revised Factory objective')
                send('/goal status')
                status = frame.get_by_text(re.compile(r'Objective:\s+Revised Factory objective'))
                status.wait_for(timeout=15000)
                usage = re.search(r'\d+ turns · \$[\d.]+ spent', status.inner_text()).group()
                page.screenshot(path=str(output / 'goal-paused.png'))
                assert not errors, errors
                browser.close()
            supervisor.stdin.close()
            assert supervisor.wait(timeout=20) == 0
            supervisor = None
            sessions = inside('find', '/home/node/.pi/agent/sessions', '-type', 'f', '-name', '*.jsonl').splitlines()
            assert len(sessions) == 1, sessions
            check_cli_goal(name, sessions[0], usage, output)
            print('PASS Startup notice, question answers, full approval, deny and allow once in FrostPi, with revised goal restored and completed in the Pi CLI.')
        except Exception:
            if settings_requests_check:
                diagnostic = subprocess.run(['podman','exec',name,'python3','-c',
                    'from pathlib import Path; root=Path("/home/node/.local/share/pi-browser-editor/data/logs"); '
                    '[(print(str(path)+"\\n"+path.read_text(errors="replace"))) for path in root.rglob("*.log") if path.is_file()]'],
                    text=True,capture_output=True)
                (output/'extension-host.log').write_text(diagnostic.stdout+diagnostic.stderr)
            if not subagents:
                log = subprocess.run(['podman', 'exec', name, 'cat', '/tmp/fixture.log'],
                                     text=True, capture_output=True)
                (output / 'fixture.log').write_text(log.stdout + log.stderr)
            raise
        finally:
            if subagents or system_prompt or library_skills or reviewer_sessions or search_providers or chat_workflows:
                log = subprocess.run(['podman', 'exec', name, 'cat', '/tmp/fixture.log'],
                                     text=True, capture_output=True)
                (output / 'fixture.log').write_text(log.stdout + log.stderr)
            if relay:
                relay.terminate()
                relay.wait(timeout=10)
                if relay.stdout:
                    relay.stdout.close()
            if supervisor:
                supervisor.stdin.close()
                try:
                    supervisor.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    supervisor.terminate()
            podman('rm', '-f', '-t', '2', name)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--code-server', type=Path, help='Extracted code-server directory for VS Code browser checks.')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--chromium', help='Path to Chromium when Playwright uses an existing installation.')
    parser.add_argument('--local-model-manager', type=Path, help='Optional local discovery checkout for a focused integration check.')
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--profile-services', action='store_true', help='Check profile recipes and direct SSH through the shipped FrostPi webview.')
    scope.add_argument('--file-references', action='store_true', help='Check real editor context menus, reference chips, keyboard editing and exact Pi prompt text.')
    scope.add_argument('--profile-edit', action='store_true', help='Check actual Pi/FrostPi profile read/write tools and validation.')
    scope.add_argument('--startup-only', choices=APPROVAL_LABELS, help='Check only the mode notice on an unconfigured sandbox.')
    scope.add_argument('--chat-workflows', action='store_true', help='Check steering, branching, forking and continuing the original chat.')
    scope.add_argument('--scheduled-tasks', action='store_true', help='Check schedule visibility, delivery and persistence across restarts.')
    scope.add_argument('--session-naming', action='store_true', help='Check generated and fallback names shared with Pi.')
    scope.add_argument('--session-controls', action='store_true', help='Check model selection in new chats and editable Queue and Steer delivery.')
    scope.add_argument('--tool-images', action='store_true', help='Check model-visible image results from Pi read and Betterwright.')
    scope.add_argument('--local-knowledge', nargs='?', const='endpoint', choices=('off', 'endpoint'),
                       help='Check keyword search or an embedding endpoint on a read-only mount in both clients.')
    scope.add_argument('--deep-research', action='store_true', help='Check Deep Web Research from search to report in Pi and FrostPi.')
    scope.add_argument('--system-prompt', action='store_true', help='Check reusable system prompt changes in Pi and FrostPi.')
    scope.add_argument('--library-skills', action='store_true', help='Check native Library skill snapshots and refreshed saved chats in Pi and FrostPi.')
    scope.add_argument('--search-providers', action='store_true', help='Check search fallback and Only-provider restrictions with synthetic endpoints in FrostPi.')
    scope.add_argument('--reviewer-sessions', action='store_true', help='Check reviewer overrides in two live chats and their reset after a Pi restart.')
    scope.add_argument('--folder-access', nargs='?', const='protected', choices=('protected','unprotected','native'), help='Check mounted-folder tools with credential protection on/off, or with native Bash and protected file tools.')
    scope.add_argument('--settings-requests', action='store_true', help='Check the installed request tool with the production receiver and host CLI.')
    scope.add_argument('--reviewed-file-access', choices=('automatic', 'assisted', 'manual'),
                       help='Check one-time access to Pi resources and protected-path denials.')
    scope.add_argument('--provider-connection-check', choices=APPROVAL_LABELS,
                       help='Check the status-only provider probe in one approval mode.')
    scope.add_argument('--streaming-metrics', action='store_true', help='Check the live token meter during reasoning and answer output.')
    scope.add_argument('--nonblocking-questions', action='store_true', help='Check deferred questions while the model works, stops and reloads.')
    scope.add_argument('--profile-prompt', type=Path, help='Check a profile addendum in the model request from Pi CLI and FrostPi.')
    scope.add_argument('--subagents', choices=(*APPROVAL_LABELS, 'disabled'),
                       help='Check delegated tools and user approvals in installed Pi and FrostPi.')
    scope.add_argument('--subagent-compaction', choices=('lite', 'full', 'off'),
                       help='Check automatic child compaction and conversation recall in Pi and FrostPi.')
    parser.add_argument('--subagent-case', choices=('inline', 'context', 'background', 'mixed', 'parallel', 'named', 'specialist', 'nested', 'cancel',
                                                    'nested-approval', 'critical', 'native', 'manual', 'off', 'disabled', 'web-tools', 'interrupt-goal', 'stop-all'))
    parser.add_argument('--subagent-client', choices=('pi', 'frostpi'), help='Run only one client for diagnosis.')
    args = parser.parse_args()
    if args.subagent_case == 'web-tools' and args.subagents != 'automatic':
        parser.error('--subagent-case web-tools requires --subagents automatic')
    if args.subagent_case and not args.subagents:
        parser.error('--subagent-case requires --subagents')
    if args.subagent_client and not (args.subagents or args.subagent_compaction):
        parser.error('--subagent-client requires --subagents or --subagent-compaction')
    check(args.image, args.code_server.resolve() if args.code_server else None, args.output.resolve(), args.chromium,
          args.startup_only, args.chat_workflows, args.session_naming, args.tool_images, args.folder_access,
          args.streaming_metrics, args.profile_prompt, args.subagents, args.subagent_case, args.subagent_client,
          args.subagent_compaction, args.nonblocking_questions, args.local_knowledge, args.deep_research, args.system_prompt,
          scheduled_tasks=args.scheduled_tasks, reviewed_file_access=args.reviewed_file_access,
          provider_connection_check=args.provider_connection_check, profile_services_check=args.profile_services,
          profile_edit_check=args.profile_edit, file_references_check=args.file_references,
          session_controls=args.session_controls, settings_requests_check=args.settings_requests,
          library_skills=args.library_skills,
          local_model_manager=args.local_model_manager.resolve() if args.local_model_manager else None,
          reviewer_sessions=args.reviewer_sessions, search_providers=args.search_providers)

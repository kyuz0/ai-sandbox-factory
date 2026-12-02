"""Check saved folder and workspace redirects through the shipped toolbar and editor relay."""
import argparse
import asyncio
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from playwright.async_api import async_playwright

from ai_sandbox_factory import browser_editor, browser_shell
from ai_sandbox_factory.sandbox_options import write_json


# A single HTTP exchange on the same stdio transport that the relay gives code-server.
UPSTREAM = r"""
from http.client import parse_headers
import sys

location, toolbar = sys.argv[1:]
source = sys.stdin.buffer
method, target, _ = source.readline().decode('ascii').split()
headers = parse_headers(source)
extra = ''
if headers.get('Referer') != toolbar + '/':
    status, body = '400 Bad Request', b'Expected only the toolbar origin as referrer.'
elif method == 'GET' and target == '/':
    status, body = '302 Found', b''
    extra = 'Location: ' + location + '\r\n'
elif method == 'GET' and target == location:
    status, body = '200 OK', b'<main>Saved editor location</main>'
else:
    status, body = '404 Not Found', b'Unexpected editor request.'
response = (f'HTTP/1.1 {status}\r\n{extra}Content-Type: text/html\r\n'
            f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n')
sys.stdout.buffer.write(response.encode('ascii') + body)
"""


async def check(browser, shell, editor_url, location):
    page = await browser.new_page()
    responses = []

    def record(response):
        if response.request.is_navigation_request() and response.url.startswith(editor_url + '/'):
            responses.append((response.url[len(editor_url):], response.status))

    page.on('response', record)
    try:
        async with page.expect_response(lambda r: r.url == editor_url + location) as redirected:
            async with page.expect_response(shell.url + '/state') as initial_state:
                await page.goto(shell.pair())
            state_response = await initial_state.value
            assert state_response.ok, await state_response.text()
        response = await redirected.value
        assert response.status == 200, (responses, await response.text())
        await page.frame_locator('#editor').get_by_text('Saved editor location', exact=True).wait_for()
        assert responses == [('/', 302), (location, 200)], responses
    finally:
        await page.close()


async def run(browsers):
    with tempfile.TemporaryDirectory(prefix='factory-editor-navigation-') as folder:
        state = Path(folder)
        write_json(state / 'config.json', {'name': 'example', 'network': 'allowlist', 'options': {}})
        (state / 'allowlist.txt').write_text('example.test:443\n')
        shell = browser_shell.Shell(state)
        relay = browser_editor.Relay('a' * 64)
        relay.state = state
        async with await asyncio.start_server(shell.handle, '127.0.0.1', 0) as toolbar, \
                   await asyncio.start_server(relay.handle, '127.0.0.1', 0) as editor:
            shell.url = f'http://127.0.0.1:{toolbar.sockets[0].getsockname()[1]}'
            relay.host = f'127.0.0.1:{editor.sockets[0].getsockname()[1]}'
            runtime = {'url': 'http://' + relay.host}
            write_json(state / 'browser-editor-runtime.json', runtime)
            write_json(state / 'editor-address.json', {'toolbar_origin': shell.url})

            async def connect():
                return await asyncio.create_subprocess_exec(
                    sys.executable, '-c', UPSTREAM, location, shell.url,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)

            relay.connector = connect
            try:
                with patch.object(browser_editor, 'runtime', return_value=runtime):
                    async with async_playwright() as playwright:
                        for name in browsers:
                            browser = await getattr(playwright, name).launch()
                            try:
                                for location in ('/?folder=/workspace/project',
                                                 '/?workspace=/workspace/project.code-workspace'):
                                    await check(browser, shell, runtime['url'], location)
                                    print(f'PASS {name} followed the editor redirect to {location}', flush=True)
                            finally:
                                await browser.close()
            finally:
                await relay.close()
                await asyncio.gather(*list(shell.tasks))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', choices=('chromium', 'firefox'), nargs='+',
                        default=['chromium', 'firefox'])
    asyncio.run(run(parser.parse_args().browser))

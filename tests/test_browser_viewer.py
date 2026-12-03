import asyncio
import hashlib
import hmac
import unittest
from unittest.mock import AsyncMock, patch, Mock

from ai_sandbox_factory.browser_viewer import Viewer, route

KEY = 'b' * 64
SESSION = 'a' * 32
TOKEN = hmac.new(KEY.encode(), SESSION.encode(), hashlib.sha256).hexdigest()
BASE = f'/v/{SESSION}/{TOKEN}/'
HOST = '127.0.0.1:43210'


def request(path='', headers='', host=HOST):
    return f'GET {BASE}{path} HTTP/1.1\r\nHost: {host}\r\n{headers}\r\n'.encode()


class RouteTests(unittest.TestCase):
    def test_index_assets_and_websocket(self):
        self.assertEqual(route(request(), HOST, KEY)[1], '')
        self.assertEqual(route(request('devtools/entrypoints/inspector/inspector.js'), HOST, KEY)[1],
                         'devtools/entrypoints/inspector/inspector.js')
        headers = (f'Origin: http://{HOST}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                   'Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: aaaaaaaaaaaaaaaaaaaaaa==\r\n')
        self.assertTrue(route(request('devtools/page/ABC123', headers), HOST, KEY)[3])
        self.assertTrue(route(request('vnc', headers), HOST, KEY)[3])
        for asset in ('viewer-client.js', 'viewer-license.txt'):
            self.assertEqual(route(request(asset), HOST, KEY)[1], asset)
            with self.assertRaises(ValueError):
                route(request(asset, headers), HOST, KEY)

    def test_reject_invalid_requests(self):
        invalid = [request(host='evil.test'), request().replace(TOKEN.encode(), b'0'*64),
                   request(headers='Origin: https://evil.test\r\n'),
                   request(headers=f'Host: {HOST}\r\n'),
                   request(headers='Content-Length: 0\r\n'),
                   request(headers='Transfer-Encoding: chunked\r\n'),
                   request(headers='X-Test: bad\x00value\r\n'),
                   request('devtools/page/ABC123', 'Upgrade: websocket\r\n'),
                   request('vnc'), request('vnc', 'Upgrade: websocket\r\n'),
                   request('viewer-client.js/extra'), request('viewer-client.js/../secrets'),
                   request('json/list'), request('devtools/browser/ABC'),
                   request('devtools/../json/list'), request('devtools/%2e%2e/json/list'),
                   request('devtools//inspector.html'), request('devtools\\inspector.html'),
                   request().replace(b'GET ', b'POST ')]
        for head in invalid:
            with self.subTest(head=head), self.assertRaises(ValueError):
                route(head, HOST, KEY)


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_execs_inherit_the_configured_user(self):
        process = Mock(returncode=0)
        process.communicate = AsyncMock(return_value=(b'{}', b''))
        process.wait = AsyncMock(return_value=0)
        with patch('asyncio.create_subprocess_exec', AsyncMock(return_value=process)) as spawn:
            await self.viewer.connector(SESSION)
            await self.viewer.load_assets()
            await self.viewer.serve(Mock(), Mock())
        self.assertEqual(spawn.call_count, 5)
        for call in spawn.call_args_list:
            self.assertNotIn('--user', call.args)
            self.assertIn(self.viewer.container, call.args)
            self.assertEqual(call.args[0], 'podman')

    async def asyncSetUp(self):
        self.viewer = Viewer('podman', 'c'*64, KEY)
        self.server = await asyncio.start_server(self.viewer.handle, '127.0.0.1', 0, limit=16384)
        self.port = self.server.sockets[0].getsockname()[1]
        self.viewer.host = f'127.0.0.1:{self.port}'

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def send(self, data):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        writer.write(data)
        await writer.drain()
        result = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        await writer.wait_closed()
        return result

    async def test_eighty_concurrent_viewer_connections_are_not_dropped(self):
        from test_browser_editor import FAKE_SERVER
        import sys
        children, clients = [], []
        async def connect(session, desktop=False):
            proc = await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', FAKE_SERVER,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            children.append(proc)
            self.viewer.processes.add(proc)
            return proc
        self.viewer.connector = connect
        headers = (f'Origin: http://{self.viewer.host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                   'Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: aaaaaaaaaaaaaaaaaaaaaa==\r\n')
        try:
            for _ in range(80):
                reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
                clients.append((reader, writer))
                writer.write(request('vnc', headers, self.viewer.host))
                await writer.drain()
                self.assertIn(b'101 Switching Protocols', await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 10))
            for i, (reader, writer) in enumerate(clients):
                payload = f'viewer-{i}'.encode()
                writer.write(payload)
                await writer.drain()
                self.assertEqual(await asyncio.wait_for(reader.readexactly(len(payload)), 10), payload)
        finally:
            for _, writer in clients:
                writer.close()
                await writer.wait_closed()
            await asyncio.wait_for(asyncio.gather(*list(self.viewer.connections)), 15)
        self.assertFalse(self.viewer.connections)
        self.assertFalse(self.viewer.processes)
        self.assertTrue(all(child.returncode is not None for child in children))

    async def test_rejected_requests_do_not_spawn_connector(self):
        self.viewer.connector = AsyncMock(side_effect=AssertionError('Must not spawn'))
        for path in ('json/list', 'devtools/browser/ABC', '../', 'devtools/%2e%2e/json/list'):
            response = await self.send(request(path, host=self.viewer.host))
            self.assertIn(b'403 Forbidden', response)
        response = await self.send(request(host=self.viewer.host).replace(TOKEN.encode(), b'0'*64))
        self.assertIn(b'403 Forbidden', response)
        self.viewer.connector.assert_not_called()

    async def test_client_is_cached_without_container_exec(self):
        self.viewer.assets = {'viewer-client.js': b'/* pinned viewer fixture */'}
        self.viewer.connector = AsyncMock(side_effect=AssertionError('Must not spawn'))
        response = await self.send(request('viewer-client.js', host=self.viewer.host))
        self.assertIn(b'200 OK', response)
        self.assertIn(b'Content-Type: text/javascript', response)
        self.assertIn(b"script-src 'self'", response)
        self.assertIn(b'X-Content-Type-Options: nosniff', response)
        self.assertIn(b'/* pinned viewer fixture */', response)
        self.viewer.connector.assert_not_called()

    async def test_missing_client_is_not_forwarded_to_browser(self):
        self.viewer.connector = AsyncMock(side_effect=AssertionError('Must not spawn'))
        response = await self.send(request('viewer-client.js', host=self.viewer.host))
        self.assertIn(b'403 Forbidden', response)
        self.viewer.connector.assert_not_called()

    def test_native_viewer_escapes_page_titles(self):
        page = self.viewer.page('<img src=x onerror=alert(1)>', BASE + 'devtools/inspector.html', BASE)
        self.assertIn(b'&lt;img', page)
        self.assertNotIn(b'<img', page)
        self.assertIn(b'Live sandbox browser', page)
        self.assertIn(b'viewer-client.js', page)

    async def test_asset_failure_keeps_viewer_available(self):
        for error in (asyncio.TimeoutError(), ValueError('bad fixture output')):
            proc = Mock(returncode=None)
            proc.communicate = AsyncMock(side_effect=error)
            self.viewer.finish = AsyncMock()
            with patch('asyncio.create_subprocess_exec', AsyncMock(return_value=proc)):
                await self.viewer.load_assets()
            self.assertEqual(self.viewer.assets, {})
            self.viewer.finish.assert_awaited_once_with(proc)

    def test_zero_page_viewer_does_not_offer_dead_inspector(self):
        page = self.viewer.page('Browser', '', BASE)
        self.assertIn(b'Live sandbox browser', page)
        self.assertNotIn(b'>Inspect<', page)

    async def test_only_first_request_forwarded(self):
        # This subprocess acts as a TCP connector, returning the request it received.
        async def connect(session):
            proc = await asyncio.create_subprocess_exec(
                'python3', '-c', 'import sys; b=b"";\nwhile not b.endswith(b"\\r\\n\\r\\n"): b+=sys.stdin.buffer.read(1)\n'
                'sys.stdout.buffer.write(b"HTTP/1.1 200 OK\\r\\nContent-Type: text/plain\\r\\nSet-Cookie: drop-me\\r\\nReporting-Endpoints: drop-me\\r\\nRefresh: drop-me\\r\\nContent-Length: "+str(len(b)).encode()+b"\\r\\n\\r\\n"+b)',
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            self.viewer.processes.add(proc)
            return proc
        self.viewer.connector = connect
        data = request('devtools/inspector.html?ws=ignored',
                       'Cookie: secret\r\nAuthorization: secret\r\n', self.viewer.host)
        data += b'GET /json/close/victim HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n'
        response = await self.send(data)
        self.assertIn(b'200 OK', response)
        self.assertIn(b'GET /devtools/inspector.html HTTP/1.1', response)
        self.assertNotIn(b'/json/close', response)
        self.assertNotIn(b'secret', response)
        self.assertNotIn(b'drop-me', response)
        self.assertNotIn(b'ws=ignored', response)
        self.assertFalse(self.viewer.processes)

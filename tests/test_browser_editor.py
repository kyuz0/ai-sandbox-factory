"""Boundary checks for the browser editor relay."""
import asyncio
import hashlib
import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from ai_sandbox_factory import browser_editor as editor

HOST = '127.12.34.56:12345'


FAKE_SERVER = r"""
import os, sys, base64, hashlib
stream = sys.stdin.buffer
while True:
    head = b''
    while not head.endswith(b'\r\n\r\n'):
        line = stream.readline()
        if not line: sys.exit()
        head += line
    length = next((int(line.split(b':',1)[1]) for line in head.split(b'\r\n') if line.lower().startswith(b'content-length:')), 0)
    body = stream.read(length)
    if b'Upgrade: websocket' in head:
        key = next((line.split(b':',1)[1].strip() for line in head.split(b'\r\n') if line.lower().startswith(b'sec-websocket-key:')), b'')
        accept = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
        os.write(1, b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ' + accept + b'\r\n\r\n')
        while True:
            data = os.read(0, 65536)
            if not data: sys.exit()
            os.write(1, data)
    elif b' /echo ' in head:
        os.write(1, b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(body)).encode() + b'\r\nSet-Cookie: fixture=value; HttpOnly\r\n\r\n' + body)
    elif b' /chunked ' in head:
        os.write(1, b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nOK\r\n3\r\nend\r\n0\r\nX-Trailer: yes\r\n\r\n')
    elif head.startswith(b'HEAD '):
        os.write(1, b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n')
    else:
        os.write(1, b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK')
"""

def head(target='/', headers='', host=HOST):
    return f'GET {target} HTTP/1.1\r\nHost: {host}\r\n{headers}\r\n'.encode()


class Requests(unittest.TestCase):
    def test_editor_update_fixture_uses_current_recreate_parser_defaults(self):
        from ai_sandbox_factory import cli_lifecycle, sandbox
        from browser_editor_updates import recreate
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / 'fixture'
            state.mkdir()
            def command(args, saved, parser):
                self.assertEqual((args.command, args.name, saved), ('recreate', state.name, state))
                self.assertIsNone(args.image_source)
                self.assertIsNone(args.profile)
                self.assertIsNotNone(parser)
                self.assertEqual(args.apply_gate.parent, state)
                args.apply_gate.mkdir()
            with patch.object(sandbox.operation_locks, 'private_runtime_dir', return_value=Path(folder)), \
                    patch.object(cli_lifecycle, 'supervise') as supervise, \
                    patch.object(sandbox, 'sandbox_command', side_effect=command) as dispatch:
                recreate(state)
                recreate(state)
            self.assertEqual(dispatch.call_count, 2)
            supervise.assert_not_called()
            self.assertEqual(list(state.iterdir()), [])

    def test_replacement_does_not_open_an_editor_for_a_terminal_only_sandbox(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(editor,'runtime') as runtime:
            self.assertIsNone(editor.replacement_connection({'engine':'podman'},Path(folder)))
            runtime.assert_not_called()

    def test_replacement_captures_only_active_connection_for_the_current_container(self):
        from ai_sandbox_factory import sandbox
        info={'container':'current','url':'http://127.0.0.1:12345','preferences':{},
              'hub_url':None,'token':'private-control-token','pid':123}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(editor,'runtime',return_value=info), \
                patch.object(sandbox,'names',return_value=('workspace',)), \
                patch.object(sandbox,'inspect',return_value={'Id':'current','State':{'Running':True}}) as inspect:
            state=Path(folder)
            (state/'browser-editor-runtime.json').write_text('{}')
            snapshot=editor.replacement_connection({'engine':'podman','name':'fixture'},state)
            self.assertEqual(set(snapshot),{'url','preferences','hub_url'})
            inspect.return_value={'Id':'other','State':{'Running':True}}
            with self.assertRaisesRegex(ValueError,'another container'):
                editor.replacement_connection({'engine':'podman','name':'fixture'},state)

    def test_resume_reuses_healthy_connection_and_restarts_only_a_different_runtime(self):
        from ai_sandbox_factory import sandbox
        connection={'url':'https://127.0.0.1:12345','hub_url':'https://127.0.0.1:12346',
                    'preferences':{'password_hash':'synthetic','mode':'browser'}}
        info={'container':'new-container',**connection}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(sandbox,'inspect',return_value={'Id':'new-container'}), \
                patch.object(sandbox,'names',return_value=('workspace',)), \
                patch.object(editor,'runtime',return_value=info) as runtime, \
                patch.object(editor,'active',return_value=True), \
                patch.object(editor,'stop') as stop, patch.object(editor,'open_browser_editor') as launch:
            state=Path(folder)
            editor.resume_connection({},state,connection)
            stop.assert_not_called()
            launch.assert_not_called()
            runtime.side_effect=[{**info,'container':'old-container'},info]
            editor.resume_connection({},state,connection)
            stop.assert_called_once_with(state)
            launch.assert_called_once_with({},state,background=True,open_tab=False,
                                           connection=connection,recover=False,preferences=connection['preferences'])

    def test_browser_and_websocket_headers(self):
        editor.validate_head(head(), HOST)
        editor.validate_head(head('/?folder=/workspace', f'Origin: http://{HOST}\r\nUpgrade: websocket\r\n'), HOST)

    def test_foreign_origin_rebinding_and_invalid_headers(self):
        invalid = [head(host='attacker.test'), head(headers='Origin: https://attacker.test\r\n'),
                   head(headers='Origin: null\r\n'), head('https://attacker.test/'), head('//attacker.test/'),
                   head(headers=f'Host: {HOST}\r\n'), head(headers='Forwarded: host=attacker.test\r\n'),
                   head(headers='X-Forwarded-Host: attacker.test\r\n'), head(headers='X-Bad: x\x00y\r\n'),
                   head(headers='X-Large: ' + 'x' * 17000 + '\r\n'),
                   head(headers='Sec-Fetch-Site: cross-site\r\n'), head(headers='Sec-Fetch-Site: same-site\r\n'),
                   head(headers='Transfer-Encoding: chunked\r\n'), head(headers='Expect: 100-continue\r\n')]
        for request in invalid:
            with self.subTest(request=request[:100]), self.assertRaises(ValueError):
                editor.validate_head(request, HOST)

    def test_native_forwarded_hub_keeps_editor_host_and_origin_checks(self):
        target = '/proxy/40331/'
        editor.validate_head(head(target, f'Origin: http://{HOST}\r\nSec-Fetch-Site: same-origin\r\n'), HOST)
        for request in (head(target, host='another-sandbox.test'),
                        head(target, 'Origin: http://another-sandbox.test\r\n'),
                        head(target, 'Sec-Fetch-Site: cross-site\r\n'),
                        head(target, 'Sec-Fetch-Site: same-site\r\n')):
            with self.subTest(request=request), self.assertRaises(ValueError):
                editor.validate_head(request, HOST)

    def test_toolbar_redirect_requires_its_exact_origin_referrer(self):
        toolbar = 'http://127.0.0.2:42000'
        def navigation(target='/?folder=/workspace', *, referer=toolbar + '/', method='GET',
                       mode='navigate', destination='iframe', site='cross-site', extra=''):
            request = head(target, f'Sec-Fetch-Site: {site}\r\nSec-Fetch-Mode: {mode}\r\n'
                           f'Sec-Fetch-Dest: {destination}\r\nReferer: {referer}\r\n{extra}')
            return request.replace(b'GET ', method.encode() + b' ', 1)
        for target in ('/', '/?folder=/workspace', '/?workspace=/workspace/example.code-workspace', '/login'):
            editor.validate_head(navigation(target), HOST, toolbar_origin=toolbar)
        for changes in ({'referer':''}, {'referer':toolbar + '.evil/'},
                        {'referer':'http://127.0.0.2:42001/'}, {'referer':toolbar + '/other'},
                        {'method':'POST'}, {'mode':'cors'}, {'destination':'document'},
                        {'destination':'empty'}, {'target':'/proxy/40331/'},
                        {'target':'/static/workbench.js'}, {'extra':'Origin: null\r\n'},
                        {'extra':'Origin: http://foreign.test\r\n'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                editor.validate_head(navigation(**changes), HOST, toolbar_origin=toolbar)
        with self.assertRaises(ValueError):
            editor.validate_head(navigation(), HOST)

        worker = dict(site='same-site', destination='empty', target='/')
        editor.validate_head(navigation(**worker), HOST, toolbar_origin=toolbar, opencode=True)
        with self.assertRaises(ValueError):
            editor.validate_head(navigation(**worker), HOST, toolbar_origin=toolbar)
        for changes in ({'target': '/api/info'}, {'target': '/?redirect=1'}, {'site': 'cross-site'},
                        {'mode': 'cors'}, {'method': 'POST'}, {'referer': ''}, {'referer': toolbar + '/other'},
                        {'referer': 'http://127.0.0.2:40001/'}, {'extra': 'Origin: null\r\n'},
                        {'extra': 'Upgrade: websocket\r\n'}, {'extra': 'Content-Length: 1\r\n'}):
            with self.subTest(worker=changes), self.assertRaises(ValueError):
                editor.validate_head(navigation(**(worker | changes)), HOST, toolbar_origin=toolbar, opencode=True)

    def test_archive_integrity(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'archive'
            file.write_bytes(b'fixture')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                editor.verify_archive(file)
            with patch.object(editor, 'SHA256', hashlib.sha256(b'fixture').hexdigest()):
                self.assertEqual(editor.checked_archive(Path(folder), str(file)), file)

    def test_existing_editor_is_prepared_without_downloading_an_archive(self):
        with patch.object(editor.subprocess, 'run', return_value=Mock(returncode=0, stdout='')) as run, \
                patch.object(editor, 'checked_archive') as archive:
            editor.ensure_installation('fixture-container', Path('/unused-cache'))
        archive.assert_not_called()
        self.assertEqual(run.call_count, 2)
        command = run.call_args.args[0]
        self.assertEqual(command, ['podman', 'exec', '-i', '--user', '0', 'fixture-container',
                                   'python3', '-', editor.INSTALL])
        self.assertEqual(run.call_args.kwargs['input'], editor.editor_assets.WORKSPACE_PATCH.read_text())

    def test_installation_does_not_publish_a_stage_that_fails_preparation(self):
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            return Mock(returncode=1 if command[3:5] == ['test', '-x'] else 0)
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'code-server.tar.gz'
            archive.write_bytes(b'archive fixture')
            with patch.object(editor.subprocess, 'run', side_effect=run), \
                    patch.object(editor, 'checked_archive', return_value=archive), \
                    patch.object(editor.secrets, 'token_hex', return_value='fixture'), \
                    patch.object(editor, 'prepare_installation', side_effect=ValueError('Unrecognized editor assets')) as prepare:
                with self.assertRaisesRegex(ValueError, 'Unrecognized editor assets'):
                    editor.ensure_installation('fixture-container', Path(folder))
                prepare.assert_called_once_with('fixture-container', editor.INSTALL + '.install-fixture')
        self.assertFalse(any('mv' in command for command in commands), commands)
        self.assertEqual(commands[-1][-3:], ['rm', '-rf', editor.INSTALL + '.install-fixture'])

    def test_preparation_error_retains_the_operation_container_path_and_diagnostic(self):
        detail = 'workbench.js has SHA-256 unexpected; review the upstream correction'
        with patch.object(editor.subprocess, 'run', return_value=Mock(returncode=41, stdout=detail)):
            with self.assertRaises(ValueError) as result:
                editor.prepare_installation('fixture-container', '/opt/test-editor')
        message = str(result.exception)
        for value in ('prepare browser editor', 'fixture-container', '/opt/test-editor', 'exit 41', detail):
            self.assertIn(value, message)

    def test_reopening_an_active_editor_does_not_change_its_installed_assets(self):
        from ai_sandbox_factory import sandbox
        import fcntl
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            current = {'Id': 'a' * 64, 'State': {'Running': True}}
            preferences = editor.editor_settings.validate({'mode': 'browser'})
            info = {'container': current['Id'], 'preferences': preferences, 'url': 'http://127.0.0.1:1'}
            with patch.object(editor.host_platform, 'check_engine'), \
                    patch.object(sandbox, 'inspect', return_value=current), \
                    patch.object(sandbox, 'names', return_value=('fixture', 'gateway')), \
                    patch.object(editor, 'runtime', return_value=info), \
                    patch.object(editor, 'show_url') as show, \
                    patch.object(editor, 'ensure_installation') as install, \
                    (state / 'browser-editor.lock').open('a+') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                editor.open_browser_editor({'engine': 'podman'}, state, background=True,
                                           recover=False, preferences=preferences)
                install.assert_not_called()
                show.assert_called_once_with(info['url'], True)

    def test_running_retired_client_requires_explicit_stop(self):
        from ai_sandbox_factory import sandbox
        import fcntl
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            current = {'Id': 'a' * 64, 'State': {'Running': True}}
            info = {'container': current['Id'], 'preferences': {'mode': 'frostpi'}}
            with patch.object(editor.host_platform, 'check_engine'), \
                    patch.object(sandbox, 'inspect', return_value=current), \
                    patch.object(sandbox, 'names', return_value=('fixture', 'gateway')), \
                    patch.object(editor, 'runtime', return_value=info), \
                    patch.object(editor, 'stop') as stop, \
                    patch.object(editor, 'show_url') as show, \
                    (state / 'browser-editor.lock').open('a+') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(ValueError, 'Stop browser editor, then Open'):
                    editor.open_browser_editor({'engine': 'podman'}, state)
                stop.assert_not_called()
                show.assert_not_called()

    def test_host_session_lock(self):
        import fcntl
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            self.assertFalse(editor.active(state))
            with (state / 'browser-editor.lock').open('a+') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertTrue(editor.active(state))
            self.assertFalse(editor.active(state))


class RelayChecks(unittest.IsolatedAsyncioTestCase):
    async def test_replacement_rejects_occupied_original_address_without_port_fallback(self):
        server=await asyncio.start_server(lambda r,w:w.close(),'127.0.0.1',0)
        port=server.sockets[0].getsockname()[1]
        try:
            with tempfile.TemporaryDirectory() as folder, \
                    patch.object(asyncio.get_running_loop(),'add_signal_handler'), \
                    patch.object(editor.editor_settings,'connection',return_value=('127.0.0.1',0)):
                url=f'http://127.0.0.1:{port}'
                with self.assertRaisesRegex(ValueError,f'Cannot reconnect.*{port}.*available'):
                    await editor.serve('a'*64,'/workspace',editor.editor_settings.validate(),Path(folder),
                                       connection={'url':url})
                self.assertFalse((Path(folder)/'browser-editor-runtime.json').exists())
        finally:
            server.close()
            await server.wait_closed()

    async def test_eighty_concurrent_editor_connections_are_not_dropped(self):
        relay = editor.Relay('a' * 64)
        children = []
        async def connect():
            process = await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', FAKE_SERVER,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            children.append(process)
            return process
        relay.connector = connect
        server = await asyncio.start_server(relay.handle, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        relay.host = f'127.0.0.1:{port}'
        clients = []
        try:
            for _ in range(80):
                reader, writer = await asyncio.open_connection('127.0.0.1', port)
                clients.append((reader, writer))
                writer.write(head(headers='Upgrade: websocket\r\nConnection: Upgrade\r\n', host=relay.host))
                await writer.drain()
                self.assertIn(b'101 Switching Protocols', await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 10))
            for i, (reader, writer) in enumerate(clients):
                payload = f'connection-{i}'.encode()
                writer.write(payload)
                await writer.drain()
                self.assertEqual(await asyncio.wait_for(reader.readexactly(len(payload)), 10), payload)
        finally:
            for _, writer in clients:
                writer.close()
                await writer.wait_closed()
            server.close()
            await server.wait_closed()
            await relay.close()
        self.assertFalse(relay.tasks)
        self.assertTrue(all(child.returncode is not None for child in children))

    async def test_disconnect_drains_large_pending_response_before_reaping(self):
        relay = editor.Relay('a' * 64)
        relay.host = HOST
        # The connector forwards termination to its peer and still has to
        # flush already queued bytes before it can exit.
        code = ("import sys, signal\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "sys.stdin.buffer.readline()\n"
                "sys.stdout.buffer.write(b'HTTP/1.1 200 OK\\r\\nContent-Length: 1048576\\r\\n\\r\\n')\n"
                "sys.stdout.buffer.write(b'x' * 1048576)\n")
        child = await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', code,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        relay.connector = AsyncMock(return_value=child)
        reader, writer = Mock(), Mock()
        reader.readuntil = AsyncMock(return_value=head())
        writer.drain = AsyncMock(side_effect=ConnectionResetError('tab closed'))
        task = asyncio.create_task(relay.handle(reader, writer))
        try:
            done, _ = await asyncio.wait([task], timeout=10)
            self.assertIn(task, done)
            await task
            self.assertEqual(child.returncode, 0)
            self.assertFalse(relay.tasks)
            writer.close.assert_called_once()
        finally:
            if not task.done():
                if child.returncode is None:
                    child.kill()
                await child.stdout.read()
                await task

    async def test_disconnected_stream_ignoring_termination_is_reaped(self):
        code = ("import signal, sys\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "print('ready', flush=True)\n"
                "while True: sys.stdout.buffer.write(b'x' * 65536)\n")
        child = await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', code,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        try:
            self.assertEqual(await child.stdout.readline(), b'ready\n')
            await asyncio.wait_for(editor.close_connector(child, grace=.1), 5)
            self.assertIsNotNone(child.returncode)
        finally:
            if child.returncode is None:
                child.kill()
                await child.communicate()

    async def test_close_during_connector_cleanup_still_reaps_it(self):
        relay = editor.Relay('a' * 64)
        relay.host = HOST
        cleaning, release = asyncio.Event(), asyncio.Event()
        async def wait():
            cleaning.set()
            await release.wait()
            process.returncode = 0
        process = Mock(returncode=None, wait=AsyncMock(side_effect=wait))
        process.stdin.drain = AsyncMock()
        process.stdout.read = AsyncMock(return_value=b'')
        process.stdout.readuntil = AsyncMock(return_value=b'HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n')
        relay.connector = AsyncMock(return_value=process)
        reader, writer = Mock(), Mock()
        reader.readuntil = AsyncMock(return_value=head())
        writer.drain = AsyncMock()
        handler = asyncio.create_task(relay.handle(reader, writer))
        await asyncio.wait_for(cleaning.wait(), 2)
        closing = asyncio.create_task(relay.close())
        await asyncio.sleep(0)  # Deliver cancellation during process.wait().
        release.set()
        await closing
        self.assertTrue(handler.cancelled())
        self.assertFalse(relay.tasks)
        self.assertEqual(process.returncode, 0)
        writer.close.assert_called_once()

    async def test_connector_is_fixed_and_container_id_required(self):
        with self.assertRaises(ValueError):
            editor.Relay('name; command')
        relay = editor.Relay('a' * 64)
        with patch.object(asyncio, 'create_subprocess_exec', new_callable=AsyncMock) as spawn:
            await relay.connector()
            self.assertEqual(spawn.call_args.args, ('podman', 'exec', '-i',
                'a' * 64, 'socat', 'STDIO', 'UNIX-CONNECT:' + editor.SOCKET))

    async def test_invalid_request_never_reaches_container(self):
        relay = editor.Relay('a' * 64)
        relay.connector = AsyncMock(side_effect=AssertionError('No exec for rejected request'))
        server = await asyncio.start_server(relay.handle, '127.0.0.1', 0, limit=16384)
        port = server.sockets[0].getsockname()[1]
        relay.host = f'127.0.0.1:{port}'
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            writer.write(head(host='attacker.test'))
            await writer.drain()
            self.assertIn(b'403 Forbidden', await reader.read())
            writer.close()
            await writer.wait_closed()
            relay.connector.assert_not_called()
        finally:
            server.close()
            await server.wait_closed()
            await relay.close()

    async def test_relay_preserves_http_body_and_websocket_bytes(self):
        relay = editor.Relay('a' * 64)
        async def connect():
            return await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', FAKE_SERVER,
                                                       stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        relay.connector = connect
        server = await asyncio.start_server(relay.handle, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        relay.host = f'127.0.0.1:{port}'
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            request = head('/?reconnectionToken=fixture', headers='Upgrade: websocket\r\nConnection: Upgrade\r\n', host=relay.host)
            writer.write(request)
            await writer.drain()
            self.assertIn(b'101 Switching Protocols', await reader.readuntil(b'\r\n\r\n'))
            writer.write(b'\x82\x03abc')
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(5), 5), b'\x82\x03abc')
            writer.close()
            await writer.wait_closed()
        finally:
            server.close()
            await server.wait_closed()
            await relay.close()

    async def test_mobile_finishes_http_before_idle_and_preserves_websocket(self):
        relay = editor.HermesMobileRelay('a' * 64, 8000, 'mobile.example.org')

        async def connect():
            return await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', FAKE_SERVER,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)

        relay.connector = AsyncMock(side_effect=connect)
        server = await asyncio.start_server(relay.handle, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]

        async def exchange(request):
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            self.addAsyncCleanup(writer.wait_closed)
            self.addCleanup(writer.close)
            writer.write(request)
            await writer.drain()
            return reader, writer, await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)

        try:
            # Even if the backend offers keep-alive, the proxy must retire
            # this socket before it could reuse it for a later voice POST.
            reader, _, response = await exchange(head('/chunked', host=relay.host))
            self.assertIn(b'Connection: close\r\n', response)
            self.assertEqual(await asyncio.wait_for(reader.read(), 5),
                             b'2\r\nOK\r\n3\r\nend\r\n0\r\nX-Trailer: yes\r\n\r\n')
            upload = head('/echo', 'Content-Length: 5\r\n', relay.host).replace(b'GET ', b'POST ', 1)
            reader, _, response = await exchange(upload + b'voice')
            self.assertIn(b'Connection: close\r\n', response)
            self.assertEqual(await asyncio.wait_for(reader.read(), 5), b'voice')

            reader, writer, response = await exchange(head(
                headers='Upgrade: websocket\r\nConnection: Upgrade\r\n', host=relay.host))
            self.assertIn(b'101 Switching Protocols', response)
            self.assertIn(b'Connection: Upgrade\r\n', response)
            writer.write(b'\x82\x03abc')
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(5), 5), b'\x82\x03abc')
            self.assertEqual(relay.connector.await_count, 3)
        finally:
            server.close()
            await relay.close()
            await server.wait_closed()

    async def test_keepalive_body_chunks_cookies_and_second_request_validation(self):
        relay = editor.Relay('a' * 64)
        async def connect():
            return await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', FAKE_SERVER,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        relay.connector = AsyncMock(side_effect=connect)
        relay.scheme = 'https'
        server = await asyncio.start_server(relay.handle, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        relay.host = f'127.0.0.1:{port}'
        reader, writer = await asyncio.open_connection('127.0.0.1', port)
        try:
            writer.write(head('/echo', 'Content-Length: 7\r\n', relay.host).replace(b'GET ', b'POST ', 1) + b'payload')
            await writer.drain()
            self.assertIn(b'HttpOnly; Secure', await reader.readuntil(b'\r\n\r\n'))
            self.assertEqual(await reader.readexactly(7), b'payload')
            writer.write(head('/chunked', host=relay.host))
            await writer.drain()
            self.assertIn(b'Transfer-Encoding: chunked', await reader.readuntil(b'\r\n\r\n'))
            self.assertEqual(await reader.readuntil(b'X-Trailer: yes\r\n\r\n'),
                b'2\r\nOK\r\n3\r\nend\r\n0\r\nX-Trailer: yes\r\n\r\n')
            writer.write(head(host=relay.host).replace(b'GET ', b'HEAD ', 1))
            await writer.drain()
            self.assertIn(b'200 OK', await reader.readuntil(b'\r\n\r\n'))
            writer.write(head(host='other.example'))
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.read(), 5), b'')
            relay.connector.assert_awaited_once()
        finally:
            writer.close()
            await writer.wait_closed()
            server.close()
            await server.wait_closed()
            await relay.close()

class ShutdownChecks(unittest.IsolatedAsyncioTestCase):
    async def test_shutdown_closes_active_browser_connection(self):
        import contextlib
        import io
        import sys
        spawn = asyncio.create_subprocess_exec
        processes = []

        async def fake_podman(*args, **kwargs):
            self.assertNotIn('--user', args)
            if 'socat' in args:
                command = [sys.executable, '-u', '-c', FAKE_SERVER]
            elif 'wait' in args:
                command = [sys.executable, '-c', 'import time; time.sleep(60)']
            else:
                command = [sys.executable, '-u', '-c',
                           'import sys; sys.stdin.readline(); print("ready"); sys.stdin.read()']
            process = await spawn(*command, **kwargs)
            processes.append(process)
            return process

        output = io.StringIO()
        loop = asyncio.get_running_loop()
        writer = None
        with patch.object(asyncio, 'create_subprocess_exec', fake_podman), \
                patch.object(loop, 'add_signal_handler'), contextlib.redirect_stdout(output):
            temporary = tempfile.TemporaryDirectory()
            state = Path(temporary.name)
            task = asyncio.create_task(editor.serve('a' * 64, '/workspace', editor.editor_settings.validate(), state))
            try:
                async def ready():
                    while 'Browser editor:' not in output.getvalue():
                        await asyncio.sleep(.01)
                await asyncio.wait_for(ready(), 5)
                info = json.loads((state / 'browser-editor-runtime.json').read_text())
                self.assertEqual((state / 'browser-editor-runtime.json').stat().st_mode & 0o777, 0o600)
                for command, expected in [('stop wrong-token', b''), ('status ' + info['token'], b'ready\n')]:
                    control_reader, control_writer = await asyncio.open_unix_connection(str(editor.host_platform.control_path(state)))
                    control_writer.write((command + '\n').encode())
                    await control_writer.drain()
                    self.assertEqual(await control_reader.read(), expected)
                    control_writer.close()
                    await control_writer.wait_closed()
                    self.assertFalse(task.done())
                authority = output.getvalue().split('http://')[1].splitlines()[0]
                host, port = authority.split(':')
                reader, writer = await asyncio.open_connection(host, int(port))
                request = head(host=authority)
                writer.write(request)
                await writer.drain()
                self.assertIn(b'200 OK', await reader.readuntil(b'\r\n\r\n'))
                self.assertEqual(await reader.readexactly(2), b'OK')
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
                self.assertEqual(await asyncio.wait_for(reader.read(), 2), b'')
                self.assertTrue(all(p.returncode is not None for p in processes))
            finally:
                if writer:
                    writer.close()
                    await writer.wait_closed()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                temporary.cleanup()
                for process in processes:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()

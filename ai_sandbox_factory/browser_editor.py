"""Container-hosted code-server with configurable browser access and process supervision."""
import asyncio
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
import sys
import time
import select
import socket
from pathlib import Path
import re
import secrets
import signal
import subprocess
import urllib.request
from urllib.parse import urlsplit

from . import editor_assets, editor_settings, host_platform, operation_locks
from .sandbox_options import write_json

VERSION = '4.151.0'
SHA256 = '91df6a8166151ff511b353a9e6b55eb07ac510c72f22d1ec2b6283e97a3bdd1a'
ARM64_SHA256 = 'c63a93feaf4f902ca3af7a0ce784777d0a0abbcfcf29376a722406696b75b4ef'

def release(arch):
    if arch not in ('x86_64', 'aarch64', 'arm64'):
        raise ValueError('The browser editor requires an amd64 or arm64 container')
    target = 'amd64' if arch == 'x86_64' else 'arm64'
    archive = f'code-server-{VERSION}-linux-{target}.tar.gz'
    return archive, SHA256 if target == 'amd64' else ARM64_SHA256
INSTALL = f'/opt/pi-browser-editor-{VERSION}'
SOCKET = '/home/node/.local/share/pi-browser-editor/editor.sock'


def active(state):
    """Check whether the browser editor supervisor holds the host lock."""
    with (state / 'browser-editor.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def checked_archive(cache, supplied=None, arch='x86_64'):
    archive, checksum = release(arch)
    url = f'https://github.com/coder/code-server/releases/download/v{VERSION}/{archive}'
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = Path(supplied).expanduser().resolve() if supplied else cache / archive
    if not path.exists():
        if supplied:
            raise ValueError('Browser editor archive does not exist')
        print(f'Downloading code-server {VERSION} for {arch}…', flush=True)
        temporary = cache / (archive + '.' + secrets.token_hex(8))
        try:
            with urllib.request.urlopen(url, timeout=60) as response, temporary.open('xb') as output:
                while block := response.read(1024 * 1024):
                    output.write(block)
            verify_archive(temporary, checksum)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    try:
        verify_archive(path, checksum)
    except ValueError:
        if not supplied:
            path.unlink(missing_ok=True)
        raise
    return path


def verify_archive(path, checksum=None):
    editor_assets.verify_archive(path, checksum or SHA256)


def prepare_installation(container, installation):
    """Apply the shared editor correction before starting a new editor process."""
    result = subprocess.run(['podman', 'exec', '-i', '--user', '0', container,
                             'python3', '-', installation],
                            input=editor_assets.WORKSPACE_PATCH.read_text(), text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        raise ValueError(f'Could not prepare browser editor {installation} in container '
                         f'{container} (exit {result.returncode}):\n{result.stdout}')


def ensure_installation(container, cache, archive=None, arch='x86_64'):
    binary = INSTALL + '/bin/code-server'
    if not subprocess.run(['podman', 'exec', container, 'test', '-x', binary]).returncode:
        prepare_installation(container, INSTALL)
        return
    path = checked_archive(cache, archive, arch)
    staging = INSTALL + '.install-' + secrets.token_hex(8)
    subprocess.run(['podman', 'exec', '--user', '0', container,
                    'mkdir', '-m', '755', staging], check=True)
    try:
        with path.open('rb') as source:
            subprocess.run(['podman', 'exec', '-i', '--user', '0', container,
                            'tar', '-xz', '--no-same-owner', '--strip-components=1', '-C', staging],
                           stdin=source, check=True)
        prepare_installation(container, staging)
        subprocess.run(['podman', 'exec', '--user', '0', container,
                        'mv', '-T', staging, INSTALL], check=True)
    finally:
        subprocess.run(['podman', 'exec', '--user', '0', container, 'rm', '-rf', staging],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def validate_head(head, host, scheme="http", *, embedded_navigation=False, toolbar_origin='', public_document_navigation=False, hermes=False, opencode=False):
    """Validate browser origin and authority before creating the fixed connector."""
    if len(head) > 16384:
        raise ValueError('Headers too large')
    lines = head.decode('ascii').split('\r\n')
    method, target, version = lines.pop(0).split(' ')
    if (not re.fullmatch('[A-Z]+', method) or version != 'HTTP/1.1' or
            not target.startswith('/') or target.startswith('//') or
            any(ord(c) < 33 or ord(c) == 127 for c in target)):
        raise ValueError('Invalid request')
    headers = {}
    for line in lines:
        if not line:
            continue
        name, value = line.split(':', 1)
        name = name.lower()
        if (not re.fullmatch('[a-z0-9-]+', name) or name in headers or
                any(ord(c) < 32 and c != '\t' or ord(c) == 127 for c in value)):
            raise ValueError('Invalid headers')
        headers[name] = value.strip()
    if headers.get('host') != host or headers.get('origin', scheme + '://' + host) != scheme + '://' + host:
        raise ValueError('Invalid host or origin')
    safe_navigation = (embedded_navigation and method == 'GET' and
                       headers.get('sec-fetch-mode') == 'navigate' and
                       headers.get('sec-fetch-dest') in ('document', 'iframe') and
                       (target.split('?', 1)[0] == '/' or
                        re.fullmatch(r'/c/[0-9a-f-]{36}', target.split('?', 1)[0])))
    toolbar_navigation = (bool(toolbar_origin) and method == 'GET' and
        headers.get('sec-fetch-mode') == 'navigate' and headers.get('sec-fetch-dest') == 'iframe'
        and (target.split('?', 1)[0] in ('/', '/login') or (hermes and target == '/webapp/launch')))
    # Chromium replays an iframe navigation through OpenCode's service
    # worker with an empty destination. Only the paired toolbar loads this root.
    worker_navigation = (opencode and toolbar_origin and method == 'GET' and target == '/'
        and headers.get('referer') == toolbar_origin + '/'
        and headers.get('sec-fetch-mode') == 'navigate' and headers.get('sec-fetch-dest') == 'empty'
        and 'origin' not in headers and 'upgrade' not in headers
        and 'upgrade' not in headers.get('connection', '').lower()
        and headers.get('content-length', '0') == '0')
    safe_navigation = safe_navigation or toolbar_navigation or worker_navigation
    # Firefox marks a cross-origin iframe's redirect as cross-site even when
    # both URLs use the same host. Its origin-only referrer still identifies
    # the trusted toolbar; never extend this exception to other requests.
    trusted_toolbar_navigation = toolbar_navigation and headers.get('referer') == toolbar_origin + '/'
    # Only the unauthenticated toolbar HTML shell opts into public navigation.
    # Pairing and private controls still require their own exact-origin authority;
    # editor relays and other requests retain their existing Fetch-Site checks.
    public_navigation = (public_document_navigation and method == 'GET' and target == '/'
        and 'origin' not in headers and 'upgrade' not in headers
        and 'upgrade' not in headers.get('connection', '').lower()
        and headers.get('content-length', '0') == '0'
        and headers.get('sec-fetch-mode') == 'navigate' and headers.get('sec-fetch-dest') == 'document')
    if (headers.get('sec-fetch-site') == 'cross-site' and not (trusted_toolbar_navigation or public_navigation)) or (
            headers.get('sec-fetch-site') == 'same-site' and not (safe_navigation or public_navigation)):
        raise ValueError('Cross-site request')
    if 'expect' in headers or 'transfer-encoding' in headers or not headers.get('content-length', '0').isdigit():
        raise ValueError('Unsupported request framing')
    if any(k == 'forwarded' or k.startswith('x-forwarded-') for k in headers):
        raise ValueError('Forwarded headers are not accepted')
    return headers


def frame_ancestors(lines, origins):
    """Preserve application CSP directives while setting the allowed ancestors."""
    result, found = [], False
    for line in lines:
        if not line:
            continue
        if line.lower().startswith('x-frame-options:'):
            continue
        if line.lower().startswith('content-security-policy:'):
            parts = [part.strip() for part in line.split(':', 1)[1].split(';')
                     if part.strip() and not part.strip().lower().startswith('frame-ancestors ')]
            line = 'Content-Security-Policy: ' + '; '.join(parts + ["frame-ancestors 'self' " + ' '.join(origins)])
            found = True
        result.append(line)
    if not found:
        result.append("Content-Security-Policy: frame-ancestors 'self' " + ' '.join(origins))
    return result + [''] * (len(lines) - len([line for line in lines if line]))


async def close_connector(process, *, grace=10):
    """Reap this disconnected tab's exec helper within the editor shutdown window."""
    async def discard():
        # A partial response can fill stdout and prevent podman exec from
        # exiting, leaving its monitor holding the workspace open during Stop.
        try:
            while await process.stdout.read(65536):
                pass
        except OSError:
            pass

    process.stdin.close()
    draining = asyncio.create_task(discard())
    try:
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(process.wait(), grace)
        except asyncio.TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    finally:
        draining.cancel()
        await asyncio.gather(draining, return_exceptions=True)


class Relay:
    """A byte relay to one fixed container socket; authentication belongs to code-server."""
    keep_alive = True

    def __init__(self, container):
        if not re.fullmatch('[a-f0-9]{64}', container):
            raise ValueError('Expected immutable container ID')
        host_platform.prepare_browser_process()
        self.container = container
        self.socket = SOCKET
        self.webapp_port = None
        self.hermes = False
        self.opencode = False
        self.host = ''
        self.scheme = 'http'
        self.tasks = set()
        self.redirector = None
        self.state = None

    def validate(self, head):
        return validate_head(head, self.host, self.scheme, toolbar_origin=self.toolbar_origin(),
                             hermes=self.hermes, opencode=self.opencode)

    def toolbar_origin(self):
        from . import browser_shell
        return browser_shell.origin(self.state) if self.state else ''

    def response_headers(self, lines):
        toolbar = self.toolbar_origin()
        return frame_ancestors(lines, [toolbar]) if toolbar else lines

    def request_head(self, head):
        if not self.webapp_port:
            return head
        # Only after validate_head has checked the original authority and origin.
        local = f'127.0.0.1:{self.webapp_port}'.encode()
        lines = []
        for line in head.split(b'\r\n'):
            if line.lower().startswith(b'host:'):
                line = b'Host: ' + local
            elif line.lower().startswith(b'origin:'):
                line = b'Origin: http://' + local
            elif line.lower().startswith((b'forwarded:', b'x-forwarded-')):
                continue
            lines.append(line)
        return b'\r\n'.join(lines)

    def response_body_transform(self, head, status, fields):
        return None

    async def connector(self):
        return await asyncio.create_subprocess_exec(
            'podman', 'exec', '-i', self.container,
            'socat', 'STDIO', (f'TCP:127.0.0.1:{self.webapp_port}' if self.webapp_port else 'UNIX-CONNECT:' + self.socket),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True)

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        process = None
        pumps = []
        async def transfer(source, target, length):
            while length:
                data = await source.readexactly(min(length, 65536))
                target.write(data)
                await target.drain()
                length -= len(data)

        async def pump(source, target):
            while data := await source.read(65536):
                target.write(data)
                await target.drain()

        try:
            while True:
                head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 60)
                headers = self.validate(head)
                if self.redirector:
                    location = self.redirector(head, headers)
                    if location:
                        writer.write(('HTTP/1.1 307 Temporary Redirect\r\nLocation: ' + location +
                                      '\r\nContent-Length: 0\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n').encode('ascii'))
                        await writer.drain()
                        break
                if process is None:
                    process = await self.connector()
                process.stdin.write(self.request_head(head))
                await process.stdin.drain()
                await transfer(reader, process.stdin, int(headers.get('content-length', '0')))
                # Preserve keep-alive, checking each new request before forwarding it.
                while True:
                    response = await process.stdout.readuntil(b'\r\n\r\n')
                    lines = response.decode('latin1').split('\r\n')
                    status = int(lines[0].split()[1])
                    fields = {}
                    for i, line in enumerate(lines[1:], 1):
                        if line:
                            key, value = line.split(':', 1)
                            fields[key.lower()] = value.strip()
                            if key.lower() == 'set-cookie' and self.scheme == 'https':
                                lines[i] = line + '; Secure'
                    if not self.keep_alive and status >= 200:
                        lines = [line for line in lines if line and not line.lower().startswith(
                            ('connection:', 'keep-alive:'))]
                        lines += ['Connection: close', '', '']
                        fields['connection'] = 'close'
                    transform = self.response_body_transform(head, status, fields)
                    if transform:
                        if fields.get('transfer-encoding', '').lower() == 'chunked':
                            chunks = []
                            while True:
                                chunk = await process.stdout.readuntil(b'\r\n')
                                count = int(chunk.split(b';', 1)[0].strip(), 16)
                                if not count:
                                    while await process.stdout.readuntil(b'\r\n') != b'\r\n':
                                        pass
                                    break
                                chunks.append(await process.stdout.readexactly(count))
                                await process.stdout.readexactly(2)
                            body = b''.join(chunks)
                        elif 'content-length' in fields:
                            body = await process.stdout.readexactly(int(fields['content-length']))
                        else:
                            body = await process.stdout.read()
                        try:
                            body = transform(body)
                        except ValueError as error:
                            detail = str(error).encode()
                            writer.write(b'HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\nContent-Length: ' + str(len(detail)).encode() + b'\r\n\r\n' + detail)
                            await writer.drain()
                            return
                        lines = [line for line in lines if line and not line.lower().startswith(
                            ('content-length:', 'transfer-encoding:', 'etag:'))]
                        lines += ['Content-Length: ' + str(len(body)), '', '']
                    writer.write('\r\n'.join(self.response_headers(lines)).encode('latin1'))
                    await writer.drain()
                    if transform:
                        writer.write(body)
                        await writer.drain()
                    if status == 101 or status >= 200:
                        break
                if status == 101:
                    if headers.get('upgrade', '').lower() != 'websocket':
                        raise ValueError('Unexpected protocol upgrade')
                    pumps = [asyncio.create_task(pump(reader, process.stdin)),
                             asyncio.create_task(pump(process.stdout, writer))]
                    await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
                    break
                if transform or head.startswith(b'HEAD ') or status in (204, 304):
                    pass
                elif fields.get('transfer-encoding', '').lower() == 'chunked':
                    while True:
                        chunk = await process.stdout.readuntil(b'\r\n')
                        count = int(chunk.split(b';', 1)[0].strip(), 16)
                        writer.write(chunk)
                        if not count:
                            while True:
                                trailer = await process.stdout.readuntil(b'\r\n')
                                writer.write(trailer)
                                if trailer == b'\r\n':
                                    break
                            await writer.drain()
                            break
                        await transfer(process.stdout, writer, count + 2)
                elif 'content-length' in fields:
                    await transfer(process.stdout, writer, int(fields['content-length']))
                else:
                    await pump(process.stdout, writer)
                    break
                if headers.get('connection', '').lower() == 'close' or fields.get('connection', '').lower() == 'close':
                    break
        except (ValueError, UnicodeError, OSError, ConnectionError, asyncio.TimeoutError,
                asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            if process is None:
                writer.write(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                try:
                    await writer.drain()
                except ConnectionError:
                    pass
        finally:
            async def cleanup():
                try:
                    for child in pumps:
                        child.cancel()
                    await asyncio.gather(*pumps, return_exceptions=True)
                    if process is not None:
                        await close_connector(process)
                finally:
                    writer.close()
                    self.tasks.discard(task)

            # Closing the relay may cancel a handler already cleaning up after EOF.
            # Finish reaping its connector even when cancellation arrives here.
            pending = asyncio.create_task(cleanup())
            cancelled = False
            while not pending.done():
                try:
                    await asyncio.shield(pending)
                except asyncio.CancelledError:
                    cancelled = True
            pending.result()
            if cancelled:
                raise asyncio.CancelledError

    async def close(self):
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*list(self.tasks), return_exceptions=True)


class HermesMobileRelay(Relay):
    """Pass only the registered HTTPS origin to the signed-in Hermes listener."""

    # Hermes can retire its idle socket while Serve still pools ours.
    # End each HTTP exchange explicitly so a later POST gets a fresh
    # connector. Upgraded WebSockets continue to stream until disconnect.
    keep_alive = False

    def __init__(self, container, webapp_port, authority):
        super().__init__(container)
        if (len(authority) > 253 or not re.fullmatch(
                r'(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}(?::[1-9][0-9]{0,4})?', authority)):
            raise ValueError('Register an HTTPS hostname for Hermes Mobile.')
        if ':' in authority and int(authority.rsplit(':', 1)[1]) > 65535:
            raise ValueError('Invalid Hermes Mobile HTTPS port.')
        self.host = authority
        self.scheme = 'https'
        self.webapp_port = webapp_port

    def request_head(self, head):
        # Tailscale Serve preserves Host. Do not trust proxy identity headers
        # from local clients or pass the user's tailnet identity into Hermes.
        lines = [line for line in head[:-4].split(b'\r\n')
                 if not line.lower().startswith((b'x-forwarded-', b'tailscale-'))]
        return b'\r\n'.join([*lines, b'X-Forwarded-Host: ' + self.host.encode(),
                             b'X-Forwarded-Proto: https', b'', b''])

    def validate(self, head):
        # Browsers return from the identity provider by top-level navigation.
        # Preserve Fetch Metadata for Hermes. Never relax Host or Origin.
        if len(head) > 16384:
            raise ValueError('Headers too large')
        lines = head[:-4].split(b'\r\n')
        path = lines[0].split(b' ')[1].split(b'?', 1)[0] if b' ' in lines[0] else b''
        navigation = (lines[0].startswith(b'GET ') and path in (
                      b'/', b'/login', b'/auth/login', b'/auth/callback', b'/auth/native/authorize')
                      and b'sec-fetch-mode: navigate' in head.lower().split(b'\r\n')
                      and b'sec-fetch-dest: document' in head.lower().split(b'\r\n'))
        skip = (b'x-forwarded-',) + ((b'sec-fetch-site:',) if navigation else ())
        clean = b'\r\n'.join(line for line in lines if not line.lower().startswith(skip))
        headers = validate_head(clean + b'\r\n\r\n', self.host, self.scheme)
        if navigation and ('upgrade' in headers or headers.get('content-length', '0') != '0'):
            raise ValueError('Invalid sign-in navigation')
        return headers


async def serve(container, cwd, preferences, state, ready=None, connection=None):
    task = asyncio.current_task()
    for signum in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(signum, task.cancel)
    relay = Relay(container)
    relay.state = state
    address, port = editor_settings.connection(state, preferences)
    if connection:
        prior = urlsplit(connection['url'])
        address, port = prior.hostname, prior.port
    context = editor_settings.tls_context(preferences)
    relay.scheme = 'https' if context else 'http'
    try:
        server = await asyncio.start_server(relay.handle, host_platform.listen_address(address), port, ssl=context, limit=16384)
    except OSError as error:
        if connection:
            raise ValueError(f'Cannot reconnect the browser editor at {connection["url"]}: {error}. '
                             'Check that this address and port are available, then retry the update.') from error
        if preferences['port'] or not port:
            raise
        server = await asyncio.start_server(relay.handle, host_platform.listen_address(address), 0, ssl=context, limit=16384)
    port = server.sockets[0].getsockname()[1]
    relay.host = editor_settings.authority(address, port)
    editor = None
    agent_hub = None
    agent_server = None
    mobile_server = None
    sign_in = ''
    control = None
    heartbeat = None
    hub_url = None
    control_path = host_platform.control_path(state)
    token = secrets.token_hex(32)

    async def keep_control_socket():
        # Keep long-running editors reachable when the OS expires old /tmp files.
        while True:
            os.utime(control_path, None)
            os.utime(control_path.parent, None)
            await asyncio.sleep(3600)

    pairing_lock = asyncio.Lock()
    pairing_ready = False

    async def request_stop(reader, writer):
        try:
            command = await asyncio.wait_for(reader.readline(), 2)
            action, supplied = command.strip().split(b' ', 1)
            if secrets.compare_digest(supplied, token.encode()):
                if action == b'status':
                    writer.write(b'ready\n')
                    await writer.drain()
                elif action == b'pair' and pairing_ready and editor.returncode is None:
                    async with pairing_lock:
                        code = await asyncio.wait_for(pair_opencode(editor), 8)
                    if code:
                        writer.write(code)
                        await writer.drain()
                elif action == b'stop':
                    writer.write(b'stopping\n')
                    await writer.drain()
                    task.cancel()
        except (ValueError, OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    try:
        control_path.unlink(missing_ok=True)
        control = await asyncio.start_unix_server(request_stop, str(control_path))
        control_path.chmod(0o600)
        heartbeat = asyncio.create_task(keep_control_socket())
        settings = {'cwd': cwd, 'authority': relay.host}
        source = Path(__file__).parent / 'containers/editor'
        command = ['python3', '-u', '-c', (source / 'launch.py').read_text()]
        config_path = state / 'config.json'
        config = json.loads(config_path.read_text()) if config_path.exists() else {}
        from . import primary_workspace, native_editor
        selected = primary_workspace.agent(config)
        if selected in ('hermes', 'opencode'):
            relay.hermes = selected == 'hermes'
            relay.opencode = selected == 'opencode'
            if relay.hermes:
                relay.webapp_port = 30000 + secrets.randbelow(30000)
                settings['webapp_port'] = relay.webapp_port
                settings['mobile'] = preferences.get('hermes_mobile', False)
            script = 'opencode_web.py' if selected == 'opencode' else 'hermes_webapp.py'
            command = ['python3', '-I', '-u', '-c', (source / script).read_text()]
        settings.update(agent=selected, native_settings=native_editor.settings(selected))
        settings.update(host_platform.editor_launch_options())
        if selected == 'pi':
            from . import voice_input
            settings['native_settings'].update(voice_input.editor_settings(config))
        settings.update(binary=INSTALL + '/bin/code-server', password_hash=preferences['password_hash'],
                        allow_uploads=preferences.get('allow_uploads', False),
                        watch_fallback=(source / 'watch-fallback.cjs').read_text())
        if selected == 'agy':
            from .native_browser_hub import AntigravityRelay
            agent_hub = AntigravityRelay(container, preferences['password_hash'], relay.scheme + '://' + relay.host)
            agent_hub.state = state
            agent_hub.scheme = relay.scheme
            hub_port = urlsplit((connection or {}).get('hub_url') or '').port or 0
            agent_server = await asyncio.start_server(agent_hub.handle, host_platform.listen_address(address),
                                                     hub_port, ssl=context, limit=16384)
            agent_hub.host = editor_settings.authority(address, agent_server.sockets[0].getsockname()[1])
            hub_url = relay.scheme + '://' + agent_hub.host
            relay.redirector = agent_hub.redirect
        editor = await asyncio.create_subprocess_exec('podman', 'exec', '-i',
            container, *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, start_new_session=True)
        editor.stdin.write((json.dumps(settings) + '\n').encode())
        await editor.stdin.drain()
        status = await asyncio.wait_for(editor.stdout.readline(), 60)
        if selected == 'opencode':
            match = re.fullmatch(rb'ready ([0-9]{1,5})\n', status)
            if not match or not 1 <= int(match[1]) <= 65535:
                raise ValueError('OpenCode did not report its private port. See browser-editor.log.')
            relay.webapp_port = int(match[1])
        elif relay.hermes and status.startswith(b'sign-in '):
            mobile = HermesMobileRelay(container, relay.webapp_port, status[8:].strip().decode('ascii'))
            if preferences.get('hermes_mobile'):
                port_number = int(preferences['hermes_mobile_port'])
                mobile_server = await asyncio.start_server(mobile.handle, '127.0.0.1', port_number, limit=16384)
                sign_in = 'https://' + mobile.host
            else:
                raise ValueError('Hermes uses remote sign-in. Enable Hermes Mobile or remove webapp.public_url in Hermes.')
        elif status != b'ready\n':
            raise ValueError('Browser editor did not start; see the error above')
        pairing_ready = selected == 'opencode'
        url = relay.scheme + '://' + relay.host
        editor_settings.remember_connection(state, preferences, address, port)
        write_json(state / 'browser-editor-runtime.json', {
            'pid': os.getpid(), 'token': token, 'url': url,
            'container': container, 'preferences': preferences,
            'hermes_sign_in': sign_in, 'hub_url': hub_url, 'hermes': selected == 'hermes', 'opencode': selected == 'opencode',
        })
        if ready:
            ready(url)
        else:
            print(f'Browser editor: {url}\nCtrl+C stops the browser editor.', flush=True)
        # The attached exec exits when its container stops.
        await editor.wait()
        if editor.returncode not in (None, 0):
            raise ValueError('Browser editor stopped; see the error above')
    finally:
        (state / 'browser-editor-runtime.json').unlink(missing_ok=True)
        if heartbeat:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
        if control:
            control.close()
            await control.wait_closed()
            control_path.unlink(missing_ok=True)
        if mobile_server:
            mobile_server.close()
            await mobile.close()
            await mobile_server.wait_closed()
        server.close()
        await relay.close()
        await server.wait_closed()
        if agent_server:
            agent_server.close()
            await agent_hub.close()
            await agent_server.wait_closed()
        if editor is not None:
            editor.stdin.close()
            try:
                await asyncio.wait_for(editor.wait(), 10)
            except asyncio.TimeoutError:
                editor.terminate()
                await editor.wait()


def replacement_connection(config, state):
    """Remember an open editor, without opening one for a terminal-only sandbox."""
    from . import sandbox
    if config.get('engine') != 'podman' or not (Path(state)/'browser-editor-runtime.json').is_file():
        return None
    info = runtime(state)
    if not info:
        return None
    current = sandbox.inspect(config, sandbox.names(config)[0])
    if not current or not current['State']['Running'] or info['container'] != current['Id']:
        raise ValueError(f'Cannot replace {config["name"]!r}: its browser editor is attached to another container. '
                         'Stop the browser editor from Actions, then retry.')
    return {key: info[key] for key in ('url', 'preferences', 'hub_url') if key in info}


def resume_connection(config, state, connection):
    """Restore the existing browser origin after a cutover or rollback."""
    if not connection:
        return
    from . import sandbox
    current = sandbox.inspect(config, sandbox.names(config)[0])
    info = runtime(state)
    if (info and current and info['container'] == current['Id'] and info['url'] == connection['url']
            and info.get('hub_url') == connection.get('hub_url')
            and info['preferences'] == connection['preferences']):
        return
    if active(state):
        stop(state)
    try:
        open_browser_editor(config, state, background=True, open_tab=False,
                            connection=connection, recover=False, preferences=connection['preferences'])
    except Exception as error:
        raise ValueError(f'Cannot reconnect the browser editor for {config["name"]!r} at {connection["url"]}: {error}') from error
    info = runtime(state)
    if (not info or info['url'] != connection['url']
            or info.get('hub_url') != connection.get('hub_url')):
        raise ValueError(f'Browser editor did not reconnect at {connection["url"]}. '
                         f'See {Path(state)/"browser-editor.log"}, then retry the update.')


def open_browser_editor(config, state, archive=None, background=False, open_tab=True, *, connection=None, recover=True, preferences=None):
    from . import sandbox, folders
    if config['engine'] != 'podman':
        raise ValueError('The browser editor requires rootless Podman')
    with ExitStack() as startup, ExitStack() as editor:
        if not background:
            startup.enter_context(operation_locks.sandbox(state.name, 'open the browser editor for'))
        if recover:
            config = sandbox.recover_profile(config, state)
        host_platform.check_engine(config['engine'], config.get('podman_connection'))
        current = sandbox.inspect(config, sandbox.names(config)[0])
        if not current or not current['State']['Running']:
            raise ValueError('Start the sandbox before opening its browser editor')
        container = current['Id']
        preferences = editor_settings.validate({**(preferences or editor_settings.load(state)), 'mode': 'browser'})
        lock = editor.enter_context((state / 'browser-editor.lock').open('a+'))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            info = runtime(state)
            if info and info['preferences'].get('mode') == 'frostpi':
                raise ValueError('Standalone FrostPi is no longer supported. Choose Actions → Stop browser editor, then Open to use VS Code with your saved chats.')
            if info and info['container'] == container and editor_settings.saved_choice(info['preferences']) == preferences:
                show_url(info['url'], open_tab)
                return
            if not info:
                raise ValueError('The browser editor is already starting; wait for it to finish.') from None
            raise ValueError('Browser editor settings changed. Stop it from Actions and reopen it.') from None
        rootless = subprocess.check_output(['podman', 'info', '--format', '{{.Host.Security.Rootless}}'], text=True).strip()
        if rootless != 'true':
            raise ValueError('The browser editor requires rootless Podman')
        arch = subprocess.check_output(['podman', 'exec', container, 'uname', '-m'], text=True).strip()
        from . import primary_workspace, native_editor
        if primary_workspace.agent(config) in ('hermes', 'opencode'):
            if preferences['address'] or preferences['password_hash']:
                raise ValueError('This web app uses a private local address. Choose automatic addressing without an editor password.')
        else:
            release(arch)
            ensure_installation(container, state.parent / '.browser-editor-downloads', archive, arch)
        if not primary_workspace.uses_inference(primary_workspace.agent(config)):
            native_editor.install(config, container, arch)
        if config.get('local_model_ports') or config.get('model_providers'):
            sandbox.initialize_models(config, state)
        if background:
            extra = {'connection': connection} if connection else {}
            start_background(container, folders.container_cwd(config), preferences, state, open_tab, lock.fileno(), **extra)
        else:
            startup.close()
            try:
                asyncio.run(serve(container, folders.container_cwd(config), preferences, state, connection=connection))
            except (KeyboardInterrupt, asyncio.CancelledError):
                print('\nBrowser editor stopped.')


def hermes_launch(editor):
    """Request a single-use Webapp ticket from this generation's private gateway."""
    if not editor.get('hermes') or not re.fullmatch('[a-f0-9]{64}', editor['container']):
        raise ValueError('Open a running Hermes sandbox.')
    query = ("from pathlib import Path; from hermes_cli.webapp_launcher import _control; "
             "print(_control(Path.home()/'.hermes', 'webapp-launch')['result']['url'].split('#')[1])")
    result = subprocess.run(['podman', 'exec', '-w', '/opt/hermes', editor['container'],
                             '/opt/hermes/.venv/bin/python', '-I', '-c', query],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    fragment = result.stdout.strip()
    if result.returncode or not re.fullmatch(rb'ticket=[A-Za-z0-9_-]{43}', fragment):
        raise ValueError('Hermes could not start a browser session. Reopen the sandbox.')
    return editor['url'] + '/webapp/launch#' + fragment.decode('ascii')


async def pair_opencode(editor):
    # A slow reply from a timed-out request must never pair a different tab.
    nonce = secrets.token_hex(16).encode()
    editor.stdin.write(nonce + b'\n')
    await editor.stdin.drain()
    while line := await editor.stdout.readline():
        request, _, code = line.partition(b' ')
        if request == nonce:
            return code if re.fullmatch(rb'[A-Za-z0-9_-]{22}\n', code) else None


def opencode_launch(state, editor):
    if not editor.get('opencode'):
        raise ValueError('Open a running OpenCode sandbox.')
    try:
        code = control_request(state, 'pair', editor['token']).strip()
    except OSError:
        code = b''
    if not re.fullmatch(rb'[A-Za-z0-9_-]{22}', code):
        raise ValueError('OpenCode could not pair this tab. Reopen the sandbox.')
    return editor['url'] + '/#pair=' + code.decode('ascii')


def runtime(state):
    try:
        value = json.loads((state / 'browser-editor-runtime.json').read_text())
        if active(state) and control_request(state, 'status', value['token']) == b'ready\n':
            return value
        return None
    except (OSError, ValueError, KeyError):
        return None


def control_request(state, action, token):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(10 if action == "pair" else 2)
        client.connect(str(host_platform.control_path(state)))
        client.sendall((action + ' ' + token + '\n').encode())
        if action == 'pair':
            with client.makefile('rb') as reply:
                return reply.readline(256)
        return client.recv(32)


def stop(state):
    value = runtime(state)
    if not value:
        if active(state):
            raise ValueError('Browser editor is starting or its control connection is unavailable; see browser-editor.log')
        return
    if control_request(state, 'stop', value['token']) != b'stopping\n':
        raise ValueError('Browser editor did not acknowledge shutdown; see browser-editor.log')
    deadline = time.monotonic() + 15
    while active(state) and time.monotonic() < deadline:
        time.sleep(.05)
    if active(state):
        raise ValueError('Browser editor is still stopping; see browser-editor.log')


def show_url(url, open_tab=True):
    print('Browser editor: ' + url, flush=True)
    if open_tab:
        host_platform.open_url(url)


def start_background(container, cwd, preferences, state, open_tab, lock_fd, *, connection=None):
    """Exec a supervisor with the existing lock; never fork a threaded TUI."""
    read_fd, write_fd = os.pipe()
    try:
        with (state / 'browser-editor.log').open('w') as log:
            extra = [json.dumps({key: connection[key] for key in ('url','hub_url') if connection.get(key)})] if connection else []
            process = subprocess.Popen(host_platform.python_command('ai_sandbox_factory.browser_editor',
                container, cwd, str(state), str(write_fd), str(lock_fd), *extra),
                stdin=subprocess.PIPE, stdout=log, stderr=log, start_new_session=True,
                pass_fds=(write_fd, lock_fd))
        os.close(write_fd)
        write_fd = None
        process.stdin.write(json.dumps(preferences).encode())
        process.stdin.close()
        if not select.select([read_fd], [], [], 75)[0]:
            process.terminate()
            process.wait(timeout=15)
            raise ValueError('Browser editor did not become ready; see browser-editor.log')
        url = os.read(read_fd, 4096).decode().strip()
        if not url.startswith(('http://', 'https://')):
            process.wait(timeout=15)
            raise ValueError('Browser editor failed to start; see ' + str(state / 'browser-editor.log'))
        host_platform.reap_background(process)
        show_url(url, open_tab)
    finally:
        os.close(read_fd)
        if write_fd is not None:
            os.close(write_fd)


def main():
    container, cwd, state, ready_fd, lock_fd, *connection = sys.argv[1:]
    # Keep the inherited descriptor alive for the entire supervisor lifetime.
    with os.fdopen(int(lock_fd), 'a+'):
        preferences = editor_settings.validate(json.load(sys.stdin))
        def ready(url):
            os.write(int(ready_fd), (url + '\n').encode())
            os.close(int(ready_fd))
        try:
            asyncio.run(serve(container, cwd, preferences, Path(state), ready,
                              json.loads(connection[0]) if connection else None))
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass


if __name__ == '__main__':
    main()

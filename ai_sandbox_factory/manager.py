"""Local web manager process and private host-side launch/control."""
import argparse
import asyncio
import fcntl
import json
import os
from pathlib import Path
import select
import shlex
import socket
import subprocess
import sys
import stat
import time

from . import host_platform, updates
from .cli import COMMAND
from .manager_store import Store


class ManagerConflict(ValueError):
    """A running manager for this state directory needs an explicit restart."""

    def __init__(self, message, endpoint):
        super().__init__(message)
        self.endpoint = endpoint


def control(root, action, *, expected_endpoint=None):
    path = host_platform.control_path(Path(root).resolve() / '.manager')
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(str(path))
        if expected_endpoint is not None:
            # Check after connecting so a replacement cannot receive this stop.
            current = path.stat()
            if not os.path.samestat(current, expected_endpoint) or current.st_ctime_ns != expected_endpoint.st_ctime_ns:
                raise ValueError('The web manager changed while you were deciding. Run the open command again.')
        client.sendall((action + '\n').encode())
        frame = bytearray()
        while chunk := client.recv(8192):
            frame.extend(chunk)
            if len(frame) > 16384:
                raise ValueError('The local manager control reply exceeded 16 KiB. Check its server.log.')
        if not frame:
            raise ConnectionResetError('The web manager closed its control connection.')
        value = json.loads(frame)
        if value.get('error'):
            raise ValueError(value['error'])
        return value


def start(root, port=0):
    from .manager_http import build_identity
    store = Store(root)
    lock_fd = os.open(store.path / 'server.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, 'a+') as lock:
        deadline = time.monotonic() + 20
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                try:
                    endpoint = host_platform.control_path(store.path).stat()
                    info = control(root, 'status')
                except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError):
                    info = None
                if info is None or info.get('stopping'):
                    if time.monotonic() >= deadline:
                        if info:
                            raise ValueError('The old web manager is still shutting down. Try opening it again in a moment.')
                        raise ValueError('The web manager owns this root but its control socket is not ready. Check its server.log; no second controller was started.') from None
                    time.sleep(.05)
                    continue
            if info.get('root') != store.identity:
                raise ValueError('The running web manager belongs to a different state directory. Check --state-dir before trying again.')
            if not info.get('build') or not isinstance(info.get('port'), int):
                raise ValueError('Could not identify the running web manager. Check its server.log before restarting.')
            if info.get('build') != build_identity():
                raise ManagerConflict(f'The web manager on port {info["port"]} is running a different version of Factory.', endpoint)
            if port and info['port'] != port:
                raise ManagerConflict(f'The web manager is running on port {info["port"]}. You requested port {port}.', endpoint)
            return control(root, 'pair')['url']
        read_fd, write_fd = os.pipe()
        process = None
        try:
            with (store.path / 'server.log').open('w') as log:
                os.chmod(store.path / 'server.log', 0o600)
                process = subprocess.Popen(host_platform.python_command('ai_sandbox_factory.manager',
                    'serve', '--root', str(store.root), '--port', str(port),
                    '--ready-fd', str(write_fd), '--lock-fd', str(lock.fileno())),
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                    pass_fds=(write_fd, lock.fileno()))
            os.close(write_fd)
            write_fd = None
            if not select.select([read_fd], [], [], 20)[0]:
                raise ValueError('The local web manager did not report readiness within 20 seconds. Check its server.log before retrying.')
            message = os.read(read_fd, 8192).decode().strip()
            if not message.startswith('http://127.0.0.1:'):
                process.wait()
                detail = (store.path / 'server.log').read_text(errors='replace')[-8192:]
                raise ValueError(f'Could not start the local web manager (exit {process.returncode}): {detail}')
            host_platform.reap_background(process)
            process = None
            return message
        finally:
            os.close(read_fd)
            if write_fd is not None:
                os.close(write_fd)
            if process is not None and process.poll() is None:
                process.terminate()
                process.wait()


def open_for_cli(root, port, *, no_browser):
    try:
        return start(root, port)
    except ManagerConflict as conflict:
        command = [COMMAND]
        if Path(root).resolve() != (Path.home() / '.local/state/ai-sandbox-factory').resolve():
            command.extend(['--state-dir', str(Path(root).resolve())])
        reopen = ['web'] if port or no_browser else ['--web-ui']
        if port:
            reopen.extend(['--port', str(port)])
        if no_browser:
            reopen.append('--no-browser')
        manual = f'{shlex.join(command + ["web", "stop"])} && {shlex.join(command + reopen)}'
        impact = 'Restarting disconnects open manager tabs. Sandboxes keep running and saved drafts stay available.'
        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            raise ValueError(f'{conflict}\n{impact}\nTo restart the web manager, run:\n  {manual}') from None
        print(f'{conflict}\n{impact}', file=sys.stderr)
        print('Restart the web manager now? [y/N] ', end='', file=sys.stderr, flush=True)
        if sys.stdin.readline().strip().lower() not in ('y', 'yes'):
            print(f'Left the web manager running. To restart it later, run:\n  {manual}', file=sys.stderr)
            raise SystemExit(1)
        stop(root, expected_endpoint=conflict.endpoint)
        return start(root, port)


def stop(root, *, expected_endpoint=None):
    value = control(root, 'stop', expected_endpoint=expected_endpoint)
    path = Store(root).path / 'server.lock'
    deadline = time.monotonic() + 20
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(fd, 'a+') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return value
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError('The web manager is still finishing its current reads. Check server.log before starting another controller; no sandbox was stopped.') from None
                time.sleep(.05)


async def serve(root, port, ready_fd, lock_fd):
    import uvicorn
    from .manager_http import HTTP
    running_version = updates.package_version()
    store = Store(root)
    lock_path = store.path / 'server.lock'
    if lock_fd is None:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    expected, inherited = lock_path.lstat(), os.fstat(lock_fd)
    if (not stat.S_ISREG(expected.st_mode) or expected.st_uid != os.getuid()
            or expected.st_mode & 0o077 or (expected.st_dev, expected.st_ino) != (inherited.st_dev, inherited.st_ino)):
        os.close(lock_fd)
        raise ValueError('The manager singleton descriptor does not match its private server lock. No listener was started.')
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        raise ValueError('Another web manager already owns this state root. Use web open to attach to it.') from None
    os.set_inheritable(lock_fd, False)
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(('127.0.0.1', port))
    listener.listen(128)
    selected = listener.getsockname()[1]
    http = HTTP(root, f'http://127.0.0.1:{selected}')
    loop = asyncio.get_running_loop()
    class ManagerServer(uvicorn.Server):
        def handle_exit(self, sig, frame):
            # Uvicorn installs a synchronous signal handler. Schedule read
            # cancellation between event-loop turns so admission cannot be
            # interrupted between its stopping check and task registration.
            loop.call_soon_threadsafe(http.stop_reads)
            super().handle_exit(sig, frame)
    server = ManagerServer(uvicorn.Config(http.app(), log_level='warning', access_log=False))
    path = host_platform.control_path(http.application.store.root / '.manager')
    path.unlink(missing_ok=True)

    async def stop_after_upgrade():
        # External pipx upgrades don't call Factory. Use the same graceful
        # shutdown as web stop, even if nobody has a browser tab open.
        if running_version and not server.should_exit:
            installed = await asyncio.to_thread(updates.package_version)
            if installed and installed != running_version:
                http.stop_reads()
                server.should_exit = True

    async def handle(reader, writer):
        try:
            action = (await asyncio.wait_for(reader.readline(), 5)).decode().strip()
            if action == 'pair':
                value = {'url': http.pair()}
            elif action == 'status':
                await stop_after_upgrade()
                value = {'root': http.application.store.identity, 'build': http.build, 'port': selected}
                if server.should_exit:
                    value['stopping'] = True
            elif action == 'stop':
                http.stop_reads()
                server.should_exit = True
                value = {'stopping': True}
            else:
                value = {'error': f'Unknown local manager control {action!r}.'}
            writer.write(json.dumps(value).encode())
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    try:
        ipc = await asyncio.start_unix_server(handle, path=path)
        os.chmod(path, 0o600)
        async with ipc:
            task = asyncio.create_task(server.serve(sockets=[listener]))
            while not server.started:
                if task.done():
                    await task
                    raise ValueError('The manager HTTP server stopped before becoming ready.')
                await asyncio.sleep(.01)
            if ready_fd is not None:
                os.write(ready_fd, (http.pair() + '\n').encode())
                os.close(ready_fd)
                ready_fd = None
            while running_version and not server.should_exit and not task.done():
                await asyncio.wait({task}, timeout=1)
                await stop_after_upgrade()
            await task
    finally:
        listener.close()
        path.unlink(missing_ok=True)
        if ready_fd is not None:
            os.close(ready_fd)
        if lock_fd is not None:
            os.close(lock_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('serve', 'open', 'status', 'stop'), nargs='?', default='open')
    parser.add_argument('--root', default=str(Path.home() / '.local/state/ai-sandbox-factory'))
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--ready-fd', type=int)
    parser.add_argument('--lock-fd', type=int)
    args = parser.parse_args()
    if args.action == 'serve':
        asyncio.run(serve(args.root, args.port, args.ready_fd, args.lock_fd))
    elif args.action == 'open':
        url = open_for_cli(args.root, args.port, no_browser=args.no_browser)
        print(url, flush=True)
        if not args.no_browser:
            host_platform.open_url(url)
    else:
        print(json.dumps(stop(args.root) if args.action == 'stop' else control(args.root, args.action)))


if __name__ == '__main__':
    main()

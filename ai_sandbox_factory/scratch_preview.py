#!/usr/bin/env python3
"""Preview a VM website on workspace loopback, for this SSH relay only."""
import http.client
from pathlib import Path
import socket
import subprocess
import sys

RELAY = Path('/run/factory-scratch/ssh.sock')


def relay_current(started):
    # A stopped, reset or replaced VM must invalidate old browser tabs.
    try:
        return RELAY.stat().st_ctime_ns == started
    except FileNotFoundError:
        return False


def serve(listener, target, started):
    clients = set()
    listener.settimeout(1)
    while relay_current(started):
        clients = {child for child in clients if child.poll() is None}
        try:
            stream, _ = listener.accept()
        except TimeoutError:
            continue
        with stream:
            if not relay_current(started):
                return
            if len(clients) < 24:
                clients.add(subprocess.Popen(['ssh', '-T', '-W', f'127.0.0.1:{target}', 'scratch'],
                                             stdin=stream, stdout=stream))


def preview(port):
    if len(port) > 5 or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise SystemExit('Use the HTTP port inside the VM (1–65535).')
    if not RELAY.is_socket():
        raise SystemExit('Start the scratch VM first.')
    with socket.create_server(('127.0.0.1', 0)) as listener:
        local = listener.getsockname()[1]
        fd = listener.fileno()
        tunnel = subprocess.Popen(
            [sys.executable, '-I', __file__, port, str(fd), str(RELAY.stat().st_ctime_ns)],
            pass_fds=(fd,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
    conn = http.client.HTTPConnection('127.0.0.1', local, timeout=10)
    try:
        conn.request('HEAD', '/')
        conn.getresponse().close()
    except (OSError, http.client.HTTPException):
        tunnel.terminate()
        tunnel.wait()
        raise SystemExit(f'Check that HTTP responds on 127.0.0.1:{port} inside the VM.') from None
    finally:
        conn.close()
    return f'http://127.0.0.1:{local}/'


if __name__ == '__main__':
    if len(sys.argv) == 4:
        with socket.socket(fileno=int(sys.argv[2])) as server:
            serve(server, int(sys.argv[1]), int(sys.argv[3]))
    elif len(sys.argv) == 2:
        print(preview(sys.argv[1]))
    else:
        raise SystemExit('Usage: preview VM_HTTP_PORT')

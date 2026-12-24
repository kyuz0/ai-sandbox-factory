"""Own one private OpenCode server and issue single-use links over the editor pipe."""
import base64
import http.client
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time

settings = json.loads(sys.stdin.readline())
password = secrets.token_urlsafe(32)
auth = 'Basic ' + base64.b64encode(('opencode:' + password).encode()).decode()
stopping = threading.Event()
for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(signum, lambda *_: stopping.set())


def api(method, path):
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        client.request(method, path, headers={'Authorization': auth})
        response = client.getresponse()
        if method == 'GET' and response.status == 503:
            raise ConnectionError('OpenCode is still starting (HTTP 503).')
        if response.status != 200:
            raise RuntimeError(f'OpenCode {path} returned HTTP {response.status}. Reopen the sandbox.')
        return json.load(response)
    finally:
        client.close()


def control():
    try:
        for line in sys.stdin:
            if not re.fullmatch(r'[0-9a-f]{32}\n', line):
                continue
            try:
                code = api('POST', '/api/pair')['code']
                if not re.fullmatch(r'[A-Za-z0-9_-]{22}', code):
                    raise ValueError('Invalid pairing code')
            except (OSError, http.client.HTTPException, RuntimeError, KeyError, ValueError, TypeError):
                code = 'error'
            print(line.strip(), code, flush=True)
    finally:
        stopping.set()


def drain():
    for _ in process.stdout:
        pass


# Use the same lease as OpenCode's standalone client. In this mode OpenCode
# clears its password before starting tools and exits when the lease closes.
process = subprocess.Popen(['/usr/local/bin/opencode', 'serve', '--stdio', '--hostname', '127.0.0.1', '--port', '0'],
                           cwd=settings['cwd'], env={**os.environ, 'OPENCODE_PASSWORD': password},
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
try:
    ready = json.loads(process.stdout.readline())
    match = re.fullmatch(r'http://127\.0\.0\.1:(\d{1,5})/?', ready['url'])
    if not match:
        raise ValueError('OpenCode did not bind to a private address.')
    port = int(match[1])
    threading.Thread(target=drain, daemon=True).start()
    deadline = time.monotonic() + 55
    while process.poll() is None and not stopping.is_set():
        try:
            api('GET', '/api/info')
            print('ready', port, flush=True)
            threading.Thread(target=control, daemon=True).start()
            break
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise
            stopping.wait(.25)
    while process.poll() is None and not stopping.wait(1):
        pass
    if process.returncode:
        raise SystemExit(process.returncode)
finally:
    process.stdin.close()
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    if process.poll() is None:
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

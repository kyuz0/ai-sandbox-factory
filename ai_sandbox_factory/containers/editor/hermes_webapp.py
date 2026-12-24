"""Run the upstream Hermes Webapp inside the workspace for one attached editor."""
import http.client
import json
import os
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit


def sign_in_url(port):
    # The gateway knows the live callback address. A config file alone does
    # not establish which policy the listener actually started with.
    query = ("import json; from pathlib import Path; from hermes_cli.webapp_launcher import _control; "
             "print(json.dumps(_control(Path.home()/'.hermes', 'webapp-launch')['result']))")
    result = json.loads(subprocess.check_output(
        ['/opt/hermes/.venv/bin/python', '-I', '-c', query], cwd='/opt/hermes',
        stdin=subprocess.DEVNULL, timeout=10))
    address = urlsplit(result['url'])
    if result.get('sign_in') is not True or address.scheme != 'https' or address.path != '/':
        raise ValueError('Register an HTTPS origin with hermes webapp register --public-url first.')
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        client.request('GET', '/api/sessions', headers={'Host': address.netloc,
                       'X-Forwarded-Host': address.netloc, 'X-Forwarded-Proto': 'https'})
        if client.getresponse().status != 401:
            raise ValueError('Hermes did not require sign-in for sessions. Mobile access remains closed.')
        client.close()
        client.request('GET', '/api/auth/providers', headers={'Host': address.netloc,
                       'X-Forwarded-Host': address.netloc, 'X-Forwarded-Proto': 'https'})
        response = client.getresponse()
        if response.status != 200 or not json.loads(response.read(65536)).get('providers'):
            raise ValueError('Configure interactive sign-in with hermes webapp register before using Hermes Mobile.')
    finally:
        client.close()
    return address.netloc

settings = json.loads(sys.stdin.readline())
port = settings['webapp_port']
stopping = threading.Event()
for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(signum, lambda *_: stopping.set())


def disconnected():
    sys.stdin.read()
    stopping.set()


threading.Thread(target=disconnected, daemon=True).start()
if not settings.get('mobile'):
    os.environ['FACTORY_PRIVATE_WEBAPP'] = '1'
os.environ['HERMES_WEBAPP_DIST'] = '/opt/hermes/apps/desktop/dist-webapp'
command = ['/usr/local/bin/hermes', 'gateway', 'run', '--listen', f'127.0.0.1:{port}']
process = subprocess.Popen(command, cwd=settings['cwd'], stdin=subprocess.DEVNULL,
                           stdout=sys.stderr, start_new_session=True)
try:
    deadline = time.monotonic() + 55
    while process.poll() is None and not stopping.is_set():
        client = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
        try:
            client.request('GET', '/')
            reply = client.getresponse()
            if reply.status == 302:
                print('sign-in ' + sign_in_url(port), flush=True)
                break
            if reply.status == 200 and b'hermes' in reply.read(262144).lower():
                print('ready', flush=True)
                break
        except (OSError, http.client.HTTPException):
            pass
        finally:
            client.close()
        if time.monotonic() >= deadline:
            raise RuntimeError('Hermes Webapp did not become ready.')
        stopping.wait(.25)
    while process.poll() is None and not stopping.wait(1):
        pass
finally:
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

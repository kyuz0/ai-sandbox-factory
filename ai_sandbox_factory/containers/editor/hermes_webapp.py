"""Run the upstream Hermes Webapp inside the workspace for one attached editor."""
import http.client
import json
import os
import signal
import subprocess
import sys
import threading
import time

settings = json.loads(sys.stdin.readline())
port = settings['webapp_port']
stopping = threading.Event()
for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(signum, lambda *_: stopping.set())


def disconnected():
    sys.stdin.read()
    stopping.set()


threading.Thread(target=disconnected, daemon=True).start()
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

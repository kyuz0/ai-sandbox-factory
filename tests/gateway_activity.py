"""Exercise a disposable gateway image with simulated writer faults on Linux Podman."""
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai_sandbox_factory import sandbox

PROBE = r"""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os, signal, socket, threading, time
from pathlib import Path

class Origin(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(403 if self.path.startswith('/private') else 200)
        self.end_headers()
    def log_message(self, *args):
        pass

server = ThreadingHTTPServer(('127.0.0.1', 18800), Origin)
threading.Thread(target=server.serve_forever, daemon=True).start()
class Gateway(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect('/run/egress/proxy.sock')
        if self._tunnel_host:
            self._tunnel()

def request(port, path, status):
    client = Gateway('localhost', 3128, timeout=10)
    client.request('GET', f'http://127.0.0.1:{port}/{path}?token=REDACT_ME')
    response = client.getresponse()
    assert response.status == status, (port, response.status)
    response.read()
    client.close()

def traffic():
    request(18800, 'good', 200)
    request(18800, 'private', 403)
    request(18801, 'blocked', 403)

for _ in range(100):
    try:
        traffic()
        break
    except (FileNotFoundError, ConnectionRefusedError):
        time.sleep(.1)
else:
    raise RuntimeError('Gateway never ready')
current = Path('/run/factory-activity/current')
for _ in range(60):
    if current.exists() and len(current.read_bytes().splitlines()) >= 3:
        break
    time.sleep(.1)
print(current.read_text()[:350], flush=True)
data = current.read_text()
assert 'TCP_DENIED 403' in data and 'TCP_MISS 403' in data and 'TCP_MISS 200' in data
assert 'REDACT_ME' not in data and 'private' not in data
def dropped():
    return next(int(row.split()[-1]) for row in Path('/proc/net/udp').read_text().splitlines()[1:]
                if row.split()[1] == '0100007F:0C43')

def check_records(repetitions):
    expected = 3 * repetitions
    for _ in range(60):
        saved = current.read_text()
        if len(saved.splitlines()) >= expected:
            break
        time.sleep(.1)
    assert len(saved.splitlines()) == expected, len(saved.splitlines())
    for status in ('TCP_MISS 200', 'TCP_MISS 403', 'TCP_DENIED 403'):
        assert saved.count(status) == repetitions, status
    assert 'REDACT_ME' not in saved and 'private' not in saved

check_records(1)
initial = dropped()
for _ in range(150):
    traffic()
check_records(151)
assert dropped() == initial
print('Recorder running: 450 expected responses, 450 saved (150 allowed, 150 upstream 403, 150 gateway blocks)', flush=True)
from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor(max_workers=4) as pool:
    list(pool.map(lambda _: traffic(), range(100)))
check_records(251)
assert dropped() == initial
print('Four concurrent clients: 300 expected responses, 300 saved', flush=True)
writer, = [int(p.parent.name) for p in Path('/proc').glob('[0-9]*/cmdline')
           if p.read_bytes().split(bytes(1))[2:4] == [b'/usr/local/lib/network_events.py', b'']]
os.kill(writer, signal.SIGSTOP)
try:
    # Fill the stopped writer's kernel queue, observing actual drops.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        for _ in range(4096):
            sender.sendto(b'discard', ('127.0.0.1', 3139))
    drops = dropped()
    assert drops > initial
    print('Dummy messages discarded before requests:', drops - initial, flush=True)
    for _ in range(150):
        traffic()
    lost = dropped() - drops
    print('Recorder paused with full queue: 450 expected responses, new event drops:', lost, flush=True)
    assert lost > 0
finally:
    os.kill(writer, signal.SIGCONT)
time.sleep(1)
retained = len(current.read_text().splitlines()) - 753
print('Records from paused interval after resuming:', retained, flush=True)
assert retained + lost == 450
traffic()
time.sleep(.4)
assert '# incomplete' in current.read_text()
assert len(current.read_text().splitlines()) == 753 + retained + 4
print('Visible gap marker and three new records after recovery', flush=True)
# Exercise the CONNECT tunnel used by HTTPS without relying on an external site.
client = Gateway('localhost', 3128, timeout=10)
client.set_tunnel('127.0.0.1', 18800)
client.request('GET', '/hidden?token=REDACT_ME')
response = client.getresponse()
assert response.status == 200
response.read()
client.close()
for _ in range(60):
    if 'CONNECT 127.0.0.1 18800 TCP_TUNNEL 200' in current.read_text():
        break
    time.sleep(.1)
else:
    raise AssertionError(current.read_text()[-220:])
assert 'hidden' not in current.read_text() and 'REDACT_ME' not in current.read_text()
print('CONNECT tunnel through sandbox proxy socket passed', flush=True)
client = Gateway('localhost', 3128, timeout=10)
client.request('CONNECT', '[::1]:443', headers={'Host': '[::1]:443'})
response = client.getresponse()
assert response.status == 403
response.read()
client.close()
for _ in range(60):
    if 'CONNECT [::1] 443 TCP_DENIED 403' in current.read_text():
        break
    time.sleep(.1)
else:
    raise AssertionError(current.read_text()[-220:])
print('IPv6 destination recorded after denial', flush=True)
current.rename(current.with_name('before'))
if current.with_name('full-test').exists():
    import errno
    fill = current.with_name('fill')
    try:
        fill.write_bytes(bytes(1024 * 1024))
    except OSError as exc:
        assert exc.errno == errno.ENOSPC
    else:
        raise AssertionError('Expected full tmpfs')
else:
    current.symlink_to('/dev/full')
    fill = current
traffic()
time.sleep(2)
fill.unlink()
traffic()
time.sleep(2)
assert current.read_text().startswith('# incomplete\n')
os.kill(writer, signal.SIGKILL)
for _ in range(10):
    traffic()
time.sleep(2)
before = current.stat().st_size
traffic()
time.sleep(.4)
assert current.stat().st_size > before, 'writer did not recover after exit'
assert current.read_text().count('# incomplete') == 2
if not current.with_name('full-test').exists():
    line = b'1798623051.499 GET 127.0.0.1 18800 TCP_MISS 200\n'
    current.write_bytes(line * (1048576 // len(line)))
    traffic()
    for _ in range(60):
        if current.stat().st_size < 1000 and len(current.read_text().splitlines()) == 3:
            break
        time.sleep(.1)
    previous = current.with_name('previous')
    assert previous.read_bytes() == line * (1048576 // len(line))
    assert current.stat().st_mode & 0o777 == previous.stat().st_mode & 0o777 == 0o600
    check_records(1)
    print('Rotation with private permissions passed', flush=True)
print('writer storage error, recovery and writer exit passed', flush=True)
"""

def main(image, full=False):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        network = root / 'network'
        network.mkdir(mode=0o700)
        conf = root / 'squid.conf'
        conf.write_text(sandbox.squid_config([('127.0.0.1', 18800)]))
        cid = subprocess.check_output(['podman', 'run', '-d', '--network=none',
            '--cap-drop=ALL', '--cap-add=CHOWN', '--cap-add=SETUID', '--cap-add=SETGID',
            '--cap-add=DAC_OVERRIDE', '--security-opt=no-new-privileges',
            '-v', f'{conf}:/etc/squid/sandbox.conf:ro,Z',
            *(['--tmpfs=/run/factory-activity:rw,size=64k'] if full else ['-v', f'{network}:/run/factory-activity:rw,Z']), '--tmpfs=/run/egress',
            image], text=True).strip()
        try:
            if full:
                subprocess.run(['podman','exec',cid,'touch','/run/factory-activity/full-test'], check=True)
            subprocess.run(['podman','exec','-i',cid,'python3','-'], input=PROBE, text=True, check=True)
            if not full:
                assert (network / 'current').stat().st_uid == root.stat().st_uid
        finally:
            subprocess.run(['podman','rm','-f',cid], check=True)

if __name__ == '__main__':
    main(sys.argv[1])
    main(sys.argv[1], full=True)

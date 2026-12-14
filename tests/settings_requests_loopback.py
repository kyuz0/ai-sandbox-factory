"""Exercise first host-loopback access using the installed Factory and request clients."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.server.marker)


def exercise(root, allowed, blocked):
    name = 'route-' + secrets.token_hex(7)
    workspace = root / 'workspace'
    workspace.mkdir()
    state = root / 'state' / name
    env = dict(os.environ, SANDBOX_REGISTRY_DIR=str(root / 'library'))

    def command(*args, data=None):
        return subprocess.check_output(args, env=env, text=True, input=data)

    def factory(*args):
        return command(sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state.parent), *args)

    def requests(*args):
        return json.loads(factory('requests', *args, '--json'))

    def saved():
        return json.loads((state / 'config.json').read_text())

    def info(container):
        record, = json.loads(command('podman', 'inspect', container))
        assert record['Config']['Labels']['io.pi-sandbox-factory.name'] == name
        return record

    def inside(*args, data=None):
        return command('podman', 'exec', '-i', dev, *args, data=data)

    def probe(server):
        return inside('curl', '--max-time', '15', '-siS', f'http://local-model.internal:{server.server_port}/')

    def approve():
        payload = {'version': 2, 'changes': [{'type': 'add_destinations', 'destinations': [
            {'host': 'local-model.internal', 'port': allowed.server_port}]}], 'reason': 'Read the loopback test service.'}
        request = json.loads(inside('sandbox-request', 'submit', '--stdin', data=json.dumps(payload)))
        rid = request['id']
        review = requests('review', name, rid)
        print('Review', review['runtime_effect'], review['notes'], flush=True)
        requests('approve', name, '--review', review['review_id'])
        deadline = time.monotonic() + 360
        while time.monotonic() < deadline:
            result = requests('show', name, rid)
            if result['state'] not in ('applying', 'pending'):
                print('Result', result['state'], result.get('message'), flush=True)
                return review, result
            time.sleep(1)
        raise AssertionError('No terminal request result')

    from ai_sandbox_factory import sandbox
    print('Fixture', name, flush=True)
    try:
        factory('create', name, '--engine', 'podman', '--workspace', str(workspace),
                '--network', 'allowlist', '--image-source', 'prebuilt', '--editor', 'browser', '--start', '--json')
        before = saved()
        assert not before.get('local_model_ports') and not before.get('local_model_gateway')
        dev, proxy = sandbox.names(before)[:2]
        original, gateway = info(dev), info(proxy)
        assert any(row['Destination'] == '/workspace' and row['Source'] == str(workspace) for row in original['Mounts'])
        marker = secrets.token_hex(12)
        (workspace / 'marker').write_text(marker)
        chat = '/home/node/.pi/agent/sessions/--workspace--/route-test.jsonl'
        session = json.dumps({'type': 'session', 'version': 3, 'id': marker, 'cwd': '/workspace'}) + '\n'
        inside('mkdir', '-p', str(Path(chat).parent))
        inside('tee', chat, data=session)
        inside('tee', '/home/node/marker', data=marker)
        # Simulate an engine that accepts the new gateway but omits its
        # host entry. Only the first launch of this exact fixture is affected.
        if sys.platform.startswith('linux'):
            real = shutil.which('podman')
            fault = root / 'omit-mapping'
            fault.write_text(proxy)
            wrapper = root / 'podman'
            wrapper.write_text(f"""#!{sys.executable}
import os, sys
from pathlib import Path
flag = Path({str(fault)!r})
args = sys.argv[1:]
if flag.exists() and args[:4] == ['run', '-d', '--name', flag.read_text()]:
    args.remove('--add-host=local-model.internal:169.254.1.2')
    flag.unlink()
os.execv({real!r}, ['podman', *args])
""")
            wrapper.chmod(0o700)
            original_path = env['PATH']
            env['PATH'] = str(root) + os.pathsep + original_path
            policy = {path: path.read_bytes() for path in (state / 'allowlist.txt', state / 'squid.conf')}
            _, failed = approve()
            env['PATH'] = original_path
            assert not fault.exists() and failed['state'] == 'failed', failed
            assert 'local-model.internal' in json.dumps(failed)
            assert saved() == before
            assert all(path.read_bytes() == content for path, content in policy.items())
            for old, container in ((original, dev), (gateway, proxy)):
                restored = info(container)
                assert restored['Id'] == old['Id'] and restored['State']['Running']
            assert requests('show', name, failed['id'])['state'] == 'failed'
            assert ' 403 ' in probe(allowed).splitlines()[0]
            assert inside('cat', chat) == session
            print('PASS missing mapping rolls back both containers and preserves the failed receipt', flush=True)
        review, result = approve()
        current = saved()
        print('Configuration', current.get('local_model_ports'), current.get('local_model_gateway'), flush=True)
        response = probe(allowed)
        assert ' 200 ' in response.splitlines()[0], response[:460]
        assert result['state'] == 'applied' and allowed.marker.decode() in response
        assert ' 403 ' in probe(blocked).splitlines()[0]
        assert current['model_providers'] == before['model_providers']
        assert current['network'] == 'allowlist' and current['local_model_gateway']
        assert sandbox.local_model_ports(current['local_model_ports']) == [allowed.server_port]
        assert sandbox.parse_rules((state / 'allowlist.txt').read_text()) == [('local-model.internal', allowed.server_port)]
        assert review['runtime_effect'] == 'replace' and 'interrupt' in ' '.join(review['notes'])
        assert info(dev)['Id'] != original['Id'] and info(proxy)['Id'] != gateway['Id']
        assert inside('cat', '/workspace/marker') == inside('cat', '/home/node/marker') == marker
        assert inside('cat', chat) == session
        print('PASS first route, denied neighbor and preserved state', flush=True)
    finally:
        if (state / 'config.json').is_file():
            assert saved()['name'] == name and saved()['workspace'] == str(workspace)
            factory('delete', name)


def run():
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as allowed, ThreadingHTTPServer(('127.0.0.1', 0), Handler) as blocked:
        for server in (allowed, blocked):
            server.marker = secrets.token_hex(16).encode()
            Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory(prefix='factory-loopback-') as root:
                exercise(Path(root), allowed, blocked)
        finally:
            allowed.shutdown()
            blocked.shutdown()


if __name__ == '__main__':
    run()

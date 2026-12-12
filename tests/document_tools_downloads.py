"""Exercise the shipped document installer against an interrupted build dependency.

All artifacts and the HTTP server live in one disposable, network-disabled
container. The actual installer must recover and build the complete package.
"""
import argparse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import threading
import zipfile
_BUILD_BACKEND = r"""
from pathlib import Path
import zipfile
import factory_build_fixture
import subprocess
import sys

def get_requires_for_build_wheel(config_settings=None):
    return []

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    assert factory_build_fixture.VALUE == 'ready'
    name = 'factory_nested_download_fixture-1.0.0-py3-none-any.whl'
    with zipfile.ZipFile(Path(wheel_directory) / name, 'w') as z:
        z.writestr('factory_nested_download_fixture/__init__.py', 'VALUE="complete"\n')
        z.writestr('factory_nested_download_fixture/payload.bin', Path(factory_build_fixture.__file__).with_name('payload.bin').read_bytes())
        command = "import json;from pip._internal.commands import create_command;o,_=create_command('install').parse_args([]);print(json.dumps({'timeout':o.timeout,'resumes':o.resume_retries}))"
        policy = subprocess.check_output([sys.executable, '-I', '-c', command], text=True)
        z.writestr('factory_nested_download_fixture/policy.json', policy)
        z.writestr('factory_nested_download_fixture-1.0.0.dist-info/METADATA', 'Metadata-Version: 2.1\nName: factory-nested-download-fixture\nVersion: 1.0.0\n')
        z.writestr('factory_nested_download_fixture-1.0.0.dist-info/WHEEL', 'Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        z.writestr('factory_nested_download_fixture-1.0.0.dist-info/RECORD', '')
    return name
"""

def check_download():
    payload = os.urandom(2 * 1024 * 1024)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_STORED) as z:
        z.writestr('factory_build_fixture/__init__.py', 'VALUE="ready"\n')
        z.writestr('factory_build_fixture/payload.bin', payload)
        z.writestr('factory_build_fixture-1.0.0.dist-info/METADATA', 'Metadata-Version: 2.1\nName: factory-build-fixture\nVersion: 1.0.0\n')
        z.writestr('factory_build_fixture-1.0.0.dist-info/WHEEL', 'Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        z.writestr('factory_build_fixture-1.0.0.dist-info/RECORD', '')
    wheel = buffer.getvalue()
    wheel_hash = hashlib.sha256(wheel).hexdigest()
    requests = []
    source = b''

    class Handler(BaseHTTPRequestHandler):

        def log_message(self, *args):
            pass

        def do_GET(self):
            helper = self.path.endswith('.whl')
            body = wheel if helper else source
            offset = int(self.headers.get('Range', 'bytes=0-').split('=')[1].split('-')[0])
            requests.append({'helper': helper, 'range': self.headers.get('Range'), 'offset': offset})
            self.send_response(206 if offset else 200)
            self.send_header('Content-Length', str(len(body) - offset))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('ETag', hashlib.sha256(body).hexdigest())
            if offset:
                self.send_header('Content-Range', f'bytes {offset}-{len(body) - 1}/{len(body)}')
            self.end_headers()
            if helper and sum((r['helper'] for r in requests)) == 1:
                self.wfile.write(body[offset:offset + min(32768, max(1, (len(body) - offset) // 2))])
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            self.wfile.write(body[offset:])
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    backend = _BUILD_BACKEND
    requirement = f'factory-build-fixture @ http://127.0.0.1:{server.server_port}/factory_build_fixture-1.0.0-py3-none-any.whl#sha256={wheel_hash}'
    project = '[build-system]\nrequires = [' + json.dumps(requirement) + ']\nbuild-backend = "backend"\nbackend-path = ["."]\n'
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
        for name, text in [('pyproject.toml', project), ('backend.py', backend)]:
            data = text.encode()
            info = tarfile.TarInfo('factory_nested_download_fixture-1.0.0/' + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    source = buffer.getvalue()
    Path('/opt/document-tools/requirements.txt').write_text(f'factory-nested-download-fixture @ http://127.0.0.1:{server.server_port}/factory_nested_download_fixture-1.0.0.tar.gz#sha256={hashlib.sha256(source).hexdigest()}\n')
    env = os.environ.copy()
    for key in ('PIP_RESUME_RETRIES', 'PIP_DEFAULT_TIMEOUT', 'PIP_TIMEOUT'):
        env.pop(key, None)
    env['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
    env['PIP_TIMEOUT'] = '7'
    try:
        result = subprocess.run(['sh', '/opt/document-tools/install-document-tools.sh', '--no-index', '--no-deps', '--no-input'], env=env, stdin=subprocess.DEVNULL, text=True, capture_output=True)
        if result.returncode:
            print(result.stdout + result.stderr, file=sys.stderr)
            result.check_returncode()
        rows = [row for row in requests if row['helper']]
        assert len(rows) >= 2, 'The interrupted build dependency was not retried'
        actual = Path('/opt/document-tools/lib/factory_nested_download_fixture/payload.bin').read_bytes()
        assert hashlib.sha256(actual).digest() == hashlib.sha256(payload).digest(), 'Build dependency bytes changed'
        policy = json.loads(Path('/opt/document-tools/lib/factory_nested_download_fixture/policy.json').read_text())
        assert policy == {'timeout': 7.0, 'resumes': 5}, policy
        print(json.dumps({'check': 'isolated build dependency download recovery', 'result': 'passed', 'requests': rows, 'payload_sha256': hashlib.sha256(payload).hexdigest()}))
    finally:
        server.shutdown()

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--image', help='Already built Pi common image')
    mode.add_argument('--inside-image', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.inside_image:
        check_download()
    else:
        result = subprocess.run(
            ['podman', 'run', '--rm', '-i', '--pull=never', '--network=none',
             '--http-proxy=false', '--cap-drop=ALL', '--security-opt=no-new-privileges',
             '--user=0:0', '--entrypoint', 'python3', args.image, '-', '--inside-image'],
            input=Path(__file__).read_text(), text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode:
            print(result.stdout, end='')
            result.check_returncode()
        try:
            receipt = json.loads(result.stdout)
        except ValueError as error:
            raise ValueError('Document download check returned no completed receipt: ' + result.stdout) from error
        requests = receipt.get('requests') if isinstance(receipt, dict) else None
        if (not isinstance(receipt, dict) or receipt.get('result') != 'passed'
                or receipt.get('check') != 'isolated build dependency download recovery'
                or not isinstance(requests, list) or len(requests) < 2):
            raise ValueError('Document download check did not complete: ' + result.stdout)
        print(result.stdout, end='')
if __name__ == '__main__':
    main()

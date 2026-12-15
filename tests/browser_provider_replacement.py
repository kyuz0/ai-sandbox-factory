"""Run the shipped editor and settings worker against a private Factory package."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from ai_sandbox_factory import sandbox
from browser_toolbar import _run, exercise


class Catalogue(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != '/v1/models':
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({'data': [{'id': 'fixture-local', 'context_length': 32768}]}).encode())


def private_install(output, local):
    # Exercise a saved base from before COPY --chmod, including a separately
    # spawned settings worker. Never change the checkout or the caller's umask.
    with tempfile.TemporaryDirectory(prefix='factory-private-install-') as directory:
        root = Path(directory).resolve()
        package = shutil.copytree(sandbox.ROOT, root / 'ai_sandbox_factory',
                                  ignore=shutil.ignore_patterns('__pycache__', 'node_modules', 'web_ui'))
        recipe = package / 'profiles/base/Dockerfile'
        recipe.write_text(recipe.read_text().replace('COPY --chmod=0644 ', 'COPY '))
        # Reproduce the same historic profile manifest as the pre-chmod image.
        manifest = recipe.with_name('profile.json')
        manifest.write_text(manifest.read_text().replace('"hermes", ', ''))
        for folder in ('profiles/base', 'providers', 'containers/dev'):
            for path in (package / folder).rglob('*'):
                path.chmod(0o700 if path.is_dir() or path.stat().st_mode & 0o111 else 0o600)
        script = Path(__file__).resolve()
        env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(root), str(script.parent))))
        subprocess.run([sys.executable, script, '--child', '--output', output, *(['--local'] if local else [])],
                       cwd=root, env=env, check=True, umask=0o077)
        for name in ('profiles/base/check.py', 'providers/provider-runner.mjs', 'providers/local/adapter.mjs'):
            assert (package / name).stat().st_mode & 0o777 == 0o600


def check(output, local):
    assert sandbox.ROOT == Path.cwd() / 'ai_sandbox_factory'
    assert sandbox.tree_digest(sandbox.ROOT / 'profiles/base') == '24504c9d952d28bf'

    with ThreadingHTTPServer(('127.0.0.1', 0), Catalogue) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            _run(output, create_configuration={'image_source': 'local' if local else 'prebuilt',
                                               'local_model_ports': str(server.server_port),
                                               'allowlist': f'local-model.internal:{server.server_port}'},
                 exercise_check=lambda state, folder, launcher: exercise(state, folder, provider_replacement=True))
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--local', action='store_true', help='Build the common image from private sources.')
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    (check if args.child else private_install)(args.output.resolve(), args.local)

"""Synthetic TLS Git-host and repository-companion fixtures; no account access."""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import threading

ROOT = Path(__file__).parents[1]
COMPANION = ROOT / 'ai_sandbox_factory/connectors/companion'
TOOLS = ROOT / 'ai_sandbox_factory/containers/dev/cli-tools'


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


module('factory_http', TOOLS / 'factory_http.py')
module('repository_api', COMPANION / 'repository_api.py')
store = module('repository_store', COMPANION / 'repository_store.py')
broker = module('repository_broker', COMPANION / 'repository_broker.py')


def certificate(directory):
    cert, key = directory / 'cert.pem', directory / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                    '-nodes', '-keyout', str(key), '-out', str(cert), '-days', '1', '-subj', '/CN=localhost',
                    '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1'],
                   check=True, capture_output=True)
    return cert, key


class UnixHTTP(HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost')
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(self.path)


class Provider:
    def __init__(self, cert, key):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def request(self):
                content = b''.join(sys.modules['factory_http'].RequestBody(self.headers, self.rfile))
                event = {'method': self.command, 'path': self.path, 'headers': dict(self.headers), 'body': content}
                self.server.events.append(event)
                selected = self.server.responses.get((self.command, self.path), (200, {}, b'{"fixture":true}'))
                if callable(selected):
                    selected = selected(self, event)
                    if selected is None:
                        return
                status, fields, body = selected
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                self.send_response(status)
                for name, value in fields.items():
                    self.send_header(name, value)
                if 'Content-Type' not in fields:
                    self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(body)

            do_GET = request
            do_POST = request
            do_PUT = request
            do_PATCH = request
            do_DELETE = request

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.server.events, self.server.responses = [], {}
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f'https://127.0.0.1:{self.server.server_port}'

    @property
    def events(self):
        return self.server.events

    @property
    def responses(self):
        return self.server.responses

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class Companion:
    def __init__(self, directory, cert, repositories):
        self.socket = directory / 'api.sock'
        self.store = store.Store(directory / 'tokens.json')
        self.server = broker.Server(self.socket, self.store, tls_context=ssl.create_default_context(cafile=str(cert)))
        self.repositories = {store.identity(row): row for row in repositories}
        self.server.control({'operation': 'configure', 'name': 'fixture', 'repositories': self.repositories})
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def token(self, repository, token='synthetic-private-token'):
        self.server.control({'operation': 'save-token', 'repository': store.identity(repository), 'token': token})

    def request(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        return self.request_raw(method, path, data, headers)

    def request_raw(self, method, path, data, headers=None):
        client = UnixHTTP(self.socket)
        try:
            try:
                client.request(method, path, body=data, headers=headers or {})
            except BrokenPipeError:
                # An early HTTP rejection may close the socket before its body is sent.
                # Read that response once; never retry a potentially mutating request.
                pass
            response = client.getresponse()
            result = response.read()
            return response.status, dict(response.getheaders()), result
        finally:
            client.close()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

"""Git smart HTTP and finite REST requests for host-configured repositories."""
import base64
import errno
import select
from datetime import datetime, timezone
from http.client import HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import shlex
import signal
import socket
import socketserver
import threading
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from factory_http import BodyError, RequestBody, decoded_chunks, redact, redact_chunks, response_chunks, watch_disconnect
from repository_api import Denied, ROUTES, authorize, help_routes
from repository_store import Store, identity


class MissingToken(ValueError):
    pass


class Download:
    """Present urllib downloads through the same streaming response interface."""
    def __init__(self, response):
        self.response = response
        self.status = response.code

    def getheader(self, name, default=None):
        return self.response.headers.get(name, default)

    def read1(self, count):
        return self.response.read1(count)

    def read(self, count=-1):
        return self.response.read(count)

    @property
    def length(self):
        return getattr(self.response, 'length', getattr(getattr(self.response, 'fp', None), 'length', None))


class Tracker:
    def __init__(self):
        self.lock = threading.Lock()
        self.sockets = []
        self.cancelled = False
        self.wakeup, self.wake = socket.socketpair()

    def register(self, value):
        with self.lock:
            if self.cancelled:
                raise OSError(errno.ECANCELED, 'Repository request cancelled')
            else:
                self.sockets.append(value)

    def cancel(self):
        with self.lock:
            if not self.cancelled:
                self.wake.send(b'x')
            self.cancelled = True
            for value in self.sockets:
                try:
                    # Interrupt the TCP wait without mutating an SSLSocket's
                    # TLS object while its request thread is reading it.
                    socket.socket.shutdown(value, socket.SHUT_RDWR)
                except OSError:
                    pass


    def close(self):
        self.sockets.clear()
        self.wakeup.close()
        self.wake.close()


class Connection(HTTPSConnection):
    def __init__(self, *args, tracker, **kwargs):
        super().__init__(*args, **kwargs)
        self.tracker = tracker

    def connect(self):
        if self.tracker.cancelled:
            raise OSError(errno.ECANCELED, 'Repository request cancelled')
        # DNS uses the system resolver. Once resolved, both TCP connection and
        # TLS handshake can be interrupted without a per-request duration cap.
        failure = None
        for family, kind, protocol, _, address in socket.getaddrinfo(self.host, self.port, 0, socket.SOCK_STREAM):
            raw = None
            try:
                raw = socket.socket(family, kind, protocol)
                if self.source_address:
                    raw.bind(self.source_address)
                raw.setblocking(False)
                status = raw.connect_ex(address)
                if status in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY):
                    poll = select.poll()
                    poll.register(raw, select.POLLOUT | select.POLLERR | select.POLLHUP)
                    poll.register(self.tracker.wakeup, select.POLLIN)
                    events = poll.poll()
                    if self.tracker.cancelled or any(fd == self.tracker.wakeup.fileno() for fd, _ in events):
                        raise OSError(errno.ECANCELED, 'Repository request cancelled')
                    status = raw.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if status:
                    raise OSError(status, os.strerror(status))
                raw.setblocking(True)
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host, do_handshake_on_connect=False,
                                                      suppress_ragged_eofs=False)
                self.tracker.register(self.sock)
                self.sock.do_handshake()
                return
            except OSError as error:
                if raw is not None:
                    raw.close()
                # A failed address must not reset HTTPConnection's request
                # state: the next address still serves this same request.
                if self.sock is not None:
                    self.sock.close()
                    self.sock = None
                if self.tracker.cancelled:
                    raise
                failure = error
        if failure:
            raise failure
        raise OSError('The Git host address did not resolve to a TCP endpoint.')

    def close(self):
        # http.client calls close() as soon as it sees Connection: close,
        # while HTTPResponse still owns the stream. Keep the socket registered
        # until the request finishes so cancellation can interrupt that body.
        super().close()


class LogRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, stream, code, message, headers, url):
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None or parsed.fragment:
            stream.close()
            raise HTTPException('The log download redirected to a URL other than an HTTPS URL without sign-in details. '
                            'Open the job on the Git host to inspect its log download.')
        # A fresh request never inherits Authorization, PRIVATE-TOKEN or cookies.
        # The standard handler retains its normal redirect-loop detection.
        return Request(url, headers={'Accept-Encoding': 'identity', 'User-Agent': 'AI-Sandbox-Factory'}, method='GET')


class LogHTTPS(HTTPSHandler):
    def __init__(self, tracker, context=None):
        super().__init__(context=context)
        self.tracker = tracker

    def https_open(self, request):
        return self.do_open(lambda *args, **kwargs: Connection(*args, tracker=self.tracker, **kwargs),
                            request, context=self._context)


def log(request, stage, message, tokens=(), **details):
    value = {'time': datetime.now(timezone.utc).isoformat(), 'request_id': request,
             'stage': stage, 'message': redact(message, tokens), **details}
    print(json.dumps(value, ensure_ascii=True), flush=True)


def upstream(repository, api=False):
    parsed = urlsplit(repository['url'])
    if not api:
        return parsed.hostname, parsed.port, parsed.path + '.git'
    path = unquote(parsed.path.lstrip('/'))
    if repository['forge'] == 'github':
        return (('api.github.com', None, '/repos/' + parsed.path.lstrip('/')) if parsed.netloc == 'github.com' else
                (parsed.hostname, parsed.port, '/api/v3/repos/' + parsed.path.lstrip('/')))
    return parsed.hostname, parsed.port, '/api/v4/projects/' + quote(path, safe='')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.request_id = getattr(self, 'request_id', uuid4().hex)
        self.started = getattr(self, 'started', False)
        self.tokens = self.server.tokens()
        self.stage = 'http-request'
        self.close_connection = True
        self.failure(code, message or self.responses.get(code, ('HTTP request error',))[0])

    def respond(self, status, data, content_type='application/json'):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        if status not in (204, 304):
            self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Factory-Request-ID', self.request_id)
        self.send_header('Connection', 'close')
        self.end_headers()
        self.started = True
        if self.command != 'HEAD':
            self.wfile.write(data)

    def failure(self, status, message):
        safe = redact(message, self.tokens)
        log(self.request_id, self.stage, safe, self.tokens, status=status)
        if not self.started:
            try:
                self.respond(status, (safe + '\nRequest: ' + self.request_id + '\n').encode(), 'text/plain; charset=utf-8')
            except OSError:
                pass  # The diagnostic is retained even when the caller has left.

    def reply(self, response, *, git=False, source='Git host', note=''):
        if response.status in (204, 304):
            self.respond(response.status, b'', 'application/octet-stream')
            return
        encoding = response.getheader('Content-Encoding', '').strip().lower()
        if (not git or not 200 <= response.status < 300) and encoding not in ('', 'identity', 'gzip', 'x-gzip'):
            raise HTTPException(f'The {source} returned HTTP {response.status} with unnegotiated '
                                f'Content-Encoding {encoding!r}; identity was requested.')
        if not 200 <= response.status < 300:
            # Git must not open a credential prompt against its loopback relay.
            status = 502 if response.status == 401 else response.status
            project = getattr(self, 'repository_url', '')
            prefix = f'The {source}' + (f' for {project}' if project else '') + f' returned HTTP {response.status}. ' + note
            if response.status == 401 and source == 'Git host':
                prefix += 'Ask the user to update the repository token in Factory. '
            self.send_response(status)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
        else:
            self.send_response(response.status)
            self.send_header('Content-Type', redact(response.getheader('Content-Type', 'application/octet-stream'), self.tokens))
            if git and response.getheader('Content-Encoding'):
                self.send_header('Content-Encoding', redact(response.getheader('Content-Encoding'), self.tokens))
            prefix = ''
        self.send_header('Transfer-Encoding', 'chunked')
        self.send_header('X-Factory-Request-ID', self.request_id)
        self.send_header('Connection', 'close')
        self.end_headers()
        self.started = True

        def write(chunk):
            if chunk:
                self.wfile.write(f'{len(chunk):x}\r\n'.encode() + chunk + b'\r\n')

        if prefix:
            write((prefix + '\nRequest: ' + self.request_id + '\n').encode())
            log(self.request_id, 'upstream-status', prefix, self.tokens, status=response.status)
        chunks = response_chunks(response) if git and not prefix else decoded_chunks(response)
        # Git success bodies are binary packs. Text API/log/error bodies can
        # redact an accidental service echo without buffering the whole response.
        if not git or prefix:
            chunks = redact_chunks(chunks, self.tokens)
        for chunk in chunks:
            if prefix:
                log(self.request_id, 'upstream-error', chunk.decode('utf-8', errors='replace'), self.tokens,
                    status=response.status)
            write(chunk)
        if self.tracker.cancelled:
            raise HTTPException('The repository request was cancelled by its caller.')
        self.wfile.write(b'0\r\n\r\n')

    def download_log(self, location, tracker):
        parsed = urlsplit(location)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None or parsed.fragment:
            raise HTTPException('The Git host returned a log download URL that is not HTTPS or contains sign-in details. '
                            'Open the job on the Git host to inspect its log download.')
        opener = build_opener(ProxyHandler({}), LogRedirects(), LogHTTPS(tracker, self.server.tls_context))
        try:
            downloaded = opener.open(Request(location, headers={'Accept-Encoding': 'identity', 'User-Agent': 'AI-Sandbox-Factory'}))
        except HTTPError as error:
            downloaded = error
        with downloaded:
            self.stage = 'log-response'
            self.reply(Download(downloaded), source='log download service')

    def require_token(self, repository, token):
        if token is None:
            command = ('ai-sandbox-factory repository-login ' + shlex.quote(self.server.name) + ' ' +
                       shlex.quote(repository['url']))
            raise MissingToken('No token is saved for ' + repository['url'] + '. '
                               'Ask the user to run this on their computer: ' + command)
        return token

    def git(self, repository, suffix, token, body):
        operations = {('GET', 'info/refs?service=git-upload-pack'): 'read',
                      ('GET', 'info/refs?service=git-receive-pack'): 'write',
                      ('POST', 'git-upload-pack'): 'read', ('POST', 'git-receive-pack'): 'write'}
        operation = operations.get((self.command, suffix))
        if operation is None:
            raise Denied('This connection supports Git smart HTTP clone, fetch and push only. '
                         'Use its factory:: HTTPS URL; Git LFS uses a separate protocol.')
        if operation == 'write' and repository['mode'] == 'read':
            raise Denied('This repository connection is Read only. Ask the user to select Contribute before pushing.')
        if self.command == 'GET' and not body.empty:
            raise BodyError('Git info/refs is a GET request without a body.')
        token = self.require_token(repository, token)
        headers = {key: self.headers[key] for key in ('Content-Type', 'Content-Encoding', 'Git-Protocol')
                   if self.headers.get(key)}
        # Error responses must remain readable and redactable by this broker,
        # independently of the workspace Git client's optional compression codecs.
        headers['Accept-Encoding'] = 'identity'
        user = 'x-access-token' if repository['forge'] == 'github' else 'oauth2'
        headers['User-Agent'] = 'AI-Sandbox-Factory'
        headers['Authorization'] = 'Basic ' + base64.b64encode((user + ':' + token).encode()).decode()
        self.request_upstream(repository, suffix, None if body.empty else body, headers, git=True)

    def api(self, repository, suffix, token, body):
        if self.command == 'GET' and not body.empty:
            raise BodyError('Repository API GET requests do not accept a body.')
        raw = b''.join(body)
        try:
            data = json.loads(raw) if raw else None
        except (UnicodeError, json.JSONDecodeError) as error:
            raise BodyError('The API request body must be UTF-8 JSON: ' + str(error)) from None
        if raw and not isinstance(data, dict):
            raise BodyError('The repository API request body must be a JSON object.')
        route, target = authorize(repository, self.command, suffix, data)
        token = self.require_token(repository, token)
        headers = {'Accept': 'application/json', 'Accept-Encoding': 'identity', 'User-Agent': 'AI-Sandbox-Factory'}
        if repository['forge'] == 'github':
            headers['Authorization'] = 'Bearer ' + token
        else:
            headers['PRIVATE-TOKEN'] = token
        if route.pr_comment and not repository['issues']:
            number = target.split('/')[1]
            self.stage = 'pull-request-check'
            host, port, base = upstream(repository, api=True)
            probe = Connection(host, port, context=self.server.tls_context, tracker=self.tracker)
            try:
                with watch_disconnect(self.connection, self.tracker.cancel):
                    probe.request('GET', base + '/pulls/' + number, headers=headers)
                    with probe.getresponse() as checked:
                        if checked.status == 404:
                            raise Denied('Create and update issues is off and this number is not an accessible pull request. '
                                         'Ask the user to enable Create and update issues to comment on an issue.')
                        if checked.status != 200:
                            self.reply(checked)
                            return
                        # Consume the response before beginning the comment request.
                        for _ in response_chunks(checked):
                            pass
            finally:
                probe.close()
        if data is not None:
            headers['Content-Type'] = 'application/json'
        encoded = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        self.request_upstream(repository, target, encoded, headers, log_download=route.log)

    def request_upstream(self, repository, suffix, body, headers, *, git=False, log_download=False):
        host, port, prefix = upstream(repository, api=not git)
        remote = Connection(host, port, context=self.server.tls_context, tracker=self.tracker)
        try:
            self.stage = 'upstream-request'
            with watch_disconnect(self.connection, self.tracker.cancel):
                remote.request(self.command, prefix + ('/' + suffix if suffix else ''), body=body,
                               headers=headers, encode_chunked=isinstance(body, RequestBody))
                self.stage = 'upstream-response'
                with remote.getresponse() as response:
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.getheader('Location', '')
                        if log_download and location:
                            response.close()
                            self.stage = 'log-download'
                            self.download_log(location, self.tracker)
                            return
                        self.reply(response, git=git,
                                   note='This connection does not follow Git or API redirects. '
                                        'Check the repository URL and hosting service in Factory, then retry. ')
                        return
                    self.reply(response, git=git)
        finally:
            remote.close()

    def handle_request(self):
        self.request_id = uuid4().hex
        self.started = False
        self.close_connection = True
        self.stage = 'request'
        self.tokens = self.server.tokens()
        self.tracker = Tracker()
        try:
            body = RequestBody(self.headers, self.rfile)
            if self.command == 'GET' and self.path == '/_factory/connections' and body.empty:
                self.respond(200, self.server.connections())
                return
            if self.command == 'GET' and self.path.startswith('/_factory/help/') and body.empty:
                with self.server.lock:
                    repository = self.server.grants.get(self.path.removeprefix('/_factory/help/'))
                if repository is None:
                    self.failure(404, 'This repository connection is no longer configured. Run sandbox-repo list.')
                else:
                    self.respond(200, ('\n'.join(help_routes(repository)) + '\n').encode(), 'text/plain; charset=utf-8')
                return
            pieces = self.path.split('/', 3)
            if len(pieces) != 4 or pieces[1] not in ('git', 'api'):
                self.failure(404, 'This repository connection does not provide that route. Use sandbox-repo help.')
                return
            namespace, identifier, suffix = pieces[1:]
            with self.server.lock:
                repository = self.server.grants.get(identifier)
                credential = self.server.store.records.get(identifier)
                self.tokens = self.server.tokens()
            if repository is None:
                self.failure(404, 'The repository connection is no longer configured. '
                             'Run sandbox-repo list and use one of the current project URLs.')
                return
            self.repository_url = repository['url']
            token = credential['token'] if credential else None
            if namespace == 'git':
                self.git(repository, suffix, token, body)
            else:
                self.api(repository, suffix, token, body)
        except Denied as error:
            self.failure(403, str(error))
        except MissingToken as error:
            self.failure(503, str(error))
        except (BodyError, ValueError) as error:
            self.failure(400, str(error))
        except (OSError, HTTPException) as error:
            message = ('Repository request was cancelled by its caller.' if self.tracker.cancelled else
                       f'Repository transport error {type(error).__name__}: {error}. '
                       'Check the Git host address, TLS trust and connectivity, then retry.')
            self.failure(502, message)
        finally:
            self.tracker.close()

    do_GET = handle_request
    do_POST = handle_request
    do_PUT = handle_request
    do_PATCH = handle_request
    do_DELETE = handle_request


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path, store, *, tls_context=None):
        super().__init__(str(path), Handler)
        self.store = store
        self.tls_context = tls_context
        self.lock = threading.RLock()
        self.grants = {}
        self.name = ''

    def tokens(self):
        with self.lock:
            return [record['token'] for record in self.store.records.values()]

    def connections(self):
        with self.lock:
            return {identifier: {**record, 'has_token': identifier in self.store.records}
                    for identifier, record in self.grants.items()}

    def control(self, value):
        if not isinstance(value, dict):
            raise ValueError('Private repository control requires a JSON object.')
        operation = value.get('operation')
        with self.lock:
            if operation == 'configure':
                if (set(value) != {'operation', 'name', 'repositories'} or not isinstance(value['repositories'], dict) or
                        not isinstance(value['name'], str) or not value['name']):
                    raise ValueError('Supply the sandbox name and a repository grant map.')
                prepared = {}
                for identifier, row in value['repositories'].items():
                    if (not isinstance(row, dict) or set(row) != {'url', 'forge', 'mode', 'branch_prefix', 'issues'} or
                            row['forge'] not in ROUTES or row['mode'] not in ('read', 'contribute') or
                            type(row['issues']) is not bool or identity(row) != identifier):
                        raise ValueError('A repository grant has an unsupported format or mismatched project identity.')
                    parsed = urlsplit(row['url'])
                    if parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None:
                        raise ValueError('Repository grants require an HTTPS project URL without sign-in details.')
                    prepared[identifier] = dict(row)
                self.grants = prepared
                self.name = value['name']
                return {'configured': list(prepared)}
            if operation == 'metadata' and set(value) == {'operation'}:
                return self.store.metadata()
            if operation == 'save-token' and set(value) == {'operation', 'repository', 'token'}:
                identifier = value['repository']
                if identifier not in self.grants:
                    raise ValueError('Add this repository connection in Factory before setting up its token.')
                self.store.save(self.grants[identifier], value['token'])
                return {'saved': identifier}
            if operation == 'forget-token' and set(value) == {'operation', 'repository'}:
                return {'forgotten': self.store.forget(value['repository'])}
            raise ValueError('Choose configure, metadata, save-token or forget-token on the private control interface.')


def serve(path='/socket/api.sock', private='/private/repository-tokens.json', address='\0pi-factory-connector-control'):
    from receive import readiness_fifo
    # Pair with the host receiver before initialization. Closing the FIFO on an
    # initialization error releases the receiver instead of leaving it waiting.
    with open(readiness_fifo(), 'wb', buffering=0) as ready:
        store = Store(private)
        Path(path).unlink(missing_ok=True)
        server = Server(path, store)
        control = socket.socket(socket.AF_UNIX)
        try:
            # Only the workspace's matching runtime UID needs the public API.
            # Private control uses a separate abstract socket in this netns.
            os.chmod(path, 0o600)
            control.bind(address)
            control.listen()
            ready.write(b'1')
        except BaseException:
            server.server_close()
            control.close()
            raise
    with server, control:
        started = False
        while True:
            with control.accept()[0] as sender:
                value = None
                try:
                    with sender.makefile('rb') as stream:
                        value = json.load(stream)
                    result = server.control(value)
                    if not started:
                        threading.Thread(target=server.serve_forever, daemon=True).start()
                        started = True
                    sender.sendall(json.dumps({'ok': True, 'result': result}).encode())
                except (OSError, ValueError, TypeError) as error:
                    pending = [value['token']] if isinstance(value, dict) and isinstance(value.get('token'), str) else []
                    safe = redact(error, [*server.tokens(), *pending])
                    log(uuid4().hex, 'private-control', safe)
                    try:
                        sender.sendall(json.dumps({'ok': False, 'error': safe}).encode())
                    except OSError:
                        pass  # A cancelled host action must not stop the companion.


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    serve()

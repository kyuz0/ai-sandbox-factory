"""Workspace Git transport and REST client; this process never receives a token."""
import argparse
from http.client import HTTPConnection, HTTPException, InvalidURL
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
from urllib.parse import quote, unquote, urlsplit, urlunsplit

# Executed with isolated Python. Import only the image-owned sibling module.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from factory_http import BodyError, RequestBody, response_chunks, watch_disconnect


CONFIGURATIONS = (Path('/opt/pi-security/config/repository-connections.json'),
                  Path('/run/primary-runtime/repository-connections.json'))


class Connection(HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost')
        self.path = path
        self.live_sock = None

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.live_sock = self.sock
        self.sock.connect(self.path)

    def cancel(self):
        # HTTPResponse retains the stream after Connection: close clears sock.
        if self.live_sock is not None:
            try:
                self.live_sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def configuration(path=None):
    for candidate in (Path(path),) if path is not None else CONFIGURATIONS:
        try:
            with candidate.open() as stream:
                value = json.load(stream)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            help = (' With Pi’s inner command sandbox, use bash_escalate for this command; '
                    'ask the user to enable approvals if they are off.' if 'pi-security' in str(candidate) else '')
            raise ValueError(f'Cannot read the repository connections at {candidate}: {error}.{help}') from None
        if (not isinstance(value, dict) or value.get('version') != 1 or
                not isinstance(value.get('repositories'), dict) or not isinstance(value.get('socket'), str)):
            raise ValueError(f'Repository connections at {candidate} have an unsupported format. '
                             'Ask the user to update this sandbox through Factory.')
        return value
    return {'version': 1, 'repositories': {}, 'socket': ''}


def url_key(value):
    value = value.removeprefix('factory::')
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError('Use the configured HTTPS project URL. Run sandbox-repo list to see the connections.') from None
    if parsed.username is not None:
        raise ValueError('Keep sign-in details out of repository URLs. Set up the token on your computer through Factory.')
    if parsed.scheme != 'https' or not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError('Use the configured HTTPS project URL, without a query or fragment. Run sandbox-repo list to see it.')
    host = parsed.hostname.lower().encode('idna').decode('ascii')
    if ':' in host:
        host = '[' + host + ']'
    authority = host + (':' + str(port) if port and port != 443 else '')
    path = parsed.path.rstrip('/').removesuffix('.git')
    return urlunsplit(('https', authority, quote(unquote(path), safe='/-._~'), '', ''))


def repository(config, url=None):
    records = config['repositories']
    if not records:
        raise ValueError('No repository connection is configured. Ask the user to add one in Factory’s SSH & Git settings.')
    if url is None:
        if len(records) == 1:
            return next(iter(records.items()))
        raise ValueError('Choose a repository with --repo URL. Run sandbox-repo list to see the configured connections.')
    key = url_key(url)
    for identifier, record in records.items():
        saved = url_key(record['url'])
        if key == saved or record['forge'] == 'github' and key.casefold() == saved.casefold():
            return identifier, record
    raise ValueError('That project is not one of this sandbox’s repository connections. '
                     'Run sandbox-repo list, or ask the user to add the project in Factory.')


def socket_error(error, config):
    detail = f'Cannot open the repository connection: {type(error).__name__}: {error}. '
    if 'pi-security' in config['socket'] and isinstance(error, PermissionError):
        return detail + ('With Pi’s inner command sandbox, use bash_escalate. '
                         'If approvals are off, ask the user to enable them before using this connection.')
    return detail + 'Ask the user to check the repository companion in Factory, then retry.'


class Relay(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def handle_request(self):
        self.close_connection = True
        remote = Connection(self.server.config['socket'])
        started = False
        with self.server.active_lock:
            self.server.active.add(remote)
        try:
            remote.connect()
            body = RequestBody(self.headers, self.rfile)
            headers = {key: self.headers[key] for key in
                       ('Content-Type', 'Content-Encoding', 'Accept', 'Accept-Encoding', 'Git-Protocol')
                       if self.headers.get(key)}
            target = '/git/' + self.server.repository_id + self.path
            with watch_disconnect(self.connection, remote):
                remote.request(self.command, target, None if body.empty else body, headers,
                               encode_chunked=not body.empty)
                with remote.getresponse() as response:
                    self.send_response(response.status)
                    for key in ('Content-Type', 'Content-Encoding', 'X-Factory-Request-ID'):
                        if value := response.getheader(key):
                            self.send_header(key, value)
                    has_body = response.status >= 200 and response.status not in (204, 304)
                    if has_body:
                        self.send_header('Transfer-Encoding', 'chunked')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    started = True
                    if has_body:
                        for chunk in response_chunks(response):
                            self.wfile.write(f'{len(chunk):x}\r\n'.encode() + chunk + b'\r\n')
                        self.wfile.write(b'0\r\n\r\n')
        except (OSError, HTTPException, BodyError) as error:
            detail = str(error) if isinstance(error, BodyError) else socket_error(error, self.server.config)
            if not started:
                data = detail.encode()
                try:
                    self.send_response(400 if isinstance(error, BodyError) else 502)
                    self.send_header('Content-Type', 'text/plain; charset=utf-8')
                    self.send_header('Content-Length', str(len(data)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass
            print(detail, file=sys.stderr, flush=True)
        finally:
            with self.server.active_lock:
                self.server.active.discard(remote)
            remote.close()

    do_GET = handle_request
    do_POST = handle_request


def git(remote_name, url, config):
    identifier, record = repository(config, url)
    try:
        server = ThreadingHTTPServer(('127.0.0.1', 0), Relay)
    except OSError as error:
        raise ValueError(socket_error(error, config)) from None
    server.daemon_threads = True
    server.active_lock = threading.Lock()
    server.active = set()
    server.config = config
    server.repository_id = identifier
    serving = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
    serving.start()
    address = f'http://127.0.0.1:{server.server_port}'
    environment = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': '/bin/false', 'SSH_ASKPASS': '/bin/false'}
    child = None
    pending_signal = None
    previous = {}

    def interrupted(number, frame):
        nonlocal pending_signal
        pending_signal = number
        if child is not None and child.poll() is None:
            child.send_signal(number)

    try:
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous[number] = signal.signal(number, interrupted)
        child = subprocess.Popen(['git', '-c', 'http.proxy=', '-c', f'http.{address}/.proxy=',
                                  '-c', 'credential.helper=', '-c', 'http.followRedirects=false',
                                  'remote-http', remote_name, address], env=environment)
        if pending_signal is not None and child.poll() is None:
            child.send_signal(pending_signal)
        result = child.wait()
        return 128 - result if result < 0 else result
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            child.wait()
        with server.active_lock:
            for connection in server.active:
                connection.cancel()
        server.shutdown()
        server.server_close()
        serving.join()
        for number, handler in previous.items():
            signal.signal(number, handler)


def api(arguments, config):
    parser = argparse.ArgumentParser(prog='sandbox-repo', description='Use a configured repository without handling its token.')
    parser.add_argument('--repo', metavar='URL', help='Configured project URL; optional with one repository')
    parser.add_argument('method', help='GET, POST, PATCH, PUT, list or help')
    parser.add_argument('path', nargs='?', default='', help='Provider-relative API path, for example pulls or merge_requests')
    parser.add_argument('--data-file', metavar='FILE', help='JSON body file, or - for stdin')
    args = parser.parse_args(arguments)
    if args.method == 'list':
        print(json.dumps(list(config['repositories'].values()), ensure_ascii=False, indent=2))
        return 0
    identifier, record = repository(config, args.repo)
    method = args.method.upper()
    if args.method == 'help':
        method, target = 'GET', '/_factory/help/' + identifier
    else:
        target = '/api/' + identifier + '/' + args.path.removeprefix('/')
    body = None
    if args.data_file:
        try:
            body = sys.stdin.buffer.read() if args.data_file == '-' else Path(args.data_file).expanduser().read_bytes()
            json.loads(body)
        except (OSError, ValueError) as error:
            raise ValueError(f'Cannot read API JSON from {args.data_file!r}: {error}. Correct the file and retry.') from None
    connection = Connection(config['socket'])
    try:
        connection.request(method, target, body, {'Content-Type': 'application/json'} if body is not None else {})
        with connection.getresponse() as response:
            output = sys.stdout.buffer if 200 <= response.status < 300 else sys.stderr.buffer
            if response.status >= 300:
                output.write(f'Repository {record["url"]}: {method} {args.path!r} returned HTTP {response.status}.\n'.encode())
            for chunk in response_chunks(response):
                output.write(chunk)
                output.flush()
            return 0 if 200 <= response.status < 300 else 1
    except BrokenPipeError:
        raise
    except InvalidURL as error:
        raise ValueError(f'Cannot send repository API method {method!r} and path {args.path!r}: {error}. '
                         'Use a method and provider-relative path from sandbox-repo help.') from None
    except (OSError, HTTPException) as error:
        raise ValueError(socket_error(error, config)) from None
    finally:
        connection.close()


def main(arguments=None, config_path=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    try:
        config = configuration(config_path)
        if arguments and arguments[0] == 'git':
            if len(arguments) != 3:
                raise ValueError('Git invokes this helper with a remote and its factory:: HTTPS project URL.')
            return git(arguments[1], arguments[2], config)
        return api(arguments[1:] if arguments and arguments[0] == 'api' else arguments, config)
    except BrokenPipeError:
        # Piping a log to head is cancellation, not a traceback at interpreter exit.
        with open(os.devnull, 'wb') as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        return 0
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

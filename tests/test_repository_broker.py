import base64
import errno
from contextlib import redirect_stdout
import gzip
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import tempfile
import socket
import threading
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from repository_fixture import Companion, Provider, UnixHTTP, broker, certificate, store


class RepositoryBroker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cert_directory = tempfile.TemporaryDirectory()
        cls.cert, cls.key = certificate(Path(cls.cert_directory.name))

    @classmethod
    def tearDownClass(cls):
        cls.cert_directory.cleanup()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.provider = Provider(self.cert, self.key)
        self.addCleanup(self.provider.close)
        self.repo = {'url': self.provider.url + '/team/project', 'forge': 'gitlab', 'mode': 'contribute',
                     'branch_prefix': 'ai-', 'issues': False}
        self.companion = Companion(Path(directory.name), self.cert, [self.repo])
        self.addCleanup(self.companion.close)
        self.id = store.identity(self.repo)
        self.prefix = '/api/v4/projects/team%2Fproject'
        self.logs = io.StringIO()
        self.capture = redirect_stdout(self.logs)
        self.capture.__enter__()
        self.addCleanup(self.capture.__exit__, None, None, None)

    def request(self, method, path, body=None, **kwargs):
        return self.companion.request(method, '/api/' + self.id + '/' + path, body, **kwargs)

    def test_missing_token_is_per_connection_and_identifies_the_setup_command(self):
        status, headers, body = self.request('GET', '')
        self.assertEqual(status, 503)
        self.assertIn(('repository-login fixture ' + self.repo['url']).encode(), body)
        self.assertIn(headers['X-Factory-Request-ID'].encode(), body)
        self.assertEqual(self.provider.events, [])

    def test_unsupported_operations_do_not_ask_for_an_unnecessary_token(self):
        status, _, body = self.request('PUT', 'merge_requests/12/merge', {})
        self.assertEqual(status, 403)
        self.assertIn(b'does not provide', body)
        self.assertNotIn(b'No token', body)

    def test_only_host_control_can_set_up_or_forget_tokens(self):
        self.companion.token(self.repo)
        for path in ('/_factory/save-token', '/_factory/forget-token', '/control'):
            status, _, _ = self.companion.request('POST', path, {'token': 'replacement'})
            self.assertEqual(status, 404)
        self.assertEqual(self.companion.store.records[self.id]['token'], 'synthetic-private-token')

    def test_early_rejection_is_read_after_the_request_body_write_breaks(self):
        self.companion.token(self.repo)
        send = UnixHTTP.send
        body = json.dumps({'token': 'replacement'}).encode()
        writes = []

        def send_with_rejected_body(client, data):
            if data == body:
                writes.append(data)
                raise BrokenPipeError(errno.EPIPE, 'synthetic closed request body')
            return send(client, data)

        with patch.object(UnixHTTP, 'send', send_with_rejected_body):
            status, headers, response = self.companion.request('POST', '/_factory/save-token', {'token': 'replacement'})
        self.assertEqual(status, 404)
        self.assertIn(b'does not provide that route', response)
        self.assertIn(headers['X-Factory-Request-ID'].encode(), response)
        self.assertEqual(writes, [body])
        self.assertEqual(self.companion.store.records[self.id]['token'], 'synthetic-private-token')
        self.assertEqual(self.provider.events, [])

    def test_connection_metadata_contains_only_active_public_choices(self):
        self.companion.token(self.repo)
        status, _, data = self.companion.request('GET', '/_factory/connections')
        self.assertEqual(status, 200)
        value = json.loads(data)
        self.assertTrue(value[self.id]['has_token'])
        self.assertNotIn(b'synthetic-private-token', data)

    def test_removed_grants_retain_private_signin_until_explicit_forget(self):
        self.companion.token(self.repo)
        self.companion.server.control({'operation': 'configure', 'name': 'fixture', 'repositories': {}})
        self.assertEqual(self.request('GET', '')[0], 404)
        self.assertEqual(json.loads(self.companion.request('GET', '/_factory/connections')[2]), {})
        self.assertIn(self.id, self.companion.server.control({'operation': 'metadata'}))
        self.companion.server.control({'operation': 'configure', 'name': 'fixture',
                                      'repositories': self.companion.repositories})
        self.assertEqual(self.request('GET', '')[0], 200)
        self.companion.server.control({'operation': 'configure', 'name': 'fixture', 'repositories': {}})
        self.companion.server.control({'operation': 'forget-token', 'repository': self.id})
        self.assertEqual(self.companion.server.control({'operation': 'metadata'}), {})

    def test_help_comes_from_active_operations_without_needing_a_token(self):
        status, _, data = self.companion.request('GET', '/_factory/help/' + self.id)
        self.assertEqual(status, 200)
        self.assertIn(b'POST /merge_requests', data)
        self.assertNotIn(b'POST /issues', data)
        self.assertEqual(self.provider.events, [])

    def test_api_rejects_get_bodies_and_non_object_json(self):
        path = '/api/' + self.id + '/merge_requests/1'
        for method, raw in [('GET', b'{}'), ('PUT', b'[]'), ('PUT', b'null')]:
            with self.subTest(method=method, raw=raw):
                status, headers, response = self.companion.request_raw(method, path, raw)
                self.assertEqual(status, 400)
                self.assertIn(headers['X-Factory-Request-ID'].encode(), response)
                self.assertIn(b'GET requests do not accept a body' if method == 'GET' else b'JSON object', response)
        self.assertEqual(self.provider.events, [])

    def test_get_body_rejection_arriving_before_body_write_is_read_once(self):
        send = UnixHTTP.send
        writes = []

        def reject_body(client, data):
            if data == b'{}':
                writes.append(data)
                raise BrokenPipeError(errno.EPIPE, 'closed after GET headers')
            return send(client, data)

        with patch.object(UnixHTTP, 'send', reject_body):
            status, headers, response = self.request('GET', 'merge_requests/1', {})
        self.assertEqual(status, 400)
        self.assertIn(b'GET requests do not accept a body', response)
        self.assertIn(headers['X-Factory-Request-ID'].encode(), response)
        self.assertEqual(writes, [b'{}'])
        self.assertEqual(self.provider.events, [])

    def test_unix_half_closed_request_still_receives_its_reply(self):
        self.companion.token(self.repo)
        peer = socket.socket(socket.AF_UNIX)
        try:
            peer.connect(str(self.companion.socket))
            peer.sendall(('GET /api/' + self.id + '/ HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n').encode())
            peer.shutdown(socket.SHUT_WR)
            response = bytearray()
            while chunk := peer.recv(65536):
                response.extend(chunk)
            self.assertIn(b'200 OK', response)
            self.assertIn(b'fixture', response)
            self.assertTrue(response.endswith(b'0\r\n\r\n'))
        finally:
            peer.close()

    def test_cancellation_interrupts_a_stalled_tls_handshake(self):
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        accepted, finished = threading.Event(), threading.Event()
        tracked = []
        init = broker.Connection.__init__
        def capture(connection, *args, **kwargs):
            init(connection, *args, **kwargs)
            tracked.append(connection.tracker)
        def stalled_tls():
            with listener.accept()[0] as stream:
                accepted.set()
                while stream.recv(65536):
                    pass
            finished.set()
        thread = threading.Thread(target=stalled_tls, daemon=True)
        thread.start()
        row = {**self.repo, 'url': f'https://127.0.0.1:{listener.getsockname()[1]}/team/project'}
        identifier = store.identity(row)
        self.companion.server.control({'operation':'configure', 'name':'fixture', 'repositories':{identifier:row}})
        self.companion.token(row)
        peer = socket.socket(socket.AF_UNIX)
        try:
            with patch.object(broker.Connection, '__init__', capture):
                peer.connect(str(self.companion.socket))
                peer.sendall(('GET /api/' + identifier + '/ HTTP/1.1\r\nHost: localhost\r\n\r\n').encode())
                self.assertTrue(accepted.wait(10), 'The synthetic TLS listener was never reached')
                peer.close()
                self.assertTrue(finished.wait(10), 'The TLS handshake continued after its Unix caller left')
                self.assertTrue(tracked and tracked[0].cancelled)
        finally:
            peer.close()
            listener.close()
            thread.join(10)

    def test_fixed_project_api_injects_only_the_managed_authentication(self):
        self.companion.token(self.repo)
        status, _, _ = self.request('GET', 'merge_requests?source_branch=ai-fix',
                                    headers={'Authorization': 'Bearer caller', 'PRIVATE-TOKEN': 'caller',
                                             'Cookie': 'caller-cookie', 'Proxy-Authorization': 'caller-proxy'})
        self.assertEqual(status, 200)
        request, = self.provider.events
        self.assertEqual(request['path'], self.prefix + '/merge_requests?source_branch=ai-fix')
        self.assertEqual(request['headers']['PRIVATE-TOKEN'], 'synthetic-private-token')
        for name in ('Authorization', 'Cookie', 'Proxy-Authorization'):
            self.assertNotIn(name, request['headers'])

    def test_ipv4_fallback_when_ipv6_socket_creation_is_unsupported(self):
        self.companion.token(self.repo)
        create = socket.socket
        resolve = socket.getaddrinfo
        rejected = []
        def addresses(host, port, *args):
            return [(socket.AF_INET6,socket.SOCK_STREAM,6,'',('::1',port,0,0)), *resolve(host,port,*args)]
        def sockets(family=socket.AF_INET, *args, **kwargs):
            if family == socket.AF_INET6:
                rejected.append(family)
                raise OSError(errno.EAFNOSUPPORT, 'Synthetic IPv4-only network')
            return create(family,*args,**kwargs)
        local_sockets = SimpleNamespace(**{**vars(socket), 'socket':sockets, 'getaddrinfo':addresses})
        with patch.object(broker,'socket',local_sockets):
            status, _, body = self.request('GET','')
            self.assertEqual(status,200,body.decode())
        self.assertEqual(rejected,[socket.AF_INET6])

    def test_cancellation_interrupts_a_stalled_response_body_after_close_headers(self):
        self.companion.token(self.repo)
        entered, release, cancelled = threading.Event(), threading.Event(), threading.Event()
        reading, finished = threading.Event(), threading.Event()
        def streaming(handler, request):
            handler.send_response(200)
            handler.send_header('Content-Length','4096')
            handler.send_header('Connection','close')
            handler.end_headers()
            handler.wfile.flush()
            entered.set()
            release.wait()
            return None
        self.provider.responses[('GET',self.prefix)] = streaming
        original = broker.Tracker.cancel
        original_close, original_response = broker.Tracker.close, broker.Connection.getresponse
        def cancellation(tracker):
            result = original(tracker)
            cancelled.set()
            return result
        def response(connection):
            value = original_response(connection)
            self.assertIsNone(connection.sock)
            # Closing on headers alone can break the downstream header write
            # before the broker has a stalled upstream read to cancel.
            read = value.read1

            def read_body(size):
                reading.set()
                return read(size)

            value.read1 = read_body
            return value
        def closed(tracker):
            original_close(tracker)
            finished.set()
        peer = socket.socket(socket.AF_UNIX)
        try:
            with patch.object(broker.Tracker,'cancel',cancellation), patch.object(broker.Tracker,'close',closed), \
                    patch.object(broker.Connection,'getresponse',response):
                peer.connect(str(self.companion.socket))
                peer.sendall(('GET /api/'+self.id+'/ HTTP/1.1\r\nHost: localhost\r\n\r\n').encode())
                self.assertTrue(entered.wait(10),'The Git host did not start its response')
                self.assertTrue(reading.wait(10),'The broker did not begin its detached response body')
                peer.close()
                self.assertTrue(cancelled.wait(10),'A response body continued after its caller left')
                self.assertTrue(finished.wait(10),'Cancellation did not finish the active broker request')
        finally:
            release.set()
            peer.close()

    def test_git_uses_basic_auth_without_exposing_it_to_the_client(self):
        self.companion.token(self.repo)
        status, headers, body = self.companion.request('GET', '/git/' + self.id + '/info/refs?service=git-upload-pack')
        self.assertEqual(status, 200)
        request, = self.provider.events
        self.assertEqual(request['path'], '/team/project.git/info/refs?service=git-upload-pack')
        self.assertEqual(request['headers']['Authorization'], 'Basic ' +
                         base64.b64encode(b'oauth2:synthetic-private-token').decode())
        self.assertNotIn('synthetic-private-token', str(headers) + str(body))

    def test_read_mode_denies_receive_pack_advertisement_and_post(self):
        self.companion.server.control({'operation': 'configure', 'name': 'fixture',
                                      'repositories': {self.id: {**self.repo, 'mode': 'read'}}})
        for method, suffix in (('GET', 'info/refs?service=git-receive-pack'), ('POST', 'git-receive-pack')):
            status, _, body = self.companion.request(method, '/git/' + self.id + '/' + suffix)
            self.assertEqual(status, 403)
            self.assertIn(b'Read only', body)
        self.assertEqual(self.provider.events, [])

    def test_upstream_authentication_failure_is_diagnostic_and_never_a_local_challenge(self):
        self.companion.token(self.repo)
        self.provider.responses[('GET', self.prefix)] = (401, {'WWW-Authenticate': 'Basic'}, {'message': 'token expired'})
        status, headers, body = self.request('GET', '')
        self.assertEqual(status, 502)
        self.assertNotIn('WWW-Authenticate', headers)
        self.assertIn(b'HTTP 401', body)
        self.assertIn(b'token expired', body)
        self.assertIn(self.repo['url'].encode(), body)

    def test_error_body_and_logs_redact_raw_and_encoded_managed_credentials(self):
        token = 'synthetic-private-token'
        self.companion.token(self.repo, token)
        echo = token + ' ' + base64.b64encode(('oauth2:' + token).encode()).decode()
        self.provider.responses[('GET', self.prefix)] = (403, {}, {'message': 'scope denied ' + echo})
        status, headers, body = self.request('GET', '')
        self.assertEqual(status, 403)
        self.assertIn(b'scope denied', body)
        self.assertIn(b'[redacted]', body)
        self.assertNotIn(token.encode(), body)
        self.assertNotIn(base64.b64encode(('oauth2:' + token).encode()), body)
        self.assertNotIn(token, self.logs.getvalue())
        self.assertIn(headers['X-Factory-Request-ID'], self.logs.getvalue())

    def test_compressed_error_body_is_decoded_before_redaction(self):
        self.companion.token(self.repo)
        self.provider.responses[('GET', self.prefix)] = (422, {'Content-Encoding': 'gzip'},
                                                       gzip.compress(b'scope denied synthetic-private-token'))
        status, headers, body = self.request('GET', '')
        self.assertEqual(status, 422)
        self.assertNotIn('Content-Encoding', headers)
        self.assertIn(b'scope denied [redacted]', body)

    def test_git_requests_only_supported_response_encoding_and_keeps_upstream_errors(self):
        self.companion.token(self.repo)
        suffix = '/team/project.git/info/refs?service=git-upload-pack'
        def denied(handler, event):
            self.assertEqual(event['headers']['Accept-Encoding'], 'identity')
            return 403, {'Content-Encoding':'gzip'}, gzip.compress(b'Git access denied synthetic-private-token')
        self.provider.responses[('GET', suffix)] = denied
        status, headers, body = self.companion.request('GET', '/git/' + self.id + '/info/refs?service=git-upload-pack',
            headers={'Accept-Encoding':'gzip, deflate, br, zstd'})
        self.assertEqual(status, 403)
        self.assertIn(b'Git access denied [redacted]', body)
        self.assertNotIn(b'synthetic-private-token', body)
        self.assertIn(headers['X-Factory-Request-ID'], self.logs.getvalue())

    def test_invalid_upstream_log_redirect_is_a_gateway_error(self):
        self.companion.token(self.repo)
        for location in ('http://example.test/log', 'https://user:password@example.test/log'):
            with self.subTest(location=location):
                self.provider.responses[('GET', self.prefix + '/jobs/12/trace')] = (302, {'Location':location}, b'')
                status, headers, body = self.request('GET', 'jobs/12/trace')
                self.assertEqual(status, 502)
                self.assertIn(b'Git host returned a log download URL', body)
                self.assertIn(headers['X-Factory-Request-ID'].encode(), body)

    def test_git_and_non_log_api_redirects_are_not_followed(self):
        self.companion.token(self.repo)
        self.provider.responses[('GET', self.prefix)] = (302, {'Location': self.provider.url + '/another'}, b'project moved')
        status, headers, body = self.request('GET', '')
        self.assertEqual(status, 302)
        self.assertNotIn('Location', headers)
        self.assertIn(b'does not follow', body)
        self.assertIn(b'project moved', body)
        self.assertEqual(len(self.provider.events), 1)

    def test_github_pr_comment_cannot_be_used_to_write_an_issue(self):
        row = {**self.repo, 'forge': 'github'}
        identifier = store.identity(row)
        self.companion.server.control({'operation': 'configure', 'name': 'fixture', 'repositories': {identifier: row}})
        self.companion.token(row)
        prefix = '/api/v3/repos/team/project'
        self.provider.responses[('GET', prefix + '/pulls/12')] = (404, {}, {'message': 'not a pull request'})
        status, _, body = self.companion.request('POST', '/api/' + identifier + '/issues/12/comments', {'body': 'A note'})
        self.assertEqual(status, 403)
        self.assertIn(b'Create and update issues is off', body)
        self.assertEqual([row['method'] for row in self.provider.events], ['GET'])

    def test_github_pr_comment_is_available_without_the_issue_write_grant(self):
        row = {**self.repo, 'forge': 'github'}
        identifier = store.identity(row)
        self.companion.server.control({'operation': 'configure', 'name': 'fixture', 'repositories': {identifier: row}})
        self.companion.token(row)
        status, _, _ = self.companion.request('POST', '/api/' + identifier + '/issues/12/comments', {'body': 'A note'})
        self.assertEqual(status, 200)
        self.assertEqual([event['method'] for event in self.provider.events], ['GET', 'POST'])

    def test_log_download_follows_private_https_storage_and_strips_authentication(self):
        self.companion.token(self.repo)
        storage = Provider(self.cert, self.key)
        self.addCleanup(storage.close)
        self.provider.responses[('GET', self.prefix + '/jobs/12/trace')] = (
            302, {'Location': storage.url + '/first', 'Set-Cookie': 'should-not-travel=1'}, b'')
        storage.responses[('GET', '/first')] = (302, {'Location': storage.url + '/final'}, b'')
        storage.responses[('GET', '/final')] = (200, {'Content-Type': 'text/plain'}, b'fixture job log')
        status, _, body = self.request('GET', 'jobs/12/trace')
        self.assertEqual(status, 200)
        self.assertEqual(body, b'fixture job log')
        self.assertEqual(len(storage.events), 2)
        for event in storage.events:
            for name in ('Authorization', 'PRIVATE-TOKEN', 'Cookie', 'Proxy-Authorization'):
                self.assertNotIn(name, event['headers'])

    def test_log_download_does_not_downgrade_to_http(self):
        self.companion.token(self.repo)
        self.provider.responses[('GET', self.prefix + '/jobs/12/trace')] = (
            302, {'Location': 'http://127.0.0.1:1/untrusted'}, b'')
        status, _, body = self.request('GET', 'jobs/12/trace')
        self.assertEqual(status, 502)
        self.assertIn(b'not HTTPS', body)

    def test_partial_upstream_response_fails_without_appending_a_new_response(self):
        self.companion.token(self.repo)
        def broken(handler, event):
            handler.send_response(200)
            handler.send_header('Content-Length', '100')
            handler.end_headers()
            handler.wfile.write(b'partial')
            handler.wfile.flush()
            handler.close_connection = True
        self.provider.responses[('GET', self.prefix)] = broken
        with self.assertRaises(IncompleteRead):
            self.request('GET', '')
        self.assertRegex(self.logs.getvalue(), 'IncompleteRead|SSLEOFError')
        self.assertIn('upstream-response', self.logs.getvalue())

    def test_failed_control_update_preserves_previous_grants(self):
        before = dict(self.companion.server.grants)
        with self.assertRaisesRegex(ValueError, 'unsupported format'):
            self.companion.server.control({'operation': 'configure', 'name': 'fixture',
                                          'repositories': {self.id: {**self.repo, 'mode': 'invalid'}}})
        self.assertEqual(self.companion.server.grants, before)

    def test_default_github_api_uses_the_public_api_host(self):
        self.assertEqual(broker.upstream({'url': 'https://github.com/example/project', 'forge': 'github'}, api=True),
                         ('api.github.com', None, '/repos/example/project'))


if __name__ == '__main__':
    unittest.main()

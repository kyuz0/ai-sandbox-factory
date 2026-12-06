"""HTTP fixtures retain early responses without retrying request bodies."""
import errno
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest
from unittest.mock import patch

from browser_editor_lifecycle import request


class EditorHTTPFixture(unittest.TestCase):
    def setUp(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.server.received.append(self.path)
                if self.path == '/disconnect':
                    self.close_connection = True
                    return
                denied = self.path == '/deny'
                body = b'fixture denial' if denied else self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(403 if denied else 200)
                self.send_header('X-Fixture-Request-ID', 'fixture-request')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.received = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def rejected_body(self, client, data):
        if data == b'rejected fixture body':
            self.writes.append(data)
            raise BrokenPipeError(errno.EPIPE, 'fixture request body closed')
        return self.send(client, data)

    def test_early_denial_is_read_once_and_permitted_requests_still_work(self):
        self.send, self.writes = http.client.HTTPConnection.send, []
        with patch.object(http.client.HTTPConnection, 'send', new=lambda client, data: self.rejected_body(client, data)):
            status, headers, body = request(self.url, '/deny', method='POST', body=b'rejected fixture body')
            self.assertEqual((status, body), (403, b'fixture denial'))
            self.assertEqual(headers['X-Fixture-Request-ID'], 'fixture-request')
            self.assertEqual(request(self.url, '/allowed', method='POST', body=b'permitted')[::2],
                             (200, b'permitted'))
        self.assertEqual(self.writes, [b'rejected fixture body'])
        self.assertEqual(self.server.received, ['/deny', '/allowed'])

    def test_a_missing_response_remains_a_transport_failure_without_retry(self):
        self.send, self.writes = http.client.HTTPConnection.send, []
        with patch.object(http.client.HTTPConnection, 'send', new=lambda client, data: self.rejected_body(client, data)), \
                self.assertRaises(http.client.RemoteDisconnected):
            request(self.url, '/disconnect', method='POST', body=b'rejected fixture body')
        self.assertEqual(self.writes, [b'rejected fixture body'])
        self.assertEqual(self.server.received, ['/disconnect'])

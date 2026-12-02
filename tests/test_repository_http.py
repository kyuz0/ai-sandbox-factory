import base64
from email.message import Message
from http.client import HTTPConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import socket
import threading
import unittest


path = Path(__file__).parents[1] / 'ai_sandbox_factory/containers/dev/cli-tools/factory_http.py'
spec = importlib.util.spec_from_file_location('factory_http_fixture', path)
http = importlib.util.module_from_spec(spec)
spec.loader.exec_module(http)


def headers(**values):
    result = Message()
    for name, value in values.items():
        result[name.replace('_', '-')] = value
    return result


class HTTPStreams(unittest.TestCase):
    def test_content_length_streaming_and_identical_duplicate_lengths(self):
        value = b'pack-data' * 50000
        fields = headers(Content_Length=str(len(value)))
        fields['Content-Length'] = '0' + str(len(value))
        body = http.RequestBody(fields, io.BytesIO(value))
        chunks = list(body)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(b''.join(chunks), value)
        self.assertLessEqual(max(map(len, chunks)), http.BUFFER)

    def test_chunked_requests_preserve_compressed_payload(self):
        value = b'\x1f\x8b\x00opaque-git-pack'
        framed = f'{len(value):x};extension=yes\r\n'.encode() + value + b'\r\n0\r\nX-Trailer: ignored\r\n\r\n'
        body = http.RequestBody(headers(Transfer_Encoding='chunked', Content_Encoding='gzip'), io.BytesIO(framed))
        self.assertEqual(b''.join(body), value)

    def test_missing_request_bytes_do_not_complete_successfully(self):
        body = http.RequestBody(headers(Content_Length='12'), io.BytesIO(b'short'))
        with self.assertRaisesRegex(http.BodyError, 'bytes still missing'):
            b''.join(body)

    def test_bad_http_framing_is_rejected_before_it_is_forwarded(self):
        for fields in (headers(Content_Length='1', Transfer_Encoding='chunked'), headers(Content_Length='-1'),
                       headers(Content_Length='2,3'), headers(Transfer_Encoding='unknown')):
            with self.subTest(fields=fields), self.assertRaises(http.BodyError):
                http.RequestBody(fields, io.BytesIO(b'data'))

    def test_chunk_header_body_and_trailer_failures_are_visible(self):
        for value in (b'xyz\r\n', b'2\r\nx', b'1\r\nxXX', b'0\r\n', b'1\n'):
            with self.subTest(value=value), self.assertRaises(http.BodyError):
                b''.join(http.RequestBody(headers(Transfer_Encoding='chunked'), io.BytesIO(value)))

    def test_empty_requests_have_no_implicit_body(self):
        body = http.RequestBody(headers(), io.BytesIO())
        self.assertTrue(body.empty)
        self.assertEqual(list(body), [])

    def test_managed_token_encodings_are_redacted_across_every_chunk_boundary(self):
        token = 'synthetic-token+quote"value'
        patterns = http.token_patterns([token])
        from urllib.parse import quote
        for required in (token.encode(), quote(token,safe='').encode(), json.dumps(token)[1:-1].encode(),
                         base64.b64encode(('oauth2:'+token).encode()), base64.b64encode(('x-access-token:'+token).encode())):
            self.assertIn(required,patterns)
        for pattern in patterns:
            for position in range(len(pattern) + 1):
                with self.subTest(pattern=pattern, position=position):
                    result = b''.join(http.redact_chunks((b'prefix ' + pattern[:position],
                                                         pattern[position:] + b' suffix'), [token]))
                    self.assertEqual(result, b'prefix [redacted] suffix')
        self.assertIn(base64.b64encode(('oauth2:' + token).encode()), patterns)

    def test_redaction_preserves_text_and_multibyte_characters(self):
        value = 'Plain UTF-8 text: àéπ.\n'.encode()
        result = b''.join(http.redact_chunks((bytes([byte]) for byte in value), ['synthetic-token']))
        self.assertEqual(result, value)
        self.assertEqual(http.redact('A synthetic-token value', ['synthetic-token']), 'A [redacted] value')

    def test_truncated_upstream_response_is_not_success(self):
        class Response:
            length = 9
            def read1(self, count):
                return b''
        with self.assertRaises(IncompleteRead):
            list(http.response_chunks(Response()))

    def test_duplicate_transfer_encodings_are_checked_together(self):
        values = headers()
        values['Transfer-Encoding'] = 'chunked'
        values['Transfer-Encoding'] = 'gzip'
        with self.assertRaises(http.BodyError):
            http.RequestBody(values, io.BytesIO())

    def test_half_close_does_not_cancel_a_unix_http_reply(self):
        client, peer = socket.socketpair()
        cancelled = threading.Event()
        try:
            with http.watch_disconnect(client, cancelled.set):
                peer.shutdown(socket.SHUT_WR)
                self.assertFalse(cancelled.wait(.05))
                client.sendall(b'response')
                self.assertEqual(peer.recv(8), b'response')
                peer.close()
                self.assertTrue(cancelled.wait(5))
        finally:
            client.close()
            peer.close()

    def test_disconnect_interrupts_an_upstream_body_even_with_connection_close(self):
        headers_sent = threading.Event()
        received = threading.Event()
        release = threading.Event()

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', '12')
                self.send_header('Connection', 'close')
                self.end_headers()
                headers_sent.set()
                release.wait()

        server = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        client, peer = socket.socketpair()
        connection = HTTPConnection('127.0.0.1', server.server_port)
        finished = threading.Event()
        errors = []

        def request():
            try:
                connection.request('GET', '/')
                with http.watch_disconnect(client, connection):
                    response = connection.getresponse()
                    self.assertIsNone(connection.sock)
                    received.set()
                    list(http.response_chunks(response))
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()
                finished.set()

        worker = threading.Thread(target=request, daemon=True)
        worker.start()
        try:
            self.assertTrue(headers_sent.wait(5), 'The upstream never sent response headers')
            self.assertTrue(received.wait(5), 'The client never started its detached response body')
            peer.close()
            self.assertTrue(finished.wait(5), 'Caller cancellation did not interrupt the upstream response')
            self.assertTrue(errors, 'The partial response incorrectly completed successfully')
        finally:
            release.set()
            client.close()
            peer.close()
            worker.join(5)
            server.shutdown()
            server.server_close()
            serving.join(5)


if __name__ == '__main__':
    unittest.main()

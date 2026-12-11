"""Streaming HTTP plumbing shared by the repository client and companion."""
import base64
from contextlib import closing, contextmanager
import gzip
from http.client import HTTPException, IncompleteRead
import json
import re
import select
import socket
import threading
import zlib
from urllib.parse import quote, quote_plus


BUFFER = 64 * 1024  # Copy buffer only; requests and responses have no size cap.


class BodyError(ValueError):
    pass


class RequestBody:
    """Decode HTTP/1 request framing without buffering a Git pack in memory."""

    def __init__(self, headers, source):
        self.source = source
        transfer = ','.join(headers.get_all('Transfer-Encoding', [])).lower().strip()
        lengths = [part.strip() for value in headers.get_all('Content-Length', []) for part in value.split(',')]
        if transfer and lengths:
            raise BodyError('The request contains both Transfer-Encoding and Content-Length. Send one HTTP body framing.')
        if transfer and transfer != 'chunked':
            raise BodyError('The repository connection supports chunked HTTP transfer coding. Other transfer codings are not supported.')
        if lengths and (any(not re.fullmatch('[0-9]+', value) for value in lengths) or len(set(map(int, lengths))) != 1):
            raise BodyError('Content-Length must contain one consistent non-negative byte count.')
        self.chunked = bool(transfer)
        self.length = int(lengths[0]) if lengths else 0

    @property
    def empty(self):
        return not self.chunked and not self.length

    def _read(self, count):
        while count:
            part = self.source.read(min(BUFFER, count))
            if not part:
                raise BodyError(f'The HTTP request ended with {count} body bytes still missing.')
            count -= len(part)
            yield part

    def __iter__(self):
        if not self.chunked:
            yield from self._read(self.length)
            return
        while True:
            line = self.source.readline()
            if not line.endswith(b'\r\n'):
                raise BodyError('The chunked HTTP request ended before a complete chunk header.')
            number = line[:-2].split(b';', 1)[0]
            if not re.fullmatch(b'[0-9a-fA-F]+', number):
                raise BodyError('An HTTP chunk length must be hexadecimal.')
            length = int(number, 16)
            if not length:
                # Trailers are consumed, not sent as headers to the trusted service.
                while (line := self.source.readline()) != b'\r\n':
                    if not line or not line.endswith(b'\r\n'):
                        raise BodyError('The chunked HTTP request ended before its trailer terminator.')
                return
            yield from self._read(length)
            if self.source.read(2) != b'\r\n':
                raise BodyError('An HTTP chunk is missing its CRLF terminator.')


def response_chunks(response):
    """Treat a truncated Content-Length response as a failed stream."""
    while data := response.read1(BUFFER):
        yield data
    if getattr(response, 'length', None):
        raise IncompleteRead(b'', response.length)


def decoded_chunks(response):
    """API requests ask for identity; also handle gzip service error bodies."""
    encoding = response.getheader('Content-Encoding', '').strip().lower()
    if encoding in ('', 'identity'):
        yield from response_chunks(response)
        return
    if encoding not in ('gzip', 'x-gzip'):
        raise HTTPException(f'The service returned unnegotiated Content-Encoding {encoding!r}; identity was requested.')
    try:
        with gzip.GzipFile(fileobj=response) as decoded:
            yield from response_chunks(decoded)
        if getattr(response, 'length', None):
            raise IncompleteRead(b'', response.length)
    except (EOFError, gzip.BadGzipFile, zlib.error) as error:
        raise HTTPException(f'The gzip service response was incomplete or malformed: {error}') from error


def token_patterns(tokens):
    result = set()
    for token in tokens:
        if not token:
            continue
        result.update((token.encode(), quote(token, safe='').encode(), quote_plus(token, safe='').encode(),
                       json.dumps(token, ensure_ascii=True)[1:-1].encode()))
        for encoded in (quote(token, safe=''), quote_plus(token, safe='')):
            result.add(re.sub(r'%[0-9A-F]{2}', lambda item: item[0].lower(), encoded).encode())
        for user in ('x-access-token', 'oauth2', ''):
            result.add(base64.b64encode((user + ':' + token).encode()))
    return sorted(result, key=len, reverse=True)


def redact_chunks(chunks, tokens):
    """Remove managed tokens even when a response splits one across chunks."""
    patterns = token_patterns(tokens)
    if not patterns:
        yield from chunks
        return
    overlap = max(map(len, patterns)) - 1
    pending = b''

    def clean(buffer, safe):
        position = 0
        output = []
        while position < safe:
            matches = [(found, pattern) for pattern in patterns
                       if (found := buffer.find(pattern, position)) >= 0]
            if not matches:
                output.append(buffer[position:safe])
                position = safe
                break
            start, pattern = min(matches, key=lambda item: (item[0], -len(item[1])))
            if start >= safe:
                output.append(buffer[position:safe])
                position = safe
                break
            output.extend((buffer[position:start], b'[redacted]'))
            position = start + len(pattern)
        return b''.join(output), buffer[position:]

    for data in chunks:
        pending += data
        output, pending = clean(pending, max(0, len(pending) - overlap))
        if output:
            yield output
    output, pending = clean(pending, len(pending))
    if output:
        yield output


def redact(text, tokens):
    return b''.join(redact_chunks((str(text).encode('utf-8', errors='replace'),), tokens)).decode('utf-8', errors='replace')


def _wait_disconnect(client, stop):
    if hasattr(select, 'kqueue') and client.family == socket.AF_UNIX:
        # Darwin reports POLLHUP for a peer that only stopped sending. Its
        # write filter reports EOF when the peer stops receiving as well.
        with closing(select.kqueue()) as queue:
            queue.control([
                select.kevent(stop.fileno(), filter=select.KQ_FILTER_READ, flags=select.KQ_EV_ADD),
                select.kevent(client.fileno(), filter=select.KQ_FILTER_WRITE,
                              flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR),
            ], 0, 0)
            while True:
                for event in queue.control(None, 2):
                    if event.ident == stop.fileno():
                        return False
                    if event.flags & (select.KQ_EV_EOF | select.KQ_EV_ERROR):
                        return True
    # Linux POLLHUP identifies a fully closed Unix peer without consuming body
    # bytes. poll also handles descriptors above select()'s FD_SETSIZE.
    poll = select.poll()
    poll.register(stop, select.POLLIN)
    poll.register(client, select.POLLHUP | select.POLLERR)
    while True:
        for descriptor, events in poll.poll():
            if descriptor == stop.fileno():
                return False
            if events & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                return True


@contextmanager
def watch_disconnect(client, upstream):
    """Cancel an upstream wait when its caller leaves, without a duration cutoff.

    The watcher does not consume input, so it can run while a body is uploaded.
    """
    stop, wake = socket.socketpair()
    if callable(upstream):
        cancel = upstream
    else:
        connection_socket = upstream.sock
        cancel = lambda: socket.socket.shutdown(connection_socket, socket.SHUT_RDWR)

    def watch():
        try:
            if _wait_disconnect(client, stop):
                try:
                    cancel()
                except (AttributeError, OSError):
                    pass
        except OSError:
            return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        try:
            wake.send(b'x')
            thread.join()
        finally:
            stop.close()
            wake.close()

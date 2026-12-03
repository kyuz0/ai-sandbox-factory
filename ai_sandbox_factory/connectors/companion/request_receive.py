"""Host engine-exec control for the request receiver's private namespace."""
import errno
import json
import selectors
import socket
import sys
import time
from request_broker import ADDRESS, READ_SECONDS
import request_contract as contract


def connect(*, starting=False):
    # Engine exec belongs to this container: PID 1 exiting also terminates this
    # helper. Retry startup only; ordinary RPC failures remain immediate.
    delay = 0.01
    deadline = time.monotonic() + READ_SECONDS
    while True:
        channel = socket.socket(socket.AF_UNIX)
        channel.settimeout(READ_SECONDS)
        try:
            channel.connect(ADDRESS)
            return channel
        except OSError as error:
            channel.close()
            if not starting or error.errno not in (errno.ENOENT, errno.ECONNREFUSED):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OSError(error.errno, f'Request receiver control did not become ready within its {READ_SECONDS}-second connection budget: {error.strerror}. Inspect its container logs and retry.') from error
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 1)


def deliver(value, *, starting=False):
    with connect(starting=starting) as channel:
        channel.sendall(contract.frame(value))
        with channel.makefile('rb') as stream:
            response = contract.loads(stream.readline())
        if response.get('ok') is not True:
            detail = response.get('error') or 'The settings-request receiver omitted its control result. Inspect its container logs.'
            if response.get('request_id'):
                detail += ' [request ' + response['request_id'] + ']'
            raise ValueError(detail)
        return response['result']


def watch():
    with connect() as channel, selectors.DefaultSelector() as selected:
        channel.sendall(contract.frame({'operation': 'watch'}))
        selected.register(channel, selectors.EVENT_READ)
        selected.register(sys.stdin.buffer, selectors.EVENT_READ)
        buffered = bytearray()
        while True:
            for key, _ in selected.select():
                if key.fileobj is sys.stdin.buffer:
                    # The owning UI keeps stdin open. Closing it also ends an
                    # engine-exec helper after that UI exits or is terminated.
                    if not sys.stdin.buffer.read(1):
                        return
                else:
                    data = channel.recv(contract.FRAME_BYTES)
                    if not data:
                        raise ValueError('The settings-request receiver closed its watch. Reconnect and refresh the request list.')
                    buffered.extend(data)
                    while b'\n' in buffered:
                        line, _, rest = buffered.partition(b'\n')
                        buffered[:] = rest
                        value = contract.loads(line)
                        if value.get('ok') is not True:
                            raise ValueError(value.get('error') or 'The request watch was rejected.')
                        print(json.dumps(value), flush=True)
                    # This private host stream contains one compact row per
                    # enrolled sandbox, rather than a public submission frame.


if __name__ == '__main__':
    try:
        if '--watch' in sys.argv[1:]:
            watch()
        else:
            print(json.dumps(deliver(contract.loads(sys.stdin.buffer.read()), starting='--starting' in sys.argv[1:])))
    except (OSError, ValueError, KeyError) as error:
        print(f'Settings-request control: {error}', file=sys.stderr)
        raise SystemExit(1)

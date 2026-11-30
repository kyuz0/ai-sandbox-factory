"""Host engine-exec JSON control client; the workspace cannot reach this address."""
import json
import socket
import sys
from receive import ADDRESS, readiness_fifo


def deliver(payload, *, starting=False):
    if starting:
        with open(readiness_fifo(), 'rb', buffering=0) as ready:
            if ready.read(1) != b'1':
                raise ValueError('The repository companion exited during initialization. Inspect its container logs.')
    with socket.socket(socket.AF_UNIX) as channel:
        channel.connect(ADDRESS)
        channel.sendall(payload)
        channel.shutdown(socket.SHUT_WR)
        with channel.makefile('rb') as stream:
            result = json.load(stream)
        if not result.get('ok'):
            raise ValueError(result.get('error') or 'The repository companion rejected this control operation. Inspect its logs.')
        return result['result']


if __name__ == '__main__':
    try:
        print(json.dumps(deliver(sys.stdin.buffer.read(), starting='--starting' in sys.argv[1:])))
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)

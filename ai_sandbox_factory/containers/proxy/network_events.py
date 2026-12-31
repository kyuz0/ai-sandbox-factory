"""Private, best-effort network records for one Factory gateway."""
import os
from pathlib import Path
import re
import socket
import struct
import sys
import time

DIRECTORY = Path('/run/factory-activity')
PORT = 3139
MAX_BYTES = 1024 * 1024
GAP = b'# incomplete\n'
# Linux gateway images can report dropped messages on the next delivery.
# Python's socket module does not expose this on all supported versions.
RXQ_OVFL = getattr(socket, 'SO_RXQ_OVFL', 40)
# Squid 6's UDP module buffers small records until the buffer fills.
# A smaller buffer than one record makes each event a datagram immediately.
FORMAT = f"""logformat factory_activity %ts.%03tu %rm %>rd %>rP %Ss %03>Hs
access_log udp://127.0.0.1:{PORT} logformat=factory_activity buffer-size=1bytes on-error=drop"""
# Only the fields defined above may reach disk. Never store request URLs.
RECORD = re.compile(rb'([0-9]{1,12}\.[0-9]{3}) ([A-Z_-]{1,24}) '
                    rb'([A-Za-z0-9._:\[\]-]{1,255}) ([0-9]{1,5}) ([A-Z_]{1,48}) ([0-9]{3})')


def prepare():
    policy = Path('/etc/squid/sandbox.conf').read_text()
    original = 'access_log stdio:/dev/stdout'
    if policy.splitlines().count(original) != 1:
        raise ValueError('Unrecognized gateway access destination')
    Path('/run/factory-squid.conf').write_text('\n'.join(
        FORMAT if line == original else line for line in policy.splitlines()) + '\n')


def append(line):
    current = DIRECTORY / 'current'
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        if current.lstat().st_size + len(line) > MAX_BYTES:
            current.replace(DIRECTORY / 'previous')
    except FileNotFoundError:
        pass
    with os.fdopen(os.open(current, flags, 0o600), 'ab') as stream:
        stream.write(line)


def record():
    owner = DIRECTORY.stat()
    os.setgroups([])
    os.setgid(owner.st_gid)
    os.setuid(owner.st_uid)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        receiver.bind(('127.0.0.1', PORT))
        try:
            receiver.setsockopt(socket.SOL_SOCKET, RXQ_OVFL, 1)
        except OSError:
            pass
        dropped = 0
        retry = 0
        gap = '--restarted' in sys.argv
        try:
            append(GAP if gap else b'')
            gap = False
        except OSError:
            gap = True
        while True:
            data, metadata, _, _ = receiver.recvmsg(65535, socket.CMSG_SPACE(4))
            for level, option, counter in metadata:
                if level == socket.SOL_SOCKET and option == RXQ_OVFL:
                    count, = struct.unpack('=I', counter)
                    gap |= count != dropped
                    dropped = count
            if time.monotonic() < retry:
                continue
            for line in data.splitlines():
                # Squid escapes the brackets around IPv6 literals in %>rd.
                line = line.replace(b'%5B', b'[').replace(b'%5D', b']')
                if not RECORD.fullmatch(line):
                    continue
                try:
                    append((GAP if gap else b'') + line + b'\n')
                    gap = False
                except OSError:
                    gap = True
                    print('Gateway activity storage unavailable. Records may be missing.', file=sys.stderr)
                    retry = time.monotonic() + 1
                    break


if __name__ == '__main__':
    if sys.argv[1:] == ['prepare']:
        prepare()
    else:
        record()

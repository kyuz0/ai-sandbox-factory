"""Recorded lifecycle times, kept separate from image/configuration identities."""
from datetime import datetime, timezone
import json
import os
import stat
import sys
from pathlib import Path

from .sandbox_options import write_json

FIELDS = ('created', 'edited', 'started')
LIFECYCLE = ('created', 'started', 'stopped', 'rebuilt', 'updated')
HISTORY_LIMIT = 200


def private_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        os.close(fd)
        raise ValueError('Unsafe activity file')
    return os.fdopen(fd, 'rb')


def history(state):
    directory = Path(state) / 'activity'
    try:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('Unsafe activity directory')
        with private_file(directory / 'lifecycle.json') as stream:
            raw = stream.read(256 * 1024 + 1)
    except FileNotFoundError:
        return []
    if len(raw) > 256 * 1024:
        raise ValueError('Oversized lifecycle history')
    rows = json.loads(raw)
    if not isinstance(rows, list) or len(rows) > HISTORY_LIMIT:
        raise ValueError('Invalid lifecycle history')
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'time', 'outcome', 'target'}
                or row['outcome'] not in LIFECYCLE or not isinstance(row['target'], str)
                or datetime.fromisoformat(row['time']).tzinfo is None):
            raise ValueError('Invalid lifecycle record')
    return rows


def lifecycle(state, event, target='Sandbox', *, stamp=None):
    """The caller owns the sandbox lifecycle lock. Never fail a completed action."""
    try:
        if event not in LIFECYCLE:
            raise ValueError('Unknown sandbox lifecycle event')
        rows = history(state)
        rows.append(dict(time=stamp or datetime.now(timezone.utc).isoformat(), outcome=event, target=target))
        write_json(Path(state) / 'activity/lifecycle.json', rows[-HISTORY_LIMIT:])
    except (OSError, ValueError, TypeError, RecursionError) as error:
        print(f'Could not record sandbox activity. {error}', file=sys.stderr)


def record(state, event):
    if event not in FIELDS:
        raise ValueError('Unknown sandbox lifecycle event')
    # Independent files prevent concurrent starts and settings saves losing events.
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        write_json(Path(state) / 'activity' / (event + '.json'), stamp)
    except OSError as error:
        print(f'Could not record sandbox timestamp ({event}). {error}', file=sys.stderr)
    if event in ('created', 'started'):
        lifecycle(state, event, stamp=stamp)


def load(state):
    result = {}
    for event in FIELDS:
        try:
            value = json.loads((Path(state) / 'activity' / (event + '.json')).read_text())
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                raise ValueError('Timestamp requires a timezone')
            result[event] = parsed.astimezone(timezone.utc).isoformat()
        except (OSError, ValueError, TypeError):
            result[event] = None
    return result


def display(value):
    return datetime.fromisoformat(value).astimezone().strftime('%Y-%m-%d %H:%M') if value else '—'


def save_config(state, value):
    path = Path(state) / 'config.json'
    previous = json.loads(path.read_text()) if path.exists() else None
    write_json(path, value)
    if previous is not None and previous != value:
        record(state, 'edited')

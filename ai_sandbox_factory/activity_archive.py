"""Immutable private copies of retained activity, independent of live sandboxes."""
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile

from . import activity, recent_activity as recent
from .manager_store import identifier
from .sandbox_options import SANDBOX_NAME

DIRECTORY = '.activity-archives'
MAX_RECORD = 8192
MAX_ARCHIVE = 32 * 1024 * 1024


def directory(root, *, create=False):
    path = root / DIRECTORY
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Saved activity needs a private directory owned by your account.')
    return path


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _timestamp(value):
    return isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None


def _line(stream):
    raw = stream.readline(MAX_RECORD + 1)
    if not raw.endswith(b'\n') or len(raw) > MAX_RECORD:
        raise ValueError('Incomplete or oversized activity record.')
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError('Malformed activity record.')
    return result


@contextmanager
def _open(path, key):
    with activity.private_file(path) as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > MAX_ARCHIVE:
            raise ValueError('Oversized activity snapshot.')
        meta = _line(stream)
        if (meta.get('version') != 1 or meta.get('id') != key or not SANDBOX_NAME.fullmatch(meta['name'])
                or type(meta['count']) is not int or meta['count'] < 0
                or not _timestamp(meta['time']) or not isinstance(meta['notes'], list)
                or not all(isinstance(note, str) for note in meta['notes']) or type(meta.get('direct')) is not bool
                or type(meta.get('interrupted')) is not bool):
            raise ValueError('Invalid saved activity header.')
        yield {**meta, 'size': size}, stream


def _read(path, key):
    with _open(path, key) as (meta, stream):
        rows = []
        for _ in range(meta['count']):
            row = _line(stream)
            if (row.get('outcome') not in recent.OUTCOMES.get(row.get('type'), ())
                    or not isinstance(row.get('target'), str) or not _timestamp(row.get('time'))
                    or any(row.get(field) is not None and not _timestamp(row[field])
                           for field in ('approved', 'requested'))):
                raise ValueError('Invalid activity record.')
            rows.append(row)
        if stream.read(1):
            raise ValueError('Unexpected data after the last activity record.')
        return {**meta, 'rows': rows, 'errors': []}


def save(state):
    """Called under deletion ownership, before any permissions are disabled."""
    root = state.parent
    source, = recent.read_sources(root, [state.name], preserve=True)
    if source['errors']:
        raise ValueError(' '.join(source['errors']))
    folder = directory(root, create=True)
    key = secrets.token_hex(16)
    rows = source['rows']
    meta = dict(version=1, id=key, name=state.name, time=recent.now(), captured=source['captured'],
                count=len(rows), notes=source['notes'], direct=source['direct'], interrupted=source['interrupted'])
    target = folder / (key + '.ndjson')
    fd, temporary = tempfile.mkstemp(dir=folder, prefix='.saving-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            for record in (meta, *rows):
                stream.write(json.dumps(record, separators=(',', ':')) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        if _read(Path(temporary), key)['rows'] != rows:
            raise ValueError('Could not verify the saved activity.')
        os.link(temporary, target)
        os.unlink(temporary)
        _sync(folder)
        _sync(root)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return meta


def listing(root, *, search='', number=1):
    if not isinstance(search, str) or len(search) > 512:
        raise ValueError('Enter up to 512 characters.')
    rows, errors = [], []
    try:
        folder = directory(root)
    except FileNotFoundError:
        return dict(**recent.page([], number), errors=[])
    for path in folder.glob('*.ndjson'):
        try:
            with _open(path, identifier(path.stem)) as (meta, _):
                if search.casefold() in meta['name'].casefold():
                    rows.append(meta)
        except recent.ERRORS:
            errors.append(f'Unable to read saved copy {path.stem}.')
    rows.sort(key=lambda row: (row['time'], row['id']), reverse=True)
    return dict(**recent.page(rows, number), errors=errors)


def load(root, key):
    try:
        return _read(directory(root) / (identifier(key) + '.ndjson'), key)
    except recent.ERRORS as exc:
        raise ValueError('This saved copy is unavailable or damaged. Refresh Saved activity.') from exc


def remove(root, key, confirmation):
    if not key or key != confirmation:
        raise ValueError('Confirm the exact saved activity ID to delete it.')
    folder = directory(root)
    path = folder / (identifier(key) + '.ndjson')
    with activity.private_file(path):
        path.unlink()
    _sync(folder)
    return {'removed': key}

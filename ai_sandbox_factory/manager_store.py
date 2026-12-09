"""Private host records for the web manager; no sandbox execution authority."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import threading
import time

IDENTIFIER = re.compile(r'[a-f0-9]{32}')


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError('The saved item ID must be 32 hexadecimal characters. Reopen the current item.')
    return value


def private_directory(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f'Manager storage {path} must be a private directory owned by your user. '
                         'Correct its ownership and permissions before opening the web manager.')
    return path


def atomic_json(path, value):
    """Keep the last complete record after a short write or failed replacement."""
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def sandbox_instance(state, *, create=False):
    path = Path(state) / '.manager-instance'
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError(f'Sandbox instance marker {path} must be a private regular file owned by your user. Correct it before reopening settings.')
            raw = stream.read(100)
            try:
                return identifier(json.loads(raw))
            except json.JSONDecodeError:
                return identifier(raw)
    except FileNotFoundError:
        if not create:
            raise ValueError(f'Sandbox instance marker {path} is missing. No reviewed operation was started; reopen its settings.') from None
    except OSError as error:
        raise ValueError(f'Cannot read sandbox instance marker {path}: {error}. Correct the saved state before applying settings.') from error
    value = secrets.token_hex(16)
    atomic_json(path, value)
    return value


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = private_directory(self.root / '.manager')
        self._guard = threading.RLock()
        for name in ('drafts', 'reviews', 'jobs', 'skill-discoveries'):
            private_directory(self.path / name)
        directory = os.open(self.path, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        with self.locked():
            identity = self.read('identity.json')
            if identity is None:
                identity = {'id': secrets.token_hex(16)}
                atomic_json(self.path / 'identity.json', identity)
            self.identity = identifier(identity['id'])

    @contextmanager
    def locked(self):
        with self._guard:
            if getattr(self, '_lock_depth', 0):
                self._lock_depth += 1
                try:
                    yield
                finally:
                    self._lock_depth -= 1
                return
            fd = os.open(self.path / 'records.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'a+') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self._lock_depth = 1
                try:
                    yield
                finally:
                    self._lock_depth = 0
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def read(self, relative):
        path = self.path / relative
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        with os.fdopen(fd) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError(f'Manager record {path} is not a private regular file. Restore its permissions.')
            try:
                return json.load(stream)
            except (ValueError, UnicodeError) as error:
                raise ValueError(f'Cannot read private manager record {path}: {error}. Keep a recovery copy and correct the reported JSON problem before retrying.') from error

    def get(self, kind, key):
        identifier(key)
        with self.locked():
            return self.read(f'{kind}/{key}.json')

    def put(self, kind, key, value):
        identifier(key)
        with self.locked():
            atomic_json(self.path / kind / (key + '.json'), value)

    def list(self, kind):
        with self.locked():
            rows = [self.read(str(path.relative_to(self.path))) for path in (self.path / kind).glob('*.json')]
        return sorted(rows, key=lambda row: row.get('updated', row.get('created', 0)), reverse=True)

    def save_draft(self, key, *, name, instance, revision, sections):
        identifier(key)
        if type(revision) is not int or revision < 0:
            raise ValueError('Draft revision must be a non-negative number. Reload the saved draft.')
        with self.locked():
            old = self.read(f'drafts/{key}.json')
            if old and (old['name'] != name or old['instance'] != instance):
                raise ValueError('This draft belongs to a different sandbox instance. Start a separate draft.')
            if (old['revision'] if old else 0) != revision:
                raise ValueError('This draft changed in another view. Recover that draft or keep your edits in a new draft.')
            value = {'id': key, 'name': name, 'instance': instance, 'revision': revision + 1,
                     'sections': sections, 'updated': time.time()}
            atomic_json(self.path / 'drafts' / (key + '.json'), value)
            return value

    def discard_draft(self, key, revision):
        identifier(key)
        with self.locked():
            old = self.read(f'drafts/{key}.json')
            if old is None:
                return
            if old['revision'] != revision:
                raise ValueError('This draft has newer saved edits. Review them before discarding it.')
            (self.path / 'drafts' / (key + '.json')).unlink()

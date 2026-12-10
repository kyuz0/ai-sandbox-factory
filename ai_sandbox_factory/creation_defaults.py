"""Serialized workstation choices shared by CLI, terminal and browser managers."""
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from . import operation_locks, web_access


class DefaultsChanged(ValueError):
    """The reviewed defaults no longer describe the saved workstation choices."""


class DefaultsUncertain(OSError):
    """A replacement was published but its durability could not be confirmed."""

    def __init__(self, path, error):
        self.path = Path(path)
        super().__init__(f'Workstation settings at {path} were replaced, but could not be confirmed: {error}. Inspect the saved choices before another save.')


def _locations():
    from . import operations
    path = operations.defaults_path().resolve()
    keys = path.with_name('web-access-keys.json')
    _check_locations(path, keys)
    return path, keys


def _check_locations(path, keys):
    journal = _journal((path, keys))
    if path.name == keys.name or path.name.endswith('.transaction.json'):
        raise ValueError('Workstation settings, keys and recovery records need separate files')
    identities = set()
    for item in (path, keys, journal):
        try:
            metadata = item.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f'Workstation settings and saved search keys must be regular files: {item}')
        identity = metadata.st_dev, metadata.st_ino
        if identity in identities:
            raise ValueError('Workstation settings, keys and recovery records need separate files')
        identities.add(identity)


def _bytes(path, *, sync=False):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ValueError(f'Cannot open private workstation settings file {path}: {error.strerror}') from None
    with os.fdopen(descriptor, 'rb') as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f'Workstation settings and saved search keys must be regular files: {path}')
        if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise ValueError(f'Workstation settings and saved search keys must be private; run chmod 600 {path}')
        value = stream.read()
        if sync:
            os.fsync(stream.fileno())
        return value


def _journal(paths):
    return paths[1].with_name(paths[1].name + '.transaction.json')


def _remove(path):
    path.unlink(missing_ok=True)
    _sync(path.parent)


def _digest(raw):
    return None if raw is None else hashlib.sha256(raw).hexdigest()


def _recover(paths):
    journal = _journal(paths)
    raw = _bytes(journal)
    if raw is None:
        return
    try:
        value = json.loads(raw)
        if (set(value) != {'version', 'paths', 'before', 'after'} or type(value['version']) is not int or value['version'] != 1
                or not isinstance(value['paths'], list) or len(value['paths']) != 2):
            raise ValueError()
        # Different config leaves may share the same key store. Recover the
        # writer's canonical sibling before serving the current reader.
        config = Path(value['paths'][0])
        keys = paths[1]
        if (config.parent != keys.parent or config.name in ('', '..') or
                value['paths'] != [str(config), str(keys)]):
            raise ValueError()
        _check_locations(config, keys)
        paths = config, keys
        if not isinstance(value['before'], list) or len(value['before']) != 2:
            raise ValueError()
        target = [None if item is None else base64.b64decode(item, validate=True) for item in value['before']]
        if (not isinstance(value['after'], list) or len(value['after']) != 2
                or any(item is not None and (not isinstance(item, str) or len(item) != 64
                    or any(character not in '0123456789abcdef' for character in item)) for item in value['after'])):
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise ValueError(f'The private workstation recovery record at {journal} is invalid. Its current data was kept.') from None
    # Validate every current target before restoring either one. A broken key
    # path must not cause a partial config restore or overwrite another file.
    current = [_bytes(path) for path in paths]
    if any(raw != previous and _digest(raw) != after
           for raw, previous, after in zip(current, target, value['after'])):
        raise DefaultsChanged(f'Workstation settings changed outside the interrupted save. The current files and private recovery record at {journal} were kept. Inspect them before recovering; no file was overwritten.')
    for path, previous, content in zip(paths, current, target):
        if previous == content:
            if content is not None:
                _bytes(path, sync=True)
            _sync(path.parent)
            continue
        if content is None:
            if path.exists():
                _remove(path)
        else:
            _publish(path, content)
    try:
        _remove(journal)
    except OSError as error:
        raise DefaultsUncertain(journal, error) from error


@contextmanager
def _owned(*, read=False):
    paths = _locations()
    with operation_locks.defaults(paths[0], wait=read):
        if _locations() != paths:
            raise DefaultsChanged('The workstation settings location changed. Reopen the current defaults; your draft is kept.')
        _recover(paths)
        yield paths


def _receipt(paths, contents=None):
    # Include absence and both private file identities. Only this digest leaves
    # the owner; key bytes are never part of browser metadata or review data.
    digest = hashlib.sha256()
    if contents is None:
        contents = [_bytes(path) for path in paths]
    for raw in contents:
        digest.update(b'missing\0' if raw is None else b'present\0' + raw)
        digest.update(b'\0')
    return {'path': str(paths[0]), 'keys_path': str(paths[1]), 'revision': digest.hexdigest()}


def snapshot(*, search_status=False, include_search_keys=False):
    """Read one defaults revision. Optional private keys match its config and receipt."""
    from . import operations
    with _owned(read=True) as paths:
        contents = [_bytes(path) for path in paths]
        values = operations._decode_defaults(contents[0], paths[0])
        result = {'values': values, 'receipt': _receipt(paths, contents)}
        if search_status or include_search_keys:
            search = values['options']['web_access']
            matched = web_access.matching_keys(_decode_keys(contents[1], paths[1]), search)
            for provider, row in search['providers'].items():
                row['has_key'] = provider in matched
            if include_search_keys:
                result['keys'] = matched
        return result


def values():
    """Read choices without opening unused credentials; recover a pending save first."""
    from . import operations
    with _owned(read=True) as paths:
        return operations._decode_defaults(_bytes(paths[0]), paths[0])


def _decode_keys(raw, path):
    try:
        stored = json.loads(raw) if raw is not None else {}
        if not isinstance(stored, dict) or any(not isinstance(row, dict) for row in stored.values()):
            raise ValueError()
        return stored
    except (ValueError, TypeError):
        raise ValueError(f'Cannot read saved search keys at {path}. Their current file was kept.') from None


def search_snapshot(value):
    with _owned(read=True) as paths:
        contents = [_bytes(path) for path in paths]
        keys = web_access.matching_keys(_decode_keys(contents[1], paths[1]), value)
        return {'keys': keys, 'receipt': _receipt(paths, contents)}


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(path, raw):
    missing = []
    parent = path.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    replaced = False
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        replaced = True
        _sync(path.parent)
        for directory in missing:
            _sync(directory.parent)
    except BaseException as error:
        if replaced:
            raise DefaultsUncertain(path, error) from error
        raise
    finally:
        Path(temporary).unlink(missing_ok=True)


def _write(path, value):
    _publish(path, (json.dumps(value, indent=2) + '\n').encode())


def save(changes, *, expected=None, web=None, keys=None, with_receipt=False):
    """Merge explicit changes under ownership; non-key edits never rewrite keys."""
    from . import operations
    with _owned() as paths:
        before = [_bytes(path) for path in paths]
        if _locations() != paths or (expected is not None and expected != _receipt(paths, before)):
            raise DefaultsChanged('Workstation defaults changed after review. Your draft is kept; reopen the current defaults before saving.')
        current = operations._decode_defaults(before[0], paths[0])
        if changes is None:
            changes = {}
        if not isinstance(changes, dict) or changes.keys() - operations.DEFAULT_SETTINGS.keys():
            raise ValueError('Use the reusable fields returned by defaults show.')
        value = operations.validate_defaults({**current, **changes})
        if web is not None:
            value['options']['web_access'] = web_access.settings(web)
        if _locations() != paths:
            raise DefaultsChanged('The workstation settings location changed. Reopen the current defaults; your draft is kept.')
        stored = _decode_keys(before[1], paths[1])
        new_keys = before[1]
        if keys is not None:
            prepared = []
            value['options']['web_access'] = web_access.save_keys(paths[1], value['options']['web_access'], keys,
                write=lambda path, content: prepared.append((json.dumps(content, indent=2) + '\n').encode()))
            new_keys = prepared[0]
        else:
            available = web_access.matching_keys(stored, value['options']['web_access'])
            for name, row in value['options']['web_access']['providers'].items():
                row['has_key'] = bool(available.get(name))
        encode = lambda pair: [None if raw is None else base64.b64encode(raw).decode('ascii') for raw in pair]
        after = [(json.dumps(value, indent=2) + '\n').encode(), new_keys]
        transaction = {'version': 1, 'paths': list(map(str, paths)), 'before': encode(before),
                       'after': [_digest(raw) for raw in after]}
        journal = _journal(paths)
        _write(journal, transaction)
        # No target has been published yet. A host edit here belongs to the
        # user even when its bytes happen to match our intended output.
        if any(_bytes(path) != previous for path, previous in zip(paths, before)):
            _remove(journal)
            raise DefaultsChanged('Workstation settings changed outside the save. The current files were kept; reopen the defaults before saving again.')
        try:
            if new_keys != before[1]:
                _publish(paths[1], new_keys)
            _write(paths[0], value)
        except BaseException as error:
            try:
                _recover(paths)
            except BaseException as recovery:
                raise DefaultsUncertain(journal, f'Saving failed ({error}); recovery also failed ({recovery})') from recovery
            if isinstance(error, DefaultsUncertain):
                raise OSError(f'The workstation save failed; its paired files were recovered: {error}') from error
            raise
        try:
            _remove(journal)
        except OSError as error:
            raise DefaultsUncertain(paths[0], error) from error
        return {'values': value, 'receipt': _receipt(paths, after)} if with_receipt else value

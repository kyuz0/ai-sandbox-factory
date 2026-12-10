"""Portable applied settings, with verified, privately owned package staging."""
from __future__ import annotations

from contextlib import nullcontext
import copy
import errno
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import zipfile
import zlib

from . import frozen_inputs


FORMAT = 'ai-sandbox-factory-settings'
VERSION = 1
DOCUMENT = 'sandbox.json'
_CHUNK = 1024 * 1024


def _object(value, allowed, label, required=()):
    if not isinstance(value, dict):
        raise ValueError(f'{label} must be a JSON object. Export the settings again with a supported Factory version.')
    unknown, missing = set(value) - allowed, set(required) - set(value)
    if unknown or missing:
        details = []
        if unknown:
            details.append('unsupported fields: ' + ', '.join(sorted(unknown)))
        if missing:
            details.append('missing fields: ' + ', '.join(sorted(missing)))
        raise ValueError(f'{label} has {"; ".join(details)}. Export the settings again with a supported Factory version.')


def _descriptor(value):
    """Reject accidental host metadata before it enters the portable document."""
    _object(value, frozen_inputs.FIELDS, 'Frozen settings inputs', frozen_inputs.FIELDS)
    _object(value['profile'], frozen_inputs.PROFILE_FIELDS, 'Container profile record', ('name', 'path', 'digest'))
    for field, allowed, required in (
            ('customized_from', {'name', 'digest'}, ('name', 'digest')),
            ('import_origin', {'name', 'factory_version', 'matched_installed'},
             ('name', 'factory_version', 'matched_installed'))):
        if field in value['profile']:
            _object(value['profile'][field], allowed, 'Container profile ' + field, required)
    for group, allowed in (('model_providers', frozen_inputs.PROVIDER_FIELDS), ('extra_skills', frozen_inputs.SKILL_FIELDS)):
        if not isinstance(value.get(group, []), list):
            raise ValueError(f'Frozen settings {group} must be a list. Correct the settings document and retry.')
        for row in value.get(group, []):
            local = group == 'model_providers' and isinstance(row, dict) and row.get('name') == 'local'
            _object(row, {'name', 'settings'} if local else allowed, group + ' package',
                    ('name',) if local else ('name', 'path', 'digest'))
    for field in ('connector_manifests', 'website_groups', 'advisors'):
        if not isinstance(value.get(field, {}), dict):
            raise ValueError(f'Frozen settings {field} must be an object. Correct the settings document and retry.')
    return copy.deepcopy(value)


def _packages(inputs):
    yield inputs['profile'], 'packages/profile'
    for group, directory in (('model_providers', 'providers'), ('extra_skills', 'skills')):
        for index, row in enumerate(inputs.get(group, [])):
            if 'path' in row:
                yield row, f'packages/{directory}/{index}'


def _name(name):
    if not isinstance(name, str) or not name or '\x00' in name or '\\' in name or name.startswith('/'):
        raise ValueError(f'Unsafe settings archive member {name!r}: use relative paths without NUL or backslashes.')
    parts = name.removesuffix('/').split('/')
    if any(part in ('', '.', '..') or re.match(r'^[A-Za-z]:', part) for part in parts):
        raise ValueError(f'Unsafe settings archive member {name!r}: empty, dot, parent and drive path components are not supported.')
    return name.removesuffix('/')


def _json(value):
    try:
        return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise ValueError(f'Cannot encode settings as UTF-8 JSON: {error}. Correct the reported setting and retry.') from error


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f'Settings JSON repeats the field {key!r}. Each field must appear once.')
        value[key] = item
    return value


def _invalid_constant(value):
    raise ValueError('Non-finite JSON number: ' + value)


def _info(name, mode, directory=False):
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = ((stat.S_IFDIR if directory else stat.S_IFREG) | mode) << 16
    if directory:
        info.external_attr |= 0x10
    return info


def _copy(source, destination):
    digest = hashlib.sha256()
    while chunk := source.read(_CHUNK):
        destination.write(chunk)
        digest.update(chunk)
    return digest.hexdigest()


def _write(stream, settings, inputs, requirements, notices):
    descriptor = _descriptor(inputs)
    if not isinstance(settings, dict) or not isinstance(requirements, dict):
        raise ValueError('Settings and local-binding requirements must be objects. Correct the export request and retry.')
    if not isinstance(notices, (list, tuple)) or any(not isinstance(item, str) for item in notices):
        raise ValueError('Settings export notices must be text messages. Correct the export request and retry.')
    entries = {}
    with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9, allowZip64=True) as archive:
        def directory(name, mode=0o755):
            name = _name(name) + '/'
            if name in entries:
                return
            archive.writestr(_info(name, mode, True), b'')
            entries[name] = {'type': 'directory', 'mode': mode, 'sha256': hashlib.sha256(b'').hexdigest()}

        def tree(fd, prefix):
            directory(prefix, stat.S_IMODE(os.fstat(fd).st_mode))
            with os.scandir(fd) as children:
                names = sorted(item.name for item in children)
            for child in names:
                name = prefix + '/' + child
                _name(name)
                mode = os.stat(child, dir_fd=fd, follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    child_fd = os.open(child, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        tree(child_fd, name)
                    finally:
                        os.close(child_fd)
                elif stat.S_ISREG(mode):
                    child_fd = os.open(child, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
                    with os.fdopen(child_fd, 'rb') as source:
                        before = os.fstat(source.fileno())
                        if not stat.S_ISREG(before.st_mode):
                            raise ValueError(f'Cannot export {name!r}: profile packages support regular files and directories only.')
                        permissions = stat.S_IMODE(before.st_mode)
                        with archive.open(_info(name, permissions), 'w', force_zip64=True) as target:
                            digest = _copy(source, target)
                        after = os.fstat(source.fileno())
                        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                            raise ValueError(f'Cannot export {name!r}: the file changed while being read. Retry after the profile files stop changing.')
                    entries[name] = {'type': 'file', 'mode': permissions, 'sha256': digest}
                else:
                    raise ValueError(f'Cannot export {name!r}: symbolic links and special files are not supported in saved packages. Use regular files and retry.')

        directory('packages')
        for row, prefix in _packages(descriptor):
            path = row['path']
            if not isinstance(path, str) or not path:
                raise ValueError(f'Cannot export {prefix}: its package path must name a folder.')
            if prefix.count('/') > 1:
                directory(prefix.rsplit('/', 1)[0])
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                tree(fd, prefix)
            finally:
                os.close(fd)
            row['path'] = prefix
        document = {'format': FORMAT, 'version': VERSION, 'settings': settings, 'requirements': requirements,
                    'notices': list(notices), 'frozen_inputs': descriptor, 'entries': entries}
        archive.writestr(_info(DOCUMENT, 0o600), _json(document))


def write_settings(output, settings, frozen_inputs, requirements=None, notices=()):
    """Prepare an archive, then publish it without replacing an existing file.

    Use an atomic hard link when supported; other filesystems use exclusive
    creation and remove an incomplete output on failure.
    Streams receive bytes only after the archive has been prepared successfully.
    Return the SHA256 of the complete archive for review-to-creation identity.
    """
    requirements = {} if requirements is None else requirements
    is_path = isinstance(output, (str, os.PathLike))
    temporary = None
    try:
        if is_path:
            output = Path(output).expanduser()
            if output.exists() or output.is_symlink():
                raise ValueError(f'Cannot export settings to {output}: the destination already exists. Choose another filename.')
            fd, temporary = tempfile.mkstemp(prefix='.' + output.name + '-', suffix='.tmp', dir=output.parent)
            stream = os.fdopen(fd, 'w+b')
        else:
            stream = tempfile.TemporaryFile('w+b')
        with stream:
            _write(stream, settings, frozen_inputs, requirements, notices)
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0)
            digest = hashlib.file_digest(stream, 'sha256').hexdigest() if hasattr(hashlib, 'file_digest') else _copy(stream, _Discard())
            if is_path:
                try:
                    _publish(temporary, output, stream)
                except FileExistsError as error:
                    raise ValueError(f'Cannot export settings to {output}: the destination already exists. Choose another filename.') from error
            else:
                stream.seek(0)
                shutil.copyfileobj(stream, output, _CHUNK)
            return digest
    except OSError as error:
        raise ValueError(f'Cannot export settings to {output if is_path else "the output stream"}: {error}. Check the destination and available space, then retry.') from error
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def _publish(temporary, output, prepared):
    try:
        os.link(temporary, output)
        return
    except OSError as error:
        # FAT/exFAT and some mounted filesystems do not implement hard links.
        if error.errno not in {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS}:
            raise
    with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as target:
        identity = os.fstat(target.fileno())
        try:
            prepared.seek(0)
            shutil.copyfileobj(prepared, target, _CHUNK)
            target.flush()
            os.fsync(target.fileno())
        except BaseException as error:
            target.close()
            try:
                current = output.lstat()
                if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                    output.unlink()
            except FileNotFoundError:
                pass
            except OSError as cleanup:
                raise ValueError(f'Cannot finish exporting settings to {output}: {error}. '
                                 f'The incomplete export could not be removed: {cleanup}. '
                                 'Remove the incomplete file and retry with a writable destination.') from error
            raise


class _Discard:
    def write(self, value):
        pass


def _document(archive):
    members = archive.infolist()
    names, kinds = {}, {}
    for info in members:
        # ZipInfo.filename truncates at a NUL; check the original decoded name.
        _name(info.orig_filename)
        name = _name(info.filename)
        if name in kinds:
            raise ValueError(f'Settings archive repeats or conflicts at {info.filename!r}. Export a new archive with unique file and directory names.')
        mode = info.external_attr >> 16
        kind = stat.S_IFMT(mode)
        expected = stat.S_IFDIR if info.is_dir() else stat.S_IFREG
        if info.create_system != 3 or kind != expected or info.flag_bits & 1:
            raise ValueError(f'Settings archive member {info.filename!r} is encrypted or is not a regular file/directory with UNIX mode metadata. Export it again with Factory.')
        names[info.filename], kinds[name] = info, expected
    for name in kinds:
        parent = name.rpartition('/')[0]
        while parent:
            if kinds.get(parent) != stat.S_IFDIR:
                raise ValueError(f'Settings archive member {name!r} requires the explicit directory {parent!r}. Export the archive again.')
            parent = parent.rpartition('/')[0]
    if DOCUMENT not in names:
        raise ValueError(f'Settings archive is missing {DOCUMENT}. Select a Factory settings export.')
    try:
        document = json.loads(archive.read(DOCUMENT).decode('utf-8'), object_pairs_hook=_unique_object,
                              parse_constant=_invalid_constant)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError(f'Cannot read {DOCUMENT} as unique-field UTF-8 JSON: {error}. Export the settings again.') from error
    fields = {'format', 'version', 'settings', 'requirements', 'notices', 'frozen_inputs', 'entries'}
    _object(document, fields, DOCUMENT, fields)
    if document['format'] != FORMAT or type(document['version']) is not int or document['version'] != VERSION:
        raise ValueError(f'Unsupported settings archive format/version: {document["format"]!r}, {document["version"]!r}. Use a Factory version supporting this archive or request a version 1 export.')
    if not isinstance(document['settings'], dict) or not isinstance(document['requirements'], dict):
        raise ValueError('Settings archive settings and requirements must be objects. Correct the settings document and retry.')
    if not isinstance(document['notices'], list) or any(not isinstance(item, str) for item in document['notices']):
        raise ValueError('Settings archive notices must be a list of text messages. Correct the settings document and retry.')
    inputs = _descriptor(document['frozen_inputs'])
    roots = []
    for row, prefix in _packages(inputs):
        if row['path'] != prefix:
            raise ValueError(f'Settings package {row["name"]!r} must use archive path {prefix!r}, received {row["path"]!r}. Export the archive again.')
        roots.append(prefix)
    entries = document['entries']
    if not isinstance(entries, dict) or set(entries) != set(names) - {DOCUMENT}:
        raise ValueError('Settings archive file manifest does not match its ZIP members. Export the archive again; every package entry must be listed exactly once.')
    for name, entry in entries.items():
        _object(entry, {'type', 'mode', 'sha256'}, f'Archive manifest entry {name!r}', ('type', 'mode', 'sha256'))
        normalized = _name(name)
        if not any(normalized == root or normalized.startswith(root + '/') or
                   (name.endswith('/') and root.startswith(normalized + '/')) for root in roots):
            raise ValueError(f'Settings archive member {name!r} is outside its declared package folders. Export the archive again.')
        mode = entry['mode']
        if type(mode) is not int or not 0 <= mode <= 0o7777 or mode != stat.S_IMODE(names[name].external_attr >> 16):
            raise ValueError(f'Settings archive member {name!r} has inconsistent POSIX permissions. Export the archive again.')
        if entry['type'] != ('directory' if names[name].is_dir() else 'file'):
            raise ValueError(f'Settings archive member {name!r} has conflicting file/directory metadata. Export the archive again.')
        if entry['type'] == 'directory' and names[name].file_size:
            raise ValueError(f'Settings directory {name!r} contains file data. Export the archive again.')
        if not isinstance(entry['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', entry['sha256']):
            raise ValueError(f'Settings archive member {name!r} needs a full lowercase SHA256 digest. Export the archive again.')
    return document, inputs, names


class OpenSettings:
    """Own a reviewed archive snapshot and extracted packages until close()."""
    def __init__(self, temporary, document, inputs, digest):
        self._temporary = temporary
        self.document, self.inputs, self.digest = document, inputs, digest
        self.settings = copy.deepcopy(document['settings'])
        self.requirements = copy.deepcopy(document['requirements'])
        self.notices = list(document['notices'])

    def __enter__(self):
        return self.require_open()

    def require_open(self):
        """Require live package ownership before inspecting or creating from it."""
        if self._temporary is None:
            raise ValueError('This imported settings staging has been closed. Open the settings file again before creating a sandbox.')
        return self

    def close(self):
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    def __exit__(self, *args):
        self.close()


def _restore_mode(path, mode):
    path.chmod(mode)
    actual = stat.S_IMODE(path.stat().st_mode)
    if actual != mode:
        raise ValueError(f'Cannot restore settings package permissions {mode:#06o} for {path}: '
                         f'the destination filesystem retained {actual:#06o}. '
                         'Use a temporary directory on a filesystem supporting these permissions and retry.')


def open_settings(path, expected_digest=None, *, source=None):
    """Verify a private archive copy and return context-managed package staging."""
    temporary = tempfile.TemporaryDirectory(prefix='factory-settings-')
    root = Path(temporary.name)
    try:
        with (open(path, 'rb') if source is None else nullcontext(source)) as stream, (root / 'input.zip').open('xb') as target:
            digest = _copy(stream, target)
        os.chmod(root / 'input.zip', 0o400)
        if expected_digest is not None and digest != expected_digest:
            raise ValueError(f'Settings archive {path} changed since review (expected SHA256 {expected_digest}, read {digest}). Review the current file before creating the sandbox.')
        extracted = root / 'extracted'
        extracted.mkdir(mode=0o700)
        with zipfile.ZipFile(root / 'input.zip') as archive:
            document, inputs, names = _document(archive)
            directories = []
            for name in sorted(document['entries']):
                entry = document['entries'][name]
                target = extracted / _name(name)
                try:
                    if entry['type'] == 'directory':
                        target.mkdir(mode=0o700)
                        payload = archive.read(names[name])
                        actual = hashlib.sha256(payload).hexdigest()
                        if payload:
                            raise ValueError(f'Settings directory {name!r} contains file data. Export the archive again.')
                        directories.append((target, entry['mode']))
                    else:
                        with archive.open(names[name]) as source, target.open('xb') as output:
                            actual = _copy(source, output)
                        _restore_mode(target, entry['mode'])
                except FileExistsError as error:
                    raise ValueError(f'Settings archive member {name!r} collides with another name on this filesystem. Import on a filesystem supporting these distinct names or rename the source files and export again.') from error
                if actual != entry['sha256']:
                    raise ValueError(f'Settings archive member {name!r} has SHA256 {actual}, expected {entry["sha256"]}. The exported file is damaged or changed; export it again.')
            for row, prefix in _packages(inputs):
                row['path'] = str(extracted / prefix)
            inputs = frozen_inputs.validate(inputs)
            for directory, mode in reversed(directories):
                _restore_mode(directory, mode)
        return OpenSettings(temporary, document, inputs, digest)
    except (OSError, zipfile.BadZipFile, zlib.error, lzma.LZMAError, RuntimeError, NotImplementedError, EOFError) as error:
        temporary.cleanup()
        raise ValueError(f'Cannot import settings from {path}: {error}. Check the file and available space, or request a new export.') from error
    except BaseException:
        temporary.cleanup()
        raise

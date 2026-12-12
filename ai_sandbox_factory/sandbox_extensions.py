"""Fetch immutable extension sources on the host, outside image build contexts."""
import errno
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager


def read_lock(common_path):
    path = Path(common_path) / 'extensions.lock.json'
    if not path.exists():
        return {}  # Saved older image inputs remain rebuildable.
    value = json.loads(path.read_text())
    if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('extensions'), dict):
        raise ValueError('Invalid extension lock file')
    for name, source in value['extensions'].items():
        if not re.fullmatch(r'[a-z][a-z0-9-]+', name) or not isinstance(source, dict):
            raise ValueError('Invalid extension name')
        if set(source) - {'repository', 'commit', 'paths'} or not {'repository', 'commit'} <= set(source):
            raise ValueError('Extension source needs repository and commit')
        if not re.fullmatch(r'[0-9a-f]{40}', source['commit']):
            raise ValueError('Extension sources require full commit IDs')
        if not re.fullmatch(r'(?:git@github\.com:|https://github\.com/)[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git', source['repository']):
            raise ValueError('Extension repository must be a GitHub Git URL')
        if 'paths' in source:
            paths = source['paths']
            if not isinstance(paths, list) or not paths or any(
                not isinstance(path, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*', path)
                or any(part in ('.', '..', '.git') for part in path.split('/')) for path in paths
            ):
                raise ValueError('Extension paths must be repository-relative Git paths')
    return value['extensions']


def cache_root():
    return Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'ai-sandbox-factory/extensions'


@contextmanager
def temporary_build_context(prefix, cache=None):
    root = Path(cache) if cache is not None else cache_root()
    # Unpacking large sources in the cache also works when /tmp is a small tmpfs.
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(prefix=prefix, dir=root) as temp:
            yield Path(temp)
    except OSError as error:
        if error.errno not in (errno.ENOSPC, errno.EDQUOT):
            raise
        raise ValueError(
            f'Not enough storage to prepare the build in {root}. '
            'Free disk space or file entries there, or set XDG_CACHE_HOME to a directory on another filesystem.'
        ) from None


@contextmanager
def readable_context(source):
    """Stage private Factory files for root-owned COPY without changing their source."""
    if all(item.stat().st_mode & (0o001 if item.is_dir() else 0o004)
           for item in Path(source).rglob('*')):
        yield source
        return
    with temporary_build_context('pi-workspace-layer-') as temporary:
        context = shutil.copytree(source, temporary / 'context')
        for item in context.rglob('*'):
            item.chmod(0o755 if item.is_dir() or item.stat().st_mode & 0o111 else 0o644)
        yield context


def archive(source, cache=None):
    """Git uses host authentication; only git-archive output reaches the builder."""
    root = Path(cache) if cache is not None else cache_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = hashlib.sha256(source['repository'].encode()).hexdigest()[:16]
    repo = root / key
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    def git(*args, capture=False):
        return subprocess.run(['git', '-C', str(repo), *args], env=env, check=True,
                              stdout=subprocess.PIPE if capture else None)
    if not repo.exists():
        with tempfile.TemporaryDirectory(prefix='.extension-', dir=root) as temporary:
            staged = Path(temporary) / 'repository'
            staged.mkdir(mode=0o700)
            subprocess.run(['git', '-C', str(staged), 'init', '--bare', '--quiet'], env=env, check=True)
            subprocess.run(['git', '-C', str(staged), 'remote', 'add', 'origin', source['repository']],
                           env=env, check=True)
            try:
                staged.rename(repo)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
    if repo.is_symlink() or not repo.is_dir():
        raise ValueError('Extension cache must be a directory')
    remote = git('remote', 'get-url', 'origin', capture=True).stdout.decode().strip()
    if remote != source['repository']:
        raise ValueError('Extension cache origin changed')
    commit = source['commit']
    present = subprocess.run(['git', '-C', str(repo), 'cat-file', '-e', commit + '^{commit}'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not present:
        git('fetch', '--quiet', '--no-tags', '--depth=1', 'origin', commit)
    actual = git('rev-parse', commit + '^{commit}', capture=True).stdout.decode().strip()
    if actual != commit:
        raise ValueError('Extension revision did not match its lock')
    return git('archive', '--format=tar', commit, '--', *source.get('paths', []), capture=True).stdout


def unpack(blob, destination):
    destination = Path(destination)
    destination.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:') as bundle:
        for entry in bundle.getmembers():
            path = PurePosixPath(entry.name)
            if path.is_absolute() or '..' in path.parts or '.git' in path.parts or not path.parts:
                raise ValueError('Unsafe path in extension archive')
            if entry.isdir():
                continue
            if not entry.isfile():
                raise ValueError('Extension archive must contain regular files')
            target = destination.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bundle.extractfile(entry).read())
            target.chmod(0o755 if entry.mode & 0o111 else 0o644)


@contextmanager
def build_contexts(common_path, *, names=None, cache=None, fetch=archive):
    sources = read_lock(common_path)
    selected = list(sources) if names is None else list(names)
    if not selected:
        yield []
        return
    with temporary_build_context('pi-sandbox-extensions-', cache) as temp:
        args = []
        for name in selected:
            if name not in sources:
                raise ValueError('Missing extension source: ' + name)
            source = sources[name]
            print(f'Loading {name} at {source["commit"][:12]}', flush=True)
            target = temp / name
            unpack(fetch(source, cache), target)
            # Git stores file modes only. A private worker umask must not
            # make nested directories inaccessible after COPY --from.
            for directory in target.rglob('*'):
                if directory.is_dir():
                    directory.chmod(0o755)
            marker = target / 'source-commit'
            marker.write_text(source['commit'] + '\n')
            marker.chmod(0o644)
            args += ['--build-context', f'{name}={target}']
        yield args

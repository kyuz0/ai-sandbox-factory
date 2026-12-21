"""Read only the refs and trees of registered Library sources. Never check out remote files."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile

from . import registry

GIT_TIMEOUT = 25


@dataclass(frozen=True)
class Source:
    url: str
    ref: str
    commit: str
    folder: str
    tree: str
    pinned: bool = False
    permissions: bool = False

    @property
    def key(self):
        return hashlib.sha256(json.dumps(vars(self), sort_keys=True).encode()).hexdigest()


class Unavailable(Exception):
    pass


def git(*args):
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never',
               GIT_ASKPASS='/usr/bin/false', SSH_ASKPASS_REQUIRE='never',
               GIT_SSH_COMMAND='ssh -o BatchMode=yes -o ConnectTimeout=10',
               GIT_ALLOW_PROTOCOL='file:https:ssh', GIT_NO_LAZY_FETCH='1')
    # No inherited checkout or index. Terminate helpers too if a credential agent hangs.
    for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY'):
        env.pop(key, None)
    with subprocess.Popen(['git', '-c', 'protocol.ext.allow=never', *args], env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True) as process:
        try:
            out, error = process.communicate(timeout=GIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise Unavailable('timeout') from None
        if process.returncode:
            if re.search(b'authentication|permission denied|could not read username|publickey|access denied|403', error, re.I):
                raise Unavailable('auth')
            raise Unavailable('unavailable')
        return out.decode('utf-8', errors='replace')


def folder_tree(repo, commit, folder):
    spec = commit + ':' + (folder if folder != '.' else '')
    try:
        tree = git('-C', repo, 'rev-parse', '--verify', spec).strip()
        if git('-C', repo, 'cat-file', '-t', tree).strip() == 'tree':
            return tree
    except Unavailable:
        pass
    return None


def local_folder(source):
    from .sandbox import build_context_digest
    folder = Path(source.folder)
    if not Path(source.url).is_absolute() or folder.is_absolute() or '..' in folder.parts:
        raise ValueError('Invalid local source')
    if not source.tree:
        return 'unknown'
    with tempfile.TemporaryDirectory(prefix='factory-folder-check-') as directory:
        path = Path(directory) / 'snapshot'
        registry._copy_reviewed_local(Path(source.url), path, source.folder)
        current = build_context_digest(path, all_permissions=source.permissions)
        return 'current' if current == source.tree else 'available'


def resolve(source, refs):
    if not source.ref or source.ref == 'HEAD':
        return 'HEAD'
    branch = 'refs/heads/' + source.ref.removeprefix('refs/heads/').removeprefix('refs/remotes/origin/')
    if branch in refs:
        return branch
    if 'refs/tags/' + source.ref in refs:
        return None
    return branch


def probe(url, sources, previous):
    """One ref advertisement per repository, independent of the number of consumers."""
    results = {}
    pending = []
    try:
        valid = registry.source_url(url) == url
    except (OSError, ValueError):
        valid = False
    for source in sources:
        if source.pinned or source.ref.startswith('refs/tags/') or (
                re.fullmatch('[a-fA-F0-9]{7,64}', source.ref) and source.commit.startswith(source.ref.lower())):
            results[source.key] = {'state': 'pinned'}
        elif not valid:
            results[source.key] = {'state': 'unavailable'}
        elif not source.commit:
            try:
                results[source.key] = {'state': local_folder(source)}
            except (OSError, ValueError):
                results[source.key] = {'state': 'unavailable'}
        else:
            pending.append(source)
    if not pending:
        return results
    try:
        results.update(remote_refs(url, pending, previous))
    except (OSError, Unavailable) as error:
        state = str(error) if isinstance(error, Unavailable) else 'unavailable'
        results.update({item.key: {'state': state} for item in pending})
    return results


def remote_refs(url, pending, previous):
    results = {}
    names = {resolve(source, {}) for source in pending}
    names.update('refs/tags/' + source.ref for source in pending if source.ref)
    lines = git('ls-remote', '--', url, *sorted(names)).splitlines()
    refs = {name: sha for line in lines if '\t' in line for sha, name in [line.split('\t', 1)]
            if re.fullmatch('[0-9a-f]{40,64}', sha)}
    changed = {}
    for source in pending:
        branch = resolve(source, refs)
        tip = refs.get(branch)
        last = previous.get(source.key, {})
        if not branch:
            result = {'state': 'pinned'}
        elif not tip:
            result = {'state': 'missing'}
        elif tip == source.commit:
            result = {'state': 'current', 'tip': tip}
        elif last.get('tip') == tip and last.get('state') in ('current', 'available'):
            result = {'state': last['state'], 'tip': tip}
        else:
            changed[source] = branch
            continue
        results[source.key] = result
    if not changed:
        return results

    with tempfile.TemporaryDirectory(prefix='factory-trees-') as directory:
        local = Path(url).is_absolute()
        repo = url if local else directory
        if not local:
            git('init', '--bare', '--quiet', repo)
            git('-C', repo, 'fetch', '--no-tags', '--no-recurse-submodules', '--depth=1',
                '--filter=blob:none', '--', url, *sorted(set(changed.values())))
            legacy = {s.commit for s in changed if not s.tree and re.fullmatch('[0-9a-f]{40,64}', s.commit)}
            if legacy:
                try:
                    git('-C', repo, 'fetch', '--depth=1', '--filter=blob:none', '--no-tags',
                        '--no-recurse-submodules', '--', url, *sorted(legacy))
                except Unavailable:
                    pass  # Old commits may no longer be advertised after a force push.
        # A force-push between advertisement and fetch is not a deleted subfolder.
        for tip in {refs[branch] for branch in changed.values()}:
            git('-C', repo, 'cat-file', '-e', tip + '^{commit}')
        for source, branch in changed.items():
            tip = refs[branch]
            tree = folder_tree(repo, tip, source.folder)
            old = source.tree or folder_tree(repo, source.commit, source.folder)
            state = ('missing' if not tree else 'unknown' if not old else
                     'current' if old == tree else 'available')
            results[source.key] = {'state': state, 'tip': tip}
    return results

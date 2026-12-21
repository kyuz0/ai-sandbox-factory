"""Reusable, validated skill snapshots. Importing never executes skill code."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import subprocess
from urllib.parse import unquote, urlsplit

import yaml

from . import registry

def metadata(path):
    from .sandbox_options import SKILLS
    path = Path(path)
    registry.safe_tree(path)
    file = path / 'SKILL.md'
    if not file.is_file():
        raise ValueError('SKILL.md is missing')
    text = file.read_text(encoding='utf-8')
    match = re.match(r'\A---\s*\r?\n(.*?)\r?\n---(?:\r?\n|$)', text, re.S)
    if not match:
        raise ValueError('SKILL.md needs YAML frontmatter at the start')
    try:
        data = yaml.safe_load(match[1])
    except (yaml.YAMLError, RecursionError) as error:
        raise ValueError('SKILL.md has invalid YAML frontmatter') from error
    name = data.get('name') if isinstance(data, dict) else None
    description = data.get('description') if isinstance(data, dict) else None
    # Agent Skills names have a 64-character limit.
    if not isinstance(name, str) or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name) or len(name) > 64:
        raise ValueError('Skill name must use lowercase letters, digits and single hyphens (1–64 characters)')
    if name in SKILLS or name in ('goal', 'advisor'):
        raise ValueError('This skill name is reserved by a built-in feature')
    if not isinstance(description, str) or not description.strip():
        raise ValueError('SKILL.md needs a description')
    return {'name': name, 'description': ' '.join(description.split())}


def entries(base=None):
    path = (registry.root() if base is None else Path(base)) / 'skills.json'
    return json.loads(path.read_text()) if path.exists() else {}


def _write(base, values):
    registry.write_registry(base, values, filename='skills.json')


def record_revision(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def skill_source_url(source):
    if isinstance(source, str):
        url = urlsplit(source)
        if url.scheme == 'https' and url.hostname in ('github.com', 'www.github.com') and not url.username and not url.password and url.port in (None, 443):
            source = url._replace(netloc='github.com', query='', fragment='').geturl()
    return registry.source_url(source)


def resolve_source(source, ref=None):
    """Accept GitHub links copied from a folder or SKILL.md page."""
    source = skill_source_url(source)
    url = urlsplit(source)
    parts = url.path.strip('/').split('/')
    if url.scheme != 'https' or url.hostname != 'github.com' or len(parts) < 4 or parts[2] not in ('tree', 'blob'):
        return source, ref, '.'
    repository = f'https://github.com/{parts[0]}/{parts[1].removesuffix(".git")}.git'
    remainder = unquote('/'.join(parts[3:]))
    refs = registry.git('ls-remote', '--heads', '--tags', '--', repository, capture=True).stdout
    names = {line.split('\t', 1)[1].removeprefix('refs/heads/').removeprefix('refs/tags/')
             for line in refs.splitlines() if '\t' in line and not line.endswith('^{}')}
    # Longest match supports branch names containing slashes.
    matched = next((name for name in sorted(names, key=len, reverse=True)
                    if remainder == name or remainder.startswith(name + '/')), None)
    if matched is None:
        candidate = remainder.split('/', 1)[0]
        if re.fullmatch(r'[0-9a-fA-F]{7,40}', candidate):
            matched = candidate
        else:
            raise ValueError('The branch or tag in this GitHub link was not found. Copy a current folder link from GitHub.')
    folder = remainder[len(matched):].lstrip('/') or '.'
    if parts[2] == 'blob':
        if Path(folder).name != 'SKILL.md':
            raise ValueError('Choose a skill folder or a link to its SKILL.md file.')
        folder = str(Path(folder).parent)
    if Path(folder).is_absolute() or '..' in Path(folder).parts:
        raise ValueError('The skill folder must stay inside the repository.')
    if ref and ref != matched:
        raise ValueError('The revision field conflicts with the GitHub link. Clear it to use the link, or enter the same branch, tag or commit.')
    return repository, matched, folder


def discover(source, destination, ref=None, *, resolved=None, expected_source=None):
    """Fetch once into a private staging directory and report each candidate separately."""
    from .sandbox import build_context_digest, tree_digest
    source = skill_source_url(source)
    try:
        repository, revision_ref, subdir = resolved or resolve_source(source, ref)
        provenance = {}
        revision = registry.export(repository, Path(destination), revision_ref, subdir=subdir, check=False, provenance=provenance,
                                   **({'expected_source': expected_source} if expected_source is not None else {}))
    except subprocess.CalledProcessError as error:
        detail = error.stderr or error.stdout or str(error)
        if isinstance(detail, bytes):
            detail = detail.decode(errors='replace')
        raise ValueError(f'Could not fetch skills from {source} (exit {error.returncode}): {detail.strip()}. '
                         'Check the repository URL, revision and your Git access.') from error
    root = Path(destination)
    rows = []
    parents = []
    for file in sorted(root.rglob('SKILL.md'), key=lambda file: (len(file.parts), file)):
        if any(part in ('.git', 'node_modules', '__pycache__') for part in file.relative_to(root).parts):
            continue
        if any(parent in file.parents for parent in parents):
            continue
        parents.append(file.parent)
        folder = (Path(subdir) / file.parent.relative_to(root)).as_posix()
        # Only source descendants matter; the host temporary directory may itself
        # be reached through a symlink (for example /var on macOS).
        relative = file.relative_to(root)
        if any((root.joinpath(*relative.parts[:end])).is_symlink()
               for end in range(1, len(relative.parts) + 1)):
            continue
        identity_source = repository
        parsed = urlsplit(repository)
        if parsed.scheme == 'https' and parsed.hostname == 'github.com':
            identity_source = repository.rstrip('/').removesuffix('.git') + '.git'
        row = dict(id=hashlib.sha256((identity_source + '\0' + folder).encode()).hexdigest()[:24],
                   source=source, folder=folder, commit=revision or 'local', path=str(file.parent), ref=ref,
                   repository=repository, source_root=subdir, tracking_ref=revision_ref,
                   source_pinned=provenance.get('pinned', False),
                   source_tree=provenance.get('folders', {}).get(folder))
        try:
            row.update(metadata(file.parent), digest=tree_digest(file.parent),
                       context_digest=build_context_digest(file.parent, all_permissions=True))
        except (ValueError, UnicodeError, OSError) as error:
            row.update(name=folder, description='', error=str(error).replace(str(file.parent), 'skill folder'))
        rows.append(row)
    if not rows:
        raise ValueError('No SKILL.md files were found in this source')
    return sorted(rows, key=lambda row: row['folder'])


def selection_revision(row):
    return row['digest'] + ('-' + row['context_digest'] if row.get('context_digest') else '')


def import_reviewed(source, ref, expected_rows, *, expected=None, expected_root=None):
    """Fetch the reviewed commit/layout, then atomically install its selections."""
    if not expected_rows:
        raise ValueError('Select at least one valid skill from the discovery.')
    first = expected_rows[0]
    repository = first['repository']
    local_source = repository if Path(repository).is_absolute() else None
    if local_source is not None and skill_source_url(source) != local_source:
        raise ValueError('The reviewed local skill source changed directory targets. Find skills again before importing.')
    commit = first['commit']
    resolved = (repository, commit if commit != 'local' else None, first['source_root'])
    with tempfile.TemporaryDirectory(prefix='factory-reviewed-skills-') as temporary:
        rows = discover(source, Path(temporary) / 'source', ref or None, resolved=resolved,
                        **({'expected_source': local_source} if local_source is not None else {}))
        selected = []
        for reviewed in expected_rows:
            row = next((row for row in rows if row['id'] == reviewed['id']), None)
            fields = ('digest', 'name', 'commit', 'folder', 'repository', 'source_root')
            if (not row or row.get('error') or any(row.get(key) != reviewed.get(key) for key in fields)
                    or reviewed.get('context_digest') is not None and row.get('context_digest') != reviewed['context_digest']):
                raise ValueError(f'Skill {reviewed["name"]} changed after review. Find skills again before importing.')
            # Verification fetches an exact commit. Keep the originally selected branch.
            row['tracking_ref'] = reviewed.get('tracking_ref', ref)
            row['source_pinned'] = reviewed.get('source_pinned', False)
            selected.append(row)
        install(selected, **({'expected': expected} if expected is not None else {}),
                **({'expected_root': expected_root} if expected_root is not None else {}))
    return [row['id'] for row in selected]


def _snapshot_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f'Skill snapshot directory {path} must be a regular directory. Its current data was kept; repair the Library before retrying.')
    return path


def _store(source, target, digest, *, context=None):
    from .sandbox import build_context_digest, tree_digest
    context = context or build_context_digest(source, all_permissions=True)
    target = Path(target).with_name(digest + '-' + context)
    _snapshot_directory(target.parent)
    if target.is_symlink() or target.exists() and not target.is_dir():
        raise ValueError(f'Skill snapshot {target} must be a regular directory. Its current data was kept; repair the Library before retrying.')
    if target.exists():
        if tree_digest(target) != digest or build_context_digest(target, all_permissions=True) != context:
            raise ValueError('Stored skill snapshot was modified; import its source again')
        registry._sync_tree(target)
        registry._sync_directory(target.parent)
        registry._sync_directory(target.parent.parent)
        return target
    with tempfile.TemporaryDirectory(prefix='.skill-', dir=target.parent) as temp:
        staged = Path(temp) / 'skill'
        shutil.copytree(source, staged, ignore=shutil.ignore_patterns('.git', '__pycache__'))
        if tree_digest(staged) != digest or build_context_digest(staged, all_permissions=True) != context:
            raise ValueError('Skill changed during copy; validate it again')
        registry._sync_tree(staged)
        staged.rename(target)
        registry._sync_directory(target.parent)
        registry._sync_directory(target.parent.parent)
    return target


def _collect_unused(base, values):
    directory = _snapshot_directory(base / 'skills')
    used = {Path(row['path']).name for row in values.values()}
    for folder in directory.glob('*'):
        if re.fullmatch(r'[0-9a-f]{16}(?:-[0-9a-f]{64})?', folder.name) and folder.name not in used and not folder.is_symlink():
            shutil.rmtree(folder)
    registry._sync_directory(directory)


def install(rows, *, expected=None, expected_root=None):
    """Install only explicitly selected validated candidates, atomically as one list."""
    from .sandbox import build_context_digest, tree_digest
    if not rows:
        raise ValueError('Select at least one valid skill')
    if expected is not None and not isinstance(expected, dict):
        raise ValueError('Reviewed skill versions must map the selected entry IDs to their saved revisions.')
    with registry.locked(**({'expected_root': expected_root} if expected_root is not None else {})) as base:
        values = entries(base)
        if expected is not None and (set(expected) != {row['id'] for row in rows}
                or any(record_revision(values.get(key)) != revision for key, revision in expected.items())):
            raise registry.RegistryChanged('A selected Library skill changed after review. Review its current version before installing; no skill was changed.')
        for row in rows:
            source = Path(row['path'])
            info = metadata(source)
            context = build_context_digest(source, all_permissions=True)
            if (row.get('error') or tree_digest(source) != row['digest'] or info['name'] != row['name']
                    or row.get('context_digest', context) != context):
                raise ValueError('Skill changed during import; validate it again')
            target = base / 'skills' / row['digest']
            target = _store(source, target, row['digest'], context=context)
            values[row['id']] = {**row, **info, 'context_digest': context, 'path': str(target)}
        _write(base, values)
        try:
            _collect_unused(base, values)
        except (OSError, ValueError) as error:
            raise registry.RegistryUncertain(f'Library skills were saved, but unused snapshot cleanup could not finish: {error}. Inspect Library before retrying.') from error


def remove(identifier, *, expected=None, expected_root=None):
    with registry.locked(**({'expected_root': expected_root} if expected_root is not None else {})) as base:
        values = entries(base)
        if expected is not None and record_revision(values.get(identifier)) != expected:
            raise registry.RegistryChanged('This Library skill changed after review. Review its current version before removing it; no skill was removed.')
        if identifier not in values:
            raise ValueError('Skill is no longer in the library')
        _snapshot_directory(base / 'skills')
        del values[identifier]
        _write(base, values)
        try:
            _collect_unused(base, values)
        except (OSError, ValueError) as error:
            raise registry.RegistryUncertain(f'The Library skill was removed, but unused snapshot cleanup could not finish: {error}. Inspect Library before retrying.') from error


def selections(identifiers, *, base=None):
    if not isinstance(identifiers, list) or any(not isinstance(key, str) for key in identifiers):
        raise ValueError('Skills must be a list of library identifiers')
    values = entries(base)
    rows = []
    for identifier in dict.fromkeys(identifiers):
        if identifier not in values:
            raise ValueError('A selected skill is no longer in the library; choose it again')
        rows.append(values[identifier])
    names = [row['name'] for row in rows]
    if len(names) != len(set(names)):
        raise ValueError('Selected skills have the same name; choose one source for each name')
    return sorted(rows, key=lambda row: row['name'])


def snapshot(identifiers, state, existing=(), *, expected=None):
    """Copy into sandbox-owned state, preserving existing explicitly retained snapshots."""
    from .sandbox import build_context_digest, tree_digest
    if expected is not None and (not isinstance(expected,dict) or any(
            not isinstance(key,str) or not isinstance(value,str) for key,value in expected.items())):
        raise ValueError('Reviewed skill versions must map library identifiers to their digests.')
    result = list(existing)
    if not identifiers:
        return sorted(result, key=lambda row: row['name'])
    with registry.locked() as base:
        _snapshot_directory(base / 'skills')
        for row in selections(identifiers, base=base):
            if expected is not None and selection_revision(row) != expected.get(row['id']):
                raise ValueError(f"Library skill {row['name']} changed after review. Review its current version before applying.")
            previous = next((skill for skill in result if skill['name'] == row['name']), None)
            if previous:
                if previous.get('library_id') == row['id'] and selection_revision(previous) == selection_revision(row):
                    continue
                raise ValueError('Skill name is already selected in this sandbox: ' + row['name'])
            source = Path(row['path'])
            metadata(source)
            context = build_context_digest(source, all_permissions=True)
            if tree_digest(source) != row['digest'] or row.get('context_digest', context) != context:
                raise ValueError('Library skill was modified; import its source again')
            target = Path(state) / 'skills' / row['digest']
            target = _store(source, target, row['digest'], context=context)
            result.append(dict(name=row['name'], repo=row['source'], folder=row['folder'],
                               commit=row['commit'], digest=row['digest'], path=str(target),
                               library_id=row['id'], description=row['description'], portable_files=True,
                               **({'context_digest': context} if row.get('context_digest') else {})))
    return sorted(result, key=lambda row: row['name'])

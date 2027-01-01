"""Check or update the declared inputs of Factory's public container images."""
import argparse
import base64
from datetime import datetime, timezone
import gzip
import hashlib
import http.client
import io
import tomllib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory.editor_assets import WORKSPACE_PATCH, verify_archive

AGENTS = 'ai_sandbox_factory/containers/primary/agent-versions.json'
CLAUDE = 'https://downloads.claude.ai/claude-code-releases'
AGY = 'https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests'


def request(url, *, json_result=True, binary=False):
    headers = {'User-Agent': 'ai-sandbox-factory-maintenance', 'Accept': 'application/json'}
    if url.startswith('https://api.github.com/'):
        headers['Accept-Encoding'] = 'gzip'
        if os.environ.get('GITHUB_TOKEN'):
            headers['Authorization'] = 'Bearer ' + os.environ['GITHUB_TOKEN']

    def read(response):
        data = response.read()
        if 'Accept-Encoding' in headers and response.headers.get('Content-Encoding') == 'gzip':
            return gzip.decompress(data)
        return data

    try:
        # Retry a truncated GET once, discarding every byte of the first reply.
        for attempt in range(2):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
                    data = read(response)
                break
            except (http.client.IncompleteRead, EOFError):
                if attempt:
                    raise
        return data if binary else json.loads(data) if json_result else data.decode().strip()
    except urllib.error.HTTPError as error:
        try:
            detail = read(error).decode(errors='replace').strip()
        except (http.client.HTTPException, EOFError, OSError, zlib.error):
            detail = 'incomplete diagnostic body'
        secret = os.environ.get('GITHUB_TOKEN', '')
        if secret:
            detail = detail.replace(secret, '[redacted]')
        raise ValueError(f'Cannot read update metadata from {url}: HTTP {error.code} {error.reason}; '
                         f'{detail or "the upstream returned no diagnostic body"}. Retry the maintenance check.') from error
    except (OSError, ValueError, http.client.HTTPException, EOFError, zlib.error) as error:
        raise ValueError(f'Cannot read update metadata from {url}: {error}. Retry the maintenance check.') from error


def stable(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+', value):
        raise ValueError(f'Expected a stable version such as 1.2.3, received {value!r}')
    return value


def npm_version(package):
    url = 'https://registry.npmjs.org/' + urllib.parse.quote(package, safe='')
    return stable(request(url + '/latest')['version'])


def newer(candidate, current):
    stable(candidate)
    stable(current)
    if tuple(map(int, candidate.split('.'))) < tuple(map(int, current.split('.'))):
        raise ValueError(f'Selected version {current} exceeds upstream stable {candidate}; review a withdrawn or superseded release before promotion.')
    return candidate != current


def routine_update(name, row):
    if row.get('status') != 'available' or not row.get('changed'):
        return False
    if name in ('npm', 'python', 'security', 'tools', 'host', 'installers'):
        return row.get('release_advisory') is True
    if name not in ('pi', 'codex', 'claude', 'agy', 'editor'):
        return False
    old, candidate = row.get('current'), row.get('available')
    try:
        return newer(candidate, old)
    except ValueError:
        return False


class Edits:
    def __init__(self, root):
        self.root, self.files = Path(root), {}

    def read(self, name):
        return self.files.get(name, (self.root / name).read_text())

    def write(self, name, text):
        self.files[name] = text

    def json(self, name):
        return json.loads(self.read(name))

    def replace(self, name, pattern, replacement):
        text, count = re.subn(pattern, replacement, self.read(name), flags=re.MULTILINE)
        if count != 1:
            raise ValueError(f'{name}: expected one managed pin matching {pattern!r}, found {count}. Update the pin resolver.')
        self.write(name, text)

    def save(self):
        # A component is resolved in memory first. A failed resolver cannot leave
        # its version updated without the associated hashes or lockfile.
        for name, text in self.files.items():
            path = self.root / name
            temporary = path.with_name(path.name + '.maintenance-tmp')
            temporary.write_text(text)
            temporary.replace(path)


def agent(edits, name):
    pins = edits.json(AGENTS)
    old = pins[name]['version']
    if name == 'codex':
        pin = {'version': npm_version('@openai/codex')}
    elif name == 'claude':
        version = stable(request(CLAUDE + '/latest', json_result=False))
        manifest = request(f'{CLAUDE}/{version}/manifest.json')
        pin = {'version': version, 'platforms': {}}
        for arch, platform in [('amd64', 'linux-x64'), ('arm64', 'linux-arm64')]:
            checksum = manifest['platforms'][platform]['checksum']
            if not re.fullmatch('[a-f0-9]{64}', checksum):
                raise ValueError(f'Claude {version}: invalid {platform} SHA-256 {checksum!r}')
            pin['platforms'][arch] = {'url': f'{CLAUDE}/{version}/{platform}/claude', 'sha256': checksum}
    else:
        pin = {'platforms': {}}
        for arch in ('amd64', 'arm64'):
            manifest = request(f'{AGY}/linux_{arch}.json')
            version, url, checksum = stable(manifest['version']), manifest['url'], manifest['sha512']
            if (not isinstance(url, str) or not url.startswith('https://storage.googleapis.com/antigravity-public/antigravity-cli/')
                    or not re.fullmatch('[a-f0-9]{128}', checksum)):
                raise ValueError(f'Antigravity {arch}: invalid archive URL or SHA-512 in the vendor manifest')
            if pin.get('version', version) != version:
                raise ValueError('Antigravity published different stable versions for amd64 and arm64; retry after its release completes')
            pin['version'] = version
            pin['platforms'][arch] = {'url': url, 'sha512': checksum}
    latest = pin['version']
    if newer(latest, old):
        pins[name] = pin
        edits.write(AGENTS, json.dumps(pins, indent=2) + '\n')
    return {'current': old, 'available': latest, 'changed': newer(latest, old)}


def pi(edits):
    docker = 'ai_sandbox_factory/containers/dev/Dockerfile'
    version = re.search(r'^ARG PI_VERSION=(\S+)$', edits.read(docker), re.M).group(1)
    python = 'ai_sandbox_factory/sandbox.py'
    if f"PI_VERSION = '{version}'" not in edits.read(python):
        raise ValueError('Pi version differs between the common Dockerfile and sandbox.PI_VERSION; reconcile both before updating')
    latest = npm_version('@earendil-works/pi-coding-agent')
    if newer(latest, version):
        edits.replace(docker, r'^ARG PI_VERSION=\S+$', f'ARG PI_VERSION={latest}')
        edits.replace(python, r"^PI_VERSION = '[^']+'$", f"PI_VERSION = '{latest}'")
    return {'current': version, 'available': latest, 'changed': newer(latest, version)}



def archive_manifests(blob, checksum):
    if hashlib.sha256(blob).hexdigest() != checksum:
        raise ValueError('Security source archive SHA-256 differs from its selected checksum; retry the source update.')
    files = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:gz') as archive:
        for entry in archive:
            relative = entry.name.split('/', 1)[-1]
            if relative in ('package.json', 'package-lock.json', 'scripts/container-sources.json') or re.fullmatch(r'packages/[^/]+/package.json', relative):
                if not entry.isfile() or relative in files:
                    raise ValueError(f'Security source archive has an invalid or duplicate {relative}.')
                files[relative] = json.load(archive.extractfile(entry))
    for name in ('package.json', 'package-lock.json', 'scripts/container-sources.json'):
        if name not in files:
            raise ValueError(f'Security source archive is missing {name}; inspect the source update.')
    return files


PI_SDK = frozenset(f'@earendil-works/pi-{component}' for component in ('ai', 'coding-agent', 'tui', 'server'))


def only_pi_sdk_refresh(previous, candidate, comparison):
    # Treat an advanced fork revision as advisory only when GitHub reports
    # solely existing manifest/lock modifications and their direct dependency
    # changes are ordinary Pi SDK version advances. Native and runtime sources
    # must not change. Neither candidate archive nor lock is adopted here.
    files = comparison.get('files')
    if comparison.get('status') != 'ahead' or not files:
        return False
    allowed = {path for path in previous if path.endswith('package.json')} | {'package-lock.json'}
    paths = {row.get('filename') for row in files}
    if len(files) >= 300 or len(paths) != len(files) or not paths <= allowed or any(
            row.get('status') != 'modified' for row in files):
        return False
    if previous.keys() != candidate.keys() or previous['scripts/container-sources.json'] != candidate['scripts/container-sources.json']:
        return False
    edits, allowed_aliases = 0, set(PI_SDK)
    for path in sorted(allowed - {'package-lock.json'}):
        old, new = previous[path].copy(), candidate[path].copy()
        for group in ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies'):
            before, after = old.pop(group, {}), new.pop(group, {})
            if before.keys() != after.keys():
                return False
            for name, value in before.items():
                replacement = after[name]
                if value == replacement:
                    continue
                pattern = r'(npm:[^@]+@|npm:@[^@]+@)?([~^]?)([0-9]+\.[0-9]+\.[0-9]+)'
                matched = re.fullmatch(pattern, value)
                revised = re.fullmatch(pattern, replacement)
                if not matched or not revised or matched.groups()[:2] != revised.groups()[:2]:
                    return False
                actual = matched[1][4:-1] if matched[1] else name
                if actual not in PI_SDK or not newer(revised[3], matched[3]):
                    return False
                allowed_aliases.add(name)
                edits += 1
        if old != new:
            return False
    old_lock = previous['package-lock.json'].copy()
    new_lock = candidate['package-lock.json'].copy()
    old_entries, new_entries = old_lock.pop('packages'), new_lock.pop('packages')
    if old_lock != new_lock or old_entries.keys() != new_entries.keys():
        return False
    workspace_paths = {path.removesuffix('package.json').rstrip('/') for path in allowed - {'package-lock.json'}}
    for key in old_entries:
        if old_entries[key] == new_entries[key]:
            continue
        if key in workspace_paths:
            before, after = old_entries[key].copy(), new_entries[key].copy()
            path = (key + '/' if key else '') + 'package.json'
            for group in ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies'):
                if before.pop(group, {}) != previous[path].get(group, {}) or after.pop(group, {}) != candidate[path].get(group, {}):
                    return False
            if before != after:
                return False
        else:
            old, new = old_entries[key], new_entries[key]
            package = key.removeprefix('node_modules/').rsplit('/node_modules/', 1)[-1]
            if package not in allowed_aliases or not newer(new.get('version'), old.get('version')) or any(
                not isinstance(entry.get('resolved'), str) or not entry['resolved'].startswith('https://registry.npmjs.org/')
                or not entry.get('integrity') for entry in (old, new)
            ):
                return False
    return bool(edits)


def transitive_patches(previous, candidate, comparison):
    """Recognize npm patch updates without accepting any new build inputs."""
    files = comparison.get('files')
    if not files or len(files) != 1 or files[0].get('filename') != 'package-lock.json' or files[0].get('status') != 'modified':
        return []
    old, new = previous.copy(), candidate.copy()
    before, after = old.pop('package-lock.json').copy(), new.pop('package-lock.json').copy()
    old_entries, new_entries = before.pop('packages'), after.pop('packages')
    if old != new or before != after or before.get('lockfileVersion') != 3 or old_entries.keys() != new_entries.keys():
        return []
    direct = {name for path, manifest in old.items() if path.endswith('package.json')
              for group in ('dependencies', 'devDependencies', 'peerDependencies', 'optionalDependencies')
              for name in manifest.get(group, {})}
    changes = []
    for path, entry in old_entries.items():
        updated = new_entries[path]
        if entry == updated:
            continue
        match = re.fullmatch(r'node_modules/((?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*)', path)
        if not match or match[1] in direct:
            return []
        name = match[1]
        a, b = entry.copy(), updated.copy()
        start, end = stable(a.pop('version')), stable(b.pop('version'))
        if start.rsplit('.', 1)[0] != end.rsplit('.', 1)[0] or int(start.split('.')[-1]) >= int(end.split('.')[-1]):
            return []
        for record, version in ((a, start), (b, end)):
            url = f'https://registry.npmjs.org/{name}/-/{name.split("/")[-1]}-{version}.tgz'
            integrity = record.pop('integrity', '')
            if record.pop('resolved', None) != url or not re.fullmatch(r'sha512-[A-Za-z0-9+/]{86}==', integrity):
                return []
            dist = request(f'https://registry.npmjs.org/{urllib.parse.quote(name, safe="")}/{version}')['dist']
            if dist['tarball'] != url or dist['integrity'] != integrity:
                raise ValueError(f'{name} {version} does not match the npm registry archive or integrity hash.')
        if a != b:
            return []
        changes.append(f'{name} {start} → {end}')
    return changes


def require_source_compatibility(repository, commit):
    runs = request(f'https://api.github.com/repos/{repository}/actions/workflows/compat-latest.yml/runs?head_sha={commit}&per_page=100')['workflow_runs']
    # The remote status filter can omit a completed run in the exact-commit
    # listing. Check completion on the returned record itself.
    if not any(run.get('head_sha') == commit and run.get('status') == 'completed'
               and run.get('conclusion') == 'success' for run in runs):
        raise ValueError(f'{repository} {commit}: no successful compatibility workflow for this exact revision. Complete its checks before Factory consumes it.')


def security_sources(edits, *, release_check=False):
    name = 'ai_sandbox_factory/containers/dev/security/sources.json'
    sources = edits.json(name)
    old = sources['pi-packages']
    match = re.fullmatch(r'https://codeload.github.com/([\w.-]+/[\w.-]+)/tar.gz/([a-f0-9]{40})', old['url'])
    if not match or match[2] != old['commit']:
        raise ValueError(f'{name}: source URL and selected commit disagree.')
    repository = match[1]
    commit = request(f'https://api.github.com/repos/{repository}/commits/main')['sha']
    if not re.fullmatch('[a-f0-9]{40}', commit):
        raise ValueError(f'{repository}: main does not identify an immutable source commit.')
    url = f'https://codeload.github.com/{repository}/tar.gz/{commit}'
    blob = request(url, binary=True)
    checksum = hashlib.sha256(blob).hexdigest()
    files = archive_manifests(blob, old['sha256'] if commit == old['commit'] else checksum)
    previous = None
    if release_check and commit != old['commit']:
        # A refresh proposal must not hide a damaged pinned archive.
        previous = archive_manifests(request(old['url'], binary=True), old['sha256'])
    packages = {path: value for path, value in files.items() if path.endswith('package.json')}
    local = {value['name'] for value in packages.values() if 'name' in value}
    locked = files['package-lock.json']['packages']
    latest, outdated, routine = {}, [], []
    for path, package in packages.items():
        for group in ('dependencies', 'devDependencies', 'optionalDependencies'):
            for dependency, declared in package.get(group, {}).items():
                if dependency in local:
                    continue
                alias = re.fullmatch(r'npm:(.+)@([~^]?\d+\.\d+\.\d+)', declared)
                actual = alias[1] if alias else dependency
                constraint = alias[2] if alias else declared
                if not re.fullmatch(r'[~^]?\d+\.\d+\.\d+', constraint):
                    raise ValueError(f'{repository} {path}: dependency {dependency}={declared!r} has no freshness resolver; update the source maintenance script.')
                parts = Path(path).parent.parts
                candidates = ['/'.join((*parts[:length], 'node_modules', dependency)) for length in range(len(parts), -1, -1)]
                resolved = next((locked[key].get('version') for key in candidates if key in locked), None)
                if resolved is None:
                    raise ValueError(f'{repository} {path}: {dependency} has no resolved lock entry; refresh the source lock.')
                if actual not in latest:
                    latest[actual] = npm_version(actual)
                if newer(latest[actual], resolved):
                    issues = routine if release_check and actual in PI_SDK else outdated
                    issues.append(f'{actual} {resolved} → {latest[actual]} ({path})')
    build_sources = files['scripts/container-sources.json']
    runtime = files['package.json']['dependencies']['@anthropic-ai/sandbox-runtime']
    for dependency, repository_name, tag in (
        ('sandbox-runtime', 'anthropics/sandbox-runtime', 'v' + runtime),
        ('bubblewrap', 'containers/bubblewrap', request('https://api.github.com/repos/containers/bubblewrap/releases/latest')['tag_name']),
    ):
        ref = request(f'https://api.github.com/repos/{repository_name}/git/ref/tags/{tag}')['object']
        seen = set()
        while ref['type'] == 'tag':
            if ref['url'] in seen:
                raise ValueError(f'{repository_name} {tag}: cyclic release tag.')
            seen.add(ref['url'])
            ref = request(ref['url'])['object']
        expected = f'https://codeload.github.com/{repository_name}/tar.gz/{ref["sha"]}'
        if ref['type'] != 'commit' or build_sources[dependency]['url'] != expected:
            outdated.append(f'{dependency} source must match {tag}: {expected}')
    if outdated:
        raise ValueError(f'{repository} has newer dependencies or mismatched native sources despite its main revision. '
                         + '; '.join(dict.fromkeys(outdated + routine))
                         + f'. Run its dependency refresh and compatibility checks: https://github.com/{repository}/actions/workflows/compat-latest.yml. Factory left its source pin unchanged.')
    require_source_compatibility(repository, commit)
    if previous is not None:
        comparison = request(f'https://api.github.com/repos/{repository}/compare/{old["commit"]}...{commit}')
        if (comparison.get('base_commit', {}).get('sha') != old['commit'] or
                comparison.get('merge_base_commit', {}).get('sha') != old['commit'] or
                comparison.get('status') != 'ahead' or comparison.get('behind_by') != 0):
            raise ValueError(f'{repository} {old["commit"]}: cannot establish that the verified pin is an ancestor of {commit}.')
        if only_pi_sdk_refresh(previous, files, comparison):
            require_source_compatibility(repository, old['commit'])
            routine.append(f'Pi SDK-only refresh {old["commit"]} → {commit}')
        elif patches := transitive_patches(previous, files, comparison):
            require_source_compatibility(repository, old['commit'])
            routine.extend(patches)
        else:
            routine = []
    if routine:
        return {'current': old['commit'], 'available': list(dict.fromkeys(routine)),
                'changed': True, 'release_advisory': True,
                'refresh_workflow': f'https://github.com/{repository}/actions/workflows/compat-latest.yml'}
    if commit != old['commit']:
        sources['pi-packages'] = {'commit': commit, 'url': url, 'sha256': checksum}
        edits.write(name, json.dumps(sources, indent=2) + '\n')
    return {'current': old['commit'], 'available': commit, 'changed': commit != old['commit'],
            'checked_dependencies': latest, 'native_sources': build_sources}


def packaged_extension_identity(source):
    from ai_sandbox_factory.sandbox_extensions import temporary_build_context, unpack
    # Use the builder's archive implementation in a child so its Git diagnostics
    # are captured in the maintenance receipt without changing image recipes.
    try:
        archive = subprocess.run([sys.executable, '-c',
            'import json,sys; from ai_sandbox_factory.sandbox_extensions import archive; '
            'sys.stdout.buffer.write(archive(json.load(sys.stdin)))'],
            cwd=ROOT, input=json.dumps(source).encode(), capture_output=True, check=True).stdout
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or b'').decode(errors='replace').strip()
        raise ValueError(f'Cannot compare extension source {source["repository"]}@{source["commit"]} '
                         f'(exit {error.returncode}): {detail}. Retry after resolving the Git diagnostic.') from error
    with temporary_build_context('check-extension-') as temporary:
        target = temporary / 'source'
        unpack(archive, target)
        return sorted((str(path.relative_to(target)), path.stat().st_mode & 0o777,
                       hashlib.sha256(path.read_bytes()).hexdigest())
                      for path in target.rglob('*') if path.is_file())


def hermes_italian(edits):
    """Follow the latest change to the Italian Desktop pack, ignoring unrelated commits."""
    repo = 'gradia64/hermes-lang-it-full'
    source = 'locales/it.desktop.yaml'
    folder = 'ai_sandbox_factory/containers/hermes/locales'
    pack = f'{folder}/it.desktop.yaml'
    license_file = f'{folder}/LICENSE.it.desktop'
    prefix = f'Italian desktop translation from https://github.com/{repo}/tree/'
    current = edits.read(license_file).partition('\n')[0].removeprefix(prefix)
    history = request(f'https://api.github.com/repos/{repo}/commits?path={source}&per_page=1')
    latest = history[0]['sha'] if history else ''
    if not all(re.fullmatch('[a-f0-9]{40}', rev) for rev in (current, latest)):
        raise ValueError('Expected full commit IDs for the bundled and upstream Italian language pack.')
    text = request(f'https://raw.githubusercontent.com/{repo}/{latest}/{source}', binary=True).decode('utf-8')
    if not text.strip():
        raise ValueError('Empty Hermes Italian language pack.')
    changed = current != latest or edits.read(pack) != text
    if changed:
        edits.replace(license_file, '^' + re.escape(prefix + current) + '$', prefix + latest)
        edits.write(pack, text)
    return {'current': current, 'available': latest, 'changed': changed}


def extensions(edits):
    name = 'ai_sandbox_factory/containers/dev/extensions.lock.json'
    from ai_sandbox_factory.sandbox_extensions import read_lock
    read_lock(edits.root / Path(name).parent)
    lock = edits.json(name)
    changed = []
    checked = {}
    for key, entry in lock['extensions'].items():
        match = re.fullmatch(r'https://github.com/([\w.-]+/[\w.-]+?)(?:\.git)?', entry['repository'])
        if not match:
            raise ValueError(f'{key}: extension repository has no supported GitHub update resolver.')
        repository = match[1]
        latest = request(f'https://api.github.com/repos/{repository}/commits/main')['sha']
        if not isinstance(latest, str) or not re.fullmatch('[a-f0-9]{40}', latest):
            raise ValueError(f'{key}: upstream main revision {latest!r} is not a full Git commit ID; retry the source check.')
        comparison = request(f'https://api.github.com/repos/{repository}/compare/{entry["commit"]}...{latest}')
        if comparison['status'] not in ('ahead', 'identical'):
            raise ValueError(f'{key}: selected commit {entry["commit"]} is not an ancestor of main {latest}; review the fork history before updating.')
        if latest != entry['commit']:
            paths = entry.get('paths')
            if paths:
                previous = packaged_extension_identity(entry)
                available = packaged_extension_identity(dict(entry, commit=latest))
                checked[key] = {'main': latest, 'paths': paths, 'content_changed': previous != available}
                if previous == available:
                    continue
            changed.append(f'{key}: {entry["commit"]} → {latest}')
            entry['commit'] = latest
    if changed:
        edits.write(name, json.dumps(lock, indent=2) + '\n')
    return {'current': 'reviewed extension sources', 'available': changed or 'unchanged', 'changed': bool(changed),
            'checked_paths': checked}


def host_packages(edits):
    from packaging.requirements import Requirement
    from packaging.version import Version
    name = 'pyproject.toml'
    text = edits.read(name)
    dependencies = tomllib.loads(text)['project']['dependencies']
    changed, checked = [], {}
    for declared in dependencies:
        requirement = Requirement(declared)
        available = request(f'https://pypi.org/pypi/{requirement.name}/json')['info']['version']
        parsed = Version(available)
        if parsed.is_prerelease or parsed.is_devrelease:
            raise ValueError(f'{requirement.name}: PyPI latest {available} is not stable.')
        exact = next((spec.version for spec in requirement.specifier if spec.operator == '=='), None)
        checked[requirement.name] = available
        if exact and Version(available) > Version(exact):
            revised = declared.replace('==' + exact, '==' + available)
            text = text.replace('"' + declared + '"', '"' + revised + '"')
            changed.append(f'{requirement.name}: {exact} → {available}')
        elif not exact and parsed not in requirement.specifier:
            raise ValueError(f'{requirement.name}: latest stable {available} is excluded by {requirement.specifier}; test the new version and revise the constraint before claiming current.')
    if changed:
        edits.write(name, text)
    return {'current': 'Factory host dependencies', 'available': changed or 'unchanged', 'changed': bool(changed),
            'release_advisory': bool(changed), 'checked_dependencies': checked}


def npm_packages(edits, *, apply, check_lock=False):
    changed, routine = [], True
    for manifest in (edits.root / 'ai_sandbox_factory').rglob('package.json'):
        if 'node_modules' in manifest.parts:
            continue
        package = json.loads(manifest.read_text())
        if any(package.get(group) for group in ('dependencies', 'devDependencies', 'optionalDependencies')) and not manifest.with_name('package-lock.json').is_file():
            raise ValueError(f'{manifest.relative_to(edits.root)} declares dependencies without a lockfile; generate and commit its package-lock.json before maintenance.')
    for path in sorted((edits.root / 'ai_sandbox_factory').rglob('package-lock.json')):
        if 'node_modules' in path.parts:
            continue
        name = str(path.with_name('package.json').relative_to(edits.root))
        package = edits.json(name)
        modifications = []
        for group in ('dependencies', 'devDependencies', 'optionalDependencies'):
            for dependency, current in package.get(group, {}).items():
                source = re.fullmatch(r'https://github.com/([\w.-]+/[\w.-]+)/archive/([a-f0-9]{40})\.tar\.gz', current)
                if source:
                    repository, old = source.groups()
                    latest = request(f'https://api.github.com/repos/{repository}/commits/main')['sha']
                    comparison = request(f'https://api.github.com/repos/{repository}/compare/{old}...{latest}')
                    if comparison['status'] not in ('ahead', 'identical'):
                        raise ValueError(f'{dependency}: {old} is not on {repository} main {latest}; review the source history.')
                    if latest != old:
                        routine = False
                        package[group][dependency] = f'https://github.com/{repository}/archive/{latest}.tar.gz'
                        modifications.append(f'{dependency}: {old} → {latest}')
                    continue
                alias = re.fullmatch(r'npm:(.+)@([~^]?\d+\.\d+\.\d+)', current)
                actual, constraint = alias.groups() if alias else (dependency, current)
                match = re.fullmatch(r'([~^]?)(\d+\.\d+\.\d+)', constraint)
                if not match:
                    raise ValueError(f'{name}: {dependency}={current!r} has no upstream resolver; add coverage before maintenance.')
                prefix, old = match.groups()
                latest = npm_version(actual)
                if newer(latest, old):
                    package[group][dependency] = ('npm:' + actual + '@' if alias else '') + prefix + latest
                    modifications.append(f'{dependency}: {current} → {latest}')
        changed.extend(modifications)
        if apply or check_lock:
            with tempfile.TemporaryDirectory(prefix='factory-npm-lock-') as temporary:
                folder = Path(temporary)
                (folder / 'package.json').write_text(json.dumps(package, indent=2) + '\n')
                (folder / 'package-lock.json').write_text(path.read_text())
                docker = edits.read('ai_sandbox_factory/containers/dev/Dockerfile')
                compiler = re.search(r'^ARG NPM_VERSION=(\d+\.\d+\.\d+)$', docker, re.M)
                if compiler is None:
                    raise ValueError('The Pi Dockerfile has no exact NPM_VERSION; select its build compiler before resolving locks.')
                # npm 12 admits non-registry URLs only when explicitly selected.
                # Root-only preserves the reviewed, revision-pinned Git archives
                # without permitting new remote sources from transitive packages.
                remote = ' --allow-remote=root' if any(value.startswith('https://github.com/')
                    for group in ('dependencies', 'devDependencies', 'optionalDependencies')
                    for value in package.get(group, {}).values()) else ''
                after_text = compile_lock(edits, 'node', folder,
                    'mkdir /tmp/work && cd /tmp/work && cp /inputs/package*.json . && '
                    f'npm exec --yes --package=npm@{compiler[1]} -- npm update --package-lock-only '
                    '--ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org' + remote + ' '
                    '&& cp package-lock.json /outputs/package-lock.json', 'package-lock.json')
                before = json.loads(path.read_text())
                after = json.loads(after_text)
                validate_npm_lock(after, package)
                def installed(value):
                    return {name: {key: entry.get(key) for key in ('version','resolved','integrity','dependencies','optionalDependencies')}
                            for name, entry in value.get('packages', {}).items()}
                if modifications or installed(before) != installed(after):
                    previous, candidate = installed(before), installed(after)
                    for key in (previous.keys() & candidate.keys()) - {''}:
                        old_entry, new_entry = previous[key], candidate[key]
                        if old_entry != new_entry and not (
                            old_entry['version'] and new_entry['version']
                            and newer(new_entry['version'], old_entry['version'])
                            and old_entry['resolved'] and new_entry['resolved']
                            and old_entry['resolved'].startswith('https://registry.npmjs.org/')
                            and new_entry['resolved'].startswith('https://registry.npmjs.org/')
                        ):
                            routine = False
                    # A package appearing/disappearing may reflect more than
                    # a bump. Keep graph shape changes blocking.
                    if previous.keys() != candidate.keys():
                        routine = False
                    if not modifications:
                        changed.append(name + ': compatible dependency lock refreshed')
                    # The compiler returns data, never a replacement manifest.
                    edits.write(name, json.dumps(package, indent=2) + '\n')
                    edits.write(str(path.relative_to(edits.root)), after_text)
    return {'current': 'locked packages', 'available': (changed or 'unchanged') if apply or check_lock else 'compatible lock not resolved',
            'changed': bool(changed), 'release_advisory': bool(changed) and routine,
            **({'status': 'unchecked'} if not apply and not check_lock else {})}


def base_images(edits):
    changes = []
    resolved = {}
    for path in sorted((edits.root / 'ai_sandbox_factory').rglob('Dockerfile*')):
        if 'node_modules' in path.parts or '/profile-authoring/example/' in str(path):
            continue
        name = str(path.relative_to(edits.root))
        text = edits.read(name)
        stages = {name.lower() for name in re.findall(r'^FROM\s+\S+\s+AS\s+(\S+)', text, re.M | re.I)}
        def resolve(match):
            prefix, reference = match.groups()
            if reference.startswith('$') or reference.lower() in stages:
                return match.group()
            tag = reference.split('@')[0]
            if tag not in resolved:
                raw = subprocess.check_output(['skopeo', 'inspect', '--raw', 'docker://' + tag], stderr=subprocess.PIPE)
                resolved[tag] = 'sha256:' + hashlib.sha256(raw).hexdigest()
            digest = resolved[tag]
            result = tag + '@' + digest
            if result != reference:
                changes.append(f'{tag}: {digest}')
            return prefix + result
        revised = re.sub(r'^(FROM\s+)(\S+)', resolve, text, flags=re.M)
        if revised != text:
            edits.write(name, revised)
    return {'current': 'declared base tags', 'available': list(dict.fromkeys(changes)) or 'unchanged', 'changed': bool(changes)}


def refresh_os_cache(edits):
    # An independent, attempt-specific marker also covers a second update on
    # the same day or a partial update whose base registry is unavailable.
    run = os.environ.get('GITHUB_RUN_ID')
    marker = run + '-' + os.environ.get('GITHUB_RUN_ATTEMPT','1') if run else datetime.now(timezone.utc).isoformat()
    for path in (edits.root/'ai_sandbox_factory').rglob('Dockerfile*'):
        if 'node_modules' in path.parts:
            continue
        name=str(path.relative_to(edits.root))
        before=edits.read(name)
        after=re.sub(r'^ARG FACTORY_APT_REFRESH=.*$', 'ARG FACTORY_APT_REFRESH=' + marker,before,flags=re.M)
        if before != after:
            edits.write(name,after)


def verify_editor_release(version, filename, checksum):
    url = f'https://github.com/coder/code-server/releases/download/v{version}/{filename}'
    try:
        with tempfile.TemporaryDirectory(prefix='factory-editor-release-') as temporary:
            root = Path(temporary)
            path = root / filename
            with urllib.request.urlopen(url, timeout=60) as response, path.open('xb') as output:
                shutil.copyfileobj(response, output)
            verify_archive(path, checksum)

            install = root / filename.removesuffix('.tar.gz')
            workbench = install / 'lib/vscode/out/vs/code/browser/workbench'
            workbench.mkdir(parents=True)
            files = {target.relative_to(root).as_posix(): target
                     for target in (workbench / 'workbench.js', workbench / 'workbench.html')}
            with gzip.open(path, 'rb') as data, tarfile.open(fileobj=data, mode='r|') as archive:
                for member in archive:
                    target = files.get(member.name)
                    if target is None:
                        continue
                    if not member.isfile() or target.exists():
                        raise ValueError(f'{member.name} must appear once as a regular file')
                    with archive.extractfile(member) as source, target.open('xb') as output:
                        shutil.copyfileobj(source, output)
                # Tar stops at its end marker. Read through the gzip trailer to detect a truncated release.
                while data.read(1024 * 1024):
                    pass
            for member_name, target in files.items():
                if not target.is_file():
                    raise ValueError(f'missing workbench file {member_name}')

            result = subprocess.run([sys.executable, WORKSPACE_PATCH, '--check', install], capture_output=True, text=True)
            if result.returncode:
                raise ValueError(f'workspace compatibility check exited {result.returncode}: '
                                 f'{(result.stderr or result.stdout).strip()}')
    except (OSError, ValueError, EOFError, tarfile.TarError, zlib.error, http.client.HTTPException) as error:
        raise ValueError(f'Check code-server archive {filename} before retrying the editor update: {error}') from error


def editor(edits):
    name = 'ai_sandbox_factory/browser_editor.py'
    old = re.search(r"^VERSION = '([^']+)'", edits.read(name), re.M).group(1)
    release = request('https://api.github.com/repos/coder/code-server/releases/latest')
    if release.get('draft') or release.get('prerelease'):
        raise ValueError('code-server latest release is not a stable published release')
    latest = stable(release['tag_name'].removeprefix('v'))
    if newer(latest, old):
        archives = {}
        for arch, field in [('amd64', 'SHA256'), ('arm64', 'ARM64_SHA256')]:
            filename = f'code-server-{latest}-linux-{arch}.tar.gz'
            asset = next((asset for asset in release['assets'] if asset['name'] == filename), None)
            if asset is None:
                raise ValueError(f'code-server {latest}: GitHub did not publish {filename}. Check the release and retry.')
            checksum = asset.get('digest', '')
            if not isinstance(checksum, str) or not re.fullmatch('sha256:[a-f0-9]{64}', checksum):
                raise ValueError(f'code-server {latest} {arch}: GitHub did not publish the archive SHA-256')
            archives[field] = (filename, checksum.removeprefix('sha256:'))
        for filename, checksum in archives.values():
            verify_editor_release(latest, filename, checksum)
        edits.replace(name, r"^VERSION = '[^']+'$", f"VERSION = '{latest}'")
        for field, (_, checksum) in archives.items():
            edits.replace(name, rf"^{field} = '[^']+'$", f"{field} = '{checksum}'")
    return {'current': old, 'available': latest, 'changed': newer(latest, old)}


def bundled_installers(edits):
    changes = []
    for argument, package in (('NPM_VERSION','npm'),('PIP_VERSION','pip')):
        def version(value):
            if package == 'pip':
                if not isinstance(value,str) or not re.fullmatch(r'\d+\.\d+(?:\.\d+)?',value):
                    raise ValueError(f'Expected a stable pip version, received {value!r}')
                return value
            return stable(value)
        key = lambda value: tuple(map(int,value.split('.'))) + (0,) * (3-len(value.split('.')))
        files = []
        versions = set()
        for path in sorted((edits.root / 'ai_sandbox_factory').rglob('Dockerfile*')):
            if 'node_modules' in path.parts:
                continue
            name = str(path.relative_to(edits.root))
            values = re.findall(r'^ARG ' + argument + r'=(\S+)$', edits.read(name), re.M)
            if values:
                versions.update(map(version, values))
                files.append(name)
        if not files:
            continue
        if len(versions) != 1:
            raise ValueError(f'{argument} differs between managed images: {sorted(versions)}. Reconcile the shared installer version before updating.')
        old = next(iter(versions))
        latest = npm_version('npm') if package == 'npm' else version(request('https://pypi.org/pypi/pip/json')['info']['version'])
        if key(latest) > key(old):
            for name in files:
                edits.write(name, re.sub(r'^ARG ' + argument + r'=\S+$', 'ARG ' + argument + '=' + latest, edits.read(name), flags=re.M))
            changes.append(f'{package}: {old} → {latest}')
    return changes


def check_opencode_tool_ids(version):
    # Check the tagged adapter, since issue closure can precede a release.
    url = (f'https://raw.githubusercontent.com/anomalyco/opencode/v{version}/'
           'packages/ai/src/protocols/openai-chat.ts')
    source = request(url, json_result=False)
    if not re.search(r'if\(mistral\)returnid\.replace\(/\[\^a-zA-Z0-9\]/g,["\']{2}\)\.slice\(0,9\)',
                     re.sub(r'\s+', '', source)):
        raise ValueError(f'OpenCode {version} changed Mistral tool IDs. Check '
                         'https://github.com/anomalyco/opencode/issues/58323 and run tests/browser_opencode.py '
                         'without the tool-ids plugin before updating. See TESTING.md.')


def opencode_release(edits, *, apply=False):
    name = 'ai_sandbox_factory/containers/opencode/Dockerfile'
    recipe = edits.read(name)
    old = stable(re.search(r'opencode/releases/download/v([^/]+)/', recipe)[1])
    release = request('https://api.github.com/repos/anomalyco/opencode/releases/latest')
    if release.get('draft') or release.get('prerelease'):
        raise ValueError('Expected a stable OpenCode release.')
    latest = stable(release['tag_name'].removeprefix('v'))
    assets = {asset['name']: asset.get('digest') for asset in release['assets']}
    for arch in ('x64', 'arm64'):
        checksum = assets.get(f'opencode-linux-{arch}.tar.gz') or ''
        if not re.fullmatch('sha256:[a-f0-9]{64}', checksum):
            raise ValueError(f'OpenCode {latest}: missing publisher SHA-256 for {arch}')
        recipe, count = re.subn(rf'(arch={arch}; sha=)[a-f0-9]{{64}}', r'\g<1>' + checksum[7:], recipe)
        if count != 1:
            raise ValueError(f'Expected one OpenCode checksum for {arch}')
    if newer(latest, old):
        if apply and 'tool-ids.mjs' in recipe:
            check_opencode_tool_ids(latest)
        edits.write(name, recipe.replace(f'/download/v{old}/', f'/download/v{latest}/'))
        return [f'OpenCode: {old} → {latest}']
    if latest == old and recipe != edits.read(name):
        raise ValueError(f'OpenCode {old}: published archive digest changed')
    return []


def tools(edits, *, apply=False):
    changes = []
    name = 'ai_sandbox_factory/containers/primary/Dockerfile'
    old = re.search(r'mitmproxy==([\d.]+)', edits.read(name)).group(1)
    latest = stable(request('https://pypi.org/pypi/mitmproxy/json')['info']['version'])
    if newer(latest, old):
        edits.write(name, edits.read(name).replace('mitmproxy==' + old, 'mitmproxy==' + latest))
        changes.append(f'mitmproxy: {old} → {latest}')
    # The image remains in the supported AWS CLI v2 family.
    name = 'ai_sandbox_factory/containers/aws-access/client/Dockerfile'
    old = re.search(r'aws-cli:([\d.]+)', edits.read(name)).group(1)
    tags = request('https://api.github.com/repos/aws/aws-cli/tags?per_page=100')
    versions = [row['name'].removeprefix('v') for row in tags
                if re.fullmatch(r'v?2\.\d+\.\d+', row.get('name', ''))]
    if not versions:
        raise ValueError('AWS CLI did not publish a stable v2 tag in its current tag list')
    latest = max(versions, key=lambda value: tuple(map(int, value.split('.'))))
    if latest.split('.')[0] != '2':
        raise ValueError(f'AWS CLI {latest} needs a reviewed major-version change; Factory currently supports v2')
    if newer(latest, old):
        reference = 'docker.io/amazon/aws-cli:' + latest
        raw = subprocess.check_output(['skopeo', 'inspect', '--raw', 'docker://' + reference], stderr=subprocess.PIPE)
        digest = hashlib.sha256(raw).hexdigest()
        edits.replace(name, r'^(FROM )docker\.io/amazon/aws-cli:\S+',
                      r'\g<1>' + reference + '@sha256:' + digest)
        changes.append(f'AWS CLI: {old} → {latest}')
    name = 'ai_sandbox_factory/containers/dev/Dockerfile'
    old = re.search(r'version=([\d.]+); asset="fd-', edits.read(name)).group(1)
    release = request('https://api.github.com/repos/sharkdp/fd/releases/latest')
    if release.get('draft') or release.get('prerelease'):
        raise ValueError('fd latest release is not a stable published release')
    latest = stable(release['tag_name'].removeprefix('v'))
    if newer(latest, old):
        for architecture, binary in [('amd64', 'x86_64'), ('arm64', 'aarch64'), ('i386', 'i686')]:
            asset = next(asset for asset in release['assets'] if asset['name'] == f'fd-v{latest}-{binary}-unknown-linux-musl.tar.gz')
            checksum = asset.get('digest', '')
            if not re.fullmatch('sha256:[a-f0-9]{64}', checksum):
                raise ValueError(f'fd {latest}: no publisher SHA-256 for {architecture}')
            edits.replace(name, rf'({architecture}\) arch={binary}; sha=)[a-f0-9]+', r'\g<1>' + checksum.split(':')[1])
        edits.write(name, edits.read(name).replace(f'version={old}; asset="fd-', f'version={latest}; asset="fd-'))
        changes.append(f'fd: {old} → {latest}')
    changes.extend(opencode_release(edits, apply=apply))
    changes.extend(bundled_installers(edits))
    return {'current': 'explicit tool versions', 'available': changes or 'unchanged',
            'changed': bool(changes), 'release_advisory': bool(changes)}



def installer_packages(edits):
    """Resolve literal build-tool and archive pins outside package manifests."""
    changes, npm, pypi = [], {}, {}
    for path in sorted((edits.root / 'ai_sandbox_factory').rglob('Dockerfile*')):
        if 'node_modules' in path.parts:
            continue
        name = str(path.relative_to(edits.root))
        text = edits.read(name)
        for package, old in set(re.findall(r'--package=([^@\s]+)@(\d+\.\d+\.\d+)', text)):
            if package not in npm:
                npm[package] = request('https://registry.npmjs.org/' + urllib.parse.quote(package, safe='') + '/latest')
            latest = stable(npm[package]['version'])
            if newer(latest, old):
                text = text.replace('--package=' + package + '@' + old, '--package=' + package + '@' + latest)
                changes.append(f'{package}: {old} → {latest}')
        from packaging.version import Version
        for package, old in set(re.findall(r'\b([A-Za-z0-9_.-]+)==(\d+\.\d+(?:\.\d+)?)', text)):
            if package not in pypi:
                pypi[package] = request('https://pypi.org/pypi/' + package + '/json')['info']['version']
            latest = Version(pypi[package])
            if latest.is_prerelease or latest.is_devrelease or latest < Version(old):
                raise ValueError(f'{name}: {package} selected {old} differs from upstream stable {latest}; review the release before promotion.')
            if latest > Version(old):
                text = text.replace(package + '==' + old, package + '==' + str(latest))
                changes.append(f'{package}: {old} → {latest}')
        for match in list(re.finditer(r'https://registry\.npmjs\.org/((?:@[^/\s]+/)?[^/\s]+)/-/([^/\s]+)-(\d+\.\d+\.\d+)\.tgz -o (\S+)', text)):
            package, filename, old, output = match.groups()
            if filename != package.rsplit('/', 1)[-1]:
                raise ValueError(f'{name}: archive {filename} does not identify npm package {package}.')
            if package not in npm:
                npm[package] = request('https://registry.npmjs.org/' + urllib.parse.quote(package, safe='') + '/latest')
            metadata = npm[package]
            latest = stable(metadata['version'])
            if not newer(latest, old):
                continue
            distribution = metadata['dist']
            url = 'https://registry.npmjs.org/' + package + '/-/' + filename + '-' + latest + '.tgz'
            if distribution['tarball'] != url:
                raise ValueError(f'{name}: {package} distribution moved to {distribution["tarball"]!r}; review the source before promotion.')
            blob = request(url, binary=True)
            algorithm, encoded = distribution['integrity'].split('-', 1)
            if algorithm not in hashlib.algorithms_guaranteed or base64.b64encode(hashlib.new(algorithm, blob).digest()).decode() != encoded:
                raise ValueError(f'{package} {latest}: downloaded archive does not match its published integrity.')
            checksum = hashlib.sha256(blob).hexdigest()
            pattern = r"(printf '[^']+' )[a-f0-9]{64}( " + re.escape(output) + ')'
            text, count = re.subn(pattern, lambda found: found[1] + checksum + found[2], text)
            if count != 1:
                raise ValueError(f'{name}: cannot identify the single checksum for {output}; update the archive resolver.')
            text = text.replace(match[0], url + ' -o ' + output)
            changes.append(f'{package}: {old} → {latest}')
        if text != edits.read(name):
            edits.write(name, text)
    return {'current': 'recipe installer versions and verified npm archives', 'available': changes or 'unchanged',
            'changed': bool(changes), 'release_advisory': bool(changes)}


def ci_tools(edits):
    release = request('https://api.github.com/repos/aquasecurity/trivy/releases/latest')
    latest = stable(release['tag_name'].removeprefix('v'))
    setup = request('https://api.github.com/repos/aquasecurity/setup-trivy/releases/latest')
    tag = setup['tag_name']
    stable(tag.removeprefix('v'))
    ref = request(f'https://api.github.com/repos/aquasecurity/setup-trivy/git/ref/tags/{tag}')['object']
    seen = set()
    while ref['type'] == 'tag':
        if ref['url'] in seen:
            raise ValueError('setup-trivy release tag metadata is cyclic.')
        seen.add(ref['url'])
        ref = request(ref['url'])['object']
    if ref['type'] != 'commit' or not re.fullmatch('[a-f0-9]{40}', ref['sha']):
        raise ValueError('setup-trivy release tag does not resolve to an immutable commit.')
    workflows = sorted((edits.root / '.github/workflows').glob('*.yml'))
    lint_prefix = 'uses: docker://rhysd/actionlint:'
    lint_version = None
    if any(lint_prefix in edits.read(str(path.relative_to(edits.root))) for path in workflows):
        lint_version = stable(request('https://api.github.com/repos/rhysd/actionlint/releases/latest')['tag_name'].removeprefix('v'))
    changed = []
    for path in workflows:
        name = str(path.relative_to(edits.root))
        original = edits.read(name)
        revised = original
        if lint_prefix in original:
            pattern = r'(uses: docker://rhysd/actionlint:)([^\s#]+)'
            for current in re.findall(pattern, original):
                newer(lint_version, current[1])
            revised, count = re.subn(pattern, lambda match: match[1] + lint_version, revised)
            if count != original.count(lint_prefix):
                raise ValueError(f'{name}: cannot identify every actionlint version; update its version resolver.')
        pattern = r'(uses: aquasecurity/setup-trivy@)([^\n]+)\n(\s+with:\n\s+version: )v([\d.]+)'
        for current in re.finditer(pattern, original):
            newer(latest, current[4])
            selected = re.search(r'#\s*v?(\d+\.\d+\.\d+)\s*$', current[2])
            if selected is not None:
                newer(tag.removeprefix('v'), selected[1])
            elif re.match(ref['sha'] + r'(?:\s|$)', current[2].strip()) is None:
                raise ValueError(f'{name}: setup-trivy needs its selected release version beside the commit pin to check for downgrades.')
        revised, count = re.subn(pattern, lambda match: match[1] + ref['sha'] + ' # ' + tag + '\n' + match[3] + 'v' + latest, revised)
        if count != original.count('uses: aquasecurity/setup-trivy@'):
            raise ValueError(f'{name}: scanner setup format changed; update its version resolver before claiming current.')
        if revised != original:
            edits.write(name, revised)
            changed.append(name)
    available = f'Trivy {latest}, setup-trivy {tag}' + (f', actionlint {lint_version}' if lint_version else '')
    return {'current': 'CI scanner, setup action and workflow linter', 'available': available, 'changed': bool(changed)}


def lock_python_version(root):
    docker = root / 'ai_sandbox_factory/connectors/companion/Dockerfile'
    match = re.search(r'^FROM docker.io/library/python:(\d+\.\d+)-slim-', docker.read_text(), re.M)
    if not match:
        raise ValueError(f'{docker}: cannot derive the container Python version for lock compilation.')
    return match[1]


def compiler_image(edits, language):
    name = ('ai_sandbox_factory/containers/dev/Dockerfile' if language == 'node'
            else 'ai_sandbox_factory/connectors/companion/Dockerfile')
    match = re.search(r'^FROM (docker\.io/library/' + language + r':[\w.-]+@sha256:[a-f0-9]{64})(?: AS \S+)?$', edits.read(name), re.M)
    if match is None:
        raise ValueError(f'{name}: lock compilation requires its digest-pinned official {language} base image.')
    return match[1]


def compiler_output(path):
    """Accept only the regular output file, never a compiler-selected host path."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise ValueError(f'Cannot read compiler output {path.name}: {error}. Rerun the isolated lock compiler.') from error
    with os.fdopen(fd) as output:
        if not stat.S_ISREG(os.fstat(output.fileno()).st_mode):
            raise ValueError(f'Compiler output {path.name} is not a regular file; the previous lock was kept.')
        return output.read()


def compile_lock(edits, language, inputs, script, filename):
    """Run compiler code without the checkout, runner files or host credentials."""
    image = compiler_image(edits, language)
    if not shutil.which('podman'):
        raise ValueError('Dependency lock compilation requires rootless Podman to isolate compiler code from publication credentials. Install Podman and retry maintenance.')
    with tempfile.TemporaryDirectory(prefix='factory-lock-output-') as temporary:
        root = Path(temporary)
        output = root / 'output'
        output.mkdir()
        cid = root / 'compiler.cid'
        command = ['podman', 'run', '--rm', '--cidfile', str(cid), '--pull=missing',
                   '--http-proxy=false', '--userns=keep-id', '--user', f'{os.getuid()}:{os.getgid()}',
                   '--cap-drop=ALL', '--security-opt=no-new-privileges',
                   '--env', 'HOME=/tmp/compiler-home', '--env', 'NPM_CONFIG_CACHE=/tmp/npm-cache',
                   '--env', 'PIP_INDEX_URL=https://pypi.org/simple', '--env', 'PIP_EXTRA_INDEX_URL=',
                   '--env', 'PIP_CONFIG_FILE=/dev/null', '--env', 'PIP_KEYRING_PROVIDER=disabled',
                   '--volume', f'{inputs.resolve()}:/inputs:ro,Z',
                   '--volume', f'{output.resolve()}:/outputs:rw,Z',
                   '--entrypoint', '/bin/sh', image, '-ec', script]
        try:
            subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return compiler_output(output / filename)
        finally:
            if cid.exists() and cid.read_text().strip():
                cleanup = subprocess.run(['podman', 'rm', '--force', '--ignore', '--cidfile', str(cid)],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                if cleanup.returncode:
                    diagnostic = f'Could not remove the owned lock compiler container recorded in {cid} (exit {cleanup.returncode}): ' + cleanup.stderr.decode(errors='replace')
                    original = sys.exc_info()[1]
                    if original is not None:
                        diagnostic = str(original) + '\n' + (original.stderr.decode(errors='replace') if isinstance(original, subprocess.CalledProcessError) and isinstance(original.stderr, bytes) else '') + '\n' + diagnostic
                    raise ValueError(diagnostic) from original


def validate_npm_lock(lock, package):
    entries = lock.get('packages')
    if not isinstance(entries, dict) or not isinstance(entries.get(''), dict):
        raise ValueError('The npm lock compiler returned no root package graph; the previous lock was kept.')
    urls = set()
    for group in ('dependencies', 'devDependencies', 'optionalDependencies'):
        if entries[''].get(group, {}) != package.get(group, {}):
            raise ValueError(f'The npm lock compiler changed root {group}; the trusted manifest and previous lock were kept.')
        urls.update(value for value in package.get(group, {}).values() if value.startswith('https://github.com/'))
    for name, entry in entries.items():
        if not isinstance(entry, dict):
            raise ValueError(f'The npm lock entry {name!r} is not a package object.')
        resolved = entry.get('resolved', '')
        if entry.get('link') or not isinstance(resolved, str) or resolved and not (
                resolved.startswith('https://registry.npmjs.org/') or resolved in urls):
            raise ValueError(f'The npm lock entry {name!r} selects unsupported source {resolved!r}; use the declared Git archive or npm registry.')


def python_packages(edits, *, apply):
    from packaging.requirements import Requirement
    from packaging.version import Version

    def exact_resolutions(text):
        rows = {}
        for line in text.splitlines():
            if not line.strip() or line.startswith('#'):
                continue
            if line.strip().startswith('-'):
                raise ValueError(f'The Python lock contains a source or installer directive: {line!r}.')
            requirement = Requirement(line)
            pins = list(requirement.specifier)
            if requirement.url or len(pins) != 1 or pins[0].operator != '==' or '*' in pins[0].version:
                raise ValueError(f'The Python lock contains unsupported requirement {line!r}; expected an exact package pin.')
            key = (requirement.name.lower(), tuple(sorted(requirement.extras)), str(requirement.marker))
            if key in rows:
                raise ValueError(f'The Python lock contains a duplicate package pin for {requirement.name}.')
            rows[key] = Version(pins[0].version)
        return rows

    changed, routine = [], True
    for base in ('ai_sandbox_factory/containers/dev/document-requirements',
                 'ai_sandbox_factory/containers/aws-access/client/requirements'):
        with tempfile.TemporaryDirectory(prefix='factory-python-lock-') as temporary:
            inputs = Path(temporary)
            (inputs / 'requirements.in').write_text(edits.read(base + '.in'))
            resolved = compile_lock(edits, 'python', inputs,
                'mkdir /tmp/work && cd /tmp/work && python -m venv /tmp/compiler && '
                '/tmp/compiler/bin/python -m pip install --upgrade pip pip-tools && '
                '/tmp/compiler/bin/pip-compile --upgrade --strip-extras --no-header --no-annotate '
                '--no-emit-index-url --no-emit-trusted-host --output-file requirements.txt /inputs/requirements.in '
                '&& cp requirements.txt /outputs/requirements.txt', 'requirements.txt')
            before = edits.read(base + '.txt')
            after = '# Resolved build dependencies; direct requirements: ' + Path(base).name + '.in\n' + resolved
            previous, candidate = exact_resolutions(before), exact_resolutions(after)
            if previous != candidate:
                routine = routine and previous.keys() == candidate.keys() and all(
                    candidate[key] >= previous[key] and not candidate[key].is_prerelease
                    and not candidate[key].is_devrelease for key in previous)
                edits.write(base + '.txt', after)
                changed.append(base)
    return {'current': 'resolved document and AWS SDK packages', 'available': changed or 'unchanged',
            'changed': bool(changed), 'release_advisory': bool(changed) and routine}


def update(root=ROOT, *, apply=False, components=None, refresh_os=False, check_lock=False, release_check=False):
    if apply and release_check:
        raise ValueError('An advisory release check must not update pins or lockfiles.')
    all_edits = Edits(root)
    result = {}
    resolvers = {'pi': pi, **{name: (lambda edits, name=name: agent(edits, name)) for name in ('codex', 'claude', 'agy')},
                 'editor': editor, 'tools': lambda edits: tools(edits, apply=apply), 'npm': lambda edits: npm_packages(edits, apply=apply, check_lock=check_lock),
                 'python': lambda edits: python_packages(edits, apply=apply), 'bases': base_images,
                 'security': lambda edits: security_sources(edits, release_check=release_check), 'extensions': extensions,
                 'hermes-italian': hermes_italian, 'host': host_packages, 'ci-tools': ci_tools, 'installers': installer_packages}
    if apply and refresh_os:
        refresh_os_cache(all_edits)
    for name in components or resolvers:
        edits = Edits(root)
        edits.files = all_edits.files.copy()
        try:
            row = resolvers[name](edits)
            all_edits.files = edits.files
            result[name] = dict(row, status=row.get('status') or (('updated' if apply else 'available') if row['changed'] else 'current'))
        except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.CalledProcessError, tarfile.TarError) as error:
            diagnostic = str(error)
            if isinstance(error, KeyError):
                diagnostic = f'{name}: upstream metadata is missing required field {error.args[0]!r}. The component was left unchanged; inspect the vendor manifest and retry.'
            elif isinstance(error, StopIteration):
                diagnostic = f'{name}: the release is missing an expected platform archive. The component was left unchanged; inspect the published release assets and retry.'
            if isinstance(error, subprocess.CalledProcessError):
                diagnostic += '\n' + (error.stderr or b'').decode(errors='replace') if isinstance(error.stderr, bytes) else '\n' + (error.stderr or '')
            result[name] = {'status': 'failed', 'error': diagnostic, 'changed': False}
    if apply:
        all_edits.save()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scheduled', action='store_true',
                        help='Report verified release advisories without requesting a daily image build')
    parser.add_argument('--refresh-os', action='store_true', help='Invalidate the weekly OS package layers as well as updating declared dependencies')
    parser.add_argument('--require-current', action='store_true', help='Reject a release when any selected dependency is stale, unchecked or unresolved')
    parser.add_argument('--python-version', action='store_true', help='Print the selected container Python minor for dependency lock compilation')
    parser.add_argument('--apply', action='store_true', help='Write successfully resolved components; failed components remain unchanged')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--components', nargs='+', choices=('pi','codex','claude','agy','editor','tools','npm','python','bases','security','extensions','hermes-italian','host','ci-tools','installers'))
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.python_version:
        print(lock_python_version(args.root))
        return 0
    if args.output is None:
        parser.error('--output is required unless --python-version is selected')
    if args.scheduled and (args.apply or args.refresh_os or args.require_current or args.components):
        parser.error('--scheduled requires a complete read-only check')
    result = update(args.root, apply=args.apply, components=args.components, refresh_os=args.refresh_os,
                    check_lock=True, release_check=args.scheduled)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
    changes = {name for name, row in result.items() if row.get('changed')}
    if args.scheduled and changes and all(row['status'] == 'current' or routine_update(name, row)
                                          for name, row in result.items()):
        print('Routine updates for weekly maintenance: ' + ', '.join(sorted(changes)))
        changes.clear()
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as target:
            target.write('available=' + str(bool(changes)).lower() + '\n')
    return int(any(row['status'] == 'failed' or (args.require_current and row['status'] != 'current') for row in result.values()))


if __name__ == '__main__':
    raise SystemExit(main())

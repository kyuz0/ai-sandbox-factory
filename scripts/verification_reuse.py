"""Verify original PR results for unchanged test inputs."""
import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

import yaml

from factory_image_evidence import INDEX, REPOSITORY

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = '.github/workflows/checks.yml'
JOBS = {'fresh-sandbox': 'Fresh Pi and FrostPi sandbox and lifecycle',
        'prebuilt-images': 'Prebuilt images and profile lifecycle',
        'released-upgrade': 'Released image upgrade and request recovery'}
OPTIONAL_STEP = 'Sign in to Docker Hub for image pulls'
SOURCE_STEP = re.compile(r'Verification source ([0-9a-f]{40})\Z')


class HostProbeCleanupError(RuntimeError):
    """The original image-cache state could not be restored for fresh fixtures."""


def command(argv, *, root=ROOT, input=None, env=None):
    result = subprocess.run(argv, cwd=root, input=input, env=env, capture_output=True, text=True, check=False)
    if result.returncode:
        raise ValueError(f'{argv[0]} {argv[1]} exited {result.returncode}: '
                         + (result.stderr or result.stdout).strip())
    return result.stdout


def api(path, *, paginate=False):
    flags = ['--paginate', '--slurp'] if paginate else []
    return json.loads(command(['gh', 'api', path, *flags]))


def pages(path, key=None):
    result = []
    for page in api(path, paginate=True):
        rows = page[key] if key else page
        if not isinstance(rows, list):
            raise ValueError(f'GitHub {path} did not return a page of records')
        result.extend(rows)
    return result


def integer(value, label):
    if type(value) is not int or value <= 0:
        raise ValueError(f'{label} must be a positive GitHub identifier; received {value!r}')
    return value


def browser_packages():
    """Observe the public dry-run command's requested packages, including installed ones."""
    with tempfile.TemporaryDirectory(prefix='factory-browser-dependencies-') as directory:
        directory = Path(directory)
        arguments = directory / 'arguments'
        wrapper = directory / 'apt-get'
        wrapper.write_text('#!/bin/sh\n'
                           'if ! (set -C; printf "%s\\n" "$@" > "$FACTORY_BROWSER_ARGUMENTS"); then\n'
                           '  : > "$FACTORY_BROWSER_ARGUMENTS.ambiguous"; exit 1\nfi\n')
        wrapper.chmod(0o700)
        command([sys.executable, '-m', 'playwright', 'install-deps', '--dry-run', 'chromium', 'firefox'],
                env={**os.environ, 'PATH': str(directory) + os.pathsep + os.environ['PATH'],
                     'FACTORY_BROWSER_ARGUMENTS': str(arguments)})
        if arguments.with_suffix('.ambiguous').exists():
            raise ValueError('Playwright dependency dry run made an ambiguous repeated package request')
        values = arguments.read_text().splitlines()
    if values[:3] != ['install', '-s', '--no-install-recommends'] or not values[3:]:
        raise ValueError('Playwright dependency dry run did not declare its expected package request')
    if any(not re.fullmatch(r'[a-z0-9][a-z0-9+.-]*', value) for value in values[3:]):
        raise ValueError('Playwright dependency dry run returned an unexpected package name')
    return sorted(set(values[3:]))


def runtime_identity(info):
    """Exclude host paths/counters, retaining actual runtime and enforcement choices."""
    host, store = info['host'], info['store']
    security = host['security']
    if security['rootless'] is not True:
        raise ValueError('Verification requires a rootless Podman runtime')
    profile = Path(security['seccompProfilePath'])
    def tool(value):
        return {key: value[key] for key in ('package', 'version')}
    network = host['networkBackendInfo']
    return {'podman': info['version'], 'oci': {**tool(host['ociRuntime']), 'name': host['ociRuntime']['name']},
            'conmon': tool(host['conmon']),
            'slirp4netns': tool(host['slirp4netns']) if host.get('slirp4netns') else None,
            'network': {'backend': host['networkBackend'],
                **tool(network), 'dns': tool(network['dns']) if network.get('dns') else None},
            'storage': {'driver': store['graphDriverName'], 'options': store['graphOptions']},
            'cgroups': {'version': host['cgroupVersion'], 'manager': host['cgroupManager'],
                        'controllers': sorted(host['cgroupControllers'])},
            'id_mappings': {key: sorted(value, key=lambda item: tuple(sorted(item.items())))
                            for key, value in host['idMappings'].items()},
            'security': {key: security[key] for key in ('rootless', 'apparmorEnabled', 'seccompEnabled', 'selinuxEnabled', 'capabilities')},
            'seccomp_profile': sha256(profile.read_bytes()).hexdigest()}


def host_probe(root):
    """Exercise the consuming runner's actual kernel, identity mapping and mounts."""
    from build_factory_images import validate_index
    reference = validate_index(root / INDEX, roles=['gateway'])['gateway']
    presence = subprocess.run(['podman', 'image', 'exists', reference], capture_output=True, text=True, check=False)
    if presence.returncode not in (0, 1):
        raise ValueError(f'Cannot inspect host probe image {reference} (exit {presence.returncode}): {presence.stderr.strip()}')
    owned = presence.returncode == 1
    try:
        if owned:
            command(['podman', 'pull', reference])
        _run_host_probe(reference)
    finally:
        if owned:
            primary = sys.exception()
            try:
                remaining = subprocess.run(['podman', 'image', 'exists', reference],
                                           capture_output=True, text=True, check=False)
                if remaining.returncode == 0:
                    command(['podman', 'rmi', '--no-prune', reference])
                elif remaining.returncode != 1:
                    raise ValueError(f'Image inspection exited {remaining.returncode}: {remaining.stderr.strip()}')
            except Exception as error:
                raise HostProbeCleanupError(f'Cannot remove probe-owned image {reference}; '
                    f'fresh acquisition checks must not continue with its cache: {error}'
                    + (f'; original probe error: {primary}' if primary else '')) from error


def _run_host_probe(reference):
    with tempfile.TemporaryDirectory(prefix='factory-verification-host-') as directory:
        directory = Path(directory)
        readonly, writable = directory / 'readonly', directory / 'writable'
        readonly.mkdir()
        writable.mkdir()
        (readonly / 'value').write_text('preserved\n')
        command(['podman', 'run', '--rm', '--pull=never', '--network=private', '--userns=keep-id',
                 '--user', f'{os.getuid()}:{os.getgid()}', '--cap-drop=all',
                 '--security-opt=no-new-privileges', '--security-opt=label=disable',
                 '--volume', f'{readonly}:/probe-ro:ro', '--volume', f'{writable}:/probe-rw:rw',
                 '--entrypoint', '/bin/sh', reference, '-euc',
                 'test "$(id -u)" = "$1"; test "$1" != 0; '
                 'test "$(cat /probe-ro/value)" = preserved; '
                 'if (printf changed > /probe-ro/value) 2>/dev/null; then exit 1; fi; '
                 'printf captured > /probe-rw/result', 'probe', str(os.getuid())])
        if (readonly / 'value').read_text() != 'preserved\n' or (writable / 'result').read_text() != 'captured':
            raise ValueError('Rootless host probe did not preserve the read-only mount and publish its writable result')
        if (writable / 'result').stat().st_uid != os.getuid():
            raise ValueError('Rootless host probe returned a file with the wrong mapped owner')


def environment(environ, *, policy_root=Path('/proc/sys')):
    """Measure installed host inputs without recording paths, tokens or sign-ins."""
    image = {key: environ.get(key) for key in ('ImageOS', 'ImageVersion', 'RUNNER_ARCH')}
    if not all(isinstance(value, str) and value for value in image.values()):
        raise ValueError('GitHub runner image identity is missing; a matching host cannot be proved')
    browser_path = Path(environ.get('PLAYWRIGHT_BROWSERS_PATH') or Path.home() / '.cache/ms-playwright')
    policies = {}
    for name in ('kernel/unprivileged_userns_clone', 'kernel/apparmor_restrict_unprivileged_userns',
                 'user/max_user_namespaces'):
        path = policy_root / name
        policies[name] = path.read_text().strip() if path.exists() else None
    # Direct-reference URLs can contain credentials. Store their fingerprint,
    # rather than putting pip's literal output in a public artifact.
    packages = command([sys.executable, '-m', 'pip', 'freeze', '--all', '--exclude-editable'])
    python = {'runner': image, 'python': command([sys.executable, '-VV']).strip(),
              'python_packages': sha256('\n'.join(sorted(packages.splitlines())).encode()).hexdigest()}
    if environ.get('GITHUB_JOB') == 'python':
        return python
    browsers = sorted(path.name for path in browser_path.iterdir()
                      if path.is_dir() and not path.name.startswith('.')) if browser_path.is_dir() else []
    browser_job = environ.get('GITHUB_JOB') in ('fresh-sandbox', 'released-upgrade')
    if browser_job and not all(any(name.startswith(prefix) for name in browsers) for prefix in ('chromium-', 'firefox-')):
        raise ValueError('Browser verification requires installed Chromium and Firefox revisions')
    requested = ['podman', 'socat', 'passt'] + (browser_packages() if browser_job else [])
    selected = command(['dpkg-query', '-W', '-f=${binary:Package}=${Version} ${db:Status-Status}\n', *sorted(set(requested))])
    if any(not line.endswith(' installed') for line in selected.splitlines()) or not selected.strip():
        raise ValueError('A requested host runtime package is not installed: ' + selected.strip())
    info = json.loads(command(['podman', 'info', '--format=json']))
    if int(policies['user/max_user_namespaces'] or '0') <= 0:
        raise ValueError('Rootless verification requires a positive user namespace capacity')
    return {**python,
            'runtime_packages': sorted(selected.splitlines()), 'container_runtime': runtime_identity(info),
            'pasta': command(['pasta', '--version']).strip() if shutil.which('pasta') else None,
            'browsers': browsers if browser_job else [],
            'user_namespaces': {key: value for key, value in policies.items() if key != 'user/max_user_namespaces'},
            'observations': {'kernel': command(['uname', '-r']).strip(), 'user_namespaces': policies,
                'system_packages': sorted(command(['dpkg-query', '-W', '-f=${binary:Package}=${Version}\n']).splitlines())}}


def original_job(jobs, name, run_id, attempt, head):
    matches = [job for job in jobs if job.get('name') == name]
    if len(matches) != 1:
        raise ValueError(f'Attempt {attempt} must contain one {name!r} job; found {len(matches)}')
    job = matches[0]
    if (job.get('run_id'), job.get('run_attempt'), job.get('head_sha')) != (run_id, attempt, head):
        raise ValueError(f'{name}: job provenance does not match run {run_id}, attempt {attempt}, head {head}')
    if job.get('status') != 'completed' or job.get('conclusion') != 'success':
        raise ValueError(f'{name}: original job is {job.get("status")}/{job.get("conclusion")}, not successful')
    integer(job.get('id'), 'Job ID')
    return job


def snapshot(root, job, environ):
    commit = command(['git', 'rev-parse', 'HEAD'], root=root).strip()
    if commit != environ.get('GITHUB_SHA'):
        raise ValueError(f'Checked-out source {commit} does not match GitHub source {environ.get("GITHUB_SHA")}')
    try:
        command(['git', 'diff', '--quiet', 'HEAD', '--'], root=root)
    except ValueError as error:
        raise ValueError('Tracked source differs from the checked-out commit; no original proof can be issued') from error
    index = json.loads((root / INDEX).read_bytes())
    if index.get('version') != 1 or not isinstance(index.get('images'), dict) or not index['images']:
        raise ValueError('The committed image index is empty or malformed; run the container checks')
    if environ.get('GITHUB_JOB') != job:
        raise ValueError(f'Job {environ.get("GITHUB_JOB")!r} cannot issue proof for {job!r}')
    matrix = {}
    if job == 'python':
        lane = environ.get('PYTHON_LANE', '')
        if not re.fullmatch(r'(minimum|latest)-[1-9][0-9]*', lane):
            raise ValueError('Missing Python runtime or test group')
        matrix['lane'] = lane
    return {**matrix, 'format': 2, 'repository': environ.get('GITHUB_REPOSITORY'), 'job': job,
            'run_id': integer(int(environ['GITHUB_RUN_ID']), 'Run ID'),
            'run_attempt': integer(int(environ['GITHUB_RUN_ATTEMPT']), 'Run attempt'),
            'workflow_ref': environ.get('GITHUB_WORKFLOW_REF'),
            'commit': commit, 'tree': command(['git', 'rev-parse', 'HEAD^{tree}'], root=root).strip(),
            'raw_commit': command(['git', 'cat-file', 'commit', commit], root=root),
            'mode': 'candidate' if environ.get('VERIFICATION_SOURCE_REF') or environ.get('CANDIDATE_INDEX_FILE') else 'ordinary',
            'image_index': sha256((root / INDEX).read_bytes()).hexdigest(),
            'environment': environment(environ), 'reused': False, 'sealed': False}


def receipt_limit():
    """Budget optional proof parsing against this worker's available memory."""
    memory = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    available = int(memory['MemAvailable'].split()[0]) * 1024
    # Pessimistically charge each input character for a dictionary, its first
    # entry/key, a parent list, raw bytes and a widest Unicode character. Actual
    # receipts need far fewer objects. This is a resource bound, not a limit on
    # source commits or user data: oversized optional proof runs fresh checks.
    per_character = sum(sys.getsizeof(value) for value in ({}, {'': None}, '', [])) + 1 + 4
    return available // per_character


def download(artifact):
    identifier = integer(artifact.get('id'), 'Artifact ID')
    limit = receipt_limit()
    size = integer(artifact.get('size_in_bytes'), 'Artifact size')
    if size > limit:
        raise ValueError(f'Verification artifact {identifier} needs {size} bytes; proof parsing budget is {limit} bytes on this worker')
    result = subprocess.run(['gh', 'api', '--allow-escape-sequences',
                             f'repos/{REPOSITORY}/actions/artifacts/{identifier}/zip'],
                            capture_output=True, check=False)
    if result.returncode:
        raise ValueError(f'Cannot download verification artifact {identifier} (exit {result.returncode}): '
                         + result.stderr.decode(errors='replace').strip())
    if artifact.get('digest') != 'sha256:' + sha256(result.stdout).hexdigest():
        raise ValueError(f'Verification artifact {identifier} does not match its GitHub digest')
    if len(result.stdout) > limit:
        raise ValueError(f'Verification artifact {identifier} exceeds this worker\'s proof parsing budget')
    with zipfile.ZipFile(io.BytesIO(result.stdout)) as archive:
        if archive.namelist() != ['receipt.json']:
            raise ValueError(f'Verification artifact {identifier} must contain only receipt.json')
        if archive.getinfo('receipt.json').file_size > limit:
            raise ValueError(f'Expanded verification receipt {identifier} exceeds this worker\'s proof parsing budget')
        return json.loads(archive.read('receipt.json'))


def original_execution(jobs, source, head, name, receipt_attempt):
    """Trace a carried job through failed-only retries of this same workflow run."""
    run_id, latest = source['id'], source['run_attempt']
    original_job(jobs, 'test', run_id, latest, head)
    preflight = 'Release dependency preflight'
    pair = [original_job(jobs, key, run_id, latest, head) for key in (preflight, name)]
    for attempt in range(latest - 1, receipt_attempt - 1, -1):
        # GitHub assigns new job IDs even to carried successes. A re-execution
        # or an incomplete history must never inherit an older receipt.
        previous = pages(f'repos/{REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100', 'jobs')
        for index, carried in enumerate(pair):
            job = original_job(previous, carried['name'], run_id, attempt, head)
            integer(job.get('runner_id'), 'Original runner ID')
            for field in ('runner_id', 'started_at', 'completed_at', 'steps'):
                if not job.get(field) or job[field] != carried.get(field):
                    raise ValueError(f'{job["name"]}: {field} differs across attempts {attempt} and {attempt + 1}')
            pair[index] = job
    return pair


def verify_receipt(receipt, current, source, pull, jobs, *, root, receipt_attempt):
    if not isinstance(receipt, dict):
        raise ValueError('Verification receipt must be a JSON object')
    run_id = integer(source['id'], 'Run ID')
    for key, expected in (('format', 2), ('repository', REPOSITORY), ('job', current['job']),
                          ('run_id', run_id), ('run_attempt', receipt_attempt), ('reused', False), ('sealed', True),
                          ('mode', 'ordinary'), ('tree', current['tree']),
                          ('image_index', current['image_index']),
                          ('lane', current['lane']) if current['job'] == 'python' else ('host_probe', True)):
        if type(receipt.get(key)) is not type(expected) or receipt.get(key) != expected:
            raise ValueError(f'Original verification {key} differs from the current checked inputs')
    previous, present = receipt.get('environment'), current['environment']
    if not isinstance(previous, dict):
        raise ValueError('Original verification environment is missing')
    differences = [f'{key}: original={previous.get(key)!r}, current={present.get(key)!r}'
                   for key in sorted(set(previous) | set(present)) if key != 'observations' and previous.get(key) != present.get(key)]
    if differences:
        raise ValueError('Original verification environment differs: ' + '; '.join(differences))
    expected_ref = f'{REPOSITORY}/{WORKFLOW}@refs/pull/{pull["number"]}/merge'
    if receipt.get('workflow_ref') != expected_ref:
        raise ValueError('Original verification did not check the ordinary PR merge reference')
    head = pull['head']['sha']
    if current['job'] == 'python':
        runtime, group = current['lane'].split('-')
        label = f'Python tests ({runtime}, group {group})'
    else:
        label = JOBS[current['job']]
    preflight, job = original_execution(jobs, source, head, label, receipt_attempt)
    markers = [SOURCE_STEP.fullmatch(step.get('name', '')) for step in preflight.get('steps', [])
               if step.get('status') == 'completed' and step.get('conclusion') == 'success']
    commits = [match[1] for match in markers if match]
    if commits != [receipt.get('commit')]:
        raise ValueError('Receipt source does not match the GitHub-evaluated PR source step')
    raw = receipt.get('raw_commit')
    if not isinstance(raw, str) or command(['git', 'hash-object', '-t', 'commit', '--stdin'], root=root, input=raw).strip() != commits[0]:
        raise ValueError('Receipt Git commit object does not hash to the tested PR source')
    headers = raw.split('\n\n', 1)[0].splitlines()
    trees = [line.removeprefix('tree ') for line in headers if line.startswith('tree ')]
    parents = [line.removeprefix('parent ') for line in headers if line.startswith('parent ')]
    if trees != [current['tree']] or len(parents) != 2 or parents[1] != head:
        raise ValueError('Tested source must be the merged PR head on the identical complete tree')
    command(['git', 'merge-base', '--is-ancestor', parents[0], current['commit']], root=root)
    workflow = yaml.safe_load((root / WORKFLOW).read_text())
    required = [step['name'] for step in workflow['jobs'][current['job']]['steps']
                if 'run' in step and step.get('name') != OPTIONAL_STEP]
    if not required:
        raise ValueError(f'{job["name"]} has no required functional run steps to verify')
    for name in required:
        matches = [step for step in job.get('steps', []) if step.get('name') == name]
        if len(matches) != 1 or matches[0].get('status') != 'completed' or matches[0].get('conclusion') != 'success':
            raise ValueError(f'Original {job["name"]} did not successfully execute required step {name!r}')
    return job


def same_source(source, workflow_id, head):
    return (source.get('repository', {}).get('full_name') == REPOSITORY
            and source.get('head_repository', {}).get('full_name') == REPOSITORY
            and source.get('path') == WORKFLOW and source.get('workflow_id') == workflow_id
            and source.get('event') == 'pull_request' and source.get('head_sha') == head
            and source.get('status') == 'completed' and source.get('conclusion') == 'success')


# Only the manager dashboard and its dedicated tests. The released-upgrade
# fixtures also run the terminal dashboard, so they need an unchanged TUI.
DASHBOARD = {
    'ai_sandbox_factory/web_ui/src/' + name for name in
    ('ApplicationUpdate.tsx', 'App.tsx', 'FactoryUpdates.css', 'style.css')
} | {
    'ai_sandbox_factory/manager_assets/index.html', 'ai_sandbox_factory/manager_assets/.vite/manifest.json',
    'docs/usage.md', 'docs/web-ui-design.md', 'docs/web-manager.md',
    'tests/browser_manager_container_updates.py', 'tests/browser_manager_layout.py',
    'tests/test_container_updates_ui.py',
}


def dashboard_only(root, base, commit, job):
    if job not in JOBS:
        return False
    diff = command(['git', 'diff', '--raw', '--no-renames', '-z', base, commit, '--'], root=root)
    fields = diff.split('\0')
    if not diff or fields.pop() or len(fields) % 2:
        return False
    for meta, path in zip(fields[::2], fields[1::2]):
        old, new, _, _, status = meta.split()
        if (old, new, status) not in {(':100644', '100644', 'M'), (':100644', '000000', 'D'),
                                     (':000000', '100644', 'A')}:
            return False
        if path in DASHBOARD or re.fullmatch(r'ai_sandbox_factory/manager_assets/assets/index-[\w-]+\.(js|css)', path):
            continue
        if path == 'ai_sandbox_factory/sandbox_tui.py' and job != 'released-upgrade':
            continue
        return False
    return True


def dashboard_base(root, commit, job):
    """Use only the preceding merge, crossing at most one generated version bump."""
    parents = command(['git', 'show', '-s', '--format=%P', commit], root=root).split()
    if len(parents) != 2 or not dashboard_only(root, parents[0], commit, job):
        return None
    base = parents[0]
    prior = command(['git', 'show', '-s', '--format=%P', base], root=root).split()
    if len(prior) == 1 and command(['git', 'diff', '--name-only', prior[0], base], root=root) == 'pyproject.toml\n':
        # The release workflow writes only the package version after CI.
        patch = command(['git', 'diff', '-U0', prior[0], base, '--', 'pyproject.toml'], root=root).splitlines()
        if len(patch) != 7 or not re.fullmatch(r'-version = "[0-9.]+"', patch[-2]):
            return None
        tag = command(['git', 'describe', '--tags', '--exact-match', '--match', 'v[0-9]*', base], root=root).strip()
        if not re.fullmatch(r'v[0-9.]+', tag) or patch[-1] != f'+version = "{tag[1:]}"':
            return None
        base = prior[0]
    return base


def decide(current, environ, *, root=ROOT):
    """Return original run provenance, or an explanation requiring fresh tests."""
    event, ref = environ.get('GITHUB_EVENT_NAME'), environ.get('GITHUB_REF', '')
    pr = event == 'pull_request' and re.fullmatch(r'refs/pull/[0-9]+/merge', ref)
    if (not (pr or (event == 'push' and ref == 'refs/heads/main'))
            or current['repository'] != REPOSITORY or current['workflow_ref'] != f'{REPOSITORY}/{WORKFLOW}@{ref}'
            or current['mode'] != 'ordinary'):
        return None, 'Only ordinary PRs and main pushes can reuse checks'
    if current['job'] != 'python' and current.get('host_probe') is not True:
        return None, 'The current runner has not passed its rootless container and mount probe'
    commit = current['commit']
    head_sha = commit
    if pr:
        if environ.get('GITHUB_BASE_REF') != 'main':
            return None, 'Only PRs targeting main can reuse checks'
        head_sha = command(['git', 'rev-parse', commit + '^2'], root=root).strip()
    base = dashboard_base(root, commit, current['job'])
    if pr and not base:
        return None, 'Run the original checks for this PR'
    if base:
        # Keep the actual checkout in the diagnostic record. Validate the
        # original receipt against the entire base tree, never a partial hash.
        current = {**current, 'commit': base, 'tree': command(['git', 'rev-parse', base + '^{tree}'], root=root).strip()}
    prefix = f'repos/{REPOSITORY}'
    pulls = [pull for pull in pages(f'{prefix}/commits/{current["commit"]}/pulls?per_page=100')
             if pull.get('merged_at') and pull.get('merge_commit_sha') == current['commit']
             and pull.get('base', {}).get('ref') == 'main'
             and (pull.get('base', {}).get('repo') or {}).get('full_name') == REPOSITORY
             and (pull.get('head', {}).get('repo') or {}).get('full_name') == REPOSITORY]
    if len(pulls) != 1:
        return None, f'Main source must identify one merged same-repository PR; found {len(pulls)}'
    pull = pulls[0]
    integer(pull.get('number'), 'PR number')
    workflow_id = integer(api(f'{prefix}/actions/workflows/checks.yml')['id'], 'Workflow ID')
    consumer = api(f'{prefix}/actions/runs/{current["run_id"]}')
    if (consumer.get('path') != WORKFLOW or consumer.get('workflow_id') != workflow_id
            or consumer.get('id') != current['run_id'] or consumer.get('run_attempt') != current['run_attempt']
            or consumer.get('event') != event or consumer.get('head_sha') != head_sha
            or (pr and (consumer.get('head_repository') or {}).get('full_name') != REPOSITORY)
            or (consumer.get('repository') or {}).get('full_name') != REPOSITORY):
        return None, 'Only the direct checks workflow on the current source may reuse verification'
    head = pull['head']['sha']
    source_runs = f'{prefix}/actions/workflows/{workflow_id}/runs?event=pull_request&head_sha={head}&per_page=100'
    candidates = pages(source_runs, 'workflow_runs')
    reason = 'No successful original PR verification matches this source and host'
    # A newer failed/pending run must never be hidden by an older green run.
    latest_run = max(candidates, key=lambda row: integer(row.get('run_number'), 'Workflow run number')) if candidates else None
    for candidate in [latest_run] if latest_run else []:
        try:
            run_id = integer(candidate.get('id'), 'Run ID')
            source = api(f'{prefix}/actions/runs/{run_id}')
            if (not same_source(source, workflow_id, head) or source.get('id') != run_id
                    or source.get('run_number') != candidate.get('run_number')):
                return None, f'Latest PR run {run_id} is not a completed successful original checks run'
            attempt = integer(source.get('run_attempt'), 'Run attempt')
            jobs = pages(f'{prefix}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100', 'jobs')
            artifacts = pages(f'{prefix}/actions/runs/{run_id}/artifacts?per_page=100', 'artifacts')
            # Select the newest receipt name before checking validity. Never
            # fall back past a broken, expired or ambiguous newer receipt.
            names = {artifact.get('name') for artifact in artifacts}
            lane = current.get('lane')
            prefix_name = f'verification-{current["job"]}-' + (f'{lane}-' if lane else '')
            receipt_attempt = next((n for n in range(attempt, 0, -1) if f'{prefix_name}{n}' in names), attempt)
            name = f'{prefix_name}{receipt_attempt}'
            matches = [artifact for artifact in artifacts if artifact.get('name') == name]
            if (len(matches) != 1 or matches[0].get('expired') is not False
                    or matches[0].get('workflow_run', {}).get('id') != run_id
                    or matches[0].get('workflow_run', {}).get('head_sha') != head):
                raise ValueError(f'Run {run_id} attempt {attempt} has no unique retained {name!r} receipt')
            receipt = download(matches[0])
            job = verify_receipt(receipt, current, source, pull, jobs, root=root, receipt_attempt=receipt_attempt)
            latest = api(f'{prefix}/actions/runs/{run_id}')
            if (not same_source(latest, workflow_id, head) or latest.get('run_attempt') != attempt
                    or latest.get('id') != run_id or latest.get('run_number') != source.get('run_number')):
                raise ValueError(f'Run {run_id} changed attempt or outcome while its proof was checked')
            final_runs = pages(source_runs, 'workflow_runs')
            final_source = max(final_runs, key=lambda row: integer(row.get('run_number'), 'Workflow run number')) if final_runs else {}
            if (final_source.get('id') != run_id or final_source.get('run_attempt') != attempt
                    or not same_source(final_source, workflow_id, head)):
                raise ValueError('A newer PR run appeared while original verification was being checked')
            return {'run_id': run_id, 'attempt': receipt_attempt, 'job_id': job['id'], 'pr': pull['number']}, ''
        except (KeyError, TypeError, ValueError, OSError, zipfile.BadZipFile) as error:
            reason = f'Original verification could not be reused: {error}'
    return None, reason


def write_receipt(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Only successful PR jobs upload this file. A partial write never becomes
    # the next run's complete receipt.
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as target:
        temporary = Path(target.name)
        try:
            json.dump(value, target, sort_keys=True)
            target.write('\n')
            target.flush()
            os.fsync(target.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def redacted(message, environ):
    for key in ('GITHUB_TOKEN', 'GH_TOKEN'):
        if environ.get(key):
            message = message.replace(environ[key], '[redacted]')
    return message


def emit(message, environ):
    message = redacted(message, environ)
    print(message, flush=True)
    if environ.get('GITHUB_STEP_SUMMARY'):
        with open(environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            summary.write(message + '\n')


def retain_failure(path, current, reason, environ):
    try:
        write_receipt(path, {**(current or {}), 'error': redacted(reason, environ)})
    except Exception as error:
        emit(f'Cannot retain optional verification diagnostics: {error}', environ)


def seal(path, current, environ):
    if environ.get('GITHUB_EVENT_NAME') != 'pull_request' or current['mode'] != 'ordinary':
        raise ValueError('Only an original ordinary PR execution may seal a verification receipt')
    previous = json.loads(path.read_text())
    previous['sealed'] = False
    if previous != current:
        raise ValueError('Source or measured host inputs changed during the functional checks')
    write_receipt(path, {**current, 'sealed': True})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', choices=[*JOBS, 'python'], required=True)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--seal', action='store_true', help='Confirm original inputs again after successful functional steps')
    args = parser.parse_args(argv)
    environ = dict(os.environ)
    label = JOBS.get(args.job, 'Python ' + environ.get('PYTHON_LANE', ''))
    if args.seal:
        try:
            if args.job != 'python':
                host_probe(ROOT)
            current = snapshot(ROOT, args.job, environ)
            if args.job != 'python':
                current['host_probe'] = True
            seal(args.receipt, current, environ)
            message = f'{label}: original verification receipt sealed after successful functional checks'
        except HostProbeCleanupError as error:
            args.receipt.unlink(missing_ok=True)
            emit(str(error), environ)
            return 1
        except Exception as error:
            args.receipt.unlink(missing_ok=True)
            message = f'{label}: no reusable receipt was sealed: {error}'
        emit(message, environ)
        return 0
    reused, reason, current = None, '', None
    inputs_path = args.receipt.with_name('inputs.json')
    try:
        args.receipt.unlink(missing_ok=True)
        inputs_path.unlink(missing_ok=True)
        current = snapshot(ROOT, args.job, environ)
        write_receipt(args.receipt.with_name('inputs.json'), current)
        if args.job != 'python' and current['mode'] == 'ordinary' and environ.get('GITHUB_EVENT_NAME') in ('pull_request', 'push'):
            host_probe(ROOT)
            current = snapshot(ROOT, args.job, environ)
            current['host_probe'] = True
            write_receipt(args.receipt.with_name('inputs.json'), current)
        reused, reason = decide(current, environ, root=ROOT)
        write_receipt(inputs_path, {**current, 'reused': bool(reused), 'reason': redacted(reason, environ)})
        if not reused and environ.get('GITHUB_EVENT_NAME') == 'pull_request' and current['mode'] == 'ordinary':
            write_receipt(args.receipt, current)
    except HostProbeCleanupError as error:
        retain_failure(inputs_path, current, str(error), environ)
        emit(str(error), environ)
        return 1
    except Exception as error:
        # This is optional verification reuse, never the functional test runner.
        # Any lookup/parser/environment problem must leave the real tests on.
        reason = f'Cannot establish reusable verification: {error}'
        retain_failure(inputs_path, current, reason, environ)
    decision = 'true' if reused else 'false'
    if environ.get('GITHUB_OUTPUT'):
        with open(environ['GITHUB_OUTPUT'], 'a') as output:
            output.write('reused=' + decision + '\n')
    if reused:
        url = f'https://github.com/{REPOSITORY}/actions/runs/{reused["run_id"]}/job/{reused["job_id"]}'
        message = f'{label}: reused original PR #{reused["pr"]} verification, attempt {reused["attempt"]}: {url}'
    else:
        message = f'{label}: running fresh checks. {reason}'
    emit(message, environ)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""Read exact-role build and scan records from promoted Factory evidence."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from check_image_scan import INFORMATIONAL_ROLES

REPOSITORY = 'kyuz0/ai-sandbox-factory'
INDEX = 'ai_sandbox_factory/images.lock.json'
REPORT = '.github/image-maintenance.json'
ARCHIVE = 'factory-image-evidence.tar.gz'
SUFFIXES = ('-inventory.json', '.cdx.json', '-scan.json', '-review.json')


def read_object(path):
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError) as error:
        raise ValueError(f'Cannot read {path}: {error}') from error
    if not isinstance(value, dict):
        raise ValueError(f'{path}: expected a JSON object')
    return value


def index_roles(value, path=INDEX):
    """Read role identities without importing Factory or permitting partial tags."""
    if (not isinstance(value, dict) or value.get('version') != 1 or
            not isinstance(value.get('images'), dict) or not value['images']):
        raise ValueError(f'{path}: expected a nonempty version 1 Factory image index')
    expected = {}
    pattern = re.escape('docker.io/' + REPOSITORY + '-') + r'([a-z-]+)@sha256:[a-f0-9]{64}'
    for recipe, platforms in value['images'].items():
        if not isinstance(platforms, dict) or 'linux/amd64' not in platforms:
            raise ValueError(f'{path}: expected one linux/amd64 digest per Factory role for {recipe}')
        roles = set()
        for reference in platforms.values():
            match = re.fullmatch(pattern, reference) if isinstance(reference, str) else None
            if not match:
                raise ValueError(f'{path}: invalid Factory image reference {reference!r} for {recipe}')
            roles.add(match[1])
        if len(set(platforms.values())) != 1:
            raise ValueError(f'{path}: expected one released manifest per Factory role for {recipe}')
        if len(roles) != 1 or next(iter(roles)) in expected:
            raise ValueError(f'{path}: expected one linux/amd64 digest per Factory role for {recipe}')
        expected[next(iter(roles))] = (recipe, platforms['linux/amd64'])
    return expected


def role_evidence(inventory, record, role, recipe, reference, *, fresh=False):
    """Validate the original build identity and the files belonging to this role."""
    sbom_path, scan_path, review_path = [inventory.with_name(role + suffix) for suffix in SUFFIXES[1:]]
    rows = record.get('images')
    row = rows.get(role) if isinstance(rows, dict) else None
    source = record.get('source_commit')
    if not isinstance(source, str) or not re.fullmatch('[0-9a-f]{40}', source):
        raise ValueError(f'{inventory}: missing original build commit for {reference}')
    if (not isinstance(row, dict) or (fresh and set(rows) != {role}) or
            (row.get('role'), row.get('recipe'), row.get('reference')) != (role, recipe, reference)):
        raise ValueError(f'{inventory}: expected {role} recipe {recipe} at {reference}')
    image_id = row.get('image_id')
    if not isinstance(image_id, str) or not re.fullmatch('(?:sha256:)?[0-9a-f]{64}', image_id):
        raise ValueError(f'{inventory}: expected a SHA-256 image ID for {reference}')
    image_id = image_id.removeprefix('sha256:')
    sbom = read_object(sbom_path)
    if sbom.get('bomFormat') != 'CycloneDX' or not isinstance(sbom.get('components'), list) or not sbom['components']:
        raise ValueError(f'{sbom_path}: expected a populated CycloneDX inventory for {reference}')
    metadata = sbom.get('metadata')
    component = metadata.get('component') if isinstance(metadata, dict) else None
    if not isinstance(component, dict) or not isinstance(component.get('properties'), list):
        raise ValueError(f'{sbom_path}: missing Trivy image metadata for {reference}')
    properties = [prop for prop in component['properties'] if isinstance(prop, dict)]
    ids = [prop.get('value') for prop in properties if prop.get('name') == 'aquasecurity:trivy:ImageID']
    references = [prop.get('value') for prop in properties if prop.get('name') == 'aquasecurity:trivy:Reference']
    if (component.get('name') != reference or any(value != reference for value in references) or
            not ids or any(value != 'sha256:' + image_id for value in ids)):
        raise ValueError(f'{sbom_path}: Trivy image name or ID does not match {reference} ({image_id})')
    scan = read_object(scan_path)
    metadata = scan.get('Metadata')
    if not isinstance(metadata, dict) or metadata.get('Reference') != reference or metadata.get('ImageID') != 'sha256:' + image_id:
        raise ValueError(f'{scan_path}: scan does not identify {reference} ({image_id})')
    results = scan.get('Results')
    if not isinstance(results, list) or not any(
            isinstance(package, dict) and package.get('Name') and package.get('Version')
            for target in results if isinstance(target, dict) and isinstance(target.get('Packages'), list)
            for package in target['Packages']):
        raise ValueError(f'{scan_path}: expected a scan with enumerated packages for {reference}')
    review = read_object(review_path)
    policy = 'informational' if role in INFORMATIONAL_ROLES else 'blocking'
    # Historical candidate reviews omitted --image. Their SBOM and scan still
    # identify the exact digest. Newly generated candidate reviews set it.
    if (review.get('policy') not in ('blocking', 'informational') or review.get('requires_review') != [] or
            review.get('image') not in (None, reference) or
            (fresh and (review.get('image'), review.get('current'), review.get('policy')) != (reference, True, policy))):
        required = f'current {policy}' if fresh else 'completed'
        raise ValueError(f'{review_path}: expected a {required} review with no blocking findings for {reference}')
    return image_id


def validate_candidate_evidence(directory, expected):
    for role, (recipe, reference) in expected.items():
        inventory = directory / (role + '-inventory.json')
        role_evidence(inventory, read_object(inventory), role, recipe, reference, fresh=True)


def release_tags(run):
    response = run(['gh', 'api', '--paginate', f'repos/{REPOSITORY}/releases', '--jq',
                    f'.[] | select(any(.assets[]; .name == "{ARCHIVE}")) | .tag_name'],
                   check=False, capture_output=True, text=True)
    if response.returncode:
        raise ValueError(f'Cannot list retained releases in {REPOSITORY} (exit {response.returncode}): {response.stderr.strip()}')
    return response.stdout.splitlines()


def release_matches(tag, expected, run):
    saved = run(['git', 'show', tag + ':' + INDEX], check=False, capture_output=True, text=True)
    if saved.returncode:
        # A release published after checkout may already be listed by GitHub.
        if saved.stderr.strip() == f"fatal: invalid object name '{tag}'.":
            print(f'Skipping release {tag}: its tag is absent from the fetched checkout.', flush=True)
            return {}
        raise ValueError(f'Cannot read {INDEX} at release {tag} (exit {saved.returncode}): {saved.stderr.strip()}')
    images = json.loads(saved.stdout).get('images')
    if not isinstance(images, dict):
        raise ValueError(f'{INDEX} at release {tag} has no image map; inspect the retained release')
    return {role: (recipe, reference) for role, (recipe, reference) in expected.items()
            if isinstance(images.get(recipe), dict) and images[recipe].get('linux/amd64') == reference}


def recorded_run(commit, run):
    saved = run(['git', 'show', commit + ':' + REPORT], check=False, capture_output=True, text=True)
    if saved.returncode:
        if 'does not exist in' in saved.stderr or 'exists on disk, but not in' in saved.stderr:
            return None
        raise ValueError(f'Cannot read {REPORT} at {commit} (exit {saved.returncode}): {saved.stderr.strip()}')
    run_id = str(json.loads(saved.stdout).get('candidate_run') or '')
    if not run_id.isdecimal():
        raise ValueError(f'{REPORT} at {commit} does not identify a candidate run: {run_id!r}')
    return run_id


def verify_candidate_index(run_id, expected, *, run=subprocess.run):
    """Require the complete index emitted after that run's image gates passed."""
    if not run_id or not str(run_id).isdecimal():
        raise ValueError(f'The candidate has no valid image verification run: {run_id!r}. Select its indexed commit.')
    endpoint = f'repos/{REPOSITORY}/actions/runs/{run_id}'

    def api(path, *flags):
        response = run(['gh', 'api', path, *flags], check=False, capture_output=True, text=True)
        if response.returncode:
            raise ValueError(f'Cannot verify {path} (exit {response.returncode}): '
                             f'{(response.stderr or response.stdout).strip()}. Check access to the candidate run.')
        return json.loads(response.stdout)

    metadata = api(endpoint)
    workflow, event = metadata.get('path'), metadata.get('event')
    repository = (metadata.get('head_repository') or {}).get('full_name')
    index_jobs = {'.github/workflows/images.yml': 'candidate-index',
                  '.github/workflows/maintenance.yml': 'candidates / candidate-index'}
    if repository != REPOSITORY or workflow not in index_jobs or event not in ('push', 'schedule', 'workflow_dispatch'):
        raise ValueError(f'Cannot reuse run {run_id} from {repository!r}, workflow {workflow!r}, event {event!r}. '
                         f'Select a published Factory image or maintenance run from {REPOSITORY}.')
    # A later host test may fail after the reusable image workflow has passed.
    job_name = index_jobs[workflow]
    pages = api(endpoint + '/jobs?per_page=100', '--paginate', '--slurp')
    if not any(job['name'] == job_name and job['conclusion'] == 'success' for page in pages for job in page['jobs']):
        raise ValueError(f'Image verification job {job_name!r} did not succeed in run {run_id}. '
                         'Select the run that completed the candidate image index.')
    with tempfile.TemporaryDirectory(prefix='factory-candidate-index-') as temporary:
        response = run(['gh', 'run', 'download', str(run_id), '--repo', REPOSITORY,
                        '--name', 'candidate-image-index', '--dir', temporary],
                       check=False, capture_output=True, text=True)
        if response.returncode:
            raise ValueError(f'Cannot verify the candidate index from run {run_id} (exit {response.returncode}): '
                             f'{(response.stderr or response.stdout).strip()}. Select a run with completed image gates.')
        actual = read_object(Path(temporary) / 'images.lock.json')
        if actual != expected:
            raise ValueError(f'The selected commit image index differs from verified run {run_id}. '
                             'Select the indexed commit from that run.')


def verify_promotion_change(root, base=None, *, run=subprocess.run):
    """Verify a changed promotion pair before starting expensive integration jobs."""
    root = Path(root)

    def git(*arguments):
        result = subprocess.run(['git', *arguments], cwd=root, capture_output=True, text=True,
                                stdin=subprocess.DEVNULL)
        if result.returncode:
            raise ValueError(f'Cannot compare promoted image inputs at {base!r} (exit {result.returncode}): '
                             f'{result.stderr.strip()}. Select an available base revision.')
        return result.stdout.strip()

    if base and set(base) == {'0'}:
        base = git('hash-object', '-w', '-t', 'tree', '--stdin')
    base = base or git('merge-base', 'HEAD', 'origin/main')
    if not git('diff', '--name-only', base, 'HEAD', '--', INDEX, REPORT):
        # Unchanged releases can use their retained evidence after Actions expires.
        print('Promoted image index and report are unchanged; retaining their existing evidence.')
        return False
    snapshot = read_object(root / INDEX)
    if snapshot.get('version') != 1 or not isinstance(snapshot.get('images'), dict):
        raise ValueError(f'{root / INDEX}: expected version 1 and an images object. Restore a valid promoted index.')
    if not snapshot.get('images'):
        if git('ls-tree', '--name-only', base, '--', INDEX):
            previous = json.loads(git('show', f'{base}:{INDEX}'))
            if previous.get('images'):
                raise ValueError(f'{root / INDEX}: an empty index would remove previously promoted images. '
                                 'Restore the verified index; this is not an initial bootstrap.')
        print('The bootstrap index contains no prebuilt images to promote.')
        return False
    from image_maintenance import require_complete
    report = read_object(root / REPORT)
    require_complete(report.get('components'))
    if 'image_index_sha256' in report:
        actual = hashlib.sha256((root / INDEX).read_bytes()).hexdigest()
        if report['image_index_sha256'] != actual:
            raise ValueError(f'{root / REPORT}: its image index hash differs from {INDEX}. '
                             'Record the verified index and its matching report.')
    run_id = str(report.get('candidate_run') or '')
    verify_candidate_index(run_id, snapshot, run=run)
    print(f'Promoted image index matches verified candidate run {run_id}.')
    return True


def download_release(tag, directory, run):
    directory.mkdir()
    run(['gh', 'release', 'download', tag, '--repo', REPOSITORY, '--pattern', ARCHIVE,
         '--dir', str(directory)], check=True)
    with tarfile.open(directory / ARCHIVE) as archive:
        archive.extractall(directory, filter='data')


def download_run(run_id, directory, roles, run):
    # Retained historical runs have one artifact per role. Select only the
    # relevant groups from newer runs, excluding unrelated daily scan reports.
    groups = {'image-' + role for role in roles} | {'image-candidate-' + role for role in roles}
    groups.add('image-candidate-reused')
    if 'pi-common' in roles or 'pi-stock' in roles:
        groups.add('image-pi')
    if 'pi-stock' in roles:
        groups.add('image-candidate-pi-common')
    patterns = [arg for group in sorted(groups) for arg in ('--pattern', group)]
    response = run(['gh', 'run', 'download', run_id, '--repo', REPOSITORY, *patterns,
                    '--dir', str(directory)], check=False, capture_output=True, text=True)
    if response.returncode:
        diagnostic = (response.stderr or response.stdout).strip()
        missing = ('no artifacts found', 'no valid artifacts', 'no artifact matches any of the names or patterns provided',
                   'artifact has expired', 'http 410')
        if any(marker in diagnostic.lower() for marker in missing):
            print(f'Image evidence from Actions run {run_id} is unavailable: {diagnostic}', flush=True)
            return False
        raise ValueError(f'Cannot download image evidence from Actions run {run_id} (exit {response.returncode}): {diagnostic}')
    return True


def collect_roles(source, expected, destination, *, include_reviews):
    proven = {}
    for inventory in source.rglob('*-inventory.json'):
        try:
            record = read_object(inventory)
        except ValueError as error:
            print(f'Cannot reuse {inventory}: {error}', flush=True)
            continue
        rows = record.get('images')
        if not isinstance(rows, dict):
            print(f'Cannot reuse {inventory}: its build record has no image map', flush=True)
            continue
        for role, row in rows.items():
            if role not in expected or role in proven:
                continue
            recipe, reference = expected[role]
            try:
                image_id = role_evidence(inventory, record, role, recipe, reference)
            except ValueError as error:
                print(f'Cannot reuse evidence for {role} at {reference} from {inventory}: {error}', flush=True)
                continue
            destination.mkdir(parents=True, exist_ok=True)
            # Older grouped builds put several rows in a single inventory.
            # Stage just this verified row with its original build commit.
            output = destination / (role + '-inventory.json')
            output.write_text(json.dumps({'source_commit': record['source_commit'], 'images': {role: row}},
                                         indent=2) + '\n')
            for suffix in SUFFIXES[1:] if include_reviews else ('.cdx.json',):
                shutil.copyfile(inventory.with_name(role + suffix), destination / (role + suffix))
            proven[role] = image_id
    return proven


def load_reusable_evidence(expected, destination, *, baseline_commit, run=subprocess.run):
    """Stage original inventories and SBOMs; absent or mismatched roles must be built."""
    if not expected:
        return {}
    if not re.fullmatch('[0-9a-f]{40}', baseline_commit):
        raise ValueError(f'Expected the resolved promoted baseline commit, got {baseline_commit!r}')
    proven = {}
    remaining = dict(expected)
    with tempfile.TemporaryDirectory(prefix='factory-baseline-evidence-') as temporary:
        folder = Path(temporary)
        for index, tag in enumerate(release_tags(run)):
            selected = release_matches(tag, remaining, run)
            if not selected:
                continue
            previous = folder / str(index)
            try:
                download_release(tag, previous, run)
            except (tarfile.TarError, EOFError) as error:
                print(f'Cannot read image evidence for release {tag}: {error}', flush=True)
                continue
            proven.update(collect_roles(previous, selected, destination, include_reviews=False))
            remaining = {role: identity for role, identity in remaining.items() if role not in proven}
            if not remaining:
                return proven
        run_id = recorded_run(baseline_commit, run)
        candidate = folder / 'candidate'
        if run_id and download_run(run_id, candidate, remaining, run):
            proven.update(collect_roles(candidate, remaining, destination, include_reviews=False))
    return proven


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Verify changed image promotion metadata before integration tests.')
    parser.add_argument('--base', help='PR base or previous main revision; defaults to the main merge base.')
    arguments = parser.parse_args()
    verify_promotion_change(Path(__file__).resolve().parents[1], arguments.base)

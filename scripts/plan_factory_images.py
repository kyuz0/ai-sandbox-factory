"""Build only changed public image roles and rescan retained inventories for exact digests."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request

from ai_sandbox_factory import image_sources
from build_factory_images import (
    DIGEST, PLATFORM, REPOSITORY, SMOKE, candidates, merge_fragments, public_config, write_result,
)
from check_image_scan import KEV, exploited_ids, review
from factory_image_evidence import load_reusable_evidence, recorded_run, validate_candidate_evidence, verify_candidate_index


def registry_image(reference, image_id, authfile):
    """Check manifest, config and platform without downloading any image layers."""
    auth = ['--authfile', str(authfile)] if authfile else ['--no-creds']
    command = ['skopeo', 'inspect', *auth, '--raw']
    remote = 'docker://' + reference
    manifest = subprocess.run([*command, remote], capture_output=True)
    if manifest.returncode:
        error = manifest.stderr.decode(errors='replace').strip()
        if re.search(r'\b(?:manifest unknown|name unknown)\b', error, re.I):
            return False
        raise ValueError(f'Cannot check candidate manifest {reference} (exit {manifest.returncode}): {error}. Retry publication.')
    if ('sha256:' + sha256(manifest.stdout).hexdigest() != reference.split('@')[1]
            or json.loads(manifest.stdout).get('config', {}).get('digest') != 'sha256:' + image_id):
        raise ValueError(f'Manifest {reference} differs from the recorded image ID {image_id}. Inspect the published inventory.')
    config = subprocess.run([*command, '--config', remote], capture_output=True)
    if config.returncode:
        raise ValueError(f'Cannot check image configuration for {reference} (exit {config.returncode}): '
                         + config.stderr.decode(errors='replace').strip())
    data = json.loads(config.stdout)
    if sha256(config.stdout).hexdigest() != image_id or f"{data.get('os')}/{data.get('architecture')}" != PLATFORM:
        raise ValueError(f'{reference} does not have the verified {PLATFORM} configuration {image_id}.')
    return True


def plan(index, baseline_commit, directory, authfile=None):
    if index.get('version') != 1 or not isinstance(index.get('images'), dict):
        raise ValueError('The promoted image index must contain version 1 and an images object.')
    config = public_config()
    expected = {}
    recipes = {role: image_sources.recipe(config, role) for role in SMOKE}
    for role, recipe in recipes.items():
        entry = index['images'].get(recipe, {})
        if not isinstance(entry, dict):
            raise ValueError(f'The promoted {role} recipe {recipe} must list platform-specific digests.')
        reference = entry.get(PLATFORM)
        if reference is None:
            print(f'Build {role}: no promoted {PLATFORM} digest for recipe {recipe}.')
        elif not isinstance(reference, str) or not re.fullmatch(re.escape(REPOSITORY + role + '@') + DIGEST, reference):
            raise ValueError(f'Invalid published {role} digest {reference!r} for recipe {recipe}.')
        else:
            expected[role] = (recipe, reference)
    directory.mkdir(parents=True, exist_ok=True)
    reusable = {}
    with tempfile.TemporaryDirectory() as temporary:
        records = Path(temporary)
        proven = load_reusable_evidence(expected, records, baseline_commit=baseline_commit) if expected else {}
        for role, (recipe, reference) in expected.items():
            image_id = proven.get(role)
            if not image_id:
                print(f'Build {role}: no verified build record for {reference}.')
                continue
            if not registry_image(reference, image_id, authfile):
                print(f'Build {role}: registry has no manifest for {reference}.')
                continue
            reusable[role] = {'recipe': recipe, 'reference': reference, 'image_id': image_id}
            print(f'Reuse {role}: {reference}')
        # Write the baseline only after all registry requests succeed. Clear
        # earlier reusable fragments when a retry now needs to build their role.
        for role in SMOKE:
            for suffix in ('.json', '-inventory.json', '.cdx.json', '-scan.json', '-review.json'):
                (directory / (role + suffix)).unlink(missing_ok=True)
        for role, row in reusable.items():
            for suffix in ('-inventory.json', '.cdx.json'):
                filename = role + suffix
                (directory / filename).write_bytes((records / filename).read_bytes())
            fragment = {'version': 1, 'images': {row['recipe']: {PLATFORM: row['reference']}}}
            (directory / (role + '.json')).write_text(json.dumps(fragment) + '\n')
    changed = [role for role in SMOKE if role not in reusable]
    groups = []
    for role in changed:
        if role == 'pi-stock' and 'pi-common' in changed:
            continue
        group = ['pi-common', 'pi-stock'] if role == 'pi-common' and 'pi-stock' in changed else [role]
        groups.append({'name': role, 'roles': ' '.join(group)})
    return {'matrix': {'include': groups}, 'build_count': len(changed), 'reuse_count': len(reusable),
            'common_parent': reusable.get('pi-common'), 'recipes': recipes}


def require_planned_recipe(role, recipes):
    current = image_sources.recipe(public_config(), role)
    if current != recipes.get(role):
        raise ValueError(f'{role} recipe {current} differs from the candidate plan {recipes.get(role)!r}. Replan the candidate.')


def build_group(roles, directory, common_parent, recipes, *, publish, authfile, cache):
    for role in roles:
        require_planned_recipe(role, recipes)
        inventory = {}
        result = candidates([role], cache, publishing=publish, authfile=authfile,
                            inventory=inventory, common_parent=common_parent)
        write_result(directory / (role + '.json'), result, inventory)
        if role == 'pi-common':
            common_parent = inventory[role] if publish else result['local_images'][0]


def scan(directory, socket=None):
    with urllib.request.urlopen(KEV, timeout=60) as response:
        exploited = exploited_ids(json.load(response))
    exceptions = json.loads(Path('.github/image-security-exceptions.json').read_text())
    blocked = []
    for role in SMOKE:
        fragment = directory / (role + '.json')
        if not fragment.is_file():
            continue
        data = json.loads(fragment.read_text())
        if 'images' in data:
            reference = next(iter(data['images'].values()))[PLATFORM]
        else:
            reference = data['local_images'][0]['image_id']
        sbom = directory / (role + '.cdx.json')
        report = directory / (role + '-scan.json')
        if socket:
            subprocess.run(['trivy', 'image', '--image-src', 'podman', '--podman-host', socket,
                            '--format', 'cyclonedx', '--output', str(sbom), reference], check=True)
        subprocess.run(['trivy', 'sbom', '--format', 'json', '--output', str(report), str(sbom)], check=True)
        result = review(json.loads(report.read_text()), exploited, exceptions, role=role)
        result.update(image=reference, kind='pending', current=True)
        (directory / (role + '-review.json')).write_text(json.dumps(result, indent=2) + '\n')
        print(f"{role}: {len(result['findings'])} findings under the {result['policy']} policy.", flush=True)
        if result['requires_review']:
            issues = ', '.join(f"{item['id']} in {item['package']} {item['installed']}"
                               for item in result['requires_review'])
            blocked.append(f'{role} {reference}: {issues}')
    if blocked:
        raise ValueError('Image findings need review before promotion:\n' + '\n'.join(blocked))


def candidate_index(directory, matrix, recipes):
    # Other artifacts in a maintenance run can contain earlier scans. Read each
    # exact role from the job assigned to it by this run's plan.
    jobs = {role: 'reused' for role in SMOKE}
    for group in matrix['include']:
        for role in group['roles'].split():
            jobs[role] = group['name']
    # download-artifact extracts a single match directly into the requested path.
    single_artifact = len(set(jobs.values())) == 1
    images = {}
    for role in SMOKE:
        require_planned_recipe(role, recipes)
        source = directory if single_artifact else directory / ('image-candidate-' + jobs[role])
        fragment = merge_fragments(source, [role])
        recipe, entry = next(iter(fragment['images'].items()))
        validate_candidate_evidence(source, {role: (recipe, entry[PLATFORM])})
        images[recipe] = entry
    return {'version': 1, 'images': images}


def promoted_index(reuse_from=None):
    path = 'ai_sandbox_factory/images.lock.json'
    # A fresh verification can update the promoted report while keeping the
    # same digests. Read both from the candidate's shared revision with main.
    baseline = reuse_from or subprocess.check_output(['git', 'merge-base', 'HEAD', 'origin/main'], text=True).strip()
    if not re.fullmatch('[a-f0-9]{40}', baseline):
        raise ValueError(f'Expected a full 40-character Git commit SHA for the image baseline, got {baseline!r}. '
                         'Select the indexed candidate commit, or fetch main and retry without --reuse-from.')
    if reuse_from:
        ancestor = subprocess.run(['git', 'merge-base', '--is-ancestor', baseline, 'HEAD'])
        if ancestor.returncode == 1:
            raise ValueError(f'Candidate {baseline} is not an ancestor of this checkout. '
                             'Select its indexed commit before applying the fixes.')
        ancestor.check_returncode()
    snapshot = json.loads(subprocess.check_output(['git', 'show', baseline + ':' + path]))
    if reuse_from:
        verify_candidate_index(recorded_run(baseline, subprocess.run), snapshot)
    return baseline, snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest='operation', required=True)
    planning = operations.add_parser('plan')
    planning.add_argument('--authfile', type=Path)
    planning.add_argument('--directory', type=Path, required=True)
    planning.add_argument('--reuse-from', help='Full ancestor commit whose candidate image gates passed; final checks remain required')
    build = operations.add_parser('build')
    build.add_argument('--roles', nargs='+', choices=SMOKE, required=True)
    build.add_argument('--directory', type=Path, required=True)
    build.add_argument('--plan', type=Path, required=True)
    build.add_argument('--publish', action='store_true')
    build.add_argument('--authfile', type=Path)
    scan_args = operations.add_parser('scan')
    scan_args.add_argument('--directory', type=Path, required=True)
    scan_args.add_argument('--podman-socket')
    finish = operations.add_parser('index')
    finish.add_argument('--directory', type=Path, required=True)
    finish.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.operation == 'plan':
        baseline, snapshot = promoted_index(args.reuse_from)
        result = plan(snapshot, baseline, args.directory, args.authfile)
        source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
        report = json.dumps({'source_commit': source, **result}, indent=2)
        (args.directory / 'plan.json').write_text(report + '\n')
        if 'GITHUB_OUTPUT' in os.environ:
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                print(f'source_commit={source}', file=output)
                # Registry references can contain the public login name.
                # Actions suppresses matching job outputs as possible secrets;
                # carry the verified parent in the plan artifact instead.
                for key in ('matrix', 'build_count', 'reuse_count', 'recipes'):
                    print(f'{key}={json.dumps(result[key], separators=(",", ":"))}', file=output)
        else:
            print(report)
    elif args.operation == 'build':
        planned = json.loads(args.plan.read_text())
        build_group(args.roles, args.directory, planned['common_parent'],
                    planned['recipes'], publish=args.publish,
                    authfile=args.authfile, cache=Path.home() / '.cache/ai-sandbox-factory')
    elif args.operation == 'scan':
        scan(args.directory, args.podman_socket)
    else:
        if args.output.resolve() == image_sources.INDEX.resolve():
            parser.error('Choose a separate output file. The installed image list is updated through a reviewed release.')
        index = candidate_index(args.directory, json.loads(os.environ['BUILD_MATRIX']),
                                json.loads(os.environ['PLANNED_RECIPES']))
        write_result(args.output, index, {})


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))

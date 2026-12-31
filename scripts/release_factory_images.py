"""Retain released image tags and their inventory/verification evidence."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from factory_image_evidence import (
    ARCHIVE, INDEX, REPORT, REPOSITORY, SUFFIXES, collect_roles, download_release,
    download_run, index_roles, read_object, release_matches, release_tags,
)

ROOT = Path(__file__).resolve().parents[1]


def retain(version, authfile, *, run=subprocess.run):
    if not re.fullmatch(r'v\d+\.\d+\.\d+\.\d+', version):
        raise ValueError(f'Expected a Factory CalVer release tag, got {version!r}')
    value = read_object(ROOT / INDEX)
    index_roles(value, ROOT / INDEX)
    for platforms in value['images'].values():
        for reference in platforms.values():
            repository, digest = reference.split('@')
            tag = repository + ':release-' + version
            # A retry may reuse the tag only for the identical manifest.
            existing = run(['skopeo', 'inspect', '--authfile', str(authfile), 'docker://' + tag],
                           check=False, text=True, capture_output=True)
            if existing.returncode == 0:
                actual = json.loads(existing.stdout)['Digest']
                if actual != digest:
                    raise ValueError(f'Refusing to move released image tag {tag}: {actual} differs from {digest}')
                continue
            if not any(text in existing.stderr.lower() for text in ('manifest unknown', 'name unknown')):
                raise ValueError(f'Cannot inspect release image tag {tag} (exit {existing.returncode}): {existing.stderr}')
            run(['skopeo', 'copy', '--all', '--preserve-digests', '--authfile', str(authfile),
                 'docker://' + reference, 'docker://' + tag], check=True)


def previous_release(run):
    # prepare() checks out the exact release commit, including on retries.
    history = run(['git', 'log', '--first-parent', '--skip=1', '--format=%D',
                   '--decorate=short', '--decorate-refs=refs/tags/v*', 'HEAD'],
                  capture_output=True, text=True, check=True)
    match = re.search(r'(?:^|, )tag: (v[0-9]+(?:\.[0-9]+){3})(?=, |$)', history.stdout, re.M)
    return match[1] if match else None


def ensure_release(version, run):
    found = run(['gh', 'api', '--include', '--silent',
                 f'repos/{REPOSITORY}/releases/tags/{version}'], capture_output=True, text=True)
    if found.returncode == 0:
        return
    statuses = re.findall(r'^HTTP/\S+ (\d{3})\b', found.stdout or '', re.MULTILINE)
    if not statuses or statuses[-1] != '404':
        raise ValueError(f'Cannot inspect GitHub release {version} (exit {found.returncode}): '
                         f'{found.stderr or found.stdout}. Retry release publication; no release was created.')
    previous = previous_release(run)
    guide = f'https://github.com/{REPOSITORY}/blob/{version}/docs/usage.md#update-factory-and-sandboxes'
    intro = ('- After upgrading Factory, restart the manager.\n'
             f'- [Update your sandboxes separately]({guide}) when you’re ready.\n\n'
             'The attached file lists the container images, software versions and security scan results.')
    run(['gh', 'release', 'create', version, '--repo', REPOSITORY, '--verify-tag',
         '--title', 'AI Sandbox Factory ' + version, '--notes', intro, '--generate-notes',
         *(['--notes-start-tag', previous] if previous else [])], check=True)


def evidence(version, *, run=subprocess.run):
    report = ROOT / REPORT
    run_id = None
    if report.exists():
        run_id = str(read_object(report).get('candidate_run') or '')
        if not run_id.isdecimal():
            raise ValueError('The promoted image report has no candidate run ID; rebuild and verify the candidates')
    index = ROOT / INDEX
    expected = index_roles(read_object(index), index)
    with tempfile.TemporaryDirectory(prefix='factory-release-evidence-') as temporary:
        folder = Path(temporary)
        staged = folder / 'roles'
        remaining = dict(expected)
        for count, tag in enumerate(release_tags(run)):
            if release_matches(tag, expected, run) != expected:
                continue
            previous = folder / ('release-' + str(count))
            try:
                download_release(tag, previous, run)
            except (tarfile.TarError, EOFError) as error:
                print(f'Cannot read image evidence for release {tag}: {error}', flush=True)
                continue
            previous_report = previous / 'maintenance.json'
            if run_id:
                # Use the archived report, which may explicitly correct the
                # immutable tag's report. Keep the selected run's own reviews.
                try:
                    previous_run = read_object(previous_report).get('candidate_run')
                except ValueError as error:
                    print(f'Skipping image evidence for release {tag}: {error}', flush=True)
                    continue
                if str(previous_run) != run_id:
                    continue
            for role in collect_roles(previous, remaining, staged, include_reviews=True):
                del remaining[role]
            if not remaining:
                break
        if remaining and run_id:
            candidate = folder / 'candidate'
            if download_run(run_id, candidate, remaining, run):
                for role in collect_roles(candidate, remaining, staged, include_reviews=True):
                    del remaining[role]
        if remaining:
            missing = ', '.join(f'{role} ({reference})' for role, (_, reference) in remaining.items())
            raise ValueError(f'No retained evidence covers every promoted image digest. Missing valid build, SBOM, scan or review for {missing}. Rebuild and verify those roles.')
        archive = folder / ARCHIVE
        with tarfile.open(archive, 'w:gz') as package:
            package.add(index, arcname='images.lock.json')
            if report.exists():
                package.add(report, arcname='maintenance.json')
            for role in expected:
                for suffix in SUFFIXES:
                    name = role + suffix
                    package.add(staged / name, arcname=f'images/image-{role}/{name}')
        ensure_release(version, run)
        run(['gh', 'release', 'upload', version, str(archive), '--repo', REPOSITORY, '--clobber'], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    parser.add_argument('--authfile', type=Path, required=True)
    args = parser.parse_args()
    retain(args.version, args.authfile)
    evidence(args.version)

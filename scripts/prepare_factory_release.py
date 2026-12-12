"""Publish a tested CalVer release, or resume that run's existing release."""
from datetime import datetime, timezone
import os
import hashlib
import json
from pathlib import Path
import re
import subprocess

PACKAGE = ('ai_sandbox_factory/', 'pyproject.toml', 'MANIFEST.in')
CHECKED_SOURCE = (*PACKAGE, 'scripts/', 'tests/', '.github/actions/', '.github/workflows/',
                  '.github/image-security-exceptions.json', '.github/image-maintenance.json')


def freshness_source(root):
    dirty = subprocess.check_output(
        ['git', 'status', '--porcelain=v1', '--untracked-files=all', '--ignore-submodules=none',
         '--', *CHECKED_SOURCE], cwd=root, text=True)
    if dirty:
        raise ValueError('Release inputs have local changes. Run the freshness check on the committed candidate.\n' + dirty)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    index = Path(root) / 'ai_sandbox_factory/images.lock.json'
    return commit, hashlib.sha256(index.read_bytes()).hexdigest()


def check_freshness(root, report, *, preflight=False):
    from update_image_dependencies import newer, update
    components = ('pi', 'codex', 'claude', 'agy', 'editor', 'tools', 'npm', 'python',
                  'bases', 'security', 'extensions', 'host', 'installers')
    if Path(report).resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('Save the release freshness report outside the checkout.')
    source = freshness_source(root)
    if preflight:
        from build_factory_images import validate_preflight_index
        validate_preflight_index(Path(root) / 'ai_sandbox_factory/images.lock.json')
    result = update(root, components=components, check_lock=True, release_check=True)
    if freshness_source(root) != source:
        raise ValueError('The candidate changed during dependency resolution. Check the committed candidate again.')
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

    advisories = [name for name, row in result.items() if routine_update(name, row)]
    receipt = {'checked_at': datetime.now(timezone.utc).isoformat(),
               'source_commit': source[0],
               'image_index_sha256': source[1],
               'components': result,
               'advisory_components': advisories}
    Path(report).write_text(json.dumps(receipt, indent=2) + '\n')
    unresolved = [f'{name}: {row.get("error") or row.get("status", "unchecked")}'
                  for name, row in result.items() if row.get('status') not in ('current', 'available')]
    available = [f'{name}: {row.get("available")}'
                 for name, row in result.items() if row.get('status') == 'available' and name not in advisories]
    for name in advisories:
        row = result[name]
        print(f'Advisory: {name}: {row["available"]}. Keep the tested pin; track the update separately.'
              + (f' Refresh: {row["refresh_workflow"]}.' if row.get('refresh_workflow') else ''))
    if unresolved or available:
        actions = []
        if unresolved:
            actions.append('Dependency checks could not finish: ' + '; '.join(unresolved)
                           + '. Follow each reported recovery instruction, then rerun the ' + ('preflight.' if preflight else 'final check.'))
        if available:
            actions.append('New dependency inputs need verification: ' + '; '.join(available)
                           + '. Prepare and test the affected update before publication.')
        gate = 'Release preflight failed.' if preflight else 'Stable publication stopped.'
        raise ValueError(gate + ' ' + ' '.join(actions) + f' Full version receipt: {report}')


def prepare(root, run_id, output, *, now=None, freshness=None):
    root=Path(root)
    def git(*args,check=True):
        return subprocess.run(['git',*map(str,args)],cwd=root,check=check,text=True,capture_output=True)
    def revision(ref):
        return git('rev-parse',ref).stdout.strip()
    tested=revision('HEAD')
    git('config','user.name','github-actions[bot]')
    git('config','user.email','41898282+github-actions[bot]@users.noreply.github.com')
    git('fetch','origin','main')
    previous=git('log','FETCH_HEAD','--format=%H','--grep',f'^Factory-Release-Run: {run_id}$').stdout.splitlines()
    if len(previous)>1:
        raise ValueError(f'Run {run_id} has multiple release commits; inspect them before retrying')
    if previous:
        release=previous[0]
        document=git('show',release+':pyproject.toml').stdout
        version=re.search(r'^version = "([0-9.]+)"$',document,re.M).group(1)
        tagged=git('ls-remote','origin','refs/tags/v'+version).stdout.split()
        if not tagged or tagged[0]!=release:
            raise ValueError(f'Release v{version} for run {run_id} has no matching remote tag')
        before=git('show',tested+':pyproject.toml').stdout
        normalize=lambda text:re.sub(r'^version = "[^"]+"$','version = "<release>"',text,flags=re.M)
        difference=git('diff','--quiet',tested,release,'--',*(path for path in CHECKED_SOURCE if path != 'pyproject.toml'),check=False)
        if difference.returncode or normalize(before)!=normalize(document):
            raise ValueError(f'Cannot resume v{version}: its package differs from this run’s tested source')
        git('checkout','--detach',release)
        with open(output,'a') as file:file.write('version=v'+version+'\n')
        print(f'Resuming retained-image/evidence publication for v{version}')
        return 'v'+version
    while True:
        latest=revision('FETCH_HEAD')
        git('merge-base','--is-ancestor',tested,latest)
        difference=git('diff','--quiet',tested,latest,'--',*CHECKED_SOURCE,check=False)
        if difference.returncode==1:
            print('Main has newer package changes. Its own run will release them.')
            return None
        difference.check_returncode()
        git('checkout','--detach',latest)
        # Resolve again immediately before the first stable tag. Retrying an
        # already published tag above only completes its retained evidence.
        if freshness is not None:
            freshness(root)
        time=now or datetime.now(timezone.utc)
        version=f'{time.year}.{time.month}.{time.day}.{int(time.strftime("%H%M%S"))}'
        path=root/'pyproject.toml'
        path.write_text(re.sub(r'^version = "[^"]+"$',f'version = "{version}"',path.read_text(),flags=re.M))
        git('add','pyproject.toml')
        git('commit','-m',f'Release {version}\n\nFactory-Release-Run: {run_id}')
        pushed=git('push','--atomic','origin','HEAD:main',f'HEAD:refs/tags/v{version}',check=False)
        if pushed.returncode==0:
            with open(output,'a') as file:file.write('version=v'+version+'\n')
            return 'v'+version
        git('fetch','origin','main')
        # The server may have committed the atomic push before its reply was
        # lost. Resolve that exact commit and tag before treating it as a race.
        published = revision('HEAD')
        landed = git('merge-base', '--is-ancestor', published, 'FETCH_HEAD', check=False)
        if landed.returncode == 0:
            tagged = git('ls-remote', 'origin', 'refs/tags/v' + version).stdout.split()
            if not tagged or tagged[0] != published:
                raise ValueError(f'Release commit {published} reached main without its matching v{version} tag; inspect the atomic push before retrying.')
            with open(output, 'a') as file: file.write('version=v' + version + '\n')
            print(f'Recovered the completed atomic push for v{version}')
            return 'v' + version
        if landed.returncode != 1:
            landed.check_returncode()
        if latest==revision('FETCH_HEAD'):
            raise ValueError(f'Cannot publish tested release v{version}: {pushed.stderr}')
        # Retry only an actual main-branch race. Source changes on the next
        # iteration defer to their own checked release; no failed push is hidden.


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--freshness-report', type=Path, required=True)
    parser.add_argument('--check-only', action='store_true',
                        help='Check this candidate without publishing or changing Git state')
    args = parser.parse_args(argv)
    if args.check_only:
        check_freshness(Path.cwd(), args.freshness_report, preflight=True)
        return
    prepare(Path.cwd(), os.environ['GITHUB_RUN_ID'], os.environ['GITHUB_OUTPUT'],
            freshness=lambda root: check_freshness(root, args.freshness_report))


if __name__ == '__main__':
    main()

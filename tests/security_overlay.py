"""Check a security-source candidate through Factory's production installation boundary."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
SECURITY = Path('ai_sandbox_factory/containers/dev/security')
ACTIVE = ('@anthropic-ai/sandbox-runtime', '@gotgenes/pi-permission-system',
          'pi-subagents', '@earendil-works/pi-coding-agent')


def released_base(path, platform):
    """Overlay one dependency on the released consumer, not an unbuilt recipe."""
    value = json.loads(path.read_text())
    if value.get('version') != 1 or not isinstance(value.get('images'), dict):
        raise ValueError(f'{path}: expected a version 1 released Factory image index.')
    prefix = 'docker.io/kyuz0/ai-sandbox-factory-pi-stock@'
    references = {entry.get(platform) for entry in value['images'].values()
                  if isinstance(entry, dict) and isinstance(entry.get(platform), str)
                  and entry[platform].startswith(prefix)}
    if len(references) != 1 or not re.fullmatch(re.escape(prefix) + r'sha256:[a-f0-9]{64}', next(iter(references), '')):
        raise ValueError(f'{path}: expected one digest-pinned released pi-stock image for {platform}; found {sorted(references)}. Restore the published image index before running the security overlay.')
    return references.pop()


def prerequisites(which=shutil.which):
    missing = [name for name in ('podman', 'socat') if not which(name)]
    if missing:
        raise ValueError('The security overlay and client fixture require ' + ', '.join(missing)
                         + '. Install these host tools before building the test image.')


def browser_prerequisite():
    try:
        # Load the actual consumer entry point using this interpreter, before
        # building an image that its dependencies cannot exercise.
        import frostpi_editor
        with frostpi_editor.sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            browser.close()
    except Exception as error:
        raise ValueError(f'Pi/FrostPi browser fixture cannot start with {sys.executable}: {error}. '
                         f'Install Factory and playwright with this interpreter, then run '
                         f'{sys.executable} -m playwright install --with-deps chromium before building.') from error


def archive_inputs(blob):
    expected = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:gz') as archive:
        for entry in archive.getmembers():
            parts = Path(entry.name).parts
            if len(parts) != 2 or parts[-1] not in ('package.json', 'package-lock.json'):
                continue
            if not entry.isfile() or parts[-1] in expected:
                raise ValueError(f'Source archive contains a non-regular or duplicate {entry.name}; use the canonical source archive.')
            expected[parts[-1]] = {'sha256': hashlib.sha256(archive.extractfile(entry).read()).hexdigest(),
                                  'mode': entry.mode & 0o755}
    if set(expected) != {'package.json', 'package-lock.json'}:
        raise ValueError('Source archive is missing its root package.json or package-lock.json; client checks were not started.')
    return expected


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(factory, context, source):
    original = factory / SECURITY
    expected = {path.relative_to(original).as_posix(): {'sha256': digest(path), 'mode': stat.S_IMODE(path.stat().st_mode)}
                for path in original.rglob('*') if path.is_file()}
    if not expected or 'install.sh' not in expected:
        raise ValueError(f'{original}: production security inputs or install.sh are missing; use the complete Factory checkout.')
    shutil.copytree(original, context, dirs_exist_ok=True)
    pin = context / 'sources.json'
    pin.write_text(json.dumps({'pi-packages': source}, indent=2) + '\n')
    expected['sources.json'] = {'sha256': digest(pin), 'mode': stat.S_IMODE(pin.stat().st_mode)}
    return expected


def verify(root, expected, commit=None, *, require_root_owner=False):
    # Expectations come from the ORIGINAL production input tree, not the staged
    # test image. Certifying only the staging tree would miss omitted files.
    for name, wanted in expected.items():
        path = root / name
        if (path.is_symlink() or not path.is_file() or digest(path) != wanted['sha256']
                or stat.S_IMODE(path.stat().st_mode) != wanted['mode']
                or require_root_owner and path.stat().st_uid != 0):
            raise ValueError(f'Managed security input {name} is missing or changed at {root}; client tests were not started. Rebuild from the complete production input tree.')
    if commit is None:
        return {}
    actual = (root / 'source-commit').read_text().strip()
    if actual != commit:
        raise ValueError(f'Security source stamp {actual!r} differs from reviewed commit {commit}; rebuild the exact source before running clients.')
    if (root / 'node_modules/pi-goal').exists() or (root / 'node_modules/pi-goal').is_symlink():
        raise ValueError('The source pi-goal package remains installed alongside Factory\'s managed goal extension; complete the production installer before client tests.')
    selected = json.loads((root / 'package.json').read_text())['dependencies']
    installed = {}
    for name in ACTIVE:
        installed[name] = json.loads((root / 'node_modules' / name / 'package.json').read_text())['version']
        if installed[name] != selected[name]:
            raise ValueError(f'{name}: installed {installed[name]}, selected {selected[name]}; run the production installer before client tests.')
    return installed


def run(command, output, stage_name):
    with output.open('w') as log:
        process = subprocess.Popen(list(map(str, command)), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in process.stdout:
            log.write(line); log.flush()
            print(line, end='', flush=True)
        code = process.wait()
    if code:
        raise ValueError(f'{stage_name} exited {code}. The complete command diagnostic is retained in {output}. Fix this setup failure before running later checks.')


def build(factory, context, output, source, base, tag, *, source_inputs, execute=run, inspect=subprocess.check_output):
    expected = stage(factory, context, source)
    # Detect staging mistakes before allocating a container or invoking a model.
    verify(context, expected)
    # The fetcher owns these files. Compare their installed bytes to the original
    # archive, independently of anything the installer may have changed.
    expected.update(source_inputs)
    manifest = output / 'managed-inputs.json'
    manifest.write_text(json.dumps(expected, indent=2) + '\n')
    docker = output / 'Dockerfile'
    docker.write_text(f'FROM {base}\nUSER root\nRUN rm -rf /opt/pi-security && mkdir /opt/pi-security\n'
                     'COPY . /opt/pi-security/\nRUN sh /opt/pi-security/install.sh\nUSER node\n')
    execute(['podman', 'build', '-f', docker, '-t', tag, context], output / 'build.log', 'Production security installation')
    image = inspect(['podman', 'image', 'inspect', '--format', '{{.Id}}', tag], text=True).strip()
    if not re.fullmatch(r'(?:sha256:)?[a-f0-9]{64}', image):
        raise ValueError(f'Podman returned invalid image identity {image!r} for {tag}; inspect that image before client tests.')
    return tag, image, manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-commit')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--verify-root', type=Path)
    parser.add_argument('--manifest', type=Path)
    args = parser.parse_args()
    if args.verify_root:
        if args.manifest is None or not args.source_commit:
            parser.error('--verify-root requires --manifest and --source-commit')
        print(json.dumps({'installed': verify(args.verify_root, json.loads(args.manifest.read_text()), args.source_commit, require_root_owner=True)}))
        return
    if not args.source_commit or not re.fullmatch('[a-f0-9]{40}', args.source_commit) or args.output is None:
        parser.error('--source-commit must be a complete Git SHA and --output is required')
    prerequisites()
    sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]
    browser_prerequisite()
    try:
        from build_factory_images import PLATFORM
    except ImportError as error:
        raise ValueError(f'Factory dependencies are missing from {sys.executable}: {error}. Install them with this interpreter: {sys.executable} -m pip install -e {ROOT} playwright') from error
    platform = subprocess.check_output(['podman', 'info', '--format', '{{.Host.OS}}/{{.Host.Arch}}'], text=True).strip()
    if platform != PLATFORM:
        raise ValueError(f'This consumer fixture requires a {PLATFORM} Podman engine; the selected engine reports {platform!r}. Use the native CI runner before fetching or building.')
    index = ROOT / 'ai_sandbox_factory/images.lock.json'
    base = released_base(index, platform)
    old = json.loads((ROOT / SECURITY / 'sources.json').read_text())['pi-packages']
    match = re.fullmatch(r'https://codeload.github.com/([\w.-]+/[\w.-]+)/tar.gz/[a-f0-9]{40}', old['url'])
    if not match:
        raise ValueError('Production security source has no canonical GitHub archive URL; review it before building an overlay.')
    url = 'https://codeload.github.com/' + match[1] + '/tar.gz/' + args.source_commit
    with urllib.request.urlopen(url, timeout=120) as response:
        blob = response.read()
    checksum = hashlib.sha256(blob).hexdigest()
    source_inputs = archive_inputs(blob)
    source = {'commit': args.source_commit, 'url': url, 'sha256': checksum}
    args.output.mkdir(parents=True, exist_ok=True)
    tag = 'localhost/factory-security-check-' + uuid.uuid4().hex
    try:
        with tempfile.TemporaryDirectory(prefix='factory-security-context-') as temporary:
            tag, image, manifest = build(ROOT, Path(temporary), args.output, source, base, tag, source_inputs=source_inputs)
        run(['podman', 'run', '--rm', '--pull=never', '--network', 'none', '--security-opt', 'label=disable',
             '--entrypoint', 'python3', '-v', str(Path(__file__).resolve()) + ':/tmp/check-security.py:ro',
             '-v', str(manifest.resolve()) + ':/tmp/managed-inputs.json:ro', image, '/tmp/check-security.py',
             '--verify-root', '/opt/pi-security', '--manifest', '/tmp/managed-inputs.json',
             '--source-commit', args.source_commit], args.output / 'installed-inputs.log', 'Installed input verification')
        revision = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        (args.output / 'image.json').write_text(json.dumps({'source': source, 'base': base, 'image': image,
            'factory_revision': revision, 'index_sha256': digest(index), 'platform': platform}, indent=2) + '\n')
        for mode, case in (('assisted', 'background'), ('off', 'off')):
            target = args.output / ('clients' if mode == 'assisted' else 'clients-off')
            run([sys.executable, ROOT / 'tests/frostpi_editor.py', '--image', image, '--subagents', mode,
                 '--subagent-case', case, '--output', target],
                args.output / f'clients-{mode}.log', f'Pi and FrostPi {mode} consumer check')
    finally:
        if tag:
            cleanup = subprocess.run(['podman', 'image', 'rm', tag], text=True, capture_output=True)
            if cleanup.returncode and 'image not known' not in cleanup.stderr.lower() and 'no such image' not in cleanup.stderr.lower():
                print(f'Owned test image {tag} could not be removed (exit {cleanup.returncode}): {cleanup.stderr}', file=sys.stderr)


if __name__ == '__main__':
    main()

"""Use the upstream workspace fix, or prepare the verified code-server 4.146.0 correction."""
import argparse
import hashlib
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile


WORKBENCH = Path('lib/vscode/out/vs/code/browser/workbench')
UPSTREAM_JS = '6cd0f009b42cc337cd45812f3dfa3cb1886a91e29720aa60683b8c306ef08f3e'
FACTORY_JS = '2271c22a6f97a26e304f03b9b45f0928cde7c882ece72678a311e17c25a2eaf7'
UPSTREAM_HTML = '2bc720cb830cac1b75193cf16cb42f5bc583cc6e5b8546b2e02b795d23ec10ab'
FACTORY_HTML = 'e08c7eedb239e7e14cae5b35132c70834b920235c04d5f9c0ce398ca089d2ca1'

# code-server's patches/local-storage.diff marks a workspace initialized when the
# real configuration arrives after its cached snapshot was created. Rebuild the
# snapshot from that configuration so its folders and transient flag agree.
INITIALIZE = (b'async createMultiFolderWorkspace(e){await this.workspaceConfiguration.initialize('
              b'{id:e.id,configPath:e.configPath},this.isWorkspaceTrusted);')
REBUILD = b'!e.initialized&&this.workspaceConfiguration.initialized&&(e.initialized=!0),this.workspace=e'
CHANGES = (
    (INITIALIZE, INITIALIZE + b'return this.workspaceFromConfiguration(e)}workspaceFromConfiguration(e){'),
    (REBUILD, b'!e.initialized&&e.configuration&&this.workspaceConfiguration.initialized&&'
              b'(e=this.workspaceFromConfiguration({id:e.id,configPath:e.configuration})),this.workspace=e'),
)
# The upstream build folds the awaited initialization and return into a comma expression.
UPSTREAM_CREATE = (b'async createMultiFolderWorkspace(e){return await this.workspaceConfiguration.initialize('
                   b'{id:e.id,configPath:e.configPath},this.isWorkspaceTrusted),'
                   b'this.workspaceFromConfiguration(e)}workspaceFromConfiguration(e){')


def verify(path, content, *expected):
    digest = hashlib.sha256(content).hexdigest()
    if digest not in expected:
        raise ValueError(f'{path} has SHA-256 {digest}, expected {" or ".join(expected)}')
    return digest


def read_asset(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f'{path} must be a regular code-server asset')
    return path.read_bytes()


def publish(path, content, source_stat):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), source_stat.st_uid, source_stat.st_gid)
            os.fchmod(stream.fileno(), stat.S_IMODE(source_stat.st_mode))
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def prepare(installation, *, check=False, verify_installed=False):
    directory = installation / WORKBENCH
    if not directory.resolve().is_relative_to(installation.resolve()):
        raise ValueError(f'Workbench directory {directory} resolves outside {installation}')
    upstream = directory / 'workbench.js'
    entry = directory / 'workbench.html'
    sibling = directory / f'workbench.factory-{FACTORY_JS}.js'
    original = read_asset(upstream)
    html = read_asset(entry)
    # Upstream PR #8178 includes the same two corrections. Accept its emitted
    # implementation only when both are present and the stale assignment is
    # absent; an unrelated unknown build still requires compatibility review.
    fixed_upstream = (any(create in original for create in (CHANGES[0][1], UPSTREAM_CREATE))
                      and CHANGES[1][1] in original and REBUILD not in original)
    if fixed_upstream and b'/workbench/workbench.js"' in html and b'workbench.factory-' not in html:
        return
    verify(upstream, original, UPSTREAM_JS)
    html_digest = verify(entry, html, UPSTREAM_HTML, FACTORY_HTML)
    try:
        existing = read_asset(sibling)
    except FileNotFoundError:
        existing = None
    module_ready = existing is not None and hashlib.sha256(existing).hexdigest() == FACTORY_JS
    if module_ready and html_digest == FACTORY_HTML:
        return
    if verify_installed:
        if existing is not None and not module_ready:
            verify(sibling, existing, FACTORY_JS)
        missing = []
        if html_digest != FACTORY_HTML:
            missing.append(f'{entry} still refers to the upstream module')
        if existing is None:
            missing.append(f'{sibling} is missing')
        raise ValueError(f'{" and ".join(missing)}. Run patch-code-server-workspace.py on a writable copy '
                         'of this editor installation before using it')

    if not module_ready:
        workbench = original
        for before, after in CHANGES:
            workbench = workbench.replace(before, after)
        verify(sibling, workbench, FACTORY_JS)
    if html_digest == UPSTREAM_HTML:
        html = html.replace(b'/workbench/workbench.js"', b'/workbench/' + sibling.name.encode() + b'"')
        verify(entry, html, FACTORY_HTML)
    if check:
        return
    # Existing browser caches retain the upstream URL. Publish the new module
    # before switching the HTML, so every observable entry point is usable.
    if not module_ready:
        publish(sibling, workbench, upstream.stat())
    if html_digest == UPSTREAM_HTML:
        publish(entry, html, entry.stat())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('installation', type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true', help='Verify compatibility without writing installed files')
    modes.add_argument('--verify', action='store_true', help='Require a fully prepared editor without writing files')
    args = parser.parse_args()
    try:
        prepare(args.installation, check=args.check, verify_installed=args.verify)
    except (ValueError, OSError) as error:
        parser.exit(1, f'Cannot prepare the code-server workspace fix at {args.installation}: {error}. '
                    'Check the upstream assets against the pinned editor archive. For a new release, '
                    'review the Factory correction before updating the pin.\n')

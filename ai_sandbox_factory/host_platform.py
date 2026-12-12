"""Host differences; sandbox processes always run in Linux containers."""
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import signal
import shutil
import subprocess
import sys
import time
from threading import Thread
from urllib.parse import urlsplit


def is_mac():
    return platform.system() == 'Darwin'


def gpu_inventory():
    """Identify local Linux GPUs without opening an engine or changing the host."""
    if is_mac():
        return [], ['GPU rendering passthrough is unavailable in the macOS Podman Machine. '
                    'Its experimental Vulkan compute path does not provide Blender Cycles Metal support.']
    if platform.system() != 'Linux':
        return [], ['GPU access requires Factory running on Linux or inside WSL2.']
    import csv
    import re
    import stat
    rows, advice = [], []
    command = shutil.which('nvidia-smi')
    if command:
        try:
            result = subprocess.run([command, '--query-gpu=uuid,name', '--format=csv,noheader'],
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
            if result.returncode:
                advice.append(f'NVIDIA driver detection failed (exit {result.returncode}): ' + (result.stderr or result.stdout).strip())
            else:
                for values in csv.reader(result.stdout.splitlines()):
                    if len(values) == 2 and re.fullmatch(r'GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', values[0].strip()):
                        rows.append({'id': 'nvidia:' + values[0].strip(), 'label': values[1].strip() + ' · NVIDIA', 'device': ''})
        except (OSError, subprocess.SubprocessError) as error:
            advice.append(f'NVIDIA driver detection failed: {error}')
    for path in sorted(Path('/sys/class/drm').glob('renderD*')):
        try:
            vendor = (path / 'device/vendor').read_text().strip()
            name = {'0x8086': 'intel', '0x1002': 'amd'}.get(vendor)
            pci = (path / 'device').resolve().name
            model = (path / 'device/device').read_text().strip().removeprefix('0x')
            if not name or not re.fullmatch(r'[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]', pci):
                continue
            device = Path('/dev/dri') / path.name
            details = device.stat()
            if (not re.fullmatch(r'[0-9a-fA-F]{4}', model) or not stat.S_ISCHR(details.st_mode)
                    or os.major(details.st_rdev) != 226 or os.minor(details.st_rdev) < 128):
                continue
            rows.append({'id': name + ':' + pci + ':' + model, 'label': f'{name.upper() if name == "amd" else "Intel"} GPU · {pci}',
                         'device': str(device)})
        except (OSError, ValueError):
            continue
    if not rows:
        advice.append('No supported local GPUs were detected. Check the host GPU driver before enabling access.')
    labels = [row['label'] for row in rows]
    for row in rows:
        if row['id'].startswith('nvidia:') and labels.count(row['label']) > 1:
            # Identical models still need a visible, stable identity when choosing one.
            row['label'] += ' · ' + row['id'].removeprefix('nvidia:')
    return sorted(rows, key=lambda row: (row['label'], row['id'])), advice


def nvidia_cdi_edits(uuid, directories=()):
    """Check the exact engine's configured CDI directories, not a separate toolkit cache."""
    import yaml
    winner = None
    # CDI assigns increasing priority to later directories. Any duplicate
    # identity at the same priority is a conflict, even if a later spec exists.
    for directory in directories or ('/etc/cdi', '/var/run/cdi'):
        matches = []
        for path in sorted(Path(directory).glob('*')):
            if path.suffix not in ('.yaml', '.json') or not path.is_file():
                continue
            try:
                value = yaml.safe_load(path.read_text())
            except (OSError, yaml.YAMLError):
                continue
            if not isinstance(value, dict) or value.get('kind') != 'nvidia.com/gpu' or not isinstance(value.get('devices'), list):
                continue
            for row in value['devices']:
                if isinstance(row, dict) and row.get('name') == uuid:
                    matches.append([value.get('containerEdits'), row.get('containerEdits')])
        if len(matches) > 1:
            raise ValueError('Conflicting NVIDIA CDI specifications for this GPU. Regenerate the CDI specification.')
        if matches:
            winner = matches[0]
    if winner is None:
        return None
    edits = [{} if edit is None else edit for edit in winner]
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError('Invalid NVIDIA CDI container edits.')
        for key in ('deviceNodes', 'mounts', 'hooks'):
            records = edit.get(key)
            records = [] if records is None else records
            if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
                raise ValueError('Invalid NVIDIA CDI container edits.')
            for row in records:
                source = ((row.get('hostPath') or row.get('path')) if key == 'deviceNodes'
                          else row.get('hostPath' if key == 'mounts' else 'path'))
                if not isinstance(source, str) or not source.startswith('/') or not Path(source).exists():
                    raise ValueError(f'NVIDIA CDI references an unavailable host path: {source}. '
                                     'Regenerate the CDI specification after installing or updating the host driver.')
    return edits


def nvidia_cdi_devices(uuid, directories=()):
    edits = nvidia_cdi_edits(uuid, directories)
    if edits is None:
        return None
    return sorted({row.get('hostPath') or row['path'] for edit in edits for row in (edit.get('deviceNodes') or [])})


def nvidia_cdi_available(uuid, directories=()):
    return nvidia_cdi_devices(uuid, directories) is not None


def prepare_browser_process():
    """Allow a Mac editor's sockets and helper pipes without changing system limits."""
    if not is_mac():
        return
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = 4096 if hard == resource.RLIM_INFINITY else min(4096, hard)
    if soft != resource.RLIM_INFINITY and soft < wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))


def editor_launch_options():
    """Enable polling for file watchers on shared Mac folders."""
    return {'poll_files': True} if is_mac() else {}


def is_wsl():
    return platform.system() == 'Linux' and 'microsoft' in platform.release().lower()


def python_command(module, *args):
    """Start our Python code without importing modules from the workspace."""
    package_root = str(Path(__file__).resolve().parent.parent)
    bootstrap = (f"import sys; sys.path.insert(0, {package_root!r}); "
                 f"from runpy import run_module; run_module({module!r}, run_name='__main__')")
    return [sys.executable, '-I', '-c', bootstrap, *args]


def reap_background(process):
    """Retain and reap a detached child without blocking its launching UI."""
    owner = Thread(target=process.wait, daemon=True)
    owner.start()
    return owner


def stop_process_group(process, grace=5):
    """Stop a dedicated process group on Linux, WSL or macOS."""
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        process.poll()
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            process.wait()
            return True
        except PermissionError:
            pass  # It may be an unreaped group; only ESRCH proves it has gone.
        until = time.monotonic() + grace
        while time.monotonic() < until:
            process.poll()  # Reap the leader before testing whether its group remains.
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                process.wait()
                return True
            except PermissionError:
                pass
            time.sleep(0.05)
    return False


def windows_drive(path):
    parts = Path(path).parts
    return len(parts) >= 3 and parts[1] == 'mnt' and len(parts[2]) == 1 and parts[2].isalpha()


def comparison_path(path):
    path = Path(path).resolve()
    return Path(str(path).casefold()) if is_mac() or (is_wsl() and windows_drive(path)) else path


def needs_mount_check(config):
    paths = [config['workspace'], config.get('pi_config'),
             *(row['source'] for row in config.get('extra_folders', []))]
    if config.get('editable_profile'):
        paths.append(config['editable_profile']['path'])
    return is_mac() or (is_wsl() and any(windows_drive(p) for p in paths if p))


def automatic_address():
    if platform.system() == 'Darwin' or is_wsl():
        return 'sbx-' + secrets.token_hex(12) + '.localhost'
    return '127.' + '.'.join(str(secrets.randbelow(254) + 1) for _ in range(3))


def listen_address(address):
    return '127.0.0.1' if address.endswith('.localhost') else address


def open_url(url):
    if platform.system() == 'Darwin':
        command = ['open', url]
    elif is_wsl() and shutil.which('wslview'):
        command = ['wslview', url]
    elif is_wsl() and shutil.which('powershell.exe'):
        # Pass as a literal, never as an interpolated PowerShell expression.
        command = ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                   "Start-Process '" + url.replace("'", "''") + "'"]
    elif (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')) and shutil.which('xdg-open'):
        command = ['xdg-open', url]
    else:
        return
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    reap_background(process)


def local_path(value):
    original = value = str(value)
    if is_wsl() and len(value) > 2 and value[1:3] in (':\\', ':/'):
        try:
            value = subprocess.check_output(['wslpath', '-u', value], text=True, stderr=subprocess.STDOUT).strip()
        except subprocess.CalledProcessError as error:
            detail = (error.output or '').strip()
            raise ValueError(f'Cannot convert Windows path {original!r}: wslpath exited with status '
                             f'{error.returncode}: {detail or "no diagnostic output"}. '
                             'Check the Windows path or enter a Linux path.') from error
        except OSError as error:
            raise ValueError(f'Cannot convert Windows path {original!r}: could not run wslpath: {error}. '
                             'Enter a Linux path or check your WSL installation.') from error
    try:
        return Path(value).expanduser()
    except RuntimeError as error:
        user = value.split('/', 1)[0][1:]
        hint = (f'~{user} refers to a user’s home directory. Use {"~/" + value[1:]!r} '
                'for a folder inside your home directory, or enter an absolute path.'
                if user else 'Enter an absolute path to the folder.')
        raise ValueError(f'Cannot expand path {original!r}: {error} {hint}') from error


def resolve_path(value, *, strict=False):
    """Keep expected path parsing failures in the shared validation error contract."""
    try:
        return local_path(value).resolve(strict=strict)
    except RuntimeError as error:
        raise ValueError(f'Cannot resolve path {str(value)!r}: {error}. '
                         'Check the path and any symbolic links.') from error


def private_runtime_dir():
    root = Path('/tmp') / f'psf-{os.getuid()}'
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if root.is_symlink() or not root.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Factory runtime directory must be private: ' + str(root))
    return root


def control_path(state):
    # macOS Unix socket names are limited to 104 bytes, including the terminator.
    root = private_runtime_dir()
    name = hashlib.sha256(str(Path(state).resolve()).encode()).hexdigest()[:24]
    return root / (name + '.sock')


def find_engine(requested):
    if requested not in ('auto', 'podman', 'docker'):
        raise ValueError('Choose Automatic, Podman, or Docker as the container engine.')
    if is_mac():
        if requested == 'docker':
            raise ValueError('On macOS, use rootless Podman Machine.')
        if shutil.which('podman'):
            return 'podman'
        homebrew = '' if shutil.which('brew') else 'Install Homebrew from https://brew.sh, then '
        raise ValueError('Podman was not found. ' + homebrew + 'run: brew install podman.')
    if requested == 'auto':
        for engine in ('podman', 'docker'):
            if shutil.which(engine):
                return engine
        raise ValueError('No container engine was found. Install rootless Podman, or install Docker for Pi CLI.')
    if shutil.which(requested):
        return requested
    if requested == 'podman':
        if shutil.which('docker'):
            raise ValueError('Podman was not found. Install rootless Podman, or select Docker for Pi CLI.')
        raise ValueError('Podman was not found. Install rootless Podman.')
    raise ValueError('Docker was not found. Install Docker or select Podman as the container engine.')


def _mac_podman_json(arguments, advice):
    try:
        reply = subprocess.check_output(['podman', *arguments], text=True,
                                        stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
    except (OSError, subprocess.SubprocessError) as error:
        diagnostic = getattr(error, 'stderr', None)
        if isinstance(diagnostic, bytes):
            diagnostic = diagnostic.decode(errors='replace')
        diagnostic = (diagnostic or '').strip() or str(error).strip()
        raise ValueError(advice + ('\n' + diagnostic if diagnostic else '')) from error
    try:
        return json.loads(reply)
    except ValueError as error:
        raise ValueError('Podman returned an unreadable reply. ' + advice) from error


def setup_issues(requested='auto'):
    """Read-only setup guidance shared by the launchers and their setup check."""
    issues = []
    try:
        engine = find_engine(requested)
    except ValueError as error:
        issues.append(str(error))
    else:
        if is_mac():
            try:
                check_engine(engine)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                issues.append(str(error))
    if not shutil.which('git'):
        issues.append('Git was not found. Run: brew install git.' if is_mac()
                      else 'Git was not found. Install Git to use Git repositories.')
    return issues


def check_engine(engine, expected=None, *, full=True):
    """Check the selected local Mac VM before touching any saved container."""
    if platform.system() != 'Darwin':
        return None
    if engine != 'podman':
        raise ValueError('On macOS, use rootless Podman Machine.')
    if os.environ.get('CONTAINER_HOST'):
        raise ValueError('Use a local Podman Machine connection, without CONTAINER_HOST.')
    connections = _mac_podman_json(['system', 'connection', 'list', '--format', 'json'],
        'Cannot read Podman connections. Check them with: podman system connection list.')
    selected = os.environ.get('CONTAINER_CONNECTION')
    connection = next((c for c in connections if c['Name'] == selected), None) if selected else next((c for c in connections if c.get('Default')), None)
    uri = connection.get('URI', '') if connection else ''
    parsed = urlsplit(uri)
    if parsed.scheme != 'ssh' or parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
        if not connections:
            raise ValueError('No Podman Machine is configured. Run: '
                             'podman machine init --cpus 4 --memory 8192 --disk-size 60. '
                             'Then run: podman machine start.')
        raise ValueError('Select a local rootless Podman Machine connection with '
                         'podman system connection default NAME, then run podman machine start.')
    if expected and expected != uri:
        raise ValueError('This sandbox belongs to a different Podman connection. Select its original connection before continuing.')
    if not full:
        return uri
    info = _mac_podman_json(['info', '--format', 'json'],
        'Cannot connect to Podman Machine. Run: podman machine start.')
    if not info['host']['security']['rootless']:
        raise ValueError('Use rootless Podman Machine: podman machine set --rootful=false')
    from packaging.version import Version
    version = Version(info['version']['Version'])
    if version < Version('5.6'):
        raise ValueError('Podman Machine 5.6 or newer is required for additional build contexts. Update Podman and its machine.')
    return uri


def bind_mode(mode='ro'):
    # VirtioFS shares do not support relabeling the host's files with SELinux xattrs.
    return mode if is_mac() else mode + ',Z'


def gateway_labels():
    return ['--security-opt=label=disable'] if is_mac() else []


def check_model_gateway(config):
    """Check host-loopback support before starting Linux local-model containers."""
    if (is_mac() or config.get('engine') != 'podman'
            or not config.get('local_model_gateway')):
        return
    advice = ('Local models on Linux require pasta --map-host-loopback support '
              '(passt 2024_08_21.1d6142f or newer, or a distro backport). '
              'Upgrade the passt package, or disable "Connect to models on this host" '
              'when using OpenRouter or another hosted provider.')
    # Prefer Podman's selected helper, which may differ from PATH.
    executable = None
    try:
        result = subprocess.run(['podman', 'info', '--format', '{{json .Host.Pasta}}'],
                                capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            info = json.loads(result.stdout)
            if isinstance(info, dict):
                executable = info.get('executable')
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    executable = executable or shutil.which('pasta')
    if not executable:
        raise ValueError('pasta was not found. ' + advice)
    try:
        result = subprocess.run([executable, '--help'], capture_output=True,
                                text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError('Could not check pasta at ' + executable + '. ' + advice) from error
    # Some releases write help to stderr or exit nonzero for --help.
    if '--map-host-loopback' not in result.stdout + result.stderr:
        raise ValueError('pasta at ' + executable + ' lacks --map-host-loopback. ' + advice)


def model_gateway_args():
    if platform.system() == 'Darwin':
        return ['--env', 'SANDBOX_MODEL_HOST=host.containers.internal']
    return ['--network=pasta:--map-host-loopback,169.254.1.2',
            '--add-host=local-model.internal:169.254.1.2']


def _private_home_paths(home):
    return [home / name for name in (
        '.ssh', '.gnupg', '.aws', '.azure', '.docker', '.codex', '.claude', '.gemini',
        '.pi/agent', '.config/gcloud', '.config/gh', '.local/share/keyrings',
        '.local/state/ai-sandbox-factory', '.local/state/pi-sandbox-factory',
    )]


def validate_data_path(path):
    """Protect host application state, including macOS aliases and Windows drives."""
    path = comparison_path(path)
    home = comparison_path(Path.home())
    protected_host = [
        *_private_home_paths(home),
        *(Path(os.environ[key]).expanduser() for key in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'PI_CODING_AGENT_DIR')
          if os.environ.get(key)),
        Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config').expanduser() / 'ai-sandbox-factory',
    ]
    for private in map(comparison_path, protected_host):
        inside = path == private or private in path.parents
        contains = path in private.parents and path != home and path not in home.parents
        if inside or contains:
            raise ValueError('Choose a data folder outside host sign-in and Factory configuration directories.')
    if platform.system() == 'Darwin':
        protected = [comparison_path(p) for p in ('/System', '/Library', '/Applications', '/etc', '/var', '/private/etc', '/private/var')]
        protected.append(comparison_path(Path.home() / 'Library'))
        if any(path == p or p in path.parents or path in p.parents for p in protected):
            raise ValueError('Choose a project or data folder, not macOS system or application state.')
    if is_wsl():
        parts = path.parts
        if windows_drive(path):
            rest = [p.lower() for p in parts[3:]]
            windows_home = Path(*parts[:5])
            private_windows = [windows_home / 'appdata', *_private_home_paths(windows_home)]
            if (not rest or rest[0] in ('windows', 'program files', 'program files (x86)', 'programdata')
                    or (rest[0] == 'users' and (len(rest) < 3 or any(
                        path == p or path in p.parents or p in path.parents for p in private_windows)))):
                raise ValueError('Choose a Windows project folder, not a drive, user home or application state.')


def check_mounts(config, state, image):
    """Check VM sharing and ownership before starting long-lived containers."""
    import tempfile
    from contextlib import ExitStack
    paths = [(Path(config['workspace']), False),
             *[(Path(row['source']), row['read_only']) for row in config.get('extra_folders', [])],
             (Path(state) / 'runtime-config', True)]
    if config.get('editable_profile'):
        paths.append((Path(config['editable_profile']['path']), False))
    if config.get('pi_config'):
        paths.append((Path(config['pi_config']), True))
    command = ['podman', 'run', '--rm', '--network=none', '--cap-drop=ALL',
               '--entrypoint=python3', '--security-opt=label=disable', '--security-opt=no-new-privileges', '--userns=keep-id:uid=1000,gid=1000', '--user=1000:1000']
    checks, sources = [], []
    with ExitStack() as stack:
        for i, (path, readonly) in enumerate(paths):
            token = secrets.token_hex(16)
            if readonly:
                source = path
                expected = sorted(p.name for p in path.iterdir())[:32]
            else:
                source = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='.psf-mount-', dir=path)))
                (source / 'host').write_text(token)
                expected = token
            target = '/check' + str(i)
            command += ['--mount', f'type=bind,src={source},dst={target},' + ('ro' if readonly else 'rw')]
            checks.append([target, readonly, expected, token])
            sources.append(source)
        script = """
import errno, json, sys
from pathlib import Path
for target, readonly, expected, token in json.loads(sys.argv[1]):
    root = Path(target)
    if readonly:
        assert sorted(p.name for p in root.iterdir())[:32] == expected, 'Host folder contents differ in the VM'
    else:
        assert (root / 'host').read_text() == expected, 'Host file is not visible in the VM'
    probe = root / ('.psf-probe-' + token if readonly else 'container')
    try:
        probe.write_text(token)
    except OSError as error:
        if not readonly or error.errno != errno.EROFS: raise
    else:
        if readonly:
            probe.unlink()
            raise AssertionError('Read-only mount was writable')
"""
        result = subprocess.run(command + [image, '-c', script, json.dumps(checks)], capture_output=True, text=True)
        if result.returncode:
            advice = ('Keep them under your shared macOS home, or configure machine volumes.' if is_mac()
                      else 'Keep projects in the WSL filesystem, for example ~/Projects.')
            raise ValueError('Podman cannot use the selected folders with the required ownership and access. '
                             + advice + ' Details: ' + result.stderr[-1600:])
        for source, (_, readonly, _, token) in zip(sources, checks):
            if not readonly and (source / 'container').read_text() != token:
                raise ValueError('Container writes are not visible in the selected host folder.')


def wait_for_runtime_config(config, state):
    """Wait for a running Mac VM to see atomically published Pi settings.

    A shared directory can briefly retain old lookups after a host rename.
    Confirm the actual bytes before a helper or the next Pi turn reads them.
    """
    if not is_mac() or config.get('engine') != 'podman' or not config.get('podman_connection'):
        return
    from . import sandbox
    current = sandbox.inspect(config, sandbox.names(config)[0])
    if not current or not current['State']['Running']:
        return
    root = Path(state) / 'runtime-config'
    expected = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in root.iterdir() if path.is_file() and not path.name.endswith('.new')}
    script = """import hashlib,json,sys,time
from pathlib import Path
root=Path('/opt/pi-security/config'); expected=json.loads(sys.argv[1]); deadline=time.monotonic()+15
while True:
    missing=[]
    for name,digest in expected.items():
        try: actual=hashlib.sha256((root/name).read_bytes()).hexdigest()
        except FileNotFoundError: actual=None
        if actual!=digest: missing.append(name)
    if not missing: print('ready'); break
    if time.monotonic()>=deadline: raise TimeoutError('Updated settings are not visible: '+', '.join(sorted(missing)))
    time.sleep(.02)
"""
    try:
        result = subprocess.run(['podman', 'exec', current['Id'], 'python3', '-c', script,
                                 json.dumps(expected, sort_keys=True)], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f'The Mac VM could not load the saved sandbox settings: {error}. '
                         'The saved settings are kept.') from error
    if result.returncode or result.stdout.strip() != 'ready':
        detail = result.stderr.strip() or result.stdout.strip() or 'No diagnostic output.'
        raise ValueError(f'The Mac VM could not load the saved sandbox settings '
                         f'(exit {result.returncode}): {detail}. The saved settings are kept.')

"""Run code-server under a supervisor whose lifetime follows the host launcher."""
import ctypes
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time

settings = json.loads(sys.stdin.readline())


def retire_claude_wrapper(values):
    # The official extension's wrapper path overrides its native Auto default.
    # Retire only Factory's old value, leaving user-authored settings intact.
    if settings.get('agent') == 'claude' and values.get('claudeCode.claudeProcessWrapper') == '/opt/primary/editor-cli':
        values.pop('claudeCode.claudeProcessWrapper')
        if values.get('claudeCode.disableLoginPrompt') is True:
            values.pop('claudeCode.disableLoginPrompt')
    return values


root = Path('/home/node/.local/share/pi-browser-editor')
root.mkdir(parents=True, exist_ok=True, mode=0o700)
lock = (root / 'editor.lock').open('a+')
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    raise SystemExit('A browser editor is still running in this container. Stop and restart the sandbox before retrying.')
# An older launcher may have left a desktop editor connected to this sandbox.
for item in Path('/proc').glob('[0-9]*/cmdline'):
    if item.parent.name == str(os.getpid()):
        continue
    try:
        args = item.read_bytes().split(b'\0')
    except (OSError, PermissionError):
        continue
    if any(b'/.vscode-server/' in arg or b'/.vscode-server-insiders/' in arg for arg in args):
        raise SystemExit('Desktop VS Code is still connected. Close it, or stop and start the sandbox, then open the browser editor.')

extensions = root / 'extensions'
extensions.mkdir(exist_ok=True)
for target in extensions.iterdir():
    if target.is_symlink() and str(target.readlink()).startswith(('/opt/pendant/', '/opt/editor-extensions/')) and not target.exists():
        target.unlink()
managed = list(Path('/opt/editor-extensions').glob('*'))
legacy = list(Path('/opt/pendant').glob('cdervis.vscode-pi-*'))
pendant = bool(legacy) and not any(source.name.startswith('frostime.frostpi-') for source in managed)
shipped_extensions = managed + (legacy if pendant else [])
for source in shipped_extensions:
    target = extensions / source.name
    if not target.exists():
        target.symlink_to(source, target_is_directory=True)
# code-server keeps its own extension index across container recreations.
# Reconcile shipped entries while preserving locally installed extensions.
index = extensions / 'extensions.json'
if index.exists():
    installed = json.loads(index.read_text())
    shipped_prefixes = ('cdervis.vscode-pi-', 'frostime.frostpi-', 'pi-sandbox-factory.editor-startup-',
                        'pi-sandbox-factory.native-editor-', 'openai.chatgpt-', 'anthropic.claude-code-',
                        'Google.google-antigravity-', 'google.google-antigravity-')
    registered = []
    for entry in installed:
        location = entry.get('relativeLocation', '')
        if location.startswith(shipped_prefixes) and not (extensions / location).exists():
            continue
        registered.append(entry)
    registered_locations = {entry.get('relativeLocation') for entry in registered}
    for source in shipped_extensions:
        if source.name in registered_locations:
            continue
        package = json.loads((source / 'package.json').read_text())
        path = str(extensions / source.name)
        registered.append({'identifier': {'id': f'{package["publisher"]}.{package["name"]}'},
                           'version': package['version'], 'relativeLocation': source.name,
                           'location': {'$mid': 1, 'fsPath': path, 'path': path, 'scheme': 'file'}})
    if registered != installed:
        replacement = index.with_suffix('.tmp')
        replacement.write_text(json.dumps(registered))
        replacement.replace(index)
# Older Pi images generated these defaults in the remote editor's settings.
machine = root / 'machine-defaults.json'
if not machine.exists() and settings.get('agent', 'pi') == 'pi':
    machine = Path('/home/node/.vscode-server/data/Machine/settings.json')
values = json.loads(machine.read_text()) if machine.exists() else {}
retire_claude_wrapper(values)
values.update({'extensions.autoUpdate': False, 'extensions.autoCheckUpdates': False,
               'workbench.startupEditor': 'none', 'telemetry.telemetryLevel': 'off',
               'remote.autoForwardPorts': False, 'chat.disableAIFeatures': True})
user = root / 'data/User'
user.mkdir(parents=True, exist_ok=True)
user_settings = user / 'settings.json'
existing = json.loads(user_settings.read_text()) if user_settings.exists() else {}
retire_claude_wrapper(existing)
values.update(settings.get('native_settings', {}))
if settings.get('native_settings') or settings.get('agent') == 'claude':
    # Vendor executable paths have machine scope in a remote VS Code window.
    remote_settings = root / 'data/Machine/settings.json'
    remote_settings.parent.mkdir(parents=True, exist_ok=True)
    configured = json.loads(remote_settings.read_text()) if remote_settings.exists() else {}
    retire_claude_wrapper(configured)
    configured.update(settings.get('native_settings', {}))
    remote_settings.write_text(json.dumps(configured))
existing.update(values)
if settings.get('agent', 'pi') == 'pi':
    # Factory's default is independent of FrostPi's upstream default. Keep a
    # user's explicit choice when reopening or replacing the sandbox.
    existing.setdefault('frostpi.composer.sendOnEnter', True)
    existing.setdefault('frostpi.composer.editableQueue', True)
if settings.get('agent') in ('codex', 'claude', 'agy'):
    # Extension hosts retain their protected sign-in transport. Project terminals
    # use the workspace network, including shells other than Bash.
    terminal_environment = existing.setdefault('terminal.integrated.env.linux', {})
    project_proxy = 'http://127.0.0.1:3128' if os.environ.get('SANDBOX_NETWORK_MODE') == 'allowlist' else None
    for proxy_name in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        if terminal_environment.get(proxy_name) in (None, 'http://127.0.0.1:3128', 'http://127.0.0.1:3130'):
            terminal_environment[proxy_name] = project_proxy
existing.setdefault('workbench.colorTheme', 'Default Dark Modern')
existing.setdefault('workbench.secondarySideBar.defaultVisibility', 'visible')
user_settings.write_text(json.dumps(existing))
if settings.get('agent') == 'codex':
    # Factory already introduces the sandbox and account setup. Mark only the
    # pinned native extension's two welcome pages complete before it starts.
    storage = user / 'globalStorage/state.vscdb'
    storage.parent.mkdir(exist_ok=True)
    with sqlite3.connect(storage) as database:
        database.execute('CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)')
        row = database.execute('SELECT value FROM ItemTable WHERE key = ?', ('openai.chatgpt',)).fetchone()
        extension_state = json.loads(row[0]) if row else {}
        extension_state.update({'viewed2025-09-15-nux': True,
                                'viewed2025-09-15-full-chatgpt-auth-nux': True})
        database.execute('INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)',
                         ('openai.chatgpt', json.dumps(extension_state)))
    database.close()
# Seed the shipped chat view and carry its position forward when upgrading.
if settings.get('agent', 'pi') in ('pi', 'agy'):
    storage = user / 'globalStorage/state.vscdb'
    storage.parent.mkdir(exist_ok=True)
    migrate_layout = False
    with sqlite3.connect(storage) as database:
        database.execute('CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)')
        old_view = 'workbench.view.extension.pendant-container'
        new_view = ('workbench.view.extension.antigravity-sidebar' if settings.get('agent') == 'agy'
                    else 'workbench.view.extension.frostpi')
        database.execute('INSERT OR IGNORE INTO ItemTable (key, value) VALUES (?, ?)',
                         ('views.customizations', json.dumps({
                             'viewContainerLocations': {old_view if pendant else new_view: 2},
                             'viewLocations': {}, 'viewContainerBadgeEnablementStates': {},
                         })))
        if not pendant and settings.get('agent', 'pi') == 'pi':
            (value,) = database.execute(
                'SELECT value FROM ItemTable WHERE key = ?', ('views.customizations',)).fetchone()
            try:
                layout = json.loads(value)
                locations = layout.get('viewContainerLocations')
            except (TypeError, ValueError, AttributeError):
                locations = None
            if isinstance(locations, dict) and old_view in locations:
                migrate_layout = True
                locations.setdefault(new_view, locations.pop(old_view))
                database.execute('UPDATE ItemTable SET value = ? WHERE key = ?',
                                 (json.dumps(layout), 'views.customizations'))
                # The editor rebuilds these lists when it registers the new view.
                for key in ('workbench.activity.pinnedViewlets2', 'workbench.activity.placeholderViewlets',
                            'workbench.panel.pinnedPanels', 'workbench.panel.placeholderPanels',
                            'workbench.auxiliarybar.pinnedPanels', 'workbench.auxiliarybar.placeholderPanels'):
                    row = database.execute('SELECT value FROM ItemTable WHERE key = ?', (key,)).fetchone()
                    if not row:
                        continue
                    try:
                        panels = json.loads(row[0])
                    except (TypeError, ValueError):
                        continue
                    if isinstance(panels, list):
                        kept = [panel for panel in panels if not isinstance(panel, dict) or panel.get('id') != old_view]
                        if kept != panels:
                            database.execute('UPDATE ItemTable SET value = ? WHERE key = ?', (json.dumps(kept), key))
    if migrate_layout:
        for workspace_storage in (user / 'workspaceStorage').glob('*/state.vscdb'):
            with sqlite3.connect(workspace_storage) as database:
                database.execute('UPDATE ItemTable SET value = ? WHERE key IN (?, ?, ?) AND value = ?',
                                 (new_view, 'workbench.sidebar.activeviewletid', 'workbench.panel.activepanelid',
                                  'workbench.auxiliarybar.activepanelid', old_view))
# The selected workspace is trusted; other container folders keep normal trust checks.
trust_store = Path('/home/node/.vscode-oss-shared/sharedStorage/state.vscdb')
trust_store.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(trust_store) as database:
    database.execute('CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)')
    key = 'content.trust.model.key'
    row = database.execute('SELECT value FROM ItemTable WHERE key = ?', (key,)).fetchone()
    trust = json.loads(row[0]) if row else {'uriTrustInfo': []}
    uri = {'scheme': 'vscode-remote', 'authority': settings['authority'], 'path': '/workspace'}
    entries = trust['uriTrustInfo']
    if not any(all(entry['uri'].get(k) == v for k, v in uri.items()) and entry.get('trusted') for entry in entries):
        entries.append({'uri': uri, 'trusted': True})
    database.execute('INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)', (key, json.dumps(trust)))

config = root / 'config.yaml'
config.write_text(json.dumps({'hashed-password': settings['password_hash']} if settings['password_hash'] else {}) + '\n')
config.chmod(0o600)
sock = root / 'editor.sock'
sock.unlink(missing_ok=True)
env = dict(os.environ)
for key in ('PASSWORD', 'HASHED_PASSWORD', 'GITHUB_TOKEN', 'VSCODE_IPC_HOOK_CLI'):
    env.pop(key, None)
if settings.get('agent') in ('codex', 'claude', 'agy'):
    # Native account/features requests also originate in the extension host,
    # not just its Codex child. Both use the same credential-free transport.
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env[key] = 'http://127.0.0.1:3130'
    native_home = {'codex': '.codex', 'claude': '.claude', 'agy': '.gemini'}[settings['agent']]
    for key in ('NODE_EXTRA_CA_CERTS', 'SSL_CERT_FILE', 'REQUESTS_CA_BUNDLE'):
        env[key] = f'/home/node/{native_home}/factory-ca.pem'
    if settings['agent'] == 'claude':
        env['CLAUDE_CONFIG_DIR'] = '/home/node/.claude'
    if settings['agent'] == 'agy':
        env['AGY_CA_CERT'] = '/home/node/.gemini/factory-ca.pem'
        env['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=/tmp/factory-agy-session/bus'
env.pop('FACTORY_EDITOR_POLL_SHARED', None)
if settings.get('poll_files') is True:
    env['FACTORY_EDITOR_POLL_SHARED'] = '1'
watch_fallback = root / 'watch-fallback.cjs'
watch_fallback.write_text(settings['watch_fallback'])
# Inherited by code-server's server and extension-host children. No host changes.
env['NODE_OPTIONS'] = (env.get('NODE_OPTIONS', '') + ' --require=' + str(watch_fallback)).strip()
command = [settings['binary'], '--config', str(config), '--socket', str(sock),
           '--socket-mode', '600', '--auth', 'password' if settings['password_hash'] else 'none', '--user-data-dir', str(root / 'data'),
           '--extensions-dir', str(extensions), '--disable-telemetry', '--disable-update-check',
           # The official Antigravity extension embeds its workspace hub via
           # code-server's authenticated asExternalUri port forwarding.
           *([] if settings.get('agent') == 'agy' else ['--disable-proxy']), '--disable-file-downloads',
           *([] if settings.get('allow_uploads') is True else ['--disable-file-uploads']),
           '--disable-file-cache', '--enable-remote-storage', settings['cwd']]

# Adopt editor descendants, including terminal shells that create separate sessions.
# This allows shutdown without killing unrelated Pi CLI processes in this sandbox.
if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
    raise RuntimeError('Could not supervise browser editor descendants')
process = subprocess.Popen(command, env=env, stdout=sys.stderr, start_new_session=True, pass_fds=(lock.fileno(),))
stopping = threading.Event()

def stop(*_):
    stopping.set()

def reap_children():
    # Subreaping adopts exited orphan helpers as well as live descendants.
    # Reap during normal operation, not only when the editor shuts down.
    process.poll()
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if not pid:
            break
        if pid == process.pid:
            process.returncode = os.waitstatus_to_exitcode(status)

def descendants():
    parents = {}
    for item in Path('/proc').glob('[0-9]*/status'):
        try:
            parent = next(line.split()[1] for line in item.read_text().splitlines() if line.startswith('PPid:'))
            parents[int(item.parent.name)] = int(parent)
        except (OSError, StopIteration, ValueError):
            continue
    owned = {os.getpid()}
    while added := {pid for pid, parent in parents.items() if parent in owned} - owned:
        owned.update(added)
    return owned - {os.getpid()}

def disconnected():
    sys.stdin.read()
    stop()

threading.Thread(target=disconnected, daemon=True).start()
for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(signum, stop)
try:
    deadline = time.monotonic() + 55
    while not stopping.is_set() and process.poll() is None:
        reap_children()
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.connect(str(sock))
            print('ready', flush=True)
            break
        except OSError:
            if time.monotonic() > deadline:
                raise RuntimeError('Browser editor did not open its socket')
            stopping.wait(0.1)
    while not stopping.wait(0.2) and process.poll() is None:
        reap_children()
finally:
    for signum, delay in ((signal.SIGTERM, 3), (signal.SIGKILL, 2)):
        deadline = time.monotonic() + delay
        while children := descendants():
            for pid in children:
                try:
                    os.kill(pid, signum)
                except ProcessLookupError:
                    pass
            reap_children()
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
    sock.unlink(missing_ok=True)

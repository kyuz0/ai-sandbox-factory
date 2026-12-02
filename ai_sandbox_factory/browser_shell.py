"""Host-owned browser controls, independent of the replaceable editor process.

Controls come from settings_controls. Preview and Apply use the public CLI;
credentials for this service never enter the editor's origin or container.
"""
import asyncio
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, urlsplit

from . import browser_editor, browser_features, editor_settings, host_platform, operation_locks, operations, profile_edit, settings_controls, settings_plan
from .sandbox_options import write_json

ASSETS = Path(__file__).with_name('browser_assets')


def code_revision():
    digest = hashlib.sha256()
    for path in [*sorted(ASSETS.iterdir()), Path(__file__), Path(browser_features.__file__), Path(settings_controls.__file__)]:
        if path.is_file():
            digest.update(path.name.encode() + b'\0' + path.read_bytes())
    return digest.hexdigest()


def directory(state):
    path = Path(state) / 'browser-controls'
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def origin(state):
    try:
        return json.loads((Path(state) / 'editor-address.json').read_text()).get('toolbar_origin', '')
    except (OSError, ValueError):
        return ''


def control(state, action):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(str(host_platform.control_path(Path(state) / 'browser-controls')))
        client.sendall((action + '\n').encode())
        return client.recv(4096).decode().strip()


def locked(path):
    with path.open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def startup_error(path, message):
    try:
        with (path / 'server.log').open('rb') as log:
            size = log.seek(0, 2)
            log.seek(max(0, size - 8192))
            detail = log.read().decode(errors='replace').strip()
    except OSError as error:
        detail = f'Could not read the startup log: {error}'
    return ValueError(f'{message} {detail or "No startup diagnostic was written."} '
                      f'Check {path / "server.log"}. If its address is in use, close the conflicting listener '
                      'or change the Browser connection address, then Open again.')


def stop(state):
    path = Path(state) / 'browser-controls'
    if not path.exists() or not locked(path / 'server.lock'):
        return
    try:
        control(state, 'stop')
    except OSError as error:
        raise ValueError(f'Cannot stop the browser toolbar for {Path(state).name}: {error}. {recovery_hint(path)}') from error
    deadline = time.monotonic() + 15  # Same supervisor shutdown allowance as the editor.
    while locked(path / 'server.lock') and time.monotonic() < deadline:
        time.sleep(.05)
    if locked(path / 'server.lock'):
        raise ValueError(f'The browser toolbar for {Path(state).name} is still stopping. {recovery_hint(path)}')


def recovery_hint(path):
    try:
        pid = int((path / 'server.pid').read_text())
        return (f'Check `ps -p {pid} -o pid=,command=`. If it is the Factory browser_shell serve process '
                f'for {path.parent}, end it with `kill -TERM {pid}`, then retry. See {path / "server.log"}.')
    except (OSError, ValueError):
        return (f'Find the Factory browser_shell serve process for {path.parent} with `ps -ef`, '
                f'end that process with SIGTERM, then retry. See {path / "server.log"}.')


def start(state):
    """Start once, preserving its saved address. Pair only through host IPC."""
    path = directory(state)
    with (path / 'server.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                try:
                    saved = json.loads((path / 'server-version.json').read_text())
                except (OSError,ValueError):
                    saved = {}
                if saved.get('code') != code_revision():
                    # Refresh only the host toolbar after an upgrade. The
                    # editor has its own supervisor and retains its address.
                    stop(state)
                    return start(state)
                return control(state, 'pair'), False
            except OSError as error:
                raise ValueError(f'Cannot contact the browser toolbar for {Path(state).name}: {error}. {recovery_hint(path)}') from error
        read_fd, write_fd = os.pipe()
        try:
            with (path / 'server.log').open('w') as log:
                process = subprocess.Popen(host_platform.python_command('ai_sandbox_factory.browser_shell',
                    'serve', str(state), str(write_fd), str(lock.fileno())),
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                    pass_fds=(write_fd, lock.fileno()))
            os.close(write_fd)
            write_fd = None
            if not select.select([read_fd], [], [], 15)[0]:
                process.terminate()
                process.wait()
                raise startup_error(path, 'The browser toolbar did not report readiness.')
            result = os.read(read_fd, 4096).decode().strip()
            if not result.startswith(('http://', 'https://')):
                process.wait()
                raise startup_error(path, f'The browser toolbar failed to start (exit {process.returncode}).')
            return result, True
        finally:
            os.close(read_fd)
            if write_fd is not None:
                os.close(write_fd)


def open_editor(config, state, archive=None, background=False, open_tab=True):
    """User-facing Open; replacement code continues using the editor directly."""
    with operation_locks.sandbox(Path(state).name, 'open the browser editor for'):
        previous = browser_editor.runtime(state)
        url, started = start(state)
        try:
            browser_editor.open_browser_editor(config, state, archive, background=True, open_tab=False)
        except BaseException:
            if started:
                try:
                    stop(state)
                except ValueError as cleanup_error:
                    print(str(cleanup_error), file=sys.stderr)
            raise
    print('Sandbox toolbar: ' + url, flush=True)
    if open_tab:
        host_platform.open_url(url)
    if not background and previous is None:
        print('Ctrl+C stops the browser editor.', flush=True)
        try:
            while locked(directory(state) / 'server.lock'):
                # A replacement temporarily stops the editor, while its
                # lifecycle lock remains held. Keep the foreground owner alive.
                if not browser_editor.active(state) and not operation_locks.in_use(Path(state).name):
                    raise ValueError(f'The browser editor for {Path(state).name} stopped unexpectedly. '
                                     f'Check {Path(state) / "browser-editor.log"}, then Open the sandbox again.')
                time.sleep(.25)
        except KeyboardInterrupt:
            if operation_locks.in_use(Path(state).name):
                raise ValueError('The sandbox is being updated. Wait for its result in the browser toolbar, '
                                 'then stop the browser editor from Factory.') from None
            with operation_locks.sandbox(Path(state).name, 'stop the browser editor for'):
                stop(state)
                browser_editor.stop(state)


def command(state, *args):
    return host_platform.python_command('ai_sandbox_factory', '--state-dir', str(Path(state).parent), *args)


def job_status(state):
    path = directory(state)
    try:
        job = json.loads((path / 'job.json').read_text())
    except FileNotFoundError:
        return None
    running = locked(path / 'job.lock')
    if running:
        job['status'] = 'running'
    elif job.get('status') == 'running':
        job.update(status='interrupted', error='The update worker stopped without reporting a result. '
                   + ('Factory is still finishing the operation. ' if operation_locks.in_use(Path(state).name) else '')
                   + f'Check {path / "job.log"}, then review the sandbox settings before retrying.')
    if job.get('status') == 'failed' and operation_locks.in_use(Path(state).name):
        job['error'] += ' Factory is still finishing an operation for this sandbox. Wait for it before retrying.'
    if job['status'] in ('failed','interrupted'):
        try:
            with (path/'job.log').open('rb') as log:
                size = log.seek(0,2)
                log.seek(max(0,size-65536))
                job['output'] = ('[Earlier output omitted]\n' if size>65536 else '') + log.read().decode(errors='replace')
        except OSError:
            pass
    return job


def start_job(state, plan):
    path = directory(state)
    with (path / 'job.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('An update is already running for this sandbox. Wait for its result.') from None
        identifier = secrets.token_hex(16)
        changes = plan.get('changes', {})
        replaces_editor = isinstance(changes, dict) and changes.get('expected_aws_installation') == 'restart'
        if plan.get('operation', 'update') == 'update':
            write_json(path / 'changes.json', plan.get('changes', {}))
        write_json(path / 'request.json', {key:plan[key] for key in ('operation','packages','destination','profile_revision','skill_import') if key in plan})
        write_json(path / 'job.json', {'id': identifier, 'status': 'running',
            'network_before': json.loads((Path(state) / 'config.json').read_text()).get('network', 'allowlist'),
            'controls_before': settings_controls.describe(json.loads((Path(state) / 'config.json').read_text()),state),
            'title': plan.get('title','Settings'), 'effect': 'replace' if replaces_editor else plan['runtime_effect'],
            'completion': plan.get('completion','Settings updated.')})
        try:
            with (path / 'job.log').open('w') as log:
                process = subprocess.Popen(host_platform.python_command('ai_sandbox_factory.browser_shell',
                    'apply', str(state), plan['revision'], str(lock.fileno())),
                    stdin=subprocess.PIPE, text=True, stdout=log, stderr=log, start_new_session=True,
                    pass_fds=(lock.fileno(),))
                try:
                    process.stdin.write(json.dumps({'keys':plan.get('web_keys', {}),'remove':plan.get('clear_keys',[])}))
                finally:
                    process.stdin.close()
        except OSError as error:
            message = f'Could not start {plan.get("title", "the settings change")}: {error}. Retry after correcting the reported cause.'
            write_json(path / 'job.json', {'id': identifier, 'status': 'failed', 'error': message})
            raise ValueError(message) from error
        return json.loads((path/'job.json').read_text())


def apply_search(state, argv, keys, revision, lock_fd, changes, clear_keys=()):
    """Keep settings/key updates and their rollback under one lifecycle lock."""
    with operation_locks.sandbox(state.name, 'update Web Search in'):
        settings_plan.check(state, revision)
        original = json.loads((state / 'config.json').read_text())
        child = operation_locks.factory_child(state.name)
        child['pass_fds'] = tuple(dict.fromkeys((*child.get('pass_fds', ()), lock_fd)))
        exported = subprocess.run(command(state,'web-key',state.name,'--export-keys'),
                                  capture_output=True,text=True,**child)
        if exported.returncode:
            raise ValueError(f'Cannot preserve Web Search keys before updating (exit {exported.returncode}): '
                             + exported.stderr.strip())
        try:
            old_keys = browser_features.web_access.matching_keys(json.loads(exported.stdout),
                operations.options(original.get('options'))['web_access'])
        except ValueError:
            raise ValueError('Cannot preserve Web Search keys: the credential command returned invalid JSON. Retry before changing settings.') from None
        redactions = [value for value in [*keys.values(), *old_keys.values()] if value]
        def redact(text):
            for secret in redactions:
                text = text.replace(secret,'[redacted]')
            return text
        def save(values):
            return subprocess.run(command(state,'web-key',state.name,'--keys-stdin'),
                                  input=json.dumps(values),capture_output=True,text=True,**child)
        result = save({name:'' for name in clear_keys}) if clear_keys else subprocess.CompletedProcess([],0)
        if result.returncode == 0 and changes:
            argv = list(argv)
            argv[argv.index('--revision') + 1] = settings_plan.revision(state)
            result = subprocess.run(command(state,*argv),**child)
        if result.returncode == 0:
            result = save(keys) if keys else subprocess.CompletedProcess([],0,stdout='',stderr='')
        if result.returncode:
            diagnostic = getattr(result,'stderr','') or getattr(result,'stdout','')
            if not diagnostic:
                log = directory(state) / 'job.log'
                lines = log.read_text(errors='replace').strip().splitlines() if log.exists() else []
                diagnostic = lines[-1] if lines else f'The update command exited with {result.returncode} without writing diagnostic output.'
            detail = ' '.join(redact(diagnostic).strip().splitlines())
            failures = []
            current = json.loads((state / 'config.json').read_text())
            providers = operations.options(original.get('options'))['web_access']['providers']
            now = operations.options(current.get('options'))['web_access']['providers']
            newly_bound = {name:'' for name in keys if name in now and
                           (name not in providers or now[name]['endpoint'] != providers[name]['endpoint'])}
            if newly_bound:
                cleaned = save(newly_bound)
                if cleaned.returncode:
                    failures.append(f'Removing the new key failed (exit {cleaned.returncode}): ' + ' '.join(redact(cleaned.stderr or cleaned.stdout).strip().splitlines()))
            if changes:
                rollback = directory(state) / 'search-rollback.json'
                write_json(rollback,{'options':original.get('options',{})})
                restored = subprocess.run(command(state,'update',state.name,'--settings-file',str(rollback)),**child)
                rollback.unlink(missing_ok=True)
                if restored.returncode:
                    failures.append(f'Restoring the previous Web Search settings failed (exit {restored.returncode}).')
            now = operations.options(json.loads((state / 'config.json').read_text()).get('options'))['web_access']['providers']
            prior = {name:old_keys.get(name,'') for name in providers if name != 'searxng' and
                     name in now and now[name]['endpoint'] == providers[name]['endpoint']}
            restored = save(prior)
            if restored.returncode:
                failures.append(f'Restoring the previous keys failed (exit {restored.returncode}): ' + ' '.join(redact(restored.stderr or restored.stdout).strip().splitlines()))
            detail += ' ' + (' '.join(failures) if failures else 'Previous Web Search settings and keys were restored.')
            return subprocess.CompletedProcess([],result.returncode,stderr=detail)
        return subprocess.CompletedProcess([],0,stdout=redact(result.stdout),stderr=redact(result.stderr))


def run_job(state, revision, lock_fd, keys=None, clear_keys=()):
    keys = keys or {}
    path = directory(state)
    with os.fdopen(lock_fd, 'a+'), ExitStack() as scope:
        job = json.loads((path / 'job.json').read_text())
        try:
            # The CLI also inherits the receipt lock: killing this runner cannot
            # falsely report completion while its lifecycle child still runs.
            request = json.loads((path / 'request.json').read_text())
            if request.get('skill_import'):
                scope.enter_context(operation_locks.sandbox(state.name,'add skills to'))
                settings_plan.check(state,revision)
                identifiers = browser_features.import_skills(request['skill_import'])
                changes = json.loads((path / 'changes.json').read_text())
                changes['library_skills'] = identifiers
                changes['expected_library_skills'] = {row['id']:row['digest'] for row in request['skill_import']['rows']}
                write_json(path / 'changes.json', changes)
            if request.get('operation', 'update') == 'update':
                argv = ['update', Path(state).name, '--settings-file', str(path / 'changes.json'), '--revision', revision]
            elif request['operation'] == 'install-system-packages':
                from . import system_packages
                argv = ['install-system-packages', Path(state).name, '--revision', revision, *system_packages.package_names(request['packages'])]
            elif request['operation'] in ('profile-fork', 'profile-apply'):
                argv = [request['operation'], Path(state).name, '--settings-revision', revision]
                if request['operation'] == 'profile-fork':
                    argv.extend(['--directory', request['destination']])
                else:
                    argv.extend(['--revision', request['profile_revision']])
            else:
                raise ValueError('Unknown browser operation. Review the requested action again.')
            changes_file = path / 'changes.json'
            changes = json.loads(changes_file.read_text()) if request.get('operation', 'update') == 'update' and changes_file.exists() else None
            child = operation_locks.factory_child(state.name)
            child['pass_fds'] = tuple(dict.fromkeys((*child.get('pass_fds',()),lock_fd)))
            result = (apply_search(state,argv,keys,revision,lock_fd,changes,clear_keys) if keys or clear_keys else
                      subprocess.run(command(state, *argv), **child))
            if keys or clear_keys:
                diagnostic = getattr(result,'stderr','') or getattr(result,'stdout','') or ''
                for secret in keys.values():
                    if secret:
                        diagnostic = diagnostic.replace(secret, '[redacted]')
                if diagnostic:
                    print(diagnostic, flush=True)
            job.update(status='succeeded' if result.returncode == 0 else 'failed', exit_code=result.returncode)
            if result.returncode:
                lines = (path / 'job.log').read_text(errors='replace').strip().splitlines()
                detail = lines[-1] if lines else 'No diagnostic output.'
                detail = re.sub(r'^(?:Error: |Update command exited with status -?\d+: )+', '', detail)
                job['error'] = f'{job.get("title", "Settings change")} failed (exit {result.returncode}). ' + detail
        except Exception as error:
            detail = str(error)
            for secret in keys.values():
                if secret:
                    detail = detail.replace(secret,'[redacted]')
            job.update(status='failed', error=f'Could not run {job.get("title", "the settings change")}: {detail}. See {path / "job.log"}.')
        write_json(path / 'job.json', job)


class Shell:
    def __init__(self, state):
        self.state = Path(state)
        self.url = ''
        self.bearer = secrets.token_urlsafe(32)
        self.pair_code = None
        self.plan = None
        self.tasks = set()
        self.skill_discovery = None
        self.discovery_owner = None
        self.discovery_task = None
        self.discovery_request = None
        # Keep a running server's protocol and assets together across upgrades.
        self.assets = {name: (ASSETS / name).read_bytes() for name in ('panel.html','panel.js','panel.css','brand.css')}

    def pair(self):
        self.pair_code = secrets.token_urlsafe(32)
        return self.url + '/#pair=' + self.pair_code

    async def snapshot(self):
        editor = await asyncio.to_thread(browser_editor.runtime, self.state)
        job = job_status(self.state)
        config = json.loads((self.state / 'config.json').read_text())
        network = job.get('network_before', config.get('network', 'allowlist')) if job and job['status'] == 'running' else config.get('network', 'allowlist')
        controls = job.get('controls_before') if job and job['status'] == 'running' else None
        controls = controls or settings_controls.describe(config,self.state)
        if self.skill_discovery:
            next(group for group in controls if group['id'] == 'skills')['children'].append(self.skill_discovery['descriptor'])
        return {'name': self.state.name, 'network': network,
                'controls': controls,
                'editor': editor['url'] if editor else None, 'job': job}

    async def preview(self, body):
        if set(body) != {'section','values'} or not isinstance(body['section'],str) or not isinstance(body['values'],dict):
            raise ValueError('Choose a settings section and its values, then review the change.')
        return await asyncio.to_thread(self.prepare_preview, body)

    def prepare_preview(self, body):
        import tempfile
        # Translating a partial form and reviewing its merged options is one
        # operation. The CLI inherits this lock; unrelated callers cannot edit
        # the saved options between translation and revision capture.
        with operation_locks.sandbox(self.state.name, 'review browser settings for'):
            config = json.loads((self.state/'config.json').read_text())
            if body['section'] == 'profile':
                return self.prepare_profile(config, body['values'])
            if body['section'].startswith('skills-candidates:'):
                prepared = self.prepare_skill_import(config, body)
            else:
                prepared = settings_controls.prepare(config,self.state,body['section'],body['values'])
            if prepared.get('web_keys') or prepared.get('clear_keys'):
                if not (operations.sandbox.inspect(config, operations.sandbox.names(config)[0]) or {}).get('State', {}).get('Running'):
                    raise ValueError('Start this sandbox before adding or removing Web Search API keys, then review again.')
            with tempfile.TemporaryDirectory(prefix='preview-', dir=directory(self.state)) as temporary:
                path = Path(temporary) / 'settings.json'
                if prepared['operation'] == 'update':
                    write_json(path,prepared['changes'])
                    argv = ['update',self.state.name,'--settings-file',str(path),'--preview']
                else:
                    argv = ['install-system-packages',self.state.name,'--preview',*prepared['packages']]
                result = subprocess.run(command(self.state,*argv),capture_output=True,text=True,
                                        **operation_locks.factory_child(self.state.name))
            if result.returncode:
                raise ValueError(f'Cannot review {prepared["title"]} (exit {result.returncode}): '
                                 + (result.stderr or result.stdout).strip())
            plan = {**prepared, **json.loads(result.stdout), 'id': secrets.token_hex(16)}
            if prepared.get('web_keys') and not prepared['changes']:
                plan.update(runtime_effect='credentials', notes=['Updates Web Search API keys without replacing the main agent sandbox.'])
            if prepared.get('skill_import'):
                plan.update(runtime_effect='replace')
                if prepared.get('skill_replacements'):
                    plan['notes'].append('Replaces the installed versions of: ' + ', '.join(prepared['skill_replacements']) + '.')
            plan.setdefault('completion', prepared['title'] + ' updated.')
            if plan['runtime_effect'] == 'none' and not prepared.get('changes'):
                plan['notes'] = ['No ' + prepared['title'].lower() + ' settings changed.']
            return plan

    def prepare_skill_import(self, config, body):
        reviewed = self.skill_discovery
        values = body['values']
        if not reviewed or body['section'] != reviewed['descriptor']['id'] or set(values) != {'selected'}:
            raise ValueError('This skill discovery is no longer current. Find skills again before importing.')
        selected = values['selected']
        choices = {row['id']:row for row in reviewed['rows'] if not row.get('error')}
        if not isinstance(selected, list) or not selected or any(not isinstance(key,str) or key not in choices for key in selected):
            raise ValueError('Select at least one valid skill from this discovery.')
        rows = [choices[key] for key in dict.fromkeys(selected)]
        names = [row['name'] for row in rows]
        if len(names) != len(set(names)):
            raise ValueError('Select only one version of each skill name.')
        conflicts = set(names) & {row['name'] for row in config.get('extra_skills', [])}
        return dict(operation='update', title='Add skills', changes={'library_skills':[], 'remove_skills':sorted(conflicts)},
                    skill_import=dict(source=reviewed['source'], ref=reviewed['ref'], rows=rows),
                    skill_replacements=sorted(conflicts),
                    summary=[dict(label='Skills to add or update', type='multi', before=[], after=names)],
                    completion='Skills added to this sandbox and its skill library.')

    def prepare_profile(self, config, values):
        plan = {'revision': settings_plan.revision(self.state), 'id': secrets.token_hex(16),
                'runtime_effect': 'replace'}
        if not config.get(profile_edit.EDIT):
            if (not isinstance(values, dict) or set(values) != {'destination'}
                    or not isinstance(values['destination'], str) or not values['destination'].strip()):
                raise ValueError('Enter a new or empty folder in Folder for editable copy.')
            folder, _ = profile_edit.fork_destination(config, self.state, values['destination'].strip())
            return {**plan, 'operation': 'profile-fork', 'destination': str(folder),
                    'title': profile_edit.MAKE_EDITABLE.removesuffix('…'), 'completion': 'Editable profile ready.',
                    'notes': [f'Factory will attach {folder} as {profile_edit.PATH} in the sandbox.',
                              *profile_edit.consequences(config)]}
        if values != {}:
            raise ValueError('Review profile changes uses the attached profile folder and accepts no other settings. Reload the form.')
        reviewed = operations.Service(self.state.parent).review_profile(self.state.name)
        return {**plan, 'operation': 'profile-apply', 'title': profile_edit.APPLY_CHANGES,
                'completion': 'Profile changes applied.', 'profile_revision': reviewed['revision'],
                'runtime_effect': 'replace' if reviewed['changes'] else 'none',
                'notes': (['Factory builds images first, then prepares services before replacing the main agent sandbox.',
                           *profile_edit.consequences(config, reviewed)] if reviewed['changes'] else
                          ['These files match the applied profile. There are no changes to apply.']),
                **{key: reviewed[key] for key in ('changes', 'diff', 'added_services', 'removed_services',
                                                  'replaced_services', 'retained_volumes', 'shared_with')}}

    async def route(self, target, body):
        if target == '/pair':
            if set(body) != {'code'} or not isinstance(body['code'], str) or not self.pair_code or not secrets.compare_digest(body['code'], self.pair_code):
                raise PermissionError('This browser link has expired or was already used. Open the sandbox again from Factory.')
            self.pair_code = None
            return {'token': self.bearer}
        if target == '/state' and body == {}:
            return await self.snapshot()
        if target == '/skills-discover':
            if set(body) not in ({'source','ref'},{'source','ref','request'}) or ('request' in body and not isinstance(body['request'],str)):
                raise ValueError('Find skills accepts a source and an optional branch, tag or commit.')
            self.discovery_request = body.get('request')
            owner = self.discovery_owner = object()
            if self.discovery_task:
                self.discovery_task.cancel()
                await asyncio.gather(self.discovery_task, return_exceptions=True)
            if self.discovery_owner is not owner:
                raise ValueError('A newer skill discovery replaced this one. Use the latest results.')
            task = self.discovery_task = asyncio.create_task(self.discover_skills(body['source'], body['ref']))
            self.tasks.add(task)
            try:
                rows = await task
            except asyncio.CancelledError:
                if self.discovery_owner is not owner:
                    raise ValueError('A newer skill discovery replaced this one. Use the latest results.') from None
                raise
            finally:
                self.tasks.discard(task)
                if self.discovery_task is task:
                    self.discovery_task = None
            if self.discovery_owner is not owner:
                raise ValueError('A newer skill discovery replaced this one. Use the latest results.')
            descriptor = dict(id='skills-candidates:' + secrets.token_hex(16), label='Choose skills to add', icon='skills',
                fields=[{**browser_features.field('selected','Skills','multi',[]),
                         'choices':[(row['name'] + ' · ' + row['folder'],row['id']) for row in rows if not row.get('error')]}],
                action='import-skills', action_label='Review selected skills',
                help='Selected skills are validated and saved to your library, then added to this sandbox. '
                     'Importing a skill does not run its code on your computer.',
                errors=[row['name'] + ': ' + row['error'] for row in rows if row.get('error')])
            self.skill_discovery = dict(source=body['source'].strip(), ref=body['ref'].strip(), rows=rows, descriptor=descriptor)
            return descriptor
        if target == '/skills-cancel':
            if set(body) != {'request'} or not isinstance(body['request'],str):
                raise ValueError('Cancel skill discovery requires its request identifier.')
            if body['request'] == self.discovery_request:
                self.discovery_owner = None
                if self.discovery_task:
                    self.discovery_task.cancel()
                    await asyncio.gather(self.discovery_task,return_exceptions=True)
            return {'cancelled':True}
        if target == '/preview':
            # A superseded request cannot publish a plan after a later request.
            owner = object()
            self.plan = owner
            plan = await self.preview(body)
            if self.plan is not owner:
                raise ValueError('A newer review replaced this one. Review the selected settings again.')
            self.plan = plan
            public = ('id','title','operation','notes','runtime_effect','summary','packages','instructions')
            if plan.get('operation') == 'profile-apply':
                public += ('changes','diff','added_services','removed_services','replaced_services','retained_volumes','shared_with')
            return {key:plan[key] for key in public if key in plan}
        if target == '/apply':
            if not isinstance(self.plan, dict) or body != {'plan': self.plan['id']}:
                raise ValueError('This review is no longer current. Review the change again before applying.')
            settings_plan.check(self.state, self.plan['revision'])
            if self.plan['runtime_effect'] == 'none':
                notes = self.plan['notes']
                self.plan = None
                return {'job': None, 'notes': notes}
            job = start_job(self.state, self.plan)
            if self.plan.get('skill_import'):
                self.skill_discovery = None
            self.plan = None
            return {'job': job}
        raise ValueError(f'Unknown browser control request {target!r}. Reload the Factory toolbar.')

    async def discover_skills(self, source, ref):
        from . import skill_library
        if not isinstance(source,str) or not source.strip() or not isinstance(ref,str):
            raise ValueError('Enter a Git repository URL or an existing skill folder; the revision must be text.')
        source = skill_library.skill_source_url(source.strip())
        argv = command(self.state,'skill','discover',source,'--json')
        if ref.strip():
            argv.extend(['--ref',ref.strip()])
        with tempfile.TemporaryDirectory(prefix='skill-discovery-',dir=directory(self.state)) as staging:
            spawn = asyncio.create_task(asyncio.create_subprocess_exec(*argv,stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,start_new_session=True,env={**os.environ,'TMPDIR':staging}))
            try:
                process = await asyncio.shield(spawn)
                stdout, stderr = await process.communicate()
            except asyncio.CancelledError:
                # Git can already be running while asyncio is attaching the CLI's pipes.
                # Keep the process handle so cancellation can stop their whole group.
                while not spawn.done():
                    try:
                        await asyncio.shield(spawn)
                    except asyncio.CancelledError:
                        continue
                process = spawn.result()
                def kill(sig):
                    try:
                        os.killpg(process.pid,sig)
                    except ProcessLookupError:
                        pass
                async def reap():
                    if process.returncode is None:
                        kill(signal.SIGTERM)
                    try:
                        # Same closing allowance as serve(), within stop()'s
                        # fifteen-second supervisor deadline.
                        await asyncio.wait_for(process.communicate(),5)
                    except asyncio.TimeoutError:
                        kill(signal.SIGKILL)
                        await process.communicate()
                cleanup = asyncio.create_task(reap())
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        kill(signal.SIGKILL)
                await cleanup
                raise
        if process.returncode:
            raise ValueError(f'Cannot find skills (exit {process.returncode}): {stderr.decode(errors="replace").strip()}. Correct the source and retry.')
        try:
            return browser_features.public_skills(json.loads(stdout))
        except (ValueError,TypeError) as error:
            raise ValueError(f'Cannot read skill discovery results: {error}. Retry the source.') from None

    def response_headers(self):
        # Reading the runtime record is sufficient for CSP. Readiness remains
        # checked independently by snapshot(); these origins carry no authority.
        origins = []
        try:
            runtime = json.loads((self.state / 'browser-editor-runtime.json').read_text())
            origins = [runtime[key] for key in ('url', 'hub_url') if runtime.get(key)]
        except (OSError, ValueError, KeyError):
            try:
                saved = json.loads((self.state / 'editor-address.json').read_text())
                if saved.get('port'):
                    origins = [('https' if self.url.startswith('https:') else 'http') + '://' +
                               editor_settings.authority(saved['address'], saved['port'])]
            except (OSError, ValueError, KeyError):
                pass
        frame_sources = ' '.join(origins) or "'none'"
        return {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                'Referrer-Policy': 'no-referrer', 'Cross-Origin-Opener-Policy': 'same-origin',
                'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                    "frame-src " + frame_sources + "; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"}

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            await self.reply(reader, writer)
        except asyncio.CancelledError:
            # Shutdown must not wait for a TLS peer's close-notify response.
            writer.transport.abort()
            raise
        finally:
            self.tasks.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def reply(self, reader, writer):
        data = b'{"error":"Browser control request was interrupted. Retry the request."}'
        status, content_type = 200, 'application/json'
        try:
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 60)
            parsed = urlsplit(self.url)
            try:
                headers = browser_editor.validate_head(head, parsed.netloc, parsed.scheme)
            except ValueError as error:
                raise ValueError(f'Browser control request rejected: {error}. Open the sandbox again from Factory.') from error
            method, target, _ = head.decode('ascii').split('\r\n', 1)[0].split(' ')
            if method == 'GET' and target in ('/', '/panel.js', '/panel.css', '/brand.css'):
                name = 'panel.html' if target == '/' else target[1:]
                content_type = {'html': 'text/html; charset=utf-8', 'js': 'text/javascript; charset=utf-8', 'css': 'text/css; charset=utf-8'}[name.rsplit('.', 1)[1]]
                data = self.assets[name]
            elif method == 'POST':
                if headers.get('origin') != self.url or headers.get('content-type') != 'application/json':
                    raise PermissionError('Factory controls require a request from this toolbar with JSON content.')
                if target != '/pair' and not secrets.compare_digest(headers.get('authorization',''), 'Bearer ' + self.bearer):
                    raise PermissionError('This page is not connected to Factory. Open the sandbox again from Factory.')
                length = int(headers.get('content-length', '0'))
                # Pair is the sole unauthenticated POST and carries one fixed
                # 43-character code. Authenticated settings have no length cap.
                if target == '/pair' and length > 256:
                    raise ValueError('Pairing requires a JSON object containing only the 43-character code from the Factory link.')
                body = json.loads(await asyncio.wait_for(reader.readexactly(length), 60))
                if not isinstance(body, dict):
                    raise ValueError('Browser control request must be a JSON object.')
                if target == '/export-settings':
                    if body:
                        raise ValueError('Export settings downloads this sandbox’s saved settings and accepts no other values.')
                    await self.export_settings(writer)
                    return
                data = json.dumps(await self.route(target, body)).encode()
            else:
                status, data = 404, b'{"error":"No such browser control. Reload the Factory toolbar."}'
        except (PermissionError, ValueError, OSError, KeyError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError) as error:
            status = 403 if isinstance(error, PermissionError) else 400
            data = json.dumps({'error': str(error) or 'Browser control request timed out while reading HTTP headers or body. Retry the request.'}).encode()
        except Exception as error:
            status, data = 500, json.dumps({'error': f'Factory browser control failed: {error}. Check browser-controls/server.log.'}).encode()
        headers = self.response_headers()
        headers.update({'Content-Type': content_type, 'Content-Length': str(len(data)), 'Connection': 'close'})
        writer.write((f'HTTP/1.1 {status} Response\r\n' + ''.join(f'{key}: {value}\r\n' for key, value in headers.items()) + '\r\n').encode() + data)
        await writer.drain()

    async def export_settings(self, writer):
        # Keep archive preparation off the event loop. Its private stream stays
        # alive until the worker finishes, including when the page disconnects.
        with tempfile.TemporaryFile('w+b') as archive:
            worker = asyncio.create_task(asyncio.to_thread(
                operations.Service(self.state.parent).export_settings, self.state.name, archive))
            try:
                result = await asyncio.shield(worker)
            except asyncio.CancelledError:
                await worker
                raise
            length = archive.tell()
            archive.seek(0)
            headers = self.response_headers()
            headers.update({'Content-Type': 'application/zip', 'Content-Length': str(length),
                            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(self.state.name + '-settings.zip', safe=''),
                            'X-Factory-Export-Notices': json.dumps(result['notices'], ensure_ascii=True),
                            'Connection': 'close'})
            try:
                writer.write(('HTTP/1.1 200 OK\r\n' + ''.join(f'{key}: {value}\r\n' for key, value in headers.items()) + '\r\n').encode())
                while chunk := archive.read(65536):
                    writer.write(chunk)
                    await writer.drain()
            except OSError as error:
                # A failed download already has response headers. Do not append
                # a second JSON HTTP response to the partial archive.
                print(f'Settings download for {self.state.name} interrupted: {error}', file=sys.stderr, flush=True)



async def serve(state, ready):
    shell = Shell(state)
    preferences = editor_settings.load(state)
    address, editor_port = editor_settings.connection(state, preferences)
    # Reserve through the editor's own address policy so both origins use the
    # same host, without treating an explicit address as its automatic choice.
    editor_settings.remember_connection(state, preferences, address, editor_port)
    saved_path = state / 'editor-address.json'
    saved = json.loads(saved_path.read_text()) if saved_path.exists() else {}
    previous = urlsplit(saved.get('toolbar_origin', ''))
    port = previous.port if previous.hostname == address else 0
    context = editor_settings.tls_context(preferences)
    # Do not silently change a saved toolbar address: a collision is actionable.
    server = await asyncio.start_server(shell.handle, host_platform.listen_address(address), port or 0, ssl=context, limit=16384)
    shell.url = ('https' if context else 'http') + '://' + editor_settings.authority(address, server.sockets[0].getsockname()[1])
    write_json(saved_path, {**saved, 'toolbar_origin': shell.url})
    task = asyncio.current_task()
    for signum in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(signum, task.cancel)
    socket_path = host_platform.control_path(state / 'browser-controls')
    socket_path.unlink(missing_ok=True)

    async def ipc(reader, writer):
        request = asyncio.current_task()
        shell.tasks.add(request)
        try:
            action = (await reader.readline()).decode().strip()
            if action == 'pair':
                writer.write((shell.pair() + '\n').encode())
            elif action == 'stop':
                writer.write(b'stopping\n')
                task.cancel()
            await writer.drain()
        finally:
            writer.close()
            shell.tasks.discard(request)

    ipc_server = await asyncio.start_unix_server(ipc, str(socket_path))
    socket_path.chmod(0o600)
    identity = state.stat().st_ino
    try:
        write_json(directory(state) / 'server-version.json', {'code':code_revision()})
        ready(shell.pair())
        while state.exists() and state.stat().st_ino == identity:
            os.utime(socket_path, None)
            os.utime(socket_path.parent, None)
            await asyncio.sleep(1)
    finally:
        server.close()
        ipc_server.close()
        requests = list(shell.tasks)
        for request in requests:
            request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)
        if hasattr(server, 'abort_clients'):
            server.abort_clients()
        # Unfinished TLS handshakes have no handler to cancel. Leave time within
        # stop()'s existing 15-second allowance for the server process to exit;
        # closing its remaining sockets cannot discard an accepted job.
        try:
            await asyncio.wait_for(asyncio.gather(server.wait_closed(), ipc_server.wait_closed()), 5)
        except asyncio.TimeoutError:
            pass
        socket_path.unlink(missing_ok=True)


def main():
    action, state, value, lock_fd = sys.argv[1:]
    state = Path(state)
    if action == 'apply':
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        run_job(state, value, int(lock_fd), payload.get('keys',payload), payload.get('remove',[]))
        return
    with os.fdopen(int(lock_fd), 'a+'):
        (directory(state) / 'server.pid').write_text(str(os.getpid()))
        def ready(url):
            os.write(int(value), (url + '\n').encode())
            os.close(int(value))
        try:
            asyncio.run(serve(state, ready))
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass


if __name__ == '__main__':
    main()

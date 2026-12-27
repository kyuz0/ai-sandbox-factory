"""Detached host settings jobs shared by the browser, terminal and CLI."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import subprocess

from . import browser_features, host_platform, operation_locks, operations, settings_batch, settings_controls, settings_plan
from .sandbox_options import write_json


class DispatchUncertain(ValueError):
    """A spawned worker may have accepted its input; its effects need inspection."""


def directory(state):
    path = Path(state) / 'browser-controls'
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def locked(path):
    with path.open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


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
    if job.get('operation') == 'batch':
        result = settings_batch.read_result(state, job['id'])
        if result:
            job['steps'] = result['steps']
            if not running and job['status'] == 'interrupted' and result.get('status') in ('succeeded', 'failed', 'uncertain'):
                job.update(status=result['status'], exit_code=0 if result['status'] == 'succeeded' else 1)
                if result['status'] == 'succeeded':
                    job.pop('error', None)
                else:
                    job['error'] = result.get('error') or 'The combined settings update failed. Review its completed and remaining changes before retrying.'
            if not running:
                for step in job['steps']:
                    if step['status'] == 'running':
                        step['status'] = 'uncertain'
    if job.get('status') in ('failed', 'uncertain') and operation_locks.in_use(Path(state).name):
        job['error'] += ' Factory is still finishing an operation for this sandbox. Wait for it before retrying.'
    if job['status'] in ('failed','interrupted','uncertain'):
        job['output'] = diagnostic_output(state)
    return job


def diagnostic_output(state):
    try:
        with (directory(state) / 'job.log').open('rb') as log:
            size = log.seek(0, 2)
            log.seek(max(0, size - 65536))
            return ('[Earlier output omitted]\n' if size > 65536 else '') + log.read().decode(errors='replace')
    except OSError:
        return ''


@contextmanager
def claim_slot(state):
    """Reserve the shared worker slot before a settings request is claimed."""
    path = directory(state)
    with (path / 'job.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('An update is already running for this sandbox. Wait for its result.') from None
        yield lock.fileno()


def start_job(state, plan, *, lock_fd=None, identifier=None, request_binding=None, manager_job=None, editor_private=None,
              search_handoff=None):
    if search_handoff is not None and (not manager_job or request_binding or plan.get('web_keys')):
        raise ValueError('Private Web Search handoff requires its independently admitted settings job.')
    path = directory(state)
    with ExitStack() as scope:
        scope.enter_context(operation_locks.sandbox(Path(state).name, 'start the settings update for'))
        if lock_fd is None:
            lock_fd = scope.enter_context(claim_slot(state))
        identifier = identifier or secrets.token_hex(16)
        changes = plan.get('changes', {})
        replaces_editor = isinstance(changes, dict) and changes.get('expected_aws_installation') == 'restart'
        if plan.get('operation', 'update') in ('update', 'batch'):
            write_json(path / 'changes.json', plan.get('changes', {}))
        request = {key:plan[key] for key in ('operation','scratch','packages','destination','profile_revision','skill_import',
                                             'profile','groups','sections','clear_keys','prompt','editor') if key in plan}
        if request_binding and manager_job:
            raise ValueError('A settings job cannot use both model-request and web-review authority.')
        if manager_job:
            from .manager_store import identifier as valid_identifier
            request['manager_job'] = valid_identifier(manager_job)
        if request_binding:
            request['settings_request'] = request_binding
        write_json(path / 'request.json', request)
        job = {'id': identifier, 'status': 'running',
            'operation': plan.get('operation', 'update'),
            **({'request_id': request_binding['id']} if request_binding else {}),
            'network_before': json.loads((Path(state) / 'config.json').read_text()).get('network', 'allowlist'),
            # A durable receipt records saved values, not current hardware choices.
            # Driver probes must stay outside worker admission and its handoff.
            'controls_before': settings_controls.describe(json.loads((Path(state) / 'config.json').read_text()),state,
                                                         discover_gpus=False),
            'title': plan.get('title','Settings'), 'effect': 'replace' if replaces_editor else plan['runtime_effect'],
            'completion': plan.get('completion','Settings updated.')}
        write_json(path / 'job.json', job)
        process, handoff = None, False
        try:
            with (path / 'job.log').open('w') as log:
                child = operation_locks.factory_child(Path(state).name)
                child['pass_fds'] = tuple(dict.fromkeys((*child.get('pass_fds', ()), lock_fd)))
                process = subprocess.Popen(host_platform.python_command('ai_sandbox_factory.browser_shell',
                    'apply', str(state), plan['revision'], str(lock_fd), *([manager_job] if manager_job else [])),
                    stdin=subprocess.PIPE, text=True, stdout=log, stderr=log, start_new_session=True,
                    **child)
                try:
                    host_platform.reap_background(process)
                except Exception:
                    # Input is still withheld. Reap the owned child before
                    # closing stdin, so EOF cannot authorize an unowned worker.
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    process.wait()
                    process.stdin.close()
                    raise
                handoff = True
                try:
                    process.stdin.write(json.dumps({'keys':plan.get('web_keys', {}) if search_handoff is None else search_handoff,
                                                    'remove':plan.get('clear_keys',[]),
                                                    'editor_private':plan.get('editor_private',{}) if editor_private is None else editor_private}))
                finally:
                    process.stdin.close()
        except Exception as error:
            if process is not None and handoff:
                raise DispatchUncertain(f'Worker {identifier} was spawned, but its startup acknowledgement was not confirmed: {error}. Check its saved result before retrying; its effects must not be repeated automatically.') from error
            message = f'Could not start {plan.get("title", "the settings change")}: {error}. Retry after correcting the reported cause.'
            write_json(path / 'job.json', {'id': identifier, 'status': 'failed', 'error': message})
            raise ValueError(message) from error
        # This is a launch acknowledgement. The worker owns subsequent status;
        # reading its rotating file here can race a valid result replacement.
        return job


def apply_search(state, argv, keys, revision, lock_fd, changes, clear_keys=()):
    """Keep settings/key updates and their rollback under one lifecycle lock."""
    with operation_locks.sandbox(state.name, 'update Web Search in'):
        settings_plan.check(state, revision)
        original = json.loads((state / 'config.json').read_text())
        child = operation_locks.factory_child(state.name)
        child['pass_fds'] = tuple(dict.fromkeys((*child.get('pass_fds', ()), lock_fd)))
        exported = subprocess.run(command(state,'web-key',state.name,'--export-keys'),
                                  stdin=subprocess.DEVNULL,capture_output=True,text=True,**child)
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


def run_job(state, revision, lock_fd, keys=None, clear_keys=(), *, manager_job=None, editor_private=None):
    keys = keys or {}
    editor_private = {} if editor_private is None else editor_private
    redactions = [value for value in (*keys.values(), *(editor_private.values() if isinstance(editor_private, dict) else ())) if isinstance(value,str) and value]
    from . import cli_support
    for value in redactions:
        cli_support.remember_secret(value)
    path = directory(state)
    with os.fdopen(lock_fd, 'a+'), ExitStack() as scope:
        job = json.loads((path / 'job.json').read_text())
        request = {}
        from . import settings_requests
        binding = None
        manager_owned = bool(manager_job)
        try:
            if not isinstance(editor_private, dict):
                raise ValueError('The editor worker credential handoff must be a JSON object. No changes were started.')
            # The CLI also inherits the receipt lock: killing this runner cannot
            # falsely report completion while its lifecycle child still runs.
            request = json.loads((path / 'request.json').read_text())
            if request.get('operation') == 'scratch' and not request.get('settings_request'):
                raise ValueError('A scratch VM request requires its approved request receipt.')
            manager_owned = manager_owned or bool(request.get('manager_job'))
            try:
                binding = settings_requests.worker_binding(state, job)
            except (OSError, ValueError) as error:
                if job.get('request_id') or request.get('settings_request'):
                    raise ValueError(f'Cannot verify the approved settings-request receipt: {error}. Review the request again') from error
            changes_file = path / 'changes.json'
            changes = json.loads(changes_file.read_text()) if request.get('operation', 'update') in ('update', 'batch') and changes_file.exists() else None
            if manager_job or request.get('manager_job'):
                from . import manager_jobs, search_credentials
                if (not manager_job or request.get('manager_job') != manager_job or job['id'] != manager_job
                        or binding or job.get('request_id') or request.get('settings_request')
                        or list(clear_keys) != request.get('clear_keys', [])):
                    raise ValueError('The web worker authority does not match its admitted job. Review the current settings before retrying.')
                store = manager_jobs.verify(state, manager_job, {**request, 'changes': changes}, revision)
                search_credentials.worker_keys(store, manager_job, keys)
            if binding or job.get('request_id') or request.get('settings_request'):
                if editor_private:
                    raise ValueError('Settings-request authority cannot carry editor credentials. No changes were started.')
                operation = request.get('operation', 'update')
                allowed = {'operation', 'settings_request'} | ({'packages'} if operation == 'install-system-packages' else
                    {'scratch'} if operation == 'scratch' else
                    {'packages', 'groups', 'sections', 'clear_keys'} if operation == 'batch' else set())
                if (not binding or request.get('settings_request') != binding or job.get('request_id') != binding.get('id')
                        or job['id'] != binding.get('job') or set(request) != allowed or keys or clear_keys):
                    raise ValueError('The settings-request worker input changed. Review the request again before applying it.')
                settings_requests.verify_worker(state, binding,
                    settings_requests.execution({**request, 'changes': changes}), revision)
            if request.get('skill_import') and request.get('operation') != 'batch':
                scope.enter_context(operation_locks.sandbox(state.name,'add skills to'))
                settings_plan.check(state,revision)
                identifiers = browser_features.import_skills(request['skill_import'])
                changes = json.loads((path / 'changes.json').read_text())
                changes['library_skills'] = identifiers
                from . import skill_library
                changes['expected_library_skills'] = {row['id']:skill_library.selection_revision(row) for row in request['skill_import']['rows']}
                write_json(path / 'changes.json', changes)
            if request.get('operation') in ('batch', 'scratch'):
                argv = None
            elif request.get('operation', 'update') == 'update':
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
            child = operation_locks.factory_child(state.name)
            child['pass_fds'] = tuple(dict.fromkeys((*child.get('pass_fds',()),lock_fd)))
            if request.get('operation') == 'scratch':
                from . import scratch_dispatch
                scratch_dispatch.execute(state, binding, request['scratch'])
                result = subprocess.CompletedProcess([], 0)
            elif request.get('operation') == 'batch':
                executable = host_platform.python_command('ai_sandbox_factory.settings_batch',
                    str(state), revision, job['id'], str(lock_fd), *([manager_job] if manager_job else []))
                result = subprocess.run(executable, input=json.dumps({'plan': {**request, 'changes': changes}, 'keys': keys, 'editor_private':editor_private}),
                                        text=True, **child)
                receipt = settings_batch.read_result(state, job['id'])
                if receipt:
                    job['steps'] = receipt['steps']
                elif not result.returncode:
                    raise ValueError(f'Settings job {job["id"]} returned success without its execution receipt. Review current settings before retrying.')
            else:
                result = (apply_search(state,argv,keys,revision,lock_fd,changes,clear_keys) if keys or clear_keys else
                          subprocess.run(command(state, *argv), **child))
            if keys or clear_keys:
                diagnostic = getattr(result,'stderr','') or getattr(result,'stdout','') or ''
                for secret in redactions:
                    if secret:
                        diagnostic = diagnostic.replace(secret, '[redacted]')
                if diagnostic:
                    print(diagnostic, flush=True)
            job.update(status='succeeded' if result.returncode == 0 else 'failed', exit_code=result.returncode)
            if request.get('operation') == 'batch' and receipt and receipt['status'] == 'uncertain':
                job.update(status='uncertain', error=receipt['error'])
            if result.returncode:
                lines = (path / 'job.log').read_text(errors='replace').strip().splitlines()
                detail = lines[-1] if lines else 'No diagnostic output.'
                detail = re.sub(r'^(?:Error: |Update command exited with status -?\d+: )+', '', detail)
                if job['status'] != 'uncertain':
                    job['error'] = f'{job.get("title", "Settings change")} failed (exit {result.returncode}). ' + detail
        except Exception as error:
            detail = str(error)
            for secret in redactions:
                if secret:
                    detail = detail.replace(secret,'[redacted]')
            job.update(status='failed', error=f'Could not run {job.get("title", "the settings change")}: {detail}. See {path / "job.log"}.')
        if job['status'] in ('failed', 'uncertain'):
            job['output'] = diagnostic_output(state)
        write_json(path / 'job.json', job)
        if manager_job:
            from . import manager_jobs
            store = manager_jobs.Store(Path(state).parent)
            manager_jobs.adopt_terminal(store, manager_job, state)
            # A child that progressed or finalized wins over an older parent.
            manager_jobs.publish(store, manager_job, {**job, 'status': 'failed',
                'error': job.get('error', 'The worker returned without starting the admitted settings execution. Review current settings before retrying.')},
                expected=('admitted',))
        if binding and not manager_owned:
            settings_requests.completed(state, binding, job)
            return binding


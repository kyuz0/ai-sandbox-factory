"""Finite web adapters around Factory's existing sandbox lifecycle owners."""
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
import fcntl
import io
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time
from urllib.parse import urlsplit

from . import browser_editor, browser_shell, cli_support, editor_settings, host_platform, manager_jobs, manager_maintenance, manager_packages, manager_service_data, operation_locks, operations, primary_workspace, sandbox, settings_plan
from .manager_store import Store, identifier, sandbox_instance
from . import manager_scratch

ACTIONS = {'repair': 'Repair connections', 'start': 'Start sandbox', 'stop': 'Stop sandbox', 'delete': 'Delete sandbox', 'open': 'Open editor',
           'open-browser': 'Open with browser editor', manager_packages.ACTION: manager_packages.TITLE,
           **manager_maintenance.ACTIONS, **manager_service_data.ACTIONS, **manager_scratch.ACTIONS}
EDITOR_ACTIONS = ('open', 'open-browser')
DIAGNOSTIC_BYTES = 65536


def digest(plan):
    return manager_jobs.digest({key: plan[key] for key in ('action', 'containers', 'editor_revision', 'maintenance', 'installation',
                                                          'service_data', 'scratch', 'scratch_revision', 'preserve_activity') if key in plan})


def diagnostic(text):
    text = cli_support.redact(text)
    text = re.sub(r'(?i)((?:proxy-)?authorization\s*[:=]\s*)(?:(?:bearer|basic)\s+)?[^\s,"\'}]+', r'\1[redacted]', text)
    return operations.safe_text(re.sub(r'(#pair=)[A-Za-z0-9_-]+', r'\1[redacted]', text))


def check_editor(state, plan):
    if plan['action'] in EDITOR_ACTIONS and manager_jobs.digest(editor_settings.load(state)) != plan['editor_revision']:
        raise ValueError('Editor preferences changed after review. Review Open again; the saved client choice was not overridden.')


def containers(config):
    host_platform.check_engine(config['engine'], config.get('podman_connection'), full=False)
    result = sandbox.run([config['engine'], 'ps', '-a', '--no-trunc', '--filter',
        f'label={sandbox.LABEL}={config["name"]}', '--format', '{{.ID}}\t{{.Names}}\t{{.State}}'], capture=True)
    rows = []
    for line in result.stdout.splitlines():
        row = line.split('\t')
        if len(row) != 3 or not all(row):
            raise ValueError(f'Cannot review {config["name"]}: the container engine returned an incomplete identity row. Check its container list before retrying.')
        rows.append(row)
    return sorted(rows)


def validate_config(config, name):
    if config.get('name') != name or config.get('engine') not in ('podman', 'docker'):
        raise ValueError(f'Cannot manage sandbox {name!r}: its saved name is {config.get("name")!r} and engine is {config.get("engine")!r}. Restore the matching sandbox name and a supported engine before reviewing an action.')


def check_recovery(state):
    if (state / 'profile-preparation').exists():
        raise ValueError('Finish this sandbox’s interrupted profile replacement before reviewing its lifecycle.')


def public(store, job):
    value = manager_jobs.public(job)
    if job['status'] in ('failed', 'uncertain'):
        path = store.path / 'jobs' / f'{identifier(job["id"])}.log'
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as log:
                info = os.fstat(log.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError(f'The lifecycle diagnostic {path} is not a private regular file. Correct its ownership and permissions.')
                size = log.seek(0, 2)
                log.seek(max(0, size - DIAGNOSTIC_BYTES))
                value['output'] = ('[Earlier worker output omitted]\n' if size > DIAGNOSTIC_BYTES else '') + diagnostic(log.read().decode(errors='replace'))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            value['output'] = f'Cannot read the saved lifecycle diagnostic for job {job["id"]}: {error}. Check its private job log permissions.'
    return value


@contextmanager
def claim(store, key, inherited=None):
    key = identifier(key)
    path = store.path / 'jobs' / f'{key}.lock'
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600) if inherited is None else inherited
    try:
        actual, expected = os.fstat(fd), path.stat(follow_symlinks=False)
        if (not stat.S_ISREG(actual.st_mode) or actual.st_uid != os.getuid() or actual.st_mode & 0o077
                or (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino)):
            raise ValueError(f'Web lifecycle job {key} has an unsafe or mismatched ownership descriptor. No lifecycle operation was started; reopen Factory.')
        os.set_inheritable(fd, False)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise operation_locks.LockBusy(f'Web lifecycle job {key} still owns its operation.') from None
        yield fd
    finally:
        os.close(fd)


def preview(application, name, body, session):
    package_review = body.get('action') == manager_packages.ACTION
    data_review = body.get('action') in manager_service_data.ACTIONS if isinstance(body.get('action'), str) else False
    scratch_review = isinstance(body.get('action'), str) and body['action'] in manager_scratch.ACTIONS
    shapes = (({'action', 'instance', 'revision', 'params'},) if body.get('action') in ('scratch-resize','scratch-network') else
              ({'action', 'instance', 'revision'},) if scratch_review else
              ({'action', 'instance', 'values'},) if data_review else
              ({'action', 'instance', 'packages'},) if package_review else ({'action'}, {'action', 'instance'}))
    if body.get('action') == 'delete' and type(body.get('preserve_activity')) is bool:
        shapes = tuple(keys | {'preserve_activity'} for keys in shapes)
    if (set(body) not in shapes or not isinstance(body['action'], str)
            or body['action'] not in ACTIONS):
        raise ValueError('Choose Start, Stop, Open, Delete or a listed maintenance action for this sandbox.')
    action = body['action']
    expected = identifier(body['instance']) if 'instance' in body else None
    with application.sandbox(name, expected) as (state, generation, config):
        validate_config(config, name)
        check_recovery(state)
        runtime = containers(config)
        plan = {'action': action, 'containers': runtime}
        title = ACTIONS[action]
        if action in EDITOR_ACTIONS:
            preferences = editor_settings.load(state)
            if action == 'open' and preferences['mode'] != 'browser':
                raise ValueError(f'Sandbox {name!r} uses a terminal client. Refresh Sandboxes and choose Open to get its terminal command.')
            if action == 'open-browser':
                if config['engine'] != 'podman' or 'browser' not in editor_settings.modes(primary_workspace.agent(config)):
                    raise ValueError('The browser editor requires a supported agent and rootless Podman.')
                editor_settings.validate({**preferences, 'mode': 'browser'})
            plan['editor_revision'] = manager_jobs.digest(preferences)
        key = secrets.token_hex(16)
        summary = ([f'Start {name} if needed and prepare its browser editor. The editor will open in a separate tab.'] if action in EDITOR_ACTIONS else
                   [f'Start {name} using its saved configuration. Missing images may need preparation.'] if action == 'start' else
                   [f'Stop {name}, including its active agent tasks, terminals and browser processes.'] if action == 'stop' else
                   [f'The containers, private home, saved conversations, service data and settings for {name}.'])
        if action in ('stop', 'delete'):
            plan['scratch_revision'] = manager_scratch.parent_revision(state)
            if plan['scratch_revision'] is not None:
                summary.append('The scratch VM and its disk, including all files and databases. Active SSH sessions will close.' if action == 'delete'
                               else 'Stop the scratch VM and keep its disk. Active SSH sessions will close.')
        if scratch_review:
            plan['scratch'] = manager_scratch.review(state, body)
            summary = plan['scratch']['summary']
        if action == 'repair':
            summary = ['Check the gateway and model service again. Restore missing services and saved local ports.',
                       'Active network requests may be interrupted. The workspace and editor stay open.']
        if action in manager_maintenance.ACTIONS:
            plan['maintenance'], title, summary = manager_maintenance.reviewed(action, config, state)
        if package_review:
            plan['installation'], summary = manager_packages.reviewed(config, runtime, body['packages'])
        if data_review:
            selected = manager_service_data.values(body['values'])
            if selected['action'] != action:
                raise ValueError('The selected service-data action does not match its review.')
            plan['service_data'], summary = manager_service_data.reviewed(application.store, config, selected)
        kept = ['Host workspace files are kept.', 'Web drafts and saved job results are kept.']
        if action == 'delete':
            kept = ['Your workspace files, web drafts and saved job results.']
            plan['preserve_activity'] = body.get('preserve_activity', False)
            if plan['preserve_activity']:
                kept.append('Recent lifecycle, network and permission history in Activity → Saved.')
            else:
                summary.append('Lifecycle, network and permission history for this sandbox.')
        else:
            kept.insert(0, 'Private home, saved conversations and service data are kept.')
        completion = (f'Activity saved and {name} deleted.' if plan.get('preserve_activity') else
                      'Packages installed.' if package_review else
                      'Service data exported to ' + plan['service_data']['destination']['path'] + '.'
                      if action == 'service-data-export' else f'{title} completed for {name}.')
        record = {'id': key, 'kind': 'lifecycle', 'root': application.store.identity,
                  'name': name, 'instance': generation, 'session': manager_jobs.session_identity(session),
                  'revision': settings_plan.revision(state), 'operation_digest': digest(plan),
                  'plan': {**plan, 'title': title, 'completion': completion},
                  'created': time.time()}
        application.store.put('reviews', key, record)
        return {'id': key, 'instance': generation, 'name': name, 'action': action,
                'title': title, 'summary': summary, 'kept': kept,
                'containers': [{'id': row[0], 'name': row[1], 'state': row[2]} for row in runtime],
                'confirmation': name if action == 'delete' else ''}


def launch(store, job, lock_fd, *, private_input=None):
    process, handoff = None, False
    try:
        if private_input is not None and (job.get('kind') not in ('connection', 'service-key', 'creation', 'defaults') or not isinstance(private_input, str)):
            raise ValueError('Private input can be sent only to its designated credential, creation or defaults worker.')
        child = {} if job.get('kind') in ('library', 'defaults', 'container-batch') else operation_locks.factory_child(job['name'])
        child['pass_fds'] = tuple(dict.fromkeys((*child.get('pass_fds', ()), lock_fd)))
        path = store.path / 'jobs' / f'{job["id"]}.log'
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), 'w') as log:
            info = os.fstat(log.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError(f'The lifecycle diagnostic {path} must be a private regular file owned by your user. Correct its permissions before starting another review.')
            log.truncate(0)
            module = {'creation': 'ai_sandbox_factory.manager_creation', 'models': 'ai_sandbox_factory.manager_models',
                      'creation-cleanup': 'ai_sandbox_factory.manager_creation_cleanup',
                      'connection': 'ai_sandbox_factory.manager_connections',
                      'transfer': 'ai_sandbox_factory.manager_transfers',
                      'chat-copy': 'ai_sandbox_factory.manager_chat_copy',
                      'service-key': 'ai_sandbox_factory.manager_service_keys',
                      'defaults': 'ai_sandbox_factory.manager_defaults',
                      'container-batch': 'ai_sandbox_factory.container_batch',
                      'library': 'ai_sandbox_factory.manager_library'}.get(job.get('kind'), 'ai_sandbox_factory.manager_lifecycle')
            process = subprocess.Popen(host_platform.python_command(module,
                str(store.root), job['id'], str(lock_fd)), stdin=subprocess.PIPE,
                stdout=log, stderr=log, text=True, start_new_session=True, **child)
            try:
                host_platform.reap_background(process)
            except Exception:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                process.wait()
                process.stdin.close()
                raise
            handoff = True
            try:
                process.stdin.write('run\n' if private_input is None else private_input)
            finally:
                process.stdin.close()
    except Exception as error:
        if not handoff:
            unstarted = {'steps': [{**step, 'status': 'cancelled', 'error': 'Not started.'} for step in job['steps']]} if job.get('kind') == 'container-batch' else {}
            manager_jobs.publish(store, job['id'], {**unstarted, 'status': 'failed', 'error':
                f'Could not start {job["title"]} for {job["name"]}: {error}. No operation input was handed to a worker. Correct the cause and create a new review.'}, expected=('admitted',))
        else:
            manager_jobs.dispatch_error(store, job['id'], error)


def apply(application, name, body, session):
    if set(body) != {'review', 'instance', 'invocation', 'confirmation'} or not isinstance(body['confirmation'], str):
        raise ValueError('Apply the exact lifecycle review and invocation, including its sandbox instance and deletion confirmation.')
    for field in ('review', 'instance', 'invocation'):
        identifier(body[field])
    fingerprint = manager_jobs.digest({'name': name, **body})
    prior = manager_jobs.existing(application.store, body['review'], body['invocation'], fingerprint)
    if prior:
        return public(application.store, application.store.get('jobs', prior['id']))
    with ExitStack() as ownership:
        with manager_jobs.review_validation(application.store, body['review'], body['invocation'], fingerprint):
            state, generation, config = ownership.enter_context(application.sandbox(name, body['instance']))
            validate_config(config, name)
            check_recovery(state)
            saved = application.store.get('reviews', body['review'])
            if (not saved or saved.get('kind') != 'lifecycle' or saved['root'] != application.store.identity
                    or saved['name'] != name or saved['instance'] != generation
                    or saved['session'] != manager_jobs.session_identity(session)):
                raise ValueError('This lifecycle review belongs to another session or sandbox instance. Review the current sandbox again.')
            plan = saved['plan']
            if body['confirmation'] != (name if plan['action'] == 'delete' else ''):
                raise ValueError(f'Type the exact sandbox name {name!r} to confirm deletion of its private data. No deletion was started.')
            settings_plan.check(state, saved['revision'])
            check_editor(state, plan)
            if digest(plan) != saved['operation_digest']:
                raise ValueError('The saved lifecycle review changed. Review the current action again.')
            manager_maintenance.check(plan, config, state)
            manager_service_data.check(application.store, plan, config)
            manager_scratch.check(state, plan)
            if containers(config) != plan['containers']:
                raise ValueError('The sandbox containers changed after review. Review their current identities and state again; no operation was started.')
            fd = ownership.enter_context(claim(application.store, body['review']))
        job, created = manager_jobs.admit(application.store, body['review'], body['invocation'], fingerprint, saved)
        if created:
            launch(application.store, job, fd)
        return public(application.store, application.store.get('jobs', job['id']))


def observe(store, job):
    if job['status'] in manager_jobs.TERMINAL:
        return public(store, job)
    try:
        with operation_locks.sandbox(job['name'], 'check the lifecycle job for'), claim(store, job['id']):
            current = store.get('jobs', job['id'])
            if current['status'] not in manager_jobs.TERMINAL:
                steps = [{**step, 'status': 'uncertain' if step['status'] == 'running' else step['status']} for step in current.get('steps', [])]
                manager_jobs.publish(store, job['id'], {'status': 'uncertain', 'steps': steps, 'error':
                    f'The {job["title"]} worker stopped without a confirmed final result. Its recorded steps are retained. Inspect the current sandbox before reviewing another action; nothing will be repeated automatically.'
                    + (' Delete that exact partial creation or choose a different sandbox name before retrying. Workspace files and the saved creation draft are kept.' if job.get('kind') == 'creation' else '')})
            return public(store, store.get('jobs', job['id']))
    except operation_locks.LockBusy:
        return public(store, store.get('jobs', job['id']))


def execute(root, key, fd):
    store = Store(root)
    job = store.get('jobs', identifier(key))
    if not job or job.get('kind') != 'lifecycle' or job['root'] != store.identity:
        raise ValueError('This lifecycle worker has no matching admission in the selected Factory root. No effects were started.')
    with claim(store, key, fd), ExitStack() as ownership:
        steps = []
        try:
            ownership.enter_context(operation_locks.sandbox(job['name'], 'run the web lifecycle job for'))
            saved = store.get('reviews', job['review'])
            state = store.root / job['name']
            service = operations.Service(store.root)
            try:
                if (job['status'] != 'admitted' or not saved or saved.get('kind') != 'lifecycle'
                        or saved['root'] != store.identity or saved['name'] != job['name']
                        or sandbox_instance(state) != job['instance'] or saved['instance'] != job['instance']
                        or saved['revision'] != job['revision']
                        or saved['operation_digest'] != job['operation_digest']
                        or digest(saved['plan']) != job['operation_digest']):
                    raise ValueError('The lifecycle admission or sandbox instance changed. No effects were started; review current state.')
                settings_plan.check(state, job['revision'])
                check_recovery(state)
                check_editor(state, saved['plan'])
                config = service.config(job['name'])
                validate_config(config, job['name'])
                manager_maintenance.check(saved['plan'], config, state)
                manager_service_data.check(store, saved['plan'], config)
                manager_scratch.check(state, saved['plan'])
                if containers(config) != saved['plan']['containers']:
                    raise ValueError('The reviewed containers changed before the lifecycle worker began. No effects were started; review current state.')
                action = saved['plan']['action']
                steps = ([{'id': 'start', 'label': 'Start sandbox if needed', 'status': 'running'},
                          {'id': 'editor', 'label': 'Prepare browser editor', 'status': 'pending'}] if action in EDITOR_ACTIONS else
                         [{'id': 'lifecycle', 'label': job['title'], 'status': 'running'}])
                manager_jobs.publish(store, key, {'status': 'running', 'steps': steps})
                result = {}
                if action == 'start' or action in EDITOR_ACTIONS:
                    service.start(job['name'], lambda line: print(line, flush=True))
                    if action in EDITOR_ACTIONS:
                        steps[0]['status'] = 'completed'
                        steps[1]['status'] = 'running'
                        manager_jobs.publish(store, key, {'status': 'running', 'steps': steps})
                        check_editor(state, saved['plan'])
                        # Existing owners announce URLs to stdout. Pairing codes
                        # stay out of durable logs; issue a fresh code on click.
                        with io.StringIO() as captured:
                            try:
                                with redirect_stdout(captured), redirect_stderr(captured):
                                    browser_shell.open_editor(service.config(job['name']), state, background=True, open_tab=False)
                            except BaseException:
                                captured.seek(0, 2)
                                size = captured.tell()
                                captured.seek(max(0, size - 65536))
                                print(('[Earlier editor output omitted]\n' if size > 65536 else '') + diagnostic(captured.read()), flush=True)
                                raise
                        current = sandbox.inspect(service.config(job['name']), sandbox.names(config)[0])
                        ready = browser_editor.runtime(state)
                        if not current or not current['State']['Running'] or not ready or ready.get('container') != current['Id']:
                            raise ValueError('The browser editor did not confirm readiness for the current sandbox container. Inspect its editor log and review Open again.')
                        result = {'editor_ready': True, 'editor_container': current['Id']}
                elif action == 'repair':
                    service.diagnose(job['name'], repair=True)
                elif action in ('stop', 'delete'):
                    command = ['down' if action == 'stop' else 'delete', job['name']]
                    if action == 'delete' and saved['plan'].get('preserve_activity'):
                        command.append('--preserve-activity')
                    service.run(command, lambda line: print(line, flush=True))
                elif action == manager_packages.ACTION:
                    if not manager_packages.install(store, job, saved['plan'], config):
                        steps[-1]['status'] = 'cancelled'
                        manager_jobs.publish(store, key, {'status': 'cancelled', 'steps': steps, 'cancel_status': 'accepted'})
                        return
                elif action in manager_maintenance.ACTIONS:
                    manager_maintenance.execute(saved['plan'], service, job['name'], lambda line: print(diagnostic(line), flush=True))
                elif action in manager_service_data.ACTIONS:
                    manager_service_data.execute(saved['plan'], service, job['name'], lambda line: print(diagnostic(line), flush=True))
                elif action in manager_scratch.ACTIONS:
                    from . import scratch
                    scratch.execute(state, saved['plan']['scratch'])
                else:
                    raise ValueError(f'The lifecycle action {action!r} is not supported. No operation was started.')
                steps[-1]['status'] = 'completed'
                manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps, **result})
            finally:
                service.close()
        except Exception as error:
            confirmed = bool(steps and steps[-1]['status'] == 'completed')
            if steps and not confirmed:
                steps[-1]['status'] = 'failed'
            message = diagnostic(f'{job["title"]} for {job["name"]} could not record a complete result: {error}. Inspect the sandbox’s current state and the saved job log before retrying.')
            if job.get('package_install'):
                message += ' A failed or interrupted install can leave some packages installed.'
            try:
                manager_jobs.publish(store, key, {'status': 'uncertain' if confirmed else 'failed', 'steps': steps,
                    **({'recording_error': diagnostic(f'The operation completed, but saving its terminal result did not finish: {error}. Its confirmed step is retained; do not repeat it automatically.')} if confirmed else {}),
                    'error': message})
            except Exception as recording:
                raise ValueError(diagnostic(f'{message} Saving its failure receipt also failed: {recording}. Keep the last recorded steps and inspect current state before any retry.')) from error
            raise


def editor_link(application, key):
    job = application.store.get('jobs', identifier(key))
    if job and job.get('root') != application.store.identity:
        raise ValueError('This Open result belongs to another Factory state root. Review Open in this manager; no pairing link was issued.')
    if (not job or job.get('kind') != 'lifecycle'
            or job['status'] != 'succeeded' or not job.get('editor_ready')):
        raise ValueError('This job has no ready browser editor. Review Open for the current sandbox first.')
    with application.sandbox(job['name'], job['instance']) as (state, _, config):
        validate_config(config, job['name'])
        review = application.store.get('reviews', job['review'])
        if (not review or review.get('kind') != 'lifecycle' or review['root'] != job['root']
                or review['name'] != job['name'] or review['instance'] != job['instance']
                or digest(review['plan']) != job['operation_digest'] or review['plan']['action'] not in EDITOR_ACTIONS):
            raise ValueError('The saved Open review no longer matches this editor job. Review Open again.')
        if review['plan']['action'] == 'open' and editor_settings.load(state)['mode'] != 'browser':
            raise ValueError('This sandbox now uses a terminal client. Refresh Sandboxes and choose Open to get its terminal command.')
        if review['plan']['action'] == 'open-browser':
            check_editor(state, review['plan'])
        current = sandbox.inspect(config, sandbox.names(config)[0])
        ready = browser_editor.runtime(state)
        if (not current or not current['State']['Running'] or current['Id'] != job.get('editor_container')
                or not ready or ready.get('container') != current['Id']):
            raise ValueError('The editor or container from this Open job is no longer ready. Review Open again; no link to another instance was issued.')
        url = browser_shell.control(state, 'pair')
        parsed = urlsplit(url)
        if (parsed.scheme not in ('http', 'https') or parsed.username or parsed.password
                or f'{parsed.scheme}://{parsed.netloc}' != browser_shell.origin(state)
                or parsed.path != '/' or parsed.query or not re.fullmatch(r'pair=[A-Za-z0-9_-]{43}', parsed.fragment)):
            raise ValueError('The browser toolbar returned an unexpected pairing address. Reopen the editor from Factory; the unverified link was not returned.')
        return {'url': url}


def main():
    try:
        root, key, fd = sys.argv[1:]
        if sys.stdin.read() != 'run\n':
            raise ValueError('The lifecycle worker did not receive its trusted startup handoff. No operation was started.')
        execute(root, key, int(fd))
    except Exception as error:
        print(diagnostic(str(error)), file=sys.stderr, flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()

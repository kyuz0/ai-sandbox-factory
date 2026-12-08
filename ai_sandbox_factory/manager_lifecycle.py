"""Finite web adapters around Factory's existing sandbox lifecycle owners."""
from contextlib import ExitStack, contextmanager
import fcntl
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time

from . import cli_support, host_platform, manager_jobs, operation_locks, operations, sandbox, settings_plan
from .manager_store import Store, identifier, sandbox_instance

ACTIONS = {'start': 'Start sandbox', 'stop': 'Stop sandbox', 'delete': 'Delete sandbox'}


def containers(config):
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
                log.seek(max(0, size - 65536))
                text = cli_support.redact(log.read().decode(errors='replace'))
                text = re.sub(r'(?i)((?:proxy-)?authorization\s*[:=]\s*)(?:(?:bearer|basic)\s+)?[^\s,"\'}]+', r'\1[redacted]', text)
                value['output'] = ('[Earlier worker output omitted]\n' if size > 65536 else '') + operations.safe_text(text)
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
    if set(body) != {'action'} or not isinstance(body['action'], str) or body['action'] not in ACTIONS:
        raise ValueError('Choose Start, Stop or Delete for a listed sandbox. Other lifecycle actions are not enabled yet.')
    action = body['action']
    with application.sandbox(name) as (state, generation, config):
        validate_config(config, name)
        check_recovery(state)
        runtime = containers(config)
        plan = {'action': action, 'containers': runtime}
        key = secrets.token_hex(16)
        summary = ([f'Start {name} using its saved configuration. Missing images may need preparation.'] if action == 'start' else
                   [f'Stop {name}, including its active agent tasks, terminals and browser processes.'] if action == 'stop' else
                   [f'Delete {name}: its containers, private home, saved conversations, service data and saved configuration.'])
        kept = ['Host workspace files are kept.', 'Web drafts and saved job results are kept.']
        if action != 'delete':
            kept.insert(0, 'Private home, saved conversations and service data are kept.')
        record = {'id': key, 'kind': 'lifecycle', 'root': application.store.identity,
                  'name': name, 'instance': generation, 'session': manager_jobs.session_identity(session),
                  'revision': settings_plan.revision(state), 'operation_digest': manager_jobs.digest(plan),
                  'plan': {**plan, 'title': ACTIONS[action], 'completion': f'{ACTIONS[action]} completed for {name}.'},
                  'created': time.time()}
        application.store.put('reviews', key, record)
        return {'id': key, 'instance': generation, 'name': name, 'action': action,
                'title': ACTIONS[action], 'summary': summary, 'kept': kept,
                'containers': [{'id': row[0], 'name': row[1], 'state': row[2]} for row in runtime],
                'confirmation': name if action == 'delete' else ''}


def launch(store, job, lock_fd):
    process, handoff = None, False
    try:
        child = operation_locks.factory_child(job['name'])
        child['pass_fds'] = tuple(dict.fromkeys((*child.get('pass_fds', ()), lock_fd)))
        path = store.path / 'jobs' / f'{job["id"]}.log'
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), 'w') as log:
            info = os.fstat(log.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError(f'The lifecycle diagnostic {path} must be a private regular file owned by your user. Correct its permissions before starting another review.')
            log.truncate(0)
            process = subprocess.Popen(host_platform.python_command('ai_sandbox_factory.manager_lifecycle',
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
                process.stdin.write('run\n')
            finally:
                process.stdin.close()
    except Exception as error:
        if not handoff:
            manager_jobs.publish(store, job['id'], {'status': 'failed', 'error':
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
    with application.sandbox(name, body['instance']) as (state, generation, config):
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
        if containers(config) != plan['containers']:
            raise ValueError('The sandbox containers changed after review. Review their current identities and state again; no operation was started.')
        with claim(application.store, body['review']) as fd:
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
                    f'The {job["title"]} worker stopped without a confirmed final result. Its recorded steps are retained. Inspect the current sandbox before reviewing another action; nothing will be repeated automatically.'})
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
                        or sandbox_instance(state) != job['instance'] or saved['instance'] != job['instance']
                        or saved['operation_digest'] != job['operation_digest']
                        or manager_jobs.digest({field: saved['plan'][field] for field in ('action', 'containers')}) != job['operation_digest']):
                    raise ValueError('The lifecycle admission or sandbox instance changed. No effects were started; review current state.')
                settings_plan.check(state, job['revision'])
                check_recovery(state)
                config = service.config(job['name'])
                validate_config(config, job['name'])
                if containers(config) != saved['plan']['containers']:
                    raise ValueError('The reviewed containers changed before the lifecycle worker began. No effects were started; review current state.')
                steps = [{'id': 'lifecycle', 'label': job['title'], 'status': 'running'}]
                manager_jobs.publish(store, key, {'status': 'running', 'steps': steps})
                action = saved['plan']['action']
                if action == 'start':
                    service.start(job['name'], lambda line: print(line, flush=True))
                elif action in ('stop', 'delete'):
                    service.run(['down' if action == 'stop' else 'delete', job['name']], lambda line: print(line, flush=True))
                else:
                    raise ValueError(f'The lifecycle action {action!r} is not supported. No operation was started.')
                steps[0]['status'] = 'completed'
                manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps})
            finally:
                service.close()
        except Exception as error:
            confirmed = bool(steps and steps[-1]['status'] == 'completed')
            if steps and not confirmed:
                steps[-1]['status'] = 'failed'
            manager_jobs.publish(store, key, {'status': 'uncertain' if confirmed else 'failed', 'steps': steps,
                **({'recording_error': f'The operation completed, but saving its terminal result did not finish: {error}. Its confirmed step is retained; do not repeat it automatically.'} if confirmed else {}),
                'error': f'{job["title"]} for {job["name"]} could not record a complete result: {error}. Inspect the sandbox’s current state and the saved job log before retrying.'})
            raise


def main():
    root, key, fd = sys.argv[1:]
    if sys.stdin.read() != 'run\n':
        raise ValueError('The lifecycle worker did not receive its trusted startup handoff. No operation was started.')
    execute(root, key, int(fd))


if __name__ == '__main__':
    main()

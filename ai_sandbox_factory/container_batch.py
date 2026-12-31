"""One reviewed, serial Factory-container update for the dashboard, terminal and CLI."""
from contextlib import ExitStack, suppress
import secrets
import subprocess
import sys
import time

from . import (container_update_apply, container_updates, host_platform, manager_jobs,
               manager_lifecycle, operation_locks, settings_plan, updating)
from .manager_application import Application
from .manager_store import atomic_json, identifier

KIND = 'container-batch'
TITLE = 'Update Factory-managed containers'


def summary(records):
    plans = [row.get('factory_updates') or {} for row in records]
    return dict(total=len(records), available=sum(p.get('status') == 'available' for p in plans),
                unknown=sum(p.get('status') in (None, 'unknown') or bool(p.get('unknown')) for p in plans))


def _review_one(app, row, cache):
    name = row['name']
    if row.get('creation') or row.get('error') or row.get('inspection_error'):
        raise ValueError(row.get('error') or row.get('inspection_error') or 'Finish sandbox creation first.')
    with app.sandbox(name) as (state, instance, config):
        manager_lifecycle.validate_config(config, name)
        manager_lifecycle.check_recovery(state)
        host_platform.check_engine(config['engine'], config.get('podman_connection'), full=False)
        plan = container_updates.plan(config, state, scope='factory', cache=cache)
        profile = 'Editable' if config.get('editable_profile') else 'Built-in' if plan['profile_id'] else 'Custom'
        notes = [plan['reason']] if plan.get('reason') else []
        attention = bool(plan.get('unknown')) or plan['status'] == 'unknown'
        complete = row.get('updates') or {}
        workspace_update = bool(plan['profile_id'] and complete.get('workspace'))
        if workspace_update:
            notes.append('Workspace update available separately under Maintenance.')
        elif plan['profile_id'] and complete.get('status') == 'unknown' and not plan.get('unknown'):
            attention = True
            notes.append('Check the workspace build under Maintenance.')
        item = dict(name=name, state=plan.get('state', row.get('dev', 'unknown')), profile=profile,
                    attention=attention,
                    workspace_update=workspace_update,
                    changes=plan['changes'], effects=plan.get('effects', []), notes=notes, status=plan['status'])
        binding = None
        if plan['status'] == 'available':
            binding = dict(instance=instance, settings=settings_plan.revision(state), revision=plan['revision'])
        return item, binding


def preview(app, session):
    items, targets, cache = [], {}, {}
    for row in app.service.inventory(recover_requests=False):
        name = row['name']
        try:
            item, binding = _review_one(app, row, cache)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            item = dict(name=name, state=row.get('dev', 'unknown'), profile=row.get('profile') or 'Unknown', attention=True,
                        status='unknown', changes=[], effects=[],
                        notes=[manager_lifecycle.diagnostic(str(error)) + ' Check this sandbox and review again.'])
            binding = None
        items.append(item)
        if binding:
            targets[name] = binding
    key = secrets.token_hex(16)
    plan = dict(title=TITLE, targets=targets, completion='')
    store = app.store
    if targets:
        store.put('reviews', key, dict(id=key, kind=KIND, root=store.identity, instance=store.identity,
                  name='All sandboxes', created=time.time(), session=manager_jobs.session_identity(session),
                  revision=key, operation_digest=manager_jobs.digest(plan), plan=plan))
    return dict(revision=key if targets else None, items=items, selected=list(targets))


def _check(store, key, saved, selected):
    if (not saved or saved.get('kind') != KIND or saved['root'] != store.identity or saved['id'] != key
            or manager_jobs.digest(saved['plan']) != saved['operation_digest']):
        raise ValueError('This Factory container review is unavailable. Review all sandboxes again.')
    targets = saved['plan']['targets']
    if (not isinstance(selected, list) or not selected or any(not isinstance(n, str) or n not in targets for n in selected)
            or len(selected) != len(set(selected))):
        raise ValueError('Choose one or more eligible sandboxes from the reviewed list.')
    return targets


def apply(app, body, session):
    if set(body) != {'review', 'invocation', 'selected'}:
        raise ValueError('Submit the reviewed selection and invocation.')
    store, selected = app.store, body['selected']
    key, invocation = identifier(body['review']), identifier(body['invocation'])
    fingerprint = manager_jobs.digest(body)
    prior = manager_jobs.existing(store, key, invocation, fingerprint)
    if prior:
        return prior
    with ExitStack() as locks:
        with manager_jobs.review_validation(store, key, invocation, fingerprint):
            fd = locks.enter_context(manager_lifecycle.claim(store, key))
            saved = store.get('reviews', key)
            _check(store, key, saved, selected)
            if saved['session'] != manager_jobs.session_identity(session):
                raise ValueError('Review Factory containers in this session before applying.')
        job, created = manager_jobs.admit(store, key, invocation, fingerprint, {**saved, 'selected': selected})
        if created:
            manager_lifecycle.launch(store, job, fd)
        return manager_jobs.public(store.get('jobs', key))


def _gate(store, key, index):
    return store.path / 'jobs' / f'{key}-{index}.gate'


def cancel(store, key):
    key = identifier(key)
    with store.locked():
        job = store.read(f'jobs/{key}.json')
        if not job or job.get('kind') != KIND:
            raise ValueError('Choose a Factory container update job.')
        if job['status'] not in manager_jobs.TERMINAL and not job.get('cancel_requested'):
            for index, step in enumerate(job['steps']):
                if step['status'] == 'running':
                    # The same atomic directory claim protects cutover in single updates.
                    if not updating.begin_apply(_gate(store, key, index)):
                        job['progress'] = dict(label='Finishing the current replacement. Later sandboxes will be skipped.')
            job.update(cancel_requested=True, updated=time.time())
            atomic_json(store.path / 'jobs' / f'{key}.json', job)
        return manager_jobs.public(job)


def _interrupted(store, key, message):
    job = store.get('jobs', key)
    steps = job['steps']
    uncertain = False
    for step in steps:
        if step['status'] == 'uncertain':
            uncertain = True
        elif step['status'] == 'running':
            uncertain = True
            step.update(status='uncertain', error='Check this sandbox before retrying.')
        elif step['status'] == 'pending':
            step.update(status='cancelled', error='Not started.')
    manager_jobs.publish(store, key, dict(status='uncertain' if uncertain else 'failed',
                         steps=steps, error=message), expected=('admitted', 'running'))


def observe(store, job):
    key = job['id']
    if job['status'] not in manager_jobs.TERMINAL:
        with suppress(operation_locks.LockBusy):
            with manager_lifecycle.claim(store, key):
                _interrupted(store, key, 'Update worker stopped. Check the results before reviewing again.')
    return manager_lifecycle.public(store, store.get('jobs', key))


def _begin_step(store, key, index):
    with store.locked():
        job = store.read(f'jobs/{key}.json')
        if job.get('cancel_requested') or job['status'] in manager_jobs.TERMINAL:
            return False
        job['steps'][index]['status'] = 'running'
        job.update(status='running', updated=time.time())
        atomic_json(store.path / 'jobs' / f'{key}.json', job)
        return True


def _update(app, name, binding, gate):
    with app.sandbox(name, binding['instance']) as (state, _, config):
        manager_lifecycle.validate_config(config, name)
        manager_lifecycle.check_recovery(state)
        settings_plan.check(state, binding['settings'])
        host_platform.check_engine(config['engine'], config.get('podman_connection'), full=False)
        container_update_apply.apply(config, state, dict(scope='factory', revision=binding['revision']), apply_gate=gate)


def _run(app, key, steps, targets):
    store = app.store
    for index, step in enumerate(steps):
        if not _begin_step(store, key, index):
            break
        step['status'] = 'running'
        gate = _gate(store, key, index)
        try:
            _update(app, step['id'], targets[step['id']], gate)
            step['status'] = 'completed'
        except updating.UpdateCancelled:
            step.update(status='cancelled', error='Cancelled before replacement.')
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            recovery = gate.exists() and (store.root / step['id'] / 'profile-preparation').exists()
            step.update(status='uncertain' if recovery else 'failed', error=manager_lifecycle.diagnostic(str(error)))
        finally:
            manager_jobs.publish(store, key, dict(status='running', steps=steps))
            with suppress(FileNotFoundError):
                gate.rmdir()
    for step in steps:
        if step['status'] == 'pending':
            step.update(status='cancelled', error='Not started.')
    states = {s['status'] for s in steps}
    status = next((s for s in ('uncertain', 'failed', 'cancelled') if s in states), 'succeeded')
    result = dict(status=status, steps=steps)
    if status == 'succeeded':
        result['completion'] = 'Updated all selected Factory containers.'
    else:
        result['error'] = 'Check the results below. Completed changes were kept. Review remaining updates before retrying.'
    manager_jobs.publish(store, key, result)


def execute(app, key, fd):
    store = app.store
    with manager_lifecycle.claim(store, key, fd):
        job = store.get('jobs', key)
        if not job or job['kind'] != KIND or job['status'] != 'admitted' or job['root'] != store.identity:
            raise ValueError('No matching Factory container update admission.')
        try:
            selected = [s['id'] for s in job['steps']]
            saved = store.get('reviews', key)
            targets = _check(store, key, saved, selected)
            body = dict(review=key, invocation=job['invocation'], selected=selected)
            if job['operation_digest'] != saved['operation_digest'] or job['fingerprint'] != manager_jobs.digest(body):
                raise ValueError('The reviewed selection changed. Review again.')
            with operation_locks.container_batch(store.identity):
                _run(app, key, job['steps'], targets)
        except Exception as error:
            _interrupted(store, key, manager_lifecycle.diagnostic(str(error)))


def _preview_text(review, state_dir):
    from .cli_recipes import Recipe, Step
    count = len(review['selected'])
    lines = [f"Factory container updates for {count} sandbox" + ("" if count == 1 else "es")
             if count else "No Factory container updates available."]
    effects = {}
    for item in review['items']:
        if item['status'] == 'available':
            lines.append(f"- {item['name']} ({item['state']}) · {container_updates.labels(item)}")
            effects.update(dict.fromkeys(item['effects']))
        elif item['attention']:
            lines.append(f"- {item['name']} · Needs attention")
        else:
            continue
        if item['attention']:
            lines.extend("  " + note for note in item['notes'])
    if any(item.get('workspace_update') for item in review['items']):
        lines.append('For separate workspace updates, run ai-sandbox-factory list --updates.')
    if count:
        lines.extend(effects)
        step = Step(('update-containers', '--all', '--scope', 'factory', '--revision', review['revision']))
        lines.extend(['', 'To apply these updates, run the command below. Add --exclude NAME to skip a sandbox.',
                      Recipe(TITLE, (step,), str(state_dir)).render().rstrip()])
    return '\n'.join(lines)


def cli(args):
    from .cli_support import emit
    app = Application(host_platform.resolve_path(args.state_dir))
    try:
        if args.preview:
            review = preview(app, 'cli')
            return emit(args, review if args.json else _preview_text(review, args.state_dir))
        key = identifier(args.revision)
        saved = app.store.get('reviews', key)
        names = list((saved or {}).get('plan', {}).get('targets', {}))
        if not set(args.exclude) <= set(names):
            raise ValueError('Only exclude eligible names listed in the reviewed selection.')
        body = dict(review=key, invocation=key, selected=[name for name in names if name not in args.exclude])
        job = apply(app, body, 'cli')
        while job['status'] not in manager_jobs.TERMINAL:
            try:
                time.sleep(0.25)
                job = manager_jobs.observe(app.store, key)
            except KeyboardInterrupt:
                job = cancel(app.store, key)
        if args.json:
            emit(args, job)
        else:
            print(job.get('error') or job.get('completion') or job['status'])
            for step in job['steps']:
                print(f"- {step['label']} · {step['status']}", step.get('error') or '')
        if job['status'] != 'succeeded':
            raise SystemExit(1)
    finally:
        app.close()


if __name__ == '__main__':
    root, key, fd = sys.argv[1:]
    if sys.stdin.read() != 'run\n':
        raise SystemExit('Missing update handoff.')
    execute(Application(root), identifier(key), int(fd))

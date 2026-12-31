"""Durable web admissions and receipts for the existing settings workers."""
from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
import time

from . import operation_locks, settings_jobs, settings_plan
from .manager_store import Store, atomic_json, identifier, sandbox_instance

TERMINAL = frozenset(('succeeded', 'failed', 'uncertain', 'cancelled'))
EXECUTION_FIELDS = ('operation', 'packages', 'destination', 'profile_revision', 'skill_import',
                    'profile', 'groups', 'sections', 'clear_keys', 'prompt', 'editor', 'changes')


class ReviewRefused(ValueError):
    """Validation returned before any attempt to admit this invocation."""


@contextmanager
def review_validation(store, review, invocation, fingerprint):
    """Call only after retry lookup, and leave before durable admission."""
    try:
        yield
    except operation_locks.LockBusy:
        # A parallel caller may already own this review before admitting it.
        raise
    except ValueError as error:
        try:
            previous = existing(store, review, invocation, fingerprint)
        except (ValueError, OSError) as checking:
            raise ValueError(f'{error} The original admission could not be ruled out: {checking}. Check Jobs before reviewing another action.') from None
        if previous:
            raise ValueError(f'{error} This invocation already has a saved job; check that result before reviewing another action.') from None
        raise ReviewRefused(str(error)) from None


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()


def executable(plan):
    return {key: plan[key] for key in EXECUTION_FIELDS if key in plan}


def session_identity(session):
    return hashlib.sha256(session.encode()).hexdigest()


def public(job):
    value = {key: copy.deepcopy(job[key]) for key in
            ('id', 'invocation', 'name', 'title', 'status', 'created', 'updated', 'error', 'steps', 'exit_code', 'completion', 'recording_error', 'dispatch_warning', 'kind', 'request_id', 'decision', 'delivery', 'request_state', 'delivery_error', 'editor_ready', 'preserve_activity', 'package_install', 'cancel_requested', 'cancel_status', 'progress') if key in job}
    if job.get('kind') == 'creation' and job['status'] == 'succeeded' and job.get('setup_choices'):
        value['creation_instance'] = job['instance']
        if job.get('creation_client') in ('pi', 'browser'):
            value['creation_client'] = job['creation_client']
        value['creation_followups'] = [key for key in job['setup_choices'] if key not in job.get('interactive_setup', {})]
    if job.get('kind') == 'transfer' and job['status'] == 'succeeded' and 'transfer_result' in job:
        value['transfer_result'] = copy.deepcopy(job['transfer_result'])
    return value


def _existing(store, review, invocation, fingerprint):
    for path in (store.path / 'jobs').glob('*.json'):
        row = store.read(str(path.relative_to(store.path)))
        if row.get('review', row['id']) == review:
            if row['invocation'] != invocation or row['fingerprint'] != fingerprint:
                raise ValueError('This review has already been submitted. Open its job; a consumed review cannot start another operation.')
            return row
        if row['invocation'] == invocation:
            raise ValueError('This invocation ID already identifies a different reviewed action. Open its original job.')
    return None


def existing(store, review, invocation, fingerprint):
    """Authenticated retry lookup precedes lifecycle ownership or state reads."""
    with store.locked():
        job = _existing(store, review, invocation, fingerprint)
        return public(job) if job else None


def admit(store, review, invocation, fingerprint, saved, *, job_id=None):
    """Caller owns lifecycle and slot; one record both consumes and admits."""
    with store.locked():
        old = _existing(store, review, invocation, fingerprint)
        if old:
            return old, False
        key = identifier(job_id or review)
        if store.read(f'jobs/{key}.json'):
            raise ValueError('The selected worker job ID is already saved. Review the operation again.')
        job = {'id': key, 'review': review, 'invocation': invocation, 'fingerprint': fingerprint,
               'root': store.identity, 'name': saved['name'], 'instance': saved['instance'],
               'revision': saved['revision'], 'operation_digest': saved['operation_digest'],
               'title': saved['plan']['title'], 'completion': saved['plan'].get('completion', 'Settings updated.'),
               'status': 'admitted', 'created': time.time(), 'updated': time.time(), 'steps': [],
               **{field: saved[field] for field in ('kind', 'request_binding', 'request_id', 'decision') if field in saved}}
        if job.get('kind') == 'container-batch':
            job['steps'] = [{'id': name, 'label': name, 'status': 'pending'} for name in saved['selected']]
        if job.get('kind') == 'creation' and saved.get('credential_commitment'):
            job['creation_credentials'] = saved['credential_commitment']
        if job.get('kind') == 'request':
            job['delivery'] = 'pending'
        if job.get('kind') == 'lifecycle' and saved['plan'].get('preserve_activity'):
            job['preserve_activity'] = True
        if job.get('kind') == 'lifecycle' and saved['plan'].get('action') == 'install-system-packages':
            job['package_install'] = True
        atomic_json(store.path / 'jobs' / f'{key}.json', job)
        return job, True


def verify(state, key, plan, revision):
    """Validate the actual projected worker input before any recovery/mutation."""
    identifier(key)
    state = Path(state)
    store = Store(state.parent)
    job = store.get('jobs', key)
    marker = sandbox_instance(state)
    if (not job or job['root'] != store.identity or job['name'] != state.name
            or job['instance'] != marker or job['revision'] != revision
            or job['operation_digest'] != digest(executable(plan)) or job['status'] in TERMINAL
            or plan.get('settings_request') or plan.get('operation') != 'batch'):
        raise ValueError('The web settings worker no longer matches its admitted root, sandbox instance or reviewed operation. No effects were started; review current settings before retrying.')
    if (state / 'profile-preparation').exists():
        raise ValueError('This sandbox has an interrupted profile replacement. Finish its recovery in Factory, then review the web changes again; the prior review was not applied.')
    settings_plan.check(state, revision)
    return store


def publish(store, key, value, *, expected=None, refine=False):
    with store.locked():
        job = store.read(f'jobs/{identifier(key)}.json')
        if not job:
            raise ValueError(f'Cannot record web job {key}: its durable admission is missing. Review current settings before retrying.')
        if (job['status'] in TERMINAL and not (refine and job['status'] == 'uncertain')) or (expected is not None and job['status'] not in expected):
            return public(job)
        steps = copy.deepcopy(value.get('steps', job.get('steps', [])))
        job.update(status=value['status'], steps=steps, updated=time.time())
        if value['status'] in ('running', 'succeeded'):
            job.pop('dispatch_warning', None)
            if 'error' not in value:
                job.pop('error', None)
        for field in ('error', 'exit_code', 'recording_error', 'delivery', 'request_state', 'completion', 'editor_ready', 'editor_container', 'cancel_status', 'progress'):
            if field in value:
                job[field] = value[field]
        if job.get('kind') == 'creation' and value['status'] == 'succeeded' and value.get('setup_choices'):
            job['setup_choices'] = value['setup_choices']
            if value.get('creation_client') in ('pi', 'browser'):
                job['creation_client'] = value['creation_client']
            if 'ssh_setup_duration' in value:
                job['ssh_setup_duration'] = value['ssh_setup_duration']
        if job.get('kind') == 'transfer' and value['status'] == 'succeeded':
            job['transfer_result'] = value['transfer_result']
        atomic_json(store.path / 'jobs' / f'{key}.json', job)
        return public(job)


@contextmanager
def execution(state, key, plan, revision):
    # Keep verification, execution and final publication in the same inherited
    # lifecycle context. The batch child is independent of its waiting parent.
    with operation_locks.sandbox(Path(state).name, 'apply the admitted web settings to'):
        store = verify(state, key, plan, revision)
        last = {'status': 'running', 'steps': []}
        def save(receipt):
            nonlocal last
            last = copy.deepcopy(receipt)
            publish(store, key, last)
        save(last)
        try:
            yield save, receipt_binding(store.get('jobs', key))
        except BaseException as error:
            uncertain = last['status'] == 'uncertain' or any(step['status'] == 'uncertain' for step in last['steps'])
            detail = str(error)
            if uncertain and last.get('error') and last['error'] not in detail:
                detail = last['error'] + '\nCannot record the uncertain result: ' + detail
            last.update(status='uncertain' if uncertain else 'failed', error=detail)
            try:
                publish(store, key, last)
            except OSError as recording:
                raise ValueError(f'Web job {key} stopped: {error}. Its root receipt could not be saved: {recording}. Review its last confirmed steps before retrying; do not repeat uncertain effects.') from error
            raise


def dispatch_error(store, key, error):
    # A failed stdin handoff may follow a successful Popen. Preserve a live or
    # terminal worker; only observation under both free locks can declare uncertainty.
    key = identifier(key)
    with store.locked():
        job = store.read(f'jobs/{key}.json')
        if job and job['status'] not in TERMINAL:
            job.update(dispatch_warning=f'Worker dispatch did not acknowledge cleanly: {error}. Open this job before retrying.', updated=time.time())
            atomic_json(store.path / 'jobs' / f'{key}.json', job)


def receipt_binding(job):
    return {key: job[key] for key in ('id', 'root', 'instance', 'revision', 'operation_digest')}


def adopt_terminal(store, key, state):
    from . import settings_batch
    current = store.get('jobs', key)
    if not current or current['status'] in TERMINAL:
        return public(current) if current else None
    if not Path(state).is_dir() or sandbox_instance(state) != current['instance']:
        return None
    receipt = settings_batch.read_result(state, key)
    if (receipt and receipt.get('manager') == receipt_binding(current)
            and receipt['status'] in ('succeeded', 'failed', 'uncertain')):
        return publish(store, key, receipt)
    return None


def observe(store, key):
    job = store.get('jobs', key)
    if job is None:
        raise ValueError(f'Web job {key} is not saved in this Factory root. Refresh Jobs.')
    if job.get('kind') == 'request':
        from . import manager_requests
        return manager_requests.observe(store, job)
    if job.get('kind') == 'defaults':
        from . import manager_defaults
        return manager_defaults.observe(store, job)
    if job.get('kind') == 'container-batch':
        from . import container_batch
        return container_batch.observe(store, job)
    if job.get('kind') == 'library':
        from . import manager_library
        return manager_library.observe(store, job)
    if job.get('kind') in ('lifecycle', 'creation', 'creation-cleanup', 'models', 'connection', 'service-key', 'transfer', 'chat-copy'):
        from . import manager_lifecycle
        return manager_lifecycle.observe(store, job)
    if job['status'] in TERMINAL:
        return public(job)
    state = store.root / job['name']
    try:
        with operation_locks.sandbox(job['name'], 'check the interrupted web job for'):
            if state.is_dir():
                if sandbox_instance(state) != job['instance']:
                    return publish(store, key, {'status': 'uncertain', 'error': 'The original sandbox instance was replaced before a terminal result was recorded. Its job is retained; the new instance was not touched.'})
                with settings_jobs.claim_slot(state):
                    adopted = adopt_terminal(store, key, state)
                    if adopted:
                        return adopted
                    job = store.get('jobs', key)
                    return publish(store, key, {'status': 'uncertain', 'steps': [
                        {**step, 'status': 'uncertain' if step['status'] == 'running' else step['status']}
                        for step in job.get('steps', [])],
                        'error': 'The settings worker released ownership without a terminal root result. Review the last confirmed steps and current sandbox settings; uncertain effects must not be repeated automatically.'})
            return publish(store, key, {'status': 'uncertain', 'error': 'The sandbox was removed before its worker recorded a terminal root result. Its admitted job is retained; do not repeat the operation automatically.'})
    except operation_locks.LockBusy:
        return public(job)
    except ValueError as error:
        # claim_slot has an existing explicit busy diagnostic; preserve all
        # other errors instead of treating unsafe storage as ordinary contention.
        if str(error) == 'An update is already running for this sandbox. Wait for its result.':
            return public(job)
        raise

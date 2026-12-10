"""Native request review adapters; existing request owners retain all authority."""
from pathlib import Path
from contextlib import ExitStack
import secrets
import sys
import time

from . import manager_jobs, operation_locks, request_access, settings_jobs, settings_requests
from .manager_store import Store, atomic_json, identifier, sandbox_instance


def _tracking(state, binding):
    root = Path(state).parent
    if not (root / '.manager').is_dir():
        return None, None
    store = Store(root)
    job = store.get('jobs', binding['job'])
    if (not job or job.get('kind') != 'request' or job.get('request_binding') != binding
            or job['root'] != store.identity):
        return None, None
    return store, job


def mirror(state, receipt):
    """Track verified owner receipts without altering execution or publication."""
    binding = receipt.get('binding')
    if not isinstance(binding, dict):
        return
    try:
        store, job = _tracking(state, binding)
        if not job or receipt.get('operation_digest') != job['operation_digest']:
            return
        outcome = receipt.get('state')
        status = {'applied': 'succeeded', 'already_satisfied': 'succeeded', 'failed': 'failed',
                  'interrupted': 'uncertain', 'abandoned': 'failed'}.get(outcome)
        if status:
            value = {'status': status, 'steps': receipt.get('steps', []), 'request_state': outcome}
            if receipt.get('message'):
                value['completion'] = receipt['message']
            if outcome == 'abandoned':
                value['delivery'] = 'unknown'
            if receipt.get('host_error'):
                value['error'] = receipt['host_error']
            manager_jobs.publish(store, job['id'], value, refine=True)
    except (OSError, ValueError, KeyError, TypeError) as error:
        # The authoritative request receipt and delivery must survive a tracking
        # storage failure. A later host status read can adopt the exact receipt.
        print(f'Could not mirror settings-request job {binding.get("job")}: {error}. Its authoritative request receipt is retained.', file=sys.stderr, flush=True)


def delivered(root, frame, *, error=None):
    if not (Path(root) / '.manager').is_dir() or not frame.get('job'):
        return
    try:
        store = Store(root)
        with store.locked():
            job = store.read(f'jobs/{identifier(frame["job"])}.json')
            binding = (job or {}).get('request_binding', {})
            if (job and job.get('kind') == 'request' and job.get('root') == store.identity
                    and all(binding.get(key) == frame.get(key) for key in ('job', 'id', 'instance'))):
                if error is not None:
                    job.update(delivery='unconfirmed', delivery_error=f'Could not confirm delivery to the request receiver: {error}. Refresh the request status to reconcile it.', updated=time.time())
                else:
                    job.update(delivery='delivered', request_state=frame['state'], updated=time.time())
                    job.pop('delivery_error', None)
                atomic_json(store.path / 'jobs' / f'{job["id"]}.json', job)
    except (OSError, ValueError, KeyError, TypeError) as recording:
        outcome = 'The receiver accepted the request result' if error is None else 'Receiver delivery remains unconfirmed'
        print(f'{outcome} for job {frame.get("job")}, and its web delivery record could not be saved: {recording}. Refresh the request status to reconcile it.', file=sys.stderr, flush=True)


def decision_key(store, key):
    return f'manager-decision:{store.identity}:{identifier(key)}'


def observe(store, job):
    if job['status'] in manager_jobs.TERMINAL and job.get('delivery') == 'delivered':
        return manager_jobs.public(job)
    if job.get('decision') == 'reject':
        with operation_locks.request_delivery(decision_key(store, job['id'])) as available:
            if not available:
                return manager_jobs.public(job)
            current = store.get('jobs', job['id'])
            if current['status'] not in manager_jobs.TERMINAL:
                return manager_jobs.publish(store, job['id'], {'status': 'uncertain', 'delivery': 'unconfirmed',
                    'error': 'The rejection owner left without a confirmed receiver reply. Refresh this exact request status before deciding again; the rejection is not resent automatically.'})
            return manager_jobs.public(current)
    state = store.root / job['name']
    try:
        with operation_locks.sandbox(job['name'], 'read the saved request result for'):
            if not state.is_dir() or sandbox_instance(state) != job['instance']:
                if job['status'] not in manager_jobs.TERMINAL:
                    return manager_jobs.publish(store, job['id'], {'status': 'uncertain', 'delivery': 'unconfirmed',
                        'error': 'The original sandbox state is absent or was replaced before its request outcome was confirmed. The admitted decision is retained and will not be repeated automatically.'})
                return manager_jobs.public(job)
            with settings_jobs.claim_slot(state):
                receipt = settings_requests._read(state / 'settings-requests/job.json')
                if receipt and receipt.get('binding') == job.get('request_binding'):
                    mirror(state, receipt)
                current = store.get('jobs', job['id'])
                if current['status'] not in manager_jobs.TERMINAL:
                    manager_jobs.publish(store, job['id'], {'status': 'uncertain', 'error':
                        'The request decision has no confirmed worker outcome. Its receipt is retained. Open the request and refresh its authoritative status; unconfirmed effects are not repeated automatically.'})
    except operation_locks.LockBusy:
        pass
    except ValueError as error:
        if str(error) != 'An update is already running for this sandbox. Wait for its result.':
            raise
    # This observer never publishes to the receiver. Delivery remains owned by
    # finish/_settle and explicit Requests.show recovery after ownership release.
    return manager_jobs.public(store.get('jobs', job['id']))


class Requests:
    def __init__(self, application):
        self.application = application
        self.store = application.store
        self.owner = settings_requests.Requests(application.service)

    def status(self, name, key):
        self.application.state(name)
        value = self.owner.show(name, identifier(key))
        if value.get('job_id') and value.get('state') in ('applied', 'failed', 'interrupted', 'already_satisfied'):
            enrollment = request_access.enrollment(self.application.service.config(name), self.application.state(name))
            if enrollment:
                delivered(self.store.root, {'job': value['job_id'], 'id': value['id'],
                    'instance': enrollment['instance'], 'state': value['state']})
        if value.get('state') == 'rejected':
            try:
                with self.application.sandbox(name) as (state, generation, config):
                    enrollment = request_access.enrollment(config, state)
                    for job in self.store.list('jobs'):
                        binding = job.get('request_binding', {})
                        if (job.get('kind') == 'request' and job.get('decision') == 'reject'
                                and job['name'] == name and job['instance'] == generation
                                and enrollment and binding.get('instance') == enrollment['instance']
                                and binding.get('id') == value['id'] and binding.get('hash') == value['hash']):
                            manager_jobs.publish(self.store, job['id'], {'status': 'succeeded', 'delivery': 'delivered', 'request_state': 'rejected'}, refine=True)
            except operation_locks.LockBusy:
                pass
        return {**{field: value[field] for field in ('name', 'id', 'state', 'status_label', 'label', 'summary', 'groups', 'steps', 'host_error') if field in value},
                'reason': value.get('request', {}).get('reason', '')}

    def review(self, name, key, session):
        identifier(key)
        with self.application.sandbox(name) as (state, generation, config):
            value = self.owner.review(name, key)
            enrollment = request_access.enrollment(config, state)
            if not enrollment:
                raise ValueError(f'Settings requests are not enrolled for sandbox {name!r}. Apply its container updates before reviewing requests.')
            selected = secrets.token_hex(16)
            record = {'id': selected, 'kind': 'request', 'root': self.store.identity, 'name': name,
                      'instance': generation, 'enrollment': enrollment['instance'], 'request_id': key,
                      'session': manager_jobs.session_identity(session), 'owner_review': value,
                      'created': time.time()}
            self.store.put('reviews', selected, record)
            return {**{field: value[field] for field in ('ready', 'reason', 'summary', 'groups', 'notes',
                       'information', 'approve_label', 'message', 'runtime_effect', 'setup_section') if field in value},
                    'id': selected, 'request_id': key, 'instance': generation, 'name': name}

    def decide(self, name, body, session):
        if set(body) != {'review', 'invocation', 'instance', 'decision'} or body['decision'] not in ('approve', 'reject'):
            raise ValueError('Decide the exact reviewed request with its invocation, sandbox instance and approve/reject choice.')
        for key in ('review', 'invocation', 'instance'):
            identifier(body[key])
        fingerprint = manager_jobs.digest({'name': name, **body})
        prior = manager_jobs.existing(self.store, body['review'], body['invocation'], fingerprint)
        if prior:
            return prior
        saved = self.store.get('reviews', body['review'])
        if (not saved or saved.get('kind') != 'request' or saved['root'] != self.store.identity
                or saved['name'] != name or saved['instance'] != body['instance']
                or saved['session'] != manager_jobs.session_identity(session)):
            raise ValueError('This request review belongs to another session or sandbox instance. Open the current request and review it again.')
        admitted = []
        ownership = ExitStack()
        def admit(plan, binding, reviewed):
            state = self.application.state(name)
            if (sandbox_instance(state) != saved['instance'] or binding['instance'] != saved['enrollment']
                    or binding['id'] != saved['request_id']
                    or (saved['owner_review'].get('hash') and binding['hash'] != saved['owner_review']['hash'])):
                raise ValueError('The sandbox or request instance changed after review. Review the current request; the previous decision was not executed.')
            record = {**saved, 'plan': {**plan, 'title': 'Settings request' if body['decision'] == 'approve' else 'Reject settings request',
                      'completion': saved['owner_review'].get('completion', 'Settings updated.') if body['decision'] == 'approve' else 'Settings request rejected.'}, 'revision': reviewed['revision'],
                      'operation_digest': reviewed['operation_digest'], 'request_binding': binding,
                      'decision': body['decision']}
            job, created = manager_jobs.admit(self.store, body['review'], body['invocation'], fingerprint,
                                             record, job_id=binding['job'])
            if not created:
                raise ValueError('This request decision already has an admitted job. Open its original result.')
            admitted.append(job['id'])
        try:
            if body['decision'] == 'approve':
                owner_review = saved['owner_review']
                if not owner_review.get('ready'):
                    raise ValueError(owner_review.get('message', 'Complete request setup before approving it.'))
                result = self.owner.approve(name, owner_review['review_id'], on_admitted=admit)
                if result['state'] == 'applying':
                    manager_jobs.publish(self.store, admitted[0], {'status': 'running'}, expected=('admitted',))
            else:
                def rejecting(enrollment, current):
                    binding = {'instance': enrollment['instance'], 'id': saved['request_id'],
                               'hash': current['hash'], 'job': secrets.token_hex(16)}
                    if not ownership.enter_context(operation_locks.request_delivery(decision_key(self.store, binding['job']))):
                        raise ValueError('This request decision is already owned by another caller. Open its saved result.')
                    admit({'title': 'Reject settings request'}, binding, {
                        'revision': saved['owner_review'].get('revision', ''),
                        'operation_digest': manager_jobs.digest({'reject': saved['request_id'], 'hash': current['hash']})})
                result = self.owner.reject(name, saved['request_id'], on_decision=rejecting)
                manager_jobs.publish(self.store, admitted[0], {'status': 'succeeded', 'delivery': 'delivered', 'request_state': result['state']})
        except Exception as error:
            if admitted:
                current = self.store.get('jobs', admitted[0])
                if current['status'] in manager_jobs.TERMINAL and current.get('delivery') == 'pending':
                    delivered(self.store.root, {**current['request_binding'], 'state': current.get('request_state', 'unconfirmed')}, error=error)
                else:
                    manager_jobs.dispatch_error(self.store, admitted[0], error)
                return manager_jobs.public(self.store.get('jobs', admitted[0]))
            prior = manager_jobs.existing(self.store, body['review'], body['invocation'], fingerprint)
            if prior:
                return prior
            raise
        finally:
            ownership.close()
        return manager_jobs.public(self.store.get('jobs', admitted[0]))

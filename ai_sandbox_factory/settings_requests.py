"""Host review and application of the finite sandbox settings-request intents."""
import hmac
import hashlib
import json
from pathlib import Path
import secrets

from . import operation_locks, primary_workspace, request_access, settings_jobs, settings_plan, system_packages, web_access
from .containers.dev.shared import request_contract as contract
from .sandbox_options import options

write_json = request_access._write


class SetupNeeded(ValueError):
    section = 'web-search'
    action = 'network-settings'


STATES = {'none': 'No settings request', 'pending': 'Awaiting review', 'applying': 'Applying',
          'applied': 'Applied', 'rejected': 'Rejected', 'cancelled': 'Cancelled', 'failed': 'Update failed',
          'interrupted': 'Update interrupted', 'already_satisfied': 'Already available', 'unavailable': 'Connection unavailable'}


def presentation(value):
    result = dict(value)
    result['status_label'] = STATES.get(value.get('state'), 'Unknown request status')
    intent = value.get('intent') or value.get('request', {}).get('intent', {})
    kind = intent.get('type') if isinstance(intent, dict) else intent
    result['label'] = contract.INTENTS.get(kind, {}).get('title', 'Settings request')
    if isinstance(intent, dict) and kind == contract.DESTINATIONS:
        result['summary'] = [f'Allow {row["host"]}:{row["port"]}' for row in intent['destinations']]
    elif isinstance(intent, dict) and kind == contract.SEARCH:
        result['summary'] = [f'Turn Web Search {"on" if intent["enabled"] else "off"}']
    elif isinstance(intent, dict) and kind == contract.PACKAGES:
        result['summary'] = list(intent['packages'])
    result['change_heading'] = 'Packages to install' if kind == contract.PACKAGES else 'Requested change'
    result['attention'] = value.get('state') in ('pending', 'applying', 'failed', 'interrupted') or (
        value.get('state') == 'unavailable' and (value.get('previous') or {}).get('state') in ('pending', 'applying'))
    return result


def _read(path):
    try:
        return contract.loads(Path(path).read_bytes())
    except FileNotFoundError:
        return None


def translate(config, state, request):
    """Compile only declared intents; keep all other saved choices intact."""
    intent = contract.validate(request)['intent']
    if intent['type'] == contract.PACKAGES:
        raise ValueError('Package installation uses its own reviewed operation, not a settings update.')
    selected = options(config.get('options'))
    if intent['type'] == contract.DESTINATIONS:
        mode = config.get('network', 'allowlist')
        if mode not in ('allowlist', 'unrestricted'):
            raise ValueError(f'Cannot review destinations with Network mode {mode!r}. Choose Restricted or Unrestricted in Settings first.')
        if mode == 'unrestricted':
            return {}, [], ['Network mode is Unrestricted; these destinations are already accessible.']
        text = (Path(state) / 'allowlist.txt').read_text()
        existing = contract.parse_rules(text)
        additions = [(row['host'], row['port']) for row in intent['destinations'] if (row['host'], row['port']) not in existing]
        if not additions:
            return {}, [], ['All requested destinations are already allowed.']
        # Preserve comments and ordering in the user's existing rules.
        updated = text + ('\n' if text and not text.endswith('\n') else '') + ''.join(f'{host}:{port}\n' for host, port in additions)
        return {'allowlist': updated}, [f'Allow {host}:{port}' for host, port in additions], []
    enabled = intent['enabled']
    agent = primary_workspace.agent(config)
    if agent == 'pi':
        search = selected['web_access']
        if enabled and not web_access.active({**search, 'enabled': True}):
            raise SetupNeeded('Web Search has no ready provider for this sandbox. Configure Web Search in Settings, then review this request again.')
        previous = search['enabled']
        changes = {'options': {**selected, 'web_access': {**search, 'enabled': enabled}}}
    else:
        key = primary_workspace.WEB_SEARCH_OPTIONS[agent]
        previous = selected[key]
        changes = {key: enabled}
    if previous == enabled:
        return {}, [], [f'Web Search is already {"on" if enabled else "off"}.']
    return changes, [f'Turn Web Search {"on" if enabled else "off"}'], []


def _binding(instance, current, job):
    return {'instance': instance, 'id': current['id'], 'hash': current['hash'], 'job': job}


def _matches(receipt, binding):
    return receipt is not None and receipt.get('binding') == binding


def _terminal(receipt, binding):
    return _matches(receipt, binding) and receipt.get('state') in ('applied', 'failed', 'interrupted', 'already_satisfied')


def operation_digest(changes):
    return hashlib.sha256(json.dumps(changes, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()


def worker_binding(state, job):
    receipt = _read(Path(state) / 'settings-requests/job.json')
    binding = (receipt or {}).get('binding')
    return binding if isinstance(binding, dict) and binding.get('job') == job.get('id') else None


def _receipt(state):
    path = Path(state) / 'settings-requests/job.json'
    try:
        return _read(path), ''
    except (OSError, ValueError) as error:
        return None, f'Cannot read the settings-request receipt {path}: {error}. Review the current settings before submitting another request.'


def execution(plan):
    """The exact executable input covered by a request review and receipt."""
    operation = plan.get('operation', 'update')
    if operation == 'update':
        return plan['changes']
    if operation == 'install-system-packages':
        return {'operation': operation, 'packages': system_packages.package_names(plan['packages'])}
    raise ValueError(f'Settings requests cannot run operation {operation!r}. Review the request again.')


def verify_worker(state, binding, changes, revision):
    receipt = _read(request_access.directory(state) / 'job.json')
    if (not _matches(receipt, binding) or receipt.get('state') != 'prepared' or receipt.get('revision') != revision
            or receipt.get('operation_digest') != operation_digest(changes)):
        raise ValueError('The approved settings-request operation no longer matches its worker input. Review the request again in Factory.')
    settings_plan.check(state, revision)


def completed(state, binding, job):
    """Publish a worker result before attempting the receiver's public mirror."""
    path = request_access.directory(state) / 'job.json'
    receipt = _read(path)
    if not _matches(receipt, binding) or job.get('id') != binding['job']:
        raise ValueError('Cannot record the settings-request result: its worker identity changed. Review this sandbox in Factory.')
    if receipt.get('state') != 'prepared':
        return  # A stale worker callback cannot replace a saved terminal result.
    succeeded = job['status'] == 'succeeded'
    title = contract.INTENTS[receipt['intent']['type']]['title']
    code = job.get('exit_code')
    # Raw host diagnostics belong to the user's review, never to the sandbox.
    public = (job.get('completion') or 'Settings updated.') if succeeded else (
        f'Applying the approved {title} change stopped during the settings update'
        + (f' (exit {code})' if type(code) is int else '')
        + '. Ask the user to open this settings request in Factory for the diagnostic and review the current settings before retrying.')
    receipt.update(state='applied' if succeeded else 'interrupted' if type(code) is int and code < 0 else 'failed', message=public)
    if job.get('error'):
        receipt['host_error'] = job['error'] + ('\n' + job['output'] if job.get('output') else '')
    write_json(path, receipt)
    if not succeeded:
        # A failed supervisor may still have a gated child finishing its apply.
        # Reconciliation takes lifecycle ownership before exposing the failure.
        return
    try:
        _settle(state, receipt)
    except (OSError, ValueError) as error:
        # Retain the trusted terminal receipt. A later status read retries only
        # settlement; it never replays the approved settings change.
        print(f'Settings-request result was saved; its status could not be delivered: {error}', flush=True)


def _settle(state, receipt):
    config = json.loads((Path(state) / 'config.json').read_text())
    request_access.control(config, Path(state).parent, {'operation': 'settle',
        'instance': receipt['binding']['instance'], 'id': receipt['binding']['id'],
        'job': receipt['binding']['job'], 'state': receipt['state'], 'message': receipt.get('message', '')})


class Requests:
    def __init__(self, service):
        self.service = service

    def _plan(self, name, config, state, request):
        intent = contract.validate(request)['intent']
        if intent['type'] == contract.PACKAGES:
            plan = {**system_packages.preview(intent['packages']), 'revision': settings_plan.revision(state)}
            plan['information'] = plan['notes']
            plan['notes'] = list(system_packages.REQUEST_NOTES)
            return plan, list(plan['packages']), plan['notes'], True
        changes, summary, notes = translate(config, state, request)
        plan = self.service.preview_settings(name, changes)
        return plan, summary, notes + (plan['notes'] if changes else []), bool(changes)

    def list(self):
        """One authoritative receiver snapshot per engine; never start a workspace."""
        snapshots = {}
        result = []
        for path in sorted(self.service.state.glob('*/config.json')):
            name = path.parent.name
            try:
                state, config, value = self._context(name)
                engine = config['engine']
                if engine not in snapshots:
                    try:
                        rows = request_access.control(config, state.parent, {'operation': 'list'})
                        snapshots[engine] = {row['instance']: row for row in rows}
                    except (OSError, ValueError) as error:
                        snapshots[engine] = error
                snapshot = snapshots[engine]
                if isinstance(snapshot, Exception):
                    raise snapshot
                row = snapshot.get(value['instance'], {'state': 'none'})
                if row['state'] == 'applying':
                    row = self.store_summary(self.show(name))
                result.append({'name': name, **{key: val for key, val in row.items() if key != 'instance'}})
            except (OSError, ValueError) as error:
                result.append({'name': name, 'state': 'unavailable', 'message': str(error)})
        return [presentation(row) for row in result]

    @staticmethod
    def store_summary(value):
        from .connectors.companion.request_store import Store
        return Store.public(value) if value.get('state') != 'none' else {'state': 'none'}

    def _context(self, name):
        from .sandbox_options import SANDBOX_NAME, SANDBOX_NAME_ERROR
        if not isinstance(name, str) or not SANDBOX_NAME.fullmatch(name):
            raise ValueError(f'Invalid sandbox name {name!r}. {SANDBOX_NAME_ERROR}')
        state = self.service.state / name
        config = self.service.config(name)
        value = request_access.enrollment(config, state)
        if value is None or not value.get('committed', True):
            availability = _read(state / 'settings-requests/availability.json')
            if availability and availability.get('message'):
                raise ValueError(f'Settings requests are unavailable for {name}: {availability["message"]}')
            raise ValueError(f'Settings requests are not installed in {name}. Review Container updates in Factory to add them.')
        return state, config, value

    def _current(self, name, request_id=None):
        from contextlib import ExitStack
        state, config, value = self._context(name)
        frame = {'operation': 'get', 'instance': value['instance']}
        if request_id is not None:
            frame['id'] = contract.identifier(request_id)
        current = request_access.control(config, state.parent, frame)
        if current and current['state'] == 'applying':
            with ExitStack() as scope:
                try:
                    scope.enter_context(operation_locks.sandbox(name, 'recover the settings request for'))
                except ValueError:
                    return state, config, value, current
                # Completion, deletion or a newer request may have happened
                # while this reader was waiting to obtain lifecycle ownership.
                state, config, value = self._context(name)
                frame['instance'] = value['instance']
                current = request_access.control(config, state.parent, frame)
                if current and current['state'] == 'applying':
                    binding = _binding(value['instance'], current, current['job_id'])
                    receipt, receipt_error = _receipt(state)
                    if not _terminal(receipt, binding):
                        job_error = ''
                        try:
                            job = _read(settings_jobs.directory(state) / 'job.json')
                        except (OSError, ValueError) as error:
                            job, job_error = None, f'Cannot read the settings job for this request: {error}'
                        if job and job.get('id') == current['job_id'] and settings_jobs.locked(settings_jobs.directory(state) / 'job.lock'):
                            return state, config, value, current
                        # A worker may have published its terminal receipt just
                        # before releasing the job lock. Adopt it before recovery.
                        receipt, receipt_error = _receipt(state)
                        if not _terminal(receipt, binding):
                            receipt = {**(receipt if _matches(receipt, binding) else {}), 'binding': binding, 'state': 'interrupted',
                                       'message': 'The approved worker stopped without a verified result. Review the current settings before submitting another request.'}
                            details = [receipt_error, job_error]
                            if job and job.get('id') == current['job_id'] and job.get('request_id') == current['id']:
                                details += [job.get('error', ''), settings_jobs.diagnostic_output(state)]
                            if any(details):
                                receipt['host_error'] = '\n'.join(detail for detail in details if detail)
                            write_json(request_access.directory(state) / 'job.json', receipt)
                    _settle(state, receipt)
                    current = request_access.control(config, state.parent, frame)
        if current and contract.digest(contract.validate(current['request'])) != current['hash']:
            raise ValueError('The saved settings request does not match its content digest. Reopen this sandbox’s request service in Factory before deciding.')
        return state, config, value, current

    def show(self, name, request_id=None):
        state, _, value, current = self._current(name, request_id)
        if current is None:
            return presentation({'name': name, 'state': 'none'})
        result = {'name': name, **current, 'request': {**current['request'], 'reason': contract.visible_text(current['request']['reason'])}}
        receipt, receipt_error = _receipt(state)
        if receipt_error:
            result['host_error'] = receipt_error
        if (receipt and receipt.get('binding', {}).get('id') == current['id']
                and receipt.get('binding', {}).get('instance') == value['instance'] and receipt.get('host_error')):
            result['host_error'] = receipt['host_error']
        return presentation(result)

    def review(self, name, request_id):
        contract.identifier(request_id)
        with operation_locks.sandbox(name, 'review the settings request for'):
            state, config, value, current = self._current(name, request_id)
            if not current or current['state'] != 'pending':
                raise ValueError(f'Request {request_id} is no longer pending. Check its current status.')
            try:
                plan, summary, notes, needed = self._plan(name, config, state, current['request'])
            except SetupNeeded as error:
                (request_access.directory(state) / 'review.json').unlink(missing_ok=True)
                return {'name': name, 'id': request_id, 'ready': False, 'message': str(error),
                        'setup_section': error.section,
                        'setup_action': error.action,
                        'summary': ['Turn Web Search on'], 'notes': [],
                        'reason': contract.visible_text(current['request']['reason'])}
            review = {'review_id': secrets.token_hex(32), 'instance': value['instance'], 'id': request_id,
                      'hash': current['hash'], 'revision': plan['revision'],
                      'operation_digest': operation_digest(execution(plan)),
                      'approve_label': 'Approve installation' if current['request']['intent']['type'] == contract.PACKAGES else 'Approve changes' if needed else 'Confirm available',
                      'intent': current['request']['intent'], 'summary': summary,
                      'notes': notes, 'information': plan.get('information', []),
                      'runtime_effect': plan['runtime_effect'], 'completion': plan.get('completion', 'Settings updated.')}
            write_json(request_access.directory(state) / 'review.json', review)
            return {'name': name, **review, 'ready': True, 'reason': contract.visible_text(current['request']['reason'])}

    def approve(self, name, review_id):
        if (not isinstance(review_id, str) or len(review_id) != 64
                or any(char not in '0123456789abcdef' for char in review_id)):
            raise ValueError('Review ID must be the 64-character hexadecimal review_id returned by requests review.')
        with operation_locks.sandbox(name, 'approve the settings request for'):
            state, config, value, current = self._current(name)
            review_path = request_access.directory(state) / 'review.json'
            review = _read(review_path)
            if (not review or not hmac.compare_digest(review['review_id'], review_id)
                    or review['instance'] != value['instance'] or not current
                    or current['id'] != review['id'] or current['hash'] != review['hash'] or current['state'] != 'pending'):
                raise ValueError('This settings-request review is no longer current. Review the pending request again before approving.')
            settings_plan.check(state, review['revision'])
            plan, summary, notes, needed = self._plan(name, config, state, current['request'])
            if (summary != review['summary'] or plan['runtime_effect'] != review['runtime_effect']
                    or operation_digest(execution(plan)) != review['operation_digest']
                    or notes != review['notes'] or plan.get('information', []) != review.get('information', [])):
                raise ValueError('The effects changed after review. Review the pending request again before approving.')
            plan.setdefault('operation', 'update')
            plan.update(title='Settings request', completion=review['completion'])
            with settings_jobs.claim_slot(state) as lock_fd:
                job = secrets.token_hex(16)
                binding = _binding(value['instance'], current, job)
                receipt = {'binding': binding, 'state': 'prepared', 'revision': review['revision'],
                           'intent': review['intent'], 'summary': review['summary'],
                           'operation_digest': review['operation_digest']}
                receipt_path = request_access.directory(state) / 'job.json'
                write_json(receipt_path, receipt)
                try:
                    request_access.control(config, state.parent, {'operation': 'claim', 'instance': value['instance'],
                        'id': current['id'], 'hash': current['hash'], 'job': job})
                except (OSError, ValueError):
                    receipt['state'] = 'abandoned'
                    write_json(receipt_path, receipt)
                    raise
                # Remove the single-use review only after winning the CAS.
                review_path.unlink()
                if not needed:
                    receipt.update(state='already_satisfied', message=' '.join(notes))
                    write_json(receipt_path, receipt)
                    _settle(state, receipt)
                    return {'id': current['id'], 'state': receipt['state'], 'message': receipt['message']}
                try:
                    launched = settings_jobs.start_job(state, plan, lock_fd=lock_fd, identifier=job, request_binding=binding)
                except Exception as error:
                    receipt.update(state='failed', host_error=f'Cannot start the approved settings update: {error}',
                        message='The approved settings update could not start. Ask the user to open this request in Factory for its diagnostic and review the current settings before retrying.')
                    write_json(receipt_path, receipt)
                    try:
                        _settle(state, receipt)
                    except (OSError, ValueError) as delivery:
                        raise ValueError(f'{receipt["host_error"]}. Its saved result could not be delivered: {delivery}') from error
                    raise
                return {'id': current['id'], 'state': 'applying', 'job': launched}

    def reject(self, name, request_id):
        contract.identifier(request_id)
        with operation_locks.sandbox(name, 'reject the settings request for'):
            state, config, value = self._context(name)
            result = request_access.control(config, state.parent, {'operation': 'reject', 'instance': value['instance'], 'id': request_id})
            (request_access.directory(state) / 'review.json').unlink(missing_ok=True)
            return result


def finish(state, binding):
    """The detached worker's final phase, after inherited locks are closed."""
    state = Path(state)
    with operation_locks.sandbox(state.name, 'record the settings-request result for', wait=True):
        receipt = _read(state / 'settings-requests/job.json')
        try:
            config = json.loads((state / 'config.json').read_text())
        except FileNotFoundError:
            return
        value = request_access.enrollment(config, state)
        if (not value or value['instance'] != binding['instance'] or not _matches(receipt, binding)
                or receipt.get('state') not in ('applied', 'failed', 'interrupted', 'already_satisfied')):
            return
        try:
            _settle(state, receipt)
        except (OSError, ValueError) as error:
            print(f'Settings-request result remains saved for retry; delivery failed: {error}', flush=True)


if __name__ == '__main__':
    import sys
    action, state, binding = sys.argv[1:]
    if action != 'settle':
        raise SystemExit('Use the Factory requests commands to review or decide requests.')
    finish(Path(state), contract.loads(binding))

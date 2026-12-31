"""Host review and application of the finite sandbox settings-request intents."""
import hmac
import hashlib
import json
from pathlib import Path
import secrets

from . import host_platform, operation_locks, primary_workspace, request_access, settings_batch, settings_jobs, settings_plan, system_packages, web_access
from .containers.dev.shared import request_contract as contract
from .settings_catalog import NETWORK_VALUES
from .sandbox_options import options

write_json = request_access._write


class SetupNeeded(ValueError):
    section = 'web-search'
    action = 'network-settings'


class RepositoryAccessNeeded(SetupNeeded):
    section = 'network'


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
    elif isinstance(intent, dict) and kind == contract.GPU:
        result['summary'] = list(intent['gpus'])
    result['change_heading'] = 'Packages to install' if kind == contract.PACKAGES else 'Requested change'
    if value.get('request', {}).get('version') == contract.REQUEST_VERSION:
        groups = request_groups(value['request'])
        result.update(label='Settings request', change_heading='Requested changes', groups=groups,
                      summary=[line for group in groups for line in group['summary']])
    result['attention'] = value.get('state') in ('pending', 'applying', 'failed', 'interrupted') or (
        value.get('state') == 'unavailable' and (value.get('previous') or {}).get('state') in ('pending', 'applying'))
    return result


def request_groups(request):
    groups = []
    for intent in contract.intents(request):
        kind = intent['type']
        if kind == contract.DESTINATIONS:
            lines = [f'Allow {row["host"]}:{row["port"]}' for row in intent['destinations']]
        elif kind == contract.SEARCH:
            lines = [f'Turn Web Search {"on" if intent["enabled"] else "off"}']
        elif kind == contract.GPU:
            lines = ['Allow ' + identifier for identifier in intent['gpus']]
        elif kind == contract.SCRATCH_VM:
            lines = [intent['action'].capitalize() + ' this sandbox’s scratch VM']
        elif kind == contract.SCRATCH_NETWORK:
            from .scratch_policy import connectivity
            lines = [connectivity(intent)]
        elif kind == contract.SCRATCH_SIZE:
            lines = [f'{intent["cpus"]} vCPUs · {intent["memory_gib"]} GiB RAM · {intent["disk_gib"]} GiB disk']
        else:
            lines = list(intent['packages'])
        groups.append({'label': contract.INTENTS[kind]['title'], 'summary': lines})
    return groups


def intent_fields(request):
    return ({'intents': request['changes']} if request['version'] == contract.REQUEST_VERSION
            else {'intent': request['intent']})


def _read(path):
    try:
        return contract.loads(Path(path).read_bytes())
    except FileNotFoundError:
        return None


def _destinations(config, state, intent):
    from . import sandbox
    mode = config.get('network', 'allowlist')
    if mode not in NETWORK_VALUES:
        raise ValueError(f'Cannot review destinations with Network mode {mode!r}. Choose a valid network mode in Settings first.')
    requested = [(row['host'], row['port']) for row in intent['destinations']]
    local = {port for host, port in requested if host == 'local-model.internal'}
    if mode == 'unrestricted':
        if local:
            # On an unrestricted network only the inference companion has the
            # gateway socket. The workspace cannot resolve this private alias.
            raise ValueError('local-model.internal is a Restricted gateway address. Use a reachable server address '
                             'or switch to Restricted networking in Settings before requesting this address.')
        return {}, [], ['Network mode is Unrestricted; these destinations are already accessible.']

    text = (Path(state) / 'allowlist.txt').read_text()
    existing = set(contract.parse_rules(text))
    additions = [rule for rule in requested if rule not in existing]
    changes, notes = {}, []
    summary = [f'Allow {host}:{port}' for host, port in additions]
    if additions:
        # Preserve comments and ordering in the user's existing rules.
        changes['allowlist'] = text + ('\n' if text and not text.endswith('\n') else '') + ''.join(
            f'{host}:{port}\n' for host, port in additions)
    if local:
        configured = {port for _, port in sandbox.local_gateway_rules(config)}
        if not config.get('local_model_gateway'):
            # Installing the mapping activates every existing rule for the alias.
            other = {port for host, port in existing if host == 'local-model.internal'} - local
            if other:
                ports = ', '.join(map(str, sorted(other)))
                raise ValueError(f'Enabling local-model.internal would also open ports {ports}. Include them in '
                                 'the request or remove their unused rules in Network settings first.')
        missing = local - configured
        if missing or not config.get('local_model_gateway'):
            previous = config.get('local_model_ports')
            ports = [previous] if previous else []
            ports.extend(map(str, sorted(missing)))
            changes['local_model_ports'] = ','.join(ports) or None
            candidate = dict(config)
            sandbox.configure_local_gateway(candidate, changes['local_model_ports'], existing.union(additions))
            host_platform.check_model_gateway(candidate)
            summary.extend(f'Connect local-model.internal:{port}' for port in sorted(local)
                           if ('local-model.internal', port) in existing)
            label = 'port' if len(local) == 1 else 'ports'
            notes.append(f'Gives the sandbox access to {label} {", ".join(map(str, sorted(local)))} on this computer. '
                         'Factory replaces the gateway and workspace containers, interrupting running processes.')
    if not changes:
        return {}, [], ['All requested destinations are already allowed.']
    return changes, summary, notes


def translate(config, state, request):
    """Compile only declared intents; keep all other saved choices intact."""
    intent = contract.validate(request)['intent']
    if intent['type'] == contract.GPU:
        from . import gpu_access
        previous = gpu_access.selection(config.get('gpus'))
        selected = sorted(set(previous) | set(intent['gpus']))
        gpu_access.validate({**config, 'gpus': selected})
        notes = gpu_access.review_notes(selected)
        return ({'gpus': selected} if selected != previous else {},
                ['Allow ' + item for item in selected if item not in previous], notes)
    if intent['type'] == contract.PACKAGES:
        raise ValueError('Package installation uses its own reviewed operation, not a settings update.')
    selected = options(config.get('options'))
    if intent['type'] == contract.DESTINATIONS:
        return _destinations(config, state, intent)
    enabled = intent['enabled']
    agent = primary_workspace.agent(config)
    if agent == 'opencode':
        raise ValueError('OpenCode uses its own web tools. Request the required destinations in Network instead.')
    if primary_workspace.uses_inference(agent):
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


def write_receipt(state, receipt):
    write_json(request_access.directory(state) / 'job.json', receipt)
    from . import manager_requests
    manager_requests.mirror(state, receipt)


def _receipt(state):
    path = Path(state) / 'settings-requests/job.json'
    try:
        return _read(path), ''
    except (OSError, ValueError) as error:
        return None, f'Cannot read the settings-request receipt {path}: {error}. Review the current settings before submitting another request.'


def execution(plan):
    """The exact executable input covered by a request review and receipt."""
    changes = plan.get('changes', {})
    forbidden = {'prompt', 'prompt_choice', 'prompt_name', 'prompt_text', 'system_prompt'}
    if ({'editor','editor_private','editor_password'} & plan.keys()
            or isinstance(changes, dict) and {'editor','editor_private','editor_password'} & changes.keys()
            or any(row == 'editor' or isinstance(row, dict) and row.get('id') == 'editor' for row in plan.get('steps', []))):
        raise ValueError('Settings requests cannot change editor connections or passwords. Use manual Factory settings for those choices.')
    if (forbidden & plan.keys() or isinstance(changes, dict) and forbidden & changes.keys()
            or any(row == 'prompt' or isinstance(row, dict) and row.get('id') == 'prompt' for row in plan.get('steps', []))):
        raise ValueError('Settings requests cannot change prompt add-ons. Use manual Factory settings for those instructions.')
    operation = plan.get('operation', 'update')
    if isinstance(changes, dict) and 'scratch_vm' in changes:
        raise ValueError('Settings requests cannot grant scratch VM permissions. Use Factory settings.')
    if operation == 'scratch':
        if changes or not isinstance(plan.get('scratch'), dict):
            raise ValueError('A scratch VM request must contain only its reviewed VM operation.')
        return {'operation': operation, 'scratch': plan['scratch']}
    if operation == 'update':
        return plan['changes']
    if operation == 'install-system-packages':
        return {'operation': operation, 'packages': system_packages.package_names(plan['packages'])}
    if operation == 'batch':
        if plan.get('profile') or plan.get('skill_import') or plan.get('web_keys') or plan.get('clear_keys'):
            raise ValueError('Settings requests cannot change profiles or prompt add-ons, import skills or supply credentials. Use manual Factory settings for those changes.')
        return {'operation': operation, 'changes': plan['changes'],
                'packages': system_packages.package_names(plan['packages']) if plan.get('packages') else []}
    raise ValueError(f'Settings requests cannot run operation {operation!r}. Review the request again.')


def verify_worker(state, binding, changes, revision):
    receipt = _read(request_access.directory(state) / 'job.json')
    if (not _matches(receipt, binding) or receipt.get('state') != 'prepared' or receipt.get('revision') != revision
            or receipt.get('operation_digest') != operation_digest(changes)):
        raise ValueError('The approved settings-request operation no longer matches its worker input. Review the request again in Factory.')
    settings_plan.check(state, revision)


def completed(state, binding, job):
    """Save the worker result for publication after inherited locks close."""
    path = request_access.directory(state) / 'job.json'
    receipt = _read(path)
    if not _matches(receipt, binding) or job.get('id') != binding['job']:
        raise ValueError('Cannot record the settings-request result: its worker identity changed. Review this sandbox in Factory.')
    if receipt.get('state') != 'prepared':
        return  # A stale worker callback cannot replace a saved terminal result.
    succeeded = job['status'] == 'succeeded'
    title = 'Settings' if 'intents' in receipt else contract.INTENTS[receipt['intent']['type']]['title']
    code = job.get('exit_code')
    # Raw host diagnostics belong to the user's review, never to the sandbox.
    public = (job.get('completion') or 'Settings updated.') if succeeded else (
        f'Applying the approved {title} change stopped during the settings update'
        + (f' (exit {code})' if type(code) is int else '')
        + '. Ask the user to open this settings request in Factory for the diagnostic and review the current settings before retrying.')
    receipt.update(state='applied' if succeeded else 'interrupted' if type(code) is int and code < 0 else 'failed', message=public)
    if job.get('steps'):
        receipt['steps'] = [{**row, 'status': 'uncertain' if row['status'] == 'running' and not succeeded else row['status']}
                            for row in job['steps']]
    if job.get('error'):
        receipt['host_error'] = job['error'] + ('\n' + job['output'] if job.get('output') else '')
    write_receipt(state, receipt)
    # Neither success nor failure becomes public while an inherited lifecycle
    # or job lock can still block review of the agent's next request.


def _publication(config, state, receipt):
    return ({'engine': config['engine']}, Path(state).parent.resolve(), {'operation': 'settle',
        'instance': receipt['binding']['instance'], 'id': receipt['binding']['id'],
        'job': receipt['binding']['job'], 'state': receipt['state'], 'message': receipt.get('message', '')})


def _settle(publication):
    # This frozen destination and CAS message need no saved-state reads or
    # writes after releasing lifecycle ownership, including after deletion.
    from . import manager_requests
    try:
        result = request_access.control(*publication)
    except (OSError, ValueError) as error:
        manager_requests.delivered(publication[1], publication[2], error=error)
        raise
    manager_requests.delivered(publication[1], publication[2])
    return result


def _delivery_key(state, binding):
    return json.dumps([str(Path(state).resolve()), binding['instance'], binding['job']])


class Requests:
    def __init__(self, service):
        self.service = service

    def _plan(self, name, config, state, request, *, enrollment):
        request = contract.validate(request)
        first = contract.intents(request)[0]
        if first['type'] in contract.SCRATCH:
            from . import scratch_dispatch
            vm = scratch_dispatch.plan(state, enrollment, first)
            groups = request_groups(request)
            plan = {'operation': 'scratch', 'scratch': vm, 'revision': settings_plan.revision(state),
                    'runtime_effect': 'scratch', 'request_groups': groups,
                    'completion': 'Scratch VM request applied.'}
            return plan, groups[0]['summary'], vm['summary'], True
        required = []
        if any(intent['type'] == contract.PACKAGES for intent in contract.intents(request)):
            required = system_packages.missing_destinations(config, state)
            if required:
                if contract.DESTINATIONS not in enrollment.get('capabilities', [contract.DESTINATIONS, contract.SEARCH]):
                    hosts = ', '.join(f'{row["host"]}:{row["port"]}' for row in required)
                    raise RepositoryAccessNeeded(f'APT needs repository access to {hosts}. '
                        'Network requests are unavailable for this sandbox. Allow these destinations in Settings, then review installation again.')
                # A package request includes its prerequisites in the same user
                # review. Never install first or change the network mode. The
                # executable batch and every derived destination are digest-bound.
                request = contract.validate({'version': contract.REQUEST_VERSION,
                    'changes': [*contract.intents(request), {'type': contract.DESTINATIONS, 'destinations': required}],
                    'reason': request['reason']})
        if request['version'] == contract.REQUEST_VERSION:
            sections, extra = [], []
            for intent in contract.intents(contract.validate(request)):
                title = contract.INTENTS[intent['type']]['title']
                if intent['type'] == contract.PACKAGES:
                    prepared = {**system_packages.preview(intent['packages']), 'title': title}
                else:
                    changes, summary, notes = translate(config, state,
                        {'version': contract.VERSION, 'intent': intent, 'reason': request['reason']})
                    extra.extend(notes)
                    prepared = {'operation': 'update', 'title': title, 'changes': changes,
                                'summary': [{'label': title, 'type': 'multi', 'before': [], 'after': summary}] if changes else []}
                sections.append((intent['type'], prepared))
            plan = settings_batch.preview(self.service, name, settings_batch.compose(config, state, sections))
            if required:
                plan['notes'].append('Includes the APT repository destinations required for this installation. '
                                     'Approval adds the listed destinations before APT runs; Restricted mode and other rules are kept. '
                                     'These destinations stay saved even if installation fails. Redirects to other hosts still need approval.')
            groups = request_groups(request)
            plan['request_groups'] = groups
            return plan, [line for group in groups for line in group['summary']], list(dict.fromkeys(extra + plan['notes'])), plan['runtime_effect'] != 'none'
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

    def _current(self, name, request_id=None, *, recover=True):
        from contextlib import ExitStack
        state, config, value = self._context(name)
        frame = {'operation': 'get', 'instance': value['instance']}
        if request_id is not None:
            frame['id'] = contract.identifier(request_id)
        current = request_access.control(config, state.parent, frame)
        if recover and current and current['state'] == 'applying':
            binding = _binding(value['instance'], current, current['job_id'])
            with operation_locks.request_delivery(_delivery_key(state, binding)) as publisher, ExitStack() as scope:
                if not publisher:
                    return state, config, value, current
                # A preceding publisher can commit before its RPC returns.
                # Recheck under the delivery gate before touching lifecycle.
                current = request_access.control(config, state.parent, frame)
                if not current or current['state'] != 'applying' or current.get('job_id') != binding['job']:
                    return state, config, value, current
                try:
                    scope.enter_context(operation_locks.sandbox(name, 'recover the settings request for'))
                except operation_locks.LockBusy:
                    return state, config, value, current
                # Completion, deletion or a newer request may have happened
                # while this reader was waiting to obtain lifecycle ownership.
                state, config, value = self._context(name)
                frame['instance'] = value['instance']
                current = request_access.control(config, state.parent, frame)
                if (value['instance'] != binding['instance'] or current and
                        (current['id'] != binding['id'] or current.get('job_id') != binding['job'])):
                    return state, config, value, current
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
                            result_file = settings_batch.receipt_path(state, binding['job'])
                            try:
                                result = settings_batch.read_result(state, binding['job'])
                            except (OSError, ValueError) as error:
                                result = None
                                details.append(f'Cannot read combined settings result at {result_file}: {error}')
                            if (result and result.get('binding') == binding
                                    and result.get('revision') == receipt.get('revision')
                                    and result.get('operation_digest') == receipt.get('operation_digest')):
                                receipt['steps'] = [{**row, 'status': 'uncertain' if row['status'] == 'running' else row['status']}
                                                    for row in result['steps']]
                                if result.get('status') == 'succeeded':
                                    receipt.update(state='applied', message='All approved settings changes applied.')
                                elif result.get('status') == 'failed':
                                    receipt.update(state='failed', message='The approved settings update stopped. Ask the user to review its completed and remaining changes in Factory before retrying.')
                                if result.get('error'):
                                    details.append(result['error'])
                            if any(details):
                                receipt['host_error'] = '\n'.join(detail for detail in details if detail)
                            write_receipt(state, receipt)
                    publication = _publication(config, state, receipt)
                    scope.close()
                    _settle(publication)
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
        if (receipt and receipt.get('binding', {}).get('id') == current['id']
                and receipt.get('binding', {}).get('instance') == value['instance'] and receipt.get('steps')):
            result['steps'] = receipt['steps']
        return presentation(result)

    def review(self, name, request_id):
        contract.identifier(request_id)
        with operation_locks.sandbox(name, 'review the settings request for'):
            state, config, value, current = self._current(name, request_id, recover=False)
            if not current or current['state'] != 'pending':
                raise ValueError(f'Request {request_id} is no longer pending. Check its current status.')
            try:
                plan, summary, notes, needed = self._plan(name, config, state, current['request'], enrollment=value)
            except SetupNeeded as error:
                (request_access.directory(state) / 'review.json').unlink(missing_ok=True)
                return {'name': name, 'id': request_id, 'ready': False, 'message': str(error),
                        'setup_section': error.section,
                        'setup_action': error.action,
                        'summary': [line for group in request_groups(current['request']) for line in group['summary']],
                        **({'groups': request_groups(current['request'])} if current['request']['version'] == contract.REQUEST_VERSION else {}),
                        'notes': [],
                        'reason': contract.visible_text(current['request']['reason'])}
            if plan.get('operation') == 'scratch':
                approve_label = {'reset': 'Approve reset', 'delete': 'Approve deletion'}.get(
                    plan['scratch']['action'], 'Approve request')
            elif all(row['type'] == contract.PACKAGES for row in contract.intents(current['request'])) and len(plan.get('request_groups', [])) <= 1:
                approve_label = 'Approve installation'
            else:
                approve_label = 'Approve changes' if needed else 'Confirm available'
            review = {'review_id': secrets.token_hex(32), 'instance': value['instance'], 'id': request_id,
                      'hash': current['hash'], 'revision': plan['revision'],
                      'operation_digest': operation_digest(execution(plan)),
                      'approve_label': approve_label,
                      **intent_fields(current['request']), 'summary': summary,
                      **({'groups': plan['request_groups']} if plan.get('request_groups') else {}),
                      'notes': notes, 'information': plan.get('information', []),
                      'runtime_effect': plan['runtime_effect'], 'completion': plan.get('completion', 'Settings updated.')}
            write_json(request_access.directory(state) / 'review.json', review)
            return {'name': name, **review, 'ready': True, 'reason': contract.visible_text(current['request']['reason'])}

    def approve(self, name, review_id, *, on_admitted=None):
        return self._decide(name, review_id, on_admitted=on_admitted)

    def dispatch(self, name, instance, request_id):
        """Only the host watcher supplies this identity, never an agent frame."""
        from . import scratch_dispatch
        # Don't contend with Review or Cancel for requests the host cannot
        # delegate. This read grants no authority. Admission repeats the check.
        state, _, value, current = self._current(name, recover=False)
        if (not current or current['state'] != 'pending' or value['instance'] != instance
                or current['id'] != request_id):
            return
        first = contract.intents(current['request'])[0]
        if (first['type'] not in (contract.SCRATCH_VM, contract.SCRATCH_NETWORK)
                or not scratch_dispatch.plan(state, value, first)['automatic']):
            return
        return self._decide(name, None, delegated=(instance, request_id))

    def _decide(self, name, review_id, *, on_admitted=None, delegated=None):
        terminal = []
        failure = None
        try:
            return self._approve(name, review_id, terminal, on_admitted=on_admitted, delegated=delegated)
        except Exception as error:
            failure = error
            raise
        finally:
            for state, binding, publication in terminal:
                try:
                    if publication is not None:
                        with operation_locks.request_delivery(_delivery_key(state, binding), wait=True):
                            _settle(publication)
                    else:
                        finish(state, binding, strict=True)
                except (OSError, ValueError) as delivery:
                    if failure is not None:
                        raise ValueError(f'{failure}. Its saved result could not be delivered: {delivery}') from failure
                    raise

    def _approve(self, name, review_id, terminal, *, on_admitted=None, delegated=None):
        if delegated is None and (not isinstance(review_id, str) or len(review_id) != 64
                or any(char not in '0123456789abcdef' for char in review_id)):
            raise ValueError('Review ID must be the 64-character hexadecimal review_id returned by requests review.')
        with operation_locks.sandbox(name, 'approve the settings request for'):
            state, config, value, current = self._current(name, recover=False)
            review_path = request_access.directory(state) / 'review.json'
            if delegated is None:
                review = _read(review_path)
                if (not review or not hmac.compare_digest(review['review_id'], review_id)
                        or review['instance'] != value['instance'] or not current
                        or current['id'] != review['id'] or current['hash'] != review['hash'] or current['state'] != 'pending'):
                    raise ValueError('This settings-request review is no longer current. Review the pending request again before approving.')
                settings_plan.check(state, review['revision'])
            elif (not current or current['state'] != 'pending' or (value['instance'], current['id']) != delegated
                  or contract.intents(current['request'])[0]['type'] not in contract.SCRATCH):
                return
            plan, summary, notes, needed = self._plan(name, config, state, current['request'], enrollment=value)
            if delegated is not None:
                from . import scratch_dispatch
                if not scratch_dispatch.allowed(config, state, value, plan['scratch']):
                    return
                review = {'revision': plan['revision'], 'operation_digest': operation_digest(execution(plan)),
                          'delegated': True, 'groups': plan['request_groups'], 'summary': summary,
                          'completion': plan['completion'], **intent_fields(current['request'])}
            elif (summary != review['summary'] or plan['runtime_effect'] != review['runtime_effect']
                    or operation_digest(execution(plan)) != review['operation_digest']
                    or plan.get('request_groups', []) != review.get('groups', [])
                    or notes != review['notes'] or plan.get('information', []) != review.get('information', [])):
                raise ValueError('The effects changed after review. Review the pending request again before approving.')
            plan.setdefault('operation', 'update')
            plan.update(title='Settings request', completion=review['completion'])
            with settings_jobs.claim_slot(state) as lock_fd:
                job = secrets.token_hex(16)
                binding = _binding(value['instance'], current, job)
                receipt = {'binding': binding, 'state': 'prepared', 'revision': review['revision'],
                           **{key:review[key] for key in ('intent', 'intents', 'groups', 'delegated') if key in review}, 'summary': review['summary'],
                           'operation_digest': review['operation_digest']}
                if on_admitted is not None:
                    on_admitted(plan, binding, review)
                write_receipt(state, receipt)
                try:
                    request_access.control(config, state.parent, {'operation': 'claim', 'instance': value['instance'],
                        'id': current['id'], 'hash': current['hash'], 'job': job})
                except (OSError, ValueError) as error:
                    receipt.update(state='abandoned', host_error=f'Could not claim the reviewed request: {error}. Refresh its status before retrying.')
                    write_receipt(state, receipt)
                    raise
                # Remove the single-use review only after winning the CAS.
                if delegated is None:
                    review_path.unlink()
                if not needed:
                    receipt.update(state='already_satisfied', message=' '.join(notes))
                    write_receipt(state, receipt)
                    terminal.append((state, binding, _publication(config, state, receipt)))
                    return {'id': current['id'], 'state': receipt['state'], 'message': receipt['message']}
                try:
                    launched = settings_jobs.start_job(state, plan, lock_fd=lock_fd, identifier=job, request_binding=binding)
                except settings_jobs.DispatchUncertain:
                    # The child can already be applying this exact approval.
                    # Keep prepared authority and leave publication to its
                    # worker or the existing post-lock recovery owner.
                    raise
                except Exception as error:
                    receipt.update(state='failed', host_error=f'Cannot start the approved settings update: {error}',
                        message='The approved settings update could not start. Ask the user to open this request in Factory for its diagnostic and review the current settings before retrying.')
                    write_receipt(state, receipt)
                    terminal.append((state, binding, None))
                    raise
                return {'id': current['id'], 'state': 'applying', 'job': launched}

    def reject(self, name, request_id, *, on_decision=None):
        contract.identifier(request_id)
        with operation_locks.sandbox(name, 'reject the settings request for'):
            state, config, value = self._context(name)
            if on_decision is not None:
                _, _, _, current = self._current(name, request_id, recover=False)
                if not current or current['state'] != 'pending':
                    raise ValueError('This request is no longer pending. Refresh its status before deciding it.')
                on_decision(value, current)
            publication = ({'engine':config['engine']}, state.parent.resolve(),
                           {'operation':'reject','instance':value['instance'],'id':request_id})
            review_path = state / 'settings-requests/review.json'
            try:
                reviewed = _read(review_path)
            except (OSError, ValueError):
                reviewed = None  # Rejection does not require a readable review.
            if isinstance(reviewed, dict) and reviewed.get('instance') == value['instance'] and reviewed.get('id') == request_id:
                review_path.unlink(missing_ok=True)
        return request_access.control(*publication)


def _awaiting(state, binding):
    config = json.loads((state / 'config.json').read_text())
    value = request_access.enrollment(config, state)
    if not value or value['instance'] != binding['instance']:
        return False
    # Only the active slot can still be applying. Historical IDs may already
    # have been evicted by a later terminal request and need no delivery.
    current = request_access.control(config, state.parent,
        {'operation':'get','instance':binding['instance']})
    return bool(current and current['id'] == binding['id'] and current['state'] == 'applying'
                and current.get('job_id') == binding['job'])


def finish(state, binding, *, strict=False):
    """The detached worker's final phase, after inherited locks are closed."""
    state = Path(state)
    from contextlib import ExitStack
    with ExitStack() as scope:
        try:
            publisher = scope.enter_context(operation_locks.request_delivery(_delivery_key(state, binding)))
            if not publisher:
                if not _awaiting(state, binding):
                    return
                # A reader may abandon recovery while lifecycle is busy. The
                # designated worker retains delivery responsibility for its job.
                scope.enter_context(operation_locks.request_delivery(_delivery_key(state, binding), wait=True))
            # A competing finalizer may already have published the outcome.
            # Do not acquire lifecycle ownership for an already-terminal slot.
            if not _awaiting(state, binding):
                return
            with operation_locks.sandbox(state.name, 'record the settings-request result for', wait=True):
                config = json.loads((state / 'config.json').read_text())
                value = request_access.enrollment(config, state)
                receipt = _read(state / 'settings-requests/job.json')
                if (not value or value['instance'] != binding['instance'] or not _matches(receipt, binding)
                        or receipt.get('state') not in ('applied', 'failed', 'interrupted', 'already_satisfied')):
                    return
                publication = _publication(config, state, receipt)
            _settle(publication)
        except (OSError, ValueError) as error:
            if isinstance(error, FileNotFoundError) and error.filename == str(state / 'config.json'):
                return
            if strict:
                raise ValueError(f'The settings-request result remains saved, but its status could not be delivered: {error}. Check the request service and retry its status.') from error
            print(f'Settings-request result remains saved for retry; delivery failed: {error}', flush=True)


if __name__ == '__main__':
    import sys
    action, state, binding = sys.argv[1:]
    if action != 'settle':
        raise SystemExit('Use the Factory requests commands to review or decide requests.')
    finish(Path(state), contract.loads(binding))

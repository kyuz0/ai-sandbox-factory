"""Private model-connection forms using the existing credential owners."""
import hashlib
import hmac
import json
import secrets
import subprocess
import sys
import time
from contextlib import ExitStack

from . import hosted_models, manager_jobs, manager_lifecycle, provider_credentials, settings_plan
from .manager_store import identifier, sandbox_instance

FIELDS = frozenset(('provider', 'endpoint', 'region', 'method', 'ref', 'label', 'replace'))
ROUTING = ('endpoint', 'region', 'method')
SECRET_FIELDS = ('key', 'access_key', 'secret_key', 'session_token')
INPUT_LIMIT = 2 * 1024 * 1024  # The existing HTTP control-message ceiling.
ACTIONS = {'save': 'Save hosted model connection', 'remove': 'Remove hosted model connection'}


def public_values(values, *, managed=False):
    if managed:
        from .manager_provider_keys import values as key_values
        return key_values(values)
    if not isinstance(values, dict) or set(values) - FIELDS or any(not isinstance(item, str) for item in values.values()):
        raise ValueError('Connection drafts contain only provider, endpoint, region, authentication method and saved-key metadata. Enter credentials in the separate password fields.')
    result = dict(values)
    if result.get('provider') and result['provider'] not in hosted_models.PROVIDERS:
        raise ValueError('Choose a supported hosted model provider before saving the connection form.')
    if result.get('endpoint'):
        # A field name is not a secret boundary: reject URL credentials, query
        # tokens and incomplete endpoints before any raw text reaches a draft.
        try:
            hosted_models.connection({'provider': 'azure', 'endpoint': result['endpoint']})
        except ValueError as error:
            raise ValueError(f'This endpoint cannot be saved yet: {error} Your current text stays in this tab; complete the HTTPS endpoint without credentials or a query string, then retry saving.') from None
    if result.get('method') and result['method'] not in ('iam', 'bearer'):
        raise ValueError('Choose bearer token or IAM credentials for the Bedrock connection.')
    for field in ('ref', 'replace'):
        if result.get(field):
            identifier(result[field])
    return result


def connection(provider, values):
    return hosted_models.connection({'provider': provider, **{key: values[key] for key in ROUTING if key in values}})


def metadata(application, name, *, managed=False):
    from .manager_models import sources
    with application.sandbox(name) as (_, instance, config):
        sources(config)  # Preserve the native Pi-only boundary without starting Pi.
        rows = [{'provider': provider, **connection(provider, value)}
                for provider, value in config.get('hosted_connections', {}).items()
                if provider in hosted_models.PROVIDERS]
        result = {'name': name, 'instance': instance,
                'providers': [{'id': key, 'label': label} for key, label in hosted_models.PROVIDERS.items()],
                'connections': rows,
                'drafts': [{key: row[key] for key in ('id', 'revision', 'updated', 'instance')}
                           for row in application.store.list('drafts') if row['name'] == ('@provider-keys:' if managed else '@connections:') + name]}
        if managed:
            from . import manager_provider_keys
            result.update(manager_provider_keys.metadata(config))
        return result


def key_choices(application, name, body, *, managed=False):
    if set(body) != {'instance', 'values'}:
        raise ValueError('List saved keys for the current sandbox instance and displayed connection settings.')
    identifier(body['instance'])
    values = public_values(body['values'], managed=managed)
    from .manager_models import sources
    with application.sandbox(name, body['instance']) as (_, _, config):
        sources(config)
        if managed:
            from . import manager_provider_keys
            binding = manager_provider_keys.choice(config, values['provider'])['binding'] if values.get('provider') else None
        else:
            routing = connection(values.get('provider'), values)
            binding = hosted_models.credential_scope({'provider': values.get('provider'), **routing})
        return {'keys': [{'ref': ref, 'label': row['label']} for ref, row in provider_credentials.entries(binding).items()]
                if binding else [], 'reusable': binding is not None}


def save_draft(application, name, body, *, managed=False):
    if set(body) != {'id', 'instance', 'revision', 'values'}:
        raise ValueError('Save a connection form using its draft ID, sandbox instance, revision and nonsecret values.')
    values = public_values(body['values'], managed=managed)
    application.draft_target(name, body['instance'])
    from . import primary_workspace
    if primary_workspace.agent(application.service.config(name)) != 'pi':
        raise ValueError('Hosted model connection forms apply to Pi sandboxes. Use this sandbox’s coding-agent model controls.')
    return application.store.save_draft(body['id'], name=('@provider-keys:' if managed else '@connections:') + name, instance=body['instance'],
                                       revision=body['revision'], sections=[{'section': 'connection', 'values': values}])


def assignment(application, name, provider):
    """Bind the displayed companion state, independently of config revisions."""
    from . import inference
    config = application.service.config(name)
    if inference.enabled(config) or companion_running(config):
        status = application.service.provider_key_status(name)
    else:
        # Removing the last route can legitimately stop the companion. A
        # still-running orphan must be inspected even with no saved route.
        status = {'configured': [], 'assignments': {}}
    saved = status.get('assignments', {}).get(provider)
    return {'configured': provider in status.get('configured', []), 'assignment':
            {key: saved[key] for key in ('ref', 'label') if key in saved} if isinstance(saved, dict) else None}


def companion_running(config):
    from . import host_platform, inference, operation_locks
    name = inference.names(config)[0]
    host_platform.check_engine(config['engine'], config.get('podman_connection'), full=False)
    try:
        result = subprocess.run([config['engine'], 'ps', '-a', '--filter', f'name={name}',
            '--format', '{{.Names}}\t{{.State}}'], capture_output=True, text=True, timeout=15,
            **operation_locks.engine_child(config['name']))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f'Cannot establish the state of inference companion {name}: {manager_lifecycle.diagnostic(str(error))}. Check the container engine before retrying; absence was not confirmed.') from None
    if result.returncode:
        raise ValueError(f'Cannot establish the state of inference companion {name}: the engine query exited {result.returncode}: '
            + manager_lifecycle.diagnostic(result.stderr or result.stdout or 'No diagnostic output was returned.')
            + ' Check the container engine before retrying; absence was not confirmed.')
    matches = []
    for line in result.stdout.splitlines():
        if not line:
            continue
        fields = line.split('\t')
        if len(fields) != 2:
            raise ValueError(f'Cannot establish the state of inference companion {name}: expected its name and state, received {line!r}. Check the engine output before retrying.')
        if name in (item.lstrip('/') for item in fields[0].split(',')):
            matches.append(fields[1])
    if not matches:
        return False
    if len(matches) == 1 and matches[0] in ('running', 'exited', 'stopped', 'created', 'configured', 'dead'):
        return matches[0] == 'running'
    raise ValueError(f'Cannot confirm a running or stopped inference companion {name}: the engine reported {matches!r}. Resolve its container state before retrying.')


def credentials(value):
    if not isinstance(value, dict) or set(value) - set(SECRET_FIELDS) or any(not isinstance(item, str) for item in value.values()):
        raise ValueError('Supply credentials only as the displayed API key or AWS access key, secret key and session token fields. Nested credentials and extra operation flags are not accepted.')
    result = {key: value.get(key, '').strip() for key in SECRET_FIELDS}
    try:
        for item in result.values():
            item.encode('utf-8')
    except UnicodeError:
        raise ValueError('A credential contains invalid Unicode. Reenter the literal credential in its password field; its contents were not saved.') from None
    # Match the companion's supported credential size before admitting a job.
    if any(len(item) > 16384 or any(character in item for character in '\r\n\0') for item in result.values()):
        raise ValueError('Each credential must be a single line of at most 16,384 characters, as required by the inference companion. Correct the password field; its contents were not saved.')
    return result


def verifier(application, review):
    return hmac.digest(application._credential_review_key, identifier(review).encode(), hashlib.sha256)


def commitment(key, operation_digest, private):
    value = json.dumps({'operation': operation_digest, 'credentials': private}, sort_keys=True, separators=(',', ':')).encode()
    return hmac.digest(key, value, hashlib.sha256).hex()


def key_records(values, routing):
    refs = [values[key] for key in ('ref', 'replace') if values.get(key)]
    if not refs:
        return {}
    binding = hosted_models.credential_scope({'provider': values['provider'], **routing})
    if binding is None:
        raise ValueError('This connection does not use saved API keys. Supply its displayed AWS credential fields instead.')
    rows = provider_credentials.entries(binding)
    if any(ref not in rows for ref in refs):
        raise ValueError('A selected saved key is unavailable for this provider and endpoint. Choose a current key before reviewing; no credential was changed.')
    return {ref: {'label': rows[ref]['label'], 'scope': rows[ref]['scope']} for ref in refs}


def operation(application, name, config, values, action, private):
    provider = values.get('provider')
    if action not in ('save', 'remove') or provider not in hosted_models.PROVIDERS:
        raise ValueError('Choose Save or Remove for a listed hosted model provider.')
    current = config.get('hosted_connections', {}).get(provider)
    previous = connection(provider, current) if current is not None else None
    observed = assignment(application, name, provider)
    if action == 'remove':
        if previous is None:
            raise ValueError('This hosted provider is no longer connected. Refresh its connections; nothing was removed.')
        if any(private.values()):
            raise ValueError('Removing a connection does not accept new credential values. Keep password entry separate from this removal review.')
        return {'action': action, 'provider': provider, 'routing': previous, 'previous': previous,
                'assignment': observed, 'choice': {}, 'key_records': {}}
    routing = connection(provider, values)
    iam = provider == 'amazon-bedrock' and routing['method'] == 'iam'
    binding = hosted_models.credential_scope({'provider': provider, **routing})
    if not binding and values.get('ref') and not iam:
        raise ValueError('This provider’s authentication does not support saved API keys. Choose Enter a key or keep the assigned key for this connection; the saved draft is kept.')
    choice = {} if not binding else {'ref': values['ref']} if values.get('ref') else {
        key: values[key] for key in ('label', 'replace') if values.get(key)}
    if iam and private['key']:
        raise ValueError('AWS IAM uses access key, secret key and optional session token fields, rather than an API key or saved API-key choice.')
    if not iam and any(private[key] for key in SECRET_FIELDS if key != 'key'):
        raise ValueError('These AWS credential fields apply only to Bedrock IAM. Use the API key field for this connection.')
    if choice.get('ref') and any(private.values()):
        raise ValueError('Choose a saved API key or enter a new one; the same review cannot do both.')
    if choice.get('replace') and not choice.get('label'):
        raise ValueError('Replacing a saved key also requires its displayed key name and a newly entered API key.')
    if choice.get('label') and not private['key']:
        raise ValueError('Enter an API key before choosing to remember or replace it on this computer.')
    if private['key']:
        provider_credentials.validate_key(private['key'])
    # Reuse the owner's literal credential and complete IAM pair validation.
    hosted_models.validate({'provider': provider, **routing, **private})
    supplied = bool(private['access_key'] and private['secret_key']) if iam else bool(private['key'] or choice.get('ref'))
    if not supplied and (previous != routing or not observed['configured']):
        raise ValueError('This new or changed connection needs its own credentials. Enter a key, select an endpoint-matched saved key, or supply the complete AWS credential pair.')
    return {'action': action, 'provider': provider, 'routing': routing, 'previous': previous,
            'assignment': observed, 'choice': choice, 'key_records': key_records({'provider': provider, **choice}, routing)}


def record_review(application, state, name, instance, plan, private, session):
    operation_digest = manager_jobs.digest(plan)
    key = secrets.token_hex(16)
    record = {'id': key, 'kind': 'connection', 'root': application.store.identity, 'name': name,
              'instance': instance, 'session': manager_jobs.session_identity(session),
              'revision': settings_plan.revision(state), 'plan': plan, 'operation_digest': operation_digest,
              'credential_commitment': commitment(verifier(application, key), operation_digest, private), 'created': time.time()}
    application.store.put('reviews', key, record)
    return {'id': key, 'instance': instance, 'title': plan['title'], 'provider': plan['provider'],
            'action': plan['action'], 'routing': plan['routing'], 'previous': plan['previous'],
            'assignment': plan['assignment'], 'choice': plan['choice']}


def forget_review(application, name, body, session):
    if set(body) != {'instance', 'ref'}:
        raise ValueError('Review forgetting the exact displayed saved-key reference and sandbox instance.')
    from . import manager_provider_keys
    from .manager_models import sources
    with application.sandbox(name, identifier(body['instance'])) as (state, instance, config):
        sources(config)
        manager_lifecycle.check_recovery(state)
        plan = manager_provider_keys.forget_plan(body['ref'])
        return {**record_review(application, state, name, instance, plan, credentials({}), session),
                **manager_provider_keys.public(plan)}


def preview(application, name, body, session, *, managed=False):
    if (set(body) != {'instance', 'draft', 'revision', 'action', 'credentials'}
            or type(body['revision']) is not int or body['revision'] < 1 or not isinstance(body['action'], str)):
        raise ValueError('Review the saved connection draft, revision and displayed action with separate password input.')
    private = credentials(body['credentials'])
    from .manager_models import sources
    with application.sandbox(name, identifier(body['instance'])) as (state, instance, config):
        sources(config)
        manager_lifecycle.check_recovery(state)
        draft = application.store.get('drafts', identifier(body['draft']))
        if not draft or draft['name'] != ('@provider-keys:' if managed else '@connections:') + name or draft['instance'] != instance or draft['revision'] != body['revision']:
            raise ValueError('This connection draft changed or belongs to another sandbox instance. Resume its current revision; the saved edits are kept.')
        sections = draft.get('sections')
        if not isinstance(sections, list) or len(sections) != 1 or not isinstance(sections[0], dict) or sections[0].get('section') != 'connection':
            raise ValueError('This saved draft does not contain one connection form. Its contents are kept; choose a current connection draft.')
        values = public_values(sections[0].get('values'), managed=managed)
        if managed:
            from . import manager_provider_keys
            plan = manager_provider_keys.operation(application, name, config, values, body['action'], private)
            return {**record_review(application, state, name, instance, plan, private, session), **manager_provider_keys.public(plan)}
        plan = operation(application, name, config, values, body['action'], private)
        plan.update(title=ACTIONS[plan['action']], completion='Hosted model connection saved.' if plan['action'] == 'save' else 'Hosted model connection removed.')
        return {**record_review(application, state, name, instance, plan, private, session),
                'label': hosted_models.PROVIDERS[plan['provider']],
                'saved_key_action': ('Replace saved key “' + plan['key_records'][plan['choice']['replace']]['label'] + '” on this computer with “' + plan['choice']['label'] + '”. Other sandboxes keep their currently assigned keys.'
                    if plan['choice'].get('replace') else 'Use saved key “' + plan['key_records'][plan['choice']['ref']]['label'] + '”.'
                    if plan['choice'].get('ref') else 'Save the entered key on this computer as “' + plan['choice']['label'] + '”.' if plan['choice'].get('label') else ''),
                'credential_action': 'Use selected saved key' if plan['choice'].get('ref') else
                    'Use newly entered credentials' if any(private.values()) else 'Keep the assigned credential' if plan['action'] == 'save' else 'Remove this provider’s current credential',
                'confirmation': plan['provider'] if plan['action'] == 'remove' else '',
                'notes': ['Credentials are sent only to the existing private inference companion and optional system credential store.',
                          'Factory prepares its private model connection service and updates network rules when needed. Your main sandbox keeps running.',
                          'Existing chats, workspace files and saved drafts are kept.',
                          'The provider connection may be contacted to verify an entered or selected key.']}


def check_review(application, saved, job=None):
    if saved.get('kind') != 'connection' or saved.get('root') != application.store.identity:
        raise ValueError('This connection review belongs to another Factory root or operation. Review its current form again.')
    state = application.state(saved['name'])
    if (sandbox_instance(state) != saved['instance'] or manager_jobs.digest(saved['plan']) != saved['operation_digest']):
        raise ValueError('The reviewed connection operation or sandbox instance changed. Review its current state; no credential was changed.')
    if job and any(job[field] != saved[field] for field in ('name', 'instance', 'revision', 'operation_digest')):
        raise ValueError('The connection worker does not match the exact admitted review. No connection was changed.')
    settings_plan.check(state, saved['revision'])
    manager_lifecycle.check_recovery(state)
    plan = saved['plan']
    if plan.get('managed') is True:
        from . import manager_provider_keys
        return manager_provider_keys.check(application, saved)
    if plan.get('action') not in ACTIONS or plan.get('provider') not in hosted_models.PROVIDERS:
        raise ValueError('This connection review has no supported provider operation. Review the current connection again.')
    config = application.service.config(saved['name'])
    current = config.get('hosted_connections', {}).get(plan['provider'])
    actual = connection(plan['provider'], current) if current is not None else None
    if actual != plan['previous'] or assignment(application, saved['name'], plan['provider']) != plan['assignment']:
        raise ValueError('This provider’s connection or assigned key changed after review. Review the current assignment; the newer credential was kept.')
    values = {'provider': plan['provider'], **plan['choice']}
    if key_records(values, plan['routing']) != plan['key_records']:
        raise ValueError('The selected saved-key metadata changed after review. Choose the current key before applying; no credential was changed.')
    return plan


def apply(application, name, body, session, *, managed=False):
    required = {'review', 'instance', 'invocation'}
    if (not required <= set(body) or set(body) - required - {'credentials', 'confirmation'}
            or not isinstance(body.get('confirmation', ''), str)):
        raise ValueError('Apply the exact connection review, sandbox instance and invocation, with separate password input and the displayed removal confirmation.')
    for field in required:
        identifier(body[field])
    public = {'name': name, **{key: body[key] for key in required}, 'confirmation': body.get('confirmation', ''),
              **({'family': 'provider-keys'} if managed else {})}
    fingerprint = manager_jobs.digest(public)
    previous = manager_jobs.existing(application.store, body['review'], body['invocation'], fingerprint)
    if previous:
        recorded = application.store.get('jobs', previous['id'])
        if recorded.get('kind') != 'connection' or recorded.get('root') != application.store.identity:
            raise ValueError('This invocation identifies a different operation or Factory root. Open its original job; no connection operation was repeated.')
        return manager_lifecycle.public(application.store, recorded)
    with ExitStack() as ownership:
        with manager_jobs.review_validation(application.store, body['review'], body['invocation'], fingerprint):
            ownership.enter_context(application.sandbox(name, body['instance']))
            fd = ownership.enter_context(manager_lifecycle.claim(application.store, body['review']))
            saved = application.store.get('reviews', body['review'])
            if not saved or saved.get('name') != name or saved.get('session') != manager_jobs.session_identity(session):
                raise ValueError('This connection review belongs to another session or sandbox. Reopen its saved form and review it again.')
            if (saved['plan'].get('managed') is True) != managed:
                raise ValueError('This review belongs to different model-connection controls. Return to its original form; no credential operation was started.')
            plan = check_review(application, saved)
            if managed:
                from .manager_provider_keys import confirmation
                expected_confirmation = confirmation(plan)
            else:
                expected_confirmation = plan['provider'] if plan['action'] == 'remove' else ''
            if public['confirmation'] != expected_confirmation:
                raise ValueError('Type the displayed provider ID to confirm removal of that connection and its current credential.' if not managed else
                                 'Type the displayed provider ID or saved-key name exactly to confirm this removal. Your form and credentials are kept.')
            private = credentials(body.get('credentials', {}))
            key = verifier(application, saved['id'])
            if not hmac.compare_digest(commitment(key, saved['operation_digest'], private), saved['credential_commitment']):
                raise ValueError('The password input changed or Factory restarted after review. Your nonsecret draft is kept; reenter credentials and review this connection again.')
            envelope = json.dumps({'run': True, 'credentials': private, 'verifier': key.hex()}, separators=(',', ':'))
            if len(envelope.encode()) > INPUT_LIMIT:
                raise ValueError('Connection worker input exceeds the 2 MiB control-message ceiling. Shorten the submitted form before reviewing again.')
        job, created = manager_jobs.admit(application.store, saved['id'], body['invocation'], fingerprint, saved)
        if created:
            manager_lifecycle.launch(application.store, job, fd, private_input=envelope)
        return manager_lifecycle.public(application.store, application.store.get('jobs', job['id']))


def execute(root, key, fd, envelope):
    from contextvars import copy_context
    def run():
        try:
            return _execute(root, key, fd, envelope)
        except Exception as error:
            # Keep constructor/ownership errors in the same redaction context
            # as the private input; no raw exception escapes to main's logger.
            raise ValueError(manager_lifecycle.diagnostic(str(error))) from None
    return copy_context().run(run)


def _execute(root, key, fd, envelope):
    from . import cli_support, operation_locks
    from .manager_application import Application
    if not isinstance(envelope, dict) or set(envelope) != {'run', 'credentials', 'verifier'} or envelope['run'] is not True:
        raise ValueError('The connection worker did not receive its complete trusted input. No credential operation was started.')
    private = credentials(envelope['credentials'])
    for value in private.values():
        cli_support.remember_secret(value)
    try:
        verifier_key = bytes.fromhex(envelope['verifier'])
        if len(verifier_key) != 32:
            raise ValueError()
    except (TypeError, ValueError):
        raise ValueError('The connection worker input has no valid review verifier. No credential operation was started.') from None
    application = Application(root)
    store = application.store
    try:
        job = store.get('jobs', identifier(key))
        if not job or job.get('kind') != 'connection' or job.get('root') != store.identity:
            raise ValueError('The connection worker has no matching root admission. No credential operation was started.')
        with manager_lifecycle.claim(store, key, fd), ExitStack() as ownership:
            started, confirmed = False, False
            phase = 'Validate reviewed connection operation'
            steps = [{'id': 'connection', 'label': job['title'], 'status': 'running'}]
            try:
                ownership.enter_context(operation_locks.sandbox(job['name'], 'apply a model connection for'))
                saved = store.get('reviews', job['review'])
                if not saved or job['status'] != 'admitted':
                    raise ValueError('The exact connection admission is no longer available. Review its current state again.')
                plan = check_review(application, saved, job)
                if not hmac.compare_digest(commitment(verifier_key, saved['operation_digest'], private), saved['credential_commitment']):
                    raise ValueError('The connection worker input does not match its exact reviewed operation. No credential operation was started.')
                manager_jobs.publish(store, key, {'status': 'running', 'steps': steps})
                phase = 'Apply reviewed connection operation'
                started = True
                if plan.get('managed') is True:
                    from . import manager_provider_keys
                    result = manager_provider_keys.run(application, job['name'], plan, private,
                        lambda line: print(manager_lifecycle.diagnostic(line), flush=True))
                elif plan['action'] == 'remove':
                    application.service.hosted_remove(job['name'], plan['provider'])
                else:
                    value = {'provider': plan['provider'], **plan['routing'], **private}
                    if plan['choice']:
                        value['credential'] = ({'ref': plan['choice']['ref']} if plan['choice'].get('ref') else
                                               {'key': private['key'], **plan['choice']})
                    application.service.hosted_save(job['name'], value)
                phase = 'Verify saved model connection'
                if plan.get('managed') is True:
                    manager_provider_keys.verify(application, job['name'], plan, result)
                else:
                    config = application.service.config(job['name'])
                    actual = config.get('hosted_connections', {}).get(plan['provider'])
                    status = assignment(application, job['name'], plan['provider'])
                    if plan['action'] == 'remove':
                        if actual is not None or status['configured']:
                            raise ValueError('The owner returned but the provider is still connected. Inspect its current connection before retrying.')
                    elif actual is None or connection(plan['provider'], actual) != plan['routing'] or not status['configured']:
                        raise ValueError('The owner returned but the connection or assigned credential was not confirmed. Inspect its current connection before retrying.')
                    elif plan['choice'].get('ref') and (status['assignment'] or {}).get('ref') != plan['choice']['ref']:
                        raise ValueError('The owner returned but the selected saved-key assignment was not confirmed. Inspect its current key before retrying.')
                    elif plan['choice'].get('label') and (status['assignment'] or {}).get('label') != plan['choice']['label']:
                        raise ValueError('The owner returned but the saved-key name was not confirmed. Inspect its current key before retrying.')
                confirmed = True
                steps[0]['status'] = 'completed'
                phase = 'Record completed connection operation'
                manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps})
            except Exception as error:
                steps[0]['status'] = 'completed' if confirmed else 'uncertain' if started else 'failed'
                message = manager_lifecycle.diagnostic(f'{phase}: {error}' +
                    (' The operation started; inspect the current connection and key before reviewing another action. Nothing is repeated automatically.' if started else ' No connection operation was started.'))
                try:
                    manager_jobs.publish(store, key, {'status': 'uncertain' if started else 'failed', 'steps': steps, 'error': message})
                except Exception as recording:
                    raise ValueError(f'{message} Saving the terminal connection receipt also failed: {manager_lifecycle.diagnostic(str(recording))}. Inspect Jobs before retrying.') from None
                raise ValueError(message) from None
    finally:
        application.close()


def main():
    try:
        root, key, fd = sys.argv[1:]
        raw = sys.stdin.buffer.read(INPUT_LIMIT + 1)
        if len(raw) > INPUT_LIMIT:
            raise ValueError('Connection worker input exceeds the control-message ceiling. No credential operation was started.')
        execute(root, key, int(fd), json.loads(raw))
    except Exception as error:
        print(manager_lifecycle.diagnostic(str(error)), file=sys.stderr, flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()

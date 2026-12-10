"""Reviewed private setup for Slack, project repositories, SSH and selected advisors."""
from contextlib import ExitStack
from datetime import datetime
import hmac
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import time

from . import (advisor_credentials, cli_recipes, manager_connections, manager_jobs, manager_lifecycle,
               primary_workspace, repositories, sandbox, sandbox_advisors, sandbox_ssh, settings_plan)
from .connectors.companion.repository_store import validate_token
from .manager_store import identifier

KIND = 'service-key'
SLACK = {'botToken': 'Slack bot token', 'userToken': 'Slack user token'}
ACTIONS = {'slack-set': 'Save Slack token', 'slack-remove': 'Remove Slack token',
           'repository-set': 'Save repository token', 'repository-forget': 'Forget repository token',
           'ssh-generate': 'Generate SSH key', 'advisor-copy': 'Copy advisor sign-in'}
_LIMIT = 2 * 1024 * 1024


def _intent(value):
    if not isinstance(value, dict) or set(value) != {'action', 'target'}:
        raise ValueError('Choose one service action and its displayed target.')
    action, target = value['action'], value['target']
    if (not isinstance(action, str) or action not in ACTIONS or not isinstance(target, str)
            or action.startswith('slack-') and target not in SLACK
            or action.startswith('repository-') and not re.fullmatch(r'[a-f0-9]{64}', target)
            or action == 'ssh-generate' and target != 'ssh'
            or action == 'advisor-copy' and target not in advisor_credentials.LABELS):
        raise ValueError('Choose an available private setup action and target.')
    return {'action': action, 'target': target}


def _credentials(values, supplied):
    action = values['action']
    if not isinstance(supplied, dict) or set(supplied) != ({'token'} if action.endswith('-set') else set()):
        raise ValueError('Enter only the new token for a Save action. Other actions accept no credentials.')
    if supplied:
        token = supplied['token']
        if action == 'repository-set':
            validate_token(token)
        else:
            prefix = 'xoxb-' if values['target'] == 'botToken' else 'xoxp-'
            if (not isinstance(token, str) or not token.startswith(prefix) or len(token) > 16000
                    or any(c.isspace() for c in token) or len(json.dumps({values['target']: token})) > 32769):
                raise ValueError(f'Enter a {prefix} Slack token without spaces that fits the credential helper.')
        if len(json.dumps(supplied)) + 256 > _LIMIT:
            raise ValueError('The token exceeds the private worker input limit.')
    return dict(supplied)


def _drafts(application, name):
    return [{k: row[k] for k in ('id', 'revision', 'instance', 'updated')}
            for row in application.store.list('drafts') if row['name'] == '@service-keys:' + name]


def metadata(application, name):
    with application.sandbox(name) as (state, instance, config):
        manager_lifecycle.validate_config(config, name)
        pi = primary_workspace.agent(config) == 'pi'
        return {'name': name, 'instance': instance, 'slack': pi, 'ssh': sandbox_ssh.enabled(config),
                'repositories': repositories.public_connections(config),
                'advisors': [p for p in config.get('advisors', {}).get('providers', []) if pi and p in advisor_credentials.LABELS],
                'slack_labels': SLACK, 'advisor_labels': advisor_credentials.LABELS, 'action_labels': ACTIONS,
                'forge_labels': {value: label for label, value in repositories.SERVICES},
                'drafts': _drafts(application, name)}


def _runtime(config, resource):
    item = sandbox.inspect(config, resource)
    return (item['Id'] if item and item['State']['Running'] else '')


def _repository_metadata(service, name):
    try:
        status = service.repository_token_status(name)
        tokens = status['tokens'] if status['tokens'] is not None else service.repository_tokens(name)
        result = {}
        for key, row in tokens.items():
            url, forge = repositories.project_url(row['url'], row['forge'])
            info = {'url': url, 'forge': forge}
            if key != repositories.identifier(info):
                raise ValueError('Invalid project binding')
            revision = row.get('revision')
            if revision is not None and (not isinstance(revision, str) or not re.fullmatch('[a-f0-9]{64}', revision)):
                raise ValueError('Invalid assignment revision')
            result[key] = {**info, 'saved_at': datetime.fromisoformat(row['saved_at']).isoformat(), 'revision': revision}
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        raise ValueError('Cannot read saved repository token metadata. Check the repository companion and refresh.') from None


def _public_key(service, name, *, generate=False):
    # A public-key comment is arbitrary user-authored text. Display only the
    # key type and its base64 blob, which are all the Git host requires.
    try:
        key = service.ssh_key(name, generate)
    except (ValueError, OSError, subprocess.SubprocessError):
        raise ValueError('Cannot read the SSH public key. Check its status and unlock it if needed.') from None
    match = re.fullmatch(r'(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) ([A-Za-z0-9+/]+={0,2})(?: [^\r\n]*)?', key)
    if not match:
        raise ValueError('The SSH companion did not return a public key.')
    return ' '.join(match.groups())


def _file_stamp(config, container, relative):
    # Identity, mtime and ctime detect same-slot rotations without reading a
    # credential file. The path is chosen by the host, never by the client.
    script = ('import json, pathlib, sys\np=pathlib.Path.home()/sys.argv[1]\n'
              'paths=sorted(p.glob("*.keyring")) if sys.argv[1]==".local/share/keyrings" else [p]\n'
              'stamps=[]\nfor path in paths:\n'
              ' try: s=path.stat()\n except FileNotFoundError: continue\n'
              ' stamps.append([s.st_dev,s.st_ino,s.st_mtime_ns,s.st_ctime_ns])\nprint(json.dumps(stamps))')
    result = subprocess.run([config['engine'], 'exec', container, 'python3', '-c', script, relative],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if result.returncode:
        raise ValueError('Cannot check the credential store revision. Refresh service status before applying.')
    value = json.loads(result.stdout)
    if (not isinstance(value, list) or any(not isinstance(row, list) or len(row) != 4
            or any(type(item) is not int for item in row) for row in value)):
        raise ValueError('The credential store returned an invalid revision.')
    return manager_jobs.digest(value) if value else ''


def _advisor(config, target):
    if primary_workspace.agent(config) != 'pi' or target not in config.get('advisors', {}).get('providers', []) or target not in advisor_credentials.LABELS:
        raise ValueError('Select an advisor enabled in the saved sandbox settings.')
    container = _runtime(config, sandbox_advisors.names(config)[0])
    if not container:
        return {'present': None, 'container': '', 'stamp': ''}
    if target == 'agy':
        probe = subprocess.run([config['engine'], 'exec', container, 'secret-tool', 'lookup',
                                'service', 'gemini', 'username', 'antigravity'],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if probe.returncode not in (0, 1) or probe.returncode and probe.stderr:
            raise ValueError('Cannot check this advisor’s private keyring. Refresh its status.')
        stamp = _file_stamp(config, container, '.local/share/keyrings')
        if probe.returncode == 0 and not stamp:
            raise ValueError('Cannot verify the saved advisor keyring revision. Refresh its status.')
        return {'present': probe.returncode == 0, 'container': container, 'stamp': stamp}
    relative = '.codex/auth.json' if target == 'codex' else '.claude/.credentials.json'
    stamp = _file_stamp(config, container, relative)
    return {'present': bool(stamp), 'container': container, 'stamp': stamp}


def _slack(service, name, config):
    if primary_workspace.agent(config) != 'pi':
        raise ValueError('Slack credential setup requires a Pi sandbox.')
    container = _runtime(config, sandbox.names(config)[0])
    values = service.communication_status(name) if container else None
    if values is not None and (not isinstance(values, dict) or any(type(values.get(key)) is not bool for key in SLACK)):
        raise ValueError('The Slack credential helper returned invalid status.')
    stamp = _file_stamp(config, container, '.pi/agent/communications/slack.json') if values is not None else ''
    return {'slots': {k: values[k] for k in SLACK} if values is not None else None, 'stamp': stamp, 'container': container}


def _ssh(config):
    if not sandbox_ssh.enabled(config):
        raise ValueError('Apply SSH destinations before configuring an SSH key.')
    container = _runtime(config, sandbox_ssh.names(config)[0])
    return {'state': sandbox_ssh.key_state(config, companion_running=bool(container)), 'container': container}


def status(application, name, body):
    if set(body) - {'instance', 'service', 'target'} or not {'instance', 'service'} <= set(body):
        raise ValueError('Select a service in this sandbox to check its status.')
    service, target = body['service'], body.get('target', '')
    with application.sandbox(name, identifier(body['instance'])) as (state, instance, config):
        manager_lifecycle.validate_config(config, name)
        manager_lifecycle.check_recovery(state)
        if service == 'slack' and target == '':
            result = {'slots': _slack(application.service, name, config)['slots']}
        elif service == 'repositories' and target == '':
            result = {'tokens': _repository_metadata(application.service, name)}
        elif service == 'ssh' and target in ('', 'show'):
            result = {'state': _ssh(config)['state']}
            if target == 'show':
                result['public_key'] = _public_key(application.service, name)
                result['state'] = 'loaded'
        elif service == 'advisor' and isinstance(target, str):
            result = {'present': _advisor(config, target)['present'], 'target': target,
                      'description': 'Credential presence in the advisor companion. Authentication is checked by the advisor when it signs in.'}
        else:
            raise ValueError('Choose a displayed service status action.')
        return {'name': name, 'instance': instance, 'service': service, **result}


def handoff(application, name, body):
    if set(body) != {'instance', 'action', 'target'}:
        raise ValueError('Choose a displayed interactive setup action.')
    with application.sandbox(name, identifier(body['instance'])) as (state, instance, config):
        manager_lifecycle.validate_config(config, name)
        manager_lifecycle.check_recovery(state)
        action, target = body['action'], body['target']
        if action == 'ssh-unlock' and target == 'ssh' and sandbox_ssh.enabled(config):
            args, refresh = ['ssh-unlock', name], {'service': 'ssh'}
        elif (action == 'advisor-login' and isinstance(target, str) and target in advisor_credentials.LABELS
              and target in config.get('advisors', {}).get('providers', []) and primary_workspace.agent(config) == 'pi'):
            args, refresh = ['advisor-login', name, target], {'service': 'advisor', 'target': target}
        else:
            raise ValueError('Choose an enabled advisor login or SSH key unlock.')
        argv = [*cli_recipes.command(), '--state-dir', str(application.store.root), *args]
        return {'name': name, 'instance': instance, 'argv': argv, 'command': shlex.join(argv),
                'status_request': {'instance': instance, **refresh}}


def save_draft(application, name, body):
    if set(body) != {'instance', 'id', 'revision', 'values'}:
        raise ValueError('Save the draft identity, revision and public service action only.')
    values = _intent(body['values'])
    application.draft_target(name, body['instance'])
    return application.store.save_draft(body['id'], name='@service-keys:' + name, instance=body['instance'],
        revision=body['revision'], sections=[{'section': 'service-key', 'values': values}])


def _plan(application, name, config, values):
    manager_lifecycle.validate_config(config, name)
    service, action, target = application.service, values['action'], values['target']
    if action.startswith('slack-'):
        observed = _slack(service, name, config)
        if observed['slots'] is None:
            raise ValueError('Start the Pi sandbox and check Slack credential status before reviewing.')
        if action == 'slack-remove' and not observed['slots'][target]:
            raise ValueError('This Slack token is already absent. Refresh its status.')
        destination = SLACK[target]
        summary = (f'Remove the saved {destination} from this sandbox.' if action == 'slack-remove' else
                   f'Replace the saved {destination} in this sandbox.' if observed['slots'][target] else
                   f'Save a new {destination} in this sandbox.')
    elif action.startswith('repository-'):
        project = repositories.public_connections(config).get(target)
        stored = _repository_metadata(service, name).get(target)
        if action == 'repository-set' and project is None or action == 'repository-forget' and stored is None:
            raise ValueError('Select a configured project to save a token or a current saved token to forget.')
        if stored and not stored['revision']:
            raise ValueError('Update the repository companion in Maintenance before changing this existing token. Then refresh its status.')
        observed = {'project': project, 'saved': stored}
        row = project or stored
        destination = f"{dict((value, label) for label, value in repositories.SERVICES)[row['forge']]} · {row['url']}"
        summary = ('Remove the saved project token from the private repository companion.' if action == 'repository-forget' else
                   'Replace the saved project token in the private repository companion.' if stored else
                   'Save a new project token in the private repository companion.')
    elif action == 'ssh-generate':
        observed = _ssh(config)
        if observed['state'] in ('locked', 'loaded'):
            raise ValueError('A key already exists. Show its public key or unlock it in a host terminal.')
        destination = 'SSH companion'
        summary = 'Generate a key inside the SSH companion. Register its public key with the Git host.'
    else:
        observed = _advisor(config, target)
        destination = advisor_credentials.LABELS[target] + ' advisor'
        summary = f'Copy the current host sign-in for {destination} into its private companion, replacing any sign-in there. Start the companion if needed.'
    return {**values, 'title': ACTIONS[action], 'destination': destination, 'summary': summary,
            'observed': observed, 'completion': 'Private service setup completed.'}


def preview(application, name, body, session):
    if set(body) != {'instance', 'draft', 'revision', 'credentials'} or type(body['revision']) is not int:
        raise ValueError('Review one saved service setup draft with its current revision and private input.')
    with application.sandbox(name, identifier(body['instance'])) as (state, instance, config):
        manager_lifecycle.check_recovery(state)
        draft = application.draft(identifier(body['draft']))
        if draft['name'] != '@service-keys:' + name or draft['instance'] != instance or draft['revision'] != body['revision']:
            raise ValueError('The service setup draft changed. Reopen its saved values and review again.')
        values = _intent(draft['sections'][0]['values'])
        private = _credentials(values, body['credentials'])
        plan = _plan(application, name, config, values)
        key = secrets.token_hex(16)
        revision = settings_plan.revision(state)
        digest = _bound_digest(application, name, instance, revision, plan)
        application.store.put('reviews', key, {'id': key, 'kind': KIND, 'name': name, 'instance': instance,
            'root': application.store.identity, 'revision': revision, 'session': manager_jobs.session_identity(session),
            'plan': plan, 'operation_digest': digest, 'created': time.time(),
            'commitment': manager_connections.commitment(manager_connections.verifier(application, key), digest, private)})
        return {'id': key, 'instance': instance, **values,
                **{k: plan[k] for k in ('title', 'destination', 'summary')}}


def _bound_digest(application, name, instance, revision, plan):
    return manager_jobs.digest({'kind': KIND, 'root': application.store.identity, 'name': name,
                                'instance': instance, 'revision': revision, 'plan': plan})


def _check(application, state, config, name, instance, saved, private, verifier):
    if (not saved or saved.get('kind') != KIND or saved['root'] != application.store.identity or saved['name'] != name
            or saved['instance'] != instance
            or saved['operation_digest'] != _bound_digest(application, name, instance, saved['revision'], saved['plan'])):
        raise ValueError('The service setup review no longer matches this sandbox or its admitted operation.')
    manager_lifecycle.check_recovery(state)
    settings_plan.check(state, saved['revision'])
    values = _intent({k: saved['plan'][k] for k in ('target', 'action')})
    _credentials(values, private)
    if not hmac.compare_digest(manager_connections.commitment(verifier, saved['operation_digest'], private), saved['commitment']):
        raise ValueError('Private input changed or Factory restarted. Reenter the token and review the current form.')
    plan = _plan(application, name, config, values)
    if plan != saved['plan']:
        raise ValueError('The service assignment changed after review. Refresh its status and review again.')
    return plan


def apply(application, name, body, session):
    fields = {'instance', 'invocation', 'review'}
    if not fields <= set(body) or set(body) - fields - {'credentials'}:
        raise ValueError('Apply the exact service review, invocation and sandbox instance.')
    for field in fields:
        identifier(body[field])
    key = body['review']
    fingerprint = manager_jobs.digest({'kind': KIND, 'name': name, **{k: body[k] for k in fields}})
    existing = manager_jobs.existing(application.store, key, body['invocation'], fingerprint)
    if existing:
        return existing
    if 'credentials' not in body:
        raise manager_jobs.ReviewRefused('No admission was found for this service submission. Reopen its saved draft and review again.')
    with ExitStack() as ownership:
        with manager_jobs.review_validation(application.store, key, body['invocation'], fingerprint):
            state, instance, config = ownership.enter_context(application.sandbox(name, body['instance']))
            fd = ownership.enter_context(manager_lifecycle.claim(application.store, key))
            saved = application.store.get('reviews', key)
            if not saved or saved['id'] != key or saved['session'] != manager_jobs.session_identity(session):
                raise ValueError('This service review belongs to another session. Review the current draft again.')
            verifier = manager_connections.verifier(application, key)
            private = body.get('credentials', {})
            _check(application, state, config, name, instance, saved, private, verifier)
            envelope = json.dumps({'credentials': private, 'verifier': verifier.hex()})
        job, created = manager_jobs.admit(application.store, key, body['invocation'], fingerprint, saved)
        if created:
            manager_lifecycle.launch(application.store, job, fd, private_input=envelope)
        return manager_jobs.public(application.store.get('jobs', key))


def _perform(application, name, state, config, plan, private):
    action, target = plan['action'], plan['target']
    if action.startswith('slack-'):
        application.service.save_communication_keys(name, {target: private.get('token', '')}, lambda line: None)
        result = _slack(application.service, name, config)
        slots = result['slots']
        if (slots is None or slots[target] != (action == 'slack-set')
                or result['stamp'] == plan['observed']['stamp']):
            raise ValueError('Slack token status did not confirm the requested change.')
    elif action.startswith('repository-'):
        if action == 'repository-set':
            application.service.repository_token(name, plan['observed']['project'], private['token'])
        else:
            application.service.repository_tokens(name, forget=target)
        saved = _repository_metadata(application.service, name).get(target)
        if action == 'repository-set' and (not saved or saved == plan['observed']['saved']) or action == 'repository-forget' and saved:
            raise ValueError('The repository companion did not confirm the requested token status.')
    elif action == 'ssh-generate':
        generated = _public_key(application.service, name, generate=True)
        if _public_key(application.service, name) != generated:
            raise ValueError('The SSH companion did not confirm the generated public key.')
    else:
        advisor_credentials.import_from_host(config, state, target)
        if _advisor(config, target)['present'] is not True:
            raise ValueError('The advisor companion did not confirm its saved credential.')


def execute(root, key, fd, envelope):
    from .manager_application import Application
    application = Application(root)
    store = application.store
    try:
        key = identifier(key)
        job = store.get('jobs', key)
        if not job or job.get('kind') != KIND or job['root'] != store.identity or job['id'] != key or job['review'] != key:
            raise ValueError('No matching service setup job was admitted.')
        with manager_lifecycle.claim(store, key, fd):
            current = store.get('jobs', key)
            if current['status'] != 'admitted':
                return
            started = False
            steps = [{'id': 'service-key', 'label': job['title'], 'status': 'pending'}]
            try:
                with application.sandbox(job['name'], job['instance']) as (state, instance, config):
                    saved = store.get('reviews', key)
                    if not saved or saved['id'] != key or any(saved.get(k) != job[k] for k in ('name', 'instance', 'revision', 'operation_digest')):
                        raise ValueError('Service setup job no longer matches its admitted review.')
                    if not isinstance(envelope, dict) or set(envelope) != {'credentials', 'verifier'}:
                        raise ValueError('The service worker received incomplete private input.')
                    if not isinstance(envelope['verifier'], str) or not re.fullmatch('[a-f0-9]{64}', envelope['verifier']):
                        raise ValueError('Invalid service review verifier.')
                    plan = _check(application, state, config, job['name'], instance, saved, envelope['credentials'], bytes.fromhex(envelope['verifier']))
                    steps[0]['action'] = plan['action']
                    steps[0]['status'] = 'running'
                    receipt = manager_jobs.publish(store, key, {'status': 'running', 'steps': steps}, expected=('admitted',))
                    if receipt['status'] != 'running':
                        return
                    started = True
                    _perform(application, job['name'], state, config, plan, envelope['credentials'])
                    steps[0]['status'] = 'completed'
                    manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps}, expected=('running',))
            except Exception:
                # Owner and subprocess diagnostics can contain account identifiers,
                # sign-in paths, or token bytes (including already stored secrets).
                status = 'uncertain' if started else 'failed'
                confirmed = steps[0]['status'] == 'completed'
                if not confirmed:
                    steps[0]['status'] = status
                message = 'Service validation failed before execution. Refresh the saved assignment and review the current draft.'
                if started:
                    guidance = {'slack-set': 'Start the Pi sandbox and check Slack token status.',
                                'slack-remove': 'Start the Pi sandbox and check Slack token status.',
                                'repository-set': 'Refresh the selected project’s saved token status.',
                                'repository-forget': 'Refresh the selected project’s saved token status.',
                                'ssh-generate': 'Check SSH key status and use Show public key if one is loaded.',
                                'advisor-copy': 'Check credential presence for the selected advisor. Its terminal sign-in is also available.'}
                    message = f"{job['title']} started, but the private service did not confirm the result. {guidance[steps[0]['action']]}"
                if confirmed:
                    message = 'The service change was confirmed, but its completion receipt could not be saved. Check the service status before reviewing another action.'
                manager_jobs.publish(store, key, {'status': status, 'steps': steps, 'error': message,
                    **({'recording_error': message} if confirmed else {})}, expected=('running',) if started else ('admitted',))
    finally:
        application.close()


def main():
    try:
        root, key, fd = sys.argv[1:]
        raw = sys.stdin.buffer.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError('Input too large')
        envelope = json.loads(raw)
        # Native helpers can spawn programs which inherit the actual output
        # descriptors. Only the finite status/error in the job is public.
        with open(os.devnull, 'wb') as closed_output:
            os.dup2(closed_output.fileno(), 1)
            os.dup2(closed_output.fileno(), 2)
        execute(root, key, int(fd), envelope)
    except Exception:
        print('The service setup worker could not confirm its result. Check Jobs before reviewing again.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

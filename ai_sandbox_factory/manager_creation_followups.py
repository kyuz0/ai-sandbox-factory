"""User-activated terminal setup for an exact sandbox instance."""
import secrets
import shlex
import subprocess
import sys
import time

from . import editor_settings, host_platform, manager_jobs, manager_lifecycle, operation_locks, primary_workspace
from .manager_store import identifier


def _choice(config, state, action):
    agent = primary_workspace.agent(config)
    if action.startswith('ssh-'):
        return config.get('ssh') or {}
    if action == 'models':
        return [agent, config.get('model_providers'), config.get('local_model_ports'), config.get('hosted_connections')]
    if action == 'primary-login':
        return [agent, primary_workspace.auth(config)]
    return [agent, editor_settings.load(state)]


def available(draft, config, state):
    actions = []
    if draft.get('_ssh_key') in ('import', 'generate'):
        actions.append('ssh-' + draft['_ssh_key'])
    if draft.get('_provider_credential_choices') or draft.get('_hosted_changes'):
        actions.append('models')
    if draft.get('open_editor'):
        if (not primary_workspace.uses_inference(primary_workspace.agent(config)) and primary_workspace.auth(config) == 'login'
                and editor_settings.load(state)['mode'] != 'pi'):
            actions.append('primary-login')
        actions.append('open')
    return {action: manager_jobs.digest(_choice(config, state, action)) for action in actions}


def _reviewed(application, body):
    if not isinstance(body, dict) or set(body) != {'job', 'action'}:
        raise ValueError('Choose a setup action from the completed creation job.')
    job = application.store.get('jobs', identifier(body['job']))
    action = body['action']
    if (not job or job['root'] != application.store.identity or job.get('kind') != 'creation'
            or job['status'] != 'succeeded' or not isinstance(action, str)
            or action not in job.get('setup_choices', {})):
        raise ValueError('This completed creation job does not offer that setup action.')
    if action in job.get('interactive_setup', {}):
        raise ValueError('This interactive setup already started. Check its current status before choosing another action in Settings.')
    return job, action


def _check(config, state, action, job):
    manager_lifecycle.check_recovery(state)
    if manager_jobs.digest(_choice(config, state, action)) != job['setup_choices'][action]:
        raise ValueError('The sandbox setup changed after creation. Open its current settings to continue.')


def target(application, body):
    job, action = _reviewed(application, body)
    with application.sandbox(job['name'], job['instance']) as (state, instance, config):
        _check(config, state, action, job)
        result = dict(name=job['name'], instance=instance, action=action)
        if action == 'open':
            result['client'] = editor_settings.load(state)['mode']
        if action in ('ssh-import', 'primary-login') or result.get('client') == 'pi':
            result['command'] = shlex.join(host_platform.python_command(
                __name__, str(application.store.root), job['id'], action))
        return result


def sign_in_command(application, name, instance, config, state):
    """Create a one-use Settings handoff without needing a retained creation job."""
    key = secrets.token_hex(16)
    application.store.put('reviews', key, {
        'kind': 'settings-login', 'root': application.store.identity, 'created': time.time(),
        'name': name, 'instance': instance, 'id': key,
        'setup_choices': {'primary-login': manager_jobs.digest(_choice(config, state, 'primary-login'))}})
    return host_platform.python_command(__name__, str(application.store.root), key, 'settings-login')


def terminal(application, key, action):
    source = 'jobs'
    if action == 'settings-login':
        source, action = 'reviews', 'primary-login'

    def current():
        if source == 'jobs':
            return _reviewed(application, {'job': key, 'action': action})[0]
        review = application.store.get('reviews', identifier(key))
        if (not review or review.get('kind') != 'settings-login' or review.get('root') != application.store.identity
                or review.get('interactive_setup') or time.time() - review.get('created', 0) > 900):
            raise ValueError('This sign-in command is no longer available. Reopen Sign-in in Settings.')
        return review

    if action not in ('ssh-import', 'primary-login', 'open'):
        raise ValueError('Choose an interactive follow-up from the completed creation job.')
    if not sys.stdin.isatty():
        raise ValueError('Run this setup in an interactive host terminal.')
    job = current()
    with application.sandbox(job['name'], job['instance']) as (state, _, config):
        job = current()
        _check(config, state, action, job)
        name = job['name']
        if action == 'ssh-import':
            from . import manager_service_keys, sandbox_ssh
            if manager_service_keys._ssh(config)['state'] != 'missing':
                raise ValueError('SSH key setup has changed. Review this sandbox’s current SSH key in Settings before importing a replacement.')
            selected = sandbox_ssh.key_source(config, input('SSH private key file on this computer: ').strip())
            args = ['ssh-import-key', name, '--key-file', str(selected), '--duration', job['ssh_setup_duration']]
        elif action == 'primary-login':
            args = ['primary-login', name]
        elif editor_settings.load(state)['mode'] == 'pi':
            args = ['open', name, '--editor', 'cli']
        else:
            raise ValueError('This sandbox uses the browser editor. Choose Open in Factory.')
        if action != 'open':
            with application.store.locked():
                job = current()
                job.setdefault('interactive_setup', {})[action] = 'started'
                application.store.put(source, key, job)
        result = subprocess.run(application.service.command(*args), **operation_locks.factory_child(name))
        if result.returncode:
            raise ValueError(f'Interactive setup exited with status {result.returncode}. Check the sandbox before choosing another action.')
        if action != 'open':
            with application.store.locked():
                job = application.store.get(source, key)
                if job is None:
                    return
                job['interactive_setup'][action] = 'completed'
                application.store.put(source, key, job)


if __name__ == '__main__':
    from .manager_application import Application
    app = Application(sys.argv[1])
    try:
        terminal(app, sys.argv[2], sys.argv[3])
    except (ValueError, OSError, EOFError) as error:
        sys.exit(str(error))
    finally:
        app.close()

"""User-requested Debian packages and the saved sandbox's read-only CLI recipe."""
from . import manager_jobs, operation_locks, sandbox, system_packages, updating
from .manager_store import identifier

ACTION = 'install-system-packages'
TITLE = 'Install system packages'


def metadata(application, name, body):
    if set(body) != {'instance'}:
        raise ValueError('Choose the saved sandbox whose package drafts you want to open.')
    application.draft_target(name, body['instance'])
    return {'name': name, 'instance': body['instance'], 'drafts': [
        row for row in application.store.list('drafts')
        if row['name'] == '@packages:' + name and row['instance'] == body['instance']]}


def save_draft(application, name, body):
    if set(body) != {'id', 'instance', 'revision', 'text'} or not isinstance(body['text'], str):
        raise ValueError('Save the package text with its draft ID, revision and sandbox instance.')
    application.draft_target(name, body['instance'])
    return application.store.save_draft(body['id'], name='@packages:' + name, instance=body['instance'],
        revision=body['revision'], sections=[{'section': 'packages', 'values': {'text': body['text']}}])


def reviewed(config, runtime, packages):
    preview = system_packages.preview(packages)
    name = sandbox.names(config)[0]
    matches = [row[0] for row in runtime if row[1] == name and row[2].lower() == 'running']
    if len(matches) != 1:
        raise ValueError('Start the sandbox, then choose Install system packages again.')
    return {'packages': preview['packages'], 'container': matches[0]}, [
        'Install ' + ', '.join(preview['packages']) + ' in ' + config['name'] + '.', *preview['notes']]


def _gate(store, key):
    return store.path / 'jobs' / (identifier(key) + '.apt-gate')


def cancel(application, key):
    from . import manager_lifecycle
    store = application.store
    with store.locked():
        job = store.get('jobs', identifier(key))
        saved = store.get('reviews', key)
        if (not job or not saved or job.get('kind') != 'lifecycle' or job.get('root') != store.identity
                or saved.get('kind') != 'lifecycle' or saved.get('root') != store.identity
                or job.get('review') != key or saved.get('id') != key or saved.get('instance') != job['instance']
                or saved.get('name') != job['name'] or saved.get('operation_digest') != job['operation_digest']
                or saved['plan'].get('action') != ACTION or manager_lifecycle.digest(saved['plan']) != job['operation_digest']):
            raise ValueError('Choose the exact package installation job in this Factory root.')
        if job['status'] not in manager_jobs.TERMINAL and not job.get('cancel_status'):
            accepted = updating.begin_apply(_gate(store, key))
            manager_jobs.publish(store, key, {'status': job['status'], 'cancel_status': 'accepted' if accepted else 'too_late'})
            job = store.get('jobs', key)
        return manager_lifecycle.public(store, job)


def install(store, job, plan, config):
    binding = plan['installation']
    # The native leaf rechecks its inspected workspace and executes APT by that immutable ID.
    return system_packages.install(config, binding['packages'], _gate(store, job['id']),
        state=store.root / job['name'], expected_container=binding['container'], **operation_locks.engine_child(job['name']))


def cli_recipe(application, name, body):
    if set(body) != {'instance'}:
        raise ValueError('Choose the saved sandbox instance whose CLI commands you want to read.')
    with application.sandbox(name, identifier(body['instance'])) as (_, generation, _config):
        service = application.service
        recipe = service.cli_recipe(name, existing_names=[path.name for path in service.state.iterdir() if path.is_dir()])
        return {'name': name, 'instance': generation, 'title': recipe.title, 'notes': list(recipe.notes),
                'commands': recipe.render()}

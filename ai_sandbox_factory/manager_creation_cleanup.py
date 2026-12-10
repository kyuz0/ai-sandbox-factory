"""Reviewed cleanup through the existing native creation and deletion owners."""
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, fields
import os
from pathlib import Path
import secrets
import shlex
import stat
import sys
import time

from . import creation, manager_jobs, manager_lifecycle, operation_locks
from .manager_store import Store, identifier
from .sandbox_options import SANDBOX_NAME

KIND = 'creation-cleanup'


class ResourcesReady(ValueError):
    """This valid reservation needs the existing configured deletion path."""


def conflict_data(value):
    """Serialize the native producer, retaining its exact identity fields."""
    if not isinstance(value, creation.ResourceConflicts):
        raise ValueError('The native creation conflict list is unavailable.')
    return asdict(value)


def native_conflicts(value):
    if not isinstance(value, dict) or set(value) != {field.name for field in fields(creation.ResourceConflicts)}:
        raise ValueError('The reviewed native resource list changed. Review current conflicts.')
    if value['engine'] not in ('podman', 'docker') or not (value['connection'] is None or isinstance(value['connection'], str)):
        raise ValueError('The reviewed container engine changed.')
    pairs = {}
    for kind in ('containers', 'volumes', 'networks'):
        rows = value[kind]
        if (not isinstance(rows, (list, tuple)) or any(not isinstance(row, (list, tuple)) or len(row) != 2
                or any(not isinstance(part, str) or not part for part in row) for row in rows)):
            raise ValueError('The reviewed resource identities changed.')
        pairs[kind] = tuple(tuple(row) for row in rows)
    return creation.ResourceConflicts(value['engine'], value['connection'], **pairs)


def _owned_state(store, name):
    if not isinstance(name, str) or not SANDBOX_NAME.fullmatch(name):
        raise ValueError('Choose a listed incomplete sandbox by name.')
    state = store.root / name
    if state.is_symlink() or not state.is_dir():
        raise ValueError('The incomplete sandbox state changed. Refresh the sandbox list.')
    token = creation.saved_reservation(state)
    if token is None:
        raise ValueError('This directory has no valid Factory creation reservation. Its contents were kept; inspect it in the terminal.')
    ready = state / creation.READY
    if os.path.lexists(ready):
        if ready.is_symlink() or not ready.is_file() or ready.read_text() != token:
            raise ValueError('Creation resource ownership changed. Its current state and resources were kept.')
        raise ResourcesReady('This creation reached its container-resource checkpoint. Review normal sandbox deletion instead.')
    info = state.lstat()
    return state, {'device': info.st_dev, 'inode': info.st_ino, 'reservation': token}


def incomplete_instance(store, name):
    """Identify a native pre-resource reservation without adding files to it."""
    _, owner = _owned_state(store, name)
    return manager_jobs.digest({'root': store.identity, 'name': name, 'owner': owner})[:32]


def _snapshot(store, name):
    state, owner = _owned_state(store, name)
    entries = []
    visible = []

    def walk(directory, prefix=''):
        with os.scandir(directory) as listing:
            children = sorted(listing, key=lambda item: item.name)
        for entry in children:
            info = entry.stat(follow_symlinks=False)
            relative = prefix + entry.name
            entries.append((relative, info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
            kind = 'Folder' if stat.S_ISDIR(info.st_mode) else 'Link' if stat.S_ISLNK(info.st_mode) else 'File'
            if not prefix:
                visible.append({'name': entry.name, 'kind': kind})
            if stat.S_ISDIR(info.st_mode):
                walk(Path(entry.path), relative + '/')

    walk(state)
    # Do not expose the reservation token or contents of private files.
    return {'owner': owner, 'tree': manager_jobs.digest(entries)}, visible


def _resource_groups(resources):
    groups = []
    command = ['podman', *(['--connection', resources.connection] if resources.connection else [])]
    warnings = {
        'containers': ['Running work in these containers will stop.', 'Files stored only inside these containers will be deleted.'],
        'volumes': ['Deleting these private volumes permanently erases their contents, including saved chats, sign-ins and service data.'],
        'networks': ['Only the listed private networks will be deleted.'],
    }
    for kind in ('containers', 'volumes', 'networks'):
        names = [name for name, _ in getattr(resources, kind)]
        if names:
            notes = list(warnings[kind])
            if kind == 'volumes' and resources.engine == 'docker':
                notes.append('Cancel and back up these volumes using the Docker volume backup procedure before deletion.')
            groups.append({'kind':kind, 'label':kind.capitalize(), 'names':names, 'warnings':notes,
                'backup':[shlex.join([*command, 'volume', 'export', name, '--output', name + '.tar']) for name in names]
                         if kind == 'volumes' and resources.engine == 'podman' else []})
    return groups


def _public_review(saved):
    plan = saved['plan']
    common = {'id':saved['id'], 'instance':saved['instance'], 'name':saved['name'], 'title':plan['title'],
              'action':plan['action'], 'confirmation':saved['name'],
              'kept':['Host workspace files are kept.', 'Saved web drafts and job results are kept.']}
    if plan['action'] == 'incomplete':
        return {**common, 'files':plan['files'],
                'summary':['Delete the selected Factory creation state and its listed partial files.',
                           'No container-resource checkpoint is recorded for this attempt.',
                           'Existing containers, volumes and networks are not removed by this action.']}
    if plan['action'] == 'conflicts':
        return {**common, 'available':False, 'groups':_resource_groups(native_conflicts(plan['resources'])),
                'source_draft':{'id':plan['draft_id'],'revision':plan['draft_revision']},
                'summary':['Delete only the exact resources listed below so this name can be used.',
                           'Creation does not start after cleanup; your draft stays open.'],
                'kept':[*common['kept'], 'Entered private setup values stay in the creation form.',
                        'Unrelated containers, volumes and networks are kept.']}
    raise ValueError('This record is not a supported creation cleanup review.')


def metadata(application, key):
    key = identifier(key)
    saved = application.store.get('reviews', key)
    if (not saved or saved.get('id') != key or saved.get('kind') != KIND or saved.get('root') != application.store.identity
            or manager_jobs.digest(saved['plan']) != saved.get('operation_digest')):
        raise ValueError('The saved cleanup review is unavailable. Its browser receipt is kept; check Jobs before another action.')
    return _public_review(saved)


def preview_incomplete(application, name, body, session):
    if set(body) != {'instance'}:
        raise ValueError('Review the selected incomplete creation instance.')
    expected = identifier(body['instance'])
    store = application.store
    with operation_locks.sandbox(name, 'review incomplete creation cleanup for'):
        generation = incomplete_instance(store, name)
        if expected != generation:
            raise ValueError('The incomplete creation changed. Refresh before reviewing deletion.')
        snapshot, visible = _snapshot(store, name)
        key = secrets.token_hex(16)
        plan = {'action': 'incomplete', 'state': snapshot, 'files':visible,
                'title': 'Delete incomplete creation',
                'completion': f'Incomplete creation state for {name} was removed. Host project files and saved web drafts are kept.'}
        saved = {'id': key, 'kind': KIND, 'root': store.identity, 'name': name, 'instance': generation,
                 'session': manager_jobs.session_identity(session), 'revision': manager_jobs.digest(snapshot),
                 'operation_digest': manager_jobs.digest(plan), 'plan': plan, 'created': time.time()}
        store.put('reviews', key, saved)
        return _public_review(saved)


def preview_conflicts(application, body, session):
    if set(body) != {'draft', 'revision'}:
        raise ValueError('Review conflicts for the exact saved public creation draft.')
    from . import manager_creation
    store = application.store
    with manager_creation.cleanup_draft(application, body['draft'], body['revision']) as (draft, inputs):
        name = draft['name']
        with operation_locks.sandbox(name, 'review conflicting creation resources for'):
            resources = application.service.check_creation(draft)
            groups = _resource_groups(resources)
            if not groups:
                return {'available': True, 'name': name, 'groups': []}
            key = secrets.token_hex(16)
            plan = {'action': 'conflicts', 'draft_id': body['draft'], 'draft_revision': body['revision'],
                    'inputs': inputs, 'resources': conflict_data(resources), 'title': 'Delete conflicting creation resources',
                    'completion': f'Reviewed conflicting resources for {name} were removed. Review the saved creation draft when ready.'}
            saved = {'id': key, 'kind': KIND, 'root': store.identity, 'name': name, 'instance': secrets.token_hex(16),
                     'session': manager_jobs.session_identity(session), 'revision': inputs,
                     'operation_digest': manager_jobs.digest(plan), 'plan': plan, 'created': time.time()}
            store.put('reviews', key, saved)
            return _public_review(saved)


def _review(store, name, body, session, action):
    saved = store.get('reviews', body['review'])
    if (not saved or saved.get('kind') != KIND or saved.get('root') != store.identity
            or saved.get('id') != body['review']
            or saved.get('name') != name or saved.get('instance') != body['instance']
            or saved.get('session') != manager_jobs.session_identity(session)
            or saved.get('plan', {}).get('action') != action):
        raise ValueError('This cleanup review belongs to another selected state or browser session.')
    if manager_jobs.digest(saved['plan']) != saved['operation_digest']:
        raise ValueError('The cleanup review changed. Review current state.')
    return saved


def _check_incomplete(store, name, saved):
    if incomplete_instance(store, name) != saved['instance']:
        raise ValueError('The incomplete creation identity changed. Its current contents were kept.')
    snapshot, _ = _snapshot(store, name)
    if snapshot != saved['plan']['state'] or manager_jobs.digest(snapshot) != saved['revision']:
        raise ValueError('The incomplete creation files changed after review. Their current contents were kept; review them again.')


@contextmanager
def _conflict_draft(application, saved):
    from . import manager_creation
    plan = saved['plan']
    with manager_creation.cleanup_draft(application, plan['draft_id'], plan['draft_revision']) as (draft, revision):
        if draft['name'] != saved['name'] or revision != plan['inputs'] or saved['revision'] != revision:
            raise ValueError('The public creation choices or their package inputs changed. Review current conflicts; nothing was deleted.')
        approved = native_conflicts(plan['resources'])
        if application.service.check_creation(draft) != approved:
            raise ValueError('The conflicting resource identities changed. Review their current list; nothing was deleted.')
        yield draft, approved


def _apply(application, name, body, session, action):
    for key in ('review', 'instance', 'invocation'):
        identifier(body[key])
    store = application.store
    fingerprint = manager_jobs.digest({'kind': KIND, 'action': action, 'name': name, **body})
    if prior := manager_jobs.existing(store, body['review'], body['invocation'], fingerprint):
        return manager_lifecycle.public(store, store.get('jobs', prior['id']))
    with ExitStack() as ownership:
        with manager_jobs.review_validation(store, body['review'], body['invocation'], fingerprint):
            ownership.enter_context(operation_locks.sandbox(name, 'admit reviewed creation cleanup for'))
            saved = _review(store, name, body, session, action)
            if action == 'incomplete':
                _check_incomplete(store, name, saved)
            else:
                required = {kind for kind in ('containers', 'volumes', 'networks') if saved['plan']['resources'][kind]}
                if set(body['acknowledgements']) != required:
                    raise ValueError('Explicitly acknowledge every listed resource kind before deletion.')
                with _conflict_draft(application, saved):
                    pass
            fd = ownership.enter_context(manager_lifecycle.claim(store, body['review']))
        job, created = manager_jobs.admit(store, body['review'], body['invocation'], fingerprint, saved)
        if created:
            manager_lifecycle.launch(store, job, fd)
        return manager_lifecycle.public(store, store.get('jobs', job['id']))


def apply_incomplete(application, name, body, session):
    if set(body) != {'review', 'instance', 'invocation', 'confirmation'} or body.get('confirmation') != name:
        raise ValueError('Type the exact incomplete sandbox name to confirm deletion of its listed partial state.')
    return _apply(application, name, body, session, 'incomplete')


def apply_conflicts(application, body, session):
    if (set(body) != {'review', 'instance', 'invocation', 'confirmation', 'acknowledgements'}
            or not isinstance(body.get('confirmation'), str) or not SANDBOX_NAME.fullmatch(body['confirmation'])
            or not isinstance(body['acknowledgements'], list)
            or any(not isinstance(kind, str) for kind in body['acknowledgements'])
            or len(set(body['acknowledgements'])) != len(body['acknowledgements'])):
        raise ValueError('Type the exact target name and acknowledge the listed private resources.')
    normalized = {**body, 'acknowledgements': sorted(body['acknowledgements'])}
    return _apply(application, body['confirmation'], normalized, session, 'conflicts')


def execute(root, key, fd):
    store = Store(root)
    key = identifier(key)
    with manager_lifecycle.claim(store, key, fd):
        job = store.get('jobs', key)
        if (not job or job.get('kind') != KIND or job.get('root') != store.identity
                or job.get('id') != key or job.get('review') != key):
            raise ValueError('No matching cleanup admission exists in this Factory root.')
        if job['status'] in manager_jobs.TERMINAL:
            return manager_jobs.public(job)
        if job['status'] != 'admitted':
            raise ValueError('This cleanup already started. Check its saved result; it will not be repeated.')
        steps = []
        effects = False
        try:
            with operation_locks.sandbox(job['name'], 'clean up the reviewed incomplete creation for'):
                saved = store.get('reviews', job['review'])
                if (not saved or saved.get('kind') != KIND or saved.get('root') != store.identity
                        or saved.get('id') != job['review']
                        or any(saved.get(field) != job.get(field) for field in ('name', 'instance', 'revision', 'operation_digest'))
                        or manager_jobs.digest(saved['plan']) != job['operation_digest']
                        or saved['plan'].get('action') not in ('incomplete', 'conflicts')):
                    raise ValueError('The cleanup admission changed. No deletion was started.')
                with ExitStack() as receiver:
                    conflict = saved['plan']['action'] == 'conflicts'
                    if conflict:
                        from . import manager_application
                        application = manager_application.Application(store.root)
                        receiver.callback(application.close)
                        draft, approved = receiver.enter_context(_conflict_draft(application, saved))
                        service = application.service
                    else:
                        _check_incomplete(store, job['name'], saved)
                    steps = [{'id': 'cleanup', 'label': 'Delete exact reviewed conflicting resources' if conflict else
                              'Delete reviewed incomplete creation state', 'status': 'running'}]
                    published = manager_jobs.publish(store, key, {'status': 'running', 'steps': steps}, expected=('admitted',))
                    if published['status'] != 'running':
                        return published
                    if not conflict:
                        _check_incomplete(store, job['name'], saved)
                    effects = True
                    if conflict:
                        service.check_creation(draft, approved).require_available()
                    else:
                        owner = saved['plan']['state']['owner']
                        creation.remove_partial_state(store.root / job['name'], owner['reservation'],
                            identity=(owner['device'], owner['inode']))
                        if os.path.lexists(store.root / job['name']):
                            raise ValueError('Deletion did not confirm removal of the selected partial state. Inspect its current contents before reviewing another action.')
                steps[0]['status'] = 'completed'
                return manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps})
        except Exception as error:
            status = 'uncertain' if effects else 'failed'
            if steps:
                steps[0]['status'] = status
            return manager_jobs.publish(store, key, {'status': status, 'steps': steps,
                'error': manager_lifecycle.diagnostic(str(error)) + (' Check the retained result before reviewing remaining state; this operation will not be repeated automatically.' if effects else '')})


def main():
    if len(sys.argv) != 4 or sys.stdin.read(4) != 'run\n' or sys.stdin.read(1):
        raise ValueError('Cleanup workers accept only their reviewed root, job, descriptor and run marker.')
    execute(sys.argv[1], sys.argv[2], int(sys.argv[3]))


if __name__ == '__main__':
    main()

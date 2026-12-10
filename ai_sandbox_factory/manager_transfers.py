"""Reviewed settings exports and chat transfers for one saved sandbox."""
from contextlib import ExitStack, contextmanager
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import tempfile
import time
from zipfile import BadZipFile, ZipFile

from . import (chat_history, folders, frozen_inputs, host_platform, manager_folders, manager_jobs,
               manager_lifecycle, operation_locks, operations, primary_workspace, sandbox, session_archive, settings_archive, settings_plan,
               settings_projection)
from .manager_store import identifier, private_directory

TITLES = {'export-settings': 'Export settings', 'export-chats': 'Export chats', 'import-chats': 'Import chats'}


def metadata(application, name, body):
    if set(body) != {'instance'}:
        raise ValueError('Select the saved sandbox instance to transfer from or into.')
    with application.sandbox(name, identifier(body['instance'])) as (_, generation, config):
        return {'name': name, 'instance': generation, 'agent': primary_workspace.agent(config),
                'cwd': folders.container_cwd(config), 'directory': str(Path.home()),
                'settings_filename': name + '-settings.zip', 'chats_filename': chat_history.suggested_file(name).name,
                'drafts': [row for row in application.store.list('drafts')
                           if row['name'] == '@transfers:' + name and row['instance'] == generation]}


def _values(values):
    if not isinstance(values, dict) or not isinstance(action := values.get('action'), str) or action not in TITLES:
        raise ValueError('Choose Export settings, Export chats or Import chats.')
    fields = {'source'} if action == 'import-chats' else {'directory', 'filename'}
    if values.keys() != {'action', *fields} or any(
            not isinstance(values[key], str) or len(values[key]) > 4096
            or any(ord(c) < 32 or ord(c) == 127 for c in values[key]) for key in fields):
        raise ValueError('Enter only the host path fields for the selected transfer.')
    return values


def save_draft(application, name, body):
    if set(body) != {'id', 'revision', 'instance', 'values'}:
        raise ValueError('Save the transfer draft with its revision and sandbox instance.')
    application.draft_target(name, body['instance'])
    return application.store.save_draft(body['id'], name='@transfers:' + name, instance=body['instance'],
        revision=body['revision'], sections=[{'section': 'transfer', 'values': _values(body['values'])}])


def _draft(store, name, instance, key, revision):
    draft = store.get('drafts', identifier(key))
    if (not draft or draft['name'] != '@transfers:' + name or draft['instance'] != instance
            or type(revision) is not int or revision != draft['revision']):
        raise ValueError('The saved transfer draft changed. Review its current revision.')
    return _values(draft['sections'][0]['values'])


def _external(store, value):
    path = host_platform.local_path(value)
    if not value or not path.is_absolute():
        raise ValueError('Choose an existing absolute path on the computer running Factory.')
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError('The selected host path cannot be opened. Check its location and permissions.') from None
    if path.is_relative_to(store.root):
        raise ValueError('Choose a host path outside Factory private state.')
    return path


@contextmanager
def _directory(path):
    fd = manager_folders._open_directory(path)
    try:
        yield fd
    finally:
        os.close(fd)


def _identity(info):
    return [info.st_dev, info.st_ino]


def _destination(store, values):
    leaf = values['filename']
    if (not leaf or Path(leaf).name != leaf or '\\' in leaf or Path(leaf).suffix.lower() != '.zip'):
        raise ValueError('Choose a single backup filename ending in .zip.')
    parent = _external(store, values['directory'])
    with _directory(parent) as fd:
        try:
            os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return {'path': str(parent / leaf), 'parent': _identity(os.fstat(fd))}
    raise ValueError('A file already exists there. Choose another name.')


def _inspect_chat(source, suffix, config):
    native = primary_workspace.agent(config) != 'pi'
    if suffix.lower() == '.jsonl' and not native:
        session_archive.header(source)
        return 1
    if suffix.lower() != '.zip':
        raise ValueError('Choose a Factory chat backup (.zip).' if native else 'Choose a Factory chat backup (.zip) or Pi chat (.jsonl).')
    try:
        with ZipFile(source) as archive:
            if native or archive.comment == chat_history.NATIVE_FORMAT:
                chat_history.native_backup_member(archive, config)
                return None
            return len(session_archive.archive_members(archive))
    except BadZipFile:
        raise ValueError('The chat backup is incomplete or damaged. Choose a complete backup.') from None


def _copy_digest(source, target=None):
    checksum = hashlib.sha256()
    for chunk in iter(lambda: source.read(1024 * 1024), b''):
        checksum.update(chunk)
        if target is not None:
            target.write(chunk)
    return checksum.hexdigest()


def _input(store, values, config, target=None):
    selected = host_platform.local_path(values['source'])
    path = _external(store, values['source'])
    with _directory(path.parent) as directory:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, 'rb') as source:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError('Choose a regular chat backup file.')
            count = _inspect_chat(source, selected.suffix, config)
            source.seek(0)
            digest = _copy_digest(source, target)
            after = os.fstat(fd)
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('The selected chat backup changed while it was being read. Review it again.')
            return {'path': str(selected), 'resolved': str(path), 'file': _identity(before), 'sha256': digest, 'count': count}


def _binding(store, name, state, config, action, selection):
    manager_lifecycle.validate_config(config, name)
    manager_lifecycle.check_recovery(state)
    if action == 'export-settings':
        settings, requirements = settings_projection.portable(config, state)
        inputs = frozen_inputs.capture(config, state)
        settings_projection.validate_portable(settings, requirements, inputs)
        packages = {prefix: sandbox.build_context_digest(row['path'], portable=True, all_permissions=True)
                    for row, prefix in settings_archive._packages(inputs)}
        return {'copy': operations.copy_revision({'name': name, 'config': config}, store.root),
                'settings': manager_jobs.digest([settings, requirements, inputs, packages])}
    # The native owner verifies the home mount, image, volume owner and stopped
    # condition where required. Only its digest is retained in the review.
    parameters = ['import'] if action == 'import-chats' else ['export']
    if action == 'import-chats' and primary_workspace.agent(config) == 'pi':
        parameters.extend([Path(selection['path']).suffix.lower().lstrip('.'), folders.container_cwd(config)])
    command = chat_history.archive_command(config, *parameters)
    container = sandbox.inspect(config, sandbox.names(config)[0])
    return {'chat_storage': manager_jobs.digest(command), 'workspace': container['Id'] if container else None}


def preview(application, name, body, session):
    if set(body) != {'instance', 'draft', 'revision'}:
        raise ValueError('Review the saved transfer draft and its exact revision.')
    store = application.store
    with application.sandbox(name, identifier(body['instance'])) as (state, generation, config):
        values = _draft(store, name, generation, body['draft'], body['revision'])
        action = values['action']
        agent = primary_workspace.agent(config)
        if action == 'import-chats':
            selection = _input(store, values, config)
            notes = (['Add missing Pi chats and keep existing chats.'] if agent == 'pi'
                     else ['Restore native chat history into an empty history for this agent and starting folder.'])
            notes.append('Factory will keep a private copy of this backup until the import succeeds.')
        else:
            selection = _destination(store, values)
            notes = (['Export the applied settings and frozen setup inputs. Private credentials and conversations are excluded.']
                     if action == 'export-settings' else ['Write the saved chat history into a new host backup file.'])
        binding = _binding(store, name, state, config, action, selection)
        if action != 'export-settings' and agent != 'pi':
            notes.append('The sandbox must stay stopped for this transfer.')
        key = secrets.token_hex(16)
        completion = {'export-settings': 'Settings exported.', 'export-chats': 'Chats exported.',
                      'import-chats': 'Chat import completed.'}[action]
        plan = {'title': TITLES[action], 'action': action, 'completion': completion,
                'draft': body['draft'], 'draft_revision': body['revision'], 'values': values,
                'selection': selection, 'binding': binding}
        store.put('reviews', key, {'id': key, 'kind': 'transfer', 'root': store.identity, 'name': name,
            'instance': generation, 'revision': settings_plan.revision(state), 'operation_digest': manager_jobs.digest(plan),
            'session': manager_jobs.session_identity(session), 'plan': plan, 'created': time.time()})
        return {'id': key, 'name': name, 'instance': generation, 'action': action, 'path': selection['path'],
                'agent': agent, 'cwd': folders.container_cwd(config), 'count': selection.get('count'), 'notes': notes}


def _review(store, key, name, instance):
    saved = store.get('reviews', key)
    if (not saved or saved.get('kind') != 'transfer' or saved['id'] != key or saved['root'] != store.identity
            or saved['name'] != name or saved['instance'] != instance
            or manager_jobs.digest(saved['plan']) != saved['operation_digest']):
        raise ValueError('The transfer review no longer matches this sandbox and Factory state root. Review again.')
    return saved


def _current(store, saved, state, config):
    settings_plan.check(state, saved['revision'])
    plan = saved['plan']
    if _binding(store, saved['name'], state, config, plan['action'], plan['selection']) != plan['binding']:
        raise ValueError('The reviewed sandbox inputs changed. Review this transfer again.')
    if plan['action'] != 'import-chats' and _destination(store, plan['values']) != plan['selection']:
        raise ValueError('The output directory changed after review. Choose the intended folder and review again.')


def _stage_path(store, key, plan):
    suffix = Path(plan['selection']['path']).suffix
    if plan['action'] != 'import-chats' or suffix.lower() not in ('.zip', '.jsonl'):
        raise ValueError('The reviewed import format is invalid.')
    return private_directory(store.path / 'transfers') / (identifier(key) + suffix)


def _unlink_owned(path, info):
    try:
        if os.path.samestat(path.lstat(), info):
            path.unlink()
    except FileNotFoundError:
        pass


def discard_draft(store, key, revision):
    """Discard a transfer draft and verified copies orphaned before admission."""
    with store.locked():
        row = store.get('drafts', key)
        if row is None:
            return
        if not row['name'].startswith('@transfers:') or type(revision) is not int or row['revision'] != revision:
            raise ValueError('Select the current saved transfer draft before discarding it.')
        store.discard_draft(key, revision)
        reviews = [saved for saved in store.list('reviews') if saved.get('kind') == 'transfer'
                   and saved['name'] == row['name'].removeprefix('@transfers:')
                   and saved['instance'] == row['instance'] and saved['plan']['draft'] == key
                   and saved['plan']['action'] == 'import-chats']
    for saved in reviews:
        review = saved['id']
        try:
            with manager_lifecycle.claim(store, review):
                if store.get('jobs', review) is not None:
                    continue
                path = _stage_path(store, review, saved['plan'])
                try:
                    with _verified_stage(path, saved['plan']['selection']['sha256']) as source:
                        _unlink_owned(path, os.fstat(source.fileno()))
                except (FileNotFoundError, ValueError):
                    # Keep an unknown replacement. Only an exact copy belongs to this draft.
                    pass
        except operation_locks.LockBusy:
            # In-flight admission checks the saved draft under the store lock.
            continue


def _stage(store, key, plan, config, path):
    selected = plan['selection']
    with _directory(path.parent) as directory, _directory(store.path) as parent:
        os.fsync(parent)
        try:
            fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        except FileExistsError:
            # A controller can exit after staging and before admission.
            if _input(store, plan['values'], config) != selected:
                raise ValueError('The selected chat backup changed after review. Review it again.')
            with _verified_stage(path, selected['sha256']):
                return None
        with os.fdopen(fd, 'wb') as copied:
            created = os.fstat(fd)
            try:
                if _input(store, plan['values'], config, copied) != selected:
                    raise ValueError('The selected chat backup changed after review. Review it again.')
                copied.flush()
                os.fchmod(fd, 0o400)
                os.fsync(fd)
                os.fsync(directory)
                return created
            except BaseException:
                _unlink_owned(path, created)
                raise


def apply(application, name, body, session):
    if set(body) != {'review', 'instance', 'invocation'}:
        raise ValueError('Apply the exact transfer review and invocation for this sandbox instance.')
    store = application.store
    key, generation, invocation = (identifier(body[field]) for field in ('review', 'instance', 'invocation'))
    fingerprint = manager_jobs.digest({'kind': 'transfer', 'name': name, **body})
    prior = manager_jobs.existing(store, key, invocation, fingerprint)
    if prior:
        return prior
    stage = created_stage = None
    with ExitStack() as ownership:
        try:
            with manager_jobs.review_validation(store, key, invocation, fingerprint):
                state, _, config = ownership.enter_context(application.sandbox(name, generation))
                fd = ownership.enter_context(manager_lifecycle.claim(store, key))
                prior = manager_jobs.existing(store, key, invocation, fingerprint)
                if prior:
                    return prior
                saved = _review(store, key, name, generation)
                if saved['session'] != manager_jobs.session_identity(session):
                    raise ValueError('Review this transfer in the current browser session.')
                plan = saved['plan']
                _current(store, saved, state, config)
                if plan['action'] == 'import-chats':
                    stage = _stage_path(store, key, plan)
                    created_stage = _stage(store, key, plan, config, stage)
            with store.locked():
                with manager_jobs.review_validation(store, key, invocation, fingerprint):
                    if _draft(store, name, generation, plan['draft'], plan['draft_revision']) != plan['values']:
                        raise ValueError('The saved transfer draft changed. Review its current revision.')
                job, created = manager_jobs.admit(store, key, invocation, fingerprint, saved)
        except BaseException:
            if created_stage and store.get('jobs', key) is None:
                _unlink_owned(stage, created_stage)
            raise
        if created:
            manager_lifecycle.launch(store, job, fd)
        return manager_jobs.public(store.get('jobs', job['id']))


def _descriptor_path(directory):
    anchor = Path('/dev/fd') / str(directory)
    try:
        if os.path.samestat(os.stat(str(anchor) + '/.'), os.fstat(directory)):
            return anchor
    except OSError:
        pass
    return None


def _publish_from_temporary(source, directory, leaf, action):
    # This runs only in a dedicated operation worker. Relative names keep
    # native no-clobber publication bound to the open directory across renames.
    old = os.open('.', os.O_DIRECTORY | os.O_RDONLY)
    temporary = Path('.factory-export-' + secrets.token_hex(16))
    try:
        os.fchdir(directory)
        with source.open('rb') as incoming, os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600), 'w+b') as copy:
            try:
                shutil.copyfileobj(incoming, copy)
                copy.flush()
                os.fsync(copy.fileno())
                if action == 'export-settings':
                    settings_archive._publish(temporary, Path(leaf), copy)
                else:
                    os.link(temporary, leaf)
            finally:
                _unlink_owned(temporary, os.fstat(copy.fileno()))
    finally:
        os.fchdir(old)
        os.close(old)


@contextmanager
def _output(selection, action, *, descriptor=True):
    path = Path(selection['path'])
    with _directory(path.parent) as directory:
        if _identity(os.fstat(directory)) != selection['parent']:
            raise ValueError('The reviewed output folder was replaced. Review its current location.')
        anchor = _descriptor_path(directory) if descriptor else None
        if anchor is not None:
            yield anchor / path.name
        else:
            # Some hosts cannot traverse a directory descriptor by pathname.
            # Generate privately, then publish to the open destination directory.
            with tempfile.TemporaryDirectory() as work:
                source = Path(work) / path.name
                yield source
                _publish_from_temporary(source, directory, path.name, action)
        os.fsync(directory)
        if _identity(path.parent.stat()) != selection['parent']:
            raise ValueError('The output folder moved during export. Check the reviewed folder for the completed file.')


def _result(service, name, plan, stage, source):
    action = plan['action']
    selection = plan['selection']
    result = {'path': selection['path']}
    if action == 'import-chats':
        added, skipped = service.import_chats(name, stage, source=source)
        if any(type(n) is not int or n < 0 for n in (added, skipped)):
            raise ValueError('The chat receiver returned invalid counts.')
        return {**result, 'sha256': selection['sha256'], 'added': added, 'skipped': skipped}
    with _output(selection, action) as destination:
        if action == 'export-chats':
            path, count = service.export_chats(name, destination)
            if Path(path) != destination or (count is not None and (type(count) is not int or count < 0)):
                raise ValueError('The chat exporter did not confirm the reviewed output.')
            return {**result, 'count': count}
        archive = service.export_settings(name, destination)
        if not re.fullmatch('[a-f0-9]{64}', archive['sha256']):
            raise ValueError('The settings exporter did not confirm the archive digest.')
        notes = []
        for notice in archive['notices']:
            text = (notice if notice == 'Unapplied container profile edits are not included.'
                    else 'Exported the applied container profile. Factory could not compare the editable folder.')
            if text not in notes:
                notes.append(text)
        return {**result, 'sha256': archive['sha256'], 'notices': notes}


@contextmanager
def _verified_stage(path, expected):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb', buffering=0) as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o400
                or _copy_digest(source) != expected):
            raise ValueError('The private import copy changed. Review the original backup again.')
        source.seek(0)
        yield source


def _execution_error(error, action):
    # Chat helpers may include transcript and archive member text in stderr.
    # Keep only known diagnostics that the user can act on.
    lines = str(error).splitlines()
    for known in (session_archive.EMPTY, 'The backup contains no chats.',
                  'This sandbox already has chat storage. Restore into a new sandbox before opening its coding agent.',
                  'A file already exists there. Choose another name.'):
        if known in lines:
            return known
    cause = error
    while cause is not None:
        if isinstance(cause, OSError):
            if cause.errno == errno.ENOSPC:
                return 'There is insufficient disk space. Check the backup location and sandbox storage before trying again.'
            if action == 'export-chats' and cause.errno in (errno.ENOTSUP, errno.EPERM, errno.ENOSYS):
                return 'Factory could not publish the chat backup. Choose a writable folder on a filesystem that supports hard links.'
        cause = cause.__cause__
    return 'The transfer did not confirm its result. Check the backup or saved chat history before another transfer.'


def execute(root, key, fd):
    from .manager_application import Application
    application = Application(root)
    store = application.store
    try:
        with manager_lifecycle.claim(store, key, fd):
            job = store.get('jobs', key)
            if (not job or job.get('kind') != 'transfer' or job['root'] != store.identity
                    or job['id'] != job['review'] or job['status'] != 'admitted'):
                raise ValueError('The transfer worker has no matching unconsumed admission.')
            started = False
            stage = None
            step = {'id': 'transfer', 'label': job['title'], 'status': 'running'}
            try:
                with ExitStack() as owned:
                    state, generation, config = owned.enter_context(application.sandbox(job['name'], job['instance']))
                    saved = _review(store, key, job['name'], generation)
                    if any(saved[k] != job[k] for k in ('revision', 'operation_digest')):
                        raise ValueError('The reviewed transfer changed after admission. Review again.')
                    _current(store, saved, state, config)
                    plan = saved['plan']
                    source = None
                    if plan['action'] == 'import-chats':
                        stage = _stage_path(store, key, plan)
                        source = owned.enter_context(_verified_stage(stage, plan['selection']['sha256']))
                        copied = os.fstat(source.fileno())
                    running = manager_jobs.publish(store, key, {'status': 'running', 'steps': [step]}, expected=('admitted',))
                    if running['status'] != 'running':
                        return False
                    started = True
                    result = _result(application.service, job['name'], plan, stage, source)
                    receipt = manager_jobs.publish(store, key, {'status': 'succeeded',
                        'steps': [{**step, 'status': 'completed'}], 'transfer_result': result}, expected=('running',))
            except Exception as error:
                # Archive readers can include untrusted chat data and private
                # staging paths in diagnostics. Only expose preflight messages.
                message = (_execution_error(error, plan['action']) if started else manager_lifecycle.diagnostic(str(error)))
                if stage and str(stage) in message:
                    message = 'The private import copy could not be verified. Inspect the original backup and review again.'
                status = 'uncertain' if started else 'failed'
                manager_jobs.publish(store, key, {'status': status, 'error': message,
                    'steps': [{**step, 'status': status}]}, expected=('admitted', 'running'))
                return False
            if stage and receipt['status'] == 'succeeded':
                _unlink_owned(stage, copied)
            return receipt['status'] == 'succeeded'
    finally:
        application.close()


if __name__ == '__main__':
    try:
        root, key, fd = sys.argv[1:]
        if sys.stdin.buffer.read(5) != b'run\n':
            raise ValueError('The transfer worker did not receive its trusted startup handoff.')
        raise SystemExit(0 if execute(root, key, int(fd)) else 1)
    except Exception as error:
        print(manager_lifecycle.diagnostic(str(error)), file=sys.stderr, flush=True)
        raise SystemExit(1) from None

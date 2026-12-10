"""Durable browser selections around the native cross-agent chat converter."""
from contextlib import ExitStack
import copy
import os
from pathlib import Path
import secrets
import stat
import sys
import time

from . import (manager_jobs, manager_lifecycle, manager_transfers, session_transfer,
               settings_plan)
from .manager_store import identifier, private_directory


def _public_source(row):
    return {key: copy.deepcopy(row[key]) for key in ('id', 'name', 'instance', 'rows', 'created')}


def metadata(application, name, body):
    if set(body) != {'instance'}:
        raise ValueError('Choose the source sandbox instance.')
    with application.sandbox(name, identifier(body['instance'])) as (_, generation, config):
        manager_lifecycle.validate_config(config, name)
    return {'name': name, 'instance': generation,
            'sources': [_public_source(row) for row in application.store.list('reviews')
                        if row.get('kind') == 'chat-source' and row['name'] == name and row['instance'] == generation],
            'pending_sources': [{key: row[key] for key in ('id', 'created')} for row in application.store.list('reviews')
                                if row.get('kind') == 'chat-source-pending' and row['name'] == name and row['instance'] == generation],
            'targets': [row for row in application.inventory()['sandboxes']
                        if row['name'] != name and row.get('instance') and row['agent'] in session_transfer.TARGETS],
            'drafts': [row for row in application.store.list('drafts')
                       if row['name'] == '@chat-copy:' + name and row['instance'] == generation]}


def _path(store, key):
    return private_directory(store.path / 'chat-copies') / (identifier(key) + '.zip')


def _source(store, key, name, generation):
    row = store.get('reviews', key)
    if (not row or row.get('kind') != 'chat-source' or row['id'] != key or row['root'] != store.identity
            or row['name'] != name or row['instance'] != generation):
        raise ValueError('Choose a saved chat snapshot for this source sandbox instance.')
    return row


def _rows(rows):
    if not isinstance(rows, list):
        raise ValueError('The native converter did not return a chat list.')
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('path'), str):
            raise ValueError('The native converter returned an invalid chat entry.')
        # Parser errors can contain conversation text. Keep the entry selectable
        # for inspection without returning the parser's private diagnostic.
        result.append({'path': row['path'], 'title': str(row.get('title') or Path(row['path']).name),
                       'cwd': str(row.get('cwd', '')),
                       'error': 'This chat cannot be read by the installed converter.' if row.get('error') else ''})
    return result


def _conversion_error(error):
    for known in ('Stop the source sandbox before copying a chat.',
                  'Stop the destination sandbox before copying a chat into it.',
                  'The destination model preferences changed. Preview the copy again.',
                  'There are no saved chats to export.'):
        if known in str(error).splitlines():
            return known
    return 'Factory could not prepare this chat copy. Check that both sandboxes are stopped and their saved chat storage and converter image are available.'


def _finish_capture(store, key, pending):
    path = _path(store, key)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise ValueError('The interrupted snapshot has no complete backup. It is kept; explicitly read a new snapshot.') from None
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)):
            raise ValueError('The retained chat snapshot changed. Keep this attempt and read a new snapshot.')
        try:
            digest = manager_transfers._copy_digest(source)
            source.seek(0)
            transfer = session_transfer.Transfer(pending['config'], None, source=source)
            try:
                rows = _rows(transfer.rows)
            finally:
                transfer.close()
        except Exception:
            raise ValueError('The interrupted chat snapshot cannot be verified. Its bytes are kept; explicitly read a new snapshot.') from None
        os.fchmod(fd, 0o400)
        os.fsync(fd)
        with manager_transfers._directory(path.parent) as directory:
            os.fsync(directory)
        row = {**pending, 'kind': 'chat-source', 'sha256': digest, 'rows': rows}
        store.put('reviews', key, row)
        return _public_source(row)


def capture(application, name, body):
    if set(body) != {'instance', 'id'}:
        raise ValueError('Read chats with an exact source instance and snapshot ID.')
    store, key, generation = application.store, identifier(body['id']), identifier(body['instance'])
    with manager_lifecycle.claim(store, key):
        prior = store.get('reviews', key)
        if prior:
            if (prior.get('kind') not in ('chat-source', 'chat-source-pending')
                    or prior['id'] != key or prior['root'] != store.identity or prior['name'] != name or prior['instance'] != generation):
                raise ValueError('This snapshot belongs to another source or Factory root.')
            return _public_source(prior) if prior['kind'] == 'chat-source' else _finish_capture(store, key, prior)
        with application.sandbox(name, generation) as (state, _, config):
            manager_lifecycle.validate_config(config, name)
            manager_lifecycle.check_recovery(state)
            path = _path(store, key)
            if path.exists() or path.is_symlink():
                raise ValueError('An unrecorded chat copy is retained. Keep it and explicitly read a new snapshot.')
            pending = {'kind': 'chat-source-pending', 'root': store.identity, 'id': key, 'name': name,
                       'instance': generation, 'config': config, 'created': time.time()}
            store.put('reviews', key, pending)
            try:
                transfer = session_transfer.Transfer(config, state)
            except Exception as error:
                raise ValueError(_conversion_error(error)) from None
            try:
                with path.open('xb') as output, (transfer.root / 'source.zip').open('rb') as incoming:
                    digest = manager_transfers._copy_digest(incoming, output)
                    output.flush()
                    os.fchmod(output.fileno(), 0o400)
                    os.fsync(output.fileno())
                with manager_transfers._directory(path.parent) as directory:
                    os.fsync(directory)
                row = {**pending, 'kind': 'chat-source', 'sha256': digest, 'rows': _rows(transfer.rows)}
                store.put('reviews', key, row)
                return _public_source(row)
            finally:
                transfer.close()


def _values(store, name, generation, values, *, complete=False):
    if (not isinstance(values, dict) or values.keys() != {'snapshot', 'path', 'target', 'target_instance'}
            or not all(isinstance(value, str) for value in values.values())):
        raise ValueError('Choose a saved snapshot, readable chat and destination sandbox.')
    source = _source(store, identifier(values['snapshot']), name, generation)
    if (values['path'] or complete) and not any(row['path'] == values['path'] and not row['error'] for row in source['rows']):
        raise ValueError('Choose a readable chat from the saved snapshot.')
    if values['target'] == name:
        raise ValueError('Choose a different destination sandbox.')
    if values['target'] or values['target_instance'] or complete:
        if not values['target']:
            raise ValueError('Choose a destination sandbox.')
        identifier(values['target_instance'])
    return values


def save_draft(application, name, body):
    if set(body) != {'instance', 'id', 'revision', 'values'}:
        raise ValueError('Save the selected chat and destination with the current draft revision.')
    application.draft_target(name, body['instance'])
    values = _values(application.store, name, body['instance'], body['values'])
    return application.store.save_draft(body['id'], name='@chat-copy:' + name, instance=body['instance'],
        revision=body['revision'], sections=[{'section': 'chat-copy', 'values': values}])


def _draft(store, name, generation, key, revision):
    draft = store.get('drafts', identifier(key))
    if (not draft or draft['name'] != '@chat-copy:' + name or draft['instance'] != generation
            or type(revision) is not int or revision != draft['revision']):
        raise ValueError('The saved chat selection changed. Review the current draft.')
    return _values(store, name, generation, draft['sections'][0]['values'], complete=True)


def preview(application, name, body, session):
    if set(body) != {'instance', 'draft', 'revision'}:
        raise ValueError('Preview the saved chat selection and its exact revision.')
    store, generation = application.store, identifier(body['instance'])
    values = _draft(store, name, generation, body['draft'], body['revision'])
    source = _source(store, values['snapshot'], name, generation)
    with application.sandbox(values['target'], values['target_instance']) as (state, target_instance, config):
        manager_lifecycle.validate_config(config, values['target'])
        manager_lifecycle.check_recovery(state)
        binding = manager_transfers._binding(store, values['target'], state, config, 'export-chats', {})
        with manager_transfers._verified_stage(_path(store, source['id']), source['sha256']) as archive:
            try:
                transfer = session_transfer.Transfer(source['config'], None, source=archive, read_rows=False)
            except Exception as error:
                raise ValueError(_conversion_error(error)) from None
            try:
                transfer.rows = source['rows']
                try:
                    manifest = transfer.preview(values['path'], config, state)
                except Exception as error:
                    raise ValueError(_conversion_error(error)) from None
                request = transfer.plan[0]
            finally:
                transfer.close()
        key = secrets.token_hex(16)
        plan = {'title': 'Copy chat to ' + values['target'], 'completion': 'Chat copied into a new destination conversation.',
                'source_name': name, 'source_instance': generation, 'draft': body['draft'],
                'source_binding': {'sha256': source['sha256'], 'config': source['config']},
                'draft_revision': body['revision'], 'values': values, 'request': request,
                'config': config, 'binding': binding, 'manifest': manifest}
        store.put('reviews', key, {'id': key, 'kind': 'chat-copy', 'root': store.identity,
            'name': values['target'], 'instance': target_instance, 'revision': settings_plan.revision(state),
            'operation_digest': manager_jobs.digest(plan), 'session': manager_jobs.session_identity(session),
            'plan': plan, 'created': time.time()})
        return {'id': key, 'name': values['target'], 'instance': target_instance,
                'title': plan['title'],
                'path': values['path'],
                'chat': next(row['title'] for row in source['rows'] if row['path'] == values['path']),
                'different_workspace': source['config']['workspace'] != config['workspace'],
                'messages': manifest.get('source', {}).get('events', {}).get('message', 0),
                'dropped': [{'kind': kind, 'count': count, 'label': session_transfer.conversion_change(kind, count)} for kind, count in manifest.get('dropped_events', {}).items() if count],
                'warnings': [str(warning.get('message', warning) if isinstance(warning, dict) else warning)
                             for warning in manifest.get('warnings', [])]}


def _review(store, key):
    saved = store.get('reviews', identifier(key))
    if (not saved or saved.get('kind') != 'chat-copy' or saved['id'] != key or saved['root'] != store.identity
            or manager_jobs.digest(saved['plan']) != saved['operation_digest']):
        raise ValueError('The chat copy review changed. Preview it again.')
    return saved


def _current(store, saved, state, config):
    settings_plan.check(state, saved['revision'])
    if (config != saved['plan']['config'] or manager_transfers._binding(
            store, saved['name'], state, config, 'export-chats', {}) != saved['plan']['binding']):
        raise ValueError('The destination changed. Preview the copy again.')


def _reviewed_source(store, plan):
    source = _source(store, plan['values']['snapshot'], plan['source_name'], plan['source_instance'])
    if {'sha256': source['sha256'], 'config': source['config']} != plan['source_binding']:
        raise ValueError('The reviewed source snapshot changed. Preview its current contents again.')
    return source


def apply(application, name, body, session):
    if set(body) != {'instance', 'review', 'invocation'}:
        raise ValueError('Apply the exact reviewed chat copy and invocation.')
    store = application.store
    key, generation, invocation = (identifier(body[k]) for k in ('review', 'instance', 'invocation'))
    fingerprint = manager_jobs.digest({'kind': 'chat-copy', 'name': name, **body})
    prior = manager_jobs.existing(store, key, invocation, fingerprint)
    if prior:
        return prior
    with ExitStack() as owned:
        with manager_jobs.review_validation(store, key, invocation, fingerprint):
            saved = _review(store, key)
            if (saved['plan']['source_name'] != name or saved['plan']['source_instance'] != generation
                    or saved['session'] != manager_jobs.session_identity(session)):
                raise ValueError('Preview the destination in the current browser session.')
            state, _, config = owned.enter_context(application.sandbox(saved['name'], saved['instance']))
            fd = owned.enter_context(manager_lifecycle.claim(store, key))
            _current(store, saved, state, config)
            source = _reviewed_source(store, saved['plan'])
            owned.enter_context(manager_transfers._verified_stage(_path(store, source['id']), source['sha256']))
        with store.locked():
            plan = saved['plan']
            with manager_jobs.review_validation(store, key, invocation, fingerprint):
                _draft(store, plan['source_name'], plan['source_instance'], plan['draft'], plan['draft_revision'])
            job, created = manager_jobs.admit(store, key, invocation, fingerprint, saved)
        if created:
            manager_lifecycle.launch(store, job, fd)
        return manager_jobs.public(store.get('jobs', key))


def execute(root, key, fd):
    from .manager_application import Application
    application = Application(root)
    store = application.store
    try:
        with manager_lifecycle.claim(store, key, fd):
            job = store.get('jobs', key)
            if not job or job.get('kind') != 'chat-copy' or job['root'] != store.identity or job['status'] != 'admitted':
                raise ValueError('The chat worker has no matching unconsumed admission.')
            started = False
            step = {'id': 'chat-copy', 'label': 'Copy reviewed conversation', 'status': 'running'}
            try:
                with application.sandbox(job['name'], job['instance']) as (state, _, config):
                    saved = _review(store, key)
                    if any(saved[k] != job[k] for k in ('revision', 'operation_digest')):
                        raise ValueError('The admitted chat review changed.')
                    _current(store, saved, state, config)
                    plan = saved['plan']
                    source = _reviewed_source(store, plan)
                    with manager_transfers._verified_stage(_path(store, source['id']), source['sha256']) as archive:
                        transfer = session_transfer.Transfer(source['config'], None, source=archive, read_rows=False)
                        try:
                            transfer.plan = (plan['request'], config, state)
                            running = manager_jobs.publish(store, key, {'status': 'running', 'steps': [step]}, expected=('admitted',))
                            if running['status'] != 'running':
                                return False
                            started = True
                            transfer.apply()
                        finally:
                            transfer.close()
                    receipt = manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': [{**step, 'status': 'completed'}]}, expected=('running',))
                    return receipt['status'] == 'succeeded'
            except Exception:
                status = 'uncertain' if started else 'failed'
                # Converter diagnostics can contain private transcript text.
                manager_jobs.publish(store, key, {'status': status, 'steps': [{**step, 'status': status}],
                    'error': 'The copy did not confirm completion. Inspect the destination chat history before another copy; the source snapshot and selection are kept.'}, expected=('admitted', 'running'))
                return False
    finally:
        application.close()


if __name__ == '__main__':
    root, key, fd = sys.argv[1:]
    if sys.stdin.buffer.read(5) != b'run\n':
        raise SystemExit('The chat worker did not receive its trusted handoff.')
    raise SystemExit(0 if execute(root, key, int(fd)) else 1)

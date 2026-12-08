"""Finite Library actions using the immutable native package registry."""
from contextlib import ExitStack
from pathlib import Path
import secrets
import sys
import time
from urllib.parse import urlsplit

from . import manager_jobs, manager_lifecycle, registry
from .manager_store import Store, identifier

NAMESPACE = '@library'
JOB_NAME = 'Library'
FIELDS = frozenset(('kind', 'action', 'name', 'source', 'ref', 'subdir'))
ACTIONS = {'add': 'Install', 'update': 'Fetch update', 'remove': 'Unregister'}


def safe_values(values):
    if not isinstance(values, dict) or values.keys() - FIELDS or any(not isinstance(value, str) for value in values.values()):
        raise ValueError('Library drafts accept only package type, action, name, source, saved Git ref and subdirectory text. Credentials are not Library fields.')
    result = {'kind': 'profile', 'action': 'add', 'name': '', 'source': '', 'ref': '', 'subdir': '.', **values}
    if result['kind'] not in registry.KINDS or result['action'] not in ACTIONS:
        raise ValueError('Choose Profiles or Provider plugins, then Install, Fetch update or Unregister.')
    if any(ord(char) < 32 or ord(char) == 127 for value in result.values() for char in value):
        raise ValueError('Library fields must be single-line text without control characters. Keep your draft and correct the affected field.')
    source = result['source']
    if '@' in source and '://' not in source:
        user = source.split('@', 1)[0]
        if ':' in user and '/' not in user and '\\' not in user:
            raise ValueError('The Library source cannot be saved with an SSH password. Use host Git sign-in without a password in the source; your current text stays in this tab.')
    if '://' in source or source.strip().lower().startswith(('http:', 'https:', 'ssh:')):
        try:
            parsed = urlsplit(source.strip())
            private = parsed.password or parsed.query or parsed.fragment or parsed.scheme != 'ssh' and parsed.username
        except ValueError:
            private = True
        if private:
            raise ValueError('The Library source cannot be saved with URL credentials, query strings or fragments. Use host Git sign-in instead; your current text stays in this tab.')
    return result


def metadata(application):
    packages = []
    base = registry.root()
    registrations = registry.read_registry(base)
    for kind in registry.KINDS:
        installed = registrations.get(kind, {})
        for name, description in registry.choices(kind, registered=installed).items():
            row = installed.get(name)
            builtin = (Path(registry.__file__).parent / ('profiles' if kind == 'profile' else 'providers') / name).is_dir()
            item = {'kind': kind, 'name': name, 'description': description, 'builtin': builtin}
            if row:
                item['remove_values'] = {'kind': kind, 'name': name, 'action': 'remove', 'source': '', 'ref': '', 'subdir': '.'}
                values = {'kind': kind, 'name': name, 'action': 'update', 'source': row['source'],
                          'ref': row.get('ref') or '', 'subdir': row.get('subdir', '.')}
                try:
                    safe = safe_values(values)
                    item.update(commit=row.get('commit') or '', revision=registry.registration_revision(kind, name, base=base, data=registrations))
                    if not builtin:
                        item['values'] = safe
                    else:
                        item['error'] = 'This old registration shadows a built-in package. Unregister it to keep the built-in package, or reinstall the custom source under another name.'
                except ValueError:
                    item['error'] = 'The saved source may contain URL credentials or unsupported text. Its source is hidden; use the terminal Library to correct it. Applied sandboxes are kept.'
            packages.append(item)
    return {'packages': packages, 'drafts': [{key: row[key] for key in ('id', 'revision', 'updated')}
        | {'label': f'{ACTIONS[row["sections"][0]["values"]["action"]]} {row["sections"][0]["values"]["kind"]} · ' + (row['sections'][0]['values'].get('name') or 'Untitled package')}
        for row in application.store.list('drafts') if row['name'] == NAMESPACE]}


def save_draft(application, body):
    if set(body) != {'id', 'revision', 'values'}:
        raise ValueError('Save the Library draft with its ID, saved revision and displayed values.')
    return application.store.save_draft(body['id'], name=NAMESPACE, instance=application.store.identity,
        revision=body['revision'], sections=[{'section': 'library', 'values': safe_values(body['values'])}])


def plan_values(values, registrations=None):
    values = safe_values(values)
    kind, name, action = values['kind'], values['name'], values['action']
    if not registry.NAME.fullmatch(name):
        raise ValueError(f'Library package name {name!r} cannot be used. {registry.NAME_ERROR}')
    builtin = Path(registry.__file__).parent / ('profiles' if kind == 'profile' else 'providers') / name
    if builtin.is_dir() and action != 'remove':
        raise ValueError(f'{kind.capitalize()} {name!r} is built in. Install a custom source under a different name; built-in packages are updated with Factory.')
    installed = registry.installed(kind) if registrations is None else registrations.get(kind, {})
    if action == 'add':
        if name in installed:
            raise ValueError(f'{kind.capitalize()} {name!r} is already installed. Choose Fetch update for its registered source, or use another name.')
        values['source'] = registry.source_url(values['source'])
        subdir = Path(values['subdir'] or '.')
        if subdir.is_absolute() or '..' in subdir.parts:
            raise ValueError('The package subdirectory must be relative and stay inside the source repository. Enter . for its root.')
        values['subdir'] = str(subdir)
        if values['ref'].startswith('-') or any(char.isspace() for char in values['ref']):
            raise ValueError('The Git ref must be a branch, tag or commit without whitespace or a leading dash. Leave it empty for the default branch.')
    else:
        row = registry._registered({kind: installed}, kind, name, action)
        if action == 'remove':
            if values['source'] or values['ref'] or values['subdir'] != '.':
                raise ValueError('Unregister uses only the selected package type and name. Choose its Unregister action again; source text is not required.')
            return values
        current = safe_values({'kind': kind, 'action': action, 'name': name, 'source': row['source'],
                              'ref': row.get('ref') or '', 'subdir': row.get('subdir', '.')})
        if values != current:
            raise ValueError(f'The registered source or saved ref for {kind} {name!r} differs from this draft. Refresh Library and choose its current {ACTIONS[action]} action.')
    return values


def preview(application, body, session):
    if set(body) != {'draft', 'revision'}:
        raise ValueError('Review the exact saved Library draft and its revision.')
    draft = application.store.get('drafts', identifier(body['draft']))
    if (not draft or draft['name'] != NAMESPACE or draft['instance'] != application.store.identity
            or draft['revision'] != body['revision']):
        raise ValueError('The Library draft changed or belongs to another Factory root. Resume its current saved revision; your edits are kept.')
    registrations = registry.read_registry(registry.root())
    values = plan_values(draft['sections'][0]['values'], registrations)
    directory = str(registry.root().resolve())
    revision = registry.registration_revision(values['kind'], values['name'], data=registrations)
    source = registry.source_url(values['source']) if values['action'] != 'remove' else ''
    local_source = source if source and Path(source).is_dir() else None
    plan = {'values': values, 'registry_dir': directory, 'local_source': local_source,
            'title': f'{ACTIONS[values["action"]]} {values["kind"]} · {values["name"]}',
            'completion': f'{values["kind"].capitalize()} {values["name"]!r} ' + ('unregistered.' if values['action'] == 'remove' else 'installed in Library.')}
    key = secrets.token_hex(16)
    saved = {'id': key, 'kind': 'library', 'root': application.store.identity, 'name': JOB_NAME,
             'instance': application.store.identity, 'revision': revision, 'operation_digest': manager_jobs.digest(plan),
             'session': manager_jobs.session_identity(session), 'plan': plan, 'created': time.time()}
    application.store.put('reviews', key, saved)
    notes = (['Removes this registration from Library. Downloaded package snapshots are retained.'] if values['action'] == 'remove' else [
        'Fetches and validates the requested source on Apply. A local folder uses its current contents; a Git repository without a saved ref uses its current default branch. This review does not fetch or inspect new package files.',
        'A profile may also fetch a remote Git repository declared by its manifest. Manifest-selected host folders are not imported. Git uses your host sign-in.',
        'Packages are trusted build inputs. Factory does not run their code on the host.'])
    return {'id': key, 'title': plan['title'], 'values': values, 'notes': notes,
            'resolved_source': local_source if local_source != values['source'] else '',
            'kept': ['Running sandboxes, applied package snapshots, project files, private homes and saved chats are kept.'],
            'confirmation': values['name'] if values['action'] == 'remove' else ''}


def checked(store, saved, job=None):
    plan = saved['plan']
    if (saved.get('kind') != 'library' or saved['root'] != store.identity or saved['instance'] != store.identity
            or saved['name'] != JOB_NAME or saved['operation_digest'] != manager_jobs.digest(plan)
            or plan['registry_dir'] != str(registry.root().resolve())):
        raise ValueError('This Library review no longer matches its Factory root, package registry or exact operation. Open Library and review again; no package was changed.')
    if job and any(job[field] != saved[field] for field in ('root', 'name', 'instance', 'revision', 'operation_digest')):
        raise ValueError('The Library worker no longer matches its admitted review. No package was changed.')
    registrations = registry.read_registry(registry.root())
    values = plan_values(plan['values'], registrations)
    if values != plan['values']:
        raise ValueError('The reviewed package source changed directory targets. Refresh Library and review the current folder before applying; no files were imported.')
    if plan['local_source'] is not None and registry.source_url(values['source']) != plan['local_source']:
        raise ValueError('The reviewed local source changed directory targets. Review its current resolved folder before applying; no files were imported.')
    if registry.registration_revision(values['kind'], values['name'], data=registrations) != saved['revision']:
        raise ValueError(f'The Library registration {values["name"]!r} changed after review. Refresh Library and review its current source; no package was changed.')
    return plan


def apply(application, body, session):
    if set(body) != {'review', 'invocation', 'confirmation'} or not isinstance(body['confirmation'], str):
        raise ValueError('Apply the exact Library review and invocation, including its removal confirmation.')
    identifier(body['review']); identifier(body['invocation'])
    fingerprint = manager_jobs.digest(body)
    old = manager_jobs.existing(application.store, body['review'], body['invocation'], fingerprint)
    if old:
        return manager_lifecycle.public(application.store, application.store.get('jobs', old['id']))
    with ExitStack() as ownership:
        with manager_jobs.review_validation(application.store, body['review'], body['invocation'], fingerprint):
            fd = ownership.enter_context(manager_lifecycle.claim(application.store, body['review']))
            saved = application.store.get('reviews', body['review'])
            if not saved or saved.get('session') != manager_jobs.session_identity(session):
                raise ValueError('This Library review belongs to another browser session. Review the saved draft in this session before applying.')
            plan = checked(application.store, saved)
            expected = plan['values']['name'] if plan['values']['action'] == 'remove' else ''
            if body['confirmation'] != expected:
                raise ValueError(f'Type the exact package name {expected!r} to confirm unregistering it. No registration was removed.')
        job, created = manager_jobs.admit(application.store, body['review'], body['invocation'], fingerprint, saved)
        if created:
            manager_lifecycle.launch(application.store, job, fd)
        return manager_lifecycle.public(application.store, application.store.get('jobs', job['id']))


def observe(store, job):
    if job['status'] in manager_jobs.TERMINAL:
        return manager_lifecycle.public(store, job)
    try:
        with manager_lifecycle.claim(store, job['id']):
            manager_jobs.publish(store, job['id'], {'status': 'uncertain', 'error':
                'The Library worker stopped without a confirmed result. Inspect the current registration and saved diagnostic before reviewing another action. No operation will be repeated automatically.'},
                expected=('admitted', 'running'))
    except manager_lifecycle.operation_locks.LockBusy:
        pass
    return manager_lifecycle.public(store, store.get('jobs', job['id']))


def execute(root, key, fd):
    store = Store(root)
    job = store.get('jobs', identifier(key))
    if not job or job.get('kind') != 'library' or job['root'] != store.identity:
        raise ValueError('This Library worker has no matching admission in the Factory root. No package was changed.')
    with manager_lifecycle.claim(store, key, fd):
        steps = [{'id': 'library', 'label': job['title'], 'status': 'running'}]
        started, returned = False, False
        try:
            job = store.get('jobs', key)
            saved = store.get('reviews', job['review'])
            if not saved or job['status'] != 'admitted':
                raise ValueError('The Library admission was already consumed or its review is missing. No package was changed.')
            plan = checked(store, saved, job)
            manager_jobs.publish(store, key, {'status': 'running', 'steps': steps})
            values = plan['values']
            started = True
            if values['action'] == 'add':
                registry.add(values['kind'], values['name'], values['source'], values['ref'] or None,
                             subdir=values['subdir'] or '.', expected=saved['revision'], expected_source=plan['local_source'])
            elif values['action'] == 'update':
                registry.update(values['kind'], values['name'], expected=saved['revision'], expected_source=plan['local_source'])
            else:
                registry.remove(values['kind'], values['name'], expected=saved['revision'])
            returned = True
            steps[0]['status'] = 'completed'
            manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps})
            return True
        except BaseException as error:
            uncertain = returned
            if started and not returned and not isinstance(error, registry.RegistryChanged):
                try:
                    uncertain = registry.registration_revision(saved['plan']['values']['kind'], saved['plan']['values']['name']) != saved['revision']
                except (OSError, ValueError):
                    uncertain = True
            status = 'uncertain' if uncertain else 'failed'
            if not returned:
                steps[0]['status'] = status
            cause = manager_lifecycle.diagnostic(str(error))
            message = (f'{job["title"]} completed, but its result could not be recorded: {cause}. Inspect Library before another action.' if returned else
                       f'{job["title"]} could not finish: {cause}. Refresh Library and review its current registration before retrying.')
            manager_jobs.publish(store, key, {'status': status, 'steps': steps, 'error': message,
                **({'exit_code': error.returncode} if hasattr(error, 'returncode') else {})})
            print(message, file=sys.stderr, flush=True)
            return False


def main():
    try:
        root, key, fd = sys.argv[1:]
        if sys.stdin.read() != 'run\n':
            raise ValueError('The Library worker received no valid handoff. No package was changed.')
        if not execute(root, key, int(fd)):
            raise SystemExit(1)
    except Exception as error:
        print(manager_lifecycle.diagnostic(str(error)), file=sys.stderr, flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()

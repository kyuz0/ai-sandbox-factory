"""Finite Library actions using the immutable native package registry."""
from contextlib import ExitStack
from pathlib import Path
import secrets
import sys
import time
from urllib.parse import urlsplit

from . import manager_jobs, manager_lifecycle, prompt_library, registry
from .manager_store import Store, identifier

NAMESPACE = '@library'
JOB_NAME = 'Library'
FIELDS = frozenset(('kind', 'action', 'name', 'source', 'ref', 'subdir', 'key', 'text'))
ACTIONS = {'add': 'Install', 'update': 'Fetch update', 'remove': 'Unregister'}


def title(values):
    if values['kind'] == 'aws':
        from . import manager_aws
        return manager_aws.title(values)
    if values['kind'] == 'skill':
        from . import manager_skills
        return manager_skills.title(values)
    if values['kind'] == 'prompt':
        return ('Remove add-on' if values['action'] == 'remove' else 'Save add-on') + ' · ' + (values['name'] or 'Untitled add-on')
    return f'{ACTIONS[values["action"]]} {values["kind"]} · ' + (values['name'] or 'Untitled package')


def record_revision(values, *, registrations=None, prompts=None):
    if values['kind'] == 'aws':
        from . import manager_aws
        return manager_aws.revision(values)
    if values['kind'] == 'skill':
        from . import manager_skills
        return manager_skills.revision(values)
    if values['kind'] == 'prompt':
        return prompt_library.revision((prompt_library.entries() if prompts is None else prompts).get(values['key']))
    return registry.registration_revision(values['kind'], values['name'], data=registrations)


def safe_values(values):
    if isinstance(values, dict) and values.get('kind') == 'aws':
        from . import manager_aws
        return manager_aws.safe_values(values)
    if isinstance(values, dict) and values.get('kind') == 'skill':
        from . import manager_skills
        return manager_skills.safe_values(values)
    if not isinstance(values, dict) or values.keys() - FIELDS or any(not isinstance(value, str) for value in values.values()):
        raise ValueError('Library drafts accept only package type, action, name, source, saved Git ref and subdirectory text. Credentials are not Library fields.')
    result = {'kind': 'profile', 'action': 'add', 'name': '', 'source': '', 'ref': '', 'subdir': '.', **values}
    if result['kind'] == 'prompt':
        result = {'key': '', 'text': '', **result}
        if result['action'] not in ACTIONS or result['source'] or result['ref'] or result['subdir'] != '.':
            raise ValueError('Prompt add-ons accept a name and instructions, without a package source or Git ref.')
        if '\x00' in result['text'] or any(not char.isprintable() for char in result['name']):
            raise ValueError('Use a single-line prompt name and instructions without null characters. Your current text stays in this tab.')
        return result
    if result['kind'] not in registry.KINDS or result['action'] not in ACTIONS or values.get('key') or values.get('text'):
        raise ValueError('Choose Profiles or Provider plugins for package operations, or System prompt add-ons to save instructions.')
    result.pop('key', None)
    result.pop('text', None)
    if any(ord(char) < 32 or ord(char) == 127 for value in result.values() for char in value):
        raise ValueError('Library fields must be single-line text without control characters. Keep your draft and correct the affected field.')
    source = result['source']
    if '@' in source and '://' not in source:
        user = source.split('@', 1)[0]
        if ':' in user and '/' not in user and '\\' not in user:
            raise ValueError('The Library source cannot be saved with an SSH password. Use host Git sign-in without a password in the source; your current text stays in this tab.')
    if '://' in source or source.strip().lower().startswith(('http:', 'https:', 'ssh:', 'git+http:', 'git+https:', 'git+ssh:')):
        try:
            parsed = urlsplit(source.strip())
            _ = parsed.port
            private = (parsed.password or parsed.query or parsed.fragment
                       or parsed.scheme != 'ssh' and parsed.username
                       or '@' in source and not parsed.netloc)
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
    for key, value in prompt_library.entries().items():
        values = safe_values({'kind': 'prompt', 'action': 'update', 'key': key, **value})
        packages.append({'kind': 'prompt', 'name': value['name'], 'description': value['text'][:160] + ('…' if len(value['text']) > 160 else ''), 'builtin': False,
                         'values': values, 'remove_values': {**values, 'action': 'remove'}})
    drafts = []
    for row in application.store.list('drafts'):
        if row['name'] == NAMESPACE:
            values = row['sections'][0]['values']
            if values['kind'] not in ('skill', 'aws'):
                drafts.append({key: row[key] for key in ('id', 'revision', 'updated')}
                              | {'kind': values['kind'], 'label': title(values)})
    return {'packages': packages, 'drafts': drafts}


def save_draft(application, body):
    if set(body) != {'id', 'revision', 'values'}:
        raise ValueError('Save the Library draft with its ID, saved revision and displayed values.')
    return application.store.save_draft(body['id'], name=NAMESPACE, instance=application.store.identity,
        revision=body['revision'], sections=[{'section': 'library', 'values': safe_values(body['values'])}])


def plan_values(values, registrations=None, prompts=None):
    values = safe_values(values)
    kind, name, action = values['kind'], values['name'], values['action']
    if kind == 'prompt':
        prompts = prompt_library.entries() if prompts is None else prompts
        value = prompt_library.prompt({'name': name, 'text': values['text']})
        if action != 'remove' and any(row['name'].casefold() == value['name'].casefold() for key, row in prompts.items() if key != values['key']):
            raise prompt_library.InvalidPrompt('name', 'An add-on with that name already exists. Choose another name or edit its existing entry.')
        if action == 'add' and values['key']:
            raise ValueError('A new prompt add-on must not replace an existing entry. Use its Edit action instead.')
        if action != 'add':
            if not values['key']:
                raise ValueError('Choose the exact saved prompt add-on to edit or remove; its entry ID must not be empty.')
            previous = prompts.get(values['key'])
            if previous is None:
                raise ValueError('This prompt add-on was removed. Keep this draft and save it as a new add-on instead.')
            if action == 'remove' and previous != value:
                raise ValueError('The prompt add-on selected for removal changed. Review its current name and instructions before removing it.')
        return {**values, **value}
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
    if draft['sections'][0]['values'].get('kind') == 'aws':
        from . import manager_aws
        return manager_aws.preview(application, draft, session)
    if draft['sections'][0]['values'].get('kind') == 'skill':
        from . import manager_skills
        return manager_skills.preview(application, draft, session)
    is_prompt = draft['sections'][0]['values'].get('kind') == 'prompt'
    registrations = {} if is_prompt else registry.read_registry(registry.root())
    prompts = prompt_library.entries() if is_prompt else {}
    values = plan_values(draft['sections'][0]['values'], registrations, prompts)
    directory = str(registry.root().resolve())
    revision = record_revision(values, registrations=registrations, prompts=prompts)
    source = registry.source_url(values['source']) if values['kind'] != 'prompt' and values['action'] != 'remove' else ''
    local_source = source if source and Path(source).is_dir() else None
    plan = {'values': values, 'registry_dir': directory, 'local_source': local_source,
            'title': title(values),
            'completion': (f'Prompt add-on {values["name"]!r} ' + ('removed from Library.' if values['action'] == 'remove' else 'saved in Library.')
                           if values['kind'] == 'prompt' else f'{values["kind"].capitalize()} {values["name"]!r} ' + ('unregistered.' if values['action'] == 'remove' else 'installed in Library.'))}
    key = secrets.token_hex(16)
    saved = {'id': key, 'kind': 'library', 'root': application.store.identity, 'name': JOB_NAME,
             'instance': application.store.identity, 'revision': revision, 'operation_digest': manager_jobs.digest(plan),
             'session': manager_jobs.session_identity(session), 'plan': plan, 'created': time.time()}
    application.store.put('reviews', key, saved)
    notes = (['Removes this registration from Library. Downloaded package snapshots are retained.'] if values['action'] == 'remove' else [
        'Fetches and validates the requested source on Apply. A local folder uses its current contents; a Git repository without a saved ref uses its current default branch. This review does not fetch or inspect new package files.',
        'A profile may also fetch a remote Git repository declared by its manifest. Manifest-selected host folders are not imported. Git uses your host sign-in.',
        'Packages are trusted build inputs. Factory does not run their code on the host.'])
    if values['kind'] == 'prompt':
        notes = ['Changes only this Library add-on. Existing sandbox copies, project files, saved chats and drafts are kept.']
    return {'id': key, 'title': plan['title'], 'values': values, 'notes': notes,
            'registry_dir': directory, 'before': prompts.get(values.get('key')) if values['kind'] == 'prompt' else None,
            'resolved_source': local_source if local_source != values['source'] else '',
            'kept': ['Existing sandbox prompt copies, project files, private homes, saved chats and drafts are kept.'] if values['kind'] == 'prompt' else ['Running sandboxes, applied package snapshots, project files, private homes and saved chats are kept.'],
            'confirmation': values['name'] if values['action'] == 'remove' else ''}


def checked(store, saved, job=None):
    plan = saved['plan']
    if (saved.get('kind') != 'library' or saved['root'] != store.identity or saved['instance'] != store.identity
            or saved['name'] != JOB_NAME or saved['operation_digest'] != manager_jobs.digest(plan)
            or plan['registry_dir'] != str(registry.root().resolve())):
        raise ValueError('This Library review no longer matches its Factory root, package registry or exact operation. Open Library and review again; no package was changed.')
    if job and any(job[field] != saved[field] for field in ('root', 'name', 'instance', 'revision', 'operation_digest')):
        raise ValueError('The Library worker no longer matches its admitted review. No package was changed.')
    if plan['values']['kind'] == 'aws':
        from . import manager_aws
        return manager_aws.checked(store, saved)
    if plan['values']['kind'] == 'skill':
        from . import manager_skills
        return manager_skills.checked(store, saved)
    is_prompt = plan['values']['kind'] == 'prompt'
    registrations = {} if is_prompt else registry.read_registry(registry.root())
    prompts = prompt_library.entries() if is_prompt else {}
    values = plan_values(plan['values'], registrations, prompts)
    if values != plan['values']:
        raise ValueError('The reviewed package source changed directory targets. Refresh Library and review the current folder before applying; no files were imported.')
    if plan['local_source'] is not None and registry.source_url(values['source']) != plan['local_source']:
        raise ValueError('The reviewed local source changed directory targets. Review its current resolved folder before applying; no files were imported.')
    if record_revision(values, registrations=registrations, prompts=prompts) != saved['revision']:
        if is_prompt:
            raise ValueError(f'Prompt add-on {values["name"]!r} changed after review. Review its current instructions before applying; no add-on was changed.')
        raise ValueError(f'The Library registration {values["name"]!r} changed after review. Refresh Library and review its current source; no package was changed.')
    return plan


def public(store, job):
    value = manager_lifecycle.public(store, job)
    from . import manager_skills
    try:
        if store.get('skill-discoveries', job['id']) is not None:
            manager_skills.result(store, job['id'])
            value['skill_discovery'] = job['id']
    except (ValueError, OSError):
        value['skill_discovery_error'] = 'The saved skill discovery could not be opened. Find its source again; the original record and job outcome are kept.'
    return value


def apply(application, body, session):
    if set(body) != {'review', 'invocation', 'confirmation'} or not isinstance(body['confirmation'], str):
        raise ValueError('Apply the exact Library review and invocation, including its removal confirmation.')
    identifier(body['review']); identifier(body['invocation'])
    fingerprint = manager_jobs.digest(body)
    old = manager_jobs.existing(application.store, body['review'], body['invocation'], fingerprint)
    if old:
        return public(application.store, application.store.get('jobs', old['id']))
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
        return public(application.store, application.store.get('jobs', job['id']))


def observe(store, job):
    if job['status'] in manager_jobs.TERMINAL:
        return public(store, job)
    try:
        with manager_lifecycle.claim(store, job['id']):
            job = store.get('jobs', job['id'])
            if job['status'] in manager_jobs.TERMINAL:
                return public(store, job)
            manager_jobs.publish(store, job['id'], {'status': 'uncertain', 'error':
                'The Library worker stopped without a confirmed result. Inspect the current registration and saved diagnostic before reviewing another action. No operation will be repeated automatically.',
                **({'steps': [{**step, 'status': 'uncertain'} if step['status'] == 'running' else step for step in job['steps']]}
                   if any(step['id'].startswith('aws-') for step in job.get('steps', [])) else {})},
                expected=('admitted', 'running'))
    except manager_lifecycle.operation_locks.LockBusy:
        pass
    return public(store, store.get('jobs', job['id']))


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
            if plan['values']['kind'] == 'aws':
                steps.extend({'id': 'aws-' + target['name'], 'label': 'Update AWS access · ' + target['name'], 'status': 'pending'} for target in plan['targets'])
            manager_jobs.publish(store, key, {'status': 'running', 'steps': steps})
            values = plan['values']
            completion = plan['completion']
            started = True
            if values['kind'] == 'aws':
                from . import manager_aws
                completion = manager_aws.execute(store, job, saved, plan, steps)
            elif values['kind'] == 'skill':
                from . import manager_skills
                completion = manager_skills.execute(store, job, saved, plan)
            elif values['kind'] == 'prompt':
                if values['action'] == 'remove':
                    prompt_library.remove(values['key'], expected=saved['revision'], expected_root=plan['registry_dir'])
                else:
                    prompt_library.save(values['name'], values['text'], values['key'] or None, expected=saved['revision'], expected_root=plan['registry_dir'])
            elif values['action'] == 'add':
                registry.add(values['kind'], values['name'], values['source'], values['ref'] or None,
                             subdir=values['subdir'] or '.', expected=saved['revision'], expected_source=plan['local_source'], expected_root=plan['registry_dir'])
            elif values['action'] == 'update':
                registry.update(values['kind'], values['name'], expected=saved['revision'], expected_source=plan['local_source'], expected_root=plan['registry_dir'])
            else:
                registry.remove(values['kind'], values['name'], expected=saved['revision'], expected_root=plan['registry_dir'])
            returned = True
            steps[0]['status'] = 'completed'
            manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps, 'completion': completion})
            return True
        except BaseException as error:
            uncertain = returned or isinstance(error, registry.RegistryUncertain) or any(step['status'] == 'uncertain' for step in steps)
            if started and not returned and not uncertain and not isinstance(error, (registry.RegistryChanged, prompt_library.InvalidPrompt)):
                try:
                    uncertain = record_revision(saved['plan']['values']) != saved['revision']
                    if saved['plan']['values']['kind'] == 'skill' and saved['plan']['values']['action'] == 'discover':
                        uncertain = store.get('skill-discoveries', key) is not None
                    if saved['plan']['values']['kind'] == 'aws' and saved['plan']['values']['action'] == 'save' and not saved['plan']['values']['key']:
                        from . import aws_access
                        uncertain = not isinstance(error, aws_access.InvalidSetting)
                    # A new add-on receives its ID inside the native save. An interrupted
                    # write may have committed even though this worker never got the ID.
                    if saved['plan']['values']['kind'] == 'prompt' and not saved['plan']['values']['key']:
                        uncertain = True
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

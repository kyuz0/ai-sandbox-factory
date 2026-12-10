"""Editable profile sources, frozen reviews and explicit application to a sandbox."""
import copy
import difflib
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

from . import profile_runtime, profile_services, profile_spec

PATH = '/opt/sandbox/profile'
EDIT = 'editable_profile'
PROFILE_LABEL = 'Container profile'
MAKE_EDITABLE = 'Create editable copy…'
EDITABLE_PROFILE = 'View editable copy…'
REVIEW_CHANGES = 'Review profile changes'
APPLY_CHANGES = 'Apply profile changes'
DESCRIPTION = 'Defines the main agent sandbox and its optional service containers.'
HELP = ('A container profile contains Dockerfiles, service definitions, skills and agent instructions. '
        'Services can also use existing images. Factory manages gateway and credential containers separately. '
        'Creating an editable copy keeps the original profile unchanged. Editing files does not change running containers; '
        'review and apply the changes in each sandbox you want to update.')

PURPOSE = (
    'Customize the profile only for needed persistent system software, profile services '
    '(such as a database), or user-requested environment maintenance. '
    'Keep ordinary project dependencies in the project. Once the environment works, leave it unchanged: '
    'a new task, session or day needs no profile change. Reuse an editable profile unless the user requests another fork.'
)



def information(config, state):
    """The same optional profile facts in terminal and browser controls."""
    profile = config.get('profile', {})
    rows = [('Applied profile hash', profile.get('digest', ''))]
    editable = config.get(EDIT)
    origin = profile.get('customized_from')
    if not origin and editable and editable.get('origin_name') and editable.get('origin_digest'):
        origin = {'name':editable['origin_name'], 'digest':editable['origin_digest']}
    if origin:
        rows += [('Copied from', origin['name']), ('Original profile hash', origin['digest'])]
    if profile_runtime.applied(state):
        rows.append(('Read-only profile and build files', profile_runtime.PATH))
    else:
        rows.append(('Profile files', 'Rebuild this sandbox to expose its applied profile and build files.'))
    return rows


def consequences(record, review=None):
    notes = []
    # The runtime may change while review runs or this screen is open.
    notes.append(f'If {record["name"]} is running, its agent work, terminals and browser processes stop when its main agent sandbox is replaced.')
    notes.append(f'If {record["name"]} is stopped, it stays stopped.')
    notes.append('Project files, private home, saved chats and sign-ins are kept.')
    affected = (review or {}).get('replaced_services', []) + (review or {}).get('removed_services', [])
    if affected:
        notes.append('These services stop during preparation: ' + ', '.join(affected) + '.')
        if review.get('replaced_services'):
            notes.append('Replaced services use copies of their data volumes. Only data stored in declared volumes survives replacement.')
        if review.get('removed_services'):
            notes.append('Removed service containers are deleted. Their data volumes are kept until you delete this sandbox.')
        if (review or {}).get('retained_volumes'):
            notes.append('Factory keeps the previous service data in Settings → Container profile → Saved service data…, where you can export or restore it.')
        notes.append('Factory does not perform application-specific data migrations.')
    else:
        notes.append('Existing profile services and their application data are kept.')
    notes.append('Packages installed manually in the container must be added to the Dockerfile to survive replacement.')
    return notes


def action_label(config):
    return EDITABLE_PROFILE if config.get(EDIT) else MAKE_EDITABLE


def completion_message(config, state):
    from . import browser_editor, sandbox
    import subprocess
    try:
        current = sandbox.inspect(config, sandbox.names(config)[0])
        if not current or not current['State']['Running']:
            return 'Profile changes applied. The sandbox is stopped.'
        if browser_editor.runtime(state):
            return 'Profile changes applied. Refresh the browser editor to use the new image and instructions.'
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return (f'Profile changes applied. Could not check the client connection: {error}. '
                'Check the container engine and refresh the sandbox list.')
    return 'Profile changes applied. Open the coding agent to use the new image and instructions.'


def action_path(config):
    return 'Settings → Container profile → ' + action_label(config)


def roots(config):
    return [(PATH, False)] if config.get(EDIT) else []


def mounts(config):
    if not config.get(EDIT):
        return []
    recursion = 'bind-nonrecursive' if config['engine'] == 'podman' else 'bind-recursive=disabled'
    return ['--mount', f'type=bind,src={config[EDIT]["path"]},dst={PATH},{recursion},rw']


def shared_source(original, config, state):
    """Attach the source folder only after an explicit copy choice."""
    if not original.get(EDIT):
        raise ValueError('The source sandbox has no editable profile folder to share. Choose another source or copy without sharing its profile folder.')
    value = copy.deepcopy(original[EDIT])
    value['path'] = str(_folder(value['path'], config, state))
    return value


def shared_with(config, state):
    from . import host_platform
    if not config.get(EDIT):
        return []
    folder = host_platform.comparison_path(config[EDIT]['path'])
    peers = []
    for file in Path(state).parent.glob('*/config.json'):
        if file.parent == Path(state):
            continue
        try:
            other = json.loads(file.read_text())
            source = other.get(EDIT, {}).get('path')
            if (other.get('name') == file.parent.name and source
                    and host_platform.comparison_path(source) == folder):
                peers.append(other['name'])
        except (OSError, ValueError, TypeError, AttributeError):
            continue  # An unrelated broken configuration must not block this review.
    return sorted(peers)


def guidance(config):
    agent = config.get('primary_agent', 'pi')
    if not config.get(EDIT):
        copied = ('This sandbox has an independent applied profile copy; no editable folder is attached. '
                  if config.get('profile', {}).get('customized_from') else '')
        return ('\n' + PURPOSE + '\n\n' + copied + f'The applied profile at {profile_runtime.PATH} is read-only. For a needed change, ask the user to choose '
                f'{action_path(config)} and create an editable copy outside the project. '
                'Attaching it replaces this container and stops this session; continue in a new one.\n')
    editable = config[EDIT]
    origin = (f'This editable profile was forked from {editable["origin_name"]!r}, '
              f'revision {editable["origin_digest"]}. ')
    return (f'\n## Edit this sandbox’s profile\n\n{PURPOSE}\n\nThe writable profile source is {PATH}, separate from /workspace. '
            + origin + f'The read-only build record at {profile_runtime.PATH} describes the current image. '
            'Source files survive restarts and image replacements. '
            'Editing the source does not change the running sandbox. Use the user’s existing authorization for profile maintenance; ask before expanding it. '
            'Other sandboxes can share this editable folder. Apply updates only this sandbox; Factory’s review lists peers.\n\n'
            'For packages, edit the top-level Dockerfile. For a new host, add its Dockerfile and a '
            'services entry in profile.json; describe its connections in profile.md. '
            f'Read {profile_runtime.AUTHORING} for the format and examples. '
            f'Validate with `python3 -I - {PATH} --agent {agent} < {profile_runtime.PATH}/authoring/validate.py`. '
            'Fix reported files or fields and validate again. Static checks do not build images or test startup.\n\n'
            f'Tell the user what changed and direct them to {action_path(config)} → Review profile changes… → Apply profile changes. '
            'Then resume your saved conversation. '
            'Factory builds before replacement. Replacement stops running agent work and terminals, and keeps project files, '
            'home, chats and sign-ins. Apply can add, replace or remove services. Affected services stop during preparation; '
            'replacements use copies of their data volumes. Factory keeps the previous data from replaced or removed services '
            'under Settings → Container profile → Saved service data… for export or restore. '
            'Factory does not perform application-specific data migrations. '
            'Never claim an edit is installed until Apply succeeds.\n\n'
            'If undecided, ask whether to track this folder with Git, whether commits stay local or are pushed, '
            'and whether that is one-time or ongoing. '
            'With authorization, initialize a separate repository here, commit approved changes and push to the supplied origin. '
            'Follow standing maintenance instructions without asking again. '
            'For SSH origins, use the SSH & Git connector; never copy its private keys. If access is missing, ask for '
            'Settings → Connectors → SSH & Git and required Network destinations. '
            'Record tracking and ongoing maintenance instructions in profile.md so future sessions receive them after Apply. '
            'When resuming profile maintenance, inspect this folder’s Git status, log and remotes, preserve uncommitted edits, '
            'and read editable profile.md for choices saved since the last Apply. Unapplied profile changes remain proposals. '
            'Do not revert another agent’s edits.\n')


def source(config, state):
    value = profile_runtime.applied(state)
    return Path(value['path']) / 'profile' if value and value.get('path') else Path(config['profile']['path'])


def _folder(path, config, state, *, allow_new=False):
    from . import folders, host_platform, primary_workspace
    path = host_platform.local_path(str(path)).expanduser().resolve()
    if not allow_new and not path.is_dir():
        raise ValueError(f'Profile folder {path} is missing or is not a directory. '
                         'Restore it at this saved location, then retry. The sandbox keeps its applied profile and private state.')
    folders.validate([{'source': str(path), 'name': 'profile', 'read_only': False}],
                     config['workspace'], Path(state).parent, private_paths=[config.get('pi_config')], allow_new=allow_new)
    if any(folders.overlaps(path, row['source']) for row in config.get('extra_folders', [])):
        raise ValueError(f'Profile folder {path} overlaps an additional project folder. Choose a separate profile folder.')
    primary_workspace.validate_mounts({**config, 'extra_folders': [{'source': str(path)}]}, Path(state).parent)
    return path


def _profile(path, original):
    from . import sandbox
    path = Path(path)
    metadata = profile_spec.validate(path, original.get('primary_agent', 'pi'))
    value = {key: content for key, content in original['profile'].items()
             if key not in ('git_source', 'source_commit', 'services', 'defaults', 'agents', 'registry_name',
                            'portable_files', 'imported_setup', 'import_origin')}
    value.update(name=metadata['name'], description=metadata.get('description', ''),
                 path=str(path), digest=sandbox.tree_digest(path))
    # A customized snapshot must never silently follow the original Library entry.
    value['customized_from'] = original['profile'].get('customized_from') or {
        'name': original['profile']['name'], 'digest': original['profile']['digest']}
    for key in ('agents', 'defaults'):
        if key in metadata:
            value[key] = metadata[key]
    services = profile_spec.services(metadata, path)
    if services:
        value['services'] = services
    return value


def freeze(config, state):
    """Copy working-tree bytes without following links or consulting Git HEAD."""
    from . import sandbox
    folder = _folder(config[EDIT]['path'], config, state)
    _profile(folder, config)
    first = sandbox.build_context_digest(folder)
    with tempfile.TemporaryDirectory(prefix='.profile-review-', dir=state) as temporary:
        copied = Path(temporary) / 'profile'
        shutil.copytree(folder, copied, symlinks=True, ignore=shutil.ignore_patterns('.git', '__pycache__'))
        value = _profile(copied, config)
        if sandbox.build_context_digest(copied) != first or sandbox.build_context_digest(folder) != first:
            raise ValueError(f'Profile files in {folder} changed while preparing the review. Finish the edit and choose Review changes again.')
        destination = sandbox.snapshot_destination(copied, Path(state) / 'profiles', value['digest'])
        if destination.exists() and sandbox.build_context_digest(destination) != first:
            # Older layout-based snapshot names omit the root directory mode.
            destination = destination.with_name(value['digest'] + '-' + first)
        sandbox.publish_snapshot(copied, destination)
        if sandbox.build_context_digest(destination) != first:
            raise ValueError('The frozen profile differs from the reviewed build inputs. Review the editable folder again.')
        value['path'] = str(destination)
    return value


def differences(before, after):
    def files(root):
        return {str(path.relative_to(root)): path for path in root.rglob('*')
                if path.is_file() and not any(p in ('.git', '__pycache__') for p in path.relative_to(root).parts)}
    old, new = files(Path(before)), files(Path(after))
    changes, patches = [], []
    for name in sorted(old.keys() | new.keys()):
        a = old[name].read_bytes() if name in old else b''
        b = new[name].read_bytes() if name in new else b''
        if name in old and name in new and a == b:
            mode_change = old[name].stat().st_mode ^ new[name].stat().st_mode
            if mode_change & 0o7000:
                changes.append(f'File permissions changed: {name}')
            elif mode_change & 0o111:
                changes.append(f'Executable permissions changed: {name}')
            continue
        kind = 'Added' if name not in old else 'Removed' if name not in new else 'Changed'
        changes.append(f'{kind}: {name}')
        try:
            patches.extend(difflib.unified_diff(a.decode('utf-8').splitlines(True), b.decode('utf-8').splitlines(True),
                           fromfile='applied/' + name if name in old else '/dev/null',
                           tofile='edited/' + name if name in new else '/dev/null'))
        except UnicodeError:
            patches.append(f'{kind} binary file: {name}\n')
    from . import sandbox
    before_dirs, after_dirs = [{name: mode for name, directory, mode in sandbox.snapshot_layout(Path(root), executable_bits_only=True)
                                if directory} for root in (before, after)]
    for name in sorted(before_dirs.keys() | after_dirs.keys()):
        if name not in before_dirs:
            changes.append(f'Added directory: {name}')
        elif name not in after_dirs:
            changes.append(f'Removed directory: {name}')
        elif before_dirs[name] != after_dirs[name]:
            changes.append(f'Directory permissions changed: {name}')
    if (Path(before).stat().st_mode ^ Path(after).stat().st_mode) & 0o7111:
        changes.append('Directory permissions changed: .')
    return changes, ''.join(patches)


def review(config, state):
    from . import sandbox
    if not config.get(EDIT):
        raise ValueError(f'This sandbox has no editable profile. Choose {action_path(config)} to create a copy first.')
    value = freeze(config, state)
    updated = dict(config, profile=value)
    profile_services.validate(updated)
    profile_services.validate_update(config, updated, allow_service_changes=True)
    changes, diff = differences(config['profile']['path'], value['path'])
    base_build = sandbox.build_context_digest(config['profile']['path'])
    proposed_build = sandbox.build_context_digest(value['path'])
    if base_build != proposed_build and not changes:
        changes.append('Profile build inputs changed.')
    revision = hashlib.sha256(json.dumps([base_build, proposed_build]).encode()).hexdigest()[:16]
    result = {'revision': revision, 'base': config['profile']['digest'], 'profile': value,
              'base_build': base_build, 'proposed_build': proposed_build,
              'folder': config[EDIT]['path'], 'changes': changes, 'diff': diff,
              **profile_services.changes(config, updated),
              'shared_with': shared_with(config, state)}
    result['retained_volumes'] = sorted({profile_services.data_volume(config, name, volume)
        for name in result['replaced_services'] + result['removed_services']
        for volume in profile_services.selected(config)[name]['volumes']})
    sandbox.write_json(Path(state) / 'profile-reviews' / (revision + '.json'), result)
    return result


def _cancelled(gate):
    return gate is not None and Path(gate).exists()


def _copy_source(source, destination):
    from . import host_platform
    if not (host_platform.is_wsl() and host_platform.windows_drive(destination)):
        shutil.copytree(source, destination, symlinks=True,
                        ignore=shutil.ignore_patterns('.git', '__pycache__'))
        return
    # DrvFS without metadata supports file contents but can reject copystat.
    # Validation already requires regular files. Keep Windows ACLs and modes
    # under host control instead of changing them to Linux snapshot metadata.
    destination.mkdir()
    for path in sorted(Path(source).rglob('*')):
        relative = path.relative_to(source)
        if any(part in ('.git', '__pycache__') for part in relative.parts):
            continue
        target = destination / relative
        if path.is_dir():
            target.mkdir(exist_ok=True)
        else:
            shutil.copyfile(path, target)


def fork_destination(config, state, destination, *, reviewed=False):
    from . import host_platform
    if config.get(EDIT):
        raise ValueError(f'This sandbox already has an editable profile at {config[EDIT]["path"]}. Choose Review changes to apply edits.')
    state = Path(state)
    proposed = host_platform.local_path(destination)
    destination = proposed.resolve()
    if reviewed and destination != proposed:
        raise ValueError('The editable profile destination changed after review. Choose the current folder and review it again.')
    pending = state / 'editable-profile-pending.json'
    previous = json.loads(pending.read_text()) if pending.exists() else {}
    retry = previous.get('path') == str(destination) and previous.get('base') == config['profile']['digest']
    if destination.exists():
        if not destination.is_dir() or (any(destination.iterdir()) and not retry):
            raise ValueError(f'Cannot create editable profile at {destination}: the destination is not an empty folder. Choose a new or empty folder; existing files were not changed.')
    try:
        _folder(destination, config, state, allow_new=True)
    except ValueError as error:
        raise ValueError(f'Cannot use {destination} for the editable profile: {error} Choose a separate profile folder.') from error
    return destination, retry


def prepare_fork(config, state, destination, *, reviewed=False):
    """Create the editable copy without replacing or saving the live sandbox."""
    from . import sandbox
    state = Path(state)
    destination, retry = fork_destination(config, state, destination, reviewed=reviewed)
    pending = state / 'editable-profile-pending.json'
    created = False
    if not destination.exists():
        destination.mkdir(parents=True)
        created = True
    try:
        _folder(destination, config, state)
        if not retry:
            profile_spec.validate(source(config, state), config.get('primary_agent', 'pi'))
            actual = sandbox.tree_digest(source(config, state))
            if actual != config['profile']['digest']:
                raise ValueError(f'Cannot copy the applied profile: its recorded files have revision {actual}, '
                                 f'but the saved sandbox expects {config["profile"]["digest"]}. Rebuild the saved profile before creating an editable copy.')
            with tempfile.TemporaryDirectory(prefix='.profile-fork-', dir=destination.parent) as temporary:
                staged = Path(temporary) / 'profile'
                _copy_source(source(config, state), staged)
                profile_spec.validate(staged, config.get('primary_agent', 'pi'))
                # Directory rename may replace an empty directory, never one
                # another process populated while the copy was prepared.
                staged.rename(destination)
            sandbox.write_json(pending, {'path': str(destination), 'base': config['profile']['digest']})
        profile_spec.validate(destination, config.get('primary_agent', 'pi'))
    except Exception:
        if created and not any(destination.iterdir()):
            destination.rmdir()
        raise
    updated = copy.deepcopy(config)
    updated[EDIT] = {'path': str(destination), 'origin_name': config['profile']['name'],
                     'origin_digest': config['profile']['digest']}
    return updated, pending, destination


def fork(config, state, destination, gate=None):
    from . import sandbox, profile_replacement, updating
    state = Path(state)
    updated, pending, destination = prepare_fork(config, state, destination)
    with sandbox.image_graph(updated):
        pointer = state / 'profile-runtime/applied.json'
        previous = pointer.read_bytes() if pointer.exists() else None
        try:
            profile_runtime.ensure_cached(updated, state)
        finally:
            if previous is None:
                pointer.unlink(missing_ok=True)
            else:
                pointer.write_bytes(previous)
        if _cancelled(gate) or not updating.begin_apply(gate):
            print(f'Profile attachment cancelled. The editable copy remains at {destination}; the sandbox is unchanged.', flush=True)
            return
        with profile_replacement.prepared_services(config, updated, state):
            profile_replacement.apply(config, updated, state, retain_previous=True)
    pending.unlink(missing_ok=True)
    print(f'Profile folder ready at {destination}. The coding agent can edit {PATH}.', flush=True)


def prepare_apply(config, state, revision):
    """Revalidate the reviewed profile without building or changing live services."""
    from . import sandbox
    if not re.fullmatch(r'[a-f0-9]{16}', revision):
        raise ValueError(f'Unknown profile review {revision!r}. Choose Review changes again.')
    file = Path(state) / 'profile-reviews' / (revision + '.json')
    if not file.is_file():
        raise ValueError(f'Profile review {revision} is missing. Choose Review changes again.')
    reviewed = json.loads(file.read_text())
    if 'proposed_build' not in reviewed:
        raise ValueError(f'Profile review {revision} predates executable-permission checks. Choose Review changes again before applying.')
    if (not config.get(EDIT) or reviewed['base'] != config['profile']['digest']
            or reviewed['base_build'] != sandbox.build_context_digest(config['profile']['path'])
            or reviewed['folder'] != config[EDIT]['path']):
        raise ValueError('The sandbox’s applied profile or editable folder changed after this review. Choose Review changes again.')
    profile = _profile(config[EDIT]['path'], config)
    if sandbox.build_context_digest(profile['path']) != reviewed['proposed_build']:
        raise ValueError(f'Files in {config[EDIT]["path"]} changed after review {revision}. Choose Review changes again before applying.')
    updated = copy.deepcopy(config)
    updated['profile'] = reviewed['profile']
    if sandbox.build_context_digest(updated['profile']['path']) != reviewed['proposed_build']:
        raise ValueError(f'Saved profile review {revision} was modified. Choose Review changes again.')
    profile_services.validate(updated)
    profile_services.validate_update(config, updated, allow_service_changes=True)
    return updated, reviewed


def apply(config, state, revision, gate=None):
    from . import sandbox, profile_replacement, updating
    from .job_progress import Progress
    updated, reviewed = prepare_apply(config, state, revision)
    if reviewed['base_build'] == reviewed['proposed_build']:
        print('The edited profile already matches the applied revision; no containers changed.', flush=True)
        return
    progress = Progress(['Build profile images', 'Prepare profile services', 'Apply profile changes'])
    with sandbox.image_graph(updated):
        with progress.stage('Build profile images'):
            with sandbox.cancellable_build(lambda: _cancelled(gate)):
                sandbox.build(updated, state)
        if _cancelled(gate):
            raise updating.UpdateCancelled()
        with profile_replacement.prepared_services(config, updated, state, cancelled=lambda: _cancelled(gate),
                                                   defer_preparation=True) as prepare:
            with progress.stage('Prepare profile services'):
                prepare()
                profile_runtime.select(updated, state)
                profile_services.up(updated, state)
                profile_services.ready(updated, state, check_ssh=False, cancelled=lambda: _cancelled(gate))
            if not updating.begin_apply(gate):
                raise updating.UpdateCancelled()
            with progress.stage('Apply profile changes'):
                profile_replacement.apply(config, updated, state, allow_service_changes=True, retain_previous=True)
    print(completion_message(updated, state), flush=True)
    retained = set(updated.get('profile_service_retained_volumes', [])) - set(config.get('profile_service_retained_volumes', []))
    if retained:
        from . import service_data
        previous_ids = {row['id'] for row in service_data.entries(config)}
        for row in service_data.entries(updated):
            if row['id'] not in previous_ids:
                print(f'Saved service data: {row["service"]} · {row["time"]} · {row["reason"]}', flush=True)
        print('Find the service, date and profile version in Settings → Container profile → Saved service data… You can export or restore the saved data there.', flush=True)

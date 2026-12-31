"""Offline update plans for the Factory software actually applied to a sandbox."""
import copy
import hashlib
import json
import re
import subprocess
from pathlib import Path
from .sandbox_options import MAIN_AGENT_SANDBOX

BUILTINS = ('base', 'developer-postgres', 'deep-research', 'local-knowledge')
HELPERS = frozenset({'gateway', 'inference', 'ssh', 'aws', 'connector', 'advisor'})
LABELS = {'workspace': MAIN_AGENT_SANDBOX, 'gateway': 'Network gateways',
          'ssh': 'SSH & Git', 'inference': 'Model connections', 'aws': 'AWS',
          'advisor': 'Advisors', 'connector': 'Service connectors',
          'pi-common': 'Pi tools', 'pi-stock': 'Pi tools', 'native-common': 'Agent tools',
          'controller-codex': 'Codex', 'controller-claude': 'Claude Code',
          'controller-agy': 'Antigravity'}
STATUS = {'available': 'Available', 'current': '', 'custom': 'Custom profile', 'unknown': 'Cannot compare'}


def labels(plan):
    return ', '.join(dict.fromkeys(item['label'] + (f" × {item['count']}" if item.get('count', 1) > 1 else '')
                                   for item in plan['changes']))


def image_id(value):
    """Docker and Podman can spell the same content ID with or without sha256:."""
    if isinstance(value, str) and re.fullmatch(r'(sha256:)?[a-f0-9]{64}', value):
        return value.removeprefix('sha256:')
    return value


def workspace_layers(config, *, stock):
    """Fingerprint only Factory layers consumed by this workspace variant."""
    from . import image_sources, model_providers, primary_workspace, sandbox
    from .sandbox_options import options
    layers = {}
    files = {}
    if primary_workspace.uses_inference(primary_workspace.agent(config)):
        layers['common'] = config['common']['digest']
        agent = primary_workspace.agent(config)
        if agent in ('hermes', 'opencode'):
            layers[agent] = sandbox.agent_layer_digest(agent)
        if stock:
            # The stock artifact already fingerprints its provider and AWS layers.
            return layers
        if 'model_providers' in config:
            files['providers'] = [sandbox.ROOT / 'providers/provider-runner.mjs',
                                  sandbox.ROOT / 'providers/provider-lock.mjs', Path(model_providers.__file__)]
    else:
        common = Path(config['common']['path'])
        files['cli-tools'] = [common / 'cli-tools']
        if options(config.get('options'))['browser']:
            files['browser'] = [common / 'browser', common / 'security']
    if config.get('aws_access'):
        files['aws'] = [sandbox.ROOT / 'containers/aws-access/client']
    for name, paths in files.items():
        inputs = [image_sources._files(path, executable_bits_only=True) for path in paths]
        layers[name] = hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
    return layers


def imported_lineage(profile, installed_version):
    """Classify declared origin without treating it as a verified historical release."""
    from packaging.version import InvalidVersion, Version
    from . import frozen_inputs, sandbox
    origin = profile.get('import_origin')
    if not origin:
        return None
    name = origin['name']
    if name not in BUILTINS or not (sandbox.ROOT / 'profiles' / name).is_dir():
        return 'custom'
    if frozen_inputs.matches_installed(profile, name):
        return 'current'
    try:
        source, installed = Version(origin['factory_version']), Version(installed_version)
    except InvalidVersion:
        return 'different'
    if '0.0.0+source' in (str(source), str(installed)):
        return 'different'
    if source < installed or (source == installed and not origin['matched_installed']):
        return 'available'
    return 'different'


def builtin(config):
    """A user folder named 'base' is still a custom profile."""
    profile = config.get('profile') or {}
    if config.get('editable_profile') or profile.get('customized_from'):
        return None
    identifier = (profile.get('import_origin') or {}).get('name') or profile.get('factory_profile') or profile.get('registry_name')
    return identifier if identifier in BUILTINS else None


def runtime_roles(config):
    from . import sandbox, sandbox_advisors, sandbox_ssh, inference, aws_access, primary_agents, profile_services
    from .connectors.runtime import worker_name
    roles = {'workspace': {sandbox.names(config)[0]}}
    gateways = set()
    if sandbox.needs_gateway(config):
        gateways.add(sandbox.names(config)[1])
    if sandbox_advisors.enabled(config):
        worker, gateway, *_ = sandbox_advisors.names(config)
        roles['advisor'] = {worker}
        gateways.add(gateway)
    if primary_agents.enabled(config):
        worker, gateway, *_ = primary_agents.names(config)
        roles['controller-' + primary_agents.agent(config)] = {worker}
        gateways.add(gateway)
    if profile_services.selected(config):
        gateways.update({profile_services.prefix(config) + '-gateway', profile_services.prefix(config) + '-proxy'})
    if gateways:
        roles['gateway'] = gateways
    if sandbox_ssh.enabled(config):
        roles['ssh'] = {sandbox_ssh.names(config)[0]}
    if inference.enabled(config):
        roles['inference'] = {inference.names(config)[0]}
    if config.get('aws_access'):
        roles['aws'] = {aws_access.worker_name(config)}
    if config.get('connector_ids') or config.get('repositories'):
        from . import repository_access
        roles['connector'] = {worker_name(config, identifier) for identifier in (config.get('connector_ids') or [])}
        if config.get('repositories'):
            roles['connector'].add(repository_access.names(config)[0])
    return roles


def _receipt(state):
    path = Path(state) / 'container-updates/applied.json'
    if not path.exists():
        return {}
    value = json.loads(path.read_text())
    if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('roles'), dict):
        raise ValueError(f'Cannot read applied container versions at {path}. Rebuild this sandbox to record its versions.')
    for role, item in value['roles'].items():
        if not isinstance(item, dict):
            raise ValueError(f'Cannot read the {role} applied version at {path}: expected an image record. Rebuild this sandbox to record its versions.')
    return value['roles']


def _artifacts(rows, source):
    if not isinstance(rows, list) or any(not isinstance(item, dict) or not isinstance(item.get('role'), str) for item in rows):
        raise ValueError(f'Cannot read image versions in {source}: expected a list of image records with role names. Rebuild this sandbox to record its versions.')
    return {item['role']: item for item in rows}


def _live(config, roles, current=None):
    from . import sandbox
    return {name: (current.get(name) if current is not None else sandbox.inspect(config, name))
            for names in roles.values() for name in names}


def role_artifacts(role, names, live, previous, baseline):
    """Resolve each consumer from its creation labels or a receipt for its exact container."""
    from . import image_sources
    # Only a wholly unlabelled legacy role without a receipt can use the
    # original workspace build as its baseline. A new peer can be a later build.
    if previous:
        baseline = None
    result = {}
    for name in names:
        info = live.get(name) or {}
        labels = info.get('Config', {}).get('Labels') or {}
        if any(key.startswith(image_sources.CONTAINER_LABEL) for key in labels):
            baseline = None
        result[name] = image_sources.label_artifact(info, role)
    previous = previous or {}
    identities = previous.get('containers')
    for name, artifact in result.items():
        info = live.get(name)
        if artifact or not info:
            continue
        old = identities.get(name) if isinstance(identities, dict) else None
        if (isinstance(old, dict) and old.get('id') and old['id'] == info.get('Id')
                and image_id(old.get('image')) == image_id(info.get('Image'))):
            artifact = {key: value for key, value in previous.items() if key != 'containers'}
        else:
            artifact = baseline
        if artifact and image_id(artifact.get('image_id')) == image_id(info.get('Image')):
            result[name] = artifact
    return result


def record_applied(config, state, *, roles_updated=()):
    """Publish only identities verified against the actual containers after readiness."""
    from . import profile_runtime, sandbox
    helpers_only = bool(roles_updated) and set(roles_updated) <= HELPERS
    if not config.get('profile') or not config.get('common'):
        return
    roles = runtime_roles(config)
    repair = None
    try:
        saved = _receipt(state)
    except ValueError as error:
        # This is derived evidence, not configuration or credentials. A rebuild
        # must be able to repair malformed evidence instead of failing forever.
        repair, saved = str(error), {}
    if helpers_only:
        roles = {key: value for key, value in roles.items() if key in roles_updated}
        applied = {}
    else:
        applied = profile_runtime.applied(state) or {}
    artifacts = _artifacts(config.get('image_artifacts') or [], 'the prepared build')
    live = _live(config, roles)
    mounted_artifacts = _artifacts(applied.get('image_artifacts') or [], 'the applied build')
    for role, names in roles.items():
        containers = {name: {'id': live[name]['Id'], 'image': live[name]['Image']}
                      for name in names if live.get(name)}
        if len(containers) != len(names):
            continue
        if role == 'workspace':
            if {image_id(item['image']) for item in containers.values()} != {image_id(applied.get('image_id'))}:
                continue
            saved[role] = {'containers': containers, 'image_id': applied['image_id'],
                           'common_digest': applied.get('common_inputs_digest'),
                           'workspace_layers': applied.get('workspace_layers'),
                           'profile_id': applied.get('factory_profile'),
                           'builtin_digest': applied.get('factory_profile_digest'),
                           'artifacts': applied.get('image_artifacts', [])}
        else:
            prepared = artifacts.get(role)
            if role in roles_updated:
                previous, baseline = None, prepared
            else:
                previous = saved.get(role)
                baseline = prepared if prepared == mounted_artifacts.get(role) else None
            versions = list(role_artifacts(role, names, live, previous, baseline).values())
            if versions and versions[0] and all(version == versions[0] for version in versions):
                saved[role] = {**versions[0], 'containers': containers}
    sandbox.write_json(Path(state) / 'container-updates/applied.json', {'version': 1, 'roles': saved})
    if repair:
        print(f'Repaired the applied container version record at {Path(state) / "container-updates/applied.json"}.', flush=True)


def _target(config, identifier):
    from . import sandbox
    target = copy.deepcopy(config)
    target['common'] = sandbox.common_profile()
    target['profile'] = sandbox.load_profile(identifier)
    return target


def target_config(config, state, reviewed):
    """Snapshot installed recipes only when an approved plan is being executed."""
    from . import sandbox
    if not reviewed['workspace']:
        return copy.deepcopy(config)
    target = _target(config, reviewed['profile_id'])
    target['common'] = sandbox.snapshot_profile(target['common'], Path(state))
    if reviewed.get('profile_update', True):
        target['profile'] = sandbox.snapshot_profile(target['profile'], Path(state))
    else:
        target['profile'] = copy.deepcopy(config['profile'])
    return target


def _mounted_build(main):
    from . import profile_runtime
    mounted = next((m.get('Source') for m in ((main or {}).get('Mounts') or [])
                    if m.get('Destination') == profile_runtime.PATH), None)
    if not mounted:
        return {}
    applied = json.loads((Path(mounted) / 'build.json').read_text())
    if not isinstance(applied, dict):
        raise ValueError(f'Cannot read {Path(mounted) / "build.json"}: expected an applied build record')
    return applied


def plan(config, state, *, current=None, cache=None, scope='sandbox'):
    """No downloads, builds, snapshot writes or custom Dockerfile inspection."""
    from . import image_sources, profile_services, sandbox, updates
    if scope not in ('sandbox', 'factory'):
        raise ValueError('Choose sandbox or factory scope.')
    identifier = builtin(config)
    lineage = None
    result = dict(status='current', profile_id=identifier, scope=scope,
                  roles=[], workspace=False, profile_services=False, profile_update=False, changes=[])
    try:
        if scope == 'sandbox' and identifier and config['profile'].get('import_origin'):
            lineage = imported_lineage(config['profile'], updates.installed_version())
            if lineage == 'custom':
                identifier = result['profile_id'] = None
        helpers_only = scope == 'factory' or identifier is None
        if helpers_only:
            result['scope'] = 'factory'
            result['notice'] = 'Only Factory-managed containers are checked. The workspace and profile services stay unchanged.'
            if identifier is None:
                result['notice'] += ' You maintain the custom profile and its services.'
            if lineage == 'custom':
                result['notice'] += ' The imported starter is unavailable. Its saved profile remains available for rebuild.'
            if cache is None:
                cache = {}
            if 'common' not in cache:
                cache['common'] = sandbox.common_profile()
            target = {**config, 'common': cache['common']}
        elif cache is None:
            target = _target(config, identifier)
        else:
            if 'common' not in cache:
                cache['common'] = sandbox.common_profile()
            profiles = cache.setdefault('profiles', {})
            if identifier not in profiles:
                profiles[identifier] = sandbox.load_profile(identifier)
            target = {**config, 'common': cache['common'], 'profile': profiles[identifier]}
        if lineage == 'different':
            target['profile'] = config['profile']
        roles = runtime_roles(config)
        name = next(iter(roles['workspace']))
        if helpers_only:
            roles = {k: v for k, v in roles.items() if k in HELPERS}
        live = _live(config, roles, current)
        saved = _receipt(state)
        applied, artifacts = {}, {}
        changed = set()
        targets = {}
        missing = []
        missing_peer = False
        if helpers_only:
            live.update(_live(config, {'workspace': {name}}, current))
        main = live.get(name)
        running = ((main or {}).get('State') or {}).get('Running')
        result['state'] = ('running' if running else 'stopped') if running is not None else 'unknown'
        # The workspace mount is only a fallback for legacy unlabelled helpers.
        legacy = helpers_only and any(
            role not in saved and any(live[n] and not image_sources.label_artifact(live[n], role) for n in names)
            for role, names in roles.items())
        if not helpers_only or legacy:
            try:
                applied = _mounted_build(main)
                if main and image_id(applied.get('image_id')) == image_id(main.get('Image')):
                    artifacts = _artifacts(applied.get('image_artifacts') or [], 'the applied build')
                elif not helpers_only:
                    missing.append('the main agent sandbox’s applied build record')
            except (ValueError, OSError, TypeError):
                if not helpers_only:
                    raise
        if not helpers_only and not missing:
            old_profile = applied.get('factory_profile_digest')
            old_layers = applied.get('workspace_layers')
            needed = workspace_layers(target, stock='pi-stock' in artifacts)
            recorded = old_layers if isinstance(old_layers, dict) else {}
            if old_profile is None or any(not isinstance(recorded.get(name), str) for name in needed):
                missing.append('the main agent sandbox’s Factory source versions')
            if any(isinstance(recorded.get(name), str) and recorded[name] != digest for name, digest in needed.items()):
                changed.add('workspace')
            if lineage == 'available' or (lineage != 'different' and old_profile is not None
                                          and old_profile != target['profile']['factory_profile_digest']):
                result['profile_update'] = True
                changed.add('workspace')
                service_changes = profile_services.changes(config, target)
                result['profile_services'] = any(service_changes.values())
                result['service_changes'] = service_changes
            targets['workspace'] = [target['profile']['factory_profile_digest'], needed]
        catalog = image_sources.index() if image_sources.mode(config) == 'prebuilt' else {}
        prepared = _artifacts(config.get('image_artifacts') or [], 'the prepared build')
        compare = set(roles) - {'workspace'}
        if not helpers_only:
            compare |= set(artifacts) & {'pi-stock', 'pi-common', 'native-common'}
        for role in sorted(compare):
            baseline = artifacts.get(role)
            if role in roles:
                absent = sorted(n for n in roles[role] if not live.get(n))
                if role in HELPERS and absent:
                    missing_peer = True
                    missing.append(LABELS[role] + ' (missing ' + ', '.join(absent) + ')')
                    continue
                candidate = prepared.get(role)
                if (baseline and candidate and image_id(candidate.get('image_id')) == image_id(baseline.get('image_id'))
                        and candidate != baseline):
                    # The same image bytes have two known recipes. Only a
                    # container label or an identity-bound receipt resolves it.
                    baseline = None
                versions = role_artifacts(role, roles[role], live, saved.get(role), baseline).values()
            else:
                versions = [baseline]  # The workspace mount identifies the base it consumed.
            known = [version for version in versions if version and version.get('recipe')]
            if len(known) != len(versions):
                missing.append(LABELS[role] + ' applied version')
            if not known:
                continue
            key = (role, config['uid'], config['gid'])
            recipes = cache.setdefault('recipes', {}) if cache is not None else {}
            if key not in recipes:
                recipes[key] = image_sources.recipe(target, role)
            recipe = recipes[key]
            candidates = catalog.get(recipe, {})
            if not isinstance(candidates, dict):
                raise ValueError(f'The tested {role} image list at {image_sources.INDEX} must map platforms to digest references. Reinstall Factory or select Build images locally')
            platforms = {}
            for old in known:
                if old['recipe'] != recipe:
                    changed.add(role)
                platform = old.get('platform')
                if not platform:
                    message = LABELS[role] + ' build platform'
                    if old.get('source', 'prebuilt') == 'prebuilt' and message not in missing:
                        missing.append(message)
                    continue
                target_ref = candidates.get(platform)
                if target_ref is not None and (not isinstance(target_ref, str) or not re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}', target_ref)):
                    raise ValueError(f'The tested {role} image for {platform} has an invalid digest reference {target_ref!r}. Reinstall Factory or select Build images locally')
                platforms[platform] = target_ref
                if old.get('source', 'prebuilt') == 'prebuilt' and target_ref and target_ref != old.get('reference'):
                    changed.add(role)
            targets[role] = [recipe, platforms]
        result['roles'] = sorted(changed)
        result['workspace'] = bool(changed & {'workspace', 'pi-stock', 'pi-common', 'native-common',
                                            'controller-codex', 'controller-claude', 'controller-agy'})
        result['changes'] = [{'role': role, 'label': LABELS[role], 'count': len(roles.get(role, ())) or 1,
                              'members': sorted(roles.get(role, ()))}
                             for role in sorted(changed)]
        if result['workspace'] and lineage is None:
            result['profile_update'] = True
            service_changes = profile_services.changes(config, target)
            result.update(profile_services=any(service_changes.values()), service_changes=service_changes)
        result['effects'] = ([
            'Running work in the main agent sandbox stops after preparation. Workspace files, saved chats and sign-ins are kept.',
            'Packages installed directly in the container must be installed again.',
        ] if result['workspace'] else ['Only the listed Factory helper containers restart.']) if changed else []
        if result['profile_services']:
            result['effects'].append('Changed profile services restart. Factory keeps their previous data under Saved service data.')
        if helpers_only:
            # A helper can be running even when its workspace is stopped.
            active = {role for role in changed if any(
                (live[n].get('State') or {}).get('Running') is not False for n in roles[role])}
            result['effects'] = []
            if 'gateway' in active:
                result['effects'].append('Network requests may be interrupted.')
            if 'inference' in active:
                result['effects'].append('Model requests may be interrupted.')
            if active - {'gateway', 'inference', 'ssh'}:
                result['effects'].append('Running Factory services in this update will restart.')
        else:
            active = changed
        if 'ssh' in active:
            result['effects'].append('SSH and Git keys must be unlocked again after the update.')
        # Incomplete evidence never silently turns into a claim that everything is current.
        result['unknown'] = missing
        result['status'] = 'available' if changed else 'unknown' if missing else 'current'
        if lineage == 'different' and not changed and not missing:
            result.update(status='unknown', reason='The imported software differs from the installed starter. Factory cannot establish which version is newer. The sandbox keeps its imported software.')
        if missing:
            if not main:
                next_step = 'Start this sandbox to record its applied versions.'
            elif missing_peer:
                next_step = 'Check sandbox health and restore missing containers, then review again.'
            else:
                next_step = 'Rebuild this sandbox to record its applied versions.'
            result['reason'] = 'Cannot compare ' + ', '.join(missing) + '. ' + next_step
        if helpers_only:
            if not changed and not missing:
                result['reason'] = ('Factory-managed containers are up to date.' if roles else
                                    'This sandbox uses no independently updatable Factory containers.')
                if identifier is None:
                    result['status'] = 'custom'
            if not changed:
                return result
        evidence = {'scope': result['scope'], 'changes': result['changes'],
                    'effects': result['effects'], 'source': image_sources.mode(config),
                    'running': {n: ((v or {}).get('State') or {}).get('Running') for n, v in live.items()},
                    'applied': applied, 'receipts': saved, 'live': {n: [v.get('Id'), v.get('Image')] if v else None for n, v in live.items()},
                    'targets': targets, 'roles': result['roles'], 'profile_id': identifier,
                    'lineage': lineage, 'profile_update': result['profile_update']}
        result['revision'] = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        result.update(status='unknown', reason=f'Cannot compare container updates for {config["name"]}: {error}. Check the engine and saved build records, then retry.')
    return result

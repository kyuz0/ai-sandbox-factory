"""Applied package and network inputs for creating an independent sandbox."""
import copy
import json
from pathlib import Path
import re

from . import connectors, network_groups, primary_workspace, registry, sandbox_advisors, updates

FIELDS = {'profile', 'model_providers', 'extra_skills', 'connector_manifests', 'website_groups', 'advisors'}
PROFILE_FIELDS = {'name', 'path', 'digest', 'description', 'agents', 'defaults', 'services',
                  'source_commit', 'customized_from', 'import_origin'}
PROVIDER_FIELDS = {'name', 'path', 'digest', 'manifest', 'settings'}
SKILL_FIELDS = {'name', 'path', 'digest', 'context_digest', 'description', 'commit'}


def _pick(value, fields):
    return {k: copy.deepcopy(v) for k, v in value.items() if k in fields}


def _shape(value, fields, label):
    if not isinstance(value, dict):
        raise ValueError(f'Saved {label} must be a JSON object. Export the setup again.')
    if extra := set(value) - fields:
        raise ValueError(f'Saved {label} contains unsupported fields: {", ".join(sorted(extra))}. Export the setup again.')


def _package(row, label):
    from . import sandbox
    pattern = r'[a-z0-9][a-z0-9-]*' if label == 'skill' else registry.NAME
    if not isinstance(row.get('name'), str) or not re.fullmatch(pattern, row['name']):
        raise ValueError(f'Invalid {label} name {row.get("name")!r}; use a lowercase package identifier.')
    if not isinstance(row.get('path'), str) or not Path(row['path']).is_absolute():
        raise ValueError(f'Saved {label} {row["name"]!r} needs its local package directory.')
    path = Path(row['path'])
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f'Saved {label} {row["name"]!r} has no ordinary package directory at {path}.')
    actual = sandbox.tree_digest(path)
    if actual != row.get('digest'):
        raise ValueError(f'Saved {label} {row["name"]!r} at {path} has digest {actual}; expected {row.get("digest")!r}. Restore the applied files and retry.')
    return path


def matches_installed(profile, identifier):
    from . import sandbox, container_updates
    if identifier not in container_updates.BUILTINS:
        return False
    installed = sandbox.ROOT / 'profiles' / identifier
    return (installed.is_dir() and sandbox.build_context_digest(installed)
            == sandbox.build_context_digest(profile['path'], portable=True))


def capture(config, state):
    """Read applied inputs while the caller holds the source lifecycle lock."""
    source = config['profile']
    profile = _pick(source, PROFILE_FIELDS)
    if source.get('customized_from'):
        profile['customized_from'] = _pick(source['customized_from'], {'name', 'digest'})
        profile.pop('import_origin', None)
    elif 'import_origin' not in profile and source.get('factory_profile'):
        identifier = source['factory_profile']
        profile['import_origin'] = dict(name=identifier, factory_version=updates.installed_version(),
                                        matched_installed=matches_installed(source, identifier))
    providers = [_pick(row, {'name', 'settings'} if row['name'] == 'local' else PROVIDER_FIELDS)
                 for row in config.get('model_providers', ())]
    manifests = {identifier: json.loads((Path(state) / 'connector-manifests' / (identifier + '.json')).read_text())
                 for identifier in connectors.validate_ids(config.get('connector_ids', []))}
    return validate(dict(profile=profile, model_providers=providers,
                         extra_skills=[_pick(row, SKILL_FIELDS) for row in config.get('extra_skills', ())],
                         connector_manifests=manifests, website_groups=config.get('website_groups', {}) if config.get('network', 'allowlist') == 'allowlist' else {},
                         advisors=config.get('advisors', {})))


def _validate_profile(profile):
    from . import sandbox
    _shape(profile, PROFILE_FIELDS, 'software')
    path = _package(profile, 'software')
    registry.manifest('profile', path)
    loaded = sandbox._profile_from_directory(path, str(path))
    for key in ('name', 'description', 'agents', 'defaults', 'services'):
        if key in profile and profile[key] != loaded.get(key):
            raise ValueError(f'Saved software field {key!r} differs from {path / "profile.json"}. Restore the applied package.')
        if key in loaded:
            profile[key] = loaded[key]
    if loaded.get('git_source'):
        raise ValueError(f'Saved software at {path} requires Git source files. Export its applied snapshot including source/.')
    if 'import_origin' in profile:
        origin = profile['import_origin']
        _shape(origin, {'name', 'factory_version', 'matched_installed'}, 'software origin')
        if (not isinstance(origin.get('name'), str) or not registry.NAME.fullmatch(origin['name'])
                or not isinstance(origin.get('factory_version'), str) or type(origin.get('matched_installed')) is not bool
                or 'customized_from' in profile):
            raise ValueError('Container profile origin requires a starter name, Factory version and boolean matched_installed on an uncustomized starter.')
    if 'customized_from' in profile:
        parent = profile['customized_from']
        _shape(parent, {'name', 'digest'}, 'custom container profile origin')
        if not isinstance(parent.get('name'), str) or not isinstance(parent.get('digest'), str):
            raise ValueError('Customized container profile needs its original name and digest.')


def _validate_skill(row):
    _shape(row, SKILL_FIELDS, 'skill')
    name = row.get('name')
    file = _package(row, 'skill') / 'SKILL.md'
    if row.get('context_digest'):
        from .sandbox import build_context_digest
        if build_context_digest(file.parent, all_permissions=True) != row['context_digest']:
            raise ValueError(f'Saved skill {name!r} changed files, permissions or directory layout. Restore its applied snapshot and retry.')
    pattern = r'^name:\s*[\'"]?' + re.escape(name) + r'[\'"]?\s*$'
    if not file.is_file() or not re.search(pattern, file.read_text(), re.M):
        raise ValueError(f'Saved skill {name!r} must declare that name in {file}.')


def _validate_provider(row):
    _shape(row, PROVIDER_FIELDS, 'provider')
    name = row.get('name')
    if name == 'local':
        _shape(row, {'name', 'settings'}, 'local provider')
        if row.get('settings', {}) != {}:
            raise ValueError('The Factory local-model provider has no adapter settings.')
        return
    package = _package(row, 'provider')
    manifest = registry.manifest('provider', package)
    if row.get('manifest') != manifest:
        raise ValueError(f'Saved provider {name!r} differs from its provider.json in {package}.')
    settings = row.get('settings')
    allowed = manifest.get('settings', {})
    if (not isinstance(settings, dict) or any(key not in allowed or allowed[key]['type'] == 'secret'
                                             or not isinstance(v, str) for key, v in settings.items())):
        raise ValueError(f'Saved provider {name!r} settings must match the non-secret fields in its manifest.')


def validate(value):
    """Check archive metadata against the actual staged package files."""
    _shape(value, FIELDS, 'setup inputs')
    if FIELDS - value.keys():
        raise ValueError('Missing saved setup inputs: ' + ', '.join(sorted(FIELDS - value.keys())))
    result = copy.deepcopy(value)
    _validate_profile(result['profile'])
    for field, check in (('extra_skills', _validate_skill), ('model_providers', _validate_provider)):
        rows = result[field]
        if not isinstance(rows, list):
            raise ValueError(f'Saved {field} must be a list of packages.')
        seen = set()
        for row in rows:
            check(row)
            name = row['name']
            if name in seen:
                raise ValueError(f'Saved {field} package {name!r} occurs twice. Select it once.')
            seen.add(name)
    manifests = result['connector_manifests']
    if not isinstance(manifests, dict):
        raise ValueError('Saved connector manifests must map connector identifiers to their declared routes.')
    for identifier, manifest in manifests.items():
        connectors._parse(manifest, identifier)
    groups = result['website_groups']
    if not isinstance(groups, dict):
        raise ValueError('Saved website groups must map category names to their rules.')
    result['website_groups'] = network_groups.restore(list(groups), groups)
    result['advisors'] = sandbox_advisors.validate(result['advisors'])
    return result


def imported_profile(descriptor):
    profile = dict(descriptor['profile'], imported_setup=True, portable_files=True)
    origin = profile.get('import_origin')
    if origin:
        if matches_installed(profile, origin['name']):
            profile.update(factory_profile=origin['name'], factory_profile_digest=profile['digest'],
                           registry_name=origin['name'])
            del profile['import_origin'], profile['imported_setup']
        else:
            profile['factory_profile_digest'] = profile['digest']
    return profile


def saved_profile_only(config):
    profile = config.get('profile', {})
    return bool(primary_workspace.agent(config) != 'pi' or config.get('editable_profile')
                or profile.get('customized_from') or profile.get('imported_setup'))

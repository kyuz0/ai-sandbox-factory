"""Shared declarative settings, with explicit local-copy and portable policies."""
import copy
from pathlib import Path
import re

from . import editor_settings, image_sources, primary_workspace, prompt_library
from .settings_catalog import NETWORK_VALUES
from .sandbox_options import memory_limit, options

# Every saved field belongs to one policy. Tests check lifecycle writers against
# this matrix so a new setting cannot silently disappear from sharing.
FIELD_POLICY = {
    'choice': frozenset({'engine', 'network', 'memory', 'subagents', 'local_model_ports', 'advisors'}),
    'project': frozenset({'workspace', 'working_directory', 'extra_folders'}),
    'connection': frozenset({'ssh', 'repositories', 'aws_access', 'connector_ids', 'connector_operations', 'hosted_connections'}),
    'options': frozenset({'primary_agent', 'primary_auth', 'image_source', 'options'}),
    'package': frozenset({'profile', 'model_providers', 'extra_skills', 'website_groups'}),
    'local': frozenset({'gpus', 'scratch_vm', 'editable_profile', 'env_file', 'pi_config'}),
    'runtime': frozenset({'name', 'uid', 'gid', 'common', 'podman_connection', 'local_model_gateway',
                          'image_refs', 'image_artifacts', 'imported_website_groups_pending',
                          'profile_service_retained_volumes', 'profile_service_volumes', 'profile_service_recovery'}),
}
STATE_POLICY = {
    'editor.json': 'mode and uploads only; connection settings remain local',
    'allowlist.txt': 'portable destinations',
    'runtime-config/sandbox-system-prompt.json': 'custom instructions only',
    'connector-manifests': 'applied definitions',
    'profiles': 'applied container profile only',
    'providers': 'applied adapters only',
    'skills': 'applied extra skills only',
    'other': 'not exported',
}
OPTION_POLICY = {
    'choice': frozenset({'approval', 'approval_model', 'native_approval', 'inner_sandbox', 'goals',
        'scheduling', 'question_forms', 'browser', 'codex_web_search', 'claude_web_search', 'agy_web_search', 'hermes_read_pages', 'opencode_searxng_url',
        'protect_credentials', 'protect_browser_credentials', 'compaction_recall', 'disabled_skills',
        'website_groups', 'communications', 'knowledge_embedding', 'knowledge_embedding_provider',
        'knowledge_embedding_url', 'knowledge_embedding_model', 'voice_input', 'voice_input_port',
        'voice_input_model', 'voice_input_language', 'voice_input_source', 'voice_input_url',
        'voice_output', 'voice_output_source', 'voice_output_port', 'voice_output_model', 'voice_output_voice',
        'image_generation', 'image_port', 'image_model'}),
    'recipient': frozenset({'git_identity', 'hermes_hosted_connectors'}),
    'without_keys': frozenset({'web_access'}),
}
SHARED_FIELDS = tuple(sorted(FIELD_POLICY['choice']))
LOCAL_FIELDS = tuple(sorted(FIELD_POLICY['project'] | (FIELD_POLICY['connection'] - {'hosted_connections'})))
PORTABLE_FIELDS = {'engine', 'network', 'memory', 'subagents', 'local_model_ports', 'advisors',
                   'primary_agent', 'primary_auth', 'image_source', 'options', 'editor',
                   'allowlist', 'system_prompt', 'model_providers', 'working_directory',
                   'ssh', 'repositories', 'aws_access', 'hosted_connections', 'connectors', 'connector_review'}


def saved(config, state):
    """Read reusable declarations, excluding runtime identity and credential paths."""
    value = {key: copy.deepcopy(config[key]) for key in (*SHARED_FIELDS, *LOCAL_FIELDS) if key in config}
    value.update(primary_agent=primary_workspace.agent(config),
                 primary_auth=config.get('primary_auth', primary_workspace.DEFAULT_AUTH),
                 image_source=image_sources.mode(config), profile=config['profile']['path'],
                 options=options(config.get('options')), editor=editor_settings.copy_choice(editor_settings.load(state)),
                 system_prompt=prompt_library.selection(state), allowlist=(Path(state) / 'allowlist.txt').read_text(),
                 model_providers={row['name']: copy.deepcopy(row.get('settings', {}))
                                  for row in config.get('model_providers', [])})
    return value


def local_copy(config, state):
    """Keep the established copy wizard's choices and fresh sign-in behavior."""
    value = saved(config, state)
    value['primary_auth'] = primary_workspace.DEFAULT_AUTH
    for key in ('ssh', 'repositories', 'aws_access', 'connector_ids', 'connector_operations'):
        value.pop(key, None)
    # The copy wizard preserves provider records for its source-snapshot controls.
    if 'model_providers' in config:
        value['model_providers'] = copy.deepcopy(config['model_providers'])
    if 'extra_skills' in config:
        value['extra_skills'] = copy.deepcopy(config['extra_skills'])
    value['working_directory'] = '.'
    value['options']['approval_model'] = 'current'
    value['options']['hermes_hosted_connectors'] = False
    from . import voice_input
    from . import voice_output
    if voice_output.hosted(config):
        value['options']['voice_output'] = False
    if voice_input.provider(config):
        # Copies need a fresh hosted sign-in; retain the service/model for setup.
        value['options']['voice_input'] = False
    for row in value['options']['web_access']['providers'].values():
        row['has_key'] = False
    return value


def portable(config, state):
    """Return explicit portable settings and recipient bindings, never host paths."""
    from . import connectors
    value = saved(config, state)
    requirements = {}
    for key in ('profile', 'workspace', 'extra_folders', 'connector_ids', 'connector_operations'):
        value.pop(key, None)
    value['primary_auth'] = 'login'
    if value['network'] == 'unrestricted':
        value['allowlist'] = ''
    value['editor'] = {key: value['editor'][key] for key in ('mode', 'allow_uploads')}
    value['options']['git_identity'] = None
    value['options']['hermes_hosted_connectors'] = False
    for row in value['options']['web_access']['providers'].values():
        row['has_key'] = False
    if config.get('extra_folders'):
        requirements['extra_folders'] = [{key: row[key] for key in ('name', 'read_only')}
                                         for row in config['extra_folders']]
    if config.get('aws_access'):
        value['aws_access'] = {key: copy.deepcopy(config['aws_access'][key])
                               for key in ('role', 'region', 'grants')}
        requirements['aws_access'] = {'profile': True}
    if value['options']['knowledge_embedding'] == 'local':
        requirements['knowledge_embedding'] = True
    if config.get('hosted_connections'):
        value['hosted_connections'] = {name: {key: row[key] for key in ('endpoint', 'region', 'method') if key in row}
                                       for name, row in config['hosted_connections'].items()}
    if config.get('connector_ids'):
        plugins = connectors.saved(config, state)
        value['connectors'] = list(config['connector_ids'])
        value['connector_review'] = {
            'routes': {item.id: dict(item.routes) for item in plugins},
            'agent_instructions': {item.id: item.reviewed_instructions for item in plugins},
            'operations': copy.deepcopy(config.get('connector_operations', {}))}
    validate_portable(value, requirements)
    return value, requirements


def validate_portable(value, requirements, inputs=None):
    """Validate portable declarations without engine access or recipient bindings."""
    from . import aws_access, connector_settings, folders, hosted_models, sandbox, sandbox_advisors, sandbox_ssh
    if not isinstance(value, dict) or set(value) - PORTABLE_FIELDS:
        unknown = ', '.join(sorted(set(value) - PORTABLE_FIELDS)) if isinstance(value, dict) else repr(value)
        raise ValueError(f'Unsupported exported settings: {unknown}. Export again with a compatible Factory version.')
    if not isinstance(requirements, dict) or set(requirements) - {'extra_folders', 'aws_access', 'knowledge_embedding'}:
        raise ValueError('Exported local requirements must contain only extra_folders, aws_access and knowledge_embedding.')
    for key in ('options', 'model_providers', 'hosted_connections', 'aws_access', 'advisors', 'ssh', 'connector_review'):
        if key in value and not isinstance(value[key], dict):
            raise ValueError(f'Exported {key} must be a JSON object.')
    for key in ('primary_agent', 'primary_auth', 'image_source', 'allowlist'):
        if key in value and not isinstance(value[key], str):
            raise ValueError(f'Exported {key} must be text.')
    if value.get('local_model_ports') is not None and not isinstance(value['local_model_ports'], str):
        raise ValueError('Exported local_model_ports must be port ranges as text, or null when local models are off.')
    primary_workspace.agent(value)
    if value.get('primary_auth', 'login') != 'login':
        raise ValueError('Imported settings cannot request copying a host sign-in. Select sign-in during creation.')
    if value.get('engine') not in ('podman', 'docker', 'auto'):
        raise ValueError(f'Unsupported exported container engine {value.get("engine")!r}. Choose podman, docker or auto.')
    if value.get('network') not in NETWORK_VALUES:
        raise ValueError(f'Unsupported exported network mode {value.get("network")!r}. Choose allowlist, public-web or unrestricted.')
    image_sources.choice(value.get('image_source'))
    memory_limit(value.get('memory'))
    if type(value.get('subagents', False)) is not bool:
        raise ValueError('Exported subagents must be true or false.')
    if value.get('local_model_ports') is not None:
        sandbox.local_model_ports(value['local_model_ports'])
    cwd = value.get('working_directory', '.')
    if not isinstance(cwd, str) or Path(cwd).is_absolute() or '..' in Path(cwd).parts:
        raise ValueError(f'Exported starting directory {cwd!r} must be relative to the recipient workspace.')
    selected = options(value.get('options'))
    if requirements.get('knowledge_embedding', False) is not (selected['knowledge_embedding'] == 'local'):
        raise ValueError('Legacy local document search needs a replacement embedding choice on import.')
    if selected['hermes_hosted_connectors']:
        raise ValueError('Enable Nous-hosted connectors on the receiving Hermes sandbox after import.')
    if selected['git_identity'] or any(row['has_key'] for row in selected['web_access']['providers'].values()):
        raise ValueError('Exported settings must not contain a Git author or saved search-key assignments.')
    editor = value.get('editor', {})
    if not isinstance(editor, dict) or set(editor) - {'mode', 'allow_uploads'}:
        raise ValueError('Exported editor settings can contain only mode and allow_uploads; connection details are local.')
    editor_settings.validate(editor)
    sandbox.parse_rules(value.get('allowlist', ''))
    if 'system_prompt' in value:
        prompt_library.prompt(value['system_prompt'])
    if 'repositories' in value:
        from . import repositories
        repositories.settings(value['repositories'])
    if 'ssh' in value:
        sandbox_ssh.validate(value['ssh'])
    if 'advisors' in value:
        sandbox_advisors.validate(value['advisors'])
    if 'connectors' in value and (not isinstance(value['connectors'], list) or any(not isinstance(row, str) for row in value['connectors'])):
        raise ValueError('Exported connectors must be a list of connector identifiers.')
    hosted = value.get('hosted_connections', {})
    if not isinstance(hosted, dict):
        raise ValueError('Exported hosted_connections must map providers to non-secret connection settings.')
    for provider, row in hosted.items():
        if not isinstance(row, dict) or set(row) - {'endpoint', 'region', 'method'}:
            raise ValueError(f'Exported hosted provider {provider!r} contains unsupported fields; credentials are local.')
        hosted_models.validate({**row, 'provider': provider})
    if 'connectors' in value:
        connector_settings.parse_cli_grants(value['connectors'])
    if value.get('aws_access'):
        row = value['aws_access']
        if not isinstance(row, dict) or set(row) != {'role', 'region', 'grants'}:
            raise ValueError('Exported AWS access needs role, region and grants; choose an AWS profile on this computer.')
        aws_access.settings({**row, 'profile': 'recipient'})
        if requirements.get('aws_access') != {'profile': True}:
            raise ValueError('Exported AWS access needs a local AWS profile requirement.')
    elif requirements.get('aws_access'):
        raise ValueError('An AWS profile requirement needs an exported AWS access declaration.')
    rows = requirements.get('extra_folders', [])
    if not isinstance(rows, list):
        raise ValueError('Exported extra folder requirements must be a list of names and read_only choices.')
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'name', 'read_only'}:
            raise ValueError('Exported extra folders need name and read_only; host paths are chosen on import.')
        name = row['name']
        if (not isinstance(name, str) or not re.fullmatch(r'[a-z0-9][a-z0-9._-]*', name)
                or len(name) > folders.MAX_MOUNT_NAME_BYTES or name in seen or type(row['read_only']) is not bool):
            raise ValueError(f'Invalid exported folder requirement {row!r}. Use a unique Linux mount name and boolean read_only.')
        seen.add(name)
    if not primary_workspace.uses_inference(primary_workspace.agent(value)) and (value.get('advisors', {}).get('providers') or any(value.get(key) for key in
            ('model_providers', 'local_model_ports', 'subagents', 'hosted_connections'))):
        raise ValueError('Exported model providers, local models, advisors and subagents apply only to Pi.')
    if inputs is not None:
        expected = {row['name']: row.get('settings', {}) for row in inputs['model_providers']}
        if value.get('model_providers', {}) != expected:
            raise ValueError('Exported model provider selections differ from the included provider packages. Export the settings again.')
        selected_groups = selected['website_groups'] if value['network'] == 'allowlist' else []
        if set(selected_groups) != set(inputs['website_groups']):
            raise ValueError('Exported website category choices differ from the included rules. Export the settings again.')
        if sandbox_advisors.validate(value.get('advisors', {})) != inputs['advisors']:
            raise ValueError('Exported advisor choices differ from the included settings. Export the settings again.')
        ids, grants = connector_settings.parse_cli_grants(value.get('connectors', []))
        if set(ids) != set(inputs['connector_manifests']):
            raise ValueError('Exported connector choices differ from the included connector definitions. Export the settings again.')
        if ids:
            from . import connectors
            plugins = [connectors._parse(inputs['connector_manifests'][key], key) for key in ids]
            review = value.get('connector_review', {})
            if (not isinstance(review, dict) or set(review) != {'routes', 'agent_instructions', 'operations'}
                    or review['routes'] != {item.id: dict(item.routes) for item in plugins}
                    or review['agent_instructions'] != {item.id: item.reviewed_instructions for item in plugins}):
                raise ValueError('Exported connector routes or instructions differ from their included definitions. Export the settings again.')
            if not isinstance(review['operations'], dict) or set(review['operations']) - set(ids):
                raise ValueError('Exported permissions must name only the selected connectors.')
            for plugin in plugins:
                connectors.permitted_routes(plugin, {'connector_operations': review['operations']})
            if grants and grants != review['operations']:
                raise ValueError('Exported connector operation choices disagree. Export the settings again.')
        elif value.get('connector_review'):
            raise ValueError('Exported connector review has no selected connector. Export the settings again.')


def merge_import(settings, overrides):
    """Only options/editor merge by key; other explicit choices replace the field."""
    value = copy.deepcopy(settings)
    for key, selected in overrides.items():
        if key == 'editor' and isinstance(selected, str):
            selected = {'mode': selected}
        if key in ('options', 'editor') and not isinstance(selected, dict):
            raise ValueError(f'Import {key} must be a settings object' +
                             (' or an editor mode such as browser or cli.' if key == 'editor' else '.'))
        if key in ('options', 'editor') and isinstance(selected, dict):
            value[key] = _merge_objects(value.get(key, {}), selected, (key,))
        else:
            value[key] = copy.deepcopy(selected)
    return value


def _merge_children(path, before, selected):
    # Web Search providers form a selection. Omitting an ID removes that
    # provider, including its endpoint and model.
    return (path != ('options', 'web_access', 'providers')
            and isinstance(before, dict) and isinstance(selected, dict))


def _merge_objects(before, after, path):
    value = copy.deepcopy(before)
    for key, item in after.items():
        child = (*path, key)
        value[key] = (_merge_objects(value[key], item, child) if _merge_children(child, value.get(key), item)
                      else copy.deepcopy(item))
    return value


def changed_settings(selected, baseline, path):
    """Project recipe edits using the same replacement rules as import."""
    result = {}
    for key, value in selected.items():
        if key in baseline and value == baseline[key]:
            continue
        child = (*path, key)
        if _merge_children(child, baseline.get(key), value):
            value = changed_settings(value, baseline[key], child)
        result[key] = value
    return result


def unresolved(requirements, overrides):
    """Report recipient choices without inventing local paths or disabling grants."""
    missing = []
    if not isinstance(overrides, dict):
        raise ValueError('Import choices must be a JSON object.')
    if 'options' in overrides and not isinstance(overrides['options'], dict):
        raise ValueError('Import options must be a JSON object of the settings to change.')
    if 'editor' in overrides and not isinstance(overrides['editor'], (dict, str)):
        raise ValueError('Import editor must be a settings object or an editor mode such as browser or cli.')
    if 'extra_folders' in overrides and not isinstance(overrides['extra_folders'], list):
        raise ValueError('Import extra_folders must be a list of local folders, or [] to omit them.')
    if 'aws_access' in overrides and not isinstance(overrides['aws_access'], dict):
        raise ValueError('Import aws_access must be an object with your profile, or {} to omit AWS access.')
    if requirements.get('extra_folders') and 'extra_folders' not in overrides:
        names = ', '.join(row['name'] for row in requirements['extra_folders'])
        missing.append(f'Choose local folders for {names}, or set extra_folders to [] to omit them.')
    if requirements.get('aws_access') and 'aws_access' not in overrides:
        missing.append('Choose your AWS profile in aws_access, or set aws_access to {} to omit AWS access.')
    if requirements.get('knowledge_embedding') and overrides.get('options', {}).get('knowledge_embedding', 'local') == 'local':
        missing.append('Choose an embedding server in Document search, or set options.knowledge_embedding to off for keyword search.')
    return missing

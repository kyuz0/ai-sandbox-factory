"""Declarative controls for existing Factory operations.

Descriptors contain public values only. Validation and execution remain in the
shared settings, network and package operations, not in browser handlers.
"""
from dataclasses import dataclass
from pathlib import Path

from . import web_access, image_generation, voice_input, voice_output, folders, image_sources, primary_workspace, profile_edit, profile_services, settings_catalog
from .sandbox_options import APPROVAL_MODES, options

NATIVE_APPROVAL_LABELS = {'codex': 'Approve for me', 'claude': 'Auto', 'agy': 'Allow configured tools'}
RECALL_CHOICES = (('Lite — search history on demand', 'lite'), ('Full — automatic history hints', 'full'), ('Off', 'off'))


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = 'checkbox'
    option: bool = False
    choices: tuple = ()
    help: str = ''
    depends: str = ''
    choice_groups: tuple = ()

    def describe(self, config, state, *, discover_gpus=True):
        if self.key == 'scratch_vm':
            from . import scratch
            from . import host_platform
            return {'key': self.key, 'type': self.kind, 'label': self.label, 'value': scratch.policy(config),
                    'help': host_platform.scratch_setup_hint()}
        if self.key == 'gpus':
            from . import gpu_access
            saved = [{'id': value, 'label': value} for value in gpu_access.selection(config.get('gpus'))]
            return gpu_access.field(config, inventory_result=None if discover_gpus else (saved, []))
        selected = options(config.get('options')) if self.option else config
        value = selected.get(self.key)
        if self.key == 'allowlist':
            value = (Path(state) / 'allowlist.txt').read_text()
        elif self.key == 'packages':
            value = ''
        elif self.key == 'image_source':
            value = image_sources.mode(config)
        elif self.key == 'working_directory':
            value = config.get(self.key, '.')
        elif self.key == 'extra_folders':
            value = folders.draft_rows([] if value is None else value)
        visibility = {'visible_when': {'voice_input_source': 'local' if self.key == 'voice_input_port' else 'custom'}} if self.key in ('voice_input_port', 'voice_input_url') else {}
        if self.key == 'voice_input' and primary_workspace.agent(config) == 'hermes':
            visibility = {'microphone_test': True}
        if self.key in ('image_port', 'image_model'):
            visibility = {'visible_when': {'image_generation': True}}
        if self.key == 'voice_output_port':
            visibility = {'visible_when': {'voice_output_source': 'local'}}
        browsing = {'browse': {'within': config['workspace']}} if self.key == 'working_directory' and config.get('workspace') else {}
        rows = {'row_kind': 'folders', 'add_label': 'Add host folder', 'columns': [
            {'key': 'source', 'label': 'Folder on your computer', 'type': 'text', 'default': '', 'browse': {}},
            {'key': 'name', 'label': 'Name under /mnt', 'type': 'text', 'default': ''},
            {'key': 'read_only', 'label': 'Read-only', 'type': 'checkbox', 'default': True},
        ]} if self.key == 'extra_folders' else {}
        return {**visibility, **browsing, **rows, 'key': self.key, 'label': self.label, 'type': self.kind,
                'value': bool(value) if self.kind == 'checkbox' else (value or [] if self.kind in ('multi', 'rows') else value or ''),
                'choices': self.choices, 'help': self.help, 'depends': self.depends,
                'groups': self.choice_groups}


IMAGE_GROUP = {'id': 'image-generation', 'label': image_generation.LABEL,
               'state_field': 'image_generation', 'collapsed': True}
NETWORK = Field('network', settings_catalog.NETWORK_MODE_LABEL, 'select', choices=settings_catalog.NETWORK_MODES)
PI_APPROVALS = (
    Field('approval', settings_catalog.CONTROL_LABELS['approval'], 'select', True, tuple((row[0], key) for key,row in APPROVAL_MODES.items()),
          ' '.join(f'{row[0]}: {row[1]}' for row in APPROVAL_MODES.values())),
    Field('inner_sandbox', settings_catalog.CONTROL_LABELS['inner_sandbox'], option=True,
          help='Runs Bash with file and network limits. Bash can still edit the workspace.'),
    Field('protect_credentials', settings_catalog.CONTROL_LABELS['protect_credentials'], option=True,
          help='Blocks file tools and sandboxed Bash from reading or writing .env files, private keys and similar files.'),
)
FEATURES = (
    Field('subagents', settings_catalog.CONTROL_LABELS['subagents']),
    Field('compaction_recall', settings_catalog.CONTROL_LABELS['compaction_recall'], 'select', True, RECALL_CHOICES,
          'Finds earlier details after conversation compaction. Full adds automatic hints and may reduce prefix-cache reuse.'),
    Field('browser', settings_catalog.CONTROL_LABELS['browser'], option=True,
          help='Adds a browser with a live viewer for you to see and interact with its pages.'),
    Field('protect_browser_credentials', settings_catalog.CONTROL_LABELS['protect_browser_credentials'], option=True, depends='browser',
          help='Blocks native file tools from the saved vault; browser account selection and login still work. '
               'Active browser sessions remain accessible to browser automation.'),
    Field('question_forms', settings_catalog.CONTROL_LABELS['question_forms'], option=True),
    Field('goals', settings_catalog.CONTROL_LABELS['goals'], option=True),
    Field('scheduling', settings_catalog.CONTROL_LABELS['scheduling'], option=True),
)
RESOURCES = (Field('gpus', 'GPU access', 'multi'),
             Field('memory', 'Memory limit', 'text', help='For example 8g. Leave empty for no explicit limit.'),
             Field('image_source', image_sources.LABEL, 'select', choices=image_sources.CHOICES))
OPENCODE_SEARCH = Field('opencode_searxng_url', 'SearXNG server URL', 'text', option=True,
                        help=web_access.OPENCODE_HELP)
SCRATCH_VM = Field('scratch_vm', 'Scratch VM', 'scratch_vm')


def groups(config):
    selected = primary_workspace.agent(config)
    result = {'network': ('Network mode', (NETWORK,))}
    if config.get('network', 'allowlist') != 'unrestricted':
        from . import network_groups
        categories = network_groups.category_sections()
        result['destinations'] = ('Allowed destinations', (
            Field('allowlist', 'Additional allowed destinations', 'textarea',
                  help='One host and port per line, such as example.com:443 or 10.89.0.1:4280.'),
            Field('website_groups','Website categories','multi',True,
                  tuple(choice for category in categories for choice in category['choices']),
                  choice_groups=tuple({'id': category['id'], 'label': category['label'],
                                       'values': tuple(value for _, value in category['choices'])}
                                      for category in categories)),))
    result['approvals'] = (settings_catalog.CATEGORIES['approval-settings'].label if primary_workspace.uses_inference(selected) else 'Approvals', PI_APPROVALS if primary_workspace.uses_inference(selected) else (
        Field('native_approval', settings_catalog.CONTROL_LABELS['native_approval'], 'select', True,
              ((NATIVE_APPROVAL_LABELS[selected], 'automatic'), ('Ask for approval', 'manual'))),))
    if primary_workspace.uses_inference(selected):
        result['features'] = (settings_catalog.PI_FEATURES_LABEL, FEATURES)
        result['models'] = (settings_catalog.CATEGORIES['models'].label, (
            Field('local_model_ports', 'Local model ports', 'text',
                  help='Enter ports or ranges, for example 8000,8081 or 8000-8003. Leave empty to turn off local chat-model discovery. Factory adds the required model-gateway destinations; other network rules are kept.'),
            Field('voice_input', 'Enable voice input in Hermes' if selected == 'hermes' else 'Enable voice input in FrostPi', option=True),
            Field('voice_input_source', 'Speech service', 'select', True, voice_input.SOURCES, depends='voice_input'),
            Field('voice_input_url', 'Transcription API base URL', 'text', True, depends='voice_input'),
            Field('voice_input_port', 'Speech-to-text server port', 'text', True, depends='voice_input'),
            Field('voice_input_model', 'Speech-to-text model ID', 'text', True, depends='voice_input'),
            Field('voice_input_language', 'Language (optional)', 'text', True, depends='voice_input'),
            *((
                Field('voice_output', 'Enable voice output in Hermes', option=True),
                Field('voice_output_source', 'Text-to-speech service', 'select', True, voice_output.SOURCES, depends='voice_output'),
                Field('voice_output_port', 'Text-to-speech server port', 'text', True, depends='voice_output'),
                Field('voice_output_model', 'Text-to-speech model ID', 'text', True, depends='voice_output'),
                Field('voice_output_voice', 'Voice ID', 'text', True, depends='voice_output'),
                Field('image_generation', image_generation.ENABLE, option=True),
                Field('image_port', 'Image server port', 'text', True, depends='image_generation'),
                Field('image_model', 'Image model ID', 'text', True, depends='image_generation'),
            ) if selected == 'hermes' else ()),
        ))
    else:
        result['web-search'] = (settings_catalog.WEB_SEARCH_LABEL, (
            Field(primary_workspace.WEB_SEARCH_OPTIONS[selected], settings_catalog.CONTROL_LABELS['native_web_search'], option=True),))
    if selected == 'hermes':
        result['hermes-connectors'] = ('Hosted connectors', (
            Field('hermes_hosted_connectors', settings_catalog.HERMES_HOSTED_LABEL, option=True,
                  help=settings_catalog.HERMES_HOSTED_HELP),))
    if 'primary-browser' in settings_catalog.categories(selected):
        result['browser'] = ('Browser', (Field('browser', settings_catalog.CONTROL_LABELS['native_browser'], option=True,
            help='Use the viewer link from the agent to see and interact with the browser inside the sandbox.'),))
    result['resources'] = ('Resources', RESOURCES)
    result['directory'] = ('Starting directory', (Field('working_directory', 'Starting directory', 'text',
        help='Relative to /workspace. Applies to the next client or terminal launch.'),
        Field('extra_folders', 'Additional host folders', 'rows',
              help='Folders are mounted separately under /mnt. New grants are read-only. Removing a grant keeps its files on the host. Separately mounted filesystems inside an added folder are not included.')))
    result['packages'] = ('Install system packages', (Field('packages', 'Debian package names', 'text',
        help='Separate names with spaces or commas, for example jq ripgrep.'),))
    if selected in ('hermes', 'opencode'):
        del result['features']
    if selected == 'opencode':
        result['opencode-provider'] = (settings_catalog.WEB_SEARCH_LABEL, (OPENCODE_SEARCH,))
        label, fields = result['models']
        result['models'] = (label, tuple(field for field in fields if field.key == 'local_model_ports'))
    return result


def describe(config, state, *, discover_gpus=True):
    from . import browser_features, connector_controls
    controls = [{'id': key, 'label': label, 'fields': [field.describe(config,state,discover_gpus=discover_gpus) for field in fields]}
            for key,(label,fields) in groups(config).items()]
    if primary_workspace.uses_inference(primary_workspace.agent(config)):
        from . import provider_controls
        models = next(row for row in controls if row['id'] == 'models')
        models['status'] = ''
        models['groups'] = [{'id': 'local-models', 'label': settings_catalog.LOCAL_MODELS_LABEL, 'collapsed': False},
                           {'id': 'voice-input', 'label': settings_catalog.VOICE_INPUT.label,
                             'state_field': 'voice_input', 'collapsed': True}]
        if primary_workspace.agent(config) == 'opencode':
            models['groups'] = models['groups'][:1]
        if primary_workspace.agent(config) == 'hermes':
            models['groups'].append({'id': 'voice-output', 'label': 'Voice output',
                                     'state_field': 'voice_output', 'collapsed': True})
            models['groups'].append(dict(IMAGE_GROUP))
        for field in models['fields']:
            field['group'] = 'local-models' if field['key'] == 'local_model_ports' else (
                'image-generation' if field['key'] in image_generation.DEFAULTS else
                'voice-output' if field['key'] in voice_output.DEFAULTS else 'voice-input')
        controls.insert(controls.index(models) + 1, provider_controls.describe(config))
        index = next(index for index,row in enumerate(controls) if row['id'] == 'approvals')
        if primary_workspace.agent(config) != 'opencode':
            controls.insert(index,browser_features.web_search(config))
    resources = next(row for row in controls if row['id'] == 'resources')
    resources['groups'] = [{'id': 'gpu-access', 'label': 'GPU access', 'collapsed': True, 'state_field': 'gpus'}]
    index = next(index for index,row in enumerate(controls) if row['id'] == 'resources')
    controls.insert(index,browser_features.skills(config))
    editable = config.get(profile_edit.EDIT)
    destination = Path.home() / 'sandbox-profiles' / Path(state).name
    if config.get('workspace') and folders.overlaps(destination, config['workspace']):
        destination = Path(config['workspace']).resolve().parent / (Path(state).name + '-profile')
    field = Field('destination', 'Folder for editable copy', 'text',
                  help='Choose a new or empty folder on the computer running Factory, outside the project. Your agent will edit it at ' + profile_edit.PATH + '.')
    controls.append({'id': 'profile', 'label': profile_edit.PROFILE_LABEL,
                     'action': 'profile-apply' if editable else 'profile-fork',
                     'action_label': profile_edit.REVIEW_CHANGES if editable else profile_edit.MAKE_EDITABLE.removesuffix('…'),
                     'description': profile_edit.DESCRIPTION, 'help': profile_edit.HELP,
                     'facts': [{'label':label, 'value':value} for label,value in profile_edit.information(config,state)],
                     'folder': editable['path'] if editable else '',
                     'sandbox_folder': profile_edit.PATH, 'profile_name': (config.get('profile', {}).get('description') or config.get('profile', {}).get('name', '')),
                     'services': sorted(profile_services.selected(config)),
                     'fields': [] if editable else [{**field.describe(config, state), 'value': str(destination)}]})
    controls.append(connector_controls.describe(config, state))
    from . import prompt_controls, prompt_library
    controls.append(prompt_controls.describe(prompt_library.selection(state)))
    if primary_workspace.agent(config) in ('hermes', 'opencode'):
        controls = [row for row in controls if row['id'] not in ('approvals', 'skills')]
    return controls


def describe_host(config, state):
    """Host-only preferences never enter the embedded sandbox toolbar."""
    from . import editor_controls, advisor_controls, document_search_controls
    advisor = advisor_controls.describe(config)
    documents = document_search_controls.describe(config)
    channels = ([{'id': 'communications', 'label': 'Slack access',
        'fields': [{'key': 'slack', 'label': 'Enable Slack tools', 'type': 'checkbox',
                    'value': options(config.get('options'))['communications']['slack'],
                    'help': 'Lets Pi read channels and threads, search messages, download files and send replies using its configured Slack account.'}],
        'help': 'Changing this permission joins the global review and restarts sandbox processes. Configure tokens separately after Apply; enabling Slack does not copy credentials or verify sign-in.'}]
        if primary_workspace.agent(config) == 'pi' else [])
    controls = describe(config, state)
    for row in controls:
        if row['id'] == 'resources':
            from . import scratch
            row['fields'].append({**SCRATCH_VM.describe(config, state), 'provisioned': scratch.present(state)})
    return [*controls, *([advisor] if advisor else []),
            *([documents] if documents else []),
            *channels,
            {'id':'environment','label':'Environment file','fields':[
                {'key':'env_file','label':'Environment file on this computer','type':'text','value':config.get('env_file') or '', 'browse':{'mode':'file'},
                 'help':'Optional file of literal UPPERCASE_NAME=value entries. Values are read on container start and are not shown in review. Leave empty to disconnect the file.'}]},
            editor_controls.describe(config,state)]


def prepare_environment(config, state, values):
    from . import host_platform, sandbox
    if not isinstance(values,dict) or values.keys() - {'env_file'} or not isinstance(values.get('env_file',''),str):
        raise ValueError('Environment settings accept only the selected file path. Enter its path; file contents are never included in this form.')
    raw = values.get('env_file',config.get('env_file') or '')
    try:
        selected = str(host_platform.resolve_path(raw,strict=True)) if raw else ''
        if selected and (Path(selected) == Path(state).parent.resolve() or Path(state).parent.resolve() in Path(selected).parents):
            raise ValueError('Factory private state cannot be exposed as an environment file')
        sandbox.validate_env(selected)
    except (OSError,ValueError) as error:
        raise ValueError(f'Cannot use environment file {raw!r}: {error}. Select a readable file of literal UPPERCASE_NAME=value entries, or leave the path empty.') from error
    previous = config.get('env_file') or ''
    return {'operation':'update','title':'Environment file',
            'changes':{'env_file':selected} if selected != previous else {},
            'summary':[{'label':'Environment file','type':'text','before':previous,'after':selected}] if selected != previous else []}


def prepare(config, state, section, values):
    """Translate one form into existing CLI inputs, rejecting hidden/unknown keys."""
    from . import browser_features
    if section == 'communications':
        from . import communications
        if primary_workspace.agent(config) != 'pi':
            raise ValueError('Slack tools apply only to Pi sandboxes.')
        if not isinstance(values, dict):
            raise ValueError('Slack access accepts only its displayed permission fields.')
        before = options(config.get('options'))
        after = communications.settings({**before['communications'], **values})
        return {'operation': 'update', 'title': 'Slack access',
            'changes': {'options': {**before, 'communications': after}} if after != before['communications'] else {},
            'summary': [{'label': 'Enable Slack tools', 'type': 'checkbox', 'before': before['communications']['slack'], 'after': after['slack']}]
                       if after != before['communications'] else []}
    if section == 'editor':
        from . import editor_controls
        return editor_controls.prepare(config, state, values)
    if section == 'prompt':
        from . import prompt_controls
        return prompt_controls.prepare(state, values)
    if section == 'document-search':
        from . import document_search_controls
        return document_search_controls.prepare(config, values)
    if section.startswith('model-provider:'):
        from . import provider_controls
        return provider_controls.prepare(config, section, values)
    if section == 'skills':
        return browser_features.prepare_skills(config, values)
    if section == 'web-search' and primary_workspace.uses_inference(primary_workspace.agent(config)) or section.startswith('search-provider:'):
        if primary_workspace.agent(config) not in ('pi', 'hermes'):
            raise ValueError('Search providers apply to Pi sandboxes. Use this agent’s built-in Web Search setting.')
        return browser_features.prepare_search(config, section, values)
    if section.startswith('connector:'):
        from . import connector_controls
        return connector_controls.prepare(config, state, section, values)
    available = groups(config)
    if section not in available:
        raise ValueError(f'Settings section {section!r} is not available for this sandbox. Reload its current settings.')
    title, fields = available[section]
    allowed = {field.key:field for field in fields}
    if section == 'resources':
        allowed[SCRATCH_VM.key] = SCRATCH_VM
    if not isinstance(values, dict) or set(values) - allowed.keys():
        raise ValueError(f'{title} accepts only these settings: {", ".join(allowed)}. Reload the form.')
    changed = {}
    selected_options = options(config.get('options'))
    for key,value in values.items():
        field = allowed[key]
        if key == 'scratch_vm':
            from . import scratch
            policy = scratch.normalize(value)
            if policy != scratch.policy(config):
                changed[key] = policy
            continue
        if field.kind == 'checkbox' and type(value) is not bool:
            raise ValueError(f'{field.label} must be on or off.')
        if field.kind == 'multi' and (not isinstance(value,list) or any(not isinstance(item,str) for item in value)):
            raise ValueError(f'{field.label} must contain a list of its options.')
        if field.kind not in ('checkbox','multi','rows') and not isinstance(value, str):
            raise ValueError(f'{field.label} must be text.')
        if key == 'gpus':
            from . import gpu_access
            value = gpu_access.selection(value)
            if value != gpu_access.selection(config.get('gpus')):
                gpu_access.validate({**config, 'gpus': value})
        if key == 'extra_folders':
            value = folders.prepare_rows(value, config['workspace'], Path(state).parent,
                                         private_paths=[config.get('pi_config')])
        if key == 'local_model_ports':
            value = value.strip()
        if key == 'opencode_searxng_url':
            value = web_access.provider_settings('searxng', {'endpoint': value})['endpoint']
        selected = value if field.kind == 'multi' else [value]
        if field.choices and any(item not in {value for _,value in field.choices} for item in selected):
            raise ValueError(f'Choose {field.label} from its listed options.')
        previous = field.describe(config,state)['value']
        before = sorted(previous) if field.kind == 'multi' else previous
        after = sorted(value) if field.kind == 'multi' else value
        if before != after:
            changed[key] = value
    if section == 'packages':
        from . import system_packages
        packages = system_packages.package_names(values.get('packages','').replace(',',' ').split())
        return {'operation':'install-system-packages', 'packages':packages, 'title':title}
    if (section == 'approvals' and not primary_workspace.uses_inference(primary_workspace.agent(config))) or section == 'web-search':
        changes = changed  # Existing native-client shortcuts, no replacement.
    else:
        changes = {key:value for key,value in changed.items() if not allowed[key].option}
        option_changes = {key:value for key,value in changed.items() if allowed[key].option}
        if option_changes:
            changes['options'] = {**selected_options, **option_changes}
    if 'extra_folders' in changed:
        changes['expected_extra_folders'] = changed['extra_folders']
    summary = []
    for key, value in changed.items():
        field = allowed[key].describe(config, state)
        before, after, kind = field['value'], value, field['type']
        if key == 'extra_folders':
            before, after, kind = folders.captions(before), folders.captions(after), 'textarea'
        if key == 'scratch_vm':
            before, after, kind = '\n'.join(scratch.summary(before)), '\n'.join(scratch.summary(after)), 'textarea'
        summary.append({'label': field['label'], 'before': before, 'after': after, 'type': kind,
                        'choices': field.get('choices', ())})
    return {'operation':'update', 'changes':changes, 'title':title, 'summary':summary}

# New settings must have fields above, a connector adapter declaration, or an
# explicit dedicated flow. The completeness test prevents silent omissions.
DEDICATED_OPTIONS = {
    'approval_model':'Reviewer model discovery and availability checks.',
    'knowledge_embedding':'Document search provider setup.',
    'knowledge_embedding_provider':'Document search provider setup.',
    'knowledge_embedding_url':'Document search provider setup.',
    'knowledge_embedding_model':'Document search provider setup.',
    'communications':'Channel setup and private credentials.',
}
DEDICATED_SETTINGS = {
    'scratch_vm':'Host-only scratch VM permissions and limits under Resources & environment.',
    'advisors':'Advisor selection and sign-in.',
    'env_file':'Host credential environment file selection.',
    'model_providers':'Provider setup, discovery and private credentials.',
    'curlie_list':'Website-list download and version selection.',
}

# These adapters expose compound settings through rendered, reviewed forms.
# Tests require their controls and operations, rather than exempting them.
FEATURE_OPTIONS = {'web_access':'web-search', 'hermes_read_pages':'web-search', 'disabled_skills':'skills'}
FEATURE_SETTINGS = {key:'skills' for key in ('skill_source','skill_path','remove_skills','library_skills')}

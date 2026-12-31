"""Foreground supervision for the same workers used by the TUI."""
from contextlib import contextmanager
from collections import deque
import copy
import errno
from pathlib import Path
import signal
import sys
import tempfile
import threading

from . import (aws_access, connector_settings, creation, editor_settings, folders, host_platform, image_sources,
               operations, operation_locks, primary_workspace, profile_spec,
               sandbox, sandbox_advisors, sandbox_ssh, updating, web_access)
from .cli_support import emit, read_json, redact, remember_secret, silence_closed_stream
from .settings_catalog import NETWORK_VALUES
from .sandbox_options import options, memory_limit, SANDBOX_NAME, SANDBOX_NAME_ERROR
from . import credential_inputs

GATED = ('update-containers', 'update', 'recreate', 'install-system-packages', 'profile-fork', 'profile-apply',
         'service-data-export', 'service-data-restore')
REQUEST_FIELDS = {'profile', 'workspace', 'primary_agent', 'primary_auth', 'network', 'memory', 'gpus', 'scratch_vm',
                  'options', 'editor', 'working_directory', 'extra_folders', 'model_providers',
                  'local_model_ports', 'local_selection', 'repositories', 'ssh', 'aws_access', 'advisors', 'library_skills',
                  'skill_repo', 'skill_path', 'system_prompt', 'connectors', 'allowlist',
                  'subagents', 'env_file', 'pi_config', 'hosted_connections', 'credential_refs', 'engine',
                  'advisor_imports', 'image_source', 'credential_prompts', 'connector_review', 'curlie_list'}
SECRET_FIELDS = credential_inputs.SECRET_FIELDS


class Foreground:
    def __init__(self, controller, *, structured=False):
        self.controller = controller
        self.stream = sys.stderr if structured else sys.stdout
        self.closed = False
        self.cancelling = False

    def cancel(self):
        accepted = self.controller.cancel()
        self.cancelling = self.cancelling or accepted
        return accepted

    def log(self, text):
        if self.closed:
            return
        try:
            print(operations.safe_text(redact(text)), file=self.stream, flush=True)
        except OSError as error:
            if error.errno not in (errno.EPIPE, errno.EIO):
                raise
            self.closed = True
            silence_closed_stream(self.stream)
            self.cancel()

    def progress(self, number, total, label):
        try:
            print(f'Step {number} of {total} · {label}', file=sys.stderr, flush=True)
        except OSError as error:
            if error.errno not in (errno.EPIPE, errno.EIO):
                raise
            silence_closed_stream(sys.stderr)
            self.cancel()

    @contextmanager
    def signals(self):
        previous = {}
        pending = deque()
        finished = threading.Event()
        def request(number, frame):
            # A signal can interrupt a controller while its non-reentrant lock is
            # held. Do not acquire locks or write to buffered streams here.
            pending.append(number)
        def cancel():
            accepted = self.cancel()
            message = ('Cancellation requested; waiting for cleanup.' if accepted else
                       'Cancellation is already in progress; waiting for cleanup.' if self.cancelling else
                       'The operation is applying or finishing; waiting for a consistent result.')
            try:
                print(message, file=sys.stderr, flush=True)
            except OSError as error:
                if error.errno not in (errno.EPIPE, errno.EIO):
                    raise
                silence_closed_stream(sys.stderr)
        def dispatch():
            while not finished.is_set() or pending:
                while pending:
                    pending.popleft()
                    cancel()
                finished.wait(0.05)
        dispatcher = None
        if threading.current_thread() is threading.main_thread():
            for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                previous[number] = signal.signal(number, request)
            dispatcher = threading.Thread(target=dispatch, name='factory-cli-signals')
            dispatcher.start()
        try:
            yield self
        finally:
            finished.set()
            if dispatcher:
                dispatcher.join()
            for number, handler in previous.items():
                signal.signal(number, handler)


def secrets(args, value=None):
    if value is None:
        value = read_json('-') if getattr(args, 'secrets_stdin', False) else {}
    if not isinstance(value, dict) or set(value) - SECRET_FIELDS:
        raise ValueError('Creation secrets must use provider_keys, provider_credentials, local_model_keys, hosted, communication_keys, web_keys, repository_tokens or editor.')
    for field, rows in value.items():
        if not isinstance(rows, dict):
            raise ValueError(f'Creation secrets field {field} must be a JSON object keyed by provider.')
        for provider, choice in rows.items():
            if field in ('provider_keys', 'communication_keys', 'web_keys', 'editor', 'repository_tokens'):
                if not isinstance(choice, str):
                    raise ValueError(f'Creation secrets field {field}.{provider} must be a string.')
                if field == 'editor' and provider != 'password':
                    raise ValueError('Editor credentials must contain only password.')
            elif not isinstance(choice, dict):
                raise ValueError(f'Creation secrets field {field}.{provider} must be an object with credential choices.')
            elif field in ('provider_credentials', 'local_model_keys'):
                unknown = set(choice) - {'key', 'ref', 'label', 'replace'}
                if unknown:
                    raise ValueError(f'Unknown credential choices for {field}.{provider}: ' + ', '.join(sorted(unknown)))
                if any(item is not None and not isinstance(item, str) for item in choice.values()):
                    raise ValueError(f'Credential choices for {field}.{provider} must be strings.')
            elif field == 'hosted':
                if set(choice) - {'key', 'access_key', 'secret_key', 'session_token', 'credential'}:
                    raise ValueError(f'Hosted credentials for {provider} must use key, access_key, secret_key, session_token or credential.')
                for name, item in choice.items():
                    if name == 'credential':
                        if not isinstance(item, dict) or set(item) - {'key', 'ref', 'label', 'replace'}:
                            raise ValueError(f'Hosted credential choice for {provider} must use key, ref, label or replace.')
                        if any(child is not None and not isinstance(child, str) for child in item.values()):
                            raise ValueError(f'Hosted credential choices for {provider} must be strings.')
                    elif not isinstance(item, str):
                        raise ValueError(f'Hosted credential field {provider}.{name} must be a string.')
    for key in ('provider_keys', 'communication_keys', 'web_keys', 'editor', 'repository_tokens'):
        for secret in value.get(key, {}).values():
            remember_secret(secret)
    def register_fields(choice):
        if isinstance(choice, dict):
            for field, child in choice.items():
                if field in ('key', 'access_key', 'secret_key', 'session_token'):
                    remember_secret(child)
                elif isinstance(child, dict):
                    register_fields(child)
    for key in ('provider_credentials', 'local_model_keys', 'hosted'):
        for choice in value.get(key, {}).values():
            register_fields(choice)
    return value


def complete_draft(value, args, *, staged_inputs=None, defaults=None, workspace_receipt=None):
    if not isinstance(value, dict) or set(value) - REQUEST_FIELDS:
        invalid = sorted(set(value) - REQUEST_FIELDS) if isinstance(value, dict) else ['not an object']
        raise ValueError(f'Unknown creation fields: {", ".join(invalid)}. Use the documented CLI creation fields.')
    value = copy.deepcopy(value)
    prompts = credential_inputs.declarations(value.pop('credential_prompts', []))
    if prompts and not getattr(args, 'start', False):
        raise ValueError('Credential prompts require --start so credentials can reach the sandbox. '
                         'Create without credential_prompts to save configuration only.')
    supplied = secrets(args) if getattr(args, 'secrets_stdin', False) else {}
    review = value.pop('connector_review', None)
    curlie_list = value.pop('curlie_list', None)
    for field in ('model_providers', 'hosted_connections', 'credential_refs', 'ssh', 'advisors', 'aws_access'):
        if field in value and not isinstance(value[field], dict):
            raise ValueError(f'Creation field {field} must be a JSON object.')
    for field in ('library_skills', 'extra_folders', 'connectors', 'advisor_imports', 'repositories'):
        if field in value and not isinstance(value[field], list):
            raise ValueError(f'Creation field {field} must be a JSON list.')
    if 'profile' in value and not isinstance(value['profile'], str):
        raise ValueError('Creation field profile must be an installed profile name or folder path.')
    if 'credential_refs' in value and any(not isinstance(ref, str) for ref in value['credential_refs'].values()):
        raise ValueError('credential_refs must map provider IDs to saved key reference strings.')
    baseline = (copy.deepcopy(defaults) if defaults is not None else
                operations.load_defaults() if getattr(args, 'use_defaults', False) else copy.deepcopy(operations.DEFAULT_SETTINGS))
    if not getattr(args, 'use_defaults', False):
        baseline.update(memory=None, primary_agent='pi', primary_auth=primary_workspace.DEFAULT_AUTH,
                        library_skills=[], open_editor=False, editor={**editor_settings.DEFAULTS})
    selected_profile = value.get('profile') or baseline['profile']
    profile = (staged_inputs['profile'] if staged_inputs and selected_profile == staged_inputs['profile']['path']
               else sandbox.load_profile(selected_profile))
    draft = operations.preset(value.get('profile') or baseline['profile'], baseline, profile.get('defaults'))
    if not primary_workspace.uses_inference(primary_workspace.agent(value)):
        draft.update(model_providers={}, local_model_ports=None, subagents=False,
                     allowlist='', env_file='', pi_config='', advisors={},
                     editor={'mode': editor_settings.default_for_agent(primary_workspace.agent(value), draft['engine'])})
        draft['options'] = options({'git_identity': draft['options']['git_identity'],
                                    'website_groups': draft['options']['website_groups']})
    draft.update(copy.deepcopy(value), name=args.name)
    if staged_inputs is not None:
        draft['_frozen_inputs'] = copy.deepcopy(staged_inputs)
    draft['options'] = options(draft.get('options'))
    if isinstance(draft.get('editor'), str):
        draft['editor'] = {**editor_settings.DEFAULTS, 'mode': draft['editor']}
    draft['editor'] = draft.get('editor') or {}
    if not isinstance(draft['editor'], dict):
        editor_settings.validate(draft['editor'])
    if draft['editor'].get('password_hash'):
        raise ValueError('Creation settings cannot contain an editor password hash. '
                         'Use credential_prompts for masked input or editor set --password-stdin.')
    # Check the connection before requesting any keys; the password is resolved below
    # and strict validation runs again before the draft can reach a creation job.
    draft['editor'] = editor_settings.validate(draft['editor'], password_pending=(
        'password' in supplied.get('editor', {}) or any(row['path'] == ('editor', 'password') for row in prompts)))
    draft['open_editor'] = bool(getattr(args, 'open', False))
    draft.setdefault('allowlist', '')
    pending = draft.pop('hosted_connections', {})
    for provider, connection in pending.items():
        if not isinstance(connection, dict) or set(connection) - {'endpoint', 'region', 'method'}:
            raise ValueError('Hosted connection settings must contain only non-secret fields. Supply credentials through --secrets-stdin.')
    if pending:
        from . import hosted_models
        for provider, row in pending.items():
            hosted_models.validate({**row, 'provider': provider})
        draft['_hosted_changes'] = {provider: {**row, 'provider': provider} for provider, row in pending.items()}
    if refs := draft.pop('credential_refs', {}):
        for provider, ref in refs.items():
            if provider in draft.get('_hosted_changes', {}):
                draft['_hosted_changes'][provider]['credential'] = {'ref': ref}
            elif (provider.startswith('local-') and draft.get('local_model_ports')
                  and provider.removeprefix('local-') in {str(port) for port in sandbox.local_model_ports(draft['local_model_ports'])}):
                draft.setdefault('_local_model_keys', {})[provider.removeprefix('local-')] = {'ref': ref}
            else:
                draft.setdefault('_provider_credential_choices', {})[provider] = {'ref': ref}
    draft.setdefault('working_directory', '.')
    draft.setdefault('extra_folders', [])
    draft.setdefault('primary_agent', 'pi')
    if images := getattr(args, 'hermes_images', None):
        from . import image_generation
        if draft['primary_agent'] != 'hermes':
            raise ValueError('Local image generation requires Hermes.')
        draft['options'].update(image_generation.settings(
            dict(image_generation=True, image_port=images[0], image_model=images[1])))
    if draft['primary_agent'] in ('hermes', 'opencode'):
        draft['primary_auth'] = 'login'
        if draft['primary_agent'] == 'hermes':
            draft['options']['browser'] = False
            draft['options']['web_access'] = web_access.hermes_settings(draft['options']['web_access'])
        else:
            draft['options'].update(web_access=web_access.settings({'enabled': False}), voice_input=False)
        if draft.get('network') != 'unrestricted' and draft.get('local_model_ports'):
            rules = sandbox.parse_rules(draft.get('allowlist') or '')
            for port in sandbox.local_model_ports(draft['local_model_ports']):
                if ('local-model.internal', port) not in rules:
                    rules.append(('local-model.internal', port))
            draft['allowlist'] = '\n'.join(f'{host}:{port}' for host, port in rules)
        if draft.get('network') != 'unrestricted':
            from . import voice_input
            draft['allowlist'] = voice_input.allowlist(draft, draft['allowlist'])
    draft.setdefault('primary_auth', primary_workspace.DEFAULT_AUTH)
    if 'model_providers' not in value and draft.get('local_model_ports'):
        draft['model_providers'] = {**draft.get('model_providers', {}), 'local': {}}
    if 'local_selection' in draft:
        from . import local_chat
        if not getattr(args, 'start', False):
            raise ValueError('Selecting a model requires --start. Remove local_selection to save configuration only.')
        if (not primary_workspace.uses_inference(primary_workspace.agent(draft))
                or 'local' not in draft['model_providers']):
            raise ValueError('Select a local model for Pi, Hermes or OpenCode with the local provider enabled.')
        draft['_local_selection'] = local_chat.selection(draft.pop('local_selection'), draft.get('local_model_ports'))
    primary_workspace.agent(draft)
    if draft['primary_auth'] not in ('copy', 'login'):
        raise ValueError('primary_auth must be copy or login.')
    imports = draft.pop('advisor_imports', [])
    if any(provider not in ('codex', 'claude', 'agy') for provider in imports):
        raise ValueError('advisor_imports must list codex, claude or agy.')
    if imports:
        if not primary_workspace.uses_inference(primary_workspace.agent(draft)):
            raise ValueError('Advisor sign-in imports apply to Pi sandboxes.')
        if set(imports) - set(draft.get('advisors', {}).get('providers', [])):
            raise ValueError('Each advisor_imports entry must also be enabled in advisors.providers.')
        draft['_advisor_imports'] = imports
    if not draft.get('workspace'):
        raise ValueError('A workspace is required. Use --workspace PATH or set workspace in --config.')
    try:
        if workspace_receipt is not None:
            from . import creation_workspace
            creation_workspace.check(draft['workspace'], workspace_receipt)
            draft['_new_workspace'] = workspace_receipt
        else:
            draft['workspace'] = str(host_platform.resolve_path(draft['workspace'], strict=True))
    except FileNotFoundError as error:
        raise ValueError(f'Workspace {draft["workspace"]!r} does not exist. Choose an existing project folder.') from error
    if draft.get('env_file'):
        draft['env_file'] = str(host_platform.resolve_path(draft['env_file'], strict=True))
    if draft.get('model_providers') is None:
        draft['model_providers'] = {}
    validate_draft(draft)
    grants = draft.pop('connectors', [])
    if grants:
        ids, selected = connector_settings.parse_cli_grants(grants)
        draft['connector_ids'] = ids
        draft['connector_operations'] = selected
    if review is not None:
        if not isinstance(review, dict) or set(review) != {'routes', 'agent_instructions', 'operations'}:
            raise ValueError('connector_review must contain routes, agent_instructions and operations from the selected connector grants.')
        draft.update(_connector_routes=review['routes'], _connector_instructions=review['agent_instructions'],
                     connector_operations=review['operations'])
    if curlie_list is not None:
        if not isinstance(curlie_list, str):
            raise ValueError('curlie_list must identify a downloaded Curlie revision.')
        draft['_curlie_list'] = curlie_list
    if prompts:
        supplied = secrets(args, credential_inputs.collect(prompts, supplied))
    if prompts or getattr(args, 'secrets_stdin', False):
        args._creation_secrets = supplied
    if 'password' in supplied.get('editor', {}):
        password = supplied['editor']['password']
        if not password:
            raise ValueError('Editor password is empty. Enter a password or remove its credential prompt.')
        draft['editor']['password_hash'] = editor_settings.password_hash(password)
    draft['editor'] = editor_settings.validate(draft.get('editor'))
    return draft


def validate_draft(draft, state_root=None):
    image_sources.choice(draft['image_source'])
    if draft['network'] not in NETWORK_VALUES:
        raise ValueError(f'Unknown network mode {draft["network"]!r}. Choose allowlist, public-web or unrestricted.')
    memory_limit(draft.get('memory'))
    from . import gpu_access
    draft['gpus'] = gpu_access.selection(draft.get('gpus'))
    if 'scratch_vm' in draft:
        from . import scratch
        draft['scratch_vm'] = scratch.normalize(draft['scratch_vm'])
    gpu_access.validate(draft)
    if type(draft.get('subagents')) is not bool:
        raise ValueError('subagents must be true or false.')
    if draft['network'] == 'unrestricted':
        draft['allowlist'] = ''
    if receipt := draft.get('_new_workspace'):
        from . import creation_workspace
        creation_workspace.check(draft['workspace'], receipt)
        if draft.get('working_directory', '.') != '.':
            raise ValueError('A new workspace starts in its root folder. Choose an existing workspace for another starting folder.')
    else:
        draft['workspace'] = str(sandbox.directory(draft['workspace']))
    if not primary_workspace.uses_inference(primary_workspace.agent(draft)) and any(draft.get(field) for field in
            ('model_providers', 'local_model_ports', 'pi_config', 'advisors', 'subagents',
             '_hosted_changes', '_provider_credential_choices')):
        raise ValueError('Model providers, local models, Pi configuration, advisors and subagents apply only to Pi sandboxes.')
    if state_root is None:
        return
    workspace = Path(draft['workspace'])
    if host_platform.comparison_path(workspace) in (Path('/'), host_platform.comparison_path(Path.home())):
        raise ValueError('Choose a project directory, not / or your home directory.')
    shared = sandbox.directory(draft['pi_config']) if draft.get('pi_config') else None
    pairs = [(workspace, Path(state_root))]
    if shared:
        pairs += [(workspace, shared), (shared, Path(state_root))]
    if any(folders.overlaps(first, second) for first, second in pairs):
        raise ValueError('Workspace, shared Pi config, and the entire Factory state root must be separate, non-nested directories. Choose a project folder outside Factory’s private state.')
    if not draft.get('_new_workspace'):
        folders.working_directory(workspace, draft.get('working_directory', '.'))
    folders.validate_config(draft, state_root, saved=bool(draft.get('_reviewed_folders')))
    if not primary_workspace.uses_inference(primary_workspace.agent(draft)):
        primary_workspace.validate_mounts(draft, state_root)
    sandbox.validate_env(draft.get('env_file'), state_root=state_root, canonical=bool(draft.get('_reviewed_folders')))
    from . import repositories
    repositories.settings(draft.get('repositories'))
    if draft.get('ssh'):
        sandbox_ssh.validate(draft['ssh'])
    if draft.get('advisors'):
        sandbox_advisors.validate(draft['advisors'])
    if draft.get('aws_access'):
        aws_access.settings(draft['aws_access'])
    rules = sandbox.parse_rules(draft.get('allowlist', ''))
    if shared and draft.get('network') == 'allowlist':
        sandbox.validate_models(shared, rules, strict=False)
    sandbox.configure_local_gateway(dict(draft), draft.get('local_model_ports'), rules)
    staged = draft.get('_frozen_inputs', {}).get('profile')
    profile = staged if staged and draft['profile'] == staged['path'] else sandbox.load_profile(draft['profile'])
    if not profile_spec.compatible(profile, primary_workspace.agent(draft)):
        raise ValueError(f'Profile {profile["name"]!r} does not support {primary_workspace.AGENTS[primary_workspace.agent(draft)]}. Choose a compatible profile.')


def from_arguments(args, *, opened=None):
    if args.config == '-' and args.secrets_stdin:
        raise ValueError('Use a creation file when reading credentials from stdin; stdin cannot contain both documents.')
    value = read_json(args.config) if args.config else {}
    if not isinstance(value, dict):
        raise ValueError('Creation configuration must be a JSON object.')
    supplied = getattr(args, '_supplied', set())
    def choose(field, flag, arg=None):
        if flag in supplied or (opened is None and not args.config and not args.use_defaults and getattr(args, arg or field, None) is not None):
            value[field] = getattr(args, arg or field)
    for field, flag in (('workspace','--workspace'),('profile','--profile'),('primary_agent','--primary-agent'),
                        ('primary_auth','--primary-auth'),('network','--network'),('memory','--memory'),
                        ('working_directory','--working-directory'),('local_model_ports','--local-model-ports'),
                        ('env_file','--env-file'),('pi_config','--pi-config'),('skill_path','--skill-path'),
                        ('image_source','--image-source')):
        choose(field, flag)
    if getattr(args, 'gpu', None) is not None:
        value['gpus'] = args.gpu
    if getattr(args, 'scratch_lifecycle', None) or getattr(args, 'scratch_vm', None):
        from .cli_scratch import creation_policy
        value['scratch_vm'] = creation_policy(args, value.get('scratch_vm'))
    if args.engine != 'auto' or '--engine' in supplied:
        value['engine'] = args.engine
    # Resolve engine precedence separately from the other saved creation choices.
    engine = value.pop('engine', args.engine if opened is None and (not args.use_defaults or '--engine' in supplied) else None)
    for field, attribute in (('options','options_file'),('extra_folders','folders_file'),
                             ('model_providers','providers_file'),('ssh','ssh_file'),('repositories','repositories_file'),
                             ('aws_access','aws_access_file'),('system_prompt','system_prompt_file')):
        path = getattr(args, attribute, None)
        if path:
            value[field] = read_json(path)
    if args.connector_review_file:
        value['connector_review'] = read_json(args.connector_review_file)
    if args.curlie_list:
        value['curlie_list'] = args.curlie_list
    if args.model_provider:
        value['model_providers'] = {name: {} for name in args.model_provider}
    elif opened is None and not args.config and args.local_model_ports and not args.providers_file:
        value['model_providers'] = {'local': {}}
    if opened is not None and 'options' in value and not isinstance(value['options'], dict):
        raise ValueError('Import options must be a JSON object of the settings to change.')
    selected = dict(value.get('options') or {})
    for key in ('knowledge_embedding','knowledge_embedding_url','knowledge_embedding_model','browser'):
        setting = getattr(args, key, None)
        if setting is not None:
            selected[key] = setting
    if selected:
        value['options'] = selected
    if args.subagents is not None:
        value['subagents'] = args.subagents
    if args.editor:
        if opened is not None and isinstance(value.get('editor'), dict):
            value['editor']['mode'] = args.editor
        else:
            value['editor'] = args.editor
    if value.get('network') == 'unrestricted':
        value['allowlist'] = ''
    elif args.allowlist:
        value['allowlist'] = host_platform.local_path(args.allowlist).read_text()
    elif args.allow_domain:
        value['allowlist'] = '\n'.join(args.allow_domain)
    if args.skill:
        value['library_skills'] = args.skill
    if args.skill_source:
        value['skill_repo'] = args.skill_source
    if args.advisor:
        value['advisors'] = {'providers': args.advisor}
    if args.connector:
        value['connectors'] = args.connector
    source = None
    if args.reuse_config_revision and not args.reuse_from:
        raise ValueError('--reuse-config-revision requires --reuse-from NAME.')
    if args.reuse_editable_profile and not args.reuse_from:
        raise ValueError('--reuse-editable-profile requires --reuse-from NAME.')
    if args.reuse_from and (args.reuse_config_revision or args.reuse_editable_profile):
        if not SANDBOX_NAME.fullmatch(args.reuse_from):
            raise ValueError(f'Invalid source sandbox {args.reuse_from!r}. {SANDBOX_NAME_ERROR}')
        manager = operations.Service(host_platform.resolve_path(args.state_dir))
        with operation_locks.sandbox(args.reuse_from, 'copy settings from'):
            source = sandbox.recover_profile(manager.config(args.reuse_from), manager.state / args.reuse_from)
            if args.reuse_config_revision and args.reuse_config_revision != sandbox.config_revision(source):
                raise ValueError(f'Sandbox {args.reuse_from} changed after these commands were generated. '
                                 'Open CLI commands again to use its current saved packages.')
    if args.reuse_editable_profile:
        if not source.get('editable_profile'):
            raise ValueError(f'Sandbox {args.reuse_from} has no editable profile folder to share. Make its profile editable first.')
        selected_profile = value.get('profile') or source['profile']['path']
        if selected_profile != source['profile']['path']:
            raise ValueError('Sharing requires the source sandbox’s applied profile. Omit --profile or select its saved profile path.')
        value['profile'] = selected_profile
    if opened is not None:
        from . import settings_transfer
        value = settings_transfer.creation_settings(opened, value)
        if engine is None:
            engine = value.get('engine', 'auto')
    draft = complete_draft(value, args, staged_inputs=opened.inputs if opened else None)
    if opened is not None:
        draft['_settings_archive'] = {'path': str(host_platform.resolve_path(args.from_settings)),
                                      'sha256': opened.digest, 'settings': copy.deepcopy(opened.settings)}
    draft['engine'] = sandbox.choose_engine(engine or draft['engine'], quiet=True)
    if 'editor' not in value and not args.use_defaults:
        draft['editor']['mode'] = editor_settings.default_for_agent(primary_workspace.agent(draft), draft['engine'])
    if getattr(args, 'hermes_hosted_connectors', None) is not None:
        if primary_workspace.agent(draft) != 'hermes':
            raise ValueError('Hosted connectors require a Hermes sandbox.')
        draft['options']['hermes_hosted_connectors'] = args.hermes_hosted_connectors
    if getattr(args, 'hermes_mobile_port', None) is not None:
        draft['editor'] = editor_settings.validate({**draft['editor'], 'hermes_mobile': True,
                                                    'hermes_mobile_port': args.hermes_mobile_port})
    editor_settings.check_mobile(draft, draft['editor'])
    draft['reuse_from'] = args.reuse_from
    draft['remove_skills'] = args.omit_skill
    if args.reuse_config_revision:
        draft['_reuse_config_revision'] = args.reuse_config_revision
    if args.reuse_editable_profile:
        draft.update(source_editable_profile=source.get('editable_profile'), share_editable_profile=True,
                     reused_profile=source.get('profile'),
                     _reuse_config_revision=args.reuse_config_revision or sandbox.config_revision(source))
    return draft


def attach_secrets(draft, value):
    for public, internal in (('provider_keys','_provider_keys'),('provider_credentials','_provider_credential_choices'),
                             ('local_model_keys','_local_model_keys'),('communication_keys','_communication_keys'),
                             ('repository_tokens','_repository_tokens')):
        if public in value:
            draft[internal] = {**draft.get(internal, {}), **value[public]}
    if value.get('hosted'):
        from . import hosted_models
        hosted = {}
        for provider, row in value['hosted'].items():
            merged = {**draft.get('_hosted_changes', {}).get(provider, {}), **row, 'provider': provider}
            hosted_models.validate(merged)
            hosted[provider] = merged
        draft['_hosted_changes'] = {**draft.get('_hosted_changes', {}), **hosted}
    if value.get('editor') and not draft.get('editor', {}).get('password_hash'):
        draft['editor'] = editor_settings.validate({**draft.get('editor', {}),
            'password_hash': editor_settings.password_hash(value['editor']['password'])})
    return value.get('web_keys')


def start_creation(args, draft, secret_values=None):
    manager = operations.Service(host_platform.resolve_path(args.state_dir))
    if not SANDBOX_NAME.fullmatch(args.name):
        raise ValueError(SANDBOX_NAME_ERROR)
    values = secret_values if secret_values is not None else getattr(args, '_creation_secrets', None)
    if values is None:
        values = secrets(args)
    if not primary_workspace.uses_inference(primary_workspace.agent(draft)) and any(value for field, value in values.items() if field not in ('editor', 'repository_tokens')):
        raise ValueError('Pi model, Web Search and Slack credentials apply only to Pi sandboxes. Use primary-login for this coding agent.')
    keys = attach_secrets(draft, values)
    from . import repositories
    configured = repositories.public_connections(draft)
    normalized_tokens = {}
    from .connectors.companion.repository_store import validate_token
    for project, token in draft.get('_repository_tokens', {}).items():
        identifier = project if project in configured else repositories.identifier(repositories.find(draft, project))
        validate_token(token)
        normalized_tokens[identifier] = token
    if normalized_tokens:
        draft['_repository_tokens'] = normalized_tokens
    if archive := draft.get('_settings_archive'):
        from . import settings_transfer
        settings_transfer.check_start(draft, archive['path'])
    validate_draft(draft, manager.state)
    if getattr(args, 'use_defaults', False) and primary_workspace.agent(draft) in ('pi', 'hermes'):
        defaults_keys = operations.default_search_keys(draft['options']['web_access'])
        keys = {**defaults_keys, **(keys or {})}
    if primary_workspace.uses_inference(primary_workspace.agent(draft)):
        for provider, row in draft['options']['web_access']['providers'].items():
            row['has_key'] = bool((keys or {}).get(provider))
    conflicts = manager.check_creation(draft)
    if conflicts.containers or conflicts.volumes or conflicts.networks:
        print(conflicts.describe(), file=sys.stderr)
        approved = args.replace_conflicts
        if not approved and sys.stdin.isatty():
            print('Delete these exact conflicting resources? This permanently deletes their private data. [y/N] ', end='', file=sys.stderr, flush=True)
            approved = sys.stdin.readline().strip().lower() in ('y','yes')
        if not approved:
            raise ValueError('Creation conflicts remain. Choose another name or use --replace-conflicts to approve the exact listed resources.')
        manager.check_creation(draft, conflicts).require_available()
    controller = creation.Creation()
    foreground = Foreground(controller, structured=args.json)
    controller.progress = foreground.progress
    try:
        with foreground.signals():
            result = manager.create(draft, keys, foreground.log, cancellation=controller)
            if isinstance(result, str) and result:
                raise ValueError(result)
    except creation.Cancelled as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(130) from None
    if args.open:
        sandbox.open_selected(manager.config(args.name), manager.state / args.name)
    if args.json:
        emit(args, {'name': args.name, 'status': 'ready'})


def copy_sandbox(args):
    manager = operations.Service(host_platform.resolve_path(args.state_dir))
    if not SANDBOX_NAME.fullmatch(args.source):
        raise ValueError(SANDBOX_NAME_ERROR)
    with operation_locks.sandbox(args.source, 'copy settings from'):
        state = manager.state / args.source
        config = sandbox.recover_profile(manager.config(args.source), state)
        draft = operations.copy_draft({'name': args.source, 'config': config}, manager.state)
        if args.primary_agent:
            draft = operations.copy_for_agent(draft, args.primary_agent)
        if args.profile:
            draft['profile'] = args.profile
        if isinstance(draft.get('model_providers'), list):
            draft['model_providers'] = {row['name']: row.get('settings', {}) for row in draft['model_providers']}
        if args.share_editable_profile and not draft.get('source_editable_profile'):
            raise ValueError(f'Sandbox {args.source} has no editable profile folder to share. Copy without --share-editable-profile or make its profile editable first.')
        if args.share_editable_profile and not operations.shares_editable_profile({
                **draft, 'share_editable_profile': True}):
            raise ValueError('Sharing requires the source sandbox’s applied profile. Omit --profile or use its saved profile path.')
        draft.update(name=args.name, workspace=args.workspace or config['workspace'], open_editor=args.open,
                     share_editable_profile=args.share_editable_profile)
        draft['editor'] = editor_settings.copy_choice(draft['editor'])
        if args.include_web_search_keys and primary_workspace.agent(draft) not in ('pi', 'hermes'):
            raise ValueError('--include-web-search-keys applies only to Pi or Hermes copies.')
        source_keys = manager.search_keys(args.source) if args.include_web_search_keys else None
    if source_keys:
        # Same endpoint matching as the TUI; no workstation default keys are inherited.
        settings = options(config.get('options'))['web_access']
        source_keys = web_access.matching_keys(source_keys, settings) if primary_workspace.agent(draft) in ('pi', 'hermes') else {}
        for provider, row in draft['options']['web_access']['providers'].items():
            row['has_key'] = bool(source_keys.get(provider))
    else:
        source_keys = None
    if notice := draft.get('_voice_copy_notice'):
        print(notice, file=sys.stderr)
    # Preserve the same immutable source snapshot through creation, rechecked by create --reuse-from.
    original_secrets = secrets(args)
    if source_keys:
        original_secrets['web_keys'] = {**source_keys, **original_secrets.get('web_keys', {})}
    # Read stdin once. start_creation accepts the parsed document through this local binding.
    start_creation(args, draft, original_secrets)


def supervise(args):
    if not SANDBOX_NAME.fullmatch(args.name):
        raise ValueError(SANDBOX_NAME_ERROR)
    manager = operations.Service(host_platform.resolve_path(args.state_dir))
    command = [args.command, args.name]
    for field, flag in (('settings_file','--settings-file'),('profile','--profile'),('directory','--directory'),
                        ('scope','--scope'),('revision','--revision'),('settings_revision','--settings-revision'),('saved','--saved'),('volume','--volume'),
                        ('output','--output'),('service','--service'),('image_source','--image-source')):
        value = getattr(args, field, None)
        if value is not None:
            command += [flag, str(value)]
    if images := getattr(args, 'hermes_images', None):
        command += ['--hermes-images', *images]
    if getattr(args, 'no_hermes_images', False):
        command.append('--no-hermes-images')
    for field in ('browser','subagents','hermes_hosted_connectors'):
        value = getattr(args, field, None)
        if value is not None:
            command += ['--' + ('' if value else 'no-') + field.replace('_', '-')]
    if args.command == 'install-system-packages':
        command += args.packages
    controller = updating.Update(cooperative=args.command in ('update-containers','profile-fork','profile-apply','service-data-export','service-data-restore'))
    foreground = Foreground(controller, structured=args.json)
    controller.progress = foreground.progress
    with tempfile.TemporaryDirectory(prefix='factory-cli-input-') as temporary:
        if args.command == 'update' and args.settings_file == '-':
            path = Path(temporary) / 'settings.json'
            from .sandbox_options import write_json
            write_json(path, read_json('-'))
            command[command.index('--settings-file') + 1] = str(path)
        try:
            with operation_locks.sandbox(args.name, args.command), foreground.signals():
                manager.run_update(command, foreground.log, controller)
        except updating.UpdateCancelled as error:
            print(str(error), file=sys.stderr)
            raise SystemExit(130) from None
    if args.json:
        emit(args, {'name': args.name, 'operation': args.command, 'status': 'complete'})


def update_input(args):
    if images := getattr(args, 'hermes_images', None):
        return dict(image_generation=True, image_port=images[0], image_model=images[1])
    if getattr(args, 'no_hermes_images', False):
        return {'image_generation': False}
    if args.hermes_hosted_connectors is not None:
        return {'hermes_hosted_connectors': args.hermes_hosted_connectors}
    return read_json(args.settings_file)


def export_settings(args):
    from . import settings_transfer
    output = host_platform.local_path(args.output).absolute()
    result = settings_transfer.export(host_platform.resolve_path(args.state_dir) / args.name, output)
    print(f'Exported settings to {output}\nSHA256 {result["sha256"]}')
    for notice in result['notices']:
        print(notice)


def inspect_settings(args):
    from . import settings_archive, settings_catalog, settings_projection, settings_transfer
    with settings_archive.open_settings(host_platform.resolve_path(args.file)) as opened:
        result = settings_transfer.inspect(opened)
    if args.json:
        return emit(args, result)
    settings = result['settings']
    print(f'Container profile: {result["software"]}')
    print(f'Coding agent: {primary_workspace.AGENTS[primary_workspace.agent(settings)]}')
    print(f'Network: {settings_catalog.network_mode_label(settings["network"])}')
    for label, names in (('Services', result['services']), ('Skills', result['skills']),
                         ('Model providers', settings.get('model_providers')),
                         ('Hosted connections', settings.get('hosted_connections')),
                         ('Git repositories', [row['url'] for row in settings.get('repositories', [])]),
                         ('Connectors', settings.get('connectors'))):
        if names:
            print(f'{label}: {", ".join(names)}')
    print('Choose a sandbox name and workspace on this computer.')
    for message in settings_projection.unresolved(result['requirements'], {}):
        print(message)
    for notice in result['notices']:
        print(notice)
    print(f'SHA256 {result["sha256"]}')


@contextmanager
def creation_draft(args):
    if not args.from_settings:
        yield from_arguments(args)
        return
    from . import settings_archive
    if args.use_defaults or args.reuse_from or args.frozen_inputs:
        raise ValueError('Choose one settings source. Remove --use-defaults, --reuse-from or --frozen-inputs when using --from-settings.')
    with settings_archive.open_settings(host_platform.resolve_path(args.from_settings), args.settings_digest) as opened:
        yield from_arguments(args, opened=opened)


def register(sub):
    p = sub.add_parser('export-settings', help='Export sandbox settings and its applied container profile')
    p.add_argument('name')
    p.add_argument('--output', metavar='FILE', required=True)
    p.set_defaults(cli_handler=export_settings)
    p = sub.add_parser('inspect-settings', help='Inspect a portable settings archive')
    p.add_argument('file', metavar='FILE')
    p.add_argument('--json', action='store_true')
    p.set_defaults(cli_handler=inspect_settings)
    p = sub.add_parser('copy', help='Create a sandbox from an existing sandbox’s settings')
    p.add_argument('source'); p.add_argument('name'); p.add_argument('--workspace')
    p.add_argument('--primary-agent', choices=primary_workspace.AGENTS)
    p.add_argument('--profile', help='Choose another compatible profile; omitted uses the source’s applied profile')
    p.add_argument('--share-editable-profile', action='store_true'); p.add_argument('--include-web-search-keys', action='store_true')
    p.add_argument('--open', action='store_true'); p.add_argument('--secrets-stdin', action='store_true')
    p.add_argument('--replace-conflicts', action='store_true'); p.add_argument('--json', action='store_true')
    p.set_defaults(cli_handler=copy_sandbox)

"""Explicit public projections and settings workflows for the local manager."""
from contextlib import contextmanager
import json
import hmac
import secrets
import time

from . import manager_jobs, operation_locks, operations, primary_workspace, settings_batch, settings_catalog, settings_controls, settings_jobs, settings_plan
from .manager_store import Store, identifier, sandbox_instance
from .sandbox_options import SANDBOX_NAME

# Section ownership follows the shared settings catalog for the selected agent.
SECTION_CATEGORY = {
    'opencode-provider': 'network-settings', 'network': 'network-settings', 'destinations': 'network-settings', 'web-search': 'network-settings',
    'hermes-connectors': 'network-settings',
    'approvals': 'approval-settings', 'features': 'agent-tools', 'browser': 'primary-browser',
    'models': 'models', 'provider-plugins': 'models', 'resources': 'resources', 'directory': 'folders', 'skills': 'skills',
    'packages': 'resources', 'profile': 'resources', 'connectors': 'connectors',
    'prompt': 'system-prompt', 'editor':'editor-settings', 'environment':'resources', 'advisors':'advisors',
    'document-search': 'document-search',
    'communications': 'communications',
}
PUBLIC_REVIEW = ('id', 'title', 'operation', 'notes', 'runtime_effect', 'summary', 'packages',
                 'groups', 'review_groups', 'sections', 'information', 'can_apply')


class Application:
    def __init__(self, root, *, service=None):
        self.store = Store(root)
        self.service = service or operations.Service(self.store.root)
        self._setup = None
        # Never persisted or inherited by workers. An unadmitted credential
        # review must be repeated after this controller is restarted.
        self._credential_review_key = secrets.token_bytes(32)

    def close(self):
        self.service.close()

    def folders(self, body):
        from . import manager_folders
        return manager_folders.listing(self.store.root, body)

    def defaults_metadata(self):
        from . import manager_defaults
        return manager_defaults.metadata(self)

    def defaults_draft(self, body):
        from . import manager_defaults
        return manager_defaults.save_draft(self, body)

    def defaults_review(self, body, session):
        from . import manager_defaults
        return manager_defaults.preview(self, body, session)

    def defaults_apply(self, body, session):
        from . import manager_defaults
        return manager_defaults.apply(self, body, session)

    def diagnose(self, name, body):
        if set(body) != {'instance'} or not body['instance']:
            raise ValueError('Choose the current sandbox before running Diagnose.')
        with self.sandbox(name, body['instance']):
            return self.service.diagnose(name)

    def activity(self, body):
        from . import recent_activity, activity_archive
        root = self.store.root
        if body.get('view') == 'saved' and set(body) <= {'view', 'search', 'number'}:
            return activity_archive.listing(root, search=body.get('search', ''), number=body.get('number', 1))
        allowed = {'name', 'identity', 'kind', 'outcome', 'search', 'number', 'saved', 'instance'}
        if set(body) - allowed or any(not isinstance(value, str) for key, value in body.items() if key != 'number'):
            raise ValueError('Invalid activity filters.')
        filters = dict(body)
        instance = filters.pop('instance', '')
        if instance:
            state = self.state(filters.get('name', ''))
            if sandbox_instance(state) != identifier(instance):
                raise ValueError('Sandbox changed. Reopen Activity.')
        result = recent_activity.query(root, **filters)
        if instance and sandbox_instance(state) != instance:
            raise ValueError('Sandbox changed. Reopen Activity.')
        return result

    def remove_activity(self, body):
        from . import activity_archive
        if set(body) != {'id', 'confirmation'}:
            raise ValueError('Confirm one saved copy to delete.')
        return activity_archive.remove(self.store.root, identifier(body['id']), identifier(body['confirmation']))

    def diagnostics(self, name):
        from . import manager_diagnostics
        return manager_diagnostics.metadata(self, name)

    def maintenance(self, name, body):
        from . import manager_maintenance
        if set(body) != {'instance'}:
            raise ValueError('Choose the sandbox instance whose maintenance actions you want to view.')
        return manager_maintenance.metadata(self, name, identifier(body['instance']))

    def terminal_handoff(self, name, body):
        from . import manager_maintenance
        return manager_maintenance.handoff(self, name, body)

    def maintenance_status(self, name, body):
        from . import manager_maintenance
        return manager_maintenance.status(self, name, body)

    async def mcp_connections(self, name, body):
        from . import manager_maintenance
        return await manager_maintenance.read_mcp(self, name, body)

    async def container_logs(self, name, body):
        from . import manager_diagnostics
        return await manager_diagnostics.logs(self, name, body)

    def library(self):
        from . import manager_library
        return manager_library.metadata(self)

    def aws_library(self):
        from . import manager_aws
        return manager_aws.metadata(self)

    def skill_library(self):
        from . import manager_skills
        return manager_skills.metadata(self)

    def skill_discovery(self, key):
        from . import manager_skills
        return manager_skills.result(self.store, key)

    def library_draft(self, body):
        from . import manager_library
        return manager_library.save_draft(self, body)

    def library_review(self, body, session):
        from . import manager_library
        return manager_library.preview(self, body, session)

    def library_apply(self, body, session):
        from . import manager_library
        return manager_library.apply(self, body, session)

    def state(self, name):
        if not isinstance(name, str) or not SANDBOX_NAME.fullmatch(name):
            raise ValueError('Choose a saved sandbox by its listed name; directory paths are not sandbox names.')
        state = self.store.root / name
        if state.is_symlink() or not state.is_dir():
            raise ValueError(f'Sandbox {name!r} is not saved in this Factory state root. Refresh the sandbox list.')
        return state

    def instance(self, state):
        return sandbox_instance(state, create=True)

    @contextmanager
    def sandbox(self, name, expected=None):
        with operation_locks.sandbox(name, 'use the web manager for'):
            state = self.state(name)
            config = self.service.config(name)
            generation = self.instance(state)
            if expected is not None and expected != generation:
                raise ValueError(f'Sandbox {name!r} was recreated. Your previous draft is kept; open its current settings before making changes.')
            yield state, generation, config

    def inventory(self, *, polling=False):
        from . import editor_settings, scratch
        result = []
        from . import container_batch, library_updates
        records = self.service.inventory(recover_requests=False)
        packages = library_updates.inventory(records)
        for row in records:
            config = row.get('config', {})
            name = row['name']
            request = row.get('settings_request') or {}
            client = {}
            if row.get('creation') == 'interrupted':
                from . import manager_creation_cleanup
                try:
                    with operation_locks.sandbox(name, 'read interrupted creation ownership for'):
                        try:
                            generation = manager_creation_cleanup.incomplete_instance(self.store, name)
                            client = {'creation_instance': generation}
                        except manager_creation_cleanup.ResourcesReady:
                            current = self.service.config(name)
                            from .manager_lifecycle import validate_config
                            validate_config(current, name)
                            client = {'instance': self.instance(self.state(name))}
                except operation_locks.LockBusy:
                    client = {'client_busy': True}
                except (ValueError, OSError) as error:
                    client = {'client_error': str(error)}
            elif config.get('engine') in ('podman', 'docker') and not row.get('creation'):
                try:
                    with operation_locks.sandbox(name, 'read the selected client for'):
                        state = self.state(name)
                        client = {'default_client': editor_settings.load(state)['mode'], 'instance': self.instance(state)}
                        if scratch.rules.enabled(config) or scratch.present(state):
                            client['scratch_vm'] = True
                except operation_locks.LockBusy:
                    client = {'client_busy': True}
                except (ValueError, OSError) as error:
                    client = {'client_error': str(error)}
            if row.get('choose_model') and 'instance' in client:
                client['choose_model'] = True
            result.append({'name': name, **client, 'library_updates': row.get('library_updates', 0), 'workspace': row.get('workspace', ''),
                           'engine': row.get('engine', config.get('engine', 'Unknown')),
                           'agent': primary_workspace.agent(config) if config.get('engine') in ('podman', 'docker') else '', 'profile': row.get('profile', ''),
                           'status': row.get('dev', 'unknown'), 'creation': row.get('creation'),
                           **({'gateway_down': True} if operations.gateway_down(row) else {}),
                           'error': row.get('error') or row.get('inspection_error'),
                           'request': {key: request[key] for key in
                                       ('id', 'state', 'attention', 'label', 'summary', 'status_label') if key in request}})
        from . import host_platform
        # An automatic inventory refresh must not start an engine process every five seconds.
        if self._setup is None or not polling:
            self._setup = {'setup_issues': host_platform.setup_issues(),
                           'setup_platform': host_platform.setup_platform()}
        return {'sandboxes': result, 'factory_updates': container_batch.summary(records), 'library': packages, 'root': self.store.identity, 'jobs': self.jobs(), **self._setup,
                'capabilities': {'settings': True, 'apply': True, 'lifecycle': True, 'creation': True}}

    def scratch_vms(self):
        import shlex
        from . import cli_recipes, scratch
        rows = scratch.inventory(self.store.root)
        for row in rows:
            if row['ready']:
                # The terminal receiving the clipboard may have a different PATH.
                row['command'] = shlex.join([*cli_recipes.command(absolute=True), '--state-dir', str(self.store.root),
                                             'scratch', 'ssh', row['name']])
        return rows

    def scratch_status(self, name, body):
        from . import scratch
        if set(body) != {'instance'}:
            raise ValueError('Choose the sandbox instance whose scratch VM you want to view.')
        with self.sandbox(name, identifier(body['instance'])) as (state, _, _):
            status = scratch.status(state)
            return {key: status[key] for key in ('state', 'revision', 'ready', 'ssh', 'policy', 'size',
                                                 'internet', 'ports', 'error', 'dispatcher')}

    def settings(self, name):
        with self.sandbox(name) as (state, generation, config):
            controls = settings_controls.describe_host(config, state)
            agent = primary_workspace.agent(config)
            categories = settings_catalog.categories(agent)
            sections = SECTION_CATEGORY
            sign_in = {}
            if not primary_workspace.uses_inference(agent):
                sections = {**sections, 'approvals': 'primary-approvals'}
                sign_in = {'sign_in': {'label': primary_workspace.AGENTS[agent],
                                       'can_copy': primary_workspace.can_copy_sign_in(agent)}}
            def annotate(rows, inherited=None):
                for row in rows:
                    row['category'] = inherited or sections.get(row['id'], 'connectors' if row['id'].startswith('connector:') else 'network-settings')
                    annotate(row.get('children', []), row['category'])
            annotate(controls)
            return {'name': name, 'instance': generation, 'revision': settings_plan.revision(state),
                    'categories': [{'id': key, 'label': value.label} for key, value in categories.items()],
                    **sign_in,
                    'controls': controls,
                    'drafts': [{key: row[key] for key in ('id', 'revision', 'updated', 'instance')}
                               for row in self.store.list('drafts') if row['name'] == name]}

    def safe_sections(self, config, state, sections):
        """Only advertised non-credential fields may enter durable draft storage."""
        if not isinstance(sections, list) or any(not isinstance(row, dict) or set(row) != {'section', 'values'} for row in sections):
            raise ValueError('Save a draft as named settings sections and their values.')
        def descendants(rows):
            for row in rows:
                yield row
                yield from descendants(row.get('children', []))
        from . import manager_rows
        described = {row['id']: row for row in descendants(settings_controls.describe_host(config, state))}
        result, seen = [], set()
        for row in sections:
            key, values = row['section'], row['values']
            if not isinstance(key, str) or key not in described or key in seen or not isinstance(values, dict):
                raise ValueError('Each draft section must be an available form, listed once.')
            seen.add(key)
            if key == 'skills-source':
                from . import manager_skills
                if values.keys() - {'source', 'ref', 'discovery', 'selected'}:
                    raise ValueError('Only a skill source, revision and discovered selection can be saved.')
                checked = manager_skills.safe_values(values)
                if not any(checked[field] for field in ('source', 'ref', 'discovery', 'selected')):
                    continue
                result.append({'section': key, 'values': dict(values)})
                continue
            if key == 'profile':
                action = described[key]['action']
                required = {'operation', 'destination'} if action == 'profile-fork' else {'operation'}
                if (values.keys() != required or values.get('operation') != action
                        or not isinstance(values.get('destination', ''), str)):
                    raise ValueError('Choose the current Container profile action and its displayed fields before reviewing.')
                result.append({'section': key, 'values': dict(values)})
                continue
            fields = {field['key']: field for field in described[key].get('fields', [])
                      if (field.get('type') in ('checkbox', 'text', 'textarea', 'select', 'multi')
                          or field.get('type') == 'scratch_vm' and key == 'resources'
                          or key == 'directory' and field['key'] == 'extra_folders' and field.get('row_kind') == 'folders'
                          or manager_rows.supported(key,field))
                      and not field.get('secret') and not field.get('private')}
            if described[key].get('settings_revision') is not None:
                fields['settings_revision'] = {'label': 'Displayed settings revision', 'type': 'text'}
            if set(values) - fields.keys():
                raise ValueError(f'Draft section {key!r} contains an unavailable or private field. Credentials are never saved in drafts.')
            for field, value in values.items():
                kind = fields[field]['type']
                if kind == 'scratch_vm':
                    from . import manager_scratch
                    manager_scratch.draft(value)
                if kind == 'rows':
                    from . import folders
                    values = {**values, field: (manager_rows.draft(key,fields[field],value) if manager_rows.supported(key,fields[field]) else folders.draft_rows(value))}
                if ((kind == 'checkbox' and type(value) is not bool)
                        or (kind in ('text', 'textarea', 'select') and not isinstance(value, str))
                        or (kind == 'multi' and (not isinstance(value, list) or any(not isinstance(item, str) for item in value)))):
                    raise ValueError(f'Draft field {fields[field]["label"]!r} has the wrong value type.')
                choices = fields[field].get('choices')
                if fields[field].get('network_endpoint'):
                    from . import model_providers
                    model_providers.public_endpoint(value, fields[field]['label'])
                if key == 'opencode-provider' and field == 'opencode_searxng_url':
                    from . import web_access
                    web_access.provider_settings('searxng', {'endpoint':value})
                if key.startswith('search-provider:') and field == 'endpoint':
                    from . import web_access
                    web_access.provider_settings(key.removeprefix('search-provider:'), {'endpoint':value})
                if kind in ('select', 'multi') and choices and not (key == 'prompt' and field == 'prompt_choice'):
                    allowed = {choice[1] for choice in choices}
                    if key == 'web-search' and field == 'search_mode':
                        from . import web_access
                        web_access.provider_order(value, ())
                        allowed.add(value)
                    if any(item not in allowed for item in (value if kind == 'multi' else [value])):
                        raise ValueError(f'Choose {fields[field]["label"]!r} from the displayed options; the unavailable choice was not saved.')
            result.append({'section': key, 'values': values})
        return result

    def save_draft(self, name, body):
        if set(body) != {'id', 'instance', 'revision', 'sections'}:
            raise ValueError('Save requires the draft ID, sandbox instance, revision and sections.')
        state = self.draft_target(name, body['instance'])
        config = self.service.config(name)
        sections = self.safe_sections(config, state, body['sections'])
        return self.store.save_draft(body['id'], name=name, instance=body['instance'],
                                     revision=body['revision'], sections=sections)

    def draft_target(self, name, expected):
        """Keep pure private draft writes independent of native operation locks.

        A concurrent replacement may leave an old-generation draft, never an
        authority to apply it to that replacement. Review and Apply own lifecycle.
        """
        identifier(expected)
        state = self.state(name)
        if sandbox_instance(state) != expected:
            raise ValueError(f'Sandbox {name!r} was recreated. Your previous draft is kept; reopen its current settings before saving another draft.')
        return state

    def draft(self, key):
        value = self.store.get('drafts', key)
        if value is None:
            raise ValueError('That saved draft no longer exists. Open Saved drafts to select an available draft.')
        return value

    def preview(self, name, body, session):
        if not {'instance','sections'} <= body.keys() or body.keys() - {'instance','sections','editor_private','search_private'}:
            raise ValueError('Review requires the sandbox instance and all changed sections.')
        from . import editor_controls, manager_connections, search_credentials
        private = editor_controls.private(body.get('editor_private'))
        entered = search_credentials.private(body.get('search_private', {}))
        identifier(body['instance'])
        with self.sandbox(name, body['instance']) as (state, generation, config):
            sections = self.safe_sections(config, state, body['sections'])
            if not sections:
                raise ValueError('Change at least one setting before reviewing it.')
            discovery = {}
            for section in sections:
                if section['section'] == 'resources' and 'scratch_vm' in section['values']:
                    from . import manager_scratch
                    section['values'] = {**section['values'], 'scratch_vm': manager_scratch.policy(section['values']['scratch_vm'])}
                if section['section'] == 'skills-source':
                    from . import manager_skills
                    values = manager_skills.safe_values(section['values'])
                    if not values['discovery'] or not values['selected']:
                        raise ValueError('Find skills and select at least one, or clear the skill source before reviewing.')
                    found = self.skill_discovery(values['discovery'])
                    if (found['source'], found['ref']) != (values['source'].strip(), values['ref'].strip()):
                        raise ValueError('The skill source changed. Find skills again before reviewing.')
                    section['section'] = 'skills-candidates:' + found['id']
                    section['values'] = {'selected': values['selected']}
                    discovery = {'discovery': {**found, 'descriptor': {'id': section['section']}}}
                if section['section'] == 'profile':
                    if (state / 'profile-preparation').exists():
                        raise ValueError('Finish the interrupted profile replacement before reviewing this profile. Your draft is kept.')
                    # The advertised action binds the draft to fork or apply.
                    # The native compiler accepts only the fields of that action.
                    section['values'].pop('operation')
            plan = settings_batch.prepare_forms(self.service, name, sections, **discovery, **({'editor_private':private} if private else {}),
                                                **({'search_private':entered} if entered else {}))
            prepared_private = plan.pop('editor_private', {})
            if profile := plan.get('profile'):
                # The worker needs the frozen revision or fork destination.
                # File contents belong in the profile review, not its job request.
                plan['profile'] = {key: profile[key] for key in
                    ('operation', 'runtime_effect', 'notes', 'destination', 'profile_revision') if key in profile}
                if not any(plan['section_steps'].values()) and not plan['changes']:
                    plan['can_apply'] = False
            if private and 'editor' not in plan:
                raise ValueError('An editor password requires a reviewed editor change. The other draft fields were kept.')
            effective_keys = plan.pop('web_keys', {})
            record = {'id': plan['id'], 'root': self.store.identity, 'name': name,
                      'instance': generation, 'revision': plan['revision'], 'plan': plan,
                      'session': manager_jobs.session_identity(session),
                      'operation_digest': manager_jobs.digest(manager_jobs.executable(plan)),
                      'created': time.time()}
            search_credentials.record(self, record, effective_keys, entered)
            if prepared_private:
                record['editor_commitment'] = manager_connections.commitment(
                    manager_connections.verifier(self, plan['id']), record['operation_digest'], prepared_private)
            self.store.put('reviews', plan['id'], record)
            return {key: plan[key] for key in PUBLIC_REVIEW if key in plan}

    def apply(self, name, body, session):
        public_fields = {'review','invocation','instance'}
        if not public_fields <= body.keys() or body.keys() - (public_fields | {'editor_private', 'search_private'}):
            raise ValueError('Apply requires the exact review, invocation and sandbox instance IDs.')
        for field in public_fields:
            identifier(body[field])
        review, invocation = body['review'], body['invocation']
        fingerprint = manager_jobs.digest({'name': name, **{field:body[field] for field in public_fields}})
        prior = manager_jobs.existing(self.store, review, invocation, fingerprint)
        if prior:
            return prior
        with self.sandbox(name, body['instance']) as (state, generation, config):
            with settings_jobs.claim_slot(state) as slot:
                saved = self.store.get('reviews', review)
                if (not saved or saved['root'] != self.store.identity or saved['name'] != name
                        or saved['instance'] != generation
                        or saved['session'] != manager_jobs.session_identity(session)):
                    raise ValueError('This settings review belongs to another browser session, root or sandbox instance. Review all changes again; your draft is kept.')
                settings_plan.check(state, saved['revision'])
                if saved['plan'].get('can_apply') is False:
                    raise ValueError('The editable files match the applied profile and this review contains no other changes.')
                if (state / 'profile-preparation').exists():
                    raise ValueError('Finish the interrupted profile replacement before applying these settings, then review them again.')
                from . import editor_controls, manager_connections, search_credentials
                private = editor_controls.private(body.get('editor_private'))
                envelope = dict(private)
                if saved.get('editor_commitment') is not None:
                    verifier = manager_connections.verifier(self, review)
                    if not hmac.compare_digest(manager_connections.commitment(verifier, saved['operation_digest'], private), saved['editor_commitment']):
                        raise ValueError('The editor password changed or Factory restarted after review. Reenter the password and review again; your nonsecret draft was kept.')
                    envelope['verifier'] = verifier.hex()
                elif private:
                    raise ValueError('This review does not set an editor password. Review its password action again; no change was started.')
                entered = search_credentials.private(body.get('search_private', {}))
                search_verifier = manager_connections.verifier(self, review) if saved.get('search_commitment') else b''
                keys = search_credentials.checked_keys(saved, entered, search_verifier)
                search_handoff = {**entered, 'verifier':search_verifier.hex()} if search_verifier else {}
                settings_batch.preview(self.service, name, {**saved['plan'], 'editor_private':private, 'web_keys':keys})
                job, created = manager_jobs.admit(self.store, review, invocation, fingerprint, saved)
                if not created:
                    return manager_jobs.public(job)
                try:
                    settings_jobs.start_job(state, saved['plan'], lock_fd=slot, identifier=review, manager_job=review,
                                            **({'editor_private':envelope} if envelope else {}),
                                            **({'search_handoff':search_handoff} if search_handoff else {}))
                except Exception as error:
                    diagnostic = str(error)
                    for secret in (*search_handoff.values(), *envelope.values()):
                        if secret:
                            diagnostic = diagnostic.replace(secret, '[redacted]')
                    manager_jobs.dispatch_error(self.store, review, diagnostic)
                return manager_jobs.public(self.store.get('jobs', review))

    def request_status(self, name, key):
        from .manager_requests import Requests
        return Requests(self).status(name, key)

    def request_review(self, name, body, session):
        from .manager_requests import Requests
        if set(body) != {'id'}:
            raise ValueError('Review requires the exact pending request ID.')
        return Requests(self).review(name, body['id'], session)

    def request_decide(self, name, body, session):
        from .manager_requests import Requests
        return Requests(self).decide(name, body, session)

    def package_drafts(self, name, body):
        from . import manager_packages
        return manager_packages.metadata(self, name, body)

    def saved_service_data(self, name, body):
        from . import manager_service_data
        return manager_service_data.metadata(self, name, body)

    def save_service_data_draft(self, name, body):
        from . import manager_service_data
        return manager_service_data.save_draft(self, name, body)

    def save_package_draft(self, name, body):
        from . import manager_packages
        return manager_packages.save_draft(self, name, body)

    def cli_recipe(self, name, body):
        from . import manager_packages
        return manager_packages.cli_recipe(self, name, body)

    def cancel_packages(self, key):
        from . import manager_packages
        return manager_packages.cancel(self, key)

    def lifecycle_review(self, name, body, session):
        from . import manager_lifecycle
        return manager_lifecycle.preview(self, name, body, session)

    def lifecycle_apply(self, name, body, session):
        from . import manager_lifecycle
        return manager_lifecycle.apply(self, name, body, session)

    def editor_link(self, key):
        from . import manager_lifecycle
        return manager_lifecycle.editor_link(self, key)

    def creation_metadata(self):
        from . import manager_creation
        return manager_creation.metadata(self)

    def creation_models(self, body):
        from . import local_chat
        return local_chat.discover(body)

    def creation_sites(self, body):
        from . import simple_setup
        return simple_setup.sites(body)

    def creation_workspace(self, body):
        from . import creation_workspace, simple_setup
        if not isinstance(body, dict) or set(body) not in ({'workspace'}, {'workspace', 'name'}):
            raise ValueError('Choose one workspace folder to check before creation.')
        path, pending = creation_workspace.requested(body['workspace'], mkdir=True)
        result = {'path': path, 'exists': pending is None}
        name = body.get('name')
        suggestion = simple_setup.free_name(self.store.root, name)
        if suggestion and suggestion != name:
            result['suggestion'] = suggestion
        return result

    def creation_followup(self, body):
        from . import manager_creation_followups
        return manager_creation_followups.target(self, body)

    def creation_cleanup_review(self, body, session):
        from . import manager_creation_cleanup
        return manager_creation_cleanup.preview_conflicts(self, body, session)

    def creation_cleanup_apply(self, body, session):
        from . import manager_creation_cleanup
        return manager_creation_cleanup.apply_conflicts(self, body, session)

    def cleanup_review_metadata(self, key):
        from . import manager_creation_cleanup
        return manager_creation_cleanup.metadata(self, key)

    def incomplete_cleanup_review(self, name, body, session):
        from . import manager_creation_cleanup
        return manager_creation_cleanup.preview_incomplete(self, name, body, session)

    def incomplete_cleanup_apply(self, name, body, session):
        from . import manager_creation_cleanup
        return manager_creation_cleanup.apply_incomplete(self, name, body, session)

    def creation_choices(self, body):
        from . import manager_creation
        return manager_creation.choices(self, body)

    def model_metadata(self, name):
        from . import manager_models
        return manager_models.metadata(self, name)

    def speech_models(self, body):
        from . import voice_input
        if (not isinstance(body, dict) or set(body) != {'source', 'port', 'url'}
                or any(not isinstance(value, str) for value in body.values())):
            raise ValueError('Find speech models using only the selected speech service, local port and API base URL. Credentials and inference flags are not accepted.')
        # Discovery is the existing public metadata operation, and works before
        # a sandbox exists. Never accept hidden endpoint text for another source.
        if body['source'] != 'custom' and body['url'] or body['source'] != 'local' and body['port']:
            raise ValueError('Speech discovery uses only the displayed service’s port or endpoint. Clear unrelated routing values before finding models.')
        try:
            return {'models': voice_input.catalogue(body['source'], port=body['port'], url=body['url'])}
        except (ValueError, OSError) as error:
            from .manager_lifecycle import diagnostic
            raise ValueError(diagnostic(str(error))) from None

    def model_catalogue(self, name, body):
        from . import manager_models
        return manager_models.catalogue(self, name, body)

    def embedding_catalogue(self, name, body):
        from . import embedding_models, manager_lifecycle
        import copy
        import subprocess
        if (not isinstance(body, dict) or set(body) != {'instance', 'provider'}
                or any(not isinstance(value, str) for value in body.values())):
            raise ValueError('Embedding discovery accepts only the current sandbox instance and a configured provider. URLs, credentials and inference requests are not accepted.')
        identifier(body['instance'])
        def read(config, *, managed):
            try:
                return {'models': embedding_models.catalogue(config, body['provider'], **({'saved_config': config} if managed else {}))}
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                raise ValueError(manager_lifecycle.diagnostic(str(error))) from None
        with self.sandbox(name, body['instance']) as (_, _, config):
            if primary_workspace.agent(config) != 'pi':
                raise ValueError('Embedding model discovery applies only to Pi sandboxes.')
            if body['provider'] not in embedding_models.sources(config):
                raise ValueError('Choose a configured embedding provider. Enter a custom server’s model ID directly.')
            if not embedding_models.public_catalogue(config, body['provider']):
                # The companion is selected by name. Keep its instance and
                # routes owned until its credentialed read has finished.
                return read(config, managed=True)
            snapshot = copy.deepcopy(config)
        # This fixed public GET receives no saved-config authority or key choice.
        return read(snapshot, managed=False)

    def model_draft(self, name, body):
        from . import manager_models
        return manager_models.save_draft(self, name, body)

    def model_review(self, name, body, session):
        from . import manager_models
        return manager_models.preview(self, name, body, session)

    def model_apply(self, name, body, session):
        from . import manager_models
        return manager_models.apply(self, name, body, session)

    def transfer_metadata(self, name, body):
        from . import manager_transfers
        return manager_transfers.metadata(self, name, body)

    def chat_copy(self, name, operation, body, session):
        from . import manager_chat_copy
        handlers = {'metadata': manager_chat_copy.metadata, 'capture': manager_chat_copy.capture,
                    'draft': manager_chat_copy.save_draft}
        if operation in handlers:
            return handlers[operation](self, name, body)
        if operation == 'review':
            return manager_chat_copy.preview(self, name, body, session)
        if operation == 'apply':
            return manager_chat_copy.apply(self, name, body, session)
        raise ValueError('Choose a listed chat copy action.')

    def transfer_draft(self, name, body):
        from . import manager_transfers
        return manager_transfers.save_draft(self, name, body)

    def transfer_review(self, name, body, session):
        from . import manager_transfers
        return manager_transfers.preview(self, name, body, session)

    def transfer_apply(self, name, body, session):
        from . import manager_transfers
        return manager_transfers.apply(self, name, body, session)

    def discard_draft(self, key, revision):
        from . import manager_transfers
        with self.store.locked():
            row = self.store.get('drafts', key)
            if row and row['name'] == '@creation' and row['sections'][0]['values'].get('import_id'):
                from . import manager_creation_import
                return manager_creation_import.discard(self.store, row, revision)
            if not row or not row['name'].startswith('@transfers:'):
                return self.store.discard_draft(key, revision)
        return manager_transfers.discard_draft(self.store, key, revision)

    def service_setup_metadata(self, name):
        from . import manager_service_keys
        return manager_service_keys.metadata(self, name)

    def service_setup_status(self, name, body):
        from . import manager_service_keys
        return manager_service_keys.status(self, name, body)

    def service_setup_handoff(self, name, body):
        from . import manager_service_keys
        return manager_service_keys.handoff(self, name, body)

    def service_setup_draft(self, name, body):
        from . import manager_service_keys
        return manager_service_keys.save_draft(self, name, body)

    def service_setup_review(self, name, body, session):
        from . import manager_service_keys
        return manager_service_keys.preview(self, name, body, session)

    def service_setup_apply(self, name, body, session):
        from . import manager_service_keys
        return manager_service_keys.apply(self, name, body, session)

    def connection_metadata(self, name):
        from . import manager_connections
        return manager_connections.metadata(self, name)

    def connection_keys(self, name, body):
        from . import manager_connections
        return manager_connections.key_choices(self, name, body)

    def connection_draft(self, name, body):
        from . import manager_connections
        return manager_connections.save_draft(self, name, body)

    def connection_review(self, name, body, session):
        from . import manager_connections
        return manager_connections.preview(self, name, body, session)

    def connection_apply(self, name, body, session):
        from . import manager_connections
        return manager_connections.apply(self, name, body, session)

    def provider_key_metadata(self, name):
        from . import manager_connections
        return manager_connections.metadata(self, name, managed=True)

    def provider_key_choices(self, name, body):
        from . import manager_connections
        return manager_connections.key_choices(self, name, body, managed=True)

    def provider_key_draft(self, name, body):
        from . import manager_connections
        return manager_connections.save_draft(self, name, body, managed=True)

    def provider_key_review(self, name, body, session):
        from . import manager_connections
        return manager_connections.preview(self, name, body, session, managed=True)

    def provider_key_forget_review(self, name, body, session):
        from . import manager_connections
        return manager_connections.forget_review(self, name, body, session)

    def provider_key_apply(self, name, body, session):
        from . import manager_connections
        return manager_connections.apply(self, name, body, session, managed=True)

    def creation_import(self, body):
        from . import manager_creation_import
        return manager_creation_import.inspect(self, body)

    def creation_template(self, body):
        from . import manager_creation
        if set(body) != {'source'}:
            raise ValueError('Choose one saved source sandbox for the copy template.')
        return manager_creation.template(self, body['source'])

    def creation_draft(self, body):
        from . import manager_creation
        return manager_creation.save_draft(self, body)

    def creation_review(self, body, session):
        from . import manager_creation
        return manager_creation.preview(self, body, session)

    def creation_apply(self, body, session):
        from . import manager_creation
        return manager_creation.apply(self, body, session)

    def cancel_creation(self, key):
        from . import manager_creation
        return manager_creation.cancel(self, key)

    def job(self, key):
        identifier(key)
        return manager_jobs.observe(self.store, key)

    def jobs(self):
        return [manager_jobs.observe(self.store, row['id']) for row in self.store.list('jobs')]

"""Factory operations shared by terminal and command-line interfaces."""
import copy
from contextlib import contextmanager
import json
import os
from pathlib import Path
from typing import NamedTuple
import re
import subprocess
import sys
import tempfile
from threading import Lock

from . import (activity, chat_history, editor_settings, host_platform, hosted_models, image_sources,
               inference, model_providers, operation_locks, primary_workspace, profile_edit,
               provider_credentials, prompt_library, registry, runtime_context, sandbox, settings_projection, web_access)
from .primary_workspace import DEFAULT_AUTH, agent as coding_agent
from .settings_catalog import NETWORK_VALUES
from .sandbox_options import DEFAULTS, memory_limit, options, write_json
from .settings_catalog import ADVISORS_PATH


class PromptActivityError(RuntimeError):
    """The prompt was saved, but its activity timestamp was not recorded."""


def profile_titles():
    installed = registry.installed('profile')
    return {name: installed_profile_title(name) if name in installed else title
            for name, title in registry.choices('profile').items()}


def installed_profile_title(name):
    return name.replace('-', ' ').title()


DEFAULT_SETTINGS = {'profile': 'base', 'model_providers': {}, 'workspace_parent': '', 'network': 'allowlist',
                    'engine': 'podman', 'image_source': image_sources.DEFAULT, 'memory': '8g', 'subagents': False, 'env_file': '',
                    'pi_config': '', 'skill_repo': '', 'skill_path': '', 'library_skills': [], 'open_editor': True,
                    'local_model_ports': None, 'options': DEFAULTS, 'editor': {**editor_settings.DEFAULTS, 'mode': editor_settings.default_mode()}}


def safe_text(value):
    return ''.join(c for c in str(value) if c.isprintable() or c in '\n\t')


def defaults_path():
    return Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'ai-sandbox-factory/cockpit.json'


def search_keys_path():
    return defaults_path().resolve().with_name('web-access-keys.json')


def default_search_snapshot(value):
    from . import creation_defaults
    return creation_defaults.search_snapshot(value)


def default_search_keys(value):
    return default_search_snapshot(value)['keys']


def defaults_snapshot():
    from . import creation_defaults
    return creation_defaults.snapshot()


def save_defaults(changes, *, expected=None):
    from . import creation_defaults
    return creation_defaults.save(changes, expected=expected)


def save_defaults_with_search(defaults, value, keys, *, expected=None):
    from . import creation_defaults
    return creation_defaults.save(defaults, expected=expected, web=value, keys=keys)


def save_web_defaults(value, keys, *, expected=None, with_receipt=False):
    from . import creation_defaults
    return creation_defaults.save(None, web=value, keys=keys, expected=expected, with_receipt=with_receipt)


def load_defaults():
    from . import creation_defaults
    return creation_defaults.values()


def _decode_defaults(raw, path):
    if raw is None:
        return {**copy.deepcopy(DEFAULT_SETTINGS), 'options': options()}
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) - DEFAULT_SETTINGS.keys():
            raise ValueError('Invalid cockpit defaults file')
        return validate_defaults({**DEFAULT_SETTINGS, **value})
    except (OSError, ValueError) as error:
        raise ValueError(f'Cannot read saved defaults at {path}: {error}. '
                         'Correct that file or move it aside to use Factory defaults.') from None


def validate_defaults(value):
    """Validate reusable choices without starting or changing a sandbox."""
    result = copy.deepcopy(value)
    result['options'] = options(result['options'])
    result['editor'] = editor_settings.copy_choice(result['editor'])
    result['image_source'] = image_sources.choice(result.get('image_source', DEFAULT_SETTINGS['image_source']))
    memory_limit(result['memory'])
    if result['network'] not in NETWORK_VALUES:
        raise ValueError(f'Unknown network mode {result["network"]!r}. Choose allowlist, public-web or unrestricted.')
    if result['engine'] not in ('auto', 'podman', 'docker'):
        raise ValueError(f'Unknown container engine {result["engine"]!r}. Choose auto, podman or docker.')
    for field in ('subagents', 'open_editor'):
        if type(result[field]) is not bool:
            raise ValueError(f'{field} must be true or false.')
    for field in ('profile', 'workspace_parent', 'env_file', 'pi_config', 'skill_repo', 'skill_path'):
        if not isinstance(result[field], str):
            raise ValueError(f'{field} must be a string.')
    if not isinstance(result['model_providers'], dict) or any(not isinstance(row, dict) for row in result['model_providers'].values()):
        raise ValueError('model_providers must map provider names to settings objects.')
    if not isinstance(result['library_skills'], list) or any(not isinstance(row, str) for row in result['library_skills']):
        raise ValueError('library_skills must be a list of installed skill identifiers.')
    if result['local_model_ports']:
        sandbox.local_model_ports(result['local_model_ports'])
    return result


def preset(profile, defaults, profile_defaults=None):
    value = {**defaults, 'profile': profile, 'options': options(defaults.get('options'))}
    value['options'] = dict(value['options'])
    value['options']['disabled_skills'] = list(value['options']['disabled_skills'])
    profile_defaults = profile_defaults or {}
    if 'web_search' in profile_defaults:
        value['options']['web_access']['enabled'] = profile_defaults['web_search']
    if 'subagents' in profile_defaults:
        value['subagents'] = profile_defaults['subagents']
    rules = [f'local-model.internal:{p}' for p in sandbox.local_model_ports(value['local_model_ports'])] if value.get('local_model_ports') else []
    value['allowlist'] = '\n'.join(rules) if value['network'] != 'unrestricted' else ''
    return value


def copy_draft(record, state_root):
    """Copy declarative settings, never private state or credential file paths."""
    config = copy.deepcopy(record['config'])
    value = copy.deepcopy(DEFAULT_SETTINGS)
    value.update(settings_projection.local_copy(config, Path(state_root) / record['name']))
    value.update(name='', workspace=config['workspace'], workspace_parent=config['workspace'],
                 env_file='', pi_config='', working_directory='.',
                 reuse_from=record['name'], reused_profile=copy.deepcopy(config['profile']))
    from . import voice_input
    if provider := voice_input.provider(config):
        value['_voice_copy_notice'] = (f'Voice input is off in this copy because {hosted_models.PROVIDERS[provider]} needs a new connection. '
            'Connect it in Model providers, then enable Voice input. The selected speech model has been kept.')
    from . import voice_output
    if voice_output.hosted(config):
        value['_voice_copy_notice'] = (value.get('_voice_copy_notice', '') +
            ' Voice output is off in this copy. Connect OpenRouter and enable Voice output to use the saved voice.').strip()
    value['_reuse_config_revision'] = sandbox.config_revision(config)
    value['share_editable_profile'] = False
    value['source_editable_profile'] = copy.deepcopy(config.get(profile_edit.EDIT))
    return value


def copy_revision(record, state_root):
    """Bind a copy to all projected source settings, including sidecar files."""
    import hashlib
    value = copy_draft(record, state_root)
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def shares_editable_profile(draft):
    return bool(draft.get('share_editable_profile') and draft.get('source_editable_profile')
                and draft.get('reused_profile', {}).get('path') == draft.get('profile'))


def has_web_search_keys(config):
    return any(row['has_key'] for row in options(config.get('options'))['web_access']['providers'].values())


def copy_for_agent(value, agent):
    draft = copy.deepcopy(value)
    source = coding_agent(value)
    if agent == source:
        return draft
    selected = options(value.get('options'))
    shared = {key: selected[key] for key in ('browser', 'git_identity', 'website_groups')}
    if source not in ('pi', 'hermes', 'opencode') and agent not in ('pi', 'hermes', 'opencode'):
        shared['native_approval'] = selected['native_approval']
    draft.update(primary_agent=agent, model_providers={}, local_model_ports=None, subagents=False, advisors={},
                 options=options(shared), _copy_source_agent=source)
    # Hosted model setup belongs to Pi, in both saved declarations and review drafts.
    draft.pop('hosted_connections', None)
    draft.pop('_hosted_changes', None)
    draft.pop('_voice_copy_notice', None)
    draft['allowlist'] = '\n'.join(
        f'{host}:{port}' for host, port in sandbox.parse_rules(draft.get('allowlist', ''))
        if host != 'local-model.internal')
    return draft


def update_changes(draft):
    """The settings request shared by the TUI executor and its CLI recipe."""
    changes = {key: draft[key] for key in ('network', 'memory', 'subagents', 'env_file', 'options')}
    if 'gpus' in draft:
        changes['gpus'] = draft['gpus']
    if 'scratch_vm' in draft:
        changes['scratch_vm'] = draft['scratch_vm']
    if 'image_source' in draft:
        changes['image_source'] = image_sources.choice(draft['image_source'])
    changes['local_model_ports'] = draft.get('local_model_ports')
    changes['model_providers'] = draft.get('model_providers', {'local': {}})
    changes.update(skill_source=draft.get('skill_repo', ''), skill_path=draft.get('skill_path', ''),
                   remove_skills=draft.get('remove_skills', []), library_skills=draft.get('library_skills', []))
    changes['allowlist'] = draft['allowlist'] if draft['network'] != 'unrestricted' else ''
    if draft.get('_curlie_list'):
        changes['curlie_list'] = draft['_curlie_list']
    return changes


def setup_requests(draft, keys, *, runtime_ready=False):
    """Keep post-update credential setup and discovery in one explicit order."""
    if not runtime_ready:
        if local := draft.get('_local_model_keys'):
            yield 'local-keys', None, local
        for provider, key in draft.get('_provider_keys', {}).items():
            yield 'provider-key', provider, key
        for provider, choice in draft.get('_provider_credential_choices', {}).items():
            yield 'provider-choice', provider, choice
    if changed := draft.get('_communication_keys'):
        yield 'communication-keys', None, changed
    if keys:
        yield 'web-keys', None, keys
    if not runtime_ready and (draft.get('local_model_ports') or draft.get('model_providers')) and not draft['open_editor']:
        yield 'discover', None, None


class Service:
    """Subprocess argument lists only; keys are sent to the container over stdin."""
    def __init__(self, state):
        self.state = Path(state)
        self._model_choices = {}
        self._request_feed = None
        self._request_feed_guard = Lock()
        self._closed = False

    def request_status(self, config, state, *, recover=True):
        from .request_feed import Feed
        with self._request_feed_guard:
            if self._closed:
                return {'state': 'none'}
            if self._request_feed is None:
                self._request_feed = Feed(self.state)
            feed = self._request_feed
        try:
            value = feed.snapshot(config, state)
            if recover and value.get('state') == 'applying' and not operation_locks.in_use(config['name']):
                # A live update owns the lifecycle lock. Once it releases that
                # lock, recover a missed/crashed delivery through the same
                # authoritative status path as CLI review. Ordinary UI refreshes
                # still read the watch cache without per-sandbox engine execs.
                from .settings_requests import Requests, presentation
                requests = Requests(self)
                return presentation(requests.store_summary(requests.show(config['name'], value['id'])))
            return value
        except (OSError, ValueError) as error:
            return {'state': 'unavailable', 'message': str(error)}

    def close(self):
        with self._request_feed_guard:
            self._closed = True
            feed = self._request_feed
        if feed:
            feed.close()

    def gpus(self):
        from . import gpu_access
        return gpu_access.inventory()

    def command(self, *args):
        return host_platform.python_command('ai_sandbox_factory', '--state-dir', str(self.state), *args)

    def export_settings(self, name, output):
        from . import settings_transfer
        return settings_transfer.export(self.state / name, output)

    def cli_recipe(self, name, *, existing_names=()):
        """Read saved-key references without exporting tokens or starting a stopped runtime."""
        from . import cli_recipes
        with operation_locks.sandbox(name, 'show CLI commands for'):
            config = self.config(name)
        status = None
        if coding_agent(config) in ('pi', 'hermes', 'opencode') and inference.enabled(config):
            companion = sandbox.inspect(config, inference.names(config)[0])
            if companion and companion.get('State', {}).get('Running'):
                status = inference.credentials(config, self.state / name, {'status': True})
        with operation_locks.sandbox(name, 'show CLI commands for'):
            if sandbox.config_revision(self.config(name)) != sandbox.config_revision(config):
                raise ValueError(f'Sandbox {name} changed while reading its settings. Open CLI commands again.')
            return cli_recipes.saved(config, self.state, existing_names=existing_names, credential_status=status)

    def needs_model_choice(self, row):
        """Offer the picker for a connected catalogue without a saved default.

        Selection and provider changes update edited. Start and creation times
        distinguish restarts and same-name replacements. Never run a model
        helper on every dashboard poll or contact the upstream provider here.
        """
        config = row['config']
        name = row['name']
        if row.get('dev') != 'running' or row.get('creation'):
            self._model_choices.pop(name, None)
            return False
        revision = row.get('activity')
        cached = self._model_choices.get(name)
        if cached and cached[0] == revision:
            return cached[1]
        try:
            catalogues = model_providers.chat_catalogues(config)
            if not catalogues:
                return False
            # Expert can give Pi a local server for later discovery and
            # open the editor offline. Simple explicitly defers some choices.
            if (coding_agent(config) == 'pi' and all(item['kind'] == 'local' for item in catalogues)
                    and not (self.state / name / 'activity' / 'choose-local-model').exists()):
                return False
            current = self.current_model(name)
            pending = not (current['provider'] and current['model'])
        except operation_locks.LockBusy:
            return False
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            # A missing helper on an older image is not evidence of an empty
            # selection. Keep the saved client available, including offline.
            pending = False
        self._model_choices[name] = (revision, pending)
        return pending

    def inventory(self, *, recover_requests=True):
        result = subprocess.run(self.command('list', '--json'), capture_output=True, text=True, check=True)
        records = json.loads(result.stdout)
        for row in records:
            config = row.get('config', {})
            if config.get('engine') in ('podman', 'docker'):
                if self.needs_model_choice(row):
                    row['choose_model'] = True
                row['settings_request'] = (self.request_status(config, self.state / row['name']) if recover_requests else
                                          self.request_status(config, self.state / row['name'], recover=False))
        with self._request_feed_guard:
            feed = self._request_feed
        if feed:
            feed.retain((row['config'], self.state / row['name']) for row in records
                        if row.get('config', {}).get('engine') in ('podman', 'docker'))
        return records

    def capture(self, command, name, *args, payload=None):
        return subprocess.run(self.command(command, name, *args), input=payload, capture_output=True, text=True,
                              **operation_locks.factory_child(name))

    def run(self, args, log):
        visible = list(args)
        for index, value in enumerate(visible):
            if value == '--creation-token' and index + 1 < len(visible):
                visible[index + 1] = '[redacted]'
            elif str(value).startswith('--creation-token='):
                visible[index] = '--creation-token=[redacted]'
        log('› ' + ' '.join(str(x) for x in visible))
        last_output = ''
        inherited = operation_locks.factory_child(args[1]) if len(args) > 1 else {}
        with subprocess.Popen(self.command(*args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, errors='replace', **inherited) as process:
            for line in process.stdout:
                line = safe_text(line.rstrip())
                if line:
                    last_output = line
                log(line)
            code = process.wait()
            if code:
                raise ValueError(f'{args[0]} command exited with status {code}: '
                                 + (last_output or 'No diagnostic output was returned; inspect the command log.'))

    def run_update(self, args, log, update):
        if update is None:
            self.run(args, log)
        else:
            log('› ' + ' '.join(args))
            update.run(self.command(*args), log, **operation_locks.factory_child(args[1]))

    def diagnose(self, name, *, repair=False):
        from . import diagnose
        with operation_locks.sandbox(name, 'diagnose'):
            state = self.state / name
            config = self.config(name)
            if state.is_symlink() or config.get('name') != name or config.get('engine') not in ('podman', 'docker'):
                raise ValueError('Check the saved sandbox name, state folder and container engine.')
            if not repair:
                return diagnose.check(config, state)
            with sandbox.native_chat_lock(state):
                return diagnose.recover(config, state)

    def start(self, name, log):
        with operation_locks.sandbox(name, 'start'):
            config = self.config(name)
            dev, proxy = sandbox.names(config)[:2]
            gateway = sandbox.needs_gateway(config)
            required = [dev, proxy] if gateway else [dev]
            # Existing containers can resume even after their original image tags are removed.
            if any(sandbox.inspect(config, container) is None for container in required):
                needs_build = 'image_refs' in config and 'workspace' not in config['image_refs']
                if not needs_build:
                    images = sandbox.image_names(config)
                    needed = images if gateway else images[:1]
                    needs_build = any(subprocess.run([config['engine'], 'image', 'inspect', image],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode for image in needed)
                if needs_build:
                    self.run(['build', name], log)
            self.run(['up', name], log)

    def config(self, name):
        path = self.state / name / 'config.json'
        try:
            return json.loads(path.read_text())
        except FileNotFoundError as error:
            raise ValueError(f'No saved configuration for sandbox {name!r} at {path}. '
                             'Run list to choose a saved sandbox or check its state directory.') from error
        except (OSError, ValueError) as error:
            raise ValueError(f'Cannot read saved sandbox {name!r} at {path}: {error}. '
                             'Run list to choose a saved sandbox or check its state directory.') from error

    def pi_config(self, name):
        config = self.config(name)
        if coding_agent(config) not in ('pi', 'hermes', 'opencode'):
            raise ValueError('Factory model connections apply to Pi sandboxes. '
                             'Use primary-login or open for this sandbox’s coding agent.')
        return config

    @contextmanager
    def changing(self, name, action, *, pi=False):
        with operation_locks.sandbox(name, action), runtime_context.applied(self.state / name, require_save=True):
            config = self.config(name)
            if pi and coding_agent(config) not in ('pi', 'hermes', 'opencode'):
                raise ValueError('Factory model connections apply to Pi sandboxes. '
                                 'Use primary-login or open for this sandbox’s coding agent.')
            yield config

    def preview_settings(self, name, changes):
        from . import settings_plan
        with operation_locks.sandbox(name, 'review settings for'):
            state = self.state / name
            requested = changes
            changes = settings_plan.normalize(self.config(name), state, changes)
            result = self._preview_settings(name, changes)
            result['revision'] = settings_plan.revision(state)
            if not changes and isinstance(requested, dict) and set(requested) == {'network'}:
                from .settings_catalog import network_mode_label
                label = network_mode_label(requested['network'])
                result['notes'] = [f'Network mode is already {label}.']
            if settings_plan.curlie_needed(self.config(name),changes):
                from . import curlie_catalog
                result['notes'].append(f'The Curlie website list ({curlie_catalog.DOWNLOAD_SIZE}) will be downloaded.')
            if isinstance(changes, dict) and changes.get('network') == 'unrestricted' and (state / 'allowlist.txt').read_text().strip():
                result['notes'].append('Clears the additional allowed destinations.')
            return result

    def _preview_settings(self, name, changes):
        from . import aws_access, connector_settings, folders, sandbox_advisors, sandbox_ssh, settings_effects, settings_plan
        config = self.config(name)
        native = coding_agent(config) not in ('pi', 'hermes', 'opencode')
        special = {'approval_model', 'native_approval', 'codex_web_search', 'claude_web_search', 'agy_web_search',
                   'connector_ids', 'connector_operations'}
        if not isinstance(changes, dict):
            raise ValueError('Settings must be a JSON object.')
        expected_aws_effect = None
        if changes.keys() & {'expected_aws_access', 'expected_aws_installation'}:
            if set(changes) not in ({'aws_access', 'expected_aws_access'},
                                    {'aws_access', 'expected_aws_access', 'expected_aws_installation'}):
                raise ValueError('An AWS profile update can only change AWS access.')
            saved = config.get('aws_access', {})
            if changes['aws_access'] != saved and changes['expected_aws_access'] != saved:
                raise ValueError('AWS access changed since this sandbox was selected. Reopen the profile to review it.')
            expected_aws_effect = changes.get('expected_aws_installation', 'ready')
            changes = {'aws_access': changes['aws_access']}
        allowed = sandbox.EDITABLE_SETTINGS | special | {'expected_library_skills', 'expected_extra_folders', 'expected_model_providers'}
        if 'expected_library_skills' in changes:
            expected = changes['expected_library_skills']
            if not isinstance(expected,dict) or any(not isinstance(key,str) or not isinstance(value,str) for key,value in expected.items()):
                raise ValueError('Reviewed skill versions must map library identifiers to their digests.')
        if {'connector_ids', 'connector_operations'} & changes.keys():
            allowed |= {'expected_connector_ids', 'expected_connector_operations',
                        'expected_connector_routes', 'expected_connector_instructions'}
            connector_settings.preview(config, self.state / name, {
                key: value for key, value in changes.items()
                if key.startswith(('connector_', 'expected_connector_'))})
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError('Unknown editable sandbox settings: ' + ', '.join(sorted(unknown)))
        model_providers.check_expected(config, changes)
        if 'image_source' in changes:
            image_sources.choice(changes['image_source'])
        shortcuts = special - {'connector_ids', 'connector_operations'}
        requested = set(changes) & shortcuts
        if requested:
            if len(changes) != 1:
                raise ValueError('Change an agent approval or Web Search shortcut in a separate update.')
            key = next(iter(requested))
            agent = coding_agent(config)
            if key == 'approval_model' and agent not in ('pi', 'hermes', 'opencode'):
                raise ValueError('approval_model applies only to Pi sandboxes.')
            if key == 'native_approval' and agent in ('pi', 'hermes', 'opencode'):
                raise ValueError('native_approval applies to Codex, Claude Code or Antigravity sandboxes.')
            if key in primary_workspace.WEB_SEARCH_OPTIONS.values() and primary_workspace.WEB_SEARCH_OPTIONS.get(agent) != key:
                raise ValueError(f'{key} does not apply to {agent}; use its own Web Search setting.')
            options({**options(config.get('options')), key: changes[key]})
        candidate = {**config, **changes}
        if 'options' in changes:
            candidate['options'] = options(changes['options'])
        if 'memory' in changes:
            memory_limit(changes['memory'])
        if 'scratch_vm' in changes:
            from . import scratch
            candidate['scratch_vm'] = scratch.validate_change(self.state / name, changes['scratch_vm'])
        if 'gpus' in changes:
            from . import gpu_access
            candidate['gpus'] = gpu_access.selection(candidate['gpus'])
            if candidate['gpus'] != gpu_access.selection(config.get('gpus')):
                gpu_access.validate(candidate)
        if 'subagents' in changes and type(changes['subagents']) is not bool:
            raise ValueError('subagents must be a boolean')
        if 'network' in changes and changes['network'] not in NETWORK_VALUES:
            raise ValueError('Network must be allowlist, public-web or unrestricted.')
        if 'ssh' in changes:
            candidate['ssh'] = sandbox_ssh.validate(changes['ssh'])
        if 'repositories' in changes:
            from . import repositories
            candidate['repositories'] = repositories.settings(changes['repositories'])
        if 'advisors' in changes:
            sandbox_advisors.validate(changes['advisors'])
        if {'network', 'allowlist', 'local_model_ports'} & changes.keys():
            rules = []
            if sandbox.network_mode(candidate) != 'unrestricted':
                text = changes['allowlist'] if 'allowlist' in changes else (self.state / name / 'allowlist.txt').read_text()
                if not isinstance(text, str):
                    raise ValueError('allowlist must contain one host:port rule per line as a string.')
                rules = sandbox.parse_rules(text)
            sandbox.configure_local_gateway(candidate, candidate.get('local_model_ports'), rules)
            if 'model_providers' not in changes:
                model_providers.validate_network(candidate, rules)
        if 'env_file' in changes:
            sandbox.validate_env(changes['env_file'], state_root=self.state)
        if 'working_directory' in changes:
            folders.working_directory(candidate['workspace'], candidate['working_directory'])
        if {'extra_folders', 'expected_extra_folders'} & changes.keys():
            candidate['extra_folders'] = folders.validate_changes(config, changes, self.state)
        if native and ({'working_directory', 'extra_folders', 'env_file'} & changes.keys()):
            primary_workspace.validate_mounts(candidate, self.state)
        if 'aws_access' in changes:
            candidate['aws_access'] = aws_access.settings(changes['aws_access'])
        effect = 'replace'
        notes = ['Builds the replacement before stopping work.',
                 'If running, replaces the main agent sandbox and interrupts its active tasks.',
                 'Keeps project files, private home and saved chats.']
        if not changes:
            effect, notes = 'none', ['No settings were supplied.']
        elif (set(changes) == {'scratch_vm'} and
              scratch.rules.enabled(config) == scratch.rules.enabled(candidate)):
            effect, notes = 'ready', ['Updates scratch permissions without replacing the main sandbox.']
        elif settings_plan.network_rules_only(config, changes):
            effect, notes = 'live-network', ['Updates the network gateway rules. The main agent sandbox stays running.']
        elif set(changes) == {'aws_access'} and candidate['aws_access'] == config.get('aws_access', {}):
            effect, notes = 'none', ['No AWS access settings changed.']
        elif set(changes) == {'aws_access'}:
            effect = sandbox.aws_installation(config, self.state / name, candidate['aws_access'])[0] if candidate['aws_access'] else 'ready'
            if expected_aws_effect is not None and effect != expected_aws_effect:
                raise ValueError('The sandbox changed while AWS access was open. Open AWS access to review the change again.')
            changes = {'aws_access':candidate['aws_access'], 'expected_aws_access':config.get('aws_access', {}),
                       'expected_aws_installation':effect}
            if effect == 'ready':
                notes = ['Updates AWS access without replacing the main agent sandbox.']
            elif effect == 'gateway':
                notes = ['The sandbox keeps running. Restarting its network gateway interrupts active network connections.']
            elif effect == 'prepare':
                notes = ['Builds AWS tools for the next time you start this sandbox.']
            else:
                notes = ([f'Running terminals, development servers and active agent work in {name} will stop.']
                         if effect == 'restart' else [f'{name} will stay stopped. AWS access will be available on its next start.'])
                if effect == 'restart' and sandbox.network_mode(config) != 'unrestricted':
                    notes.append('Active network connections will close when the gateway restarts.')
                notes.extend(['Files stored only in the old container, including manually installed system packages, will be removed.',
                              'Project files, the sandbox home folder and saved chats are kept.'])
        elif ({'connector_ids', 'connector_operations'} & changes.keys()
              and set(changes) <= {'connector_ids', 'connector_operations', 'expected_connector_ids',
                                  'expected_connector_operations', 'expected_connector_routes', 'expected_connector_instructions'}):
            if connector_settings.preview(config, self.state / name, changes):
                effect, notes = 'connectors', ['Updates connector services and grants. Required mounts are checked before applying.']
            else:
                effect, notes = 'none', ['No connector settings changed.']
        elif set(changes) <= {'repositories', 'ssh', 'options'} and ('repositories' in changes or 'ssh' in changes) and (
                candidate.get('ssh', {}).get('hosts', []) == config.get('ssh', {}).get('hosts', []) and
                options(candidate.get('options')) == options(config.get('options'))):
            if (candidate.get('repositories', []) == config.get('repositories', []) and
                    candidate.get('ssh', {'hosts': []}) == config.get('ssh', {'hosts': []})):
                effect, notes = 'none', ['No repository settings changed.']
            else:
                effect, notes = 'connectors', ['Updates Git repository access without replacing the main agent sandbox.']
        elif ('ssh' in changes and changes.keys() <= {'ssh', 'options'}
              and candidate['ssh'] == config.get('ssh', {'hosts': []})
              and options(candidate.get('options')) == options(config.get('options'))):
            effect, notes = 'none', ['No SSH or Git settings changed.']
        elif set(changes) <= {'working_directory', 'extra_folders'} and candidate.get('extra_folders', []) == config.get('extra_folders', []):
            effect, notes = 'next-launch', ['Saves the starting directory for the next client or terminal launch.']
        elif (preferences := settings_plan.native_preferences(config, changes)) is not None:
            if not preferences:
                effect, notes = 'none', ['No agent approval or Web Search settings changed.']
            elif 'native_approval' in preferences:
                effect, notes = 'restart', ['Saves the selected approval and Web Search settings without replacing the main agent sandbox. Restart this sandbox to use them.']
            else:
                effect, notes = 'next-launch', ['Saves Web Search without replacing the main agent sandbox. Restart the selected agent to use it.']
        elif native and set(changes) == {'native_approval'}:
            effect, notes = 'restart', ['Saves the approval mode; restart this sandbox to use it.']
        elif native and set(changes) <= set(primary_workspace.WEB_SEARCH_OPTIONS.values()):
            effect, notes = 'next-launch', ['Saves Web Search; restart the selected agent to use it.']
        elif not native and set(changes) == {'approval_model'}:
            effect, notes = 'next-turn', ['Saves the approval model without replacing the main agent sandbox.']
        elif not native and set(changes) == {'options'}:
            before, after = options(config.get('options')), candidate['options']
            if {key for key in after if after[key] != before[key]} == {'approval_model'}:
                effect, notes = 'next-turn', ['Saves the approval model without replacing the main agent sandbox.']
        if changes.keys() == {'image_source'}:
            if changes['image_source'] == image_sources.mode(config):
                effect, notes = 'none', ['Image setup is already set to this choice.']
            else:
                effect, notes = 'next-build', ['Saves image setup for future builds.']
        completion = {
            'next-build': 'Image setup saved for future builds.',
            'restart': 'Settings saved. Restart the sandbox to use them.',
            'next-launch': ('Web search saved. Restart the selected agent to use it.' if requested
                            else 'Starting directory saved for the next client or terminal launch.'),
            'next-turn': 'Approval model saved for the next agent turn.',
        }.get(effect)
        if 'options' in changes and settings_effects.enables_pi_search(config, candidate):
            notes.append(web_access.NEW_CHAT)
        if 'expected_aws_installation' in changes:
            completion = ('AWS access saved for the next start.' if effect in ('replace', 'prepare')
                          else 'AWS access saved.')
        if 'scratch_vm' in changes:
            notes.extend(scratch.summary(candidate['scratch_vm']))
        if 'gpus' in changes and candidate.get('gpus', []) != config.get('gpus', []):
            from . import gpu_access
            notes.extend(gpu_access.review_notes(candidate.get('gpus')))
        return {'name': name, 'changes': changes, 'runtime_effect': effect, 'notes': notes,
                **({'completion':completion} if completion else {}),
                'validation': 'Settings format checked. Builds, credentials and live prerequisites are checked when applying.'}

    def save_editor(self, name, changes, log=lambda _: None, *, expected=None):
        from . import browser_editor, browser_shell
        with self.changing(name, 'save editor settings for'):
            state = self.state / name
            if expected is not None:
                from . import editor_controls
                if editor_controls.revision(state) != expected:
                    raise ValueError('Editor settings changed after review. Review their current values before applying; the editor was not stopped.')
            previous = editor_settings.load(state)
            value = editor_settings.validate({**previous, **changes})
            if value['hermes_mobile']:
                editor_settings.check_mobile(self.config(name), value)
            editor_settings.tls_context(value)
            if value == previous:
                return {'changed': False, 'editor_stopped': False}
            browser_shell.stop(state)
            running = browser_editor.active(state)
            if running:
                log('Saving editor settings stops this browser editor and interrupts its active reply. Saved chats are kept.')
                browser_editor.stop(state)
            try:
                editor_settings.save(state, value)
            except (OSError, ValueError) as error:
                try:
                    kept = editor_settings.load(state) == previous
                except (OSError, ValueError):
                    kept = False
                effect = 'The browser editor stopped. ' if running else ''
                effect += ('The previous editor settings were kept. ' if kept else
                           'Editor settings may have changed; check them before reopening. ')
                failure = editor_settings.EditorSaveUncertain if isinstance(error, editor_settings.EditorSaveUncertain) else ValueError
                raise failure(effect + str(error)) from error
            return {'changed': True, 'editor_stopped': bool(running)}

    def assign_prompt(self, name, value, *, expected=prompt_library._UNREVIEWED):
        # The prompt is saved separately from config.json and publishes its own context.
        with operation_locks.sandbox(name, 'save the system prompt add-on for'):
            self.config(name)
            changed = prompt_library.assign(self.state / name, value, **({'expected': expected} if expected is not prompt_library._UNREVIEWED else {}))
            if changed:
                try:
                    activity.record(self.state / name, 'edited')
                except Exception as error:
                    raise PromptActivityError(f'The prompt add-on was saved and its context published, but recording activity for {name} failed: {error}. The prompt change is complete; do not repeat it to repair the activity timestamp.') from error
            return changed

    def review_profile(self, name):
        with tempfile.TemporaryDirectory(prefix='factory-profile-review-') as temporary:
            path = Path(temporary) / 'review.json'
            result = self.capture('profile-review', name, '--output', str(path))
            if result.returncode:
                raise ValueError(f'Cannot review the profile for {name} (exit {result.returncode}): '
                                 + (result.stderr.strip() or result.stdout.strip() or 'The review worker returned no diagnostic output.'))
            try:
                return json.loads(path.read_text())
            except (OSError, ValueError) as error:
                raise ValueError(f'Cannot read the profile review for {name}: {error}. '
                                 f'Worker output: {result.stdout}. Retry Review changes.') from error

    def export_chats(self, name, path):
        with operation_locks.sandbox(name, "export chats from"):
            return chat_history.export_chats(self.chat_config(name), self.state / name, path)

    def import_chats(self, name, path, *, source=None):
        with operation_locks.sandbox(name, "import chats into"):
            return chat_history.import_chats(self.chat_config(name), path, state=self.state / name, source=source)

    def chat_config(self, name):
        config = self.config(name)
        if config.get('name') != name:
            raise ValueError('Factory could not verify this sandbox’s saved configuration.')
        return config

    def communication_status(self, name):
        result = subprocess.run(self.command('communication-key', name, '--status'), text=True, capture_output=True)
        return json.loads(result.stdout) if result.returncode == 0 else None

    def search_status(self, name):
        result = subprocess.run(self.command('web-key', name, '--status'), text=True, capture_output=True)
        return json.loads(result.stdout) if result.returncode == 0 else None

    def search_keys(self, name):
        result = subprocess.run(self.command('web-key', name, '--export-keys'), text=True, capture_output=True)
        if result.returncode:
            # stdout is the credential export; never include it in an error.
            cause = model_providers.diagnostic(result.stderr) or 'The key export command returned no diagnostic output.'
            raise ValueError(f'Cannot copy Web Search API keys from {name} (exit {result.returncode}): {cause}. '
                             'Try copying again, or leave Include Web Search API keys unchecked.')
        return json.loads(result.stdout)

    def check_creation(self, draft, approved=None):
        from .creation import check_draft
        return check_draft(self.state, draft, approved)

    def save_configuration(self, draft, log, *, creation_token=None, progress=None):
        from .job_progress import Progress
        pending = draft.get('_hosted_changes', {})
        progress = progress or Progress(['Save sandbox configuration', 'Save connection and editor settings'])
        name = draft['name']
        state = self.state / name
        if state.exists() and not creation_token:
            raise ValueError('That sandbox name is already saved; choose another name.')
        with tempfile.TemporaryDirectory(prefix='pi-sandbox-cockpit-') as temp:
            selected = Path(temp) / 'options.json'
            # Hosted connections are saved after create, before any runtime starts.
            initial_options = dict(draft['options'])
            if initial_options.get('voice_input_source') in pending:
                initial_options['voice_input'] = False
            if initial_options.get('voice_output_source') in pending:
                initial_options['voice_output'] = False
            write_json(selected, initial_options)
            args = ['create', name, '--profile', draft['profile'], '--workspace', draft['workspace'],
                    '--engine', draft['engine'], '--image-source',
                    image_sources.choice(draft.get('image_source', DEFAULT_SETTINGS['image_source'])),
                    '--options-file', str(selected)]
            if draft.get('_profile_digest'):
                args += ['--profile-digest', draft['_profile_digest']]
            if draft.get('_common_digest'):
                args += ['--common-digest', draft['_common_digest']]
            if '_reviewed_inputs' in draft:
                reviewed_inputs = Path(temp) / 'reviewed-inputs.json'
                write_json(reviewed_inputs, draft['_reviewed_inputs'])
                args += ['--reviewed-creation-inputs', str(reviewed_inputs)]
            if draft.get('_frozen_inputs'):
                frozen_file = Path(temp) / 'inputs.json'
                write_json(frozen_file, {**draft['_frozen_inputs'], 'advisors': draft.get('advisors', {})})
                args += ['--frozen-inputs', str(frozen_file)]
            if draft.get('_curlie_list'):
                args += ['--curlie-list', draft['_curlie_list']]
            if coding_agent(draft) != 'pi':
                args += ['--primary-agent', draft['primary_agent'], '--primary-auth', draft['primary_auth']]
            if draft.get('ssh', {}).get('hosts'):
                ssh_file = Path(temp) / 'ssh.json'
                write_json(ssh_file, draft['ssh'])
                args += ['--ssh-file', str(ssh_file)]
            if draft.get('repositories'):
                repository_file = Path(temp) / 'repositories.json'
                write_json(repository_file, draft['repositories'])
                args += ['--repositories-file', str(repository_file)]
            if draft.get('connector_ids'):
                reviewed_choices = '_connector_routes' in draft or '_connector_instructions' in draft
                for identifier in draft['connector_ids']:
                    grants = draft.get('connector_operations', {}).get(identifier)
                    choice = identifier if reviewed_choices or grants is None else identifier + ':' + ','.join(grants)
                    args += ['--connector', choice]
                if reviewed_choices:
                    reviewed = Path(temp) / 'connector-review.json'
                    write_json(reviewed, {'routes': draft.get('_connector_routes', {}),
                                          'agent_instructions': draft.get('_connector_instructions', {}),
                                          'operations': draft.get('connector_operations', {})})
                    args += ['--connector-review-file', str(reviewed)]
            if draft.get('aws_access'):
                grant_file = Path(temp) / 'aws-access.json'
                write_json(grant_file, draft['aws_access'])
                args += ['--aws-access-file', str(grant_file)]
            if 'system_prompt' in draft:
                prompt_file = Path(temp) / 'system-prompt.json'
                write_json(prompt_file, draft['system_prompt'])
                args += ['--system-prompt-file', str(prompt_file)]
            if creation_token:
                args += ['--creation-token', creation_token]
            folder_file = Path(temp) / 'folders.json'
            write_json(folder_file, draft.get('extra_folders', []))
            args += ['--folders-file', str(folder_file), '--working-directory', draft.get('working_directory', '.')]
            if draft.get('_reviewed_folders'):
                args += ['--reviewed-folders']
            if draft.get('reuse_from'):
                args += ['--reuse-from', draft['reuse_from']]
                if draft.get('_reuse_config_revision'):
                    args += ['--reuse-config-revision', draft['_reuse_config_revision']]
                if draft.get('_reuse_instance'):
                    args += ['--reuse-instance', draft['_reuse_instance']]
                if draft.get('_reuse_state_revision'):
                    args += ['--reuse-state-revision', draft['_reuse_state_revision']]
                if shares_editable_profile(draft):
                    args += ['--reuse-editable-profile']
            for skill in draft.get('remove_skills', []):
                args += ['--omit-skill', skill]
            if draft['network'] != 'unrestricted':
                rules = Path(temp) / 'allowlist.txt'
                rules.write_text(draft['allowlist'])
                args += ['--allowlist', str(rules)]
            if draft['network'] != 'allowlist':
                args += ['--network', draft['network']]
            for gpu in draft.get('gpus', []):
                args += ['--gpu', gpu]
            if 'scratch_vm' in draft:
                args += ['--scratch-vm', json.dumps(draft['scratch_vm'])]
            for field, flag in [('memory', '--memory'), ('env_file', '--env-file'), ('pi_config', '--pi-config')]:
                if draft.get(field):
                    args += [flag, draft[field]]
            for skill in draft.get('library_skills', []):
                args += ['--skill', skill]
            if draft.get('skill_repo'):
                args += ['--skill-source', draft['skill_repo'], '--skill-path', draft['skill_path']]
            if draft.get('local_model_ports'):
                args += ['--local-model-ports', draft['local_model_ports']]
            providers=Path(temp)/'providers.json'
            write_json(providers,draft.get('model_providers',{'local':{}}))
            args += ['--providers-file',str(providers)]
            args += ['--subagents' if draft['subagents'] else '--no-subagents']
            for provider in draft.get('advisors', {}).get('providers', []):
                args += ['--advisor', provider]
            with progress.stage('Save sandbox configuration'):
                self.run(args, log)
        with progress.stage('Save connection and editor settings'):
            if pending:
                config = self.config(name)
                config['hosted_connections'] = {p: hosted_models.connection(v) for p,v in pending.items()}
                if draft['options'].get('voice_input_source') in pending:
                    config['options']['voice_input'] = draft['options']['voice_input']
                if draft['options'].get('voice_output_source') in pending:
                    config['options']['voice_output'] = draft['options']['voice_output']
                activity.save_config(state, config)
                (state / 'squid.conf').write_text(sandbox.network_policy(config, sandbox.parse_rules(draft['allowlist'])))
            editor_settings.save(state, draft.get('editor', editor_settings.DEFAULTS))
        return state

    def create(self, draft, key, log, cancellation=None, *, creation_token=None):
        editor_settings.check_mobile(draft, draft.get('editor') or {})
        if cancellation is not None:
            return cancellation.run(self, draft, key, log)
        from .job_progress import Progress
        pending = draft.get('_hosted_changes', {})
        imports = draft.get('_advisor_imports', [])
        labels = ['Save sandbox configuration', 'Save connection and editor settings']
        if creation_token:
            labels.append('Check sandbox resource ownership')
        labels += ['Prepare sandbox images', 'Start sandbox containers', 'Configure sandbox services']
        labels += ['Save ' + hosted_models.PROVIDERS[value['provider']] + ' connection' for value in pending.values()]
        labels += ['Import ' + provider + ' advisor sign-in' for provider in imports]
        progress = Progress(labels)
        name = draft['name']
        state = self.save_configuration(draft, log, creation_token=creation_token, progress=progress)
        if creation_token:
            from .creation import prepare_resources
            with progress.stage('Check sandbox resource ownership'):
                prepare_resources(state, creation_token)
        with progress.stage('Prepare sandbox images'):
            self.run(['build', name], log)
        with progress.stage('Start sandbox containers'):
            self.run(['up', name], log)
        with progress.stage('Configure sandbox services'):
            self.setup(name, draft, key, log, runtime_ready=True)
        for value in pending.values():
            with progress.stage('Save ' + hosted_models.PROVIDERS[value['provider']] + ' connection'):
                self.hosted_save(name, value)
                log(hosted_models.PROVIDERS[value['provider']] + ' connection saved.')
        for provider in imports:
            with progress.stage('Import ' + provider + ' advisor sign-in'):
                self.run(['advisor-import', name, provider], log)
        if draft.get('advisors', {}).get('providers'):
            log(f'Advisors added. Open {ADVISORS_PATH} to sign in or check the copied sign-ins.')

    def approval_models(self, name):
        config = self.pi_config(name)
        models = hosted_models.request(config, 'approval-catalogue')['models']
        routes = inference.routes(config)
        managed = {name for name, route in routes.items() if not route.get('local')}
        if managed:
            connected = inference.credentials(config, self.state / name, {'status': True})['configured']
            models = [m for m in models if m['provider'] not in managed or m['provider'] in connected]
        return sorted(models, key=lambda m: (m['provider'], m['id']))

    def save_approval_model(self, name, model, log):
        with self.changing(name, 'select an approval model in', pi=True):
            if model != 'current' and not any(m['provider'] + '/' + m['id'] == model for m in self.approval_models(name)):
                raise ValueError('This model is no longer available. Choose another model for approvals.')
            self.update_settings(name, {'approval_model': model}, log)

    def hosted_request(self, name, action, **values):
        config = self.pi_config(name)
        if action == 'status':
            from . import inference
            status = inference.credentials(config, self.state / name, {'status': True}) if inference.enabled(config) else {'configured': []}
            connected = status['configured']
            return {'providers': [{'provider': provider, 'configured': provider in connected, 'has_key': provider in connected,
                                    'assignment': status.get('assignments', {}).get(provider), **value}
                                  for provider, value in config.get('hosted_connections', {}).items()]}
        return hosted_models.request(config, action, **values)

    def hosted_save(self, name, value):
        with self.changing(name, 'save the model connection for', pi=True):
            return hosted_models.save(self.config(name), self.state / name, value)

    def hosted_remove(self, name, provider):
        with self.changing(name, 'remove the model connection for', pi=True):
            return hosted_models.remove(self.config(name), self.state / name, provider)

    def hosted_select(self, name, provider, model, **values):
        with self.changing(name, 'select a model in', pi=True):
            result = hosted_models.select(self.config(name), provider, model, **values)
            activity.record(self.state / name, 'edited')
            return result

    def current_model(self, name):
        """Read the global default targeted by model selection; leave project overrides intact."""
        with operation_locks.sandbox(name, 'read the selected model in'):
            return hosted_models.request(self.pi_config(name), 'current-selection')

    def hosted_test(self, name, provider, model, **values):
        with self.changing(name, 'test a model in', pi=True):
            return hosted_models.select(self.config(name), provider, model, test=True, **values)

    def local_models(self, name, *, refresh=False):
        with operation_locks.sandbox(name, 'read local models from'):
            config = self.pi_config(name)
            if not config.get('local_model_ports'):
                return {'models': []}
            if refresh:
                if 'model_providers' in config:
                    model_providers.configure(config, self.state / name, 'refresh', provider='local')
                else:
                    sandbox.initialize_models(config, self.state / name)
            return hosted_models.request(config, 'local-catalogue',
                                         localPorts=sandbox.local_model_ports(config['local_model_ports']))

    def local_select(self, name, provider, model, *, expected_selection=None):
        with self.changing(name, 'select a local model in', pi=True) as config:
            if not config.get('local_model_ports'):
                raise ValueError(f'No local model ports are configured for {name}. Enable a local server in Model Providers.')
            result = hosted_models.request(config, 'select', provider=provider, model=model,
                                          localPorts=sandbox.local_model_ports(config['local_model_ports']),
                                          **({'expectedSelection': expected_selection} if expected_selection is not None else {}))
            activity.record(self.state / name, 'edited')
            return result

    def plugin_model(self, name, action, *, provider, refresh=False, model=None, expected_selection=None):
        with self.changing(name, 'configure a plugin model in', pi=True):
            config = self.config(name)
            manifest = next((row['manifest'] for row in config.get('model_providers', ())
                             if row['name'] == provider), {})
            if provider == 'local' or not provider_credentials.scope(provider, manifest.get('inference')):
                raise ValueError('Choose an enabled provider plugin with a managed key.')
            if action == 'catalogue':
                if refresh:
                    self.provider(name, provider, 'refresh', None, lambda line: print(line, file=sys.stderr))
                return hosted_models.request(config, 'catalogue', provider=provider, plugin=True)
            if action != 'select':
                raise ValueError('Unsupported model operation.')
            result = hosted_models.request(config, 'select', provider=provider, plugin=True, model=model,
                                          **({'expectedSelection': expected_selection} if expected_selection is not None else {}))
            activity.record(self.state / name, 'edited')
            return result

    def configure_adapter(self, name, provider, log):
        """Run one applied custom adapter without accepting credentials or actions."""
        with self.changing(name, 'configure a custom model adapter in', pi=True) as config:
            selected = next((row for row in config.get('model_providers', ()) if row['name'] == provider), None)
            if not selected or provider == 'local' or selected.get('manifest', {}).get('inference'):
                raise ValueError(f'Provider {provider!r} is not an enabled custom adapter. Use its local or managed model controls instead.')
            results = model_providers.configure(config, self.state / name, 'refresh', provider, log=log)
            if not isinstance(results, list) or len(results) != 1 or results[0].get('provider') != provider:
                raise ValueError(f'Custom adapter {provider!r} returned no matching operation result. Inspect its diagnostic before retrying; its model files may have changed.')
            result = results[0]
            if result['state'] != 'ready':
                raise ValueError(f'Custom adapter {provider!r} returned {result["state"]}: {result["message"]}. '
                                 'Correct its connection or authentication, then review setup again; its model files may have changed.')
            return result

    def save_communication_keys(self, name, changes, log):
        if changes:
            result = self.capture('communication-key', name, '--keys-stdin', payload=json.dumps(changes))
            if result.returncode:
                detail = model_providers.diagnostic(result.stderr or result.stdout)
                for key in changes.values():
                    detail = model_providers.diagnostic(detail, key)
                raise ValueError(f'Cannot save Slack credentials for {name} (exit {result.returncode}): '
                                 + (detail or 'The credential command returned no diagnostic output.'))
            log('Slack credentials saved in the sandbox.')

    def _assign_local_keys(self, config, choices, log):
        for port, choice in choices.items():
            provider_credentials.assign(config, self.state / config['name'], inference.local_route_id(port), **choice)
        if choices:
            log('Local server keys assigned.')

    def _configure_created_providers(self, name, draft, log):
        """Use the runtime whose startup just succeeded inside this creation job."""
        keys = draft.get('_provider_keys', {})
        choices = draft.get('_provider_credential_choices', {})
        local_keys = draft.get('_local_model_keys', {})
        discover = not draft['open_editor'] and (draft.get('local_model_ports') or draft.get('model_providers'))
        if not (keys or choices or local_keys or discover or '_local_selection' in draft):
            return
        with operation_locks.sandbox(name, 'configure providers for'):
            config = self.pi_config(name)
            state = self.state / name
            workspace = sandbox.inspect(config, sandbox.names(config)[0])
            if not workspace or not workspace['State']['Running']:
                raise ValueError(f'Cannot configure providers for {name}: its newly started workspace is no longer running.')
            self._assign_local_keys(config, local_keys, log)
            # A saved-key choice takes precedence over an earlier supplied key.
            refresh = {provider: key.strip() for provider, key in keys.items() if provider not in choices}
            for provider, choice in choices.items():
                _, plugin = self._assign_provider_key(name, config, provider, choice)
                if plugin:
                    refresh[plugin] = None
                log('API key assigned. Subsequent requests use it.')
            if discover:
                selected = model_providers.selections(config)
                if not selected:
                    raise ValueError(f'No model provider is enabled for {name}. Select a provider before requesting discovery.')
                for row in selected:
                    refresh.setdefault(row['name'], None)
            elif '_local_selection' in draft:
                # The editor cannot select a model that hasn't been discovered yet.
                refresh.setdefault('local', None)
            for provider, key in refresh.items():
                try:
                    model_providers.configure(config, state, 'refresh', provider, key, log=log)
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    cause = model_providers.diagnostic(str(error), key)
                    raise ValueError(f'Could not refresh provider {provider} for {name}: {cause}') from None

    def setup(self, name, draft, key, log, *, runtime_ready=False):
        if draft.get('_repository_tokens'):
            from . import repository_access
            from .cli_support import remember_secret
            from .connectors.companion.repository_store import validate_token
            config = self.config(name)
            for identifier, token in draft['_repository_tokens'].items():
                remember_secret(token)
                validate_token(token)
                repository_access.private_operation(config, self.state / name,
                    {'operation': 'save-token', 'repository': identifier, 'token': token})
            log('Repository tokens saved.')
        if coding_agent(draft) not in ('pi', 'hermes', 'opencode'):
            return
        if runtime_ready:
            self._configure_created_providers(name, draft, log)
        for action, provider, value in setup_requests(draft, key, runtime_ready=runtime_ready):
            if action == 'local-keys':
                self._assign_local_keys(self.config(name), value, log)
            elif action == 'provider-key':
                self.provider(name, provider, 'refresh', value, log)
            elif action == 'provider-choice':
                self.assign_provider_key(name, provider, value, log)
            elif action == 'communication-keys':
                self.save_communication_keys(name, value, log)
            elif action == 'web-keys':
                result = self.capture('web-key', name, '--keys-stdin', payload=json.dumps(value))
                if result.returncode:
                    detail = model_providers.diagnostic(result.stderr or result.stdout)
                    for secret in value.values():
                        detail = model_providers.diagnostic(detail, secret)
                    raise ValueError(f'Cannot save Web Search credentials for {name} (exit {result.returncode}): '
                                     + (detail or 'The credential command returned no diagnostic output.'))
                log('Search API keys saved in the sandbox.')
            elif action == 'discover':
                self.run(['configure', name], log)
    def provider(self, name, provider, action, key, log):
        args = ['configure', name, '--provider', provider]
        if action in ('status', 'preview'):
            args += ['--' + action]
        if key is not None:
            args += ['--key-stdin']
        result = self.capture(*args, payload=key or '')
        output = model_providers.diagnostic(result.stdout, key)
        if output:
            log(output)
        error = model_providers.diagnostic(result.stderr, key)
        if error:
            log(error)
        if result.returncode:
            # The full diagnostic is in the job output; keep the summary actionable.
            lines = (error or output).splitlines()
            cause = lines[-1] if lines else 'The configure command returned no diagnostic output.'
            raise ValueError(f'Could not {action} provider {provider} for {name} '
                             f'(exit {result.returncode}): {cause}')
        if action not in ('status','preview'):
            log('Reload an open Pi/FrostPi session before selecting newly discovered models.')

    def provider_key_status(self, name, *, local=False):
        config = self.pi_config(name)
        if local:
            dev = sandbox.names(config)[0]
            runtime = sandbox.inspect(config, dev)
            if not runtime or not runtime['State']['Running']:
                raise ValueError('Start the sandbox to manage its local server keys.')
            result = subprocess.run([config['engine'], 'exec', dev, 'node', '-e',
                "const fs=require('fs');const config=JSON.parse(fs.readFileSync(process.env.PI_CODING_AGENT_DIR+"
                "'/local-pi-models.json'));if(!config.gateway)process.exit(1);"],
                capture_output=True, text=True, timeout=15)
            if result.returncode:
                raise ValueError('Use Actions → Update sources and recreate… to enable local server keys.')
        return inference.credentials(config, self.state / name, {'status': True})

    def _assign_provider_key(self, name, config, provider, choice):
        local = bool(inference.routes(config).get(provider, {}).get('local'))
        status = self.provider_key_status(name, local=local)
        assignment = provider_credentials.assign(config, self.state / name, provider, **choice)
        plugin = None
        if provider not in status['configured'] and provider not in config.get('hosted_connections', {}):
            plugin = 'local' if local else provider
        return assignment, plugin

    def assign_provider_key(self, name, provider, choice, log, *, refresh=True):
        with self.changing(name, 'assign a model key to', pi=True) as config:
            if refresh:
                assignment, plugin = self._assign_provider_key(name, config, provider, choice)
            else:
                assignment = provider_credentials.assign(config, self.state / name, provider, **choice)
                plugin = None
            if plugin and refresh:
                self.provider(name, plugin, 'refresh', None, log)
            log('API key assigned. Subsequent requests use it.')
            return assignment

    def disconnect_provider_key(self, name, provider):
        with self.changing(name, 'disconnect a model key from', pi=True):
            from . import inference
            from .sandbox_options import check_reviewer_provider
            config = self.config(name)
            check_reviewer_provider(config, provider)
            return inference.credentials(config, self.state / name, {'id': provider, 'remove': True})

    def update(self, name, draft, key, log, update=None):
        changes = update_changes(draft)
        with operation_locks.sandbox(name, 'apply settings to'), \
                tempfile.TemporaryDirectory(prefix='pi-sandbox-settings-') as temp:
            path = Path(temp) / 'settings.json'
            write_json(path, changes)
            self.run_update(['update', name, '--settings-file', str(path)], log, update)
            self.setup(name, draft, key, log)

    def update_settings(self, name, settings, log, update=None, *, revision=None):
        with tempfile.TemporaryDirectory(prefix='sandbox-settings-') as temp:
            path = Path(temp) / 'settings.json'
            write_json(path, settings)
            args = ['update', name, '--settings-file', str(path)]
            if revision is not None:
                args += ['--revision', revision]
            self.run_update(args, log, update)

    def repository_token(self, name, repository, token, *, forget=False):
        from . import repository_access
        from .cli_support import remember_secret
        remember_secret(token)
        with self.changing(name, 'set up repository access in'):
            config = self.config(name)
            return repository_access.login(config, self.state / name, repository['url'], forge=repository['forge'],
                                           forget=forget, token=token)

    def repository_token_status(self, name):
        from . import repository_access, sandbox
        config = self.config(name)
        exists = repository_access.private_exists(config)
        current = sandbox.inspect(config, repository_access.names(config)[0])
        tokens = (repository_access.deliver(config, current['Id'], {'operation': 'metadata'})
                  if current and current['State']['Running'] else {} if not exists else None)
        return {'volume': exists, 'tokens': tokens}

    def repository_tokens(self, name, *, forget=None):
        from . import repository_access
        with self.changing(name, 'inspect repository tokens in' if forget is None else 'forget a repository token in'):
            config = self.config(name)
            if forget is None and not repository_access.private_exists(config):
                return {}
            return repository_access.private_operation(config, self.state / name,
                {'operation': 'metadata'} if forget is None else {'operation': 'forget-token', 'repository': forget})

    def ssh_settings(self, name, settings, log, git_identity, update=None):
        with tempfile.TemporaryDirectory(prefix='sandbox-ssh-') as temp:
            path = Path(temp) / 'settings.json'
            selected = options(self.config(name).get('options'))
            selected['git_identity'] = git_identity
            write_json(path, {'ssh': settings, 'options': options(selected)})
            self.run_update(['update', name, '--settings-file', str(path)], log, update)

    def ssh_key(self, name, generate=False):
        result = subprocess.run(self.command('ssh-generate-key' if generate else 'ssh-public-key', name),
                                text=True, capture_output=True)
        if result.returncode:
            raise ValueError(safe_text(result.stderr.strip() or 'Could not read the SSH public key'))
        rows = result.stdout.strip().splitlines()
        if not rows or not re.fullmatch(r'(?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) [A-Za-z0-9+/]+={0,2}(?: [^\r\n]*)?', rows[-1]):
            raise ValueError('The SSH companion did not return a public key')
        return rows[-1]

    def advisors(self, name, settings, log, update=None):
        with tempfile.TemporaryDirectory(prefix='sandbox-advisors-') as temp:
            path = Path(temp) / 'settings.json'
            write_json(path, {'advisors': settings})
            self.run_update(['update', name, '--settings-file', str(path)], log, update)

    def models(self, name, mode, log):
        if mode not in ('preview', 'refresh'):
            raise ValueError('Unknown discovery action')
        with operation_locks.sandbox(name, f'{mode} models for'):
            self.start(name, log)
            self.run(['configure', name] + (['--preview'] if mode == 'preview' else []), log)
        if mode == 'refresh':
            log('In an already open Pi/FrostPi session, refresh there too before selecting a model with /model.')



class SandboxAlert(NamedTuple):
    title: str
    description: str
    button: str
    action: str
    blocking: bool = False


def gateway_down(record):
    return (record.get('dev') == 'running' and record.get('proxy') in ('exited', 'stopped', 'missing', 'dead')
            and sandbox.needs_gateway(record.get('config', {})))


def sandbox_alerts(record):
    if record.get('creation') == 'interrupted':
        return [SandboxAlert('Creation interrupted',
            'Delete the incomplete sandbox before trying again. The host workspace is kept.',
            'Delete sandbox…', 'delete', True)]
    if record.get('creation') == 'running':
        return [SandboxAlert('Creation in progress',
            'Another Factory process is still creating this sandbox. Refresh to check it again.',
            'Refresh sandbox list', 'refresh-creation', True)]
    alerts = []
    if record.get('library_updates'):
        alerts.append(SandboxAlert('Library updates', 'Review changes to profiles, provider plugins and skills.',
                                   'View updates…', 'library-updates'))
    if gateway_down(record):
        alerts.append(SandboxAlert('Network gateway offline',
            'Check your sandbox connections and restore the gateway.', 'Diagnose', 'diagnose'))
    request = record.get('settings_request') or {}
    if request.get('attention'):
        alerts.append(SandboxAlert('Settings request',
            request.get('label', 'Settings') + ' · ' + request.get('status_label', 'Review needed'),
            'Review request…' if request.get('state') == 'pending' else 'View request…', 'settings-request'))
    ssh_alert = {
        'locked': SandboxAlert('SSH key locked',
            'Git over SSH is unavailable until this key is unlocked.',
            'Unlock existing key…', 'ssh-key-alert', True),
        'missing': SandboxAlert('SSH key missing',
            'Add a key to use Git over SSH in this sandbox.',
            'Set up SSH key…', 'ssh-key-alert', True),
        'unavailable': SandboxAlert('SSH service unavailable',
            'Couldn’t reach the SSH service. Check this sandbox’s containers.',
            'View containers', 'containers', True),
    }.get(record.get('ssh_key_state'))
    if ssh_alert:
        alerts.append(ssh_alert)
    if coding_agent(record.get('config', {})) == 'pi' and record.get('chat_editor') == 'pendant':
        alerts.append(SandboxAlert('Editor update available',
            'This sandbox still uses Pendant. Switching to FrostPi restarts the sandbox and keeps your workspace and saved chats.',
            'Update to FrostPi…', 'rebuild'))
    return alerts

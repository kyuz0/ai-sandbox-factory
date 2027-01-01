#!/usr/bin/env python3
"""Create and manage coding agent sandboxes with Podman or Docker."""
import argparse
from . import activity, runtime_context, settings_catalog
from .cli import COMMAND
from .containers.dev.shared.network_rules import literal_address, parse_rules
from . import frozen_inputs, sandbox_skills
from . import sandbox_extensions
from . import sandbox_advisors
from . import sandbox_ssh
from . import inference, aws_access, primary_workspace, connectors, connector_settings, repositories, repository_access
from . import registry, model_providers, browser_viewer, folders, host_platform, updating, prompt_library
from . import editor_settings, operation_locks, system_packages, profile_runtime, profile_spec, profile_services, profile_edit, service_data, image_sources, image_builds
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
from . import web_access, network_groups, communications, scratch
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import stat
from contextvars import ContextVar
import time
from urllib.parse import urlsplit
from types import SimpleNamespace
from uuid import uuid4
from .sandbox_options import (MAIN_AGENT_SANDBOX, RESOURCE_PREFIX, SANDBOX_NAME, SANDBOX_NAME_ERROR,
                              options, memory_limit, permissions, write_json, guidance)

ROOT = Path(__file__).resolve().parent
LABEL = 'io.pi-sandbox-factory.name'
EDITABLE_SETTINGS = frozenset({'gpus', 'image_source', 'repositories', 'aws_access', 'working_directory', 'extra_folders', 'ssh', 'advisors', 'network', 'allowlist', 'memory', 'subagents', 'env_file', 'options', 'skill_source', 'skill_path', 'remove_skills', 'library_skills', 'local_model_ports', 'model_providers', 'curlie_list'})
EDITABLE_SETTINGS |= {'scratch_vm'}
PI_VERSION = '1.11.0'
LIFECYCLE_COMMANDS = ('update-containers', 'service-data-export', 'service-data-restore', 'profile-fork', 'profile-review', 'profile-apply', 'create', 'build', 'up', 'down',
                      'delete', 'update', 'recreate', 'network', 'policy', 'install-system-packages',
                      'configure', 'primary-login', 'primary-import', 'repository-login', 'repository-tokens')
LOOPBACK_ENV = {'NO_PROXY': 'localhost,127.0.0.1,::1', 'no_proxy': 'localhost,127.0.0.1,::1'}
RUNTIME_ENV = {
    'HTTP_PROXY': 'http://127.0.0.1:3128', 'HTTPS_PROXY': 'http://127.0.0.1:3128',
    'http_proxy': 'http://127.0.0.1:3128', 'https_proxy': 'http://127.0.0.1:3128',
    **LOOPBACK_ENV,
    'NODE_USE_ENV_PROXY': '1',
}


def tree_digest(path):
    digest = hashlib.sha256()
    for file in sorted(path.rglob('*')):
        if any(part in {'.git', '__pycache__'} for part in file.relative_to(path).parts):
            continue
        if file.is_symlink():
            raise ValueError(f'Profile/build contexts must not contain symlinks: {file}')
        if file.is_file():
            digest.update(str(file.relative_to(path)).encode() + b'\0' + file.read_bytes() + b'\0')
    return digest.hexdigest()[:16]


def load_profile(value):
    return _profile_from_directory(registry.resolve('profile', value), value)


def _profile_from_directory(candidate, value):
    path = directory(candidate)
    metadata = json.loads((path / 'profile.json').read_text())
    if not registry.NAME.fullmatch(metadata.get('name', '')):
        raise ValueError('profile.json requires a lowercase name (letters, digits, hyphens)')
    for filename in ('Dockerfile', 'profile.md'):
        if not (path / filename).is_file():
            raise ValueError(f'Profile is missing {filename}: {path}')
    profile = {'name': metadata['name'], 'description': metadata.get('description', ''),
               'path': str(path), 'digest': tree_digest(path), 'registry_name': value}
    if path.resolve().parent == (ROOT / 'profiles').resolve():
        profile['factory_profile'] = path.name
        profile['factory_profile_digest'] = profile['digest']
    services = profile_spec.services(metadata, path)
    if services:
        profile['services'] = services
    if 'agents' in metadata:
        profile['agents'] = metadata['agents']
    unreviewed_tools = profile_spec.unreviewed_tools(metadata)
    if unreviewed_tools:
        profile['unreviewed_tools'] = unreviewed_tools
    if metadata.get('defaults'):
        profile['defaults'] = metadata['defaults']
    if 'git_source' in metadata:
        source = metadata['git_source']
        if (not isinstance(source, str) or not source
                or source.startswith('-') or any(c.isspace() for c in source)):
            raise ValueError('git_source must be a Git repository URL without whitespace')
        if (path / 'source').exists():
            if not registry.bundled_source(path):
                raise ValueError('This profile declares git_source but source/ has no saved source-revisions.json. '
                                 'Remove git_source and git_ref to use these bundled files, or remove source/ to fetch the repository.')
        else:
            profile['git_source'] = source
    return profile


def publish_snapshot(source, destination, *, preserve_files=False):
    if destination.exists():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.snapshot-', dir=destination.parent) as temporary:
        staged = Path(temporary) / 'snapshot'
        shutil.copytree(source, staged, ignore=None if preserve_files else shutil.ignore_patterns('.git', '__pycache__'))
        try:
            staged.rename(destination)
        except OSError as error:
            if error.errno not in (errno.EEXIST, errno.ENOTEMPTY) or not destination.is_dir():
                raise


def snapshot_layout(root, *, executable_bits_only=False):
    values = []
    for path in sorted(root.rglob('*')):
        name = path.relative_to(root)
        if not any(part in {'.git', '__pycache__'} for part in name.parts):
            mode = path.stat().st_mode & (0o7111 if executable_bits_only else 0o7777)
            values.append((name.as_posix(), path.is_dir(), mode))
    return values


def build_context_digest(root, *, portable=False, all_permissions=False):
    """Hash build inputs, including directory layout and executable/special permissions.

    A portable package includes every member explicitly present in its archive.
    Ordinary authored sources omit Git metadata and Python caches at publication.
    """
    root = Path(root)
    digest = hashlib.sha256()
    for path in [root, *sorted(root.rglob('*'))]:
        relative = path.relative_to(root)
        if not portable and any(part in {'.git', '__pycache__'} for part in relative.parts):
            continue
        mode = path.lstat().st_mode
        directory = stat.S_ISDIR(mode)
        if not directory and not stat.S_ISREG(mode):
            raise ValueError(f'Build input {path} must be a regular file or directory. Replace it and retry.')
        permissions = stat.S_IMODE(mode) & (0o7777 if all_permissions else 0o7111)
        digest.update(json.dumps([relative.as_posix(), directory, permissions]).encode())
        if not directory:
            with path.open('rb') as stream:
                contents = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    contents.update(chunk)
                digest.update(contents.digest())
    return digest.hexdigest()


def publish_package(source, parent, digest, *, portable=False):
    if portable:
        # The legacy digest intentionally omits repository metadata. Keep all
        # archive members distinct, even across equal legacy digests.
        target = Path(parent) / (digest + '-' + build_context_digest(source, portable=True, all_permissions=True))
    else:
        target = snapshot_destination(source, parent, digest)
    publish_snapshot(source, target, preserve_files=portable)
    return target


def snapshot_destination(source, parent, digest):
    """Keep the original snapshot path unless equal file bytes have a different layout."""
    source, target = Path(source), Path(parent) / digest
    if not target.is_dir() or source.resolve() == target.resolve():
        return target
    source_layout = snapshot_layout(source)
    if source_layout == snapshot_layout(target):
        return target
    # tree_digest identifies file names and bytes, but build contexts can also
    # depend on executable modes and empty directories.
    variant = hashlib.sha256(json.dumps(source_layout).encode()).hexdigest()[:16]
    return target.with_name(f'{digest}-{variant}')


def snapshot_profile(profile, state, *, expected_digest=None, expected_context=None, expected_output=None):
    def context(path):
        return build_context_digest(path, portable=profile.get('portable_files', False), all_permissions=True)

    if expected_context is not None and context(profile['path']) != expected_context:
        raise ValueError(f'Profile {profile["name"]!r} permissions or directory layout changed after review.')
    if expected_digest is not None and (profile['digest'] != expected_digest or tree_digest(Path(profile['path'])) != expected_digest):
        raise ValueError(f'Profile {profile["name"]!r} changed after review. Review its current files before creating the sandbox.')
    if profile.get('git_source'):
        state.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.profile-', dir=state) as temp:
            staging = Path(temp) / 'profile'
            checkout = Path(temp) / 'checkout'
            shutil.copytree(profile['path'], staging,
                            ignore=shutil.ignore_patterns('.git', '__pycache__'))
            if (expected_digest is not None and tree_digest(staging) != expected_digest
                    or expected_context is not None and context(staging) != expected_context):
                raise ValueError(f'Profile {profile["name"]!r} changed while staging its reviewed files. Review the current profile before retrying.')
            # Authenticate on the host; never put Git credentials or metadata in images.
            run(['git', 'clone', '--recurse-submodules', '--', profile['git_source'], str(checkout)])
            tree_digest(checkout)  # Reject symlinked build inputs before copying.
            shutil.copytree(checkout, staging / 'source',
                            ignore=shutil.ignore_patterns('.git', '__pycache__'))
            revision = run(['git', '-C', str(checkout), 'rev-parse', 'HEAD'], capture=True).stdout.strip()
            submodules = run(['git', '-C', str(checkout), 'submodule', 'status', '--recursive'],
                             capture=True).stdout
            (staging / 'source-revisions.json').write_text(json.dumps(
                {'commit': revision, 'submodules': [
                    {'commit': line[1:41], 'path': line[42:].split(' (', 1)[0]}
                    for line in submodules.splitlines()]}, indent=2) + '\n')
            digest = tree_digest(staging)
            staged_context = context(staging)
            if expected_output is not None and staged_context != expected_output:
                raise ValueError(f'Profile {profile["name"]!r} fetched source changed after review.')
            destination = snapshot_destination(staging, state / 'profiles', digest)
            if not destination.exists():
                destination.parent.mkdir(parents=True, exist_ok=True)
                staging.rename(destination)
            if expected_context is not None and (tree_digest(destination) != digest or context(destination) != staged_context):
                raise ValueError(f'Profile {profile["name"]!r} destination differs from its reviewed files.')
            # A saved snapshot builds offline from its fetched inputs. Only an explicit
            # recreate --profile fetches a new source version.
            return {key: value for key, value in dict(profile, path=str(destination),
                    digest=digest, source_commit=revision).items() if key != 'git_source'}
    destination = publish_package(profile['path'], state / 'profiles', profile['digest'],
                                  portable=profile.get('portable_files', False))
    if (expected_digest is not None and tree_digest(destination) != expected_digest
            or expected_context is not None and context(destination) != expected_context):
        raise ValueError(f'Profile {profile["name"]!r} snapshot does not match its reviewed files. Review the current profile before retrying.')
    return dict(profile, path=str(destination))


def selected_profile(config):
    return config.get('profile') or load_profile('base')


def common_profile():
    path = ROOT / 'containers/dev'
    return dict(name='common', path=str(path), digest=tree_digest(path),
                **json.loads((path / 'package-source.json').read_text()))


_build_cancelled = ContextVar('profile_build_cancelled', default=None)


@contextmanager
def cancellable_build(cancelled):
    token = _build_cancelled.set(cancelled)
    try:
        yield
    finally:
        _build_cancelled.reset(token)


def run(argv, capture=False, check=True, **kwargs):
    cancelled = _build_cancelled.get()
    if cancelled is not None:
        if cancelled():
            raise updating.UpdateCancelled()
        command = [str(x) for x in argv]
        process = subprocess.Popen(command, text=True, start_new_session=True,
                                   stdout=subprocess.PIPE if capture else None, **kwargs)
        try:
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=.1)
                    break
                except subprocess.TimeoutExpired:
                    if cancelled():
                        raise updating.UpdateCancelled()
        except BaseException as error:
            if process.poll() is None:
                if not host_platform.stop_process_group(process):
                    raise updating.StopFailed(f'Cannot stop profile build process {process.pid}. Its sandbox has not been replaced; inspect the process before retrying.') from error
                process.communicate()
            raise
        if check and process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, stdout, stderr)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    return subprocess.run([str(x) for x in argv], check=check, text=True,
                          stdout=subprocess.PIPE if capture else None, **kwargs)


def directory(value):
    path = host_platform.resolve_path(value, strict=True)
    if not path.is_dir():
        raise ValueError(f'Not a directory: {path}')
    if any(c in str(path) for c in ':,\n\r'):
        raise ValueError('Mount paths must not contain colons, commas, or newlines')
    return path


def squid_config(rules, groups=None, *, guest_addresses=None, unrestricted=False, services=(), public_web=False):
    lines = [
        'http_port 127.0.0.1:3128',
        'visible_hostname pi-sandbox-factory-gateway',
        # The entrypoint supervises Squid directly. A persistent PID file can
        # mistake a reused container PID for the previous process after a crash.
        'pid_filename none',
        'cache_log /dev/stderr',
        'access_log stdio:/dev/stdout',
        'cache_store_log none',
        'cache deny all',
        'coredump_dir /tmp',
        'shutdown_lifetime 1 seconds',
        'forwarded_for delete',
        'via off',
        'acl sandbox_methods method GET HEAD POST PUT PATCH DELETE OPTIONS CONNECT',
        'http_access deny !sandbox_methods',
        # Reject unknown names before forwarding, so denied requests cause no DNS.
    ]
    # One Squid, one destination list. Only the host relay can reach the
    # guest port. Never trust a request header to identify a guest.
    guest = guest_addresses is not None
    if guest:
        lines += [
            f'http_port 127.0.0.1:{scratch.rules.WEB_PORT} name=scratch',
            'acl scratch myportname scratch',
            'acl scratch_connect method CONNECT', 'acl scratch_http port 80', 'acl scratch_tls port 443',
            'acl scratch_internal dstdomain -n .internal .local .localhost',
            'http_access deny scratch scratch_connect !scratch_tls',
            'http_access deny scratch !scratch_connect !scratch_http',
            'http_access deny scratch scratch_internal',
        ]
    category = network_groups.acl(groups or {}) if not public_web else []
    declarations = [line for line in category if line.startswith('acl ')]
    category_access = [line for line in category if not line.startswith('acl ')]
    lines += declarations
    # Match literal addresses without resolving a different hostname to the
    # same IP. Keep the hostname guard ahead of any DNS-based forwarding.
    names, allowed = [], []
    workspace_only = set(services).difference(rules)
    rules = rules + [pair for pair in dict.fromkeys(services) if pair in workspace_only]
    for i, (host, port) in enumerate(rules):
        address = literal_address(host)
        if address is None:
            names.append(host)
            allowed.append(i)
            continue
        private = (not address.is_global or address.is_multicast or
                   guest and str(address) in guest_addresses or (host, port) in workspace_only)
        scope = ' !scratch' if guest and private else ''
        lines += [f'acl ip_{i} dst -n {address}/{address.max_prefixlen}', f'acl port_{i} port {port}',
                  f'http_access allow ip_{i} port_{i}{scope}']
    if guest and (names or category or unrestricted or public_web):
        lines.append('acl scratch_local dst ' + ' '.join([network_groups.PRIVATE_RANGES, *guest_addresses]))
        if unrestricted:
            lines += ['http_access deny scratch scratch_local', 'http_access allow scratch']
    if names and not public_web:
        lines += ['acl sandbox_hosts dstdomain -n ' + ' '.join(sorted(set(names))),
                  'http_access deny !sandbox_hosts' + (' !category_hosts' if category else '')]
    elif category:
        lines += ['http_access deny !category_hosts']
    for i in allowed:
        host, port = rules[i]
        lines += [f'acl host_{i} dstdomain -n {host}', f'acl port_{i} port {port}']
    if guest and not unrestricted and (names or category or public_web):
        # Keep the no-DNS name check above the resolved-address check.
        lines.append('http_access deny scratch scratch_local')
    for i in allowed:
        scope = ' !scratch' if guest and rules[i] in workspace_only else ''
        lines.append(f'http_access allow host_{i} port_{i}{scope}')
    if public_web:
        # Exact grants above also cover approved private services and custom ports.
        # Require a resolved address. A DNS failure is never an implicit grant.
        lines += [
            'acl web_http port 80',
            'acl web_https port 443',
            # Squid normalizes mapped IPv4 addresses before testing its IPv4 ACLs.
            f'acl web_private dst {network_groups.PRIVATE_IPV4} {network_groups.PRIVATE_IPV6}',
            'acl web_resolved dst 0.0.0.0/1 128.0.0.0/2 192.0.0.0/3 2000::/3',
            'http_access deny !web_http !web_https',
            'http_access deny web_private',
            'http_access allow web_https CONNECT web_resolved',
            'http_access allow web_http !CONNECT web_resolved',
        ]
    return '\n'.join(lines + category_access + ['http_access deny all', ''])


def guest_gateway_access(config):
    return scratch.rules.enabled(config) and host_platform.scratch_supported()


def needs_gateway(config):
    return network_mode(config) != 'unrestricted' or bool(config.get('local_model_gateway')) or guest_gateway_access(config)


def local_gateway_rules(config):
    from . import voice_input
    ports = set(local_model_ports(config['local_model_ports'])) if config.get('local_model_ports') else set()
    ports.update(voice_input.ports(config))
    return [('local-model.internal', port) for port in sorted(ports)]


def network_policy(config, rules):
    addresses = None
    if guest_gateway_access(config):
        try:
            addresses = host_platform.scratch_driver().host_addresses()
        except (OSError, ValueError, subprocess.SubprocessError):
            # Leave the guest port closed if host addresses cannot be excluded.
            pass
    if network_mode(config) == 'unrestricted':
        return squid_config([], services=local_gateway_rules(config), guest_addresses=addresses, unrestricted=True)
    from . import hosted_models
    selected = options(config.get('options'))
    destinations = [('aws-access.internal', 19432)] if config.get('aws_access') else []
    if primary_workspace.uses_inference(primary_workspace.agent(config)):
        search = (web_access.opencode_search(selected['opencode_searxng_url'])
                  if primary_workspace.agent(config) == 'opencode' else selected['web_access'])
        destinations += (web_access.destinations(search)
                         + communications.destinations(selected['communications'])
                         + hosted_models.destinations(config.get('hosted_connections', {})))
    return squid_config(list(dict.fromkeys(rules)), config.get('website_groups', {}),
                        guest_addresses=addresses, services=destinations,
                        public_web=network_mode(config) == 'public-web')


def validate_models(config, rules, strict=True):
    models = config / 'models.json'
    if not models.is_file():
        raise ValueError(f'Missing {models}')
    providers = json.loads(models.read_text()).get('providers', {})
    allowed = set(rules)
    for name, provider in providers.items():
        if 'baseUrl' not in provider:
            continue
        url = urlsplit(provider['baseUrl'])
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
            raise ValueError(f'Provider {name}: baseUrl must be an HTTP(S) URL without credentials')
        target = (url.hostname, url.port or (443 if url.scheme == 'https' else 80))
        if target not in allowed:
            if strict:
                raise ValueError(f'Provider {name}: add {target[0]}:{target[1]} to the allowlist')
            print(f'Provider {name}: {target[0]}:{target[1]} remains blocked by the network policy.')


def validate_env(path, *, state_root=None, canonical=False):
    # Never source the file in a shell. Limit it to credentials and provider options.
    if not path:
        return
    selected = host_platform.resolve_path(path, strict=True)
    if not selected.is_file():
        raise ValueError(f'Environment file {str(path)!r} must be a regular readable file. Select a file, or clear the environment setting.')
    if state_root is not None:
        private = Path(state_root).resolve()
        if selected == private or private in selected.parents:
            raise ValueError(f'Environment file {str(path)!r} resolves into Factory private state. Select a file outside {str(private)!r}.')
    if canonical and selected != host_platform.local_path(path).absolute():
        raise ValueError(f'Environment file {str(path)!r} changed its target to {str(selected)!r}. Select the intended file again and review before applying.')
    for line in selected.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, _ = line.partition('=')
        if not sep or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
            raise ValueError('Env file must contain literal UPPERCASE_NAME=value entries')
        if key in {'SLACK_BOT_TOKEN', 'SLACK_USER_TOKEN', 'SLACK_CREDENTIALS_FILE'}:
            raise ValueError('Configure Slack tokens through Settings → Communications, not an environment file')
        if (key in {'HOME', 'PATH', 'ENV', 'BASH_ENV', 'LD_PRELOAD', 'LD_LIBRARY_PATH',
                    'NODE_OPTIONS', 'NODE_USE_ENV_PROXY', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
                    'SSH_AUTH_SOCK', 'PI_ADVISOR_SOCKET', 'SANDBOX_NETWORK_MODE', 'SANDBOX_SUBAGENTS', 'SANDBOX_APPROVAL_MODE', 'COMPACTION_RECALL_MODE', 'PI_SANDBOX_CONTAINER', 'PI_AUTO_REVIEW_ALLOW_UNTRUSTED_DEV'}
                or key.startswith('PI_KNOWLEDGE_') or key == 'SANDBOX_KNOWLEDGE_ROOTS'
                or any(x in key for x in ('PROXY', 'PI_CODING_AGENT_DIR'))):
            raise ValueError(f'{key} is controlled by the sandbox, not the credentials file')
    return str(selected)


def choose_engine(requested, quiet=False):
    engine = host_platform.find_engine(requested)
    if requested == 'docker' and 'podman' in run(['docker', '--version'], capture=True).stdout.lower():
        if not quiet:
            print('The docker command is a Podman wrapper; using rootless Podman mode.')
        return host_platform.find_engine('podman')
    return engine


def names(config):
    prefix = RESOURCE_PREFIX + config['name']
    return prefix, prefix + '-proxy', prefix + '-socket', prefix + '-home'


def stage_image(image, suffix=''):
    # Docker and Podman accept image tags with up to 128 characters.
    repository, tag = image.rsplit(':', 1)
    tag += suffix
    if len(tag) > 128:
        digest = hashlib.sha256(tag.encode()).hexdigest()[:16]
        tag = tag[:128 - len(digest) - 1] + '-' + digest
    return f'{repository}:{tag}'


def package_image_revision(package):
    # Imported snapshots are published under a content and permissions hash.
    if package.get('portable_files'):
        return Path(package['path']).name
    return package['digest']


def agent_layer_digest(agent):
    recipe = tree_digest(ROOT / 'containers' / agent)
    if agent == 'opencode':
        worker = (ROOT / 'containers/primary/worker-tools.mjs').read_bytes()
        return hashlib.sha256(recipe.encode() + worker).hexdigest()[:16]
    return recipe


def image_names(config):
    proxy = image_sources.reference(config, 'gateway', 'localhost/pi-sandbox-factory-proxy:1')
    if config.get('image_refs', {}).get('workspace'):
        return config['image_refs']['workspace'], proxy
    if not primary_workspace.uses_inference(primary_workspace.agent(config)):
        return primary_workspace.image(config), proxy
    profile = selected_profile(config)
    suffix = ('-' + hashlib.sha256(json.dumps([package_image_revision(s) for s in config['extra_skills']]).encode()).hexdigest()[:12]) if config.get('extra_skills') else ''
    agent = primary_workspace.agent(config)
    if agent in ('hermes', 'opencode'):
        suffix += f'-{agent}-' + agent_layer_digest(agent)
    if options(config.get('options'))['browser']:
        suffix += '-browser'
    if options(config.get('options'))['web_access']['enabled']:
        suffix += '-web'
    if options(config.get('options'))['communications']['slack']:
        suffix += '-slack'
    knowledge_mode = options(config.get('options'))['knowledge_embedding']
    if knowledge_mode != 'off':
        suffix += '-knowledge-endpoint' if knowledge_mode == 'endpoint' else '-knowledge'
    if config.get('aws_access'):
        suffix += '-aws-' + tree_digest(ROOT / 'containers/aws-access/client')
    if 'model_providers' in config:
        suffix += '-models-' + model_providers.digest(config)
    return (stage_image(f'localhost/pi-sandbox-factory-dev:{profile["name"]}-{base_tag(config)}-{package_image_revision(profile)}{suffix}'),
            proxy)


def network_mode(config):
    mode = config.get('network', 'allowlist')
    if mode not in settings_catalog.NETWORK_VALUES:
        raise ValueError(f'Invalid saved network mode: {mode}')
    return mode


def pendant_versions(config):
    """Read the runtime pins from a saved Pendant build, without asking the engine."""
    common = config.get('common')
    path = common.get('path') if isinstance(common, dict) else None
    if not isinstance(path, str) or not path:
        return None
    try:
        dockerfile = (Path(path) / 'Dockerfile').read_text()
    except (OSError, ValueError):
        return None
    if 'cdervis.vscode-pi-' not in dockerfile or '--from=frostpi' in dockerfile:
        return None
    pi = re.findall(r'^ARG PI_VERSION=([0-9]+\.[0-9]+\.[0-9]+)$', dockerfile, re.MULTILINE)
    pendant = re.findall(r'^ARG PENDANT_VERSION=([0-9]+\.[0-9]+\.[0-9]+)$', dockerfile, re.MULTILINE)
    if len(pi) == len(pendant) == 1:
        return pi[0], pendant[0]
    return None


def base_tag(config):
    digest = config.get('common', {}).get('digest') or tree_digest(ROOT / 'containers/dev')
    runtime = '-'.join(pendant_versions(config) or (PI_VERSION,))
    identity = f'{runtime}-{config["uid"]}-{config["gid"]}-' + digest
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


def image_graph(config):
    agent = primary_workspace.agent(config)
    # Pi profiles inherit a shared base. Native workspace variants share the
    # agent's credential image across otherwise distinct workspace tags.
    key = base_tag(config) if primary_workspace.uses_inference(agent) else f'{agent}:{config["uid"]}:{config["gid"]}'
    return operation_locks.image_graph(config['engine'], key)


def build(config, state=None, *, keep_roles=()):
    with image_graph(config):
        config['image_refs'] = {role: ref for role, ref in config.get('image_refs', {}).items()
                                if role in keep_roles}
        retained = [item for item in config.get('image_artifacts', []) if item['role'] in keep_roles]
        with image_sources.recording() as artifacts, profile_runtime.recording(config, state):
            dev = _build(config)
            agent = primary_workspace.agent(config)
            if agent in ('hermes', 'opencode'):
                target = stage_image(dev, '-' + agent)
                source = ROOT / 'containers' / agent
                if agent == 'opencode':
                    with sandbox_extensions.temporary_build_context('opencode-') as context:
                        shutil.copytree(source, context, dirs_exist_ok=True)
                        shutil.copy(source.parent / 'primary/worker-tools.mjs', context)
                        _build_workspace_layer(config['engine'], target, dev, context, factory_owned=True)
                else:
                    _build_workspace_layer(config['engine'], target, dev, source, factory_owned=True)
                dev = target
            if not isinstance(dev, str) or not dev:
                raise ValueError('Image preparation returned no main agent image. Retry the build with the current Factory version.')
            info = image_sources._inspect(config, dev)
            if not info or not info.get('Id'):
                raise ValueError(f'Cannot record the prepared main agent image {dev}: the engine returned no image ID. Retry the build.')
            config['image_refs']['workspace'] = info['Id']
            config['image_artifacts'] = [item for item in retained if item['role'] not in artifacts] + list(artifacts.values())


def _build_workspace_layer(engine, target, base, source, *, factory_owned, dockerfile=None):
    """Keep private installation modes out of root-owned COPY layers."""
    def build_from(context):
        flags = ['-f', Path(context) / dockerfile] if dockerfile else []
        run([engine, 'build', '-t', target, '--build-arg', f'BASE_IMAGE={base}', *flags, context])

    # Custom profiles own their permissions. Never chmod a saved snapshot.
    if not factory_owned:
        build_from(source)
        return
    with sandbox_extensions.readable_context(source) as context:
        build_from(context)


def _build(config):
    host_platform.check_engine(config['engine'], config.get('podman_connection'))
    for part in ('profile', 'common'):
        if part in config and tree_digest(Path(config[part]['path'])) != config[part]['digest']:
            raise ValueError(f'The saved {part} sources were modified. Select the profile again before building.')
    profile_services.build(config)
    if connectors.enabled(config):
        connectors.build(config)
    dev, proxy = image_names(config)
    native = not primary_workspace.uses_inference(primary_workspace.agent(config))
    knowledge_mode = options(config.get('options'))['knowledge_embedding']
    # The old bundled embedding model can only be reused under its original image tag.
    if image_sources.mode(config) == 'prebuilt' and (native or knowledge_mode != 'local'):
        dev = stage_image(dev, '-prepared')
    if native:
        if config.get('aws_access'):
            aws_access.build(config)
        with operation_locks.proxy_image(config['engine']):
            image_builds.gateway(config)
        primary_workspace.build(config, dev)
        return dev
    profile = selected_profile(config)
    if tree_digest(Path(profile['path'])) != profile['digest']:
        raise ValueError('Saved profile was modified; select its source again with recreate --profile')
    common = config['common']
    if config.get('aws_access'):
        entrypoint = Path(common['path']) / 'entrypoint.sh'
        if not entrypoint.is_file() or '/run/aws-access/request.sock' not in entrypoint.read_text():
            raise ValueError('Choose Actions → Update sources and recreate… before connecting AWS. '
                             'The saved sandbox runtime lacks the AWS CLI connection.')
        aws_access.build(config)
    if tree_digest(Path(common['path'])) != common['digest']:
        raise ValueError('Saved common image inputs were modified; use recreate --profile to refresh them')
    knowledge = knowledge_mode != 'off'
    knowledge_dir = Path(common['path']) / 'local-knowledge'
    if knowledge_mode == 'endpoint' and not (knowledge_dir / 'Dockerfile.endpoint').is_file():
        raise ValueError('Choose Actions → Update sources and recreate… before enabling an embedding server.')
    if knowledge_mode == 'local' and not (knowledge_dir / 'Dockerfile').is_file():
        raise ValueError('This version uses an embedding server for semantic search. Select keyword search '
                         'in Settings → Document search before updating sources, then configure your server.')
    engine = config['engine']
    with operation_locks.proxy_image(engine):
        image_builds.gateway(config)
    stock = None
    if knowledge_mode != 'local' and image_builds.stock_eligible(config):
        stock = image_sources.ensure(config, 'pi-stock', None)
    base = stock or image_builds.common(config)
    if config.get('aws_access') and not stock:
        cli_base = stage_image(dev, '-aws-cli-base')
        run([engine, 'build', '-t', cli_base, '--build-arg', f'BASE_IMAGE={base}',
             ROOT / 'containers/aws-access/client'])
        base = cli_base
    browser = options(config.get('options'))['browser']
    has_providers = 'model_providers' in config
    web = options(config.get('options'))['web_access']['enabled']
    channels = options(config.get('options'))['communications']['slack']
    tools = stage_image(dev, '-tools') if config.get('extra_skills') or browser or web or channels or knowledge or has_providers else dev
    if stock:
        tools = stock
    else:
        # The original bundled base predates COPY --chmod. Identify its exact
        # contents rather than trusting a custom profile named "base".
        _build_workspace_layer(engine, tools, base, profile['path'],
                               factory_owned=profile['digest'] == '24504c9d952d28bf')
    if browser and not stock:
        target = stage_image(dev, '-browser') if config.get('extra_skills') or web or channels or knowledge or has_providers else dev
        _build_workspace_layer(engine, target, tools, Path(common['path']) / 'browser', factory_owned=True)
        tools = target
    if web and not stock:
        target = stage_image(dev, '-web') if config.get('extra_skills') or channels or knowledge or has_providers else dev
        _build_workspace_layer(engine, target, tools, Path(common['path']) / 'web-access', factory_owned=True)
        tools = target
    if channels and not stock:
        target = stage_image(dev, '-communications') if config.get('extra_skills') or knowledge or has_providers else dev
        _build_workspace_layer(engine, target, tools, Path(common['path']) / 'communications', factory_owned=True)
        tools = target
    if knowledge and not stock:
        target = stage_image(dev, '-local-knowledge') if config.get('extra_skills') or has_providers else dev
        if knowledge_mode == 'endpoint':
            _build_workspace_layer(engine, target, tools, knowledge_dir, factory_owned=True,
                                   dockerfile='Dockerfile.endpoint')
        elif run([engine, 'image', 'inspect', target], capture=True, check=False,
                 stderr=subprocess.DEVNULL).returncode:
            raise ValueError('The previously bundled embedding model is missing. Choose keyword search '
                             'in Settings → Document search, then update sources to configure an embedding server.')
        tools = target
    if has_providers and (not stock or model_providers.selections(config)):
        target = stage_image(dev, '-models') if config.get('extra_skills') else dev
        model_providers.build(config, tools, target)
        tools = target
    if stock and not config.get('extra_skills') and tools != dev:
        run([engine, 'tag', tools, dev])
    sandbox_ssh.build(config)
    inference.build(config)
    sandbox_advisors.build(config)
    sandbox_skills.build(config, dev, SimpleNamespace(run=run, tree_digest=tree_digest), base_image=tools)
    return dev


def inspect(config, name):
    host_platform.check_engine(config['engine'], config.get('podman_connection'), full=False)
    result = run([config['engine'], 'container', 'inspect', name], capture=True,
                 check=False, stderr=subprocess.DEVNULL)
    if result.returncode:
        return None
    data = json.loads(result.stdout)[0]
    if data['Config'].get('Labels', {}).get(LABEL) != config['name']:
        raise ValueError(f'Refusing to manage an unrelated container named {name}')
    return data


def describe_containers(config, states, state=None):
    dev, gateway, *_ = names(config)
    advisor, advisor_gateway, *_ = sandbox_advisors.names(config)
    roles = {
        dev: (MAIN_AGENT_SANDBOX, 'Runs shell commands, the editor backend and development tools. Your project files are available here.'),
        gateway: ('Network gateway', 'Lets the main agent sandbox reach only allowed destinations.'),
        inference.names(config)[0]: ('Model connections', 'Connects to model providers and keeps their API keys separate.'),
        aws_access.worker_name(config): ('AWS access', 'Sends requests using the AWS permissions granted to this sandbox.'),
        sandbox_ssh.names(config)[0]: ('SSH access', 'Authenticates to configured SSH hosts and keeps private keys separate.'),
        advisor: ('Advisors', 'Runs advisor tools and keeps their sign-ins separate from the main agent sandbox.'),
        advisor_gateway: ('Advisor network gateway', 'Lets the advisor container reach only allowed destinations.'),
    }
    if config.get('repositories'):
        roles[repository_access.names(config)[0]] = ('Git repositories', 'Authenticates Git and repository API requests without exposing tokens to the workspace.')
    for identifier in config.get('connector_ids', []):
        title = identifier
        if state:
            try:
                plugin, = connectors.saved({'connector_ids': [identifier]}, state)
                title = plugin.title
            except ValueError:
                pass  # A damaged manifest must not hide an existing container.
        roles[connectors.worker_name(config, identifier)] = ('Connector · ' + title,
            'Sends requests for the operations granted to this sandbox.')
    for name, spec in profile_services.selected(config).items():
        roles[profile_services.container(config, name)] = ('Profile · ' + name, spec['description'])
    if profile_services.selected(config):
        roles[profile_services.prefix(config) + '-gateway'] = ('Profile network gateway', 'Applies allowed external destinations for profile applications.')
        roles[profile_services.prefix(config) + '-proxy'] = ('Profile proxy', 'Connects profile applications to their external gateway.')
    selected = primary_workspace.agent(config)
    if not primary_workspace.uses_inference(selected):
        from . import primary_agents
        roles.update(primary_agents.describe(config))
    ordered = [name for name in roles if name in states]
    ordered.extend(sorted(states.keys() - roles.keys()))
    result = []
    for name in ordered:
        role, purpose = roles.get(name, ('Additional container', 'No description is available for this container.'))
        result.append(dict(name=name, status=states[name], role=role, purpose=purpose))
    return result


def list_sandboxes(state_root, structured=False, updates=False):
    from . import creation
    reservations = {path.parent.name: ('running' if operation_locks.in_use(path.parent.name) else 'interrupted')
                    for path in state_root.glob('*/' + creation.MARKER)
                    if SANDBOX_NAME.fullmatch(path.parent.name) and creation.saved_reservation(path.parent)}
    configs = []
    for path in sorted(state_root.glob('*/config.json')):
        try:
            config = primary_workspace.normalize(json.loads(path.read_text()))
            profile = config.get('profile') or {'name': 'base'}
            if (config.get('name') != path.parent.name
                    or not SANDBOX_NAME.fullmatch(config['name'])
                    or config.get('engine') not in ('podman', 'docker')
                    or not isinstance(config.get('workspace'), str)
                    or not isinstance(profile.get('name'), str)):
                raise ValueError('Invalid saved configuration')
            selected = primary_workspace.agent(config)
            configs.append((config, profile['name'] if primary_workspace.uses_inference(selected) else primary_workspace.AGENTS[selected]))
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            print(f'Warning: cannot read sandbox configuration for {path.parent.name}', file=sys.stderr)
            configs.append(({'name': path.parent.name}, '-'))
    configured = {config['name'] for config, _ in configs}
    configs.extend(({'name': name}, '-') for name in sorted(reservations.keys() - configured))
    if not configs:
        print('[]' if structured else f'No saved sandboxes in {state_root}')
        return

    # Query each saved engine once. Missing containers and an unavailable engine
    # are different states; listing must remain useful when the engine is offline.
    statuses = {}
    owned = {}
    inspection_errors = {}
    for engine in sorted({c['engine'] for c, _ in configs if 'engine' in c}):
        try:
            result = run([engine, 'ps', '--all', '--format',
                          '{{.Names}}\t{{.State}}\t{{.Label "' + LABEL + '"}}'],
                         capture=True, check=False, stderr=subprocess.PIPE)
            if result.returncode:
                raise ValueError(f'{engine} ps exited with status {result.returncode}: '
                                 + model_providers.diagnostic(result.stderr or result.stdout or 'No diagnostic output'))
            containers = {}
            owners = {}
            for line in result.stdout.splitlines():
                name, status, owner = line.split('\t')
                containers[name] = (status, owner)
                if structured and owner:
                    owners.setdefault(owner, {})[name] = status
            statuses[engine] = containers
            owned[engine] = owners
        except (OSError, ValueError) as error:
            statuses[engine] = None
            inspection_errors[engine] = str(error)
            print(f'Warning: cannot query {engine}; container status is unknown', file=sys.stderr)

    from . import container_updates
    inspected = {}
    if structured or updates:
        for engine, containers in statuses.items():
            wanted = sorted(name for name, (_, owner) in (containers or {}).items() if owner in configured)
            inspected[engine] = {}
            if not wanted:
                continue
            try:
                result = run([engine, 'container', 'inspect', *wanted], capture=True, check=False,
                             stderr=subprocess.PIPE)
                if result.returncode:
                    raise ValueError(result.stderr or 'Container inspection returned no diagnostic output')
                inspected[engine] = {item['Name'].lstrip('/'): item for item in json.loads(result.stdout)}
            except (OSError, ValueError, KeyError, TypeError) as error:
                # Keep inventory usable; the assessment reports missing evidence.
                inspection_errors[engine] = model_providers.diagnostic(str(error))
    update_cache = {}
    inventory = []
    rows = [('NAME', 'PROFILE', 'ENGINE', 'DEV', 'PROXY', 'WORKSPACE') + (('UPDATES',) if updates else ())]
    for config, profile in configs:
        engine = config.get('engine')
        states = []
        for name in names(config)[:2]:
            if engine is None:
                status = 'invalid config'
            elif statuses[engine] is None:
                status = 'unknown'
            elif name not in statuses[engine]:
                status = 'missing'
            else:
                status, owner = statuses[engine][name]
                if owner != config['name']:
                    status = 'unrelated'
            states.append(status)
        if not needs_gateway(config) and states[1] == 'missing':
            states[1] = 'not used'
        sandbox_name = config['name']
        reservation = reservations.get(sandbox_name)
        if reservation:
            states[0] = 'creating' if reservation == 'running' else 'creation interrupted'
        entry = dict(name=sandbox_name, profile=profile, engine=engine, dev=states[0],
                     proxy=states[1], workspace=config.get('workspace'), config=config,
                     activity=activity.load(state_root / sandbox_name),
                     primary_agent=config.get('primary_agent', 'pi'))
        if (structured or updates) and engine:
            entry['updates'] = container_updates.plan(config, state_root / sandbox_name,
                                                       current=inspected.get(engine, {}), cache=update_cache)
            entry['factory_updates'] = (entry['updates'] if entry['updates'].get('scope') == 'factory'
                                        else container_updates.plan(config, state_root / sandbox_name, scope='factory',
                                                                    current=inspected.get(engine, {}), cache=update_cache))
            if entry['updates']['status'] == 'unknown' and engine in inspection_errors:
                entry['updates']['reason'] = (f'Cannot inspect {engine} containers for {sandbox_name}: '
                                             f'{inspection_errors[engine]}. Check the engine and refresh.')
            if engine in inspection_errors:
                entry['factory_updates'] = dict(status='unknown', reason=str(inspection_errors[engine]))
        if structured:
            if reservation:
                entry['creation'] = reservation
            entry['containers'] = (describe_containers(config, owned[engine].get(sandbox_name, {}), state_root / sandbox_name)
                                   if engine in owned else None)
            if states[0] == 'running' and isinstance(config.get('ssh'), dict) and sandbox_ssh.enabled(config):
                worker = sandbox_ssh.names(config)[0]
                entry['ssh_key_state'] = sandbox_ssh.key_state(
                    config, companion_running=statuses[engine].get(worker) == ('running', sandbox_name))
            if pendant_versions(config):
                entry['chat_editor'] = 'pendant'
        inventory.append(entry)
        rows.append((config['name'], profile, engine or '-', *states, config.get('workspace', '-'))
                    + ((container_updates.STATUS[entry.get('updates', {}).get('status', 'unknown')],) if updates else ()))
    if structured:
        groups = {}
        for entry in inventory:
            editable = entry['config'].get(profile_edit.EDIT)
            folder = editable.get('path') if isinstance(editable, dict) else None
            if isinstance(folder, str) and folder:
                try:
                    key = str(host_platform.comparison_path(folder))
                except (OSError, ValueError, RuntimeError):
                    continue
                groups.setdefault(key, []).append(entry)
        for entries in groups.values():
            for entry in entries:
                entry['shared_profiles'] = sorted(other['name'] for other in entries if other is not entry)
        print(json.dumps(inventory))
        return
    # Keep paths and other saved values from introducing terminal control codes.
    rows = [tuple(''.join(c if c.isprintable() else '?' for c in cell) for cell in row) for row in rows]
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
    for row in rows:
        print('  '.join(cell.ljust(widths[i]) if i < len(widths) else cell for i, cell in enumerate(row)))


def restart_existing(config, name):
    # Podman can return an error from stop after successfully clearing stale
    # conmon state. Verify the resulting state before deciding whether to start.
    if not inspect(config, name):
        raise ValueError(f'Container disappeared during recovery: {name}')
    run([config['engine'], 'stop', '--time', '10', name], capture=True, check=False,
        stderr=subprocess.PIPE)
    current = inspect(config, name)
    if not current or current['State']['Running']:
        raise ValueError(f'Could not stop {name} safely; inspect with {config["engine"]} logs {name}')
    run([config['engine'], 'start', name], capture=True, stderr=subprocess.PIPE)


def resume_existing(config, name, current):
    if current['State']['Running']:
        # Metadata can survive a crash even though the OCI runtime is stopped.
        result = run([config['engine'], 'exec', name, 'true'], capture=True,
                     check=False, stderr=subprocess.PIPE)
        if result.returncode == 0:
            return False
        if 'not running' not in (result.stderr or '').lower():
            raise ValueError(f'Cannot execute in {name}; inspect with {config["engine"]} logs {name}. '
                             'The container was not restarted.')
        print(f'Recovering stale running state: {name}')
        restart_existing(config, name)
    else:
        run([config['engine'], 'start', name], capture=True)
    return True


def ensure_gateway(config):
    try:
        wait_gateway(config)
    except ValueError:
        _, proxy, _, _ = names(config)
        print(f'Recovering unresponsive gateway: {proxy}; network requests may be interrupted')
        restart_existing(config, proxy)
        try:
            wait_gateway(config)
        except ValueError as exc:
            raise ValueError(f'{exc}. Automatic gateway recovery was attempted once; '
                             'workspace and home volumes were preserved.') from exc


def local_policy_update(config, state):
    # Older launchers wrote the website policy even on unrestricted networks.
    # The bridge for a local model or speech server has a separate, finite scope.
    restricted = network_mode(config) != 'unrestricted'
    if not guest_gateway_access(config) and (restricted or not config.get('local_model_gateway')):
        return None
    rules = parse_rules((state / 'allowlist.txt').read_text()) if restricted else []
    expected = network_policy(config, rules)
    path = state / 'squid.conf'
    if path.is_symlink():
        raise ValueError('Refusing to change a linked gateway configuration.')
    if not path.exists() or path.read_text() != expected:
        return expected
    return None


def restore_local_policy(config, state, current):
    policy = local_policy_update(config, state)
    if policy is None:
        return False
    path = state / 'squid.conf'
    previous = path.read_bytes() if path.exists() else None
    running = current and current['State']['Running']
    try:
        # This is a single-file bind mount. Preserve the inode and SELinux label.
        path.write_text(policy)
        if running:
            restart_existing(config, names(config)[1])
            wait_gateway(config)
    except Exception:
        if previous is not None:
            path.write_bytes(previous)
            if running:
                restart_existing(config, names(config)[1])
        raise
    return True


def upgrade_gateway_config(state):
    """Make saved launcher configurations safe to resume after an abrupt stop."""
    path = state / 'squid.conf'
    if not path.is_file():
        return
    original = path.read_text()
    updated = re.sub(r'(?m)^pid_filename /tmp/squid\.pid$', 'pid_filename none', original)
    if updated != original:
        # Keep the inode and SELinux label: an existing container bind-mounts
        # this file, so atomic replacement would leave it seeing the old copy.
        path.write_text(updated)
        print('Updated gateway configuration for restart-safe startup.')


@contextmanager
def native_chat_lock(state):
    fd = os.open(state / 'native-chat.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@runtime_context.publish_after
def up(config, state, *, prepare_sign_in=True, workspace_only=False, maintenance=False):
    with native_chat_lock(state):
        started = _up(config, state, prepare_sign_in=prepare_sign_in, workspace_only=workspace_only)
        if config.get('imported_website_groups_pending') and not workspace_only:
            updated = dict(config)
            del updated['imported_website_groups_pending']
            activity.save_config(state, updated)
            del config['imported_website_groups_pending']
        if started and not maintenance and not workspace_only:
            activity.record(state, 'started')


def gateway_activity_mount(config, state, image):
    """Use only the main gateway's own private directory and a compatible image."""
    inspected = run([config['engine'], 'image', 'inspect', '--format',
                     '{{index .Config.Labels "io.ai-sandbox-factory.network-activity"}}', image],
                    check=False, capture=True, stderr=subprocess.PIPE)
    if inspected.returncode or (inspected.stdout or '').strip() != '1':
        return []
    parent = state / 'activity'
    target = parent / 'network'
    try:
        for path in (parent, target):
            path.mkdir(mode=0o700, exist_ok=True)
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError('Invalid activity directory')
        if info.st_mode & 0o077:
            raise ValueError('Network activity storage must be private')
    except (OSError, ValueError) as error:
        print(f'Network activity is unavailable: {error}', file=sys.stderr)
        return []
    return ['-v', f'{target}:/run/factory-activity:{host_platform.bind_mode("rw")}']


def create_gateway(config, state, rules):
    _, name, socket_volume, _ = names(config)
    restore_local_policy(config, state, None)
    base = [config['engine'], 'run', '-d', '--name', name, '--label', f'{LABEL}={config["name"]}',
            '--security-opt=no-new-privileges', '--pids-limit=-1']
    args = [
        '--cap-drop=ALL', '--cap-add=CHOWN', '--cap-add=SETUID', '--cap-add=SETGID',
        '--cap-add=DAC_OVERRIDE',
        '-v', f'{state / "squid.conf"}:/etc/squid/sandbox.conf:{host_platform.bind_mode()}',
        '-v', f'{socket_volume}:/run/egress:z',
    ]
    args += host_platform.gateway_labels()
    if config.get('local_model_gateway'):
        args += host_platform.model_gateway_args()
    if any(host == 'host.docker.internal' for host, _ in rules):
        args += ['--add-host=host.docker.internal:host-gateway']
    if network_mode(config) != 'unrestricted' and config.get('aws_access'):
        args += aws_access.client_mount(state)
    image = image_names(config)[1]
    args += gateway_activity_mount(config, state, image)
    run(base + image_sources.container_labels(config, 'gateway') + args + [image], capture=True)
    ensure_gateway(config)


def _up(config, state, *, prepare_sign_in=True, workspace_only=False):
    from . import primary_agents, request_access

    folders.validate_config(config, state.parent, saved=True)
    from . import gpu_access
    if config.get(profile_edit.EDIT):
        profile_edit._folder(config[profile_edit.EDIT]['path'], config, state)
    engine = config['engine']
    dev, proxy, socket_volume, home_volume = names(config)
    restricted = network_mode(config) != 'unrestricted'
    native = not primary_workspace.uses_inference(primary_workspace.agent(config))
    if native:
        primary_workspace.validate_mounts(config, state.parent)
        primary_agents.check_ownership(config)
    sandbox_advisors.check_ownership(config)
    sandbox_ssh.check_ownership(config)
    inference.check_ownership(config)
    if config.get('repositories'):
        repository_access.check_ownership(config)
    # Verify both ownership labels before starting or recovering either one.
    current = {name: inspect(config, name) for name in (proxy, dev)}
    gpu_args, gpu_binding = ([], None) if current[dev] and current[dev]['State']['Running'] else gpu_access.launch_plan(config)
    if current[dev]:
        gpu_access.check_existing(current[dev], gpu_binding)
    profile_runtime.select(config, state, current[dev])
    if needs_gateway(config):
        host_platform.check_model_gateway(config)
        upgrade_gateway_config(state)
    if network_mode(config) == 'allowlist':
        groups = (config['website_groups'] if config.get('imported_website_groups_pending') else
                  network_groups.snapshots(options(config.get('options'))['website_groups'],
                                           config.get('website_groups'), download_curlie=False))
        if groups != config.get('website_groups', {}):
            config.update(update_network(config, state, (state / 'allowlist.txt').read_text(), download_curlie=False))
    active = (proxy, dev) if needs_gateway(config) else (dev,)
    if any(current[name] is None for name in active):
        dev_image, proxy_image = image_names(config)
        for name, tag in ((proxy, proxy_image), (dev, dev_image)):
            if name not in active:
                continue
            if current[name] is None and run([engine, 'image', 'inspect', tag], capture=True,
                                            check=False, stderr=subprocess.DEVNULL).returncode:
                raise ValueError('Images are missing; run the build command first')
    if current[dev] is None:
        profile_runtime.ensure_cached(config, state)
    # Report blocked endpoints in an optional host seed; private models remain
    # writable inside the sandbox, and the proxy enforces their runtime policy.
    rules = parse_rules((state / 'allowlist.txt').read_text())
    if network_mode(config) == 'allowlist' and config.get('pi_config'):
        validate_models(Path(config['pi_config']), rules, strict=False)
    if host_platform.needs_mount_check(config):
        if native:
            (state / 'runtime-config').mkdir(exist_ok=True, mode=0o700)
        else:
            prepare_options(config, state)
        host_platform.check_mounts(config, state, image_names(config)[0])
    prepared_connectors = {}
    if connectors.enabled(config) and not workspace_only:
        connector_settings.check_mount(config, state, current[dev])
        prepared_connectors = connectors.prepare(config, state)
        prior_connector_start = {**connector_settings.helper_states(config), **{name: current[name] for name in active}}
    connector_settings.refresh_agent_context(config, state)
    request_mounts = request_access.prepare(config, state, current[dev], image_names(config)[0] if current[dev] is None else None)
    if not workspace_only:
        profile_services.up(config, state)
        sandbox_advisors.up(config, state)
        sandbox_ssh.up(config, state)
        inference.up(config, state)
        if config.get('aws_access'):
            aws_access.up(config, state)
    if native:
        primary_agents.up(config, state)
    started_dev = current[dev] is None
    for name in active:
        if current[name]:
            if name == proxy:
                restore_local_policy(config, state, current[name])
            restarted = resume_existing(config, name, current[name])
            if name == dev:
                started_dev = bool(restarted)
            if name == proxy:
                ensure_gateway(config)
            continue
        base = [engine, 'run', '-d', '--name', name, '--label', f'{LABEL}={config["name"]}',
                '--security-opt=no-new-privileges', '--pids-limit=-1']
        if name == proxy:
            create_gateway(config, state, rules)
        else:
            # Files moved into a running workspace retain their host SELinux
            # labels. Mount-time :z relabeling cannot make later imports usable.
            # Disable label separation only for the development container;
            # the gateway keeps its SELinux confinement and labeled volumes.
            args = (profile_services.network_args(config) or ['--network=' + ('none' if restricted else 'bridge')]) + ['--cap-drop=ALL',
                    # Allow ordinary echo requests without granting raw sockets.
                    '--sysctl', f'net.ipv4.ping_group_range={config["gid"]} {config["gid"]}',
                    '--security-opt=label=disable',
                    '--user', f'{config["uid"]}:{config["gid"]}',
                    '-v', f'{config["workspace"]}:/workspace:rw',
                    '-v', f'{home_volume}:/home/node']
            args += gpu_args
            if gpu_binding:
                args += ['--label', gpu_access.BINDING_LABEL + '=' + gpu_binding]
            args += folders.mounts(config)
            args += request_mounts
            args += scratch.mounts(config, state)
            args += profile_runtime.mounts(state)
            args += profile_edit.mounts(config)
            args += profile_services.mounts(config, state)
            args += sandbox_ssh.mounts(config, state)
            if native:
                args += primary_agents.mounts(config, state)
                primary_workspace.prepare_git(config, state)
                args += ['-v', f'{state / "git-identity.gitconfig"}:/opt/sandbox/git-identity.gitconfig:{host_platform.bind_mode()}']
            else:
                args += sandbox_advisors.mounts(config) + inference.mounts(config)
            if config.get('aws_access'):
                args += aws_access.client_mount(state)
                for key, value in aws_access.CLIENT_ENV.items():
                    args += ['--env', f'{key}={value}']
            if config.get('memory'):
                args += ['--memory=' + memory_limit(config['memory'])]
            if not native and 'options' in config:
                prepare_options(config, state)
                # The connector socket directories are also mounted in their credential containers.
                mode = 'ro,z' if connectors.enabled(config) and not host_platform.is_mac() else host_platform.bind_mode()
                args += ['-v', f'{state / "runtime-config"}:/opt/pi-security/config:{mode}',
                         '-v', f'{state / "options.json"}:/opt/sandbox/options.json:{host_platform.bind_mode()}',
                         '-v', f'{state / "git-identity.gitconfig"}:/opt/sandbox/git-identity.gitconfig:{host_platform.bind_mode()}']
            if restricted:
                args += ['-v', f'{socket_volume}:/run/egress:ro']
            if config.get('pi_config'):
                args += ['-v', f'{config["pi_config"]}:/pi-config:ro']
            if engine == 'podman':
                # Podman otherwise imports the workstation's proxy variables into the workspace.
                args += ['--http-proxy=false', '--userns=keep-id:uid=1000,gid=1000']
            if config.get('env_file'):
                validate_env(config['env_file'], state_root=Path(state).parent)
                args += ['--env-file', config['env_file']]
            runtime_env = RUNTIME_ENV if restricted else {**LOOPBACK_ENV, 'NODE_USE_ENV_PROXY': '1'}
            if config.get('local_model_ports'):
                args += ['--env', 'LOCAL_MODEL_PORTS=' + config['local_model_ports']]
            args += ['--env', 'SANDBOX_NETWORK_MODE=' + settings_catalog.network_transport(network_mode(config))]
            selected = options(config.get('options'))
            if native:
                args += ['--env', 'SANDBOX_PROFILE=' + config['profile']['name'], '--env', 'PI_SANDBOX_CONTAINER=1']
            else:
                args += ['--env', 'SANDBOX_SUBAGENTS=' + ('1' if config.get('subagents', False) else '0')]
                args += ['--env', 'SANDBOX_APPROVAL_MODE=' + selected['approval']]
                args += ['--env', 'COMPACTION_RECALL_MODE=' + ('full' if selected['compaction_recall'] == 'full' else 'lite')]
            if not native and selected['knowledge_embedding'] != 'off':
                args += ['--env', 'SANDBOX_KNOWLEDGE_ROOTS=' + json.dumps([path for path, _ in folders.roots(config)])]
            if not native and selected['knowledge_embedding'] == 'endpoint':
                args += ['--env', 'PI_KNOWLEDGE_EMBEDDING=openai:' + selected['knowledge_embedding_model'],
                         '--env', 'PI_KNOWLEDGE_EMBEDDING_BASE_URL=' + inference.embedding_client_url(config),
                         '--env', 'PI_KNOWLEDGE_EMBEDDING_API_KEY=not-needed']
                batch_size = inference.embedding_batch_size(config)
                if batch_size is not None:
                    args += ['--env', f'PI_KNOWLEDGE_EMBEDDING_BATCH_SIZE={batch_size}']
            if profile_services.selected(config):
                runtime_env = {**runtime_env, 'NO_PROXY': profile_services.no_proxy(config), 'no_proxy': profile_services.no_proxy(config)}
            for key, value in runtime_env.items():
                args += ['--env', f'{key}={value}']
            run(base + args + [dev_image])
    # Readiness also catches bootstrap failures (permissions, malformed settings).
    if native:
        ready = 'test -f /tmp/factory-workspace-ready'
    else:
        entrypoint = Path(config.get('common', {}).get('path', '/nonexistent')) / 'entrypoint.sh'
        marker = '/var/tmp/pi/pi-sandbox-factory-ready'
        if not entrypoint.is_file() or marker not in entrypoint.read_text():
            # Older Pi images signaled readiness by writing the editor settings.
            marker = '/home/node/.vscode-server/data/Machine/settings.json'
        ready = 'test -f ' + marker
    if restricted:
        ready += ' && test -S /run/egress/proxy.sock && echo >/dev/tcp/127.0.0.1/3128'
    for _ in range(40):
        result = run([engine, 'exec', dev, 'bash', '-c', ready], capture=True, check=False,
                     stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            if native:
                primary_agents.worker_start(config, dev, settings_requests=(state / 'primary-runtime/settings-request.json').is_file())
            if options(config.get('options'))['browser']:
                browser_viewer.ensure_viewer(engine, inspect(config, dev)['Id'])
            if native and prepare_sign_in:
                primary_workspace.initial_sign_in(config, state)
            if workspace_only and connectors.enabled(config):
                workspace = inspect(config, dev)
                connector_settings.check_mount(config, state, workspace)
                live_ids = [identifier for identifier in config.get('connector_ids', [])
                            if (inspect(config, connectors.worker_name(config, identifier)) or {}).get('State', {}).get('Running')]
                repository_running = bool(config.get('repositories') and
                    (inspect(config, repository_access.names(config)[0]) or {}).get('State', {}).get('Running'))
                if live_ids or repository_running:
                    connector_settings.check_sockets(config, workspace['Id'], live_ids, repositories=repository_running)
            elif connectors.enabled(config):
                connector_workers = []
                try:
                    workspace = inspect(config, dev)
                    connector_settings.check_mount(config, state, workspace)
                    connector_workers = connectors.up(config, state, prepared=prepared_connectors)
                    connector_settings.check_sockets(config, workspace['Id'], config.get('connector_ids', []))
                except (OSError, ValueError, subprocess.SubprocessError):
                    connector_settings.restore_start(config, prior_connector_start, connector_workers)
                    raise
            if workspace_only:
                # An existing service can be stopped independently of the workspace.
                for service in profile_services.selected(config):
                    peer = inspect(config, profile_services.container(config, service))
                    if peer and peer['State']['Running']:
                        profile_services.ready(config, state, service=service)
            else:
                profile_services.ready(config, state)
            from . import container_updates
            container_updates.record_applied(config, state)
            scratch.started(config, state)
            print(f'Ready: {dev}; workspace /workspace; engine {engine}; network {network_mode(config)}')
            return started_dev
        time.sleep(0.25)
    raise ValueError(f'Sandbox did not become ready; inspect with {engine} logs {dev}')


GATEWAY_PROBE = 'test -S /run/egress/proxy.sock && echo >/dev/tcp/127.0.0.1/3128'


def wait_gateway(config, proxy=None):
    proxy = proxy or names(config)[1]
    for _ in range(40):
        result = run([config['engine'], 'exec', proxy, 'bash', '-c',
                      GATEWAY_PROBE],
                     capture=True, check=False, stderr=subprocess.DEVNULL)
        if result.returncode == 0:
            if config.get('local_model_gateway') and run(
                    [config['engine'], 'exec', proxy, 'bash', '-c', host_platform.model_gateway_probe()],
                    capture=True, check=False).returncode:
                raise ValueError(f'Gateway {proxy} cannot resolve local-model.internal to the host. '
                                 'Check host-loopback support and recreate the gateway.')
            return
        time.sleep(0.25)
    raise ValueError(f'Gateway did not become ready; inspect with {config["engine"]} logs {proxy}')


def down(config, remove=False):
    for name in names(config)[:2]:
        inspect(config, name)
    profile_services.check_ownership(config)
    sandbox_advisors.check_ownership(config)
    sandbox_ssh.check_ownership(config)
    inference.check_ownership(config)
    if not primary_workspace.uses_inference(primary_workspace.agent(config)):
        from . import primary_agents
        primary_agents.check_ownership(config)
        primary_agents.down(config, remove=remove)
    repository_access.down(config)
    if config.get('connector_ids'):
        connectors.down(config, include_repositories=False)
    if config.get('aws_access'):
        aws_access.down(config)
    sandbox_advisors.down(config, remove=remove)
    sandbox_ssh.down(config, remove=remove)
    inference.down(config, remove=remove)
    stopped = False
    for name in names(config)[:2]:
        current = inspect(config, name)
        if current:
            if name == names(config)[0] and not remove:
                stopped = current['State']['Running']
            run([config['engine'], 'rm', '-f', name] if remove
                else [config['engine'], 'stop', name])
    profile_services.down(config, remove=remove)
    # Named volumes are deliberately kept, including sessions and editor state.
    return stopped


def delete(config, state, *, preserve_activity=False):
    with native_chat_lock(state):
        return _delete(config, state, preserve_activity=preserve_activity)


def _delete(config, state, *, preserve_activity=False):
    from . import request_access
    if config['name'] != state.name:
        raise ValueError('Saved sandbox name does not match its state directory')
    workspace = Path(config['workspace']).resolve()
    if workspace == state or state in workspace.parents:
        raise ValueError('Refusing to delete state containing the host workspace')
    sandbox_advisors.check_ownership(config)
    sandbox_ssh.check_ownership(config)
    inference.check_ownership(config)
    repository_access.check_ownership(config)
    # Verify ownership of both containers before removing either one.
    for name in names(config)[:2]:
        inspect(config, name)
    # A checked listing also prevents discarding state when the engine is unavailable.
    volumes = set(run([config['engine'], 'volume', 'ls', '--format', '{{.Name}}'],
                      capture=True).stdout.splitlines())
    if preserve_activity:
        scratch.check_parent_stop(state)
        if scratch.present(state):
            scratch.plan(state, 'delete')
        from . import activity_archive
        try:
            copy = activity_archive.save(state)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f'Could not save activity. Deletion did not start. {exc} '
                             'Retry or explicitly delete without preserving activity.') from exc
        print(f"Activity saved in Activity → Saved ({copy['id']}).", flush=True)
    scratch.parent_stop(config, state, delete=True)
    request_access.disable(config, state)
    from . import browser_shell
    browser_shell.stop(state)
    down(config, remove=True)
    for volume in names(config)[2:]:
        if volume in volumes:
            run([config['engine'], 'volume', 'rm', volume])
    sandbox_advisors.delete_volumes(config)
    sandbox_ssh.delete_volumes(config)
    inference.delete_volumes(config)
    repository_access.delete_volume(config)
    if not primary_workspace.uses_inference(primary_workspace.agent(config)):
        from . import primary_agents
        primary_agents.delete_volumes(config)
    profile_services.delete(config)
    request_access.forget(config, state)
    remove_state(state)
    print(f'Deleted {config["name"]}: containers, private volumes, and saved state. Host workspace preserved.')


def remove_state(state):
    # The sandbox owns this tree. Removing a child requires write permission
    # on its parent, including read-only package directories from an import.
    for directory, _, _ in os.walk(state):
        path = Path(directory)
        mode = path.stat().st_mode
        if mode & 0o700 != 0o700:
            path.chmod(mode | 0o700)
    shutil.rmtree(state)


def delete_incomplete(state):
    # Creation fetches sources before writing config.json or creating containers.
    # Accept only that pre-configuration layout, not arbitrary directories.
    if not state.is_dir() or state.is_symlink():
        raise ValueError(f'No incomplete sandbox state directory: {state}')
    for entry in state.iterdir():
        if (not entry.is_dir() or entry.is_symlink()
                or not (entry.name == 'profiles' or entry.name.startswith('.profile-'))):
            raise ValueError('Missing config.json and unrecognized state contents; refusing automatic removal')
    remove_state(state)
    print(f'Deleted incomplete creation state for {state.name}. You can create it again.')


def local_model_ports(value):
    if not isinstance(value, str) or not value:
        raise ValueError('Enter local model ports, for example 8000 or 8000-8003')
    ports = set()
    for part in value.split(','):
        if not re.fullmatch(r'\d+(?:-\d+)?', part):
            raise ValueError('Invalid local model port range')
        ends = list(map(int, part.split('-')))
        start, end = ends[0], ends[-1]
        if not 1 <= start <= end <= 65535:
            if end < start:
                raise ValueError('Enter the lower port first in each range.')
            raise ValueError('Enter ports from 1 to 65535.')
        ports.update(range(start, end + 1))
    return sorted(ports)


def destination_text(mode, filename, domains=()):
    # A saved Restricted draft may still have a file or unfinished rules.
    # Never read, validate or activate them when Unrestricted is selected.
    if mode == 'unrestricted':
        return ''
    if filename:
        return host_platform.local_path(filename).read_text()
    return ''.join(f'{domain}\n' for domain in domains)


def configure_local_gateway(config, value, rules):
    config['local_model_ports'] = value or None
    required = local_gateway_rules(config)
    config['local_model_gateway'] = bool(required)
    if not required:
        return
    if config['engine'] != 'podman':
        raise ValueError('Host-local models require rootless Podman')
    if network_mode(config) != 'unrestricted':
        allowed = set(rules)
        for host, port in required:
            if (host, port) not in allowed:
                raise ValueError(f'Add {host}:{port} to the allowlist')


def config_revision(config):
    """Identify the saved choices accepted by a copy operation."""
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


@runtime_context.publish_after
def create(args, state):
    source = getattr(args, 'reuse_from', None)
    if source:
        if not SANDBOX_NAME.fullmatch(source):
            raise ValueError(f'Invalid source sandbox name {source!r}. {SANDBOX_NAME_ERROR}')
        # Keep config and saved packages consistent while copying. Image builds
        # run after this command returns and do not retain the source lock.
        with operation_locks.sandbox(source, 'copy settings from'):
            return _create(args, state)
    return _create(args, state)


def _create(args, state):
    reviewed_file = getattr(args, 'reviewed_creation_inputs', None)
    expected_inputs = json.loads(Path(reviewed_file).read_text()) if reviewed_file else {}
    selected = primary_workspace.agent({'primary_agent': getattr(args, 'primary_agent', 'pi') or 'pi'})
    auth_method = primary_workspace.auth({'primary_auth': getattr(args, 'primary_auth', None) or primary_workspace.DEFAULT_AUTH})
    native = not primary_workspace.uses_inference(selected)
    frozen = None
    inputs_file = getattr(args, 'frozen_inputs', None)
    if inputs_file:
        if getattr(args, 'reuse_from', None):
            raise ValueError('Choose either a saved sandbox or imported setup as the source of creation inputs.')
        frozen = frozen_inputs.validate(json.loads(Path(inputs_file).read_text()))
    reuse = {}
    if getattr(args, 'reuse_from', None):
        source = state.parent / args.reuse_from
        if (getattr(args, 'reuse_instance', None) is not None or getattr(args, 'reuse_state_revision', None) is not None) and ((source / 'profile-preparation').exists() or (source / 'profile-preparation').is_symlink()):
            raise ValueError(f'Source sandbox {args.reuse_from} has an interrupted profile replacement. Finish its recovery and review Copy again; this copy did not modify the source.')
        if getattr(args, 'reuse_instance', None) is not None:
            from .manager_store import sandbox_instance
            if sandbox_instance(source) != args.reuse_instance:
                raise ValueError(f'Source sandbox {args.reuse_from} was recreated after review. Review the current source before copying; its new instance was not used.')
        try:
            reuse = json.loads((source / 'config.json').read_text())
        except (OSError, ValueError) as error:
            raise ValueError(f'Cannot copy settings from {args.reuse_from}: cannot read {source / "config.json"}: {error}. '
                             'Check its saved configuration or choose another completed sandbox.') from error
        before_recovery = reuse.get('profile', {}).get('path')
        reuse = recover_profile(reuse, source)
        expected = getattr(args, 'reuse_config_revision', None)
        if expected is not None and config_revision(reuse) != expected:
            raise ValueError(f'The settings of source sandbox {args.reuse_from} changed while preparing the copy. '
                             'Start the copy again to use its current settings.')
        if getattr(args, 'reuse_state_revision', None) is not None:
            from .operations import copy_revision
            if copy_revision({'name': args.reuse_from, 'config': reuse}, state.parent) != args.reuse_state_revision:
                raise ValueError(f'The source settings of {args.reuse_from} changed after review, including its destinations, editor or instructions. Review the current source before copying.')
        if (getattr(args, 'profile', None) == before_recovery
                and reuse.get('profile', {}).get('path') != before_recovery):
            raise ValueError(f'The applied profile for {args.reuse_from} changed during recovery. '
                             'Start Create from existing again to review its recovered profile before copying.')
    sharing = bool(getattr(args, 'reuse_editable_profile', False))
    if sharing and not reuse:
        raise ValueError('--reuse-editable-profile requires --reuse-from NAME. Select a source sandbox with an editable profile.')
    if not getattr(args, 'profile', None):
        args.profile = 'base'
        if frozen or sharing:
            args.profile = (frozen or reuse)['profile']['path']
    if sharing and args.profile != reuse['profile']['path']:
        raise ValueError(f'Sharing requires the source sandbox’s applied profile {reuse["profile"]["path"]!r}; '
                         f'the selected profile is {args.profile!r}. '
                         'Start Create from existing again to use its current profile, or copy without sharing.')
    if sharing and not reuse.get(profile_edit.EDIT):
        raise ValueError('The source sandbox has no editable profile folder to share. Choose another source or copy without sharing its profile folder.')
    prompt_file = getattr(args, 'system_prompt_file', None)
    saved_prompt = (prompt_library.prompt(json.loads(Path(prompt_file).read_text(encoding='utf-8'))) if prompt_file else
                    (prompt_library.selection(state.parent / args.reuse_from) if reuse else None))
    if frozen and args.profile == frozen['profile']['path']:
        profile = frozen_inputs.imported_profile(frozen)
    elif reuse and args.profile == reuse['profile']['path']:
        profile = reuse['profile']
        if tree_digest(Path(profile['path'])) != profile['digest']:
            raise ValueError(f'Cannot copy settings from {args.reuse_from}: its saved profile snapshot at '
                             f'{profile["path"]} was modified and no longer matches revision {profile["digest"]}. '
                             'Restore the saved snapshot or choose another source sandbox.')
    else:
        profile = load_profile(args.profile)
    if getattr(args, 'profile_digest', None) is not None and profile['digest'] != args.profile_digest:
        raise ValueError(f'Profile {profile["name"]!r} changed after review: expected {args.profile_digest}, found {profile["digest"]}. Review its current version before creating the sandbox.')
    if not profile_spec.compatible(profile, selected):
        raise ValueError(f'Profile {profile["name"]!r} does not declare support for {primary_workspace.AGENTS[selected]}. Choose a compatible profile.')
    mode = getattr(args, 'network', 'allowlist')
    preset = profile.get('defaults', {})
    selected_options = (json.loads(Path(args.options_file).read_text()) if getattr(args, 'options_file', None)
                        else {'web_access': {'enabled': preset.get('web_search', False)}})
    if not isinstance(selected_options, dict):
        raise ValueError('Expected a JSON object of sandbox options.')
    for key in ('knowledge_embedding', 'knowledge_embedding_url', 'knowledge_embedding_model'):
        if getattr(args, key, None) is not None:
            selected_options[key] = getattr(args, key)
    if selected_options.get('knowledge_embedding') == 'local':
        raise ValueError('Choose keyword search or configure an embedding server for this new sandbox.')
    if (getattr(args, 'knowledge_embedding_url', None) or getattr(args, 'knowledge_embedding_model', None)) and selected_options.get('knowledge_embedding') != 'endpoint':
        raise ValueError('Use --knowledge-embedding endpoint with the embedding server URL and model ID.')
    selected_options = options(selected_options)
    if selected != 'hermes' and selected_options['image_generation']:
        raise ValueError('Local image generation requires Hermes.')
    if selected != 'hermes' and selected_options['hermes_hosted_connectors']:
        raise ValueError('Hosted connectors require a Hermes sandbox.')
    workspace = directory(args.workspace)
    host_platform.validate_data_path(workspace)
    shared = directory(args.pi_config) if args.pi_config else None
    if host_platform.comparison_path(workspace) in (Path('/'), host_platform.comparison_path(Path.home())):
        raise ValueError('Select a project directory, not / or your home directory')
    pairs = [(workspace, state.parent)]
    if shared:
        pairs += [(workspace, shared), (shared, state.parent)]
    for first, second in pairs:
        if folders.overlaps(first, second):
            raise ValueError('Workspace, shared Pi config, and the entire Factory state root must be separate, non-nested directories. Choose a project folder outside Factory’s private state.')
    policy_text = destination_text(mode, args.allowlist, args.allow_domain)
    rules = parse_rules(policy_text)
    if shared and mode == 'allowlist':
        validate_models(shared, rules, strict=False)
    env_file = validate_env(args.env_file, state_root=state.parent, canonical=getattr(args,'reviewed_folders',False))
    creation_token = getattr(args, 'creation_token', None)
    if creation_token:
        from .creation import reserved
        reserved(state, creation_token)
    elif state.exists():
        raise ValueError(f'Sandbox already exists: {state}; choose a new name')
    engine = choose_engine(args.engine)
    connection = host_platform.check_engine(engine)
    uid, gid = (1000, 1000) if engine == 'podman' else (os.getuid(), os.getgid())
    if engine == 'podman' and not host_platform.is_mac():
        host_platform.check_local_engine(engine)
    if uid == 0:
        raise ValueError('Run the launcher as your normal user, not sudo/root')
    subagents = getattr(args, 'subagents', None)
    config = dict(name=args.name, engine=engine, uid=uid, gid=gid, workspace=str(workspace),
                  pi_config=str(shared) if shared else None, env_file=env_file, memory=memory_limit(args.memory),
                  network=mode, subagents=preset.get('subagents', False) if subagents is None else subagents,
                  primary_agent=selected, primary_auth=auth_method)
    config['image_source'] = image_sources.choice(getattr(args, 'image_source', None) or image_sources.DEFAULT)
    from . import gpu_access
    config['gpus'] = gpu_access.selection(getattr(args, 'gpu', None))
    if getattr(args, 'scratch_lifecycle', None) or getattr(args, 'scratch_vm', None):
        from .cli_scratch import creation_policy
        config['scratch_vm'] = creation_policy(args)
    gpu_access.validate(config)
    config['image_refs'] = {}
    if connection:
        config['podman_connection'] = connection
    config['working_directory'] = folders.working_directory(workspace, getattr(args, 'working_directory', '.'))
    config['extra_folders'] = folders.validate(
        json.loads(Path(args.folders_file).read_text()) if getattr(args, 'folders_file', None) else [],
        workspace, state.parent, private_paths=[shared], saved=getattr(args, 'reviewed_folders', False))
    if sharing:
        config[profile_edit.EDIT] = profile_edit.shared_source(reuse, config, state)
    if selected in ('hermes', 'opencode'):
        primary_workspace.validate_mounts(config, state.parent)
        if shared or getattr(args, 'advisor', []) or config['subagents']:
            raise ValueError(f'Pi settings, advisors and Pi subagents are unavailable in {primary_workspace.AGENTS[selected]}.')
    if native:
        if shared or getattr(args, 'local_model_ports', None) or getattr(args, 'model_provider', None) or getattr(args, 'advisor', []):
            raise ValueError('Pi configuration, model providers, local models and advisors apply to Pi sandboxes.')
        primary_workspace.validate_mounts(config, state.parent)
    model_ports = getattr(args, 'local_model_ports', None)
    config['options'] = selected_options
    from . import voice_input
    if mode != 'unrestricted':
        policy_text = voice_input.allowlist(config, policy_text)
        rules = parse_rules(policy_text)
    configure_local_gateway(config, model_ports, rules)
    if getattr(args, 'browser', None) is not None:
        config['options'] = options({**config.get('options', {}), 'browser': args.browser})
    if getattr(args, 'aws_access_file', None):
        config['aws_access'] = aws_access.settings(json.loads(Path(args.aws_access_file).read_text()))
    if getattr(args, 'repositories_file', None):
        config['repositories'] = repositories.settings(json.loads(Path(args.repositories_file).read_text()))
    if getattr(args, 'ssh_file', None):
        config['ssh'] = sandbox_ssh.validate(json.loads(Path(args.ssh_file).read_text()))
    ids, grants = connector_settings.parse_cli_grants(getattr(args, 'connector', None) or [])
    from .creation import resource_conflicts
    resource_conflicts({**config, 'profile': profile, 'connector_ids': ids}).require_available()
    profile_services.validate({**config, 'profile': profile})
    common = common_profile()
    expected_common = getattr(args, 'common_digest', None)
    if expected_common is not None and common['digest'] != expected_common:
        raise ValueError(f'Factory common profile changed after review: expected {expected_common}, found {common["digest"]}. Review the current creation inputs before retrying.')
    selected_groups = selected_options['website_groups'] if mode == 'allowlist' else []
    if frozen:
        retained = [name for name in selected_groups if name in frozen['website_groups']]
        config['website_groups'] = network_groups.restore(retained, frozen['website_groups'])
        added = [name for name in selected_groups if name not in retained]
        config['website_groups'].update(network_groups.snapshots(added, curlie_revision=getattr(args, 'curlie_list', None)))
        if retained:
            config['imported_website_groups_pending'] = True
    else:
        config['website_groups'] = network_groups.snapshots(selected_groups, curlie_revision=getattr(args, 'curlie_list', None))
    if not native:
        config['advisors'] = sandbox_advisors.validate({**(frozen or reuse).get('advisors', {}), 'providers': getattr(args, 'advisor', [])})
    if not creation_token:
        state.mkdir(parents=True, mode=0o700)
    try:
        reviewed_file = getattr(args, 'connector_review_file', None)
        if ids or reviewed_file:
            reviewed = json.loads(Path(reviewed_file).read_text()) if reviewed_file else None
            source = (reuse, state.parent / args.reuse_from) if reuse else None
            frozen_manifests = frozen['connector_manifests'] if frozen else None
            if reviewed is None:
                connector_settings.capture(ids, state, source=source, manifests=frozen_manifests)
            else:
                if grants:
                    raise ValueError('Specify connector permissions once, either with --connector or in the review file.')
                connector_settings.capture(ids, state, reviewed['routes'], reviewed['agent_instructions'], source=source, manifests=frozen_manifests)
                grants = reviewed['operations']
            config['connector_ids'] = ids
            if grants:
                config['connector_operations'] = grants
            connector_settings.operations(config, state)
        connectors.require_tokens(config, state)
        connector_settings.refresh_agent_context(config, state)
        if getattr(args, 'providers_file', None):
            values = json.loads(Path(args.providers_file).read_text())
        else:
            enabled_providers = getattr(args, 'model_provider', None) or (['local'] if model_ports else [])
            values = {name: {} for name in enabled_providers}
        if not native:
            providers = reuse.get('model_providers', [])
            if frozen:
                providers = [dict(row, imported_setup=True) for row in frozen['model_providers'] if row['name'] != 'local']
            expected_providers = expected_inputs.get('providers')
            if expected_providers is not None and expected_providers.keys() != values.keys():
                raise ValueError('Selected provider packages differ from the reviewed creation inputs.')
            config['model_providers'] = model_providers.prepare(values, state, saved=providers,
                **({'expected': expected_providers} if expected_providers is not None else {}))
            model_providers.validate_network(config, rules)
        for role, package, legacy_digest in (('profile', profile, getattr(args, 'profile_digest', None)),
                                              ('common', common, expected_common)):
            guards = {'expected_digest': legacy_digest} if legacy_digest is not None else {}
            if role in expected_inputs:
                guards.update(expected_context=expected_inputs[role]['context'], expected_output=expected_inputs[role].get('output'))
            config[role] = snapshot_profile(package, state, **guards)
        if saved_prompt:
            prompt_library.assign(state, saved_prompt)
        config['extra_skills'] = []
        for skill in (frozen or reuse).get('extra_skills', []):
            if skill['name'] in getattr(args, 'omit_skill', []):
                continue
            source = Path(skill['path'])
            if (tree_digest(source) != skill['digest'] or skill.get('context_digest')
                    and build_context_digest(source, all_permissions=True) != skill['context_digest']):
                source_name = 'the imported setup' if frozen else args.reuse_from
                raise ValueError(f'Cannot copy settings from {source_name}: its saved skill {skill["name"]!r} '
                                 f'at {skill["path"]} was modified and no longer matches revision {skill["digest"]}. '
                                 'Restore the saved skill snapshot, omit that skill, or choose another source sandbox.')
            retained = dict(skill)
            if frozen or skill.get('portable_files'):
                target = publish_package(source, state / 'skills', skill['digest'], portable=True)
                retained['portable_files'] = True
            else:
                target = snapshot_destination(source, state / 'skills', skill['digest'])
                if not target.exists():
                    shutil.copytree(source, target)
            if 'saved_skills' in expected_inputs and build_context_digest(target,
                    portable=bool(retained.get('portable_files')), all_permissions=True) != expected_inputs['saved_skills'].get(skill['name']):
                raise ValueError('The copied skill snapshot differs from the reviewed files: ' + skill['name'])
            config['extra_skills'].append(dict(retained, path=str(target)))
        from . import skill_library
        library = getattr(args, 'skill', []) or []
        expected_library = expected_inputs.get('library')
        if expected_library is not None and set(library) != expected_library.keys():
            raise ValueError('Selected Library skills differ from the reviewed creation inputs.')
        config['extra_skills'] = skill_library.snapshot(library, state, config['extra_skills'],
            **({'expected': expected_library} if expected_library is not None else {}))
        if getattr(args, 'skill_source', None):
            added = sandbox_skills.snapshot(args.skill_source, args.skill_path, state, SimpleNamespace(run=run, tree_digest=tree_digest),
                **({'expected': expected_inputs['skill_source']} if 'skill_source' in expected_inputs else {}))
            config['extra_skills'] = [s for s in config['extra_skills'] if s['name'] != added['name']] + [added]
    except (Exception, KeyboardInterrupt):
        remove_state(state)  # This create owns the newly created, incomplete state.
        raise
    activity.save_config(state, config)
    (state / 'allowlist.txt').write_text(policy_text)
    (state / 'squid.conf').write_text(network_policy(config, rules))
    editor_settings.save(state, {'mode': getattr(args, 'editor', None) or editor_settings.default_for_agent(selected, engine)}, record_edit=False)
    activity.record(state, 'created')
    description = f'Coding agent: {primary_workspace.AGENTS[selected]}' if selected != 'pi' else f'Profile: {profile["name"]}'
    print(f'Created {state}\n{description}. Network: {mode}; {len(rules)} hostname/port rules. Run build, then up.')


def shell_network_policy(config, state):
    """Mirror user-approved egress; tool-owned destinations retain their review boundary."""
    policy_file = state / 'allowlist.txt'
    rules = parse_rules(policy_file.read_text()) if policy_file.is_file() else []
    allowed = {f'{host}:{port}' for host, port in rules}
    if config.get('aws_access'):
        allowed.add('aws-access.internal:19432')
        if network_mode(config) == 'unrestricted':
            # Pi's DNS guard requires a separate, port-specific address grant
            # for the fixed signer relay on the development container's loopback.
            allowed.add('127.0.0.1:19432')
    groups = config.get('website_groups', {}) if network_mode(config) == 'allowlist' else {}
    for domain in network_groups.collapse(groups):
        names = [domain] if not domain.startswith('.') else [domain[1:], '*' + domain]
        allowed.update(f'{name}:{port}' for name in names for port in (80, 443))
    return {'allowedDomains': sorted(allowed)}


def refresh_shell_network(config, state):
    path = state / 'runtime-config/sandbox.json'
    if path.is_file():
        value = json.loads(path.read_text())
        value.setdefault('network', {}).update(shell_network_policy(config, state))
        write_json(path, value)


def chat_protocol(agent, route):
    """The API dialect a native chat client can use for this managed route."""
    prefix = route.get('basePath', '')
    paths = {op['path'] for op in route.get('operations', ()) if op['method'] == 'POST'}
    if prefix + '/chat/completions' in paths:
        return 'chat_completions'
    if prefix + '/v1/messages' in paths:
        return 'anthropic_messages'
    if agent == 'opencode' and prefix + '/responses' in paths:
        return 'responses'
    return None


def prepare_options(config, state):
    from . import git_settings
    selected = options(config.get('options'))
    write_json(state / 'options.json', selected)
    identity_file = state / 'git-identity.gitconfig'
    temporary = identity_file.with_suffix('.new')
    temporary.unlink(missing_ok=True)
    with temporary.open('x') as stream:
        temporary.chmod(0o600)
        stream.write(git_settings.config(selected['git_identity']))
    temporary.replace(identity_file)
    target = state / 'runtime-config'
    target.mkdir(exist_ok=True, mode=0o700)
    profile = selected_profile(config)
    write_json(target / 'profile-context.json', {'text': profile_runtime.guidance(state, config) + profile_services.guidance(config)})
    write_json(target / 'profile-system-prompt.json', {
        'text': registry.profile_system_prompt(profile['path'], profile['name']),
    })
    write_json(target / 'profile-guide.json', {
        'id': profile['name'],
        'title': profile.get('description') or profile['name'],
        'text': registry.profile_guide(profile['path']),
    })
    agent = primary_workspace.agent(config)
    if agent in ('hermes', 'opencode'):
        from . import image_generation, voice_input, voice_output
        endpoints = {}
        for name, route in inference.routes(config).items():
            prefix = route.get('basePath', '')
            if protocol := chat_protocol(agent, route):
                endpoints[f'http://127.0.0.1:{inference.PORT}/r/{name}' + prefix] = protocol
        write_json(target / (agent + '.json'), {
            'endpoints': endpoints, 'settings_requests': True, 'sandbox_context': True,
            'browser': selected['browser'],
            **({'searxng_url': selected['opencode_searxng_url']} if selected['opencode_searxng_url'] else {}),
        } if agent == 'opencode' else {
            'endpoints': endpoints,
            'synthesis': voice_output.runtime(config),
            'image_generation': image_generation.runtime(config),
            'transcribe_wav': (selected['voice_input'] and selected['voice_input_source'] == 'local'
                               and voice_input.qwen_asr(selected['voice_input_model'])),
            'speech': {'enabled': True, 'provider': 'openai',
                       'openai': {'base_url': voice_input.companion_endpoint(config),
                                  'api_key': 'not-needed', 'model': selected['voice_input_model'],
                                  'language': selected['voice_input_language']}} if selected['voice_input'] else {'enabled': False},
            'read_pages': selected['hermes_read_pages'],
            'hosted_connectors': selected['hermes_hosted_connectors'],
            'working_directory': folders.container_cwd(config),
        })
    write_json(target / 'web-providers.json', selected['web_access'])
    inference.write_connection_checks(config, state)
    write_json(target / 'web-search.json', web_access.extension_config(selected['web_access'], network_mode(config) != 'unrestricted'))
    source = Path(config['common']['path']) / 'security/config'
    for path in source.glob('*.json'):
        value = json.loads(path.read_text())
        if path.name == 'auto-review.json':
            value['model'] = selected['approval_model']
            value['interactionMode'] = 'interactive' if selected['approval'] == 'assisted' else 'automatic'
            if 'trustedModelEndpoints' in value:
                value['trustedModelEndpoints'] = inference.trusted_model_endpoints(config)
        if path.name == 'permissions.json':
            value = folders.permissions(permissions(value, selected), config)
            for tool in profile_spec.unreviewed_tools(profile):
                value['permission'][tool] = 'allow'
            for surface, action in (('external_directory_read', 'allow'), ('external_directory_write', 'deny')):
                rules = value['permission'].setdefault(surface, {})
                for reference in (runtime_context.REFERENCE, '/opt/pi-security/config/sandbox-context.md'):
                    rules[reference] = action
            for reference in (runtime_context.REFERENCE, '/opt/pi-security/config/sandbox-context.md'):
                value['permission'].setdefault('path', {})[reference] = 'allow'
            if profile_services.selected(config):
                for surface, action in (('external_directory_read', 'allow'), ('external_directory_write', 'deny')):
                    rules = value['permission'].setdefault(surface, {})
                    rules[profile_services.CLIENT] = action
                    rules[profile_services.CLIENT + '/*'] = action
            if profile_runtime.applied(state):
                for surface, action in (('external_directory_read', 'allow'), ('external_directory_write', 'deny')):
                    rules = value['permission'].setdefault(surface, {})
                    rules[profile_runtime.PATH] = action
                    rules[profile_runtime.PATH + '/*'] = action
        if path.name == 'sandbox.json':
            filesystem = value.setdefault('filesystem', {})
            filesystem.setdefault('additionalAllowRead', []).extend(
                [runtime_context.REFERENCE, '/opt/pi-security/config/sandbox-context.md'])
            if profile_services.selected(config):
                filesystem.setdefault('additionalAllowRead', []).append(profile_services.CLIENT)
            if profile_runtime.applied(state):
                filesystem.setdefault('additionalAllowRead', []).append(profile_runtime.PATH)
            # Saved snapshots retain their parser until the container update.
            if 'credentialRoots' in filesystem:
                filesystem['credentialRoots'] = [p for p, _ in folders.roots(config)]
            filesystem['additionalWriteRoots'] = [p for p, ro in folders.roots(config) + folders.scratch_roots() if not ro]
            value.setdefault('network', {}).update(shell_network_policy(config, state))
            filesystem['protectCommonCredentialFiles'] = selected['protect_credentials']
        write_json(target / path.name, value)
    guide = target / 'security.md'
    guide.write_text(runtime_context.pi_security(config, selected, network_mode(config)))
    guide.chmod(0o600)
    host_platform.wait_for_runtime_config(config, state)


def aws_installation(config, state, access):
    """Determine which existing containers need the AWS client mount."""
    dev, gateway = names(config)[:2]
    workspace = inspect(config, dev)
    proxy = inspect(config, gateway) if network_mode(config) != 'unrestricted' else None
    saved_for_next_start = not workspace and not proxy and config.get('aws_access')
    has_mounts = aws_access.has_client_mount(workspace) and (
        network_mode(config) == 'unrestricted' or aws_access.has_client_mount(proxy))
    if saved_for_next_start or has_mounts:
        effect = 'ready'
        if proxy and proxy['State']['Running']:
            rules = parse_rules((state / 'allowlist.txt').read_text())
            if network_policy({**config, 'aws_access': access}, rules) != (state / 'squid.conf').read_text():
                effect = 'gateway'
    elif workspace and workspace['State']['Running']:
        effect = 'restart'
    elif workspace or proxy:
        effect = 'replace'
    else:
        effect = 'prepare'
    return effect, {name: data for name, data in ((dev, workspace), (gateway, proxy)) if data}


def replace_for_aws(config, updated, state, effect, containers):
    """Keep the old writable layers until the new runtime is ready."""
    from . import browser_editor
    engine = config['engine']
    policy = state / 'squid.conf'
    prior_policy = policy.read_text()
    next_policy = network_policy(updated, parse_rules((state / 'allowlist.txt').read_text()))
    moved = {}
    stopped = []
    if effect == 'restart':
        aws_access.up(updated, state)  # Check the host sign-in before interrupting work.
    browser = browser_editor.replacement_connection(config, state)
    try:
        if browser:
            browser_editor.stop(state)
        for name, info in containers.items():
            container_id = info['Id']
            if info['State']['Running']:
                run([engine, 'stop', container_id])
                stopped.append((name, container_id))
            run([engine, 'rename', container_id, f'{name}-before-aws-{uuid4().hex}'])
            moved[name] = container_id
        policy.write_text(next_policy)
        if effect == 'restart':
            up(updated, state, prepare_sign_in=False, maintenance=True)
            run([engine, 'exec', names(config)[0], 'sh', '-c',
                 'command -v aws >/dev/null && test -S /run/aws-access/request.sock'])
        connector_settings.refresh_agent_context(updated, state)
        activity.save_config(state, updated)
        if browser:
            browser_editor.resume_connection(updated, state, browser)
    except Exception as failure:
        try:
            if browser and browser_editor.active(state):
                browser_editor.stop(state)
            for name in names(config)[:2]:
                current = inspect(updated, name)
                old = containers.get(name, {})
                if current and current['Id'] != old.get('Id'):
                    run([engine, 'rm', '-f', current['Id']])
                if name in moved:
                    run([engine, 'rename', moved[name], name])
            policy.write_text(prior_policy)
            connector_settings.refresh_agent_context(config, state)
            refresh_shell_network(config, state)
            if not config.get('aws_access'):
                aws_access.down(updated)
            if effect == 'restart' and stopped:
                up(config, state, prepare_sign_in=False, maintenance=True)
            else:
                for _, container_id in reversed(stopped):
                    run([engine, 'start', container_id])
            write_json(state / 'config.json', config)
            if browser:
                browser_editor.resume_connection(config, state, browser)
        except Exception as error:
            raise ValueError(f'AWS setup failed: {failure}. Restoring the previous runtime also failed: {error}. '
                             'Your project files and saved chats remain; fix the reported error and retry AWS setup.') from error
        print('AWS setup failed. Factory restored the previous containers and settings.', flush=True)
        raise
    for container_id in moved.values():
        try:
            run([engine, 'rm', container_id])
        except (OSError, subprocess.SubprocessError):
            print(f'AWS access was saved. Could not remove the previous stopped container {container_id}.')


def apply_aws_settings(config, state, value, *, approval=None, apply_gate=None):
    current = config.get('aws_access', {})
    if value == current:
        return
    updated = {**config, 'aws_access': value}
    effect, containers = aws_installation(config, state, value) if value else ('ready', {})
    if approval is not None and effect != approval:
        raise ValueError('The sandbox changed while AWS access was open. Open AWS access to review the change again.')
    if effect in ('restart', 'replace', 'prepare'):
        build(updated, state)
        latest_effect, latest_containers = aws_installation(config, state, value)
        if latest_effect != effect or {n: c['Id'] for n, c in latest_containers.items()} != {
                n: c['Id'] for n, c in containers.items()}:
            raise ValueError('The sandbox changed while AWS tools were building. Open AWS access to review the change again.')
        if not updating.begin_apply(apply_gate):
            return
        replace_for_aws(config, updated, state, effect, latest_containers)
        print('AWS access connected.' if effect == 'restart' else 'AWS access saved for the next start.')
        return
    if value and not current:
        image_sources.prepare_helper(updated, 'aws', aws_access.build)
    if not updating.begin_apply(apply_gate):
        return
    running = containers.get(names(config)[0], {}).get('State', {}).get('Running')
    policy = state / 'squid.conf'
    previous = None
    if value and network_mode(config) != 'unrestricted':
        old_policy = policy.read_text()
        updated_policy = network_policy(updated, parse_rules((state / 'allowlist.txt').read_text()))
        if updated_policy != old_policy:
            policy.write_text(updated_policy)
            previous = old_policy
    gateway = names(config)[1]
    restarting_gateway = False
    signer_changed = False
    try:
        if not value:
            workspace = inspect(config, names(config)[0])
            running = workspace and workspace['State']['Running']
            aws_access.down(config)
            signer_changed = True
        elif running:
            aws_access.up(updated, state)
            signer_changed = True
        if effect == 'gateway':
            restarting_gateway = True
            restart_existing(config, gateway)
            ensure_gateway(config)
        refresh_shell_network(updated, state)
        connector_settings.refresh_agent_context(updated, state)
        activity.save_config(state, updated)
    except Exception:
        if signer_changed and running:
            if current:
                aws_access.up(config, state)
            else:
                aws_access.down(updated)
        if previous is not None:
            policy.write_text(previous)
        if restarting_gateway:
            restart_existing(config, gateway)
            ensure_gateway(config)
        refresh_shell_network(config, state)
        connector_settings.refresh_agent_context(config, state)
        raise
    if value and not current and running:
        from . import container_updates
        container_updates.record_applied(updated, state, roles_updated=('aws',))
    print('AWS permissions updated.' if value else 'AWS disconnected.')


@runtime_context.publish_after_save
def apply_settings(config, state, changes, *, apply_gate=None, revision=None):
    from . import settings_plan
    settings_plan.check(state, revision)
    changes = settings_plan.normalize(config, state, changes)
    if changes == {}:
        print('No settings were supplied; nothing changed.')
        return
    if settings_plan.network_rules_only(config, changes):
        if updating.begin_apply(apply_gate):
            selected = options(changes.get('options', config.get('options')))
            update_network(config, state, changes.get('allowlist', (state / 'allowlist.txt').read_text()),
                           selected['website_groups'], curlie_revision=changes.get('curlie_list'))
        return
    config = primary_workspace.normalize(config)
    if isinstance(changes, dict) and 'image_source' in changes:
        changes = {**changes, 'image_source': image_sources.choice(changes['image_source'])}
        if set(changes) == {'image_source'}:
            if updating.begin_apply(apply_gate):
                activity.save_config(state, {**config, **changes})
                print('Image setup saved. It applies to future builds; running containers were unchanged.')
            return
    native = not primary_workspace.uses_inference(primary_workspace.agent(config))
    preferences = settings_plan.native_preferences(config, changes)
    if preferences is not None:
        if not preferences or not updating.begin_apply(apply_gate):
            return
        selected = options(changes['options'])
        updated = {**config, 'options': selected}
        search = primary_workspace.WEB_SEARCH_OPTIONS[primary_workspace.agent(config)]
        if search in preferences:
            from . import primary_agents
            try:
                primary_agents.prepare_workspace(updated, state)
                primary_agents.write_context(updated, state)
                primary_agents.refresh_workspace_settings(updated)
                activity.save_config(state, updated)
            except Exception as error:
                try:
                    primary_agents.prepare_workspace(config, state)
                    primary_agents.write_context(config, state)
                    primary_agents.refresh_workspace_settings(config)
                except Exception as rollback:
                    raise ValueError(f'{error}\nCould not restore the previous agent settings: {rollback}') from error
                raise
        else:
            activity.save_config(state, updated)
        print('Agent settings saved. Restart the sandbox to use them.' if 'native_approval' in preferences
              else 'Web Search saved. Restart the selected agent to use it.')
        return
    search_keys = {key: agent for agent, key in primary_workspace.WEB_SEARCH_OPTIONS.items()}
    if isinstance(changes, dict) and len(changes) == 1 and next(iter(changes)) in search_keys:
        key = next(iter(changes))
        search_agent = search_keys[key]
        if primary_workspace.agent(config) != search_agent:
            raise ValueError(f'Enable web search is available only for {primary_workspace.AGENTS[search_agent]} sandboxes.')
        selected = options({**options(config.get('options')), key: changes[key]})
        if updating.begin_apply(apply_gate):
            from . import primary_agents
            updated = {**config, 'options': selected}
            try:
                primary_agents.prepare_workspace(updated, state)
                primary_agents.write_context(updated, state)
                primary_agents.refresh_workspace_settings(updated)
                activity.save_config(state, updated)
            except Exception as error:
                try:
                    primary_agents.prepare_workspace(config, state)
                    primary_agents.write_context(config, state)
                    primary_agents.refresh_workspace_settings(config)
                except Exception as rollback:
                    raise ValueError(f'{error} Restoring the previous native settings also failed: {rollback}') from error
                raise
            print(f'Web search saved. Restart {primary_workspace.AGENTS[search_agent]} to use it.')
        return
    if native and isinstance(changes, dict) and set(changes) == {'native_approval'}:
        selected = options({**options(config.get('options')), 'native_approval': changes['native_approval']})
        if updating.begin_apply(apply_gate):
            activity.save_config(state, {**config, 'options': selected})
            print('Approval mode saved. Restart the sandbox to use it.')
        return
    if isinstance(changes, dict) and {'connector_ids', 'connector_operations'} & changes.keys():
        connector_fields = {'connector_ids', 'connector_operations', 'expected_connector_ids',
                            'expected_connector_operations', 'expected_connector_routes',
                            'expected_connector_instructions'}
        if changes.keys() <= connector_fields:
            connector_settings.apply(config, state, changes, apply_gate)
        else:
            from . import operations, settings_batch
            operations.Service(state.parent)._preview_settings(config['name'], changes)
            settings_batch.apply_configuration(config, state, {'changes': changes}, apply_gate=apply_gate)
        return
    if not native and isinstance(changes, dict) and set(changes) == {'options'}:
        previous = options(config.get('options'))
        selected = options(changes['options'])
        if {key for key in selected if selected[key] != previous[key]} == {'approval_model'}:
            changes = {'approval_model': selected['approval_model']}
    if isinstance(changes, dict) and set(changes) == {'approval_model'} and not native:
        previous = options(config.get('options'))
        selected = options({**previous, 'approval_model': changes['approval_model']})
        if not updating.begin_apply(apply_gate):
            return
        target = state / 'runtime-config' / 'auto-review.json'
        # Pi loads this trusted file when its extension starts. Its parent is mounted
        # as a directory, so an atomic replacement is visible without replacing the container.
        original = json.loads(target.read_text()) if target.is_file() else None
        if original is not None:
            write_json(target, {**original, 'model': selected['approval_model']})
        try:
            activity.save_config(state, {**config, 'options': selected})
        except Exception:
            if original is not None:
                write_json(target, original)
            raise
        print('Approval model saved.')
        return
    aws_install_approval = None
    if isinstance(changes, dict) and 'expected_aws_installation' in changes:
        if set(changes) != {'expected_aws_installation', 'expected_aws_access', 'aws_access'}:
            raise ValueError('An AWS profile update can only change AWS access.')
        changes = dict(changes)
        aws_install_approval = changes.pop('expected_aws_installation')
    if isinstance(changes, dict) and 'expected_aws_access' in changes:
        if set(changes) != {'expected_aws_access', 'aws_access'}:
            raise ValueError('An AWS profile update can only change AWS access.')
        if config.get('aws_access', {}) == changes['aws_access']:
            return
        if config.get('aws_access', {}) != changes['expected_aws_access']:
            raise ValueError('AWS access changed since this sandbox was selected. Reopen the profile to review it.')
        if aws_install_approval is None:
            # A saved profile rollout only changes permissions on prepared sandboxes.
            aws_install_approval = 'ready'
        changes = {'aws_access': changes['aws_access']}
    if isinstance(changes, dict) and changes.keys() <= {'repositories', 'ssh', 'options'}:
        selected_repositories = repositories.settings(changes.get('repositories', config.get('repositories')))
        selected_ssh = sandbox_ssh.validate(changes.get('ssh', config.get('ssh', {'hosts': []})))
        if ('repositories' in changes or selected_ssh != config.get('ssh', {'hosts': []})) and (
                selected_ssh['hosts'] == config.get('ssh', {}).get('hosts', []) and
                options(changes.get('options', config.get('options'))) == options(config.get('options'))):
            repository_access.apply(config, state, selected_repositories, ssh=selected_ssh, apply_gate=apply_gate)
            return
    if isinstance(changes, dict) and 'repositories' in changes:
        changes = {**changes, 'repositories': repositories.settings(changes['repositories'])}
    allowed = EDITABLE_SETTINGS | {'expected_library_skills', 'expected_extra_folders', 'expected_model_providers'}
    if not isinstance(changes, dict) or set(changes) - allowed:
        raise ValueError('Unknown editable sandbox setting')
    if set(changes) == {'scratch_vm'}:
        policy = scratch.validate_change(state, changes['scratch_vm'])
        # Before first start there are no SSH mounts to replace. Starting just
        # the workspace here would bypass setup of its companion volumes.
        if (scratch.rules.enabled(config) == policy['enabled']
                or all(inspect(config, name) is None for name in names(config)[:2])):
            if updating.begin_apply(apply_gate):
                scratch.save_policy(state, config, policy)
            return
    if 'aws_access' in changes:
        changes = {**changes, 'aws_access': aws_access.settings(changes['aws_access'])}
        if set(changes) == {'aws_access'}:
            apply_aws_settings(config, state, changes['aws_access'], approval=aws_install_approval, apply_gate=apply_gate)
            return
    if 'ssh' in changes and changes.keys() <= {'ssh', 'options'}:
        saved_options = options(config.get('options'))
        ssh = sandbox_ssh.validate(changes['ssh'])
        if ssh == config.get('ssh', {'hosts': []}) and options(changes.get('options', saved_options)) == saved_options:
            print('No SSH or Git settings changed.')
            return
    if set(changes) <= {'working_directory', 'extra_folders', 'expected_extra_folders'}:
        updated = {**config, **changes}
        updated.pop('expected_extra_folders', None)
        updated['working_directory'] = folders.working_directory(updated['workspace'], updated.get('working_directory', '.'))
        updated['extra_folders'] = folders.validate_changes(config, changes, state.parent)
        if native:
            primary_workspace.validate_mounts(updated, state.parent)
        if updated['extra_folders'] == config.get('extra_folders', []):
            if not updating.begin_apply(apply_gate):
                return
            activity.save_config(state, updated)
            if native:
                from . import primary_agents
                primary_agents.prepare_workspace(updated, state)
            print('Starting folder saved. Open a new terminal to use it.' if native
                  else 'Starting folder saved. Open a new Pi session or reopen VS Code to use it.')
            return
    _apply_replacement_settings(config, state, changes, apply_gate)


def prepare_settings(config, state, changes):
    """Prepare one final configuration without stopping or saving the live sandbox."""
    native = not primary_workspace.uses_inference(primary_workspace.agent(config))
    updated = dict(config)
    updated.update({k: v for k, v in changes.items() if k not in
                    ('allowlist', 'skill_source', 'skill_path', 'remove_skills', 'library_skills', 'expected_library_skills', 'expected_extra_folders', 'expected_model_providers', 'curlie_list')})
    updated['working_directory'] = folders.working_directory(updated['workspace'], updated.get('working_directory', '.'))
    updated['extra_folders'] = folders.validate_changes(config, changes, state.parent)
    if native:
        primary_workspace.validate_mounts(updated, state.parent)
    updated['extra_skills'] = [s for s in config.get('extra_skills', []) if s['name'] not in changes.get('remove_skills', [])]
    if 'ssh' in updated:
        updated['ssh'] = sandbox_ssh.validate(updated['ssh'])
    if 'advisors' in updated:
        updated['advisors'] = sandbox_advisors.validate(updated['advisors'])
    updated['options'] = options(updated.get('options'))
    if (network_mode(updated) != network_mode(config)
            or updated['options']['website_groups'] != options(config.get('options'))['website_groups']
            or changes.get('curlie_list') or ('allowlist' in changes and changes['allowlist'] != (state / 'allowlist.txt').read_text())):
        updated.pop('imported_website_groups_pending', None)
    if not updated.get('imported_website_groups_pending'):
        updated['website_groups'] = (network_groups.snapshots(updated['options']['website_groups'],
            config.get('website_groups'), curlie_revision=changes.get('curlie_list'))
            if network_mode(updated) == 'allowlist' else {})
    updated['memory'] = memory_limit(updated.get('memory'))
    from . import gpu_access
    updated['gpus'] = gpu_access.selection(updated.get('gpus'))
    if 'scratch_vm' in changes:
        updated['scratch_vm'] = scratch.validate_change(state, changes['scratch_vm'])
    if type(updated.get('subagents', False)) is not bool:
        raise ValueError('subagents must be a boolean')
    validate_env(updated.get('env_file'), state_root=Path(state).parent)
    old_text = (state / 'allowlist.txt').read_text()
    text = ''
    if network_mode(updated) != 'unrestricted':
        from . import voice_input
        text = voice_input.allowlist(updated, changes.get('allowlist', old_text), config)
    rules = parse_rules(text)
    configure_local_gateway(updated, updated.get('local_model_ports'), rules)
    from . import skill_library
    reviewed_skills = {'expected':changes['expected_library_skills']} if 'expected_library_skills' in changes else {}
    updated['extra_skills'] = skill_library.snapshot(changes.get('library_skills', []), state, updated['extra_skills'], **reviewed_skills)
    if changes.get('skill_source'):
        added = sandbox_skills.snapshot(changes['skill_source'], changes.get('skill_path', '.'), state, SimpleNamespace(run=run, tree_digest=tree_digest))
        updated['extra_skills'] = [s for s in updated['extra_skills'] if s['name'] != added['name']] + [added]
    if 'model_providers' in changes and not native:
        model_providers.check_expected(config, changes)
        updated['model_providers'] = model_providers.prepare(changes['model_providers'], state, saved=config.get('model_providers', []),
            **({'expected': changes['expected_model_providers']} if 'expected_model_providers' in changes else {}))
        model_providers.check_expected(config, changes, prepared=updated['model_providers'])
    if 'model_providers' in changes or 'local_model_ports' in changes:
        from .sandbox_options import check_reviewer_provider
        for removed in inference.routes(config).keys() - inference.routes(updated).keys():
            check_reviewer_provider(updated, removed)
    model_providers.validate_network(updated, rules)
    # Refresh common inputs so old sandboxes acquire configurable bootstrap.
    updated['common'] = snapshot_profile(common_profile(), state)
    return updated, text


def _apply_replacement_settings(config, state, changes, apply_gate):
    updated, text = prepare_settings(config, state, changes)
    from . import gpu_access
    gpu_access.validate(updated)  # Validate bindings before building or stopping anything.
    build(updated, state)  # Leave the old running container intact if the build fails.
    if not updating.begin_apply(apply_gate):
        return
    # Verify the first AWS session while the previous workspace is still running.
    if updated.get('aws_access') and not config.get('aws_access'):
        aws_access.up(updated, state)
    from . import profile_replacement
    gpu_only = (gpu_access.selection(config.get('gpus')) != updated['gpus']
                and text == (state / 'allowlist.txt').read_text()
                and {key: value for key, value in config.items() if key != 'gpus'}
                == {key: value for key, value in updated.items() if key != 'gpus'})
    if set(changes) in ({'gpus'}, {'scratch_vm'}) or gpu_only:
        profile_replacement.apply(config, updated, state, text=text, workspace_only=True)
    else:
        profile_replacement.apply(config, updated, state, text=text)


@runtime_context.publish_after
def update_network(config, state, text, groups=None, *, download_curlie=True, curlie_revision=None, refresh_categories=True):
    if network_mode(config) == 'unrestricted':
        raise ValueError('Use Settings to choose a gateway network mode first.')
    rules = parse_rules(text)
    configure_local_gateway(dict(config), config.get('local_model_ports'), rules)
    model_providers.validate_network(config, rules)
    proxy = names(config)[1]
    current = inspect(config, proxy)  # Verify ownership before changing live policy.
    old_text = (state / 'allowlist.txt').read_text()
    old_policy = (state / 'squid.conf').read_text()
    updated = dict(config)
    selected_options = options(config.get('options'))
    if groups is not None:
        selected_options['website_groups'] = network_groups.selected(groups)
    updated['options'] = selected_options
    if groups is not None or curlie_revision or text != old_text:
        updated.pop('imported_website_groups_pending', None)
    if refresh_categories and network_mode(config) == 'allowlist' and not updated.get('imported_website_groups_pending'):
        updated['website_groups'] = network_groups.snapshots(selected_options['website_groups'],
            config.get('website_groups'), download_curlie=download_curlie, curlie_revision=curlie_revision)
    policy = network_policy(updated, rules)
    changed = policy != old_policy
    scratch_changed = changed or old_text != text or updated.get('website_groups') != config.get('website_groups')
    try:
        if scratch_changed:
            scratch.disconnect(state)
        # Preserve the inode of the bind-mounted policy file.
        (state / 'squid.conf').write_text(policy)
        if changed and current and current['State']['Running']:
            restart_existing(config, proxy)
            ensure_gateway(config)
        (state / 'allowlist.txt').write_text(text)
        profile_services.update_policy(updated, state, text, updated.get('website_groups', {}))
        refresh_shell_network(updated, state)
        activity.save_config(state, updated)
        if scratch_changed:
            scratch.started(updated, state)
        if old_text != text:
            activity.record(state, 'edited')
    except Exception:
        (state / 'squid.conf').write_text(old_policy)
        (state / 'allowlist.txt').write_text(old_text)
        try:
            if scratch_changed:
                activity.save_config(state, config)
                scratch.disconnect(state)
            profile_services.update_policy(config, state, old_text, config.get('website_groups', {}))
            refresh_shell_network(config, state)
        finally:
            # Reload the old rules even if a relay failed. Reconnect the VM
            # only after the gateway confirms readiness.
            if current and current['State']['Running']:
                restart_existing(config, proxy)
                ensure_gateway(config)
        if scratch_changed:
            scratch.started(config, state)
        raise
    print('Network rules updated. Main agent sandbox and terminals preserved; gateway connections may need to reconnect.')
    return updated


def initialize_models(config, state, preview=False):
    if 'model_providers' in config:
        model_providers.configure(config, state, 'preview' if preview else 'refresh')
        return True
    if not config.get('local_model_ports'):
        raise ValueError('Enable host-local models and choose their ports in Settings first')
    print('Discovering local models before opening an agent session…', flush=True)
    command = [config['engine'], 'exec', names(config)[0], 'node',
               '/opt/pi-local-model-manager/scripts/initialize-models.mjs']
    result = run(command + (['--preview'] if preview else []), capture=True, check=False, stderr=subprocess.PIPE)
    # Exit 3 is an expected disconnected state. Recognize the previous image's
    # exact diagnostic too, so an existing sandbox needs no disruptive rebuild.
    disconnected = result.returncode == 3 or (result.returncode == 1 and
        any(line.startswith('No usable local model was discovered.') for line in result.stderr.splitlines()))
    if result.stdout:
        print(result.stdout, end='' if result.stdout.endswith('\n') else '\n', flush=True)
    if disconnected:
        print('Model status: Not connected. The sandbox is ready; model chat is not available yet.', flush=True)
        print('Start the model server on the ports in Settings, then choose Refresh models in this manager.', flush=True)
        return False
    if result.returncode:
        raise ValueError('Model configuration failed: '+(result.stderr.strip() or f'exit {result.returncode}'))
    return True


def configure_models(config, state, preview=False):
    up(config, state)
    initialize_models(config, state, preview=preview)


def recover_profile(config, state):
    """Recover an interrupted profile transaction while its lifecycle lock is held."""
    if not (Path(state) / 'profile-preparation').exists():
        return config
    from . import profile_replacement
    profile_replacement.recover_preparation(config, state)
    return json.loads((Path(state) / 'config.json').read_text())


def start_mobile(config, state):
    """Start only on a user launch, never on a temporary up for validation or rollback."""
    if primary_workspace.agent(config) != 'hermes' or not editor_settings.load(state)['hermes_mobile']:
        return
    from . import browser_editor
    # Fresh homes have no registration. They must be usable for setup even
    # before a model is available. Do not copy the user's config to the host.
    query = ("from pathlib import Path; from gateway.webapp_listener import webapp_settings; "
             "raise SystemExit(0 if webapp_settings(Path.home()/'.hermes').public_url else 42)")
    probe = subprocess.run(['podman', 'exec', '-w', '/opt/hermes', names(config)[0],
                            '/opt/hermes/.venv/bin/python', '-I', '-c', query], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    if probe.returncode == 42:
        print('Hermes Mobile pending. Register HTTPS sign-in in Hermes, then restart the browser editor.')
        return
    if probe.returncode:
        raise ValueError('The sandbox started but Factory could not check Hermes Web access. Check the Hermes installation.')
    try:
        browser_editor.open_browser_editor(config, state, background=True, open_tab=False, recover=False)
    except (ValueError, OSError) as exc:
        port = editor_settings.load(state)['hermes_mobile_port']
        raise ValueError(f'The sandbox started but Hermes Mobile could not start on 127.0.0.1:{port}. '
                         f'Check the port, model and Hermes sign-in settings. {exc}') from exc
    if not (browser_editor.runtime(state) or {}).get('hermes_sign_in'):
        print('Hermes Mobile pending. Stop the browser editor and reopen it to load the registration.')


def open_selected(config, state, mode=None):
    from . import browser_editor
    mode = mode or editor_settings.load(state)['mode']
    selected = primary_workspace.agent(config)
    if mode not in editor_settings.modes(selected):
        raise ValueError('Choose a client available for this coding agent in Settings → Editor.')
    with operation_locks.sandbox(state.name, 'open'):
        config = recover_profile(config, state)
        if selected != 'pi' or mode == 'pi':
            up(config, state)
        if mode == 'browser':
            from . import browser_shell
            return browser_shell.open_editor(config, state, background=True)
        start_mobile(config, state)
        if primary_workspace.uses_inference(selected) and (config.get('local_model_ports') or config.get('model_providers')):
            initialize_models(config, state)
    # The interactive terminal must not hold the lock for the whole session.
    if not primary_workspace.uses_inference(selected):
        from . import primary_agents
        return primary_agents.open_terminal(config, state)
    tty = ['-it'] if sys.stdin.isatty() else ['-i']
    run([config['engine'], 'exec', '--workdir', folders.container_cwd(config),
         *tty, names(config)[0], selected])


def package_command(args):
    kind, action = args.command, args.package_action
    if action == 'list':
        for name, description in registry.choices(kind).items():
            print(f'{name}: {description}')
        return
    name = args.package_name
    if action == 'validate':
        profile_spec.validate(registry.resolve('profile', name), args.agent)
        print('Static checks passed: profile.json, required files, paths, agents and services. Dockerfiles and service startup are checked when you apply.')
    elif action == 'show':
        path = registry.resolve(kind, name)
        print(json.dumps(registry.installed(kind).get(name) or registry.manifest(kind, path), indent=2))
    elif action == 'add':
        row = registry.add(kind, name, args.source, args.ref, subdir=args.subdir)
        print(f'Installed {kind} {row["name"]} at {row["commit"] or row["digest"]}.')
    elif action == 'update':
        row = registry.update(kind, name)
        print(f'Updated {kind} {row["name"]} at {row["commit"] or row["digest"]}.')
        print('To apply it to an existing sandbox, choose Actions → Update sources and recreate…')
    elif action == 'remove':
        registry.remove(kind, name)
        print('Registration removed. Existing sandboxes and their saved snapshots are preserved.')


def main(*, startup_notice=''):
    parser = argparse.ArgumentParser(prog=COMMAND, description=__doc__)
    from .updates import installed_version
    parser.add_argument('--version', action='version', version=installed_version())
    parser.add_argument('--state-dir', default=str(Path.home() / '.local/state/ai-sandbox-factory'))
    parser.add_argument('--web-ui', action='store_true', help='Open the browser manager')
    sub = parser.add_subparsers(dest='command')
    sub.add_parser('tui', help='Open the terminal manager')
    sub.add_parser('doctor', help='Check required host tools and show setup commands')
    diagnose = sub.add_parser('diagnose', help='Check sandbox health and model connectivity')
    diagnose.add_argument('name')
    diagnose.add_argument('--repair', action='store_true', help='Restore failed network and model services without restarting the workspace')
    diagnose.add_argument('--json', action='store_true')
    web = sub.add_parser('web', help='Open, check or stop the local web manager')
    web.add_argument('web_action', choices=('open', 'status', 'stop'), nargs='?', default='open')
    web.add_argument('--port', type=int, default=0, help='Loopback port; automatic when omitted')
    web.add_argument('--no-browser', action='store_true', help='Print the pairing link without opening a browser')
    sub.add_parser('profiles', help='List available profiles')
    connector_login = sub.add_parser('connector-login', help='Save a service token for an installed or exported HTTPS connector')
    connector_login.add_argument('connector_id')
    connector_source = connector_login.add_mutually_exclusive_group()
    connector_source.add_argument('--sandbox', metavar='NAME', dest='name', default=argparse.SUPPRESS,
                                  help='Use the HTTPS service definition saved for this sandbox')
    connector_source.add_argument('--from-settings', metavar='FILE', help='Use the HTTPS service definition from this settings archive')
    for kind in ('profile','provider'):
        package=sub.add_parser(kind,help='Manage installed '+kind+' packages')
        operations=package.add_subparsers(dest='package_action',required=True)
        operations.add_parser('list')
        add=operations.add_parser('add');add.add_argument('package_name');add.add_argument('source');add.add_argument('--ref')
        add.add_argument('--subdir', default='.', help='Plugin folder inside the source repository')
        for operation in ('update','remove','show'):
            item=operations.add_parser(operation);item.add_argument('package_name')
        if kind == 'profile':
            item = operations.add_parser('validate', help='Check a profile folder or installed profile without building')
            item.add_argument('package_name')
            item.add_argument('--agent', choices=profile_spec.AGENTS)
    library = sub.add_parser('library-updates', help='Show saved Library source checks and sandbox differences')
    library.add_argument('--hours', type=int, help='Save automatic check interval in hours (default 8, 0 for manual only)')
    library.add_argument('--check', action='store_true', help='Check registered sources now')
    library.add_argument('--sandbox', help='Show packages used by one sandbox')
    library.add_argument('--json', action='store_true', help='Print structured results')
    listing = sub.add_parser('list', help='List saved sandboxes, container states, and workspace paths')
    listing.add_argument('--json', action='store_true', help='Structured saved inventory')
    listing.add_argument('--updates', action='store_true', help='Show container update eligibility for the installed Factory version')
    new = sub.add_parser('create', help='Validate and save a new sandbox configuration')
    new.add_argument('name')
    new.add_argument('--primary-agent', choices=list(primary_workspace.AGENTS), default='pi',
                     help='Coding agent to open (default: Pi)')
    new.add_argument('--primary-auth', choices=['copy', 'login'], default=primary_workspace.DEFAULT_AUTH,
                     help='Copy the host sign-in (default), or sign in inside the sandbox')
    new.add_argument('--profile', help='Installed profile name or custom folder. Defaults to base, or the source’s applied profile with --reuse-editable-profile.')
    new.add_argument('--workspace')
    new.add_argument('--from-settings', metavar='FILE', help='Create from an exported settings archive')
    new.add_argument('--settings-digest', metavar='SHA256', help='Require the reviewed archive digest with --from-settings')
    new.add_argument('--config', help='Non-secret creation JSON; explicit flags override its values')
    new.add_argument('--secrets-stdin', action='store_true', help='Read creation credentials separately as JSON on stdin')
    new.add_argument('--use-defaults', action='store_true', help='Start from workstation creation defaults')
    new.add_argument('--replace-conflicts', action='store_true', help='Approve deletion of the exact conflicting resources, including private volumes')
    new.add_argument('--json', action='store_true', help='Write the final result as JSON; progress goes to stderr')
    new.add_argument('--creation-token', help=argparse.SUPPRESS)
    new.add_argument('--working-directory', default='.', help='Starting folder relative to the workspace')
    new.add_argument('--folders-file', help='JSON list of additional host folders: source, name, read_only')
    new.add_argument('--reviewed-folders', action='store_true', help=argparse.SUPPRESS)
    new.add_argument('--frozen-inputs', help=argparse.SUPPRESS)
    new.add_argument('--reuse-from', help='Reuse saved provider and skill packages and advisor settings from NAME; other settings use the supplied flags')
    new.add_argument('--reuse-instance', help=argparse.SUPPRESS)
    new.add_argument('--reuse-state-revision', help=argparse.SUPPRESS)
    new.add_argument('--profile-digest', help=argparse.SUPPRESS)
    new.add_argument('--common-digest', help=argparse.SUPPRESS)
    new.add_argument('--reviewed-creation-inputs', help=argparse.SUPPRESS)
    new.add_argument('--reuse-config-revision', help='Require the source sandbox configuration revision when reusing its saved packages')
    new.add_argument('--reuse-editable-profile', action='store_true', help='With --reuse-from, share its editable profile folder. Starts with its applied profile; Apply updates each sandbox separately.')
    new.add_argument('--omit-skill', action='append', default=[], help='Omit an added skill when using --reuse-from or --from-settings')
    new.add_argument('--model-provider', action='append', help='Installed provider name; repeat for multiple sources (default: local)')
    new.add_argument('--providers-file', help='JSON object mapping provider names to non-secret settings')
    new.add_argument('--pi-config',
                     help='Optional Pi agent directory: seed private models/settings/auth; share other resources read-only. Default: fresh private configuration')
    new.add_argument('--network', choices=settings_catalog.NETWORK_VALUES, default='allowlist',
                     help='allowlist limits destinations (default), public-web allows public HTTP and HTTPS via the gateway, unrestricted uses a direct bridge')
    new.add_argument('--subagents', action=argparse.BooleanOptionalAction, default=None,
                     help='Enable or disable standard pi-subagents (defaults to the profile choice)')
    new.add_argument('--knowledge-embedding', choices=['off', 'endpoint'],
                     help='Use keyword search (default: off) or install pi-knowledge with an embedding server')
    new.add_argument('--knowledge-embedding-url', help='OpenAI-compatible embedding API base URL, including its API path')
    new.add_argument('--knowledge-embedding-model', help='Model ID accepted by the embedding server')
    new.add_argument('--browser', action=argparse.BooleanOptionalAction, default=None,
                     help='Enable or disable Betterwright browser tools (default: enabled; preserves an explicit options-file choice)')
    policy = new.add_mutually_exclusive_group()
    policy.add_argument('--allowlist')
    policy.add_argument('--allow-domain', action='append', default=[], metavar='HOST:PORT',
                        help='Allow an exact hostname or IP address and port; repeat as needed')
    new.add_argument('--env-file')
    new.add_argument('--engine', choices=['auto', 'podman', 'docker'], default='auto')
    new.add_argument('--image-source', choices=['prebuilt', 'local'], help='Use tested prebuilt Factory images or build locally with the normal cache')
    new.add_argument('--memory', default=None, help='Optional memory limit, e.g. 8g; default: no explicit limit')
    new.add_argument('--gpu', action='append', default=None, help='Grant one GPU identifier from gpu list; repeat for several. Default: off')
    new.add_argument('--scratch-lifecycle', help='Scratch VM actions allowed without review: all, none or comma-separated actions')
    new.add_argument('--scratch-vm', help='Scratch VM policy as a JSON object')
    new.add_argument('--skill', action='append', default=[], help='Skill library identifier; repeat to select several')
    new.add_argument('--skill-source', help='Additional skill Git repository URL')
    new.add_argument('--skill-path', default='.', help='Skill folder in the additional repository')
    new.add_argument('--advisor', action='append', choices=['codex', 'claude', 'agy'], default=[],
                     help='Add an advisor companion during creation; repeat for multiple advisors, sign in afterwards')
    new.add_argument('--aws-access-file', help='JSON host AWS profile, role, region and sandbox permissions')
    new.add_argument('--connector', action='append', metavar='ID[:OPERATION,...]',
                     help='Grant all requests from an installed HTTPS connector, or list the allowed requests, '
                          'for example build-status:latest,test-results. Repeat for another connector.')
    new.add_argument('--connector-review-file', help=argparse.SUPPRESS)
    new.add_argument('--repositories-file', help='JSON list of GitHub/GitLab repository connections; tokens are supplied separately')
    new.add_argument('--ssh-file', help='JSON SSH destinations and trusted host public keys')
    new.add_argument('--options-file', help='JSON agent, skill and MCP settings')
    new.add_argument('--curlie-list', help=argparse.SUPPRESS)
    new.add_argument('--system-prompt-file', help='JSON file containing a system prompt name and text')
    new.add_argument('--start', action='store_true', help='Build images and start after creation')
    new.add_argument('--local-model-ports', help='Host-loopback model ports, e.g. 8000 or 8000-8003; rootless Podman only')
    hosted_connectors = dict(action=argparse.BooleanOptionalAction, default=None,
                             help='Allow Nous-hosted connectors such as Gmail in Hermes (off by default)')
    image_args = dict(nargs=2, metavar=('PORT', 'MODEL'), help='Use a local image server for Hermes generation and editing')
    new.add_argument('--hermes-images', **image_args)
    new.add_argument('--hermes-hosted-connectors', **hosted_connectors)
    new.add_argument('--hermes-mobile-port', metavar='PORT', help='Enable the signed-in Hermes Mobile gateway on localhost')
    new.add_argument('--editor', choices=('browser', 'cli', 'pi'), help='Client to open: browser or cli (pi is an alias for cli)')
    new.add_argument('--open', action='store_true', help='Open the selected editor after startup; requires --start')
    descriptions = {
        'update-containers': 'Review sandbox updates or update Factory-managed containers across sandboxes',
        'install-system-packages': 'Install Debian packages in a running sandbox',
        'browser-editor': 'Open the browser editor (rootless Podman)',
        'update': 'Apply settings to a saved sandbox',
        'up': 'Resume containers and recover stale runtime or gateway state',
        'delete': 'Remove both containers, private volumes, and saved state; keep the host workspace',
        'configure': 'Check or refresh enabled providers',
        'advisor-import': 'Copy a host sign-in into the advisor container',
        'ssh-generate-key': 'Generate a repository key inside the SSH companion',
        'ssh-public-key': 'Show the unlocked SSH public key',
        'repository-login': 'Save or forget a private token for a configured Git repository',
        'repository-tokens': 'List saved repository tokens or forget one by ID',
    }
    for command in ('update-containers', 'service-data-list', 'service-data-export', 'service-data-restore', 'profile-fork', 'profile-review', 'profile-apply', 'update', 'install-system-packages', 'build', 'up', 'down', 'delete', 'recreate', 'open', 'configure', 'shell', 'pi', 'exec', 'check', 'policy', 'network', 'web-key', 'communication-key', 'advisor-login', 'advisor-import', 'advisor-check', 'primary-login', 'primary-import', 'ssh-import-key', 'ssh-unlock', 'ssh-generate-key', 'ssh-public-key', 'repository-login', 'repository-tokens', 'browser-editor'):
        cmd = sub.add_parser(command, **({'help': descriptions[command]} if command in descriptions else {}))
        if command == 'update-containers':
            cmd.add_argument('name', nargs='?')
            cmd.add_argument('--all', action='store_true', help='Review all sandboxes with --scope factory')
            cmd.add_argument('--scope', choices=('sandbox', 'factory'), help='Use factory to leave workspaces and profile services unchanged')
            cmd.add_argument('--exclude', action='append', default=[], metavar='NAME', help='Omit a reviewed sandbox when applying --all (repeatable)')
        else:
            cmd.add_argument('name')
        if command == 'delete':
            cmd.add_argument('--preserve-activity', action='store_true',
                             help='Save retained lifecycle, network and permission history before deletion')
            cmd.add_argument('--scratch-revision', help=argparse.SUPPRESS)
        if command in ('build', 'recreate'):
            cmd.add_argument('--image-source', choices=['prebuilt', 'local'], help='Override image setup for this build only')
        if command in ('update-containers', 'update', 'recreate', 'install-system-packages', 'profile-fork', 'profile-apply', 'service-data-export', 'service-data-restore'):
            cmd.add_argument('--apply-gate', type=Path, help=argparse.SUPPRESS)
            cmd.add_argument('--json', action='store_true', help='Write the final result as JSON; progress goes to stderr')
        if command in ('service-data-export', 'service-data-restore'):
            cmd.add_argument('--saved', required=True, help='Saved service data ID from service-data-list')
        if command == 'service-data-export':
            cmd.add_argument('--volume', required=True, help='Declared data volume key')
            cmd.add_argument('--output', required=True, type=Path, help='New archive file on this computer')
        if command == 'service-data-restore':
            cmd.add_argument('--service', required=True, help='Service whose data will be replaced')
        if command in ('profile-fork', 'profile-apply'):
            cmd.add_argument('--settings-revision', help='Require the sandbox settings recorded at review')
        if command == 'profile-fork':
            cmd.add_argument('--directory', required=True, help='New or empty host folder outside the project')
        if command == 'profile-review':
            cmd.add_argument('--output', type=Path, help='Write the structured review to this JSON file')
        if command == 'update-containers':
            cmd.add_argument('--preview', action='store_true', help='Show available container updates without changing anything')
            cmd.add_argument('--revision', help='Apply the exact plan returned by --preview or inspect --section updates')
        if command == 'profile-apply':
            cmd.add_argument('--revision', required=True, help='Frozen revision returned by profile-review')
        if command == 'install-system-packages':
            cmd.add_argument('packages', nargs='+', help='Debian package names')
            cmd.add_argument('--preview', action='store_true', help='Review package names and installation effects without installing')
            cmd.add_argument('--revision', help='Install only if settings match the reviewed revision')
        if command == 'browser-editor':
            cmd.add_argument('--archive', help='Use a downloaded copy of the pinned code-server archive')
            cmd.add_argument('--background', action='store_true', help='Keep the editor running after this command exits')
            cmd.add_argument('--no-open', action='store_true', help='Print the address without opening a browser tab')
            cmd.add_argument('--stop', action='store_true', help='Stop only the browser editor')
        if command == 'open':
            cmd.add_argument('--editor', choices=('browser', 'cli', 'pi'), help='Open with browser or the selected agent’s cli')
        if command == 'repository-login':
            cmd.add_argument('url', help='Configured HTTPS project URL')
            token = cmd.add_mutually_exclusive_group()
            token.add_argument('--token-stdin', action='store_true', help='Read the token from stdin instead of a masked prompt')
            token.add_argument('--forget', action='store_true', help='Forget this sandbox’s token for the project')
        if command == 'repository-tokens':
            cmd.add_argument('--forget', metavar='ID', help='Forget a saved token, including a removed repository')
        if command == 'ssh-import-key':
            cmd.add_argument('--key-file', required=True)
        if command in ('ssh-import-key', 'ssh-unlock'):
            cmd.add_argument('--duration', default=sandbox_ssh.DEFAULT_UNLOCK_DURATION,
                             help='How long to unlock the key, e.g. 8h or 2d (default: 8h)')
        if command in ('advisor-login', 'advisor-import'):
            cmd.add_argument('provider', choices=['codex', 'claude', 'agy'])
        if command == 'communication-key':
            cmd.add_argument('--keys-stdin', action='store_true', help=argparse.SUPPRESS)
            cmd.add_argument('--token', action='append', choices=['botToken', 'userToken'], help='Prompt only for this Slack token; repeat for both')
            cmd.add_argument('--clear-token', action='append', choices=['botToken', 'userToken'], default=[], help='Remove this Slack token')
            cmd.add_argument('--status', action='store_true', help='Show Slack token status')
        if command == 'web-key':
            cmd.add_argument('--provider', choices=list(web_access.SERVICES))
            cmd.add_argument('--keys-stdin', action='store_true', help=argparse.SUPPRESS)
            cmd.add_argument('--export-keys', action='store_true', help=argparse.SUPPRESS)
            cmd.add_argument('--bindings', action='store_true', help=argparse.SUPPRESS)
            cmd.add_argument('--expected-endpoints', help=argparse.SUPPRESS)
            cmd.add_argument('--status', action='store_true', help='Show saved-key status without revealing keys')
            cmd.add_argument('--key-stdin', action='store_true', help='Read a key from stdin instead of a masked prompt')
            cmd.add_argument('--prompt-provider', action='append', choices=list(web_access.SERVICES), default=[], help='Prompt for this configured provider; repeat for several keys')
            cmd.add_argument('--clear-provider', action='append', choices=list(web_access.SERVICES), default=[], help='Remove this provider key')
        if command == 'network':
            cmd.add_argument('--allowlist', required=True, help='Allowlist file, or - to read rules from stdin')
            cmd.add_argument('--website-groups', nargs='*', choices=list(network_groups.catalog()), default=None)
            cmd.add_argument('--curlie-list', help='Use this downloaded Curlie list revision')
        if command == 'configure':
            cmd.add_argument('--preview', action='store_true', help='Read-only model discovery')
            cmd.add_argument('--provider', help='Configure one selected provider')
            cmd.add_argument('--key', action='store_true', help='Request a credential at a masked terminal prompt')
            cmd.add_argument('--key-stdin', action='store_true', help='Read a credential from stdin')
            cmd.add_argument('--status', action='store_true', help='Read provider status')
        if command == 'update':
            choice = cmd.add_mutually_exclusive_group(required=True)
            choice.add_argument('--settings-file', help='JSON object with editable saved settings; use - for stdin')
            choice.add_argument('--hermes-images', **image_args)
            choice.add_argument('--no-hermes-images', action='store_true', help='Turn off Factory-managed image generation')
            choice.add_argument('--hermes-hosted-connectors', **hosted_connectors)
            cmd.add_argument('--preview', action='store_true', help='Inspect requested settings and runtime effects without applying them')
            cmd.add_argument('--revision', help='Apply only if settings still match the revision returned by --preview')
        if command in ('exec', 'pi'):
            cmd.add_argument('args', nargs=argparse.REMAINDER)
        if command == 'check':
            cmd.add_argument('--allowed-url', required=True)
        if command == 'policy':
            cmd.add_argument('--network', choices=settings_catalog.NETWORK_VALUES, default='allowlist')
            cmd.add_argument('--allowlist')
        if command == 'recreate':
            cmd.add_argument('--profile', help='Select and build a new profile before replacing containers')
            cmd.add_argument('--browser', action=argparse.BooleanOptionalAction, default=None,
                             help='Enable or disable Betterwright; omitted preserves the saved choice')
            cmd.add_argument('--subagents', action=argparse.BooleanOptionalAction, default=None,
                             help='Enable or disable optional subagent orchestration; omitted preserves the saved choice')
    from . import cli_lifecycle, cli_management
    cli_lifecycle.register(sub)
    cli_management.register(sub)
    from . import cli_scratch
    cli_scratch.register(sub)
    from . import cli_models
    cli_models.register(sub)
    args = parser.parse_args()
    if args.web_ui:
        if args.command is not None:
            parser.error('--web-ui opens the manager without a subcommand. Use web for its port and status options.')
        args.command, args.web_action, args.port, args.no_browser = 'web', 'open', 0, False
    elif args.command is None:
        args.command = 'tui'
    if getattr(args, 'editor', None) == 'cli':
        args.editor = 'pi'
    from .cli_support import supplied_options
    args._supplied = supplied_options(parser, args, sys.argv[1:])
    if args.command == 'update-containers':
        if args.preview and args.revision:
            parser.error('Choose --preview or apply a reviewed --revision.')
        if args.all:
            if args.name or args.scope != 'factory' or args.apply_gate or (args.preview and args.exclude):
                parser.error('Use update-containers --all --scope factory with --preview or --revision ID [--exclude NAME].')
            if not (args.preview or args.revision):
                parser.error('Review with --preview before applying --revision ID.')
            from . import container_batch
            return container_batch.cli(args)
        if not args.name or args.exclude:
            parser.error('Choose a sandbox name or use --all --scope factory. Only batch apply accepts --exclude.')
    if hasattr(args, 'name') and not SANDBOX_NAME.fullmatch(args.name):
        parser.error(SANDBOX_NAME_ERROR)

    if startup_notice and args.command != 'tui':
        print(startup_notice, file=sys.stderr)
    if args.command == 'diagnose':
        from contextlib import redirect_stdout
        service = cli_lifecycle.operations.Service(host_platform.resolve_path(args.state_dir))
        try:
            with redirect_stdout(sys.stderr):
                result = service.diagnose(args.name, repair=args.repair)
            if args.json:
                print(json.dumps(result))
            else:
                for line in result['checks']:
                    print('OK ·', line)
                for issue in result['issues']:
                    print('Check ·', issue)
                if result['repair']:
                    print(f'Run {COMMAND} diagnose {args.name} --repair to restore connections.')
            if result['issues']:
                raise SystemExit(1)
        finally:
            service.close()
        return
    if args.command == 'doctor':
        issues = host_platform.setup_issues()
        if not issues:
            print('Factory setup is ready.')
            return
        print(issues[0])
        print('https://github.com/kyuz0/ai-sandbox-factory/blob/main/docs/platforms.md#' + host_platform.setup_platform())
        raise SystemExit(1)
    if hasattr(args, 'cli_handler'):
        return args.cli_handler(args)
    if args.command == 'web':
        from . import manager
        root = host_platform.resolve_path(args.state_dir)
        if not 0 <= args.port <= 65535:
            parser.error('Web port must be between 0 and 65535; use 0 for automatic selection.')
        if args.web_action == 'open':
            url = manager.open_for_cli(root, args.port, no_browser=args.no_browser)
            print(url, flush=True)
            if not args.no_browser:
                # The desktop opener must never consume the terminal's one-use link.
                host_platform.open_url(manager.control(root, 'pair')['url'])
        else:
            print(json.dumps(manager.stop(root) if args.web_action == 'stop' else manager.control(root, args.web_action)))
        return
    if args.command == 'create':
        if not SANDBOX_NAME.fullmatch(args.name):
            parser.error(SANDBOX_NAME_ERROR)
        if args.settings_digest and not args.from_settings:
            parser.error('--settings-digest requires --from-settings FILE')
        if args.creation_token and args.from_settings:
            parser.error('--creation-token is an internal worker input and cannot be combined with --from-settings')
        if args.creation_token and args.start:
            parser.error('--creation-token is an internal worker input and cannot be combined with --start')
        if not args.workspace and not args.config and not args.use_defaults:
            parser.error('--workspace is required, or supply workspace in --config')
        if args.open and not args.start:
            parser.error('--open requires --start')
        if args.secrets_stdin and not args.start:
            parser.error('--secrets-stdin requires --start so credentials can reach their companion')
        if args.replace_conflicts and not args.start:
            parser.error('--replace-conflicts requires --start')
        if not args.creation_token and (args.start or args.config or args.use_defaults or args.json
                                        or args.from_settings or args.hermes_mobile_port is not None
                                        or args.hermes_images or args.hermes_hosted_connectors is not None):
            with cli_lifecycle.creation_draft(args) as draft:
                if args.start:
                    return cli_lifecycle.start_creation(args, draft)
                if args.from_settings:
                    from . import settings_transfer
                    settings_transfer.check_start(draft, args.from_settings, starting=False)
                manager = cli_lifecycle.operations.Service(host_platform.resolve_path(args.state_dir))
                with operation_locks.sandbox(args.name, 'create'):
                    if args.json:
                        from contextlib import redirect_stdout
                        with redirect_stdout(sys.stderr):
                            manager.save_configuration(draft, lambda line: print(line, file=sys.stderr))
                        print(json.dumps({'name': args.name, 'status': 'configured'}))
                    else:
                        manager.save_configuration(draft, print)
                return
    if args.command == 'install-system-packages' and args.preview:
        from . import settings_plan
        state = host_platform.resolve_path(args.state_dir) / args.name
        with operation_locks.sandbox(args.name, 'review package installation for'):
            from .cli_support import emit
            cli_lifecycle.operations.Service(state.parent).config(args.name)
            emit(args, {**system_packages.preview(args.packages), 'revision': settings_plan.revision(state)})
        return
    if args.command == 'update' and args.preview:
        from .cli_support import emit
        manager = cli_lifecycle.operations.Service(host_platform.resolve_path(args.state_dir))
        return emit(args, manager.preview_settings(args.name, cli_lifecycle.update_input(args)))
    if args.command == 'update-containers' and args.preview:
        from . import container_updates
        from .cli_support import emit
        manager = cli_lifecycle.operations.Service(host_platform.resolve_path(args.state_dir))
        return emit(args, container_updates.plan(manager.config(args.name), manager.state / args.name, scope=args.scope or 'sandbox'))
    if args.command == 'update-containers' and not args.revision:
        parser.error('update-containers requires --revision from --preview or inspect --section updates. Review the plan before applying it.')
    if args.command in cli_lifecycle.GATED and args.apply_gate is None:
        return cli_lifecycle.supervise(args)
    if args.command == 'connector-login':
        if args.from_settings:
            from . import settings_archive, settings_transfer
            with settings_archive.open_settings(host_platform.resolve_path(args.from_settings)) as opened:
                settings_transfer.inspect(opened)
                manifests = opened.inputs['connector_manifests']
                if args.connector_id not in manifests:
                    raise ValueError(f'Settings archive {args.from_settings} does not contain connector {args.connector_id!r}. Inspect the archive and choose one of its connectors.')
                connector_settings.login(args.connector_id, plugin=connectors._parse(manifests[args.connector_id], args.connector_id))
        elif hasattr(args, 'name'):
            root = host_platform.resolve_path(args.state_dir)
            with operation_locks.sandbox(args.name, 'read connector settings from'):
                config = cli_lifecycle.operations.Service(root).config(args.name)
                if args.connector_id not in connectors.validate_ids(config.get('connector_ids', [])):
                    raise ValueError(f'Sandbox {args.name!r} has no saved grant for connector {args.connector_id!r}. '
                                     'Choose a connected service in Settings → Connectors.')
                plugin = connectors.saved({'connector_ids': [args.connector_id]}, root / args.name)[0]
            connector_settings.login(args.connector_id, plugin=plugin)
        else:
            connector_settings.login(args.connector_id)
        return
    if args.command in ('profile', 'provider'):
        try:
            package_command(args)
        except subprocess.CalledProcessError as error:
            raise SystemExit(f'Error: Git exited with status {error.returncode}. See the Git message above. '
                             'Check the saved repository access and revision.') from None
        except (OSError, ValueError) as error:
            raise SystemExit(f'Error: {error}') from None
        return
    if args.command == 'tui':
        from .sandbox_tui import launch
        state_root = host_platform.resolve_path(args.state_dir)
        launch(state_root, startup_notice=startup_notice) if startup_notice else launch(state_root)
        return
    if args.command == 'library-updates':
        from . import library_updates
        try:
            library_updates.cli(host_platform.resolve_path(args.state_dir), args)
        except (ValueError, OSError) as error:
            raise SystemExit(f'Error: {error}') from None
        return
    if args.command == 'list':
        listing_options = {}
        if args.json:
            listing_options['structured'] = True
        if args.updates:
            listing_options['updates'] = True
        list_sandboxes(host_platform.resolve_path(args.state_dir), **listing_options)
        return
    if args.command == 'profiles':
        for name,description in registry.choices('profile').items(): print(f'{name}: {description}')
        return
    if not SANDBOX_NAME.fullmatch(args.name):
        parser.error(SANDBOX_NAME_ERROR)
    state = host_platform.resolve_path(args.state_dir) / args.name
    if args.command in LIFECYCLE_COMMANDS:
        try:
            with operation_locks.sandbox(args.name, args.command):
                sandbox_command(args, state, parser)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            if not args.command.startswith(('profile-', 'service-data-')):
                raise
            parser.exit(1, f'Error: {error}\n')
        if args.command == 'create' and args.open:
            open_selected(json.loads((state / 'config.json').read_text()), state)
        return
    if args.command in ('advisor-import', 'advisor-login') or (args.command == 'communication-key' and not args.status):
        with operation_locks.sandbox(args.name, args.command):
            return sandbox_command(args, state, parser)
    if args.command == 'web-key' and not (args.status or args.export_keys):
        with operation_locks.sandbox(args.name, 'update web search'), runtime_context.applied(state):
            return sandbox_command(args, state, parser)
    return sandbox_command(args, state, parser)


def sandbox_command(args, state, parser):
    if args.command == 'create':
        if args.open and not args.start:
            parser.error('--open requires --start')
        create(args, state)
        if args.start:
            config = json.loads((state / 'config.json').read_text())
            build(config, state)
            activity.save_config(state, config)
            up(config, state)
            if not args.open and (config.get('local_model_ports') or config.get('model_providers')):
                initialize_models(config, state)
        return
    if args.command == 'delete':
        from . import creation
        # The lifecycle lock must cover the comparison and every deletion path.
        revision = getattr(args, 'scratch_revision', None)
        if revision is not None:
            from . import manager_scratch
            manager_scratch.check(state, {'scratch_revision': None if revision == 'absent' else revision})
        reservation = creation.saved_reservation(state)
        if args.preserve_activity and (not (state / 'config.json').exists()
                                       or reservation and not os.path.lexists(state / creation.READY)):
            raise ValueError('Incomplete creations have no activity to preserve.')
        if reservation and not os.path.lexists(state / creation.READY):
            creation.remove_partial_state(state, reservation)
            print(f'Deleted incomplete creation state for {state.name}. You can create it again.')
            return
        if not (state / 'config.json').exists():
            delete_incomplete(state)
            return
    config = json.loads((state / 'config.json').read_text())
    if args.command in LIFECYCLE_COMMANDS:
        config = recover_profile(config, state)
    if args.command == 'update-containers':
        from . import container_updates, container_update_apply
        reviewed = container_updates.plan(config, state, scope=getattr(args, 'scope', None) or 'sandbox')
        if reviewed['status'] != 'available':
            raise ValueError(reviewed.get('reason') or f'No container update is available for {config["name"]!r}.')
        if reviewed.get('revision') != args.revision:
            raise ValueError('The container update plan changed. Run update-containers --preview again, then apply its new revision.')
        return container_update_apply.apply(config, state, reviewed, apply_gate=args.apply_gate)
    if args.command == 'service-data-list':
        print(json.dumps(service_data.entries(config), indent=2))
        return
    if args.command in ('service-data-export', 'service-data-restore'):
        try:
            if args.command == 'service-data-export':
                path = service_data.export(config, state, args.saved, args.volume, args.output, gate=args.apply_gate)
                print(f'Service data exported to {path}. Saved volumes and running services were unchanged.', flush=True)
                return
            service_data.restore(config, state, args.saved, args.service, gate=args.apply_gate)
            print(f'Service data restored to {args.service}. Find its previous data in Settings → Container profile → Saved service data…', flush=True)
            return
        except updating.UpdateCancelled:
            print('Service data operation cancelled. Existing service data was kept.', flush=True)
            return
    if args.command in ('profile-fork', 'profile-apply') and args.settings_revision:
        from . import settings_plan
        settings_plan.check(state, args.settings_revision)
    if args.command == 'profile-fork':
        return profile_edit.fork(config, state, args.directory, args.apply_gate)
    if args.command == 'profile-review':
        reviewed = profile_edit.review(config, state)
        if args.output:
            write_json(args.output, reviewed)
        else:
            print(json.dumps(reviewed, indent=2))
        return
    if args.command == 'profile-apply':
        try:
            return profile_edit.apply(config, state, args.revision, args.apply_gate)
        except updating.UpdateCancelled:
            print('Profile preparation cancelled. The previous sandbox is unchanged.', flush=True)
            return
    native = not primary_workspace.uses_inference(primary_workspace.agent(config))
    if native and args.command in ('configure', 'web-key', 'communication-key', 'advisor-login', 'advisor-import', 'advisor-check'):
        raise ValueError('This command applies to Pi sandboxes. Use open to launch the selected coding agent.')
    if native and args.command == 'pi':
        open_selected(config, state, 'pi')
        return
    if args.command == 'build':
        if not config.get('common'):
            config['common'] = snapshot_profile(common_profile(), state)
            activity.save_config(state, config)
        with image_sources.override(args.image_source):
            build(config, state)
        activity.save_config(state, config)
    elif args.command == 'repository-login':
        repository_access.login(config, state, args.url, forget=args.forget,
                                token=sys.stdin.read().rstrip('\r\n') if args.token_stdin else None)
    elif args.command == 'repository-tokens':
        payload = ({'operation': 'forget-token', 'repository': args.forget} if args.forget else {'operation': 'metadata'})
        print(json.dumps(repository_access.private_operation(config, state, payload), indent=2))
    elif args.command == 'ssh-import-key':
        sandbox_ssh.import_key(config, state, args.key_file, args.duration)
        activity.record(state, 'edited')
    elif args.command in ('ssh-generate-key', 'ssh-public-key'):
        print(sandbox_ssh.repository_key(config, state, generate=args.command == 'ssh-generate-key'))
    elif args.command == 'ssh-unlock':
        sandbox_ssh.unlock(config, state, args.duration)
    elif args.command == 'advisor-check':
        sandbox_advisors.check(config, state)
    elif args.command == 'advisor-import':
        from .advisor_credentials import import_from_host, LABELS
        import_from_host(config, state, args.provider)
        activity.record(state, 'edited')
        print(f'{LABELS[args.provider]} host sign-in copied into the advisor container.')
    elif args.command == 'advisor-login':
        sandbox_advisors.login(config, state, args.provider)
    elif args.command in ('primary-login', 'primary-import'):
        from . import primary_agents
        if not native:
            raise ValueError('This sandbox uses Pi. Configure model connections in Settings.')
        up(config, state, prepare_sign_in=False)
        if args.command == 'primary-login':
            primary_agents.login(config, state)
            config['primary_auth'] = 'login'
        else:
            primary_agents.copy_host(config, state)
            (state / 'primary-sign-in-copied').touch(mode=0o600)
            config['primary_auth'] = 'copy'
        activity.save_config(state, config)
    elif args.command == 'up':
        up(config, state)
        start_mobile(config, state)
    elif args.command == 'down':
        from . import browser_shell
        scratch.parent_stop(config, state)
        browser_shell.stop(state)
        if down(config):
            activity.lifecycle(state, 'stopped')
    elif args.command == 'delete':
        delete(config, state, preserve_activity=args.preserve_activity)
    elif args.command == 'update':
        from . import cli_lifecycle
        apply_settings(config, state, cli_lifecycle.update_input(args), apply_gate=args.apply_gate, revision=args.revision)
    elif args.command == 'install-system-packages':
        try:
            from . import settings_plan
            settings_plan.check(state, args.revision)
            system_packages.install(config, args.packages, args.apply_gate, state=state)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise SystemExit(f'Error: {error}') from None
    elif args.command == 'recreate':
        from .job_progress import Progress
        original = json.loads(json.dumps(config))
        if native and args.subagents is not None:
            raise ValueError('Pi subagent settings apply to Pi sandboxes.')
        refresh_sources = (args.profile or args.subagents is not None or args.browser is not None
                           or (args.image_source is None and
                               frozen_inputs.saved_profile_only(config)))
        building = refresh_sources or args.image_source is not None
        labels = (['Prepare sandbox sources'] if refresh_sources else []) + (['Prepare sandbox images'] if building else []) + ['Replace main agent sandbox']
        progress = Progress(labels)
        if args.subagents is not None:
            config['subagents'] = args.subagents
        if args.browser is not None:
            config['options'] = options({**config.get('options', {}), 'browser': args.browser})
        if refresh_sources:
            with progress.stage('Prepare sandbox sources'):
                profile = config.get('profile')
                if args.profile or not profile:
                    profile = snapshot_profile(load_profile(args.profile) if args.profile else selected_profile(config), state)
                if not profile_spec.compatible(profile, primary_workspace.agent(config)):
                    raise ValueError(f'Profile {profile["name"]!r} does not support the selected coding agent.')
                updated = dict(config, profile=profile, common=snapshot_profile(common_profile(), state))
                if 'model_providers' in config:
                    updated['model_providers'] = model_providers.prepare({p['name']:p['settings'] for p in config['model_providers']}, state, saved=config['model_providers'], refresh=True)
                config = updated
        profile_services.validate_update(original, config)
        with image_sources.override(args.image_source), image_graph(config):
            if building:
                with progress.stage('Prepare sandbox images'):
                    build(config, state)
            if not updating.begin_apply(args.apply_gate):
                return
            from . import profile_replacement
            with progress.stage('Replace main agent sandbox'):
                print('Replacing the main agent sandbox; saved workspace and home are preserved.', flush=True)
                profile_replacement.apply(original, config, state)
        activity.lifecycle(state, 'rebuilt')
    elif args.command == 'browser-editor':
        from . import browser_editor, browser_shell
        if not args.stop and not args.background:
            browser_shell.open_editor(config, state, args.archive, args.background, not args.no_open)
        else:
            with operation_locks.sandbox(args.name, 'change the browser editor for'):
                config = recover_profile(config, state)
                if args.stop:
                    browser_shell.stop(state)
                    browser_editor.stop(state)
                else:
                    browser_shell.open_editor(config, state, args.archive, args.background, not args.no_open)
    elif args.command == 'open':
        open_selected(config, state, args.editor)
    elif args.command == 'configure':
        if 'model_providers' not in config:
            configure_models(config, state, preview=args.preview)
        else:
            if (args.key or args.key_stdin) and not args.provider:parser.error('Choose --provider when supplying a credential')
            secret=None
            if args.key or args.key_stdin:
                from .cli_support import read_secret
                secret = read_secret(args.key_stdin, 'Provider key').strip()
            up(config,state)
            action = 'status' if args.status else 'preview' if args.preview else 'refresh'
            try:
                model_providers.configure(config, state, action, args.provider, secret)
            except ValueError as error:
                raise SystemExit(f'Error: {error}') from None
    elif args.command == 'communication-key':
        current = inspect(config, names(config)[0])
        if not current or not current['State']['Running']:
            raise ValueError('Start this sandbox before configuring Slack credentials')
        command = [config['engine'], 'exec', '-i', names(config)[0], 'python3',
                   '/usr/local/lib/sandbox-communications.py']
        if args.status:
            payload = None
        elif args.keys_stdin:
            payload = sys.stdin.read()
        else:
            from .cli_support import read_secret
            cleared = args.clear_token
            if set(cleared) & set(args.token or []):
                raise ValueError('Choose either --token or --clear-token for each Slack token.')
            changes = {field: '' for field in cleared}
            for field, label in [('botToken', 'Slack bot token'), ('userToken', 'Slack user token for search')]:
                if (args.token is not None or cleared) and field not in (args.token or []):
                    continue
                value = read_secret(False, label + ' (empty keeps saved, - removes)').strip()
                if value:
                    changes[field] = '' if value == '-' else value
            payload = json.dumps(changes)
        result = subprocess.run(command + (['--status'] if args.status else []),
                                **({'input':payload} if payload is not None else {'stdin':subprocess.DEVNULL}),
                                text=True, capture_output=True)
        if result.returncode:
            detail = model_providers.diagnostic(result.stderr or result.stdout)
            if payload:
                for key in json.loads(payload).values():
                    detail = model_providers.diagnostic(detail, key)
            raise ValueError(f'Slack credential command in {names(config)[0]} exited with status {result.returncode}: '
                             + (detail or 'No diagnostic output was returned.'))
        if not args.status:
            activity.record(state, 'edited')
        print(result.stdout.strip() if args.status else 'Slack credentials saved.')
    elif args.command == 'web-key':
        current = inspect(config, names(config)[0])
        if not current or not current['State']['Running']:
            raise ValueError('Start this sandbox before setting its search API key')
        selected = options(config.get('options'))
        search = selected['web_access']
        hermes = primary_workspace.agent(config) == 'hermes'
        if hermes:
            helper = (ROOT / 'containers/hermes/search-keys.mjs').read_text()
            command = [config['engine'], 'exec', '-i', inference.names(config)[0],
                       'node', '--input-type=module', '-e', helper, '--', json.dumps(list(search['providers']))]
        else:
            command = [config['engine'], 'exec', '-i', names(config)[0], 'python3',
                       '/usr/local/lib/sandbox-web-access.py']
        if args.bindings or args.expected_endpoints is not None:
            probe = subprocess.run(command + ['--describe-bindings'], stdin=subprocess.DEVNULL, text=True, capture_output=True)
            if probe.returncode:
                raise ValueError(f'Cannot verify Web Search endpoints in {names(config)[0]} (exit {probe.returncode}): '
                                 + model_providers.diagnostic(probe.stderr or probe.stdout))
            try:
                binding = json.loads(probe.stdout)
            except ValueError:
                binding = None
            if (not isinstance(binding, dict) or binding.get('version') != 1
                    or binding.get('expected_endpoints') is not True or not isinstance(binding.get('providers'), dict)):
                raise ValueError(f'The Web Search helper in {names(config)[0]} cannot verify reviewed endpoints. '
                                 'Apply Container updates in Factory before changing keys in a combined settings review. No keys were sent.')
            if args.bindings:
                print(json.dumps(binding))
                return
            try:
                expected = json.loads(args.expected_endpoints)
            except ValueError as error:
                raise ValueError(f'Cannot read reviewed Web Search endpoints: {error}. Supply a JSON object mapping provider names to endpoints.') from None
            if not isinstance(expected, dict) or any(not isinstance(name, str) or not isinstance(endpoint, str) for name, endpoint in expected.items()):
                raise ValueError('Reviewed Web Search endpoints must map provider names to endpoint strings.')
            for name, endpoint in expected.items():
                if binding['providers'].get(name) != endpoint:
                    raise ValueError(f'Cannot send a key for Web Search provider {name!r}: its running endpoint differs from the reviewed endpoint. Review Web Search again. No keys were sent.')
            if not hermes:  # Hermes search origins are fixed in the companion.
                command += ['--expected-endpoints', json.dumps(expected)]
        changed = {}
        def credential_diagnostic(result):
            # Even a truncated export on stdout can contain private keys.
            detail = result.stderr or ('' if args.export_keys else result.stdout)
            for key in sorted(changed.values(), key=len, reverse=True):
                detail = model_providers.diagnostic(detail, key)
            return model_providers.diagnostic(detail)

        if args.status or args.export_keys:
            result = subprocess.run(command + ['--export-keys' if args.export_keys else '--status'],
                                    stdin=subprocess.DEVNULL, text=True, capture_output=True)
        else:
            if args.keys_stdin:
                try:
                    changed = json.load(sys.stdin)
                except json.JSONDecodeError as error:
                    raise ValueError(f'Cannot read Web Search keys from stdin: invalid JSON at line {error.lineno}, '
                                     f'column {error.colno}: {error.msg}. Supply a JSON object mapping provider names to API key strings.') from None
                if not isinstance(changed, dict) or any(not isinstance(key, str) for key in changed.values()):
                    raise ValueError('Web Search keys on stdin must be a JSON object mapping provider names to API key strings.')
            elif args.prompt_provider or args.clear_provider:
                requested = set(args.prompt_provider) | set(args.clear_provider)
                if requested - set(search['providers']) or 'searxng' in requested:
                    raise ValueError('Select configured API-key search providers for --prompt-provider and --clear-provider.')
                if args.provider or args.key_stdin or set(args.prompt_provider) & set(args.clear_provider):
                    raise ValueError('Use the batch prompt/clear options separately from --provider and --key-stdin; choose one action for each provider.')
                from .cli_support import prompt_secret
                changed = {provider: '' for provider in args.clear_provider}
                for provider in args.prompt_provider:
                    changed[provider] = prompt_secret(provider + ' Web Search API key').strip()
            else:
                provider = args.provider or (search['mode'] if search['mode'] != 'auto' else
                    next(iter(search['providers'])) if len(search['providers']) == 1 else None)
                if provider not in search['providers'] or provider == 'searxng':
                    raise ValueError('Choose a configured search provider with --provider')
                from .cli_support import read_secret
                key = read_secret(args.key_stdin, 'Search API key (empty removes saved key)')
                changed = {provider: key.strip()}
            if hermes:
                with inference.credential_lock(config, state) as child:
                    result = subprocess.run(command + ['--keys-stdin'], input=json.dumps(changed),
                                            text=True, capture_output=True, **child)
            else:
                result = subprocess.run(command + ['--keys-stdin'], input=json.dumps(changed), text=True, capture_output=True)
        if result.returncode:
            raise ValueError(f'Web Search credential command in {names(config)[0]} exited with status {result.returncode}: '
                             + (credential_diagnostic(result) or 'No diagnostic output was returned.'))
        try:
            statuses = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise ValueError(f'Web Search credential command in {names(config)[0]} returned invalid JSON '
                             f'at line {error.lineno}, column {error.colno}: {error.msg}. '
                             + credential_diagnostic(result) + ' Check the private key store and retry.') from None
        if args.status or args.export_keys:
            print(json.dumps(statuses))
        else:
            selected['web_access'] = web_access.update_key_status(search, statuses, changed)
            updated = dict(config, options=selected)
            if network_mode(config) != 'unrestricted':
                update_network(updated, state, (state / 'allowlist.txt').read_text(), refresh_categories=False)
            else:
                activity.save_config(state, updated)
            if hermes and inference.routes(config) != inference.routes(updated):
                inference.up(updated, state)
            prepare_options(updated, state)
            if hermes:
                activity.record(state, 'edited')
                print('Search keys updated. Reopen Hermes to reload the provider.')
                return
            result = subprocess.run(command, stdin=subprocess.DEVNULL, text=True, capture_output=True)
            if result.returncode:
                raise ValueError(f'Web Search key saved, but configuration refresh in {names(config)[0]} '
                                 f'exited with status {result.returncode}: '
                                 + credential_diagnostic(result))
            activity.record(state, 'edited')
            print('Search keys updated. Reload an open Pi or FrostPi session.')
    elif args.command == 'network':
        text = sys.stdin.read() if args.allowlist == '-' else host_platform.local_path(args.allowlist).read_text()
        update_network(config, state, text, args.website_groups,
                       curlie_revision=args.curlie_list)
    elif args.command == 'policy':
        if args.network == 'allowlist' and not args.allowlist:
            parser.error('--allowlist is required for allowlist networking')
        text = destination_text(args.network, args.allowlist)
        if args.network == 'public-web':
            # Use the same rule restoration as Settings, including selected model ports.
            from . import settings_plan
            changes = {'network': args.network}
            if args.allowlist:
                changes['allowlist'] = text
            normalized = settings_plan.normalize(config, state, changes)
            text = normalized.get('allowlist', (state / 'allowlist.txt').read_text())
        rules = parse_rules(text)
        if args.network == 'allowlist' and config.get('pi_config'):
            validate_models(Path(config['pi_config']), rules, strict=False)
        updated = dict(config, network=args.network)
        profile_services.validate(updated)
        from . import profile_replacement
        profile_replacement.apply(config, updated, state, text=text)
    else:
        # Resolve an interrupted replacement before a new shell/check attaches;
        # the interactive command itself must not retain the lifecycle lock.
        with operation_locks.sandbox(args.name, 'connect to'):
            config = recover_profile(config, state)
        dev = names(config)[0]
        if args.command == 'check':
            source = (ROOT / 'checks/check_inside.py').read_text()
            run([config['engine'], 'exec', '-i', dev, 'python3', '-', args.allowed_url, network_mode(config)], input=source)
            if options(config.get('options'))['browser']:
                run([config['engine'], 'exec', dev, 'node', '/opt/betterwright/check.mjs', args.allowed_url])
        else:
            command = ['bash'] if args.command == 'shell' else getattr(args, 'args', [])
            if command[:1] == ['--']:
                command = command[1:]
            if args.command == 'pi':
                with operation_locks.sandbox(args.name, 'start Pi in'):
                    config = recover_profile(config, state)
                    up(config, state)
                    if config.get('local_model_ports') or config.get('model_providers'):
                        initialize_models(config, state)
                command = [primary_workspace.agent(config) if primary_workspace.uses_inference(primary_workspace.agent(config)) else 'pi'] + command
            if not command:
                parser.error('exec requires a command after the sandbox name')
            tty = ['-it'] if sys.stdin.isatty() else ['-i']
            run([config['engine'], 'exec', '--workdir', folders.container_cwd(config)] + tty + [dev] + command)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('Interrupted.', file=sys.stderr)
        sys.exit(130)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        sys.exit(1)

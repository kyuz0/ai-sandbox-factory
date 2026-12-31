"""Install selected model packages and run their adapters inside the development container."""

import json
from pathlib import Path
import shutil
import secrets
import tempfile
from subprocess import PIPE
from urllib.parse import quote
from . import registry
from .settings_catalog import LOCAL_MODELS_PATH, MODEL_PROVIDERS_PATH


def selections(config):
    return config.get("model_providers", [])


def sources(config):
    """The configured catalogues and self-managed adapters visible to both managers."""
    from . import hosted_models, primary_workspace, provider_credentials
    if not primary_workspace.uses_inference(primary_workspace.agent(config)):
        raise ValueError('Factory model selection applies to Pi, Hermes and OpenCode sandboxes. Use the selected coding agent’s model controls for this sandbox.')
    result = []
    if config.get('local_model_ports'):
        result.append({'id': 'local', 'kind': 'local', 'provider': '', 'label': 'Host-local servers',
                       'ports': config['local_model_ports']})
    for name, value in config.get('hosted_connections', {}).items():
        if name in hosted_models.PROVIDERS:
            try:
                public = hosted_models.connection({'provider': name, **{key: value[key] for key in ('endpoint', 'region', 'method') if key in value}})
            except ValueError as error:
                raise ValueError(f'Cannot describe the saved {hosted_models.PROVIDERS[name]} connection: {error}. Correct that connection in Model Providers.') from error
            result.append({'id': 'hosted:' + name, 'kind': 'hosted', 'provider': name, 'label': hosted_models.PROVIDERS[name],
                           **public})
    for row in config.get('model_providers', []):
        name = row['name']
        if name != 'local' and provider_credentials.scope(name, row.get('manifest', {}).get('inference')):
            result.append({'id': 'plugin:' + name, 'kind': 'plugin', 'provider': name,
                           'label': row.get('manifest', {}).get('name') or name})
        elif name != 'local' and not row.get('manifest', {}).get('inference'):
            result.append({'id': 'plugin:' + name, 'kind': 'adapter', 'provider': name,
                           'label': row.get('manifest', {}).get('name') or name})
    return result


def chat_catalogues(config):
    """Only sources whose chat model Factory can select for this client."""
    from . import primary_workspace, sandbox
    agent = primary_workspace.agent(config)
    if not primary_workspace.uses_inference(agent):
        return []
    result = []
    for source in sources(config):
        if source['kind'] == 'adapter':
            continue
        if agent != 'pi' and source['kind'] != 'local':
            from . import inference
            route = inference.routes(config).get(source['provider'], {})
            if not sandbox.chat_protocol(agent, route):
                continue
        result.append(source)
    return result


def diagnostic(text, secret=None):
    text = text or ''
    if isinstance(text, bytes):
        text = text.decode('utf-8', errors='replace')
    if secret:
        key = secret.strip()
        variants = {secret, key, json.dumps(key)[1:-1], quote(key, safe='')}
        for value in sorted(variants - {''}, key=len, reverse=True):
            text = text.replace(value, '[redacted]')
    return ''.join(c for c in text if c.isprintable() or c in '\n\t').strip()


def prepare(values, state, *, saved=(), refresh=False, expected=None):
    from . import sandbox

    if not isinstance(values, dict):
        raise ValueError("Providers must map names to settings")
    result = []
    for name, settings in values.items():
        previous = next((row for row in saved if row["name"] == name), None)
        use_saved = previous and (
            not refresh or previous.get("imported_setup") or (name != "local" and name not in registry.installed("provider"))
        )
        source = Path(previous["path"]) if use_saved else registry.resolve("provider", name)
        if use_saved and sandbox.tree_digest(source) != previous["digest"]:
            raise ValueError("Provider snapshot changed: " + name)
        info = previous["manifest"] if use_saved else registry.manifest("provider", source)
        if not isinstance(settings, dict) or set(settings) - set(info.get("settings", {})):
            raise ValueError("Unknown settings for provider " + name)
        for key, value in settings.items():
            if not isinstance(value, str) or info["settings"][key]["type"] == "secret":
                raise ValueError(
                    "Secrets must be entered through configure, not saved in sandbox settings"
                )
        package = {"name": name, "path": str(source), "digest": sandbox.tree_digest(source)}
        if use_saved and previous.get('imported_setup'):
            package.update(imported_setup=True, portable_files=True)
        snapshot = (_reviewed_snapshot(package, state, expected[name]) if expected and name in expected
                    else sandbox.snapshot_profile(package, state))
        result.append(dict(snapshot, settings=settings, manifest=info))
    return result


def required_rules(providers):
    from .sandbox_options import endpoint_rule

    rules = []
    for row in providers:
        info = row["manifest"]
        rules.extend(info.get("network", []))
        for key, spec in info.get("settings", {}).items():
            if spec.get("network"):
                value = row["settings"].get(key, spec.get("default", ""))
                if value:
                    rules.append(endpoint_rule(value))
    return rules


def validate_network(config, rules):
    from .sandbox import parse_rules

    if config.get("network") == "unrestricted":
        return
    missing = set(parse_rules("\n".join(required_rules(selections(config))))) - set(rules)
    if missing:
        raise ValueError(
            "Allow provider destinations first: "
            + ", ".join(f"{h}:{p}" for h, p in sorted(missing))
        )


def digest(config):
    import hashlib
    from . import sandbox

    return hashlib.sha256(
        json.dumps(
            [(p["name"], sandbox.package_image_revision(p), p["settings"]) for p in selections(config)], sort_keys=True
        ).encode()
    ).hexdigest()[:12]


def build(config, base, target):
    from . import sandbox, sandbox_extensions

    with sandbox_extensions.temporary_build_context("pi-model-providers-") as path:
        descriptors = []
        resources = {"extensions": [], "skills": []}
        for row in selections(config):
            if sandbox.tree_digest(Path(row["path"])) != row["digest"]:
                raise ValueError("Provider snapshot changed: " + row["name"])
            folder = path / "providers" / row["name"]
            shutil.copytree(row["path"], folder)
            info = row["manifest"]
            inside = "/opt/sandbox/providers/" + row["name"]
            descriptors.append(
                dict(id=row["name"], directory=inside, settings=row["settings"], manifest=info)
            )
            for key in resources:
                for entry in info.get(key, []):
                    resource = entry if entry.startswith("/") else inside + "/" + entry
                    if key == "extensions":
                        loader = folder / f"loader-{len(resources[key])}.mjs"
                        loader.write_text(
                            "import install from "
                            + json.dumps(resource)
                            + ";\nimport {guard} from '/opt/sandbox/provider-lock.mjs';\nexport default pi => install(guard(pi));\n"
                        )
                        resource = inside + "/" + loader.name
                    resources[key].append(resource)
        (path / "providers").mkdir(exist_ok=True)
        (path / "providers.json").write_text(json.dumps(descriptors))
        (path / "provider-resources.json").write_text(json.dumps(resources))
        for file in ("provider-runner.mjs", "provider-lock.mjs"):
            shutil.copy(sandbox.ROOT / "providers" / file, path / file)
        # Old engines can reuse a COPY layer containing root-only files. Fix
        # the installed tree as well, and check it before replacing a workspace.
        (path / "Dockerfile").write_text("""ARG BASE_IMAGE
FROM ${BASE_IMAGE}
USER root
COPY providers/ /opt/sandbox/providers/
COPY providers.json provider-resources.json provider-runner.mjs provider-lock.mjs /opt/sandbox/
RUN cd /opt/sandbox && chmod -R a+rX providers && chmod 0644 providers.json provider-resources.json provider-runner.mjs provider-lock.mjs
USER node
RUN cd /opt/sandbox && node -e 'const fs = require("node:fs"); for (const file of ["providers.json", "provider-resources.json", "provider-runner.mjs", "provider-lock.mjs", ...fs.readdirSync("providers", {recursive:true}).map(p => "providers/" + p)]) fs.accessSync(file, fs.constants.R_OK)'
""")
        # A private pip installation can leave even the bundled scripts at 0600.
        # COPY makes them root-owned. Normalize only the disposable build inputs.
        for item in path.rglob("*"):
            executable = item.is_dir() or item.stat().st_mode & 0o111
            item.chmod(0o755 if executable else 0o644)
        sandbox.run(
            [config["engine"], "build", "-t", target, "--build-arg", f"BASE_IMAGE={base}", path]
        )


def configure(config, state, action="refresh", provider=None, secret=None, *, log=print):
    from . import sandbox

    rows = selections(config)
    if provider:
        rows = [r for r in rows if r["name"] == provider]
    if not rows:
        raise ValueError("No matching provider is enabled")
    results = []
    for row in rows:
        if row["name"] == "local" and not config.get("local_model_ports"):
            log(f"Select host model ports in {LOCAL_MODELS_PATH}.")
            continue
        request = {"id": row["name"], "action": action}
        route = row["manifest"].get("inference")
        if route:
            from . import inference
            state = Path(state)
            if secret is not None:
                inference.credentials(config, state, {
                    'id':row['name'], 'origin':route['origin'], 'auth':route['auth']['type'],
                    'credentials':{'key':secret}})
            elif row['name'] not in inference.credentials(config, state, {'status': True})['configured']:
                log(f"{row['name']}: needs-auth — Enter the provider credential in {MODEL_PROVIDERS_PATH}.")
                continue
        elif secret is not None:
            request["secret"] = secret
        result = sandbox.run(
            [
                config["engine"],
                "exec",
                "-i",
                sandbox.names(config)[0],
                "node",
                "/opt/sandbox/provider-runner.mjs",
            ],
            input=json.dumps(request),
            capture=True,
            check=False,
            stderr=PIPE,
        )
        if result.returncode:
            details = diagnostic(result.stderr, secret) or diagnostic(result.stdout, secret)
            raise ValueError(f'{row["name"]}: {action} exited with status {result.returncode}. '
                             + (details or 'The provider process returned no diagnostic output.'))
        try:
            response = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise ValueError(f'{row["name"]}: {action} returned invalid JSON at line {error.lineno}, '
                             f'column {error.colno} ({error.msg}).') from None
        if (not isinstance(response, dict) or response.get('state') not in ('ready', 'offline', 'needs-auth', 'error')
                or not isinstance(response.get('message'), str)):
            detail = (f'Expected a JSON object, received {type(response).__name__}.' if not isinstance(response, dict) else
                      f'Received state {str(response.get("state"))[:100]!r} and a {type(response.get("message")).__name__} message.')
            raise ValueError(f'{row["name"]}: {action} returned an unsupported adapter result. {diagnostic(detail, secret)} '
                             'The result must contain a ready, offline, needs-auth or error state and a message. Check the installed adapter before retrying.')
        message = (
            row["name"]
            + ": "
            + response.get("state", "unknown")
            + " — "
            + diagnostic(response.get("message", ""), secret)
        )
        if response.get("state") == "error":
            raise ValueError(message)
        log(diagnostic(message, secret))
        results.append({'provider': row['name'], 'state': response['state'], 'message': diagnostic(response['message'], secret)})
    return results


def selected_settings(config):
    return {row['name']: dict(row.get('settings', {})) for row in config.get('model_providers', [])}


def source(config, name):
    """Applied packages keep their saved version, even after a Library update."""
    from . import sandbox
    previous = next((row for row in config.get('model_providers', []) if row['name'] == name), None)
    if previous:
        return Path(previous['path']), previous['manifest'], previous['digest']
    path = registry.resolve('provider', name)
    return path, registry.manifest('provider', path), sandbox.tree_digest(path)


def package_revision(path, digest, *, portable=False):
    from . import sandbox
    try:
        layout = sandbox.build_context_digest(path, portable=portable)
    except (OSError, ValueError):
        # Missing or damaged applied packages must still be removable.
        layout = 'unreadable'
    return digest + ':' + layout


def _reviewed_snapshot(package, state, expected):
    """Publish verified bytes without replacing an older cached snapshot."""
    from . import sandbox
    portable = package.get('portable_files', False)
    with tempfile.TemporaryDirectory(prefix='.provider-', dir=state) as temporary:
        staged = Path(temporary) / 'package'
        shutil.copytree(package['path'], staged,
                        ignore=None if portable else shutil.ignore_patterns('.git', '__pycache__'))
        if package_revision(staged, sandbox.tree_digest(staged), portable=portable) != expected:
            raise ValueError(f'Provider plugin {package["name"]!r} changed while copying its reviewed files. Review its package again before applying.')
        parent = Path(state) / 'profiles'
        if portable:
            destination = parent / (package['digest'] + '-' + sandbox.build_context_digest(staged, portable=True, all_permissions=True))
        else:
            destination = sandbox.snapshot_destination(staged, parent, package['digest'])
        if destination.exists() or destination.is_symlink():
            try:
                matches = package_revision(destination, sandbox.tree_digest(destination), portable=portable) == expected
            except (OSError, ValueError):
                matches = False
            if matches:
                return {**package, 'path': str(destination)}
            destination = destination.with_name(destination.name + '-reviewed-' + secrets.token_hex(8))
        destination.parent.mkdir(parents=True, exist_ok=True)
        staged.rename(destination)
        return {**package, 'path': str(destination)}


def public_endpoint(value, label):
    if any(marker in value for marker in ('@', '?', '#')):
        raise ValueError(f'{label} cannot be saved with URL credentials, a query string or a fragment. '
                         'Keep credentials in the separate key controls; replace the endpoint or disable the plugin. Your current text stays in this tab.')


def validate_public_settings(name, manifest, settings):
    """Check the receiving adapter's declared public fields before review storage."""
    specs = manifest.get('settings', {})
    if (not isinstance(settings, dict) or settings.keys() - specs.keys()
            or any(not isinstance(value, str) or specs[key]['type'] == 'secret' for key, value in settings.items())):
        raise ValueError(f'Provider plugin {name!r} contains undeclared or private settings. Use its separate credential controls, or disable the plugin before reviewing.')
    for key, spec in specs.items():
        if spec.get('network'):
            public_endpoint(settings.get(key, spec.get('default', '')), name + ': ' + spec.get('label', key))


def check_expected(config, changes, *, prepared=None):
    """Keep reviewed package identities through admission and native staging."""
    if 'expected_model_providers' not in changes:
        return
    expected = changes['expected_model_providers']
    choices = changes.get('model_providers')
    if (not isinstance(expected, dict) or not isinstance(choices, dict) or expected.keys() - choices.keys()
            or any(not isinstance(key, str) or not isinstance(value, str) for key, value in expected.items())):
        raise ValueError('Reviewed provider versions must map selected plugin names to their package digests. Reopen Model Providers.')
    from . import sandbox
    for name, revision in expected.items():
        try:
            if prepared is None:
                path, _, _ = source(config, name)
                row = next((row for row in selections(config) if row['name'] == name), {})
            else:
                row = next(row for row in prepared if row['name'] == name)
                path = Path(row['path'])
            if not path.is_dir():
                raise ValueError(f'Saved package folder {str(path)!r} is missing or is not a directory')
            actual = sandbox.tree_digest(path) + ':' + sandbox.build_context_digest(path, portable=row.get('portable_files', False))
        except (OSError, ValueError, StopIteration) as error:
            raise ValueError(f'Cannot verify reviewed provider plugin {name!r}: {error}. Restore its saved package or disable the plugin, then review again.') from error
        if actual != revision or revision.endswith(':unreadable'):
            raise ValueError(f'Provider plugin {name!r} changed after review. Reopen its settings and review the current package before applying. No replacement was started.')


def network_changes(config, state, changes):
    """Add required destinations only after all independent edits are merged."""
    if 'model_providers' not in changes and not ('network' in changes and changes['network'] != 'unrestricted' and config.get('network') == 'unrestricted'):
        return changes
    from . import sandbox
    values = changes.get('model_providers', selected_settings(config))
    if not isinstance(values, dict) or any(not isinstance(settings, dict) for settings in values.values()):
        raise ValueError('Provider choices must map installed provider names to nonsecret settings objects. Reopen Model Providers.')
    saved = {row['name']: row for row in selections(config)}
    rows = [{'name': name, 'manifest': saved[name]['manifest'] if name in saved else source(config, name)[1], 'settings': settings}
            for name, settings in values.items() if name != 'local']
    for row in rows:
        validate_public_settings(row['name'], row['manifest'], row['settings'])
    if changes.get('network', config.get('network', 'allowlist')) == 'unrestricted':
        return changes
    text = changes.get('allowlist', (Path(state) / 'allowlist.txt').read_text())
    rules = sandbox.parse_rules(text)
    added = []
    for rule in sandbox.parse_rules('\n'.join(required_rules(rows))):
        if rule not in rules:
            rules.append(rule)
            added.append(f'{rule[0]}:{rule[1]}')
    result = {**changes}
    if added:
        result['allowlist'] = text + ('\n' if text and not text.endswith('\n') else '') + '\n'.join(added)
    return result

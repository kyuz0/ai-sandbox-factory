"""Install selected model packages and run their adapters inside the development container."""

import json
from pathlib import Path
import shutil
from subprocess import PIPE
from urllib.parse import quote
from . import registry
from .settings_catalog import LOCAL_MODELS_PATH, MODEL_PROVIDERS_PATH


def selections(config):
    return config.get("model_providers", [])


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


def prepare(values, state, *, saved=(), refresh=False):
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
        snapshot = sandbox.snapshot_profile(package, state)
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
        (path / "Dockerfile").write_text(
            "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nUSER root\nCOPY providers/ /opt/sandbox/providers/\nCOPY providers.json provider-resources.json provider-runner.mjs provider-lock.mjs /opt/sandbox/\nUSER node\n"
        )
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

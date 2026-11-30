"""User-installed, immutable profile and provider packages. No host plugin execution."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from urllib.parse import urlsplit

from .cli import COMMAND
from . import host_platform

# Installed provider IDs are directory names inside the Linux container.
NAME = re.compile(r"[a-z][a-z0-9-]{0,254}")
NAME_ERROR = 'Use a package name that starts with a lowercase letter and contains up to 255 lowercase letters, digits or hyphens.'
KINDS = {"profile": "profile.json", "provider": "provider.json"}
PROFILE_PROMPT_FILE = "system-prompt.md"


def root():
    return Path(
        os.environ.get(
            "SANDBOX_REGISTRY_DIR",
            Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
            / "ai-sandbox-factory/packages",
        )
    )


def source_url(value):
    if isinstance(value, str) and value:
        path = host_platform.local_path(value)
        if path.is_dir():
            return str(path.resolve())
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("-")
        or any(c.isspace() for c in value)
    ):
        raise ValueError("Enter a Git HTTPS/SSH URL or an existing local folder")
    parsed = urlsplit(value)
    if (
        parsed.scheme in ("https", "ssh")
        and parsed.hostname
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
    ):
        if parsed.scheme == "https" and parsed.username:
            raise ValueError("Use host Git authentication, not credentials in a URL")
        return value
    if re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9.-]+:[A-Za-z0-9_./-]+", value):
        return value
    raise ValueError("Use Git HTTPS/SSH or a local folder; custom Git transports are not supported")


def safe_tree(path):
    for f in path.rglob("*"):
        if ".git" in f.relative_to(path).parts:
            continue
        if f.is_symlink() or not (f.is_file() or f.is_dir()):
            raise ValueError("Package files must be regular files: " + str(f))


def profile_system_prompt(path, name):
    """Render the profile intent shown by Factory and included in Pi's system prompt."""
    file = Path(path) / PROFILE_PROMPT_FILE
    if file.is_symlink() or (file.exists() and not file.is_file()):
        raise ValueError(f"{PROFILE_PROMPT_FILE} must be a regular file")
    if not file.is_file():
        return ""
    try:
        text = file.read_text(encoding="utf-8").strip()
    except UnicodeError as error:
        raise ValueError(f"{PROFILE_PROMPT_FILE} must be valid UTF-8") from error
    if "<!-- sandbox-profile -->" in text or "<!-- /sandbox-profile -->" in text:
        raise ValueError(f"{PROFILE_PROMPT_FILE} uses a reserved Factory marker")
    if not text:
        return ""
    title = "Default Developer Sandbox" if name == "base" else name
    return (
        f'This sandbox was created from the "{title}" profile.'
        f"\n\n{text}\n\n"
        "This is the sandbox’s starting purpose. Follow the user’s request if it takes the work in a different direction."
    )


def profile_guide(path):
    """Read the optional user guide from a profile or its saved snapshot."""
    file = Path(path) / 'start-here.md'
    if file.is_symlink() or (file.exists() and not file.is_file()):
        raise ValueError('start-here.md must be a regular file')
    if not file.is_file():
        return ''
    try:
        return file.read_text(encoding='utf-8').strip()
    except UnicodeError as error:
        raise ValueError('start-here.md must be valid UTF-8') from error


def bundled_source(path):
    """A saved Factory profile already carries its fetched source and provenance."""
    return (Path(path) / 'source').is_dir() and (Path(path) / 'source-revisions.json').is_file()


def manifest(kind, path):
    if kind not in KINDS:
        raise ValueError("Choose profile or provider")
    if kind == 'profile':
        from . import profile_spec
        data = profile_spec.validate(path)
    else:
        file = Path(path) / KINDS[kind]
        try:
            data = json.loads(file.read_text(encoding='utf-8'))
        except json.JSONDecodeError as error:
            raise ValueError(f'{file}: line {error.lineno}, column {error.colno}: {error.msg}. Correct the provider manifest and retry.') from error
        if not isinstance(data, dict):
            raise ValueError(f'{file}: the provider manifest must be a JSON object, found {type(data).__name__}. Correct the manifest and retry.')
    if not isinstance(data.get("name"), str) or not NAME.fullmatch(data["name"]) or data.get("version", 1) != 1:
        raise ValueError("Package needs a valid name and interface version 1")
    required = ("Dockerfile", "profile.md") if kind == "profile" else (data.get("entry", ""),)
    for filename in required:
        file = Path(filename)
        if (
            not filename
            or file.is_absolute()
            or ".." in file.parts
            or not (Path(path) / file).is_file()
        ):
            raise ValueError("Missing or unsafe package entry: " + filename)
    if kind == "profile":
        profile_system_prompt(path, data["name"])
        profile_guide(path)
        from . import profile_spec
        profile_spec.services(data, path)
        profile_spec.compatible(data, 'pi')
        summary = data.get("summary", "")
        if not isinstance(summary, str) or '\n' in summary or '\r' in summary:
            raise ValueError("Profile summary must be a single line of text")
        defaults = data.get("defaults", {})
        if (not isinstance(defaults, dict) or defaults.keys() - {"web_search", "subagents"}
                or any(type(value) is not bool for value in defaults.values())):
            raise ValueError("Profile defaults accept boolean web_search and subagents settings")
    else:
        settings = data.get("settings", {})
        if not isinstance(settings, dict) or any(
            not isinstance(spec, dict) for spec in settings.values()
        ):
            raise ValueError("Provider settings must be objects")
        if sum(spec.get("type") == "secret" for spec in settings.values()) > 1:
            raise ValueError("Declare one credential field per provider")
        from .sandbox import parse_rules

        network = data.get("network", [])
        if not isinstance(network, list) or any(not isinstance(rule, str) for rule in network):
            raise ValueError("Provider network must be a list of host:port destinations")
        parse_rules("\n".join(network))
        for field, spec in data.get("settings", {}).items():
            if not re.fullmatch(r"[a-z][a-z0-9_]*", field) or spec.get("type") not in (
                "text",
                "secret",
            ):
                raise ValueError("Provider settings must declare text or secret fields")
        if "inference" in data:
            route = data["inference"]
            if not isinstance(route, dict) or not isinstance(route.get("origin"), str):
                raise ValueError("Inference needs an HTTPS origin and fixed operations")
            origin = urlsplit(route["origin"])
            if origin.scheme != "https" or not origin.hostname or origin.username or origin.password or origin.path not in ("", "/") or origin.query or origin.fragment:
                raise ValueError("Inference origin must be HTTPS without a path or credentials")
            base = route.get("basePath", "")
            if not isinstance(base,str) or (base and not re.fullmatch(r"/[A-Za-z0-9/_-]+",base)) or "//" in base:
                raise ValueError("Inference basePath must be a fixed API path")
            if route.get("auth",{}).get("type") not in ("bearer","header"):
                raise ValueError("Provider plugins support bearer or API-key header authentication")
            if not isinstance(route.get("operations"),list) or not route["operations"]:
                raise ValueError("Declare the inference and discovery operations")
            if 'embeddingCatalogue' in route:
                from .embedding_models import validate_catalogue
                validate_catalogue(route)
            batches = route.get("embeddingBatchSizes", {})
            if not isinstance(batches, dict) or any(
                not isinstance(model, str) or not model.strip() or model != model.strip()
                or type(size) is not int or size < 1 for model, size in batches.items()
            ):
                raise ValueError("Embedding batch sizes must map model IDs to positive integers")
            check = route.get("credentialCheck")
            if "local" in route:
                raise ValueError("Local inference routes are managed by Factory")
            if check is not None and (
                not isinstance(check, dict) or set(check) != {"path"}
                or not isinstance(check["path"], str)
                or not re.fullmatch(r"/[A-Za-z0-9_./-]+", check["path"])
                or ".." in check["path"] or "//" in check["path"]
            ):
                raise ValueError("Credential check must declare a fixed authenticated GET path")
        for key in ("extensions", "skills"):
            if not isinstance(data.get(key, []), list) or any(
                not isinstance(entry, str) or not entry for entry in data.get(key, [])
            ):
                raise ValueError("Provider resources must be lists of relative paths")
            for entry in data.get(key, []):
                f = Path(entry)
                if (
                    f.is_absolute()
                    and Path(path).resolve()
                    != (Path(__file__).parent / "providers/local").resolve()
                ) or ".." in f.parts:
                    raise ValueError("Provider resources must be relative package paths")
                if (
                    not f.is_absolute()
                    and not data.get("git_source")
                    and not (Path(path) / f).exists()
                ):
                    raise ValueError("Provider resource does not exist: " + entry)
    return data


def git(*args, capture=False):
    return subprocess.run(
        ["git", *map(str, args)],
        check=True,
        text=True,
        env=dict(
            os.environ,
            GIT_TERMINAL_PROMPT="0",
            GIT_SSH_COMMAND=os.environ.get(
                "GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=20"
            ),
        ),
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
    )


def package_directory(root, subdir):
    relative = Path(subdir or ".")
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Package subdirectory must stay inside the source repository")
    selected = root / relative
    if not selected.is_dir():
        raise ValueError("Package subdirectory does not exist: " + str(relative))
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Package subdirectory must not follow symlinks")
    return selected


def export(source, dest, ref=None, *, subdir=".", check=True):
    source = source_url(source)
    local = Path(source)
    if local.is_dir() and not (local / ".git").exists():
        if ref:
            raise ValueError("A revision requires a Git repository")
        selected = package_directory(local, subdir)
        if check:
            safe_tree(selected)
        shutil.copytree(
            selected, dest, symlinks=not check, ignore=shutil.ignore_patterns("__pycache__", ".env", ".env.*", ".venv")
        )
        return None
    if ref and (ref.startswith("-") or any(c.isspace() for c in ref)):
        raise ValueError("Invalid Git revision")
    with tempfile.TemporaryDirectory(prefix="sandbox-git-") as temp:
        checkout = Path(temp) / "checkout"
        git("clone", "--quiet", "--no-checkout", "--", source, checkout)
        # A non-default branch exists only under refs/remotes after cloning.
        revision_ref = ref or "HEAD"
        if ref and not ref.startswith("refs/"):
            remote = subprocess.run(
                [
                    "git",
                    "-C",
                    str(checkout),
                    "show-ref",
                    "--verify",
                    "--quiet",
                    "refs/remotes/origin/" + ref,
                ],
                check=False,
            )
            if remote.returncode == 0:
                revision_ref = "refs/remotes/origin/" + ref
        revision = git(
            "-C", checkout, "rev-parse", "--verify", revision_ref + "^{commit}", capture=True
        ).stdout.strip()
        git("-C", checkout, "checkout", "--quiet", "--detach", revision)
        git("-C", checkout, "submodule", "update", "--init", "--recursive")
        selected = package_directory(checkout, subdir)
        if check:
            safe_tree(selected)
        shutil.copytree(selected, dest, symlinks=not check, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        return revision


@contextmanager
def locked():
    base = root()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (base / "registry.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield base


def read_registry(base):
    path = base / "registry.json"
    return json.loads(path.read_text()) if path.exists() else {}


def installed(kind):
    return read_registry(root()).get(kind, {})


def write_registry(base, data):
    temp = base / "registry.tmp"
    temp.write_text(json.dumps(data, indent=2) + "\n")
    temp.chmod(0o600)
    temp.replace(base / "registry.json")


def add(kind, name, source, ref=None, *, subdir="."):
    if kind not in KINDS or not NAME.fullmatch(name) or name in ("base", "local"):
        raise ValueError(NAME_ERROR + ' The names base and local are reserved.')
    with locked() as base:
        data = read_registry(base)
        if name in data.get(kind, {}):
            raise ValueError(f'{kind.capitalize()} {name!r} is already registered. '
                             f'Fetch its source with `{COMMAND} {kind} update {name}`.')
        return _install(base, data, kind, name, source, ref, subdir)


def _install(base, data, kind, name, source, ref, subdir):
    from .sandbox import tree_digest

    source = source_url(source)
    relative = Path(subdir or ".")
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Package subdirectory must stay inside the source repository")
    subdir = str(relative)
    with tempfile.TemporaryDirectory(prefix=".install-", dir=base) as temp:
        path = Path(temp) / "package"
        revision = export(source, path, ref, subdir=subdir)
        info = manifest(kind, path)
        dependencies = {}
        if info.get("git_source"):
            if (path / "source").exists():
                if not bundled_source(path):
                    raise ValueError('This profile declares git_source but already contains source/ without a saved source-revisions.json. '
                                     'Remove git_source and git_ref to ship these source files, or remove source/ to fetch the declared repository.')
            else:
                dependencies[info["git_source"]] = export(
                    info["git_source"], path / "source", info.get("git_ref")
                )
            info.pop("git_source")
            info.pop("git_ref", None)
            (path / KINDS[kind]).write_text(json.dumps(info, indent=2) + "\n")
        manifest(kind, path)
        # Registration aliases are independent from the package's own identity.
        digest = tree_digest(path)
        target = base / "sources" / digest
        target.parent.mkdir(exist_ok=True, mode=0o700)
        if not target.exists():
            shutil.move(path, target)
        record = {
            "name": name,
            "package_name": info["name"],
            "description": info.get("description", ""),
            "source": source,
            "subdir": subdir,
            "ref": ref,
            "commit": revision,
            "dependencies": dependencies,
            "digest": digest,
            "path": str(target),
        }
        data.setdefault(kind, {})[name] = record
        write_registry(base, data)
        return record


def _registered(data, kind, name, action):
    if row := data.get(kind, {}).get(name):
        return row
    other = 'profile' if kind == 'provider' else 'provider'
    if name in data.get(other, {}):
        raise ValueError(f'{name!r} is registered as a {other}. Run `{COMMAND} {other} {action} {name}`.')
    raise ValueError(f'{kind.capitalize()} {name!r} is not registered. Run `{COMMAND} {kind} list` to see available names.')


def update(kind, name):
    with locked() as base:
        data = read_registry(base)
        row = _registered(data, kind, name, 'update')
        return _install(base, data, kind, name, row['source'], row.get('ref'), row.get('subdir', '.'))


def remove(kind, name):
    with locked() as base:
        data = read_registry(base)
        _registered(data, kind, name, 'remove')
        del data[kind][name]
        write_registry(base, data)
        # Snapshots may still be used by saved sandboxes; removing registration is non-destructive.


def resolve(kind, name):
    from .sandbox import ROOT, tree_digest

    builtin = ROOT / ("profiles" if kind == "profile" else "providers") / name
    row = installed(kind).get(name)
    path = builtin if builtin.is_dir() else Path(row["path"]) if row else host_platform.local_path(name)
    if not path.is_dir():
        raise ValueError("Unknown " + kind + ": " + name + ". Install it first or supply a folder.")
    if row and tree_digest(path) != row["digest"]:
        raise ValueError("Installed package was modified; reinstall it")
    manifest(kind, path)
    return path


def choices(kind):
    from .sandbox import ROOT

    folder = ROOT / ("profiles" if kind == "profile" else "providers")
    values = {
        p.name: manifest(kind, p).get("description", p.name) for p in sorted(folder.iterdir()) if p.is_dir()
    }
    values.update({name: r["description"] for name, r in installed(kind).items()})
    return values


def profile_summaries():
    from .sandbox import ROOT

    summaries = {path.name: manifest('profile', path).get('summary', '')
                 for path in (ROOT / 'profiles').iterdir() if path.is_dir()}
    summaries.update({name: row['description'] for name, row in installed('profile').items()})
    return summaries

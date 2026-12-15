"""Applied workspace recipes, separate from runtime credentials and editable sources."""
from contextlib import contextmanager
import json
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
from .sandbox_options import MAIN_AGENT_SANDBOX

PATH = '/opt/sandbox/base-profile'
AUTHORING = PATH + '/authoring/README.md'


def identity(config, image_id):
    values = [image_id, config['profile']['digest'], config['common']['digest'],
              config.get('primary_agent', 'pi'), validator_digest()]
    for key in ('profile', 'common'):
        package = config[key]
        directory = Path(package.get('path', '')).name
        # Snapshot variants distinguish mode or directory changes even when
        # the build produces identical container image bytes.
        if directory.startswith(package['digest'] + '-'):
            values.append([key, directory])
    if 'workspace_layers' in config:
        values.append(config['workspace_layers'])
    if config.get('image_refs') or config.get('image_artifacts'):
        values.append({'refs': config.get('image_refs', {}),
                       'artifacts': sorted(config.get('image_artifacts', []), key=lambda item: item['role'])})
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def validator_digest():
    return hashlib.sha256(Path(__file__).with_name('profile_spec.py').read_bytes()).hexdigest()


@contextmanager
def recording(config, state, *, cached=False):
    """Freeze inputs before building; publish them only for a successful image."""
    from . import container_updates, sandbox, primary_workspace
    if state is None:
        yield None
        return
    state = Path(state)
    for part in ('profile', 'common'):
        if sandbox.tree_digest(Path(config[part]['path'])) != config[part]['digest']:
            raise ValueError(f'The saved {part} build sources were modified. Select the profile again before building.')
    base = state / 'applied-profiles'
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.building-', dir=base) as temporary:
        target = Path(temporary) / 'profile'
        target.mkdir()
        shutil.copytree(config['profile']['path'], target / 'profile')
        common = Path(config['common']['path'])
        validation_source = Path(__file__).with_name('profile_spec.py').read_bytes()
        if (common / 'profile-authoring').is_dir():
            shutil.copytree(common / 'profile-authoring', target / 'authoring')
            (target / 'authoring/validate.py').write_bytes(validation_source)
        validation_revision = hashlib.sha256(validation_source).hexdigest()
        agent = primary_workspace.agent(config)
        if primary_workspace.uses_inference(agent):
            shutil.copytree(common, target / 'base')
        else:
            # Native workspaces consume CLI tools and optional browser inputs,
            # not Pi's complete bootstrap/extension graph.
            (target / 'base').mkdir()
            parts = ['cli-tools', 'shared']
            from .sandbox_options import options
            if options(config.get('options'))['browser']:
                parts += ['browser', 'security']
            for part in parts:
                if (common / part).exists():
                    shutil.copytree(common / part, target / 'base' / part)
        if not primary_workspace.uses_inference(agent):
            shutil.copytree(sandbox.ROOT / 'containers/primary-worker', target / 'workspace')
            native_recipe_digest = sandbox.tree_digest(target / 'workspace')
            client = target / 'workspace' / 'client'
            client.mkdir()
            for name in ('worker.sh', 'worker-tools.mjs', agent + '_client.py'):
                shutil.copyfile(sandbox.ROOT / 'containers/primary' / name, client / name)
        # The build can select pi-stock or assemble the Pi layers locally.
        # Capture possible inputs now and check only those actually used.
        initial = {} if cached else container_updates.workspace_layers(config, stock=False)
        yield target
        for part in ('profile', 'common'):
            if sandbox.tree_digest(Path(config[part]['path'])) != config[part]['digest']:
                raise ValueError(f'The {part} sources changed while building. Retry the build with unchanged sources.')
        if validator_digest() != validation_revision:
            raise ValueError('The profile validator changed while building. Retry with unchanged Factory sources.')
        if not primary_workspace.uses_inference(agent):
            if (sandbox.tree_digest(sandbox.ROOT / 'containers/primary-worker') != native_recipe_digest
                    or any(file.read_bytes() != (sandbox.ROOT / 'containers/primary' / file.name).read_bytes()
                           for file in client.iterdir())):
                raise ValueError('The main agent sandbox sources changed while building. Retry the build with unchanged sources.')
        if cached:
            # Reusing existing bytes cannot attest to the sources currently installed.
            layers = config.get('workspace_layers')
        else:
            stock = any(artifact['role'] == 'pi-stock' for artifact in config.get('image_artifacts', []))
            layers = container_updates.workspace_layers(config, stock=stock)
            if any(initial.get(name) != digest for name, digest in layers.items()):
                raise ValueError('Factory workspace layer sources changed while building. Retry the build with unchanged sources.')
        image = sandbox.image_names(config)[0]
        result = sandbox.run([config['engine'], 'image', 'inspect', image], capture=True)
        try:
            image_id = json.loads(result.stdout)[0]['Id']
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ValueError(f'Could not record the applied profile for image {image}: image inspection returned no image ID.') from error
        metadata = {
            'name': config['profile']['name'],
            'description': config['profile'].get('description', config['profile']['name']),
            'profile_digest': config['profile']['digest'],
            'common_inputs_digest': config['common']['digest'],
            'base_recipe_digest': (config['common']['digest'] if primary_workspace.uses_inference(agent)
                                   else native_recipe_digest),
            'agent': agent, 'image': image, 'image_id': image_id,
            'profile_layer_applied': True,
            'profile_validator_digest': validation_revision,
            'base_recipe': 'base/Dockerfile' if primary_workspace.uses_inference(agent) else 'workspace/Dockerfile',
            'factory_profile': container_updates.builtin(config),
            'factory_profile_digest': (config['profile'].get('factory_profile_digest', config['profile']['digest'])
                                       if container_updates.builtin(config) else None),
        }
        if layers is not None:
            metadata['workspace_layers'] = layers
        metadata['image_artifacts'] = config.get('image_artifacts', [])
        metadata['image_refs'] = config.get('image_refs', {})
        if metadata['image_artifacts']:
            from . import image_builds
            preparation = target / 'image-preparation'
            shutil.copytree(sandbox.ROOT / 'containers/prebuilt', preparation)
            shutil.copyfile(Path(image_builds.__file__), preparation / 'image_builds.py')
            metadata['image_preparation'] = 'image-preparation/'
        from . import profile_services
        saved = state / 'config.json'
        previous = json.loads(saved.read_text()) if saved.exists() else None
        metadata['services'] = profile_services.resolved_images(config, previous)
        if not primary_workspace.uses_inference(agent):
            metadata['workspace_recipe'] = 'workspace/Dockerfile'
        (target / 'build.json').write_text(json.dumps(metadata, indent=2) + '\n')
        prepared = {**config, 'workspace_layers': layers} if layers is not None else config
        destination = base / identity(prepared, image_id)
        if not destination.exists():
            target.rename(destination)
        if layers is not None:
            config['workspace_layers'] = layers


def select(config, state, current=None):
    """Select the recipe for the actual container, never a newer image tag."""
    from . import sandbox
    state = Path(state)
    if current is not None and not any(mount.get('Destination') == PATH for mount in current.get('Mounts', [])):
        # An older container cannot acquire a new bind mount on resume.
        (state / 'profile-runtime/applied.json').unlink(missing_ok=True)
        return
    if not (state / 'applied-profiles').is_dir():
        return
    image_id = (current or {}).get('Image')
    if not image_id:
        found = sandbox.run([config['engine'], 'image', 'inspect', sandbox.image_names(config)[0]],
                            capture=True, check=False, stderr=subprocess.DEVNULL)
        if found.returncode:
            return
        image_id = json.loads(found.stdout)[0]['Id']
    # An existing container's actual mount is authoritative even when a new
    # build produced the same image bytes from different profile metadata.
    mounted = next((mount['Source'] for mount in (current or {}).get('Mounts', [])
                    if mount.get('Destination') == PATH), None)
    source = Path(mounted) if mounted else state / 'applied-profiles' / identity(config, image_id)
    if source.is_dir():
        sandbox.write_json(state / 'profile-runtime' / 'applied.json', {
            'path': str(source), **json.loads((source / 'build.json').read_text())})
    else:
        (state / 'profile-runtime/applied.json').unlink(missing_ok=True)


def ensure_cached(config, state):
    """A fresh state needs its own source record even when the images are cached."""
    if not all(isinstance(config.get(part), dict) and all(key in config[part] for key in ('path', 'digest'))
               for part in ('profile', 'common')):
        return
    select(config, state)
    if applied(state):
        return
    from . import profile_services
    profile_services.build(config)
    with recording(config, state, cached=True):
        pass
    select(config, state)


def applied(state):
    file = Path(state) / 'profile-runtime/applied.json'
    return json.loads(file.read_text()) if file.is_file() else None


def mounts(state):
    from . import host_platform
    value = applied(state)
    if not value:
        return []
    return ['-v', f'{value["path"]}:{PATH}:{host_platform.bind_mode()}']


def guidance(state, config=None):
    from . import profile_edit
    value = applied(state)
    if not value:
        return ''
    extra = ('workspace/ contains the main agent sandbox recipe; it is unrelated to /workspace. '
             if value.get('agent', 'pi') != 'pi' else '')
    authoring = (f' For profile format, additional hosts and versioning, read {AUTHORING}. '
                 if value.get('path') and (Path(value['path']) / 'authoring/README.md').is_file() else '')
    return (f'\n## Applied profile\n\nYour {MAIN_AGENT_SANDBOX} was built from profile {value["name"]!r}, '
            f'revision {value["profile_digest"]}. Its read-only build recipes are at {PATH}. '
            "This directory holds this sandbox's own profile, not just the built-in base profile. "
            'profile/ contains the profile files and base/ contains Factory base-image inputs. '
            + extra + 'build.json identifies the image and recipes actually used. '
            'These files describe the image build; packages installed later and current Factory settings may differ. '
            'They are separate from the project folder and its instructions at /workspace.' + authoring + '\n'
            + (profile_edit.guidance(config) if config is not None else ''))

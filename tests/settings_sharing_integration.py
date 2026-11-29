"""Import applied settings after deleting the sender, using rootless Linux Podman."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import zipfile

from ai_sandbox_factory import cli_lifecycle, inference, profile_services, registry, sandbox, settings_archive, settings_transfer
from ai_sandbox_factory.creation import Creation
from ai_sandbox_factory.operations import Service


PROFILE = 'portable-postgres'
PROVIDER = 'portable-catalogue'
SERVICE_MARKER = 'applied portable database software'
HOME_MARKER = '/home/node/portable-private-marker'
RESULT = '/home/node/.pi/agent/portable-response'
ADAPTER = """
import {writeFile} from 'node:fs/promises';
import {join} from 'node:path';

export async function run({agentDir, endpoint, secret}) {
  if (secret !== 'factory-inference') throw Error('Expected the managed provider placeholder');
  const response = await fetch(endpoint + '/chat/completions', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({model: 'portable-fixture', messages: [{role: 'user', content: 'portable adapter request'}]})
  });
  if (!response.ok) throw Error('Portable fixture HTTP ' + response.status + ': ' + await response.text());
  const reply = await response.json();
  await writeFile(join(agentDir, 'portable-response'), reply.choices[0].message.content);
  return {state: 'ready', message: 'Received the portable fixture reply.'};
}
"""


# Bind the synthetic provider only inside the disposable broker's loopback namespace.
# The real adapter reaches it through the unmodified Factory broker and client socket.
ORIGIN = """
import fs from 'node:fs';
import https from 'node:https';

if (process.argv[1] === '/app/broker.mjs') {
  const config = JSON.parse(fs.readFileSync('/fixture/config.json'));
  const record = value => fs.appendFileSync('/fixture-events', value + '\\n');
  const saved = fs.existsSync('/private/credentials.json') ? JSON.parse(fs.readFileSync('/private/credentials.json')) : {};
  record('startup:' + (Object.hasOwn(saved, 'portable-catalogue') ? 'credential-present' : 'fresh'));
  const server = https.createServer({key: fs.readFileSync('/fixture/tls.key'), cert: fs.readFileSync('/fixture/tls.crt')},
    async (req, res) => {
      const reply = (status, value) => { res.writeHead(status, {'content-type':'application/json'}); res.end(JSON.stringify(value)); };
      let body = '';
      for await (const part of req) body += part;
      const request = JSON.parse(body || '{}');
      if (req.method !== 'POST' || req.url !== '/v1/chat/completions' || request.model !== 'portable-fixture' ||
          request.messages?.[0]?.content !== 'portable adapter request') return reply(400, {error:'Unexpected adapter request'});
      const identity = Object.keys(config.keys).find(key => req.headers.authorization === 'Bearer ' + config.keys[key]);
      record('request:' + (identity || 'unexpected'));
      if (identity === 'rejected') return reply(503, {error:'Synthetic provider temporarily unavailable'});
      if (!identity) return reply(401, {error:'Unknown fixture credential'});
      reply(200, {choices:[{message:{role:'assistant', content:config.replies[identity]}}]});
    });
  await new Promise(resolve => server.listen(18444, '127.0.0.1', resolve));
  server.unref();
}
"""


# The creation worker executes its own Podman subprocesses. Only test-specific
# build outputs and the two exact inference companions receive extra arguments.
PODMAN_HOOK = """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys

config = json.loads(Path(__file__).with_name('fixture.json').read_text())
engine, args = config['engine'], sys.argv[1:]
if args[:2] == ['run', '-d'] and '--name' in args and args[args.index('--name') + 1] in config['brokers']:
    args[1:1] = config['broker_flags']
if args[:2] == ['build', '-t']:
    tag = args[2]
    marker = Path(args[-1]) / 'portable-marker'
    workspace = tag.startswith('localhost/pi-sandbox-factory-dev:')
    custom_service = (tag.startswith('localhost/pi-sandbox-factory-service:') and
                      marker.is_file() and marker.read_text() == config['service_marker'])
    if workspace or custom_service:
        label, nonce = config['label'], config['nonce']
        exists = subprocess.run([engine, 'image', 'exists', tag]).returncode
        if exists == 0:
            image = json.loads(subprocess.check_output([engine, 'image', 'inspect', tag]))[0]
            if (image['Config'].get('Labels') or {}).get(label) != nonce:
                sys.exit('A generated fixture tag already exists with a different owner: ' + tag)
        elif exists != 1:
            sys.exit('Cannot check the generated fixture image tag: ' + tag)
        with open(config['image_tags'], 'a') as stream:
            print(tag, file=stream)
        args[1:1] = ['--label', label + '=' + nonce]
os.execv(engine, [engine, *args])
"""


def remove_images(tags_file, label, nonce):
    for tag in reversed(list(dict.fromkeys(tags_file.read_text().splitlines()))):
        exists = subprocess.run(['podman', 'image', 'exists', tag]).returncode
        if exists == 1:
            continue  # The build failed before publishing its tag.
        if exists != 0:
            raise RuntimeError(f'Could not check fixture tag {tag} (exit {exists}).')
        info = json.loads(podman('image', 'inspect', tag))[0]
        assert (info['Config'].get('Labels') or {}).get(label) == nonce, f'Image tag changed owner: {tag}'
        assert not podman('ps', '-aq', '--filter', 'ancestor=' + info['Id']), f'Image remains in use: {tag}'
        podman('image', 'rm', '--no-prune', tag)
        print('Removed fixture image tag ' + tag, flush=True)
    # An engine may publish a different image ID when rebuilding the same tag.
    # Only untagged images bearing this run's unique label can still belong to it.
    remaining = podman('images', '--no-trunc', '-aq', '--filter', f'label={label}={nonce}').splitlines()
    for image in dict.fromkeys(remaining):
        info = json.loads(podman('image', 'inspect', image))[0]
        assert not info.get('RepoTags'), f'Fixture image acquired another tag: {image}'
        assert not podman('ps', '-aq', '--filter', 'ancestor=' + image), f'Fixture image remains in use: {image}'
        podman('image', 'rm', '--no-prune', image)
        print('Removed untagged fixture image ' + image, flush=True)
    assert not podman('images', '-aq', '--filter', f'label={label}={nonce}')


@contextmanager
def upstream(root, names, nonce, service_marker):
    """Add a loopback TLS test peer and its public CA to just the named brokers."""
    real_podman = shutil.which('podman')
    fixture = root / 'tls-fixture'
    fixture.mkdir()
    events = root / 'upstream-events'
    events.touch()
    keys = {phase: uuid4().hex for phase in ('sender', 'rejected', 'recipient')}
    replies = {phase: uuid4().hex for phase in ('sender', 'recipient')}
    (fixture / 'config.json').write_text(json.dumps({'keys': keys, 'replies': replies}))
    (fixture / 'origin.mjs').write_text(ORIGIN)
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-keyout', str(fixture / 'tls.key'), '-out', str(fixture / 'tls.crt')],
                   check=True, capture_output=True)
    shims = root / 'commands'
    shims.mkdir()
    # Creation runs in a separate Python process. Scope its test-only Podman
    # arguments by the exact companion name, leaving every other invocation intact.
    wrapper = shims / 'podman'
    brokers = [inference.names({'name': name})[0] for name in names]
    flags = ['--network=none', '-v', f'{fixture}:/fixture:ro,z', '-v', f'{events}:/fixture-events:z',
             '-e', 'NODE_EXTRA_CA_CERTS=/fixture/tls.crt', '-e', 'NODE_OPTIONS=--import=/fixture/origin.mjs']
    tags = root / 'fixture-image-tags'
    tags.touch()
    label = 'io.ai-sandbox-factory.test.settings-sharing'
    (shims / 'fixture.json').write_text(json.dumps(dict(engine=real_podman, brokers=brokers, broker_flags=flags,
        label=label, nonce=nonce, image_tags=str(tags), service_marker=service_marker)))
    wrapper.write_text(PODMAN_HOOK)
    wrapper.chmod(0o700)
    with patch.dict(os.environ, PATH=str(shims) + os.pathsep + os.environ['PATH']):
        try:
            yield keys, replies, lambda: events.read_text().splitlines()
        finally:
            remove_images(tags, label, nonce)


def podman(*args):
    return subprocess.run(['podman', *args], text=True, capture_output=True, check=True).stdout.strip()


def sql(config, query):
    return podman('exec', sandbox.names(config)[0], 'ssh', '-F', '/run/profile-services/config',
                  'database.profile.internal', 'psql -v ON_ERROR_STOP=1 -U app -d app -Atc ' + shlex.quote(query))


def service_password(state):
    return json.loads((state / 'profile-services/client/connections.json').read_text())['database']['password']


def labelled(name, kind):
    listing = ['ps', '-aq', '--no-trunc'] if kind == 'container' else [kind, 'ls', '-q']
    return podman(*listing, '--filter', f'label={sandbox.LABEL}={name}').splitlines()


def assert_removed(service, name):
    assert not (service.state / name).exists(), f'{name} retained sandbox state'
    for kind in ('container', 'volume', 'network'):
        assert not labelled(name, kind), f'{name} retained {kind} resources'


def cleanup(service, name, log):
    try:
        if (service.state / name / 'config.json').exists():
            service.run(['delete', name], log)
    finally:
        # Cover a failed creation or deletion that left resources without config.json.
        with ExitStack() as remaining:
            for kind in ('network', 'volume', 'container'):
                def remove_owned(kind=kind):
                    for identifier in labelled(name, kind):
                        args = ['rm', '-f'] if kind == 'container' else [kind, 'rm']
                        podman(*args, identifier)
                remaining.callback(remove_owned)


def add_provider(folder, nonce, *, collision=False):
    folder.mkdir()
    (folder / 'provider.json').write_text(json.dumps({
        'version': 1, 'name': PROVIDER, 'entry': 'adapter.mjs',
        'settings': {'key': {'type': 'secret', 'label': 'Fixture credential'}},
        'inference': {'origin': 'https://127.0.0.1:18444', 'basePath': '/v1', 'auth': {'type': 'bearer'},
                      'operations': [{'method': 'POST', 'path': '/v1/chat/completions'}]}}))
    adapter = "export function run() { throw Error('Recipient Library adapter selected'); }"
    (folder / 'adapter.mjs').write_text(adapter if collision else ADAPTER)
    # Keep this run's provider/workspace image tags distinct from every existing tag.
    (folder / 'fixture-run').write_text(nonce)
    registry.add('provider', PROVIDER, str(folder))


def main():
    if os.getuid() == 0 or podman('info', '--format', '{{.Host.Security.Rootless}}') != 'true':
        raise RuntimeError('Run the settings-sharing fixture with rootless Podman.')
    with tempfile.TemporaryDirectory(prefix='factory-portable-') as tmp:
        root = Path(tmp)
        source, target = ('share-' + uuid4().hex[:10] for _ in range(2))
        nonce = uuid4().hex
        service_marker = SERVICE_MARKER + ' ' + nonce
        service = Service(root / 'state')
        for name in (source, target):
            (root / name).mkdir()
            (root / name / 'keep').write_text(name)
        sender_library = root / 'sender-library'
        provider = root / 'sender-provider'
        editable = root / 'editable'
        archive = root / 'custom.zip'

        def log(line):
            assert all(key not in line for key in keys.values()), 'Creation exposed a synthetic credential'
            print(line, flush=True)

        with upstream(root, (source, target), nonce, service_marker) as (keys, replies, events), ExitStack() as clean:
            for name in (source, target):
                clean.callback(cleanup, service, name, log)
            with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(sender_library)):
                add_provider(provider, nonce)
                draft = cli_lifecycle.complete_draft(dict(engine='podman', profile='developer-postgres',
                    workspace=str(root / source), options={'browser': False}, network='allowlist',
                    allowlist='', model_providers={PROVIDER: {}}), SimpleNamespace(name=source))
                draft['_provider_keys'] = {PROVIDER: keys['sender']}
                service.create(draft, None, log, cancellation=Creation())
                saved = service.config(source)
                assert events() == ['startup:fresh', 'request:sender'], events()
                assert podman('exec', sandbox.names(saved)[0], 'cat', RESULT) == replies['sender']
                builtin = root / 'builtin.zip'
                service.export_settings(source, builtin)
                with settings_archive.open_settings(builtin) as opened:
                    settings_transfer.inspect(opened)
                    assert opened.inputs['profile']['import_origin']['name'] == 'developer-postgres'
                    assert opened.inputs['profile']['import_origin']['matched_installed']
                builtin.unlink()

                service.run(['profile-fork', source, '--directory', str(editable)], log)
                manifest = editable / 'profile.json'
                manifest.write_text(json.dumps({**json.loads(manifest.read_text()), 'name': PROFILE}))
                context = editable / 'services/database'
                (context / 'portable-marker').write_text(service_marker)
                with (context / 'Dockerfile').open('a') as recipe:
                    recipe.write('\nCOPY portable-marker /opt/portable-marker\n')
                review = service.review_profile(source)
                assert review['replaced_services'] == ['database']
                service.run(['profile-apply', source, '--revision', review['revision']], log)
                saved = service.config(source)
                assert podman('exec', profile_services.container(saved, 'database'), 'cat', '/opt/portable-marker') == service_marker
                sql(saved, 'CREATE TABLE sender_only(value text)')
                podman('exec', sandbox.names(saved)[0], 'touch', HOME_MARKER)
                old_password = service_password(service.state / source)
                old_volume = profile_services.data_volume(saved, 'database', 'data')
                service.export_settings(source, archive)
                with zipfile.ZipFile(archive) as exported:
                    for member in exported.namelist():
                        data = exported.read(member)
                        assert not any(item.encode() in data for item in (old_password, keys['sender'], replies['sender'])), member

            with settings_archive.open_settings(archive) as opened:
                staged_profile = Path(opened.inputs['profile']['path'])
                assert settings_transfer.inspect(opened)['software'] == PROFILE
                service.run(['delete', source], log)
                assert_removed(service, source)
                archive.unlink()
                for folder in (provider, sender_library, editable):
                    shutil.rmtree(folder)
                with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(root / 'recipient-library')):
                    add_provider(root / 'recipient-provider', nonce, collision=True)
                    registry.add('profile', PROFILE, str(sandbox.ROOT / 'profiles/base'))
                    assert registry.resolve('profile', PROFILE) != staged_profile
                    values = settings_transfer.creation_settings(opened, {'workspace': str(root / target)})
                    draft = cli_lifecycle.complete_draft(values, SimpleNamespace(name=target), staged_inputs=opened.inputs)
                    before_failure = len(events())
                    draft['_provider_keys'] = {PROVIDER: keys['rejected']}
                    try:
                        service.create(draft, None, log, cancellation=Creation())
                    except ValueError as error:
                        assert 'HTTP 503' in str(error) and 'Synthetic provider temporarily unavailable' in str(error), str(error)
                    else:
                        raise AssertionError('Rejected provider setup unexpectedly succeeded')
                    assert events()[before_failure:] == ['startup:fresh', 'request:rejected'], events()
                    assert_removed(service, target)
                    assert (root / target / 'keep').read_text() == target
                    draft['_provider_keys'] = {PROVIDER: keys['recipient']}
                    service.create(draft, None, log, cancellation=Creation())
                    assert events()[before_failure:] == [
                        'startup:fresh', 'request:rejected', 'startup:fresh', 'request:recipient'], events()

            assert not staged_profile.exists()
            restored = service.config(target)
            dev = sandbox.names(restored)[0]
            assert podman('exec', dev, 'cat', RESULT) == replies['recipient']
            podman('exec', dev, 'test', '!', '-e', HOME_MARKER)
            assert podman('exec', profile_services.container(restored, 'database'), 'cat', '/opt/portable-marker') == service_marker
            assert sql(restored, "SELECT to_regclass('public.sender_only') IS NULL") == 't'
            sql(restored, 'CREATE TABLE recipient_only(value text)')
            assert sql(restored, "SELECT to_regclass('public.recipient_only') IS NOT NULL") == 't'
            assert old_password != service_password(service.state / target)
            assert old_volume != profile_services.data_volume(restored, 'database', 'data')
            assert Path(restored['profile']['path']).is_relative_to(service.state / target)
            assert Path(restored['model_providers'][0]['path']).is_relative_to(service.state / target)
        for name in (source, target):
            assert_removed(service, name)
            assert (root / name / 'keep').read_text() == name
        print('PASS independent imported software, provider request, private data, rollback, retry and cleanup', flush=True)


if __name__ == '__main__':
    main()

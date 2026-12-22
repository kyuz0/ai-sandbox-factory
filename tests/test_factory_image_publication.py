"""Exercise candidate builds, anonymous digest verification and the CI publication gate."""
from contextlib import nullcontext, redirect_stdout
from hashlib import sha256
import io
import importlib.util
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import types
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

from ai_sandbox_factory import sandbox_extensions
CHECKOUT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('factory_image_publisher', CHECKOUT / 'scripts/build_factory_images.py')
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)
spec = importlib.util.spec_from_file_location('prebuilt_image_fixture', CHECKOUT / 'tests/prebuilt_images_integration.py')
integration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(integration)
spec = importlib.util.spec_from_file_location('document_download_fixture', CHECKOUT / 'tests/document_tools_downloads.py')
document_downloads = importlib.util.module_from_spec(spec)
spec.loader.exec_module(document_downloads)


class DocumentDownloadHandoff(unittest.TestCase):
    def test_driver_delivers_its_source_and_requires_completion(self):
        receipt = json.dumps({'check': 'isolated build dependency download recovery', 'result': 'passed', 'requests': [{}, {}]}) + '\n'
        result = subprocess.CompletedProcess([], 0, receipt)
        with patch.object(document_downloads.subprocess, 'run', autospec=True, return_value=result) as run, \
                redirect_stdout(io.StringIO()):
            document_downloads.main(['--image', 'fixture-image'])
        command = run.call_args.args[0]
        self.assertIn('-i', command)
        self.assertEqual(command[-3:], ['fixture-image', '-', '--inside-image'])
        self.assertEqual(run.call_args.kwargs['input'], Path(document_downloads.__file__).read_text())

    def test_empty_or_unfinished_success_is_not_a_pass(self):
        for output in ('', '{}', '{"result":"running","requests":[{},{}]}', '{"check":"isolated build dependency download recovery","result":"passed","requests":"wrong type"}'):
            with self.subTest(output=output), \
                    patch.object(document_downloads.subprocess, 'run', autospec=True,
                                 return_value=subprocess.CompletedProcess([], 0, output)), \
                    self.assertRaisesRegex(ValueError, 'receipt|did not complete'):
                document_downloads.main(['--image', 'fixture-image'])

    def test_engine_failure_keeps_its_status_and_diagnostic(self):
        result = subprocess.CompletedProcess(['podman'], 125, 'Image lookup failed\n')
        with patch.object(document_downloads.subprocess, 'run', autospec=True, return_value=result), \
                redirect_stdout(io.StringIO()) as output, \
                self.assertRaises(subprocess.CalledProcessError) as raised:
            document_downloads.main(['--image', 'fixture-image'])
        self.assertEqual(raised.exception.returncode, 125)
        self.assertIn('Image lookup failed', output.getvalue())


class PublishedStockToolWiring(unittest.TestCase):
    def test_credential_image_recipes_and_smokes_cover_npm_removal(self):
        config = publisher.public_config()
        for role, directory in (('controller-codex', 'primary'), ('controller-claude', 'primary'),
                                ('controller-agy', 'primary'), ('advisor', 'advisor'), ('inference', 'inference')):
            with self.subTest(role=role):
                recipe = publisher.sandbox.ROOT / 'containers' / directory / 'Dockerfile'
                inputs = publisher.image_sources.recipe_inputs(config, role)
                self.assertTrue(any(item == recipe or item in recipe.parents for item in inputs))
                self.assertIn(publisher.NPM_ABSENT, publisher.SMOKE[role])
                self.assertNotIn(('npm', '--version'), publisher.SMOKE[role])
        for role in ('pi-common', 'pi-stock', 'native-common'):
            with self.subTest(role=role):
                self.assertIn(('npm', '--version'), publisher.SMOKE[role])
                self.assertNotIn(publisher.NPM_ABSENT, publisher.SMOKE[role])

    def test_npm_absence_smoke_rejects_commands_package_tree_and_dangling_links(self):
        shell, flags, script, label, *installed = publisher.NPM_ABSENT
        self.assertEqual(installed, ['/usr/local/bin/npm', '/usr/local/bin/npx', '/usr/local/lib/node_modules/npm'])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paths = [root / path.lstrip('/') for path in installed]
            for path in paths:
                path.parent.mkdir(parents=True, exist_ok=True)
            command = ['/bin/' + shell, flags, script, label, *paths]
            def smoke():
                return subprocess.run(command, env={'PATH': temp}, capture_output=True, text=True)
            self.assertEqual(smoke().returncode, 0)
            for path in paths:
                with self.subTest(path=path.name):
                    path.symlink_to(root / 'missing')
                    result = smoke()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(str(path), result.stderr)
                    path.unlink()
            paths[-1].mkdir()
            self.assertNotEqual(smoke().returncode, 0)
            paths[-1].rmdir()
            for name in ('npm', 'npx'):
                with self.subTest(command=name):
                    executable = root / name
                    executable.touch(mode=0o755)
                    result = smoke()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(name, result.stderr)
                    executable.unlink()

    def test_published_stock_mode_runs_knowledge_and_real_browser_checks(self):
        for enabled in (False,True):
            with self.subTest(enabled=enabled),tempfile.TemporaryDirectory() as temporary:
                module=types.ModuleType('frostpi_editor');module.check=Mock()
                with patch.dict(sys.modules,{'frostpi_editor':module}):
                    spec=importlib.util.spec_from_file_location('fresh_stock_fixture',CHECKOUT/'tests/fresh_sandbox.py')
                    fresh=importlib.util.module_from_spec(spec);spec.loader.exec_module(fresh)
                args=['fresh_sandbox.py','--image','exact-stock-digest','--code-server',temporary,'--output',temporary]
                if enabled:args.append('--stock-tools')
                with patch.object(sys,'argv',args), patch('settings_batch_ownership.check', autospec=True) as ownership, \
                        redirect_stdout(io.StringIO()):
                    fresh.main()
                ownership.assert_called_once_with('exact-stock-digest')
                self.assertEqual((Path(temporary) / 'image-reference.txt').read_text(), 'exact-stock-digest\n')
                calls = module.check.call_args_list
                expected = [
                    ('automatic-startup', {'full_width': True}, False),
                    ('project-and-folders', {'folder_access': True}, False),
                    ('project-and-folders-unprotected', {'folder_access': 'unprotected'}, False),
                    ('project-and-folders-native', {'folder_access': 'native'}, False),
                    ('settings-requests', {'settings_requests_check': True}, False),
                    ('file-references', {'file_references_check': True}, False),
                    ('session-controls', {'session_controls': True}, False),
                ]
                if enabled:
                    expected.extend([
                        ('local-knowledge', {'local_knowledge': 'endpoint'}, False),
                        ('browser-tool', {}, True),
                    ])
                self.assertCountEqual(
                    [(call.args[2].relative_to(temporary).as_posix(), call.kwargs, call.args[7]) for call in calls],
                    expected,
                )
                self.assertTrue(all(call.args[0] == 'exact-stock-digest' for call in calls))

    def test_candidate_index_matches_the_published_stock_recipe(self):
        from ai_sandbox_factory import image_sources, sandbox

        stock = publisher.public_config()
        key = image_sources.recipe(stock, 'pi-stock')
        reference = 'docker.io/kyuz0/ai-sandbox-factory-pi-stock@sha256:' + 'a' * 64
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            index = root / 'candidate.json'
            index.write_text(json.dumps({'version': 1, 'images': {key: {'linux/amd64': reference}}}))
            editor = types.ModuleType('frostpi_editor')
            editor.check = Mock()
            with patch.dict(sys.modules, {'frostpi_editor': editor}):
                spec = importlib.util.spec_from_file_location('fresh_stock_fixture', CHECKOUT / 'tests/fresh_sandbox.py')
                fresh = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(fresh)
            args = ['fresh_sandbox.py', '--candidate-index', str(index), '--output', temporary]
            with patch.object(sys, 'argv', args), patch.object(image_sources, 'INDEX', root / 'unused-index.json'), \
                    patch.object(fresh.browser_editor, 'checked_archive') as archive, \
                    patch('settings_batch_ownership.check', autospec=True) as ownership, \
                    patch.object(image_sources, 'ensure', return_value=reference) as ensure, redirect_stdout(io.StringIO()):
                fresh.main()
            ownership.assert_called_once_with(reference)
            self.assertEqual((root / 'image-reference.txt').read_text(), reference + '\n')
            archive.assert_not_called()
            ensure.assert_called_once()
            config, role, fallback = ensure.call_args.args
            self.assertEqual((role, fallback), ('pi-stock', None))
            self.assertEqual(config['profile']['digest'], sandbox.tree_digest(Path(stock['profile']['path'])))
            self.assertCountEqual(
                [(call.args[2], call.args[0], call.args[1]) for call in editor.check.call_args_list],
                [(root / name, reference, None) for name in
                 ('automatic-startup', 'project-and-folders', 'project-and-folders-unprotected',
                  'project-and-folders-native', 'settings-requests', 'file-references', 'session-controls')],
            )

            alternate_output = root / 'missing-platform'
            args[-1] = str(alternate_output)
            index.write_text(json.dumps({'version': 1, 'images': {key: {'linux/arm64': reference}}}))
            editor.check.reset_mock()
            with patch.object(sys, 'argv', args), patch.object(image_sources, 'INDEX', index), \
                    patch('settings_batch_ownership.check', autospec=True) as ownership, \
                    patch.object(image_sources, '_platform', return_value='linux/amd64'):
                with self.assertRaisesRegex(ValueError, 'linux/amd64') as error:
                    fresh.main()
            self.assertIn(str(index), str(error.exception))
            self.assertIn(key, str(error.exception))
            editor.check.assert_not_called()
            ownership.assert_not_called()
            self.assertFalse((alternate_output / 'image-reference.txt').exists())


class NativeCandidateFixture(unittest.TestCase):
    def test_build_and_cleanup_use_tags_from_the_exact_fixture_repository(self):
        spec = importlib.util.spec_from_file_location('native_fixture', CHECKOUT / 'tests/native_image_candidates.py')
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        built = []

        def build(config, target):
            self.assertEqual(config['primary_agent'], 'codex')
            built.extend([target, fixture.sandbox.stage_image(target, '-base')])

        def list_images(command, *, text):
            self.assertEqual(command, ['podman', 'images', '--format', '{{.Repository}}:{{.Tag}}'])
            repository, tag = built[0].rsplit(':', 1)
            self.assertTrue(tag)
            return '\n'.join([built[0], repository + '-other:' + tag, built[1]])

        with tempfile.TemporaryDirectory() as temporary:
            index = Path(temporary) / 'images.lock.json'
            with patch.object(fixture.image_sources, 'INDEX', index), \
                    patch.object(fixture.publisher, 'verify_index', return_value={'controller-codex': {'reference': 'fixture'},'connector':{'image_id':'fixture-receiver'}}), \
                    patch.object(fixture.primary_workspace, 'build', side_effect=build), \
                    patch('settings_requests_clients.check') as requests, \
                    patch.object(subprocess, 'check_output', side_effect=list_images), \
                    patch.object(subprocess, 'run') as run, redirect_stdout(io.StringIO()):
                fixture.check(index, 'codex')
                requests.assert_called_once_with(built[0],None,'codex',installed=True,receiver_id='fixture-receiver',model_image='fixture',output=Path('/tmp/factory-native-request-codex'))
        self.assertEqual(len(run.call_args_list), 2)
        self.assertEqual(run.call_args_list[0].args[0][-2:], ['--image', 'codex=' + built[0]])
        self.assertEqual(run.call_args_list[1].args[0], ['podman', 'rmi', *built])


class PrebuiltFixtureIdentity(unittest.TestCase):
    def test_fixture_uses_podman_container_identity_on_a_different_host_uid(self):
        from ai_sandbox_factory import creation, sandbox
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(sandbox.os, 'getuid', return_value=1001), \
                    patch.object(sandbox.os, 'getgid', return_value=1002), \
                    patch.object(sandbox.operation_locks, 'private_runtime_dir', return_value=root), \
                    patch.object(sandbox, 'choose_engine', return_value='podman'), \
                    patch.object(sandbox.host_platform, 'check_engine', return_value=None), \
                    patch.object(creation, 'resource_conflicts'), \
                    patch.object(sandbox.host_platform, 'is_mac', return_value=False), \
                    patch.object(sandbox.host_platform, 'check_local_engine', autospec=True) as engine, \
                    redirect_stdout(io.StringIO()):
                config = integration.build_configuration(root)
            self.assertEqual((config['uid'], config['gid']), (1000, 1000))
            self.assertEqual(config['image_refs'], {})
            engine.assert_called_once_with('podman')
            published = publisher.public_config()
            for role in ('pi-common', 'pi-stock', 'ssh', 'native-common'):
                with self.subTest(role=role):
                    self.assertEqual(publisher.image_sources.recipe(config, role),
                                     publisher.image_sources.recipe(published, role))


class FakeEngine:
    def __init__(self):
        self.commands = []
        self.images = {}
        self.registry = {}
        self.fail = ''
        self.bad_pull = ''

    def run(self, argv, *, capture=False, check=True, **kwargs):
        command = list(map(str, argv))
        self.commands.append(command)
        engine, operation, *arguments = command
        assert engine == 'podman', command
        if operation == 'info':
            return subprocess.CompletedProcess(command, 0, 'amd64')
        if operation == 'build':
            if self.fail == 'build':
                raise subprocess.CalledProcessError(2, command)
            tag = arguments[arguments.index('-t') + 1]
            image_id = sha256(tag.encode()).hexdigest()
            data = {'Id': image_id, 'Os': 'linux', 'Architecture': 'amd64', 'RepoDigests': []}
            self.images[tag] = self.images[image_id] = data
        elif operation == 'image':
            assert arguments[0] == 'inspect', command
            image = self.images.get(arguments[1])
            if image is None:
                assert not check, command
                return subprocess.CompletedProcess(command, 1, '', 'Image not found')
            return subprocess.CompletedProcess(command, 0, json.dumps([image]))
        elif operation == 'run':
            assert '--network=none' in arguments and '--pull=never' in arguments
            image = arguments[arguments.index('--entrypoint') + 2]
            assert image in self.images, command
            phase = 'registry-smoke' if '@' in image else 'local-smoke'
            if self.fail == phase:
                raise subprocess.CalledProcessError(9, command)
        elif operation == 'push':
            if self.fail == 'push':
                raise subprocess.CalledProcessError(3, command)
            image_id, destination = arguments[-2:]
            repository = destination.removeprefix('docker://').rsplit(':', 1)[0]
            digest = 'sha256:' + sha256(('manifest-' + image_id).encode()).hexdigest()
            self.registry[repository + '@' + digest] = self.images[image_id]
            Path(arguments[arguments.index('--digestfile') + 1]).write_text(
                'not-a-digest' if self.fail == 'digest' else digest)
        elif operation == 'pull':
            option, auth_path, reference = arguments
            assert option == '--authfile', command
            authfile = Path(auth_path)
            assert json.loads(authfile.read_text()) == {'auths': {}}
            if self.fail == 'pull':
                raise subprocess.CalledProcessError(4, command)
            image = {**self.registry[reference], 'RepoDigests': [reference]}
            if self.bad_pull == 'id':
                image['Id'] = 'd' * 64
            elif self.bad_pull == 'digest':
                image['RepoDigests'] = []
            elif self.bad_pull == 'architecture':
                image['Architecture'] = 'arm64'
            self.images[reference] = image
        else:
            raise AssertionError(f'Unexpected Podman command {command}')
        versions = ''
        if operation == 'run' and '--version' in arguments:
            executable = arguments[arguments.index('--entrypoint') + 1]
            pins = json.loads((publisher.sandbox.ROOT / 'containers/primary/agent-versions.json').read_text())
            versions = ' '.join([publisher.sandbox.PI_VERSION, publisher.browser_editor.VERSION,
                                 *(pin['version'] for pin in pins.values()), re.search(r'^ARG NPM_VERSION=(\S+)$', (publisher.sandbox.ROOT / 'containers/dev/Dockerfile').read_text(), re.M).group(1), re.search(r'aws-cli:([\d.]+)', (publisher.sandbox.ROOT / 'containers/aws-access/client/Dockerfile').read_text()).group(1)])
        return subprocess.CompletedProcess(command, 0, versions)


class FactoryImagePublication(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / 'result.json'
        self.engine = FakeEngine()
        self.enterContext(patch.object(publisher.sandbox, 'run', self.engine.run))
        self.downloads = self.enterContext(patch.object(publisher, 'check_document_downloads', autospec=True))
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(self.root / 'cache')))
        self.enterContext(redirect_stdout(io.StringIO()))
        publisher.image_sources._platform.cache_clear()
        self.addCleanup(publisher.image_sources._platform.cache_clear)

    def execute(self, *args):
        publisher.main(['--output', str(self.output), *map(str, args)])
        return json.loads(self.output.read_text())

    def test_hosted_package_installs_use_ubuntu_sources_including_playwright(self):
        paths = [CHECKOUT / f'.github/workflows/{name}.yml' for name in ('checks', 'images', 'maintenance')]
        paths.append(CHECKOUT / '.github/actions/setup-release-inspection/action.yml')
        for path in paths:
            workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
            jobs = workflow.get('jobs', {'composite': workflow.get('runs')})
            installs = 0
            for name, job in jobs.items():
                isolated = False
                for step in job.get('steps', []):
                    if step.get('uses') == './.github/actions/setup-ubuntu-apt':
                        isolated = True
                    command = step.get('run', '')
                    if 'apt-get update' in command or 'playwright install --with-deps' in command:
                        self.assertTrue(isolated, (path, name))
                        installs += 1
            self.assertGreater(installs, 0, path)

    def test_local_build_emits_only_tested_local_ids(self):
        config = publisher.public_config()
        self.assertEqual(config['common']['path'], str(publisher.sandbox.ROOT / 'containers/dev'))
        self.assertEqual(config['profile']['path'], str(publisher.sandbox.ROOT / 'profiles/base'))
        self.assertEqual((config['uid'], config['gid'], config['image_source']), (1000, 1000, 'local'))
        result = self.execute('--roles', 'gateway', 'inference')
        self.assertEqual(set(result), {'platform', 'local_images'})
        self.assertEqual(result['platform'], publisher.PLATFORM)
        self.assertEqual([row['role'] for row in result['local_images']], ['gateway', 'inference'])
        for row in result['local_images']:
            self.assertEqual(row['recipe'], publisher.image_sources.recipe(config, row['role']))
            smoke = [args for args in self.engine.commands if args[1] == 'run' and row['image_id'] in args]
            self.assertEqual(len(smoke), len(publisher.SMOKE[row['role']]))
        self.assertFalse(any(args[1] in ('tag', 'push', 'pull', 'login') for args in self.engine.commands))

    def test_every_public_recipe_runs_its_builder_and_offline_smoke(self):
        archive = self.root / 'code-server.tar.gz'
        archive.write_bytes(b'fixture data for the synthetic engine')
        with patch.object(sandbox_extensions, 'build_contexts', return_value=nullcontext([])), \
                patch.object(publisher.browser_editor, 'checked_archive', return_value=archive):
            report = self.execute('--cache', self.root / 'cache')
        local = {row['role']: row for row in report['local_images']}
        self.assertEqual(set(local), set(publisher.SMOKE))
        self.downloads.assert_called_once_with(local['pi-common']['image_id'])
        for role, row in local.items():
            with self.subTest(role=role):
                commands = [args for args in self.engine.commands if args[1] == 'run' and row['image_id'] in args]
                self.assertEqual(len(commands), len(publisher.SMOKE[role]))

    def test_failed_build_dependency_download_stops_publication(self):
        self.downloads.side_effect = subprocess.CalledProcessError(1, ['document-download-check'])
        with patch.object(sandbox_extensions, 'build_contexts', return_value=nullcontext([])), \
                self.assertRaises(subprocess.CalledProcessError):
            self.execute('--roles', 'pi-common', '--publish')
        self.assertFalse(any(command[1] == 'push' for command in self.engine.commands))
        self.assertFalse(self.output.exists())

    def test_published_index_uses_registry_manifests_pulled_anonymously_and_smoked(self):
        auth = self.root / 'private-login.json'
        auth.write_text('{"auths":{"docker.io":{"auth":"synthetic-private-token"}}}')
        self.enterContext(patch.dict(os.environ, REGISTRY_AUTH_FILE=str(auth)))
        result = self.execute('--roles', 'gateway', 'inference', '--publish', '--push-authfile', auth)
        self.assertEqual(set(result), {'version', 'images'})
        self.assertEqual(result['version'], 1)
        self.assertEqual(len(result['images']), 2)
        local_last = max(i for i, args in enumerate(self.engine.commands)
                         if args[1] == 'run' and not any('@sha256:' in arg for arg in args))
        first_push = next(i for i, args in enumerate(self.engine.commands) if args[1] == 'push')
        self.assertGreater(first_push, local_last)
        for role in ('gateway', 'inference'):
            key = publisher.image_sources.recipe(publisher.public_config(), role)
            reference = result['images'][key][publisher.PLATFORM]
            self.assertIn(reference, self.engine.registry)
            self.assertNotEqual(reference.split('@sha256:')[1], self.engine.registry[reference]['Id'])
            pull = next(i for i, args in enumerate(self.engine.commands) if args[1] == 'pull' and reference in args)
            smokes = [i for i, args in enumerate(self.engine.commands) if args[1] == 'run' and reference in args]
            self.assertEqual(len(smokes), len(publisher.SMOKE[role]))
            self.assertGreater(min(smokes), pull)
        verification_start = len(self.engine.commands)
        verified = publisher.verify_index(self.output, ['gateway', 'inference'])
        self.assertCountEqual([args[-1] for args in self.engine.commands[verification_start:] if args[1] == 'pull'],
                              [verified[role]['reference'] for role in ('gateway', 'inference')])
        for args in self.engine.commands:
            self.assertEqual(str(auth) in args, args[1] == 'push')
            self.assertNotIn('synthetic-private-token', ' '.join(args))
        self.assertNotIn('synthetic-private-token', self.output.read_text())

    def test_failed_build_smoke_or_publication_leaves_no_candidate_file(self):
        for phase in ('build', 'local-smoke', 'push', 'digest', 'pull', 'registry-smoke'):
            with self.subTest(phase=phase):
                self.engine.fail = phase
                self.engine.commands.clear()
                with self.assertRaises((subprocess.CalledProcessError, ValueError)):
                    self.execute('--roles', 'gateway', '--publish')
                self.assertFalse(self.output.exists())
                if phase in ('build', 'local-smoke'):
                    self.assertFalse(any(args[1] == 'push' for args in self.engine.commands))
        self.engine.fail = ''
        for mismatch in ('id', 'digest', 'architecture'):
            with self.subTest(mismatch=mismatch):
                self.engine.bad_pull = mismatch
                with self.assertRaisesRegex(ValueError, 'Pulled|platform'):
                    self.execute('--roles', 'gateway', '--publish')
                self.assertFalse(self.output.exists())

    def test_a_source_change_during_the_build_prevents_publication(self):
        source = self.root / 'gateway-source'
        source.mkdir()
        dockerfile = source / 'Dockerfile'
        original_inputs = publisher.image_sources.recipe_inputs
        def inputs(config, role):
            return [source] if role == 'gateway' else original_inputs(config, role)
        for phase, error in (('build', 'gateway image sources changed'),
                             ('run', 'gateway recipe changed')):
            with self.subTest(phase=phase):
                dockerfile.write_text('FROM original\n')
                self.engine.commands.clear()
                def change_sources(argv, **kwargs):
                    result = self.engine.run(argv, **kwargs)
                    if argv[1] == phase:
                        dockerfile.write_text('FROM changed\n')
                    return result
                with patch.object(publisher.image_sources, 'recipe_inputs', side_effect=inputs), \
                        patch.object(publisher.sandbox, 'run', side_effect=change_sources):
                    with self.assertRaisesRegex(ValueError, error):
                        self.execute('--roles', 'gateway', '--publish')
                self.assertFalse(self.output.exists())
                self.assertFalse(any(args[1] == 'push' for args in self.engine.commands))

    def test_merge_requires_same_checkout_role_platform_and_registry_digest(self):
        folder = self.root / 'fragments'
        folder.mkdir()
        for role in ('gateway', 'inference'):
            fragment = self.execute('--roles', role, '--publish')
            (folder / (role + '.json')).write_text(json.dumps(fragment))
        self.engine.commands.clear()
        merged = self.execute('--roles', 'gateway', 'inference', '--merge-fragments', folder)
        self.assertEqual(set(merged['images']), {publisher.image_sources.recipe(publisher.public_config(), role)
                                                 for role in ('gateway', 'inference')})
        self.assertEqual(self.engine.commands, [])
        key = publisher.image_sources.recipe(publisher.public_config(), 'gateway')
        for bad in ({'local_images': []}, {'version': 1, 'images': {'stale': {}}},
                    {'version': 1, 'images': {key: {'linux/arm64': 'other'}}},
                    {'version': 1, 'images': {key: {publisher.PLATFORM: publisher.REPOSITORY + 'gateway:latest'}}},
                    {'version': 1, 'images': {key: {publisher.PLATFORM: publisher.REPOSITORY + 'ssh@sha256:' + '4' * 64}}}):
            with self.subTest(bad=bad):
                (folder / 'gateway.json').write_text(json.dumps(bad))
                with self.assertRaisesRegex(ValueError, 'gateway.json'):
                    self.execute('--roles', 'gateway', '--merge-fragments', folder)
                self.assertEqual(json.loads(self.output.read_text()), merged)

    def test_publication_requires_trusted_ref_and_explicit_candidate_proof(self):
        path = CHECKOUT / '.github/workflows/images.yml'
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(workflow['on']), {'push', 'workflow_call', 'workflow_dispatch'})
        self.assertEqual(workflow['on']['push'], {'tags': ['image-candidate-*']})
        self.assertEqual(workflow['on']['workflow_dispatch']['inputs']['publish']['default'], 'false')
        plan = workflow['jobs']['plan']
        build = workflow['jobs']['candidate']
        reuse = workflow['jobs']['reuse']
        index = workflow['jobs']['candidate-index']
        self.assertEqual(plan['if'], "github.event.deleted != true && inputs.notification_run_id == ''")
        gate = ("(github.event_name == 'push' && startsWith(github.ref, 'refs/tags/image-candidate-')) || "
                "((github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/image-maintenance-test-') || "
                "(github.event_name == 'workflow_dispatch' && startsWith(github.ref, 'refs/heads/codex/image-maintenance-staging-') && inputs.reuse_from != '')) && inputs.publish)")
        self.assertEqual(plan['env']['PUBLISH'], '${{ ' + gate + ' }}')
        guard = plan['steps'][0]
        self.assertIn("github.ref != 'refs/heads/main'", guard['if'])
        for ref, proof, accepted in [
            ('refs/heads/codex/image-maintenance-staging-123-1', 'a' * 40, True),
            ('refs/heads/arbitrary', 'a' * 40, False),
            ('refs/heads/codex/image-maintenance-staging-123-1', '', False),
            ('refs/heads/codex/image-maintenance-staging-123-1', 'main', False),
            ('refs/heads/codex/image-maintenance-staging-unverified', 'a' * 40, False),
        ]:
            with self.subTest(ref=ref, proof=proof):
                checked = subprocess.run(['bash', '-c', guard['run']],
                    env={**os.environ, 'GITHUB_REF': ref, 'REUSE_FROM': proof}, capture_output=True, text=True)
                self.assertEqual(checked.returncode == 0, accepted, checked.stderr)
        self.assertEqual(build['env']['PUBLISH'], '${{ needs.plan.outputs.publish }}')
        self.assertEqual(build['if'], "needs.plan.outputs.build_count != '0'")
        self.assertEqual(build['strategy']['matrix'], '${{ fromJSON(needs.plan.outputs.matrix) }}')
        self.assertNotIn('common_parent', plan['outputs'])
        self.assertNotIn('COMMON_PARENT', build['env'])
        upload_plan = next(step for step in plan['steps'] if step.get('uses', '').startswith('actions/upload-artifact@'))
        self.assertEqual(upload_plan['if'], 'success()')
        download_plan = next(step for step in build['steps'] if step.get('uses', '').startswith('actions/download-artifact@'))
        self.assertEqual(download_plan['with']['name'], upload_plan['with']['name'])
        build_step = next(step for step in build['steps'] if 'plan_factory_images.py build' in step.get('run', ''))
        self.assertLess(build['steps'].index(download_plan), build['steps'].index(build_step))
        self.assertIn('--plan "$RUNNER_TEMP/reused/plan.json"', build_step['run'])
        self.assertEqual(reuse['if'], "needs.plan.outputs.reuse_count != '0'")
        self.assertEqual(set(index['needs']), {'plan', 'reuse', 'candidate'})
        for requirement in ("needs.plan.result == 'success'", "needs.plan.outputs.publish == 'true'",
                            "needs.reuse.result == 'success'", "needs.candidate.result == 'success'",
                            "needs.plan.outputs.reuse_count == '0' && needs.reuse.result == 'skipped'",
                            "needs.plan.outputs.build_count == '0' && needs.candidate.result == 'skipped'"):
            self.assertIn(requirement, index['if'])
        for task in (plan, build, reuse, index):
            checkout = next(step for step in task['steps'] if step.get('uses', '').startswith('actions/checkout@'))
            self.assertEqual(checkout['with']['ref'], '${{ inputs.ref || github.sha }}' if task is plan
                             else '${{ needs.plan.outputs.source_commit }}')
            self.assertEqual(checkout['with']['persist-credentials'], 'false')
            protected = [step for step in task['steps'] if 'secrets.' in str(step)]
            if task in (plan, build):
                self.assertEqual(len(protected), 1)
                self.assertEqual(protected[0]['if'],
                                 "(github.event_name == 'push' || github.event_name == 'schedule' || "
                                 "github.event_name == 'workflow_dispatch') && (env.PUBLISH == 'true' || "
                                 "(github.repository == 'kyuz0/ai-sandbox-factory' && (github.ref == 'refs/heads/main' || "
                                 "startsWith(github.ref, 'refs/tags/image-maintenance-test-'))))")
                self.assertEqual(set(protected[0]['env']), {'DOCKERHUB_USERNAME', 'DOCKERHUB_TOKEN'})
            else:
                self.assertFalse(protected)
        self.assertEqual(plan['permissions'], {'contents': 'read', 'actions': 'read'})
        self.assertEqual(workflow['permissions'], {'contents': 'read'})

    def test_docker_hub_login_reaches_ci_builders_and_resolvers(self):
        workflows = {name: yaml.load((CHECKOUT / f'.github/workflows/{name}.yml').read_text(), Loader=yaml.BaseLoader)
                     for name in ('checks', 'images', 'maintenance')}
        secrets = {key: '${{ secrets.' + key + ' }}' for key in ('DOCKERHUB_USERNAME', 'DOCKERHUB_TOKEN')}
        self.assertEqual(workflows['maintenance']['jobs']['verify']['secrets'], secrets)
        self.assertEqual(set(workflows['checks']['on']['workflow_call']['secrets']), set(secrets))
        for workflow, job, tool, target in (
                ('checks', 'fresh-sandbox', 'podman', 'python tests/fresh_sandbox.py'),
                ('checks', 'prebuilt-images', 'podman', 'python tests/prebuilt_images_integration.py'),
                ('checks', 'released-upgrade', 'podman', 'python tests/container_updates_lifecycle.py'),
                ('images', 'plan', 'skopeo', 'plan_factory_images.py plan'),
                ('images', 'candidate', 'podman', 'plan_factory_images.py build'),
                ('maintenance', 'daily-check', 'skopeo', 'update_image_dependencies.py --output'),
                ('maintenance', 'prepare', 'skopeo', 'update_image_dependencies.py --apply')):
            with self.subTest(workflow=workflow, job=job):
                steps = workflows[workflow]['jobs'][job]['steps']
                login = next(step for step in steps if f'{tool} login' in step.get('run', ''))
                consumer = next(step for step in steps if target in step.get('run', ''))
                self.assertLess(steps.index(login), steps.index(consumer))
                self.assertEqual(login['env'], secrets)
                if workflow == 'checks':
                    self.assertEqual(login['if'],
                                     "github.repository == 'kyuz0/ai-sandbox-factory' && "
                                     "(github.event_name == 'push' || github.event_name == 'schedule' || "
                                     "github.event_name == 'workflow_dispatch') && (github.ref == 'refs/heads/main' || "
                                     "startsWith(github.ref, 'refs/tags/image-maintenance-test-'))")
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    environment = root / 'github-env'
                    shell = f'{tool}() {{ printf "%s\\n" "$@" > "$RUNNER_TEMP/args"; cat > "$RUNNER_TEMP/stdin"; }}'
                    test_env = {**os.environ, 'DOCKERHUB_USERNAME': 'fixture', 'DOCKERHUB_TOKEN': 'fixture-password',
                                'RUNNER_TEMP': temporary, 'GITHUB_ENV': str(environment)}
                    command = ['bash', '-euo', 'pipefail', '-c', shell + '\n' + login['run']]
                    for key in secrets:
                        with self.subTest(missing=key):
                            failed = subprocess.run(command, env={**test_env, key: ''}, capture_output=True, text=True)
                            self.assertNotEqual(failed.returncode, 0)
                            self.assertIn(f'Set the {key} GitHub Actions secret', failed.stderr)
                            self.assertNotIn('fixture-password', failed.stdout + failed.stderr)
                            self.assertFalse((root / 'args').exists())
                            self.assertFalse(environment.exists())
                    result = subprocess.run(command, env=test_env, capture_output=True, text=True, check=True)
                    variable, path = environment.read_text().strip().split('=', 1)
                    self.assertEqual(variable, 'REGISTRY_AUTH_FILE')
                    self.assertEqual(Path(path).parent, root)
                    self.assertEqual((root / 'args').read_text().splitlines(),
                                     ['login', '--authfile', path, '--username', 'fixture', '--password-stdin', 'docker.io'])
                    self.assertEqual((root / 'stdin').read_text(), 'fixture-password')
                    self.assertNotIn('fixture-password', result.stdout + result.stderr + environment.read_text())

    def test_prebuilt_lifecycle_has_a_separate_runner_and_is_required(self):
        workflow = yaml.load((CHECKOUT / '.github/workflows/checks.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertIn('tests/**', workflow['on']['push']['paths'])
        jobs = workflow['jobs']
        discovery = next(step for step in jobs['fresh-sandbox']['steps'] if 'check_gufo_discovery.mjs' in step.get('run', ''))
        self.assertIn('/tmp/factory-fresh-sandbox/image-reference.txt', discovery['run'])
        self.assertIn('--pull=never --network none', discovery['run'])
        self.assertNotIn('/opt/pi-local-model-manager', discovery['run'])
        prebuilt = jobs['prebuilt-images']
        commands = [step.get('run', '') for step in prebuilt['steps']]
        lifecycle = [command for command in commands if 'tests/prebuilt_images_integration.py' in command]
        self.assertEqual(len(lifecycle), 1)
        for flag in ('--profiles', '--recovery', '--interfaces'):
            self.assertIn(flag, lifecycle[0])
        self.assertEqual(workflow['on']['workflow_dispatch']['inputs']['published_candidates']['default'], 'false')
        self.assertEqual(prebuilt['env']['CANDIDATE_INDEX_FILE'], jobs['fresh-sandbox']['env']['CANDIDATE_INDEX_FILE'])
        prefix = lifecycle[0].split('PYTHONPATH=tests:. python')[0]
        for source, expected in [('', ['--recovery']), ('fixture-candidates.json', ['--candidate-index', 'fixture-candidates.json'])]:
            with self.subTest(source=source):
                result = subprocess.run(['bash', '-c', prefix + '\nprintf "%s\\n" "${args[@]}"'],
                    env={**os.environ, 'CANDIDATE_INDEX_FILE': source}, capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout.splitlines(), expected)
        self.assertFalse(any('tests/prebuilt_images_integration.py' in step.get('run', '')
                             for step in jobs['fresh-sandbox']['steps']))
        self.assertIn('prebuilt-images', jobs['test']['needs'])
        self.assertIn('needs.prebuilt-images.result', jobs['test']['steps'][0]['run'])
        self.assertCountEqual(jobs['release']['needs'], ['test', 'release-preflight'])
        self.assertIn("needs.release-preflight.outputs.package_changed == 'true'", jobs['release']['if'])

    def test_request_runtime_checks_gate_release_from_the_installed_package(self):
        workflow = yaml.load((CHECKOUT / '.github/workflows/checks.yml').read_text(), Loader=yaml.BaseLoader)
        jobs = workflow['jobs']
        for fixture, key, condition in (
            ('browser_settings_requests.py', 'fresh-sandbox', "steps.fresh.outcome == 'success'"),
            ('settings_requests_lifecycle.py', 'released-upgrade', "steps.verification.outputs.reused != 'true'"),
        ):
            step = next(step for step in jobs[key]['steps'] if fixture in step.get('run', ''))
            self.assertNotEqual(step.get('continue-on-error'), 'true')
            self.assertIn(condition, step['if'])
            self.assertIn(key, jobs['test']['needs'])
            self.assertIn(f'needs.{key}.result', jobs['test']['steps'][0]['run'])
            if fixture == 'settings_requests_lifecycle.py':
                self.assertIn('cd /tmp', step['run'])
                self.assertIn('/tmp/factory-cli-installed/bin/python', step['run'])
                self.assertIn('pip install --no-deps /tmp/factory-cli-wheel/*.whl', step['run'])
                self.assertNotIn('PYTHONPATH="$GITHUB_WORKSPACE:', step['run'])

    def test_production_receiver_hosted_clients_and_both_upgrade_paths_gate_release(self):
        workflow=yaml.load((CHECKOUT/'.github/workflows/checks.yml').read_text(),Loader=yaml.BaseLoader)
        steps=workflow['jobs']['fresh-sandbox']['steps']
        networking=next(step for step in steps if 'check_model_gateway' in step.get('run',''))
        creation=next(step for step in steps if 'tests/fresh_sandbox.py' in step.get('run',''))
        self.assertLess(steps.index(networking),steps.index(creation))
        self.assertNotEqual(networking.get('continue-on-error'),'true')
        runtime=next(step for step in steps if 'tests/hosted_container.py' in step.get('run',''))
        self.assertIn('tests/settings_requests_receiver.py',runtime['run'])
        self.assertIn('--installed',runtime['run'])
        self.assertNotIn('--code-server',runtime['run'])
        self.assertNotEqual(runtime.get('continue-on-error'),'true')
        upgrades=next(step for step in steps if 'tests/container_updates_lifecycle.py' in step.get('run',''))
        for value in ('refs/tags/test-fixture-settings-requests-v1','--previous-request-source'):
            self.assertIn(value,upgrades['run'])
        self.assertNotEqual(upgrades.get('continue-on-error'),'true')
        self.assertNotIn('--previous-image',upgrades['run'])
        released=workflow['jobs']['released-upgrade']
        self.assertEqual(released.get('needs'), 'release-preflight')
        self.assertEqual(released['env']['CANDIDATE_INDEX_FILE'],workflow['jobs']['fresh-sandbox']['env']['CANDIDATE_INDEX_FILE'])
        checkout=next(step for step in released['steps'] if step.get('uses','').startswith('actions/checkout@'))
        self.assertEqual(checkout['with']['fetch-depth'],'0')
        upgrade=next(step for step in released['steps'] if 'tests/container_updates_lifecycle.py' in step.get('run',''))
        for value in ('--image "$image"','--candidate-index "$index"','--previous-image','--previous-common'):
            self.assertIn(value,upgrade['run'])
        self.assertNotIn('image-reference.txt',upgrade['run'])
        self.assertNotEqual(upgrade.get('continue-on-error'),'true')
        subprocess.run(['bash','-n'],input=upgrade['run'],text=True,check=True)
        self.assertIn('released-upgrade',workflow['jobs']['test']['needs'])
        self.assertIn('needs.released-upgrade.result',workflow['jobs']['test']['steps'][0]['run'])
        self.assertTrue(any(step.get('if')=='always()' and 'podman system df' in step.get('run','')
                            for step in released['steps']))

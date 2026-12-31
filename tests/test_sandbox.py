from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import sandbox


class LifecycleTestCase(unittest.TestCase):
    """Core lifecycle fixtures exclude companions, tested in their own suites."""
    def setUp(self):
        from ai_sandbox_factory import request_access
        for name in ('prepare', 'disable', 'forget'):
            patcher = patch.object(request_access, name, return_value=[])
            patcher.start(); self.addCleanup(patcher.stop)
        patcher=patch.object(sandbox.inference,'up');patcher.start();self.addCleanup(patcher.stop)
        for module in (sandbox.sandbox_advisors, sandbox.sandbox_ssh, sandbox.inference):
            for name in ('check_ownership', 'down', 'delete_volumes'):
                patcher=patch.object(module,name)
                patcher.start();self.addCleanup(patcher.stop)
        for name in ('check_ownership', 'up', 'down', 'delete_volume'):
            patcher = patch.object(sandbox.repository_access, name)
            patcher.start(); self.addCleanup(patcher.stop)


class PolicyTests(unittest.TestCase):
    def test_credential_roots_follow_saved_parser_support_and_include_read_only_mounts(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            source = state / 'saved-common/security/config'
            source.mkdir(parents=True)
            workspace = state / 'workspace'; workspace.mkdir()
            config = {'name':'fixture','engine':'podman','workspace':str(workspace),
                      'common':{'path':str(source.parent.parent)},
                      'profile':sandbox.load_profile('base'),
                      'extra_folders':[{'name':'reference','source':str(state / 'data'),'read_only':True}]}
            for supported in (False, True):
                filesystem = {'credentialRoots':[]} if supported else {}
                sandbox.write_json(source / 'sandbox.json', {'filesystem':filesystem})
                sandbox.prepare_options(config,state)
                current = json.loads((state / 'runtime-config/sandbox.json').read_text())['filesystem']
                self.assertEqual('credentialRoots' in current, supported)
                if supported:
                    self.assertEqual(current['credentialRoots'], ['/workspace','/mnt/reference'])
                self.assertNotIn('/mnt/reference',current['additionalWriteRoots'])
                self.assertIn('/tmp',current['additionalWriteRoots'])

    def test_network_update_preserves_dev_and_rolls_back_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)
            (state/'allowlist.txt').write_text('example.com:443')
            (state/'squid.conf').write_text('old policy')
            (state/'runtime-config').mkdir()
            (state/'runtime-config/sandbox.json').write_text('{}')
            inode=(state/'squid.conf').stat().st_ino
            config={'name':'test','engine':'podman','network':'allowlist'}
            with patch.object(sandbox,'inspect',return_value={'State':{'Running':True}}), patch.object(sandbox,'restart_existing') as restart, patch.object(sandbox,'ensure_gateway') as ready:
                sandbox.update_network(config,state,'pypi.org:443')
                restart.assert_called_once_with(config,sandbox.names(config)[1])
                self.assertEqual((state/'squid.conf').stat().st_ino,inode)
                self.assertEqual((state/'allowlist.txt').read_text(),'pypi.org:443')
                self.assertEqual(json.loads((state/'runtime-config/sandbox.json').read_text())['network']['allowedDomains'],['pypi.org:443'])
                ready.side_effect=[RuntimeError('failed'),None]
                with self.assertRaises(RuntimeError):sandbox.update_network(config,state,'files.pythonhosted.org:443')
                self.assertEqual((state/'allowlist.txt').read_text(),'pypi.org:443')
                self.assertEqual(json.loads((state/'runtime-config/sandbox.json').read_text())['network']['allowedDomains'],['pypi.org:443'])

    def test_network_update_rejects_removing_model_port_before_mutation(self):
        config={'name':'test','engine':'podman','network':'allowlist','local_model_ports':'8000'}
        with patch.object(sandbox,'inspect') as inspect:
            with self.assertRaises(ValueError):sandbox.update_network(config,Path('/unused'),'pypi.org:443')
            inspect.assert_not_called()


    def test_supervised_gateway_does_not_use_a_persistent_pid_file(self):
        config = sandbox.squid_config([('example.com', 443)])
        self.assertIn('pid_filename none\n', config)
        self.assertNotIn('/tmp/squid.pid', config)

    def test_saved_gateway_upgrade_preserves_policy_inode_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / 'squid.conf'
            expected = sandbox.squid_config([('example.com', 443)])
            path.write_text(expected.replace('pid_filename none', 'pid_filename /tmp/squid.pid'))
            path.chmod(0o640)
            before = path.stat()
            sandbox.upgrade_gateway_config(state)
            self.assertEqual(path.read_text(), expected)
            self.assertEqual(path.stat().st_ino, before.st_ino)
            self.assertEqual(path.stat().st_mode, before.st_mode)
            with patch.object(Path, 'write_text') as write:
                sandbox.upgrade_gateway_config(state)
                write.assert_not_called()

    def test_gateway_upgrade_leaves_custom_pid_directive_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            path = state / 'squid.conf'
            original = 'pid_filename /run/custom.pid\nhttp_access deny all\n'
            path.write_text(original)
            sandbox.upgrade_gateway_config(state)
            self.assertEqual(path.read_text(), original)

    def test_network_mode_is_explicit_and_old_configs_remain_restricted(self):
        self.assertEqual(sandbox.network_mode({}), 'allowlist')
        self.assertEqual(sandbox.network_mode({'network': 'unrestricted'}), 'unrestricted')
        with self.assertRaises(ValueError):
            sandbox.network_mode({'network': 'host'})

    def test_only_restricted_mode_reads_destination_inputs(self):
        with patch.object(sandbox.host_platform, 'local_path', side_effect=FileNotFoundError):
            self.assertEqual(sandbox.destination_text('unrestricted', 'missing'), '')
            with self.assertRaises(FileNotFoundError):
                sandbox.destination_text('allowlist', 'missing')
        self.assertEqual(sandbox.destination_text('unrestricted', None, ['unfinished:']), '')
        self.assertEqual(sandbox.destination_text('allowlist', None, ['example.com:443']), 'example.com:443\n')

    def test_exact_hosts_work_without_address_class_exceptions(self):
        rules = sandbox.parse_rules('API.Example.com:443 # inference\nllm.lan:8000\n')
        self.assertEqual(rules, [('api.example.com', 443), ('llm.lan', 8000)])
        config = sandbox.squid_config(rules)
        self.assertNotIn('nonpublic', config)
        self.assertNotIn(' dst ', config)
        for i in range(2):
            self.assertLess(config.index('http_access deny !sandbox_hosts'),
                            config.index(f'http_access allow host_{i} port_{i}'))
        self.assertTrue(config.endswith('http_access deny all\n'))

    def test_ip_rules_match_only_explicit_addresses_and_ports(self):
        rules = sandbox.parse_rules('10.89.0.1:4280\n[2001:0db8::5]:8080\napi.example.org:443')
        self.assertEqual(rules, [('10.89.0.1', 4280), ('[2001:db8::5]', 8080), ('api.example.org', 443)])
        policy = sandbox.squid_config(rules)
        self.assertIn('acl ip_0 dst -n 10.89.0.1/32\nacl port_0 port 4280\nhttp_access allow ip_0 port_0', policy)
        self.assertIn('acl ip_1 dst -n 2001:db8::5/128\nacl port_1 port 8080\nhttp_access allow ip_1 port_1', policy)
        self.assertIn('acl sandbox_hosts dstdomain -n api.example.org\n', policy)
        self.assertTrue(policy.endswith('http_access deny all\n'))

    def test_old_private_suffix_is_compatible_and_has_no_special_semantics(self):
        self.assertEqual(sandbox.parse_rules('llm.lan:8000 private\nllm.lan:8000'),
                         sandbox.parse_rules('llm.lan:8000'))

    def test_reject_policy_injection_and_broad_rules(self):
        for text in ('*.example.com:443', '.example.com:443', 'example.com:0',
                     'example.com:65536', 'example.com:443 allow all', '127.0.0.1:443',
                     'https://example.com:443', 'example.com:443\nhttp_access allow all',
                     '-example.com:443', 'example..com:443', 'example.com.:443'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                sandbox.parse_rules(text)

    def test_empty_allowlist_denies_everything(self):
        config = sandbox.squid_config([])
        self.assertNotIn('http_access allow', config)
        self.assertTrue(config.endswith('http_access deny all\n'))

    def test_model_endpoint_must_be_explicitly_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / 'models.json').write_text('{"providers":{"test":{"baseUrl":"https://api.example.com/v1"}}}')
            sandbox.validate_models(path, [('api.example.com', 443)])
            with self.assertRaises(ValueError):
                sandbox.validate_models(path, [('example.com', 443)])
            with self.assertRaises(ValueError):
                sandbox.validate_models(path, [('api.example.com', 80)])

    def test_shared_config_can_include_blocked_providers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / 'models.json').write_text('{"providers":{"local":{"baseUrl":"http://localhost:8000/v1"}}}')
            rules = [('allowed.example.com', 443)]
            sandbox.validate_models(path, rules, strict=False)
            config = sandbox.squid_config(rules)
            self.assertNotIn('localhost', config)
            self.assertNotIn('8000', config)

    def test_env_is_literal_and_cannot_override_proxy_or_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'env'
            path.write_text('INFERENCE_API_KEY=a-key-with-$symbols\n')
            sandbox.validate_env(path)
            for text in ('HTTPS_PROXY=http://evil', 'NODE_OPTIONS=--require=/workspace/pwn.js',
                         'HOME=/workspace', 'BARE_VARIABLE', 'export API_KEY=abc',
                         'SANDBOX_NETWORK_MODE=unrestricted', 'SANDBOX_SUBAGENTS=1',
                         'PI_SANDBOX_CONTAINER=0', 'PI_AUTO_REVIEW_ALLOW_UNTRUSTED_DEV=1'):
                path.write_text(text)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    sandbox.validate_env(path)


class ProfileTests(unittest.TestCase):
    def test_private_layer_files_are_staged_only_for_factory_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'layer'
            tools = source / 'tools'
            tools.mkdir(parents=True)
            tools.chmod(0o700)
            script = tools / 'check.py'
            script.write_text('print(1)')
            script.chmod(0o600)
            executable = tools / 'run'
            executable.write_text('#!/bin/sh')
            executable.chmod(0o700)
            (source / 'Dockerfile.endpoint').write_text('FROM scratch')
            def inspect_context(command):
                staged = command[-1]
                self.assertNotEqual(staged, source)
                self.assertEqual(command[-2], staged / 'Dockerfile.endpoint')
                self.assertEqual(sandbox.tree_digest(source), sandbox.tree_digest(staged))
                for item, mode in [('tools', 0o755), ('tools/check.py', 0o644), ('tools/run', 0o755)]:
                    self.assertEqual((staged / item).stat().st_mode & 0o777, mode)
            with patch.object(sandbox.sandbox_extensions, 'cache_root', return_value=root), \
                    patch.object(sandbox, 'run', side_effect=inspect_context) as build:
                sandbox._build_workspace_layer('podman', 'target', 'base', source, factory_owned=True,
                                               dockerfile='Dockerfile.endpoint')
                self.assertFalse(build.call_args.args[0][-1].exists())
            with patch.object(sandbox, 'run') as build:
                sandbox._build_workspace_layer('podman', 'target', 'base', source, factory_owned=False)
                self.assertEqual(build.call_args.args[0][-1], source)
            self.assertEqual(script.stat().st_mode & 0o777, 0o600)
            self.assertEqual(executable.stat().st_mode & 0o777, 0o700)
            self.assertEqual(tools.stat().st_mode & 0o777, 0o700)

    def test_git_sources_snapshot_recorded_submodules_without_git_metadata(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'GIT_ALLOW_PROTOCOL': 'file'}):
            root = Path(tmp)
            library, upstream, profile = [root / name for name in ('library', 'upstream', 'profile')]
            def git(path, *args):
                return subprocess.check_output(['git', '-C', str(path), *args], text=True,
                                               stderr=subprocess.DEVNULL).strip()
            for repo in (library, upstream):
                repo.mkdir()
                git(repo, 'init')
                git(repo, 'config', 'user.email', 'fixture@example.com')
                git(repo, 'config', 'user.name', 'Fixture')
                (repo / 'README.md').write_text('original')
                git(repo, 'add', '.')
                git(repo, 'commit', '-m', 'fixture')
            git(upstream, 'submodule', 'add', str(library), 'library')
            git(upstream, 'commit', '-am', 'record library')
            profile.mkdir()
            (profile / 'profile.json').write_text(json.dumps(
                {'name': 'fixture', 'git_source': str(upstream)}))
            (profile / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
            (profile / 'profile.md').write_text('fixture')
            loaded = sandbox.load_profile(str(profile))
            saved = sandbox.snapshot_profile(loaded, root / 'state')
            snapshot = Path(saved['path'])
            self.assertEqual((snapshot / 'source/library/README.md').read_text(), 'original')
            self.assertFalse(any(p.name == '.git' for p in snapshot.rglob('*')))
            self.assertEqual(saved['digest'], sandbox.tree_digest(snapshot))
            self.assertEqual(saved['source_commit'], git(upstream, 'rev-parse', 'HEAD'))
            self.assertNotIn('git_source', saved)
            self.assertFalse((profile / 'source').exists())
            (library / 'README.md').write_text('new library')
            git(library, 'commit', '-am', 'update library')
            # New library HEAD must not override the revision recorded by the profile.
            same = sandbox.snapshot_profile(loaded, root / 'state')
            self.assertEqual(same['digest'], saved['digest'])
            (upstream / 'README.md').write_text('new source')
            git(upstream, 'commit', '-am', 'update source')
            updated = sandbox.snapshot_profile(loaded, root / 'state')
            self.assertNotEqual(updated['digest'], saved['digest'])
            self.assertEqual((snapshot / 'source/README.md').read_text(), 'original')
            (upstream / 'unsafe').symlink_to('/etc/hostname')
            git(upstream, 'add', 'unsafe')
            git(upstream, 'commit', '-m', 'symlink fixture')
            with self.assertRaises(ValueError):
                sandbox.snapshot_profile(loaded, root / 'state')
            self.assertFalse(any((root / 'state').glob('.profile-*')))

    def test_snapshot_keeps_original_files_when_source_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, state = Path(tmp) / 'source', Path(tmp) / 'state'
            source.mkdir()
            (source / 'profile.json').write_text('{"name":"custom"}')
            (source / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
            (source / 'profile.md').write_text('Original instructions')
            saved = sandbox.snapshot_profile(sandbox.load_profile(str(source)), state)
            (source / 'profile.md').write_text('Changed instructions')
            self.assertEqual((Path(saved['path']) / 'profile.md').read_text(), 'Original instructions')
            self.assertNotEqual(saved['digest'], sandbox.load_profile(str(source))['digest'])

    def test_custom_profiles_cannot_hide_files_outside_context_with_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            (source / 'profile.json').write_text('{"name":"custom"}')
            (source / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
            (source / 'profile.md').symlink_to('/etc/hostname')
            with self.assertRaises(ValueError):
                sandbox.load_profile(str(source))

    def test_profile_images_have_distinct_identity_and_missing_profile_uses_base(self):
        common = {'uid': 1000, 'gid': 1000}
        base = dict(common, profile=sandbox.load_profile('base'))
        alternate = dict(common, profile={**sandbox.load_profile('base'), 'digest':'different-profile'})
        self.assertNotEqual(sandbox.image_names(base)[0], sandbox.image_names(alternate)[0])
        self.assertEqual(sandbox.image_names(common), sandbox.image_names(base))


class CreationInterruptTests(LifecycleTestCase):
    def setUp(self):
        super().setUp()
        engine = patch.object(sandbox.host_platform, "check_engine", return_value=None)
        engine.start(); self.addCleanup(engine.stop)
        from ai_sandbox_factory import creation
        self.enterContext(patch.object(creation, 'resource_conflicts', autospec=True,
            return_value=creation.ResourceConflicts('docker', None, (), ())))

    def test_reviewed_environment_retarget_is_rejected_before_native_snapshot_allocation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            workspace=root/'project'
            workspace.mkdir()
            env=root/'selected.env'
            other=root/'other.env'
            other.write_text('SYNTHETIC_OTHER=not-selected\n')
            env.symlink_to(other)
            state=root/'state'/'retarget-fixture'
            args=sandbox.argparse.Namespace(profile='base',workspace=str(workspace),pi_config=None,
                allowlist=None,allow_domain=[],env_file=str(env),engine='docker',name=state.name,
                memory='4g',reviewed_folders=True)
            with patch.object(sandbox,'choose_engine',return_value='docker'), \
                 patch.object(sandbox.os,'getuid',return_value=1000), \
                 patch.object(sandbox.os,'getgid',return_value=1000), \
                 patch.object(sandbox,'snapshot_profile') as snapshot:
                with self.assertRaisesRegex(ValueError,'changed its target'):
                    sandbox.create(args,state)
            snapshot.assert_not_called()
            self.assertFalse(state.exists())
            self.assertEqual(other.read_text(),'SYNTHETIC_OTHER=not-selected\n')
            # Retain the filename actually checked if a trusted host edits its
            # directory immediately after validation; do not resolve it twice.
            env.unlink()
            env.write_text('SYNTHETIC_ORIGINAL=selected\n')
            validate=sandbox.validate_env
            def replace_after_validation(path,**kwargs):
                checked=validate(path,**kwargs)
                if path == str(env):
                    env.unlink()
                    env.symlink_to(other)
                return checked
            with patch.object(sandbox,'choose_engine',return_value='docker'), \
                 patch.object(sandbox.os,'getuid',return_value=1000), \
                 patch.object(sandbox.os,'getgid',return_value=1000), \
                 patch.object(sandbox,'snapshot_profile',return_value=sandbox.load_profile('base')), \
                 patch.object(sandbox,'validate_env',side_effect=replace_after_validation):
                sandbox.create(args,state)
            self.assertEqual(json.loads((state/'config.json').read_text())['env_file'],str(env))

    def test_interrupt_during_either_source_fetch_cleans_state_and_allows_retry(self):
        profile = sandbox.load_profile('base')
        for interrupt_at in (1, 2):
            with self.subTest(fetch=interrupt_at), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root / 'workspace'
                workspace.mkdir()
                (workspace / 'keep.txt').write_text('keep')
                state = root / 'state' / 'interrupted-demo'
                args = sandbox.argparse.Namespace(profile='base', workspace=str(workspace), pi_config=None,
                    allowlist=None, allow_domain=[], env_file=None, engine='docker',
                    name=state.name, memory='4g')
                outcomes = [profile] * (interrupt_at - 1) + [KeyboardInterrupt()]
                with patch.object(sandbox, 'choose_engine', return_value='docker'), \
                     patch.object(sandbox.os, 'getuid', return_value=1000), \
                     patch.object(sandbox.os, 'getgid', return_value=1000), \
                     patch.object(sandbox, 'snapshot_profile', side_effect=outcomes):
                    with self.assertRaises(KeyboardInterrupt):
                        sandbox.create(args, state)
                self.assertFalse(state.exists())
                with patch.object(sandbox, 'choose_engine', return_value='docker'), \
                     patch.object(sandbox.os, 'getuid', return_value=1000), \
                     patch.object(sandbox.os, 'getgid', return_value=1000), \
                     patch.object(sandbox, 'snapshot_profile', return_value=profile):
                    sandbox.create(args, state)
                saved = json.loads((state / 'config.json').read_text())
                self.assertEqual(saved['model_providers'], [])
                self.assertFalse(saved['local_model_gateway'])
                self.assertTrue((state / 'squid.conf').read_text().strip().endswith('http_access deny all'))
                self.assertNotIn('http_access allow', (state / 'squid.conf').read_text())
                self.assertEqual((workspace / 'keep.txt').read_text(), 'keep')

    def test_delete_recovers_missing_config_but_rejects_unrecognized_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'interrupted-demo'
            (state / 'profiles/source-snapshot').mkdir(parents=True)
            (state / '.profile-interrupted').mkdir()
            subprocess.run([sys.executable, str(sandbox.ROOT.parent / 'sandbox.py'), '--state-dir', tmp,
                            'delete', state.name], check=True, capture_output=True)
            self.assertFalse(state.exists())
            state.mkdir()
            (state / 'important.txt').write_text('keep')
            with self.assertRaises(ValueError):
                sandbox.delete_incomplete(state)
            self.assertEqual((state / 'important.txt').read_text(), 'keep')


class LocalModelSetupTests(unittest.TestCase):
    def test_ports_are_bounded_and_deduplicated(self):
        self.assertEqual(sandbox.local_model_ports('8000-8002,8001'), [8000,8001,8002])
        self.assertEqual(sandbox.local_model_ports('1-3200,2800-4096,65535'), [*range(1, 4097), 65535])
        for value in ('0','65536','9000-8000','1-65536','8000,x'):
            with self.assertRaises(ValueError): sandbox.local_model_ports(value)

    def test_sandbox_name_fits_all_generated_resource_names(self):
        from ai_sandbox_factory import inference, sandbox_advisors, sandbox_ssh
        from ai_sandbox_factory.sandbox_options import SANDBOX_NAME, SANDBOX_NAME_LIMIT
        name = 'a' * SANDBOX_NAME_LIMIT
        config = {'name': name}
        resources = (*sandbox.names(config), *inference.names(config),
                     *sandbox_advisors.names(config), *sandbox_ssh.names(config))
        self.assertTrue(SANDBOX_NAME.fullmatch(name))
        self.assertFalse(SANDBOX_NAME.fullmatch(name + 'a'))
        self.assertEqual(max(len(name) for name in resources), 255)

    def test_gateway_requires_exact_allowed_ports(self):
        c={'engine':'podman','network':'allowlist'}
        with self.assertRaises(ValueError): sandbox.configure_local_gateway(c,'8001',[('local-model.internal',8000)])
        sandbox.configure_local_gateway(c,'8001',[('local-model.internal',8001)])
        self.assertTrue(c['local_model_gateway'])
        sandbox.configure_local_gateway(c,None,[])
        self.assertFalse(c['local_model_gateway'])

    def test_local_gateway_requires_podman_in_both_modes(self):
        for mode in ('allowlist', 'unrestricted'):
            rules = [('local-model.internal', 8000)] if mode == 'allowlist' else []
            with self.assertRaisesRegex(ValueError, 'require rootless Podman'):
                sandbox.configure_local_gateway({'engine': 'docker', 'network': mode}, '8000', rules)
            config = {'engine': 'podman', 'network': mode}
            sandbox.configure_local_gateway(config, '8000', rules)
            self.assertTrue(sandbox.needs_gateway(config))
            self.assertEqual(sandbox.local_gateway_rules(config), [('local-model.internal', 8000)])

    def test_configure_invokes_local_discovery(self):
        c={'engine':'podman','name':'example','local_model_ports':'8000'}
        with patch.object(sandbox,'up') as up,patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],0,'','')) as run:
            sandbox.configure_models(c, Path('/tmp/example'))
        self.assertEqual(run.call_args.args[0][-1],'/opt/pi-local-model-manager/scripts/initialize-models.mjs')
        self.assertNotIn('-it',run.call_args.args[0])
        self.assertNotIn('pi',run.call_args.args[0])
        self.assertIn('pi-sandbox-factory-example',run.call_args.args[0])

    def test_create_and_start_uses_the_managed_foreground_pipeline(self):
        from ai_sandbox_factory import cli_lifecycle
        draft = {'name': 'example', 'workspace': '/project'}
        argv = ['sandbox.py', 'create', 'example', '--workspace', '/project', '--start']
        with patch('sys.argv', argv), patch.object(cli_lifecycle, 'from_arguments', return_value=draft), \
                patch.object(cli_lifecycle, 'start_creation') as create, patch.object(sandbox, 'open_selected') as editor:
            sandbox.main()
        self.assertIs(create.call_args.args[1], draft)
        self.assertFalse(create.call_args.args[0].open)
        editor.assert_not_called()

    def test_corrupt_configuration_blocks_editor_side_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            state=Path(temp)/'example';state.mkdir()
            config={'name':'example','engine':'podman','local_model_ports':'8000','options':{'browser':False}}
            with patch.object(sandbox,'up'), \
                 patch.object(sandbox,'initialize_models',side_effect=ValueError('invalid configuration')) as initialize, \
                 patch.object(sandbox,'run') as run:
                with self.assertRaisesRegex(ValueError,'invalid configuration'):sandbox.open_selected(config,state,'pi')
            initialize.assert_called_once();run.assert_not_called()
            self.assertFalse((state/'vscode').exists())


    def test_missing_server_is_a_status_not_a_launcher_failure(self):
        config={'engine':'podman','name':'example','local_model_ports':'8000'}
        for code,error in [(3,'No usable local model'),(1,'No usable local model was discovered. Start the server.')]:
            with patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],code,'',error)), redirect_stdout(io.StringIO()) as output:
                self.assertFalse(sandbox.initialize_models(config, Path('/tmp/example')))
            self.assertIn('Model status: Not connected',output.getvalue())
        with patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],1,'','Invalid models.json')):
            with self.assertRaisesRegex(ValueError,'Invalid models.json'):sandbox.initialize_models(config, Path('/tmp/example'))



class DeleteTests(LifecycleTestCase):
    def test_delete_removes_only_sandbox_resources_and_preserves_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, workspace = root / 'delete-demo', root / 'workspace'
            state.mkdir()
            workspace.mkdir()
            (state / 'config.json').write_text('{}')
            (workspace / 'report.md').write_text('keep')
            config = {'name': state.name, 'engine': 'podman', 'workspace': str(workspace)}
            volume_names = sandbox.names(config)[2:]
            with patch.object(sandbox, 'inspect', return_value={'owned': True}), \
                 patch.object(sandbox, 'run') as run:
                run.return_value.stdout = '\n'.join(volume_names + ('unrelated-home',))
                sandbox.delete(config, state)
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual(commands[1:3], [['podman', 'rm', '-f', name] for name in sandbox.names(config)[:2]])
            self.assertEqual(commands[3:], [['podman', 'volume', 'rm', name] for name in volume_names])
            self.assertFalse(state.exists())
            self.assertEqual((workspace / 'report.md').read_text(), 'keep')

    def test_delete_keeps_state_when_ownership_or_engine_checks_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'delete-demo'
            state.mkdir()
            config = {'name': state.name, 'engine': 'podman', 'workspace': str(Path(tmp) / 'workspace')}
            with patch.object(sandbox, 'inspect', side_effect=[{}, ValueError('Unrelated proxy')]), \
                 patch.object(sandbox, 'run') as run:
                with self.assertRaises(ValueError):
                    sandbox.delete(config, state)
                run.assert_not_called()
            with patch.object(sandbox, 'inspect', return_value=None), \
                 patch.object(sandbox, 'run', side_effect=subprocess.CalledProcessError(1, ['podman', 'volume', 'ls'])):
                with self.assertRaises(subprocess.CalledProcessError):
                    sandbox.delete(config, state)
            self.assertTrue(state.exists())

    def test_delete_handles_already_removed_resources_and_rejects_nested_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'delete-demo'
            state.mkdir()
            config = {'name': state.name, 'engine': 'docker', 'workspace': str(state / 'workspace')}
            with self.assertRaises(ValueError):
                sandbox.delete(config, state)
            config['workspace'] = str(Path(tmp) / 'workspace')
            with patch.object(sandbox, 'inspect', return_value=None), patch.object(sandbox, 'run') as run:
                run.return_value.stdout = ''
                sandbox.delete(config, state)
                self.assertEqual(run.call_count, 1)
            self.assertFalse(state.exists())


class ListTests(unittest.TestCase):
    def save(self, root, name, engine='podman', profile='base'):
        folder = root / name
        folder.mkdir()
        config = {'name': name, 'engine': engine, 'workspace': '/absolute/path/to/project'}
        if profile is not None:
            config['profile'] = {'name': profile}
        (folder / 'config.json').write_text(json.dumps(config))
        return folder

    def test_list_and_remove_interrupted_creation_after_process_dies(self):
        from ai_sandbox_factory import creation, host_platform, operation_locks
        from uuid import uuid4

        # The independent worker and real delete CLI use the host lock for
        # this unique name. The inventory reader must see that same lock.
        self.enterContext(patch.object(operation_locks, 'private_runtime_dir', host_platform.private_runtime_dir))
        worker_code = '''
import sys
from pathlib import Path
from ai_sandbox_factory import creation, operation_locks
state = Path(sys.argv[1])
with operation_locks.sandbox(state.name, 'create'):
    state.mkdir()
    (state / creation.MARKER).write_text('a' * 48)
    print('reserved', flush=True)
    sys.stdin.read()
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / ('interrupted-' + uuid4().hex[:12])
            project = root / 'project.txt'
            project.write_text('preserve this workspace')
            with subprocess.Popen([sys.executable, '-c', worker_code, str(state)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True) as process:
                try:
                    self.assertEqual(process.stdout.readline().strip(), 'reserved')
                    output = io.StringIO()
                    with redirect_stdout(output):
                        sandbox.list_sandboxes(root, structured=True)
                    self.assertEqual(json.loads(output.getvalue())[0]['creation'], 'running')
                finally:
                    process.kill()
                    process.wait()
            self.assertTrue((state / creation.MARKER).is_file())
            output = io.StringIO()
            with redirect_stdout(output):
                sandbox.list_sandboxes(root, structured=True)
            self.assertEqual(json.loads(output.getvalue())[0]['creation'], 'interrupted')
            result = subprocess.run([sys.executable, str(sandbox.ROOT.parent / 'sandbox.py'),
                                    '--state-dir', tmp, 'delete', state.name], check=True, capture_output=True, text=True)
            self.assertIn('Deleted incomplete creation state', result.stdout)
            self.assertFalse(state.exists())
            self.assertEqual(project.read_text(), 'preserve this workspace')

    def test_list_shows_sorted_saved_sandboxes_and_both_container_states_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.save(root, 'stopped', profile=None)
            self.save(root, 'active', profile='custom-documents')
            self.save(root, 'created')
            output = io.StringIO()
            engine_output = ('pi-sandbox-factory-active\trunning\tactive\n'
                             'pi-sandbox-factory-active-proxy\texited\tactive\n'
                             'pi-sandbox-factory-stopped\texited\tstopped\n'
                             'pi-sandbox-factory-stopped-proxy\texited\tstopped\n')
            with redirect_stdout(output), patch.object(sandbox, 'run', return_value=
                    subprocess.CompletedProcess([], 0, engine_output)) as run:
                sandbox.list_sandboxes(root)
            lines = [line.split() for line in output.getvalue().splitlines()]
            self.assertEqual(lines[0], ['NAME', 'PROFILE', 'ENGINE', 'DEV', 'PROXY', 'WORKSPACE'])
            self.assertEqual(lines[1][:5], ['active', 'custom-documents', 'podman', 'running', 'exited'])
            self.assertEqual(lines[2][:5], ['created', 'base', 'podman', 'missing', 'missing'])
            self.assertEqual(lines[3][:5], ['stopped', 'base', 'podman', 'exited', 'exited'])
            self.assertTrue(all(line[-1] == '/absolute/path/to/project' for line in lines[1:]))
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][:3], ['podman', 'ps', '--all'])

    def test_unavailable_engines_do_not_hide_saved_sandboxes_or_claim_missing_containers(self):
        for failure in (FileNotFoundError('engine absent'), subprocess.CompletedProcess([], 1, '')):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.save(root, 'demo')
                output, errors = io.StringIO(), io.StringIO()
                kwargs = {'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure}
                with redirect_stdout(output), redirect_stderr(errors), patch.object(sandbox, 'run', **kwargs):
                    sandbox.list_sandboxes(root)
                self.assertIn('demo', output.getvalue())
                self.assertEqual(output.getvalue().count('unknown'), 2)
                self.assertNotIn('missing', output.getvalue())
                self.assertIn('cannot query podman', errors.getvalue())

    def test_dashboard_probes_only_running_owned_ssh_companions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('active', 'stopped', 'other', 'plain'):
                path = self.save(root, name) / 'config.json'
                if name != 'plain':
                    config = json.loads(path.read_text())
                    config['ssh'] = {'hosts': [{'alias': 'repository'}]}
                    path.write_text(json.dumps(config))
            engine_output = (
                'pi-sandbox-factory-active\trunning\tactive\n'
                'pi-sandbox-factory-active-ssh\trunning\tactive\n'
                'pi-sandbox-factory-stopped\texited\tstopped\n'
                'pi-sandbox-factory-stopped-ssh\trunning\tstopped\n'
                'pi-sandbox-factory-other\trunning\tother\n'
                'pi-sandbox-factory-other-ssh\trunning\tforeign\n'
                'pi-sandbox-factory-plain\trunning\tplain\n'
            )
            output = io.StringIO()
            with redirect_stdout(output), patch.object(sandbox, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, engine_output),
                subprocess.CompletedProcess([], 0, '[]'),
                subprocess.CompletedProcess([], 0, 'locked'),
            ]) as run:
                sandbox.list_sandboxes(root, structured=True)
            records = {row['name']: row for row in json.loads(output.getvalue())}
            self.assertEqual(records['active']['ssh_key_state'], 'locked')
            self.assertEqual(records['other']['ssh_key_state'], 'unavailable')
            self.assertNotIn('ssh_key_state', records['plain'])
            self.assertNotIn('ssh_key_state', records['stopped'])
            self.assertEqual(run.call_count, 3)
            self.assertEqual(run.call_args.args[0][:3], ['podman', 'exec', 'pi-sandbox-factory-active-ssh'])

    def test_structured_inventory_lists_owned_containers_with_purpose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.save(root, 'demo')
            self.save(root, 'empty')
            self.save(root, 'offline', engine='docker')
            sample = (
                'pi-sandbox-factory-demo\trunning\tdemo\n'
                'pi-sandbox-factory-demo-proxy\trunning\tdemo\n'
                'pi-sandbox-factory-demo-advisor\texited\tdemo\n'
                'pi-sandbox-factory-demo-advisor-proxy\trunning\tdemo\n'
                'pi-sandbox-factory-demo-inference\trunning\tdemo\n'
                'pi-sandbox-factory-demo-ssh\trunning\tother\n'
                'another-owned-container\tpaused\tdemo\n'
            )

            def run(argv, **kwargs):
                if argv[1:3] == ['container', 'inspect']:
                    return subprocess.CompletedProcess(argv, 0, '[]')
                return subprocess.CompletedProcess(argv, 0, sample) if argv[0] == 'podman' else subprocess.CompletedProcess(argv, 1, '')

            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(io.StringIO()), patch.object(sandbox, 'run', side_effect=run) as commands:
                sandbox.list_sandboxes(root, structured=True)
            demo, empty, offline = json.loads(output.getvalue())
            self.assertEqual([row['role'] for row in demo['containers']],
                         ['Main agent sandbox', 'Network gateway', 'Model connections',
                              'Advisors', 'Advisor network gateway', 'Additional container'])
            self.assertEqual(demo['containers'][3]['status'], 'exited')
            self.assertTrue(all(row['purpose'] for row in demo['containers']))
            self.assertEqual(empty['containers'], [])
            self.assertIsNone(offline['containers'])
            self.assertEqual(commands.call_count, 3)
            self.assertEqual(sum(call.args[0][1:3] == ['container', 'inspect'] for call in commands.call_args_list), 1)

    def test_pendant_notice_uses_saved_build_even_with_engine_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = self.save(root, 'demo')
            missing = self.save(root, 'missing')
            fresh = self.save(root, 'new')
            old_inputs = state / 'common'
            old_inputs.mkdir()
            (old_inputs / 'Dockerfile').write_text(
                'ARG PI_VERSION=1.4.0\nARG PENDANT_VERSION=0.94.2\nRUN curl cdervis.vscode-pi-${PENDANT_VERSION}.vsix\n')
            for folder, path in [(state, old_inputs), (missing, missing / 'absent'),
                                 (fresh, sandbox.ROOT / 'containers/dev')]:
                config_path = folder / 'config.json'
                config = json.loads(config_path.read_text())
                config.update(uid=1000, gid=1000, workspace=str(root),
                              common={'path': str(path), 'digest': 'fixture'})
                config_path.write_text(json.dumps(config))
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(io.StringIO()), patch.object(
                    sandbox, 'run', return_value=subprocess.CompletedProcess([], 1, '')) as commands:
                sandbox.list_sandboxes(root, structured=True)
            legacy, unknown, modern = json.loads(output.getvalue())
            self.assertEqual(legacy['chat_editor'], 'pendant')
            self.assertEqual(legacy['dev'], 'unknown')
            self.assertNotIn('chat_editor', unknown)
            self.assertNotIn('chat_editor', modern)
            expected = hashlib.sha256(b'1.4.0-0.94.2-1000-1000-fixture').hexdigest()[:16]
            self.assertEqual(sandbox.base_tag(legacy['config']), expected)
            commands.assert_called_once()

    def test_each_saved_engine_is_queried_and_foreign_container_ownership_is_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.save(root, 'docker-demo', engine='docker')
            self.save(root, 'podman-demo')
            output = io.StringIO()

            def run(argv, **kwargs):
                if argv[0] == 'docker':
                    return subprocess.CompletedProcess(argv, 0, 'pi-sandbox-factory-docker-demo\trunning\tother\n')
                return subprocess.CompletedProcess(argv, 0, '')

            with redirect_stdout(output), patch.object(sandbox, 'run', side_effect=run) as commands:
                sandbox.list_sandboxes(root)
            self.assertIn('unrelated', output.getvalue())
            self.assertEqual([c.args[0][0] for c in commands.call_args_list], ['docker', 'podman'])

    def test_missing_or_empty_state_does_not_create_files_or_call_an_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            for root in (Path(tmp), Path(tmp) / 'missing'):
                with self.subTest(root=root), redirect_stdout(io.StringIO()) as output, \
                        patch.object(sandbox, 'run') as run:
                    sandbox.list_sandboxes(root)
                    self.assertIn('No saved sandboxes', output.getvalue())
                    run.assert_not_called()
            self.assertFalse((Path(tmp) / 'missing').exists())

    def test_bad_configuration_does_not_hide_valid_entries_or_print_its_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = self.save(root, 'broken')
            (folder / 'config.json').write_text('{"secret": "fixture-sensitive-value"')
            self.save(root, 'valid')
            (root / 'incomplete').mkdir()
            output, errors = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(errors), patch.object(sandbox, 'run', return_value=
                    subprocess.CompletedProcess([], 0, '')):
                sandbox.list_sandboxes(root)
            self.assertIn('invalid config', output.getvalue())
            self.assertIn('valid', output.getvalue())
            self.assertNotIn('incomplete', output.getvalue())
            self.assertIn('cannot read sandbox configuration for broken', errors.getvalue())
            self.assertNotIn('fixture-sensitive-value', output.getvalue() + errors.getvalue())

    def test_cli_accepts_no_name_and_uses_default_or_custom_state_root(self):
        for args, root in ((['sandbox.py', 'list'], Path.home() / '.local/state/ai-sandbox-factory'),
                           (['sandbox.py', '--state-dir', '/tmp/custom-sandbox-state', 'list'],
                            Path('/tmp/custom-sandbox-state'))):
            with self.subTest(args=args), patch('sys.argv', args), patch.object(sandbox, 'list_sandboxes') as listing:
                sandbox.main()
                listing.assert_called_once_with(root.resolve())


class RecoveryTests(LifecycleTestCase):
    """Linux container recovery; VM preflights have separate host-adapter tests."""
    def setUp(self):
        super().setUp()
        system = patch("platform.system", return_value="Linux")
        system.start(); self.addCleanup(system.stop)
        self.config = {'name': 'demo', 'engine': 'podman', 'workspace': '/tmp',
                       'options': {'browser': False}, 'common': {'path': str(sandbox.ROOT / 'containers/dev')}}
        self.dev, self.proxy, _, _ = sandbox.names(self.config)

    def container(self, running=True):
        return {'Config': {'Labels': {sandbox.LABEL: 'demo'}}, 'State': {'Running': running}}

    def test_saved_git_identity_is_mounted_readonly_in_the_development_container(self):
        config = dict(self.config, network='unrestricted', uid=1000, gid=1000, options={
            'browser': False, 'git_identity': {'name': 'Fixture Author', 'email': 'fixture@example.test'}},
            common={'path': str(sandbox.ROOT / 'containers/dev')})
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'allowlist.txt').write_text('')
            with patch.object(sandbox, 'inspect', return_value=None), \
                    patch.object(sandbox, 'image_names', return_value=('dev-image', 'proxy-image')), \
                    patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
                sandbox.up(config, state)
            command = next(call.args[0] for call in run.call_args_list if call.args[0][1] == 'run')
            self.assertIn(f'{state / "git-identity.gitconfig"}:/opt/sandbox/git-identity.gitconfig:ro,Z', command)
            self.assertIn('fixture@example.test', (state / 'git-identity.gitconfig').read_text())

    def test_unrestricted_container_has_no_proxy_or_proxy_environment(self):
        config = dict(self.config, network='unrestricted', uid=1000, gid=1000,
                      memory='4g', workspace='/absolute/path/to/project')
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'allowlist.txt').write_text('')
            with patch.object(sandbox, 'inspect', return_value=None), \
                    patch.object(sandbox, 'image_names', return_value=('dev-image', 'proxy-image')), \
                    patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
                sandbox.up(config, state)
            self.assertIsNotNone(sandbox.activity.load(state)['started'])
            starts = [call.args[0] for call in run.call_args_list if call.args[0][1] == 'run']
            self.assertEqual(len(starts), 1)
            command = starts[0]
            self.assertIn('--network=bridge', command)
            self.assertIn('--http-proxy=false', command)
            self.assertIn('NO_PROXY=localhost,127.0.0.1,::1', command)
            self.assertIn('no_proxy=localhost,127.0.0.1,::1', command)
            self.assertIn('--cap-drop=ALL', command)
            self.assertIn('--security-opt=no-new-privileges', command)
            self.assertIn('--security-opt=label=disable', command)
            self.assertIn('/absolute/path/to/project:/workspace:rw', command)
            self.assertIn('SANDBOX_NETWORK_MODE=unrestricted', command)
            self.assertIn('SANDBOX_SUBAGENTS=0', command)
            self.assertFalse(any(str(arg).startswith(('HTTP_PROXY=', 'HTTPS_PROXY=', 'http_proxy=', 'https_proxy='))
                                 or '/run/egress' in str(arg) for arg in command))
            self.assertNotIn(self.proxy, command)

    def test_selinux_label_separation_disabled_only_for_development_container(self):
        for engine in ('podman', 'docker'):
            with self.subTest(engine=engine):
                config = dict(self.config, engine=engine, network='allowlist', uid=1000, gid=1000,
                              memory='4g', workspace='/absolute/path/to/project',
                              pi_config='/absolute/path/to/agent')
                # This fixture isolates the original core mounts from optional
                # runtime configuration and the separately tested browser viewer.
                config.pop('options')
                configured_options = sandbox.options
                with tempfile.TemporaryDirectory() as tmp:
                    state = Path(tmp)
                    (state / 'allowlist.txt').write_text('example.com:443\n')
                    with patch.object(sandbox, 'inspect', return_value=None), \
                            patch.object(sandbox, 'options', side_effect=lambda value=None: {
                                **configured_options(value), 'browser': False}), \
                            patch.object(sandbox, 'validate_models'), \
                            patch.object(sandbox, 'image_names', return_value=('dev-image', 'proxy-image')), \
                            patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
                        sandbox.up(config, state)
                    starts = [call.args[0] for call in run.call_args_list if call.args[0][1] == 'run']
                    self.assertEqual(len(starts), 2)
                    proxy, dev = starts
                    self.assertIn('--pids-limit=-1', proxy)
                    self.assertNotIn('--http-proxy=false', proxy)
                    self.assertEqual('--http-proxy=false' in dev, engine == 'podman')
                    self.assertIn('--pids-limit=-1', dev)
                    self.assertNotIn('--security-opt=label=disable', proxy)
                    self.assertIn(f'{state / "squid.conf"}:/etc/squid/sandbox.conf:ro,Z', proxy)
                    self.assertIn('--security-opt=label=disable', dev)
                    self.assertIn('--network=none', dev)
                    self.assertIn('--cap-drop=ALL', dev)
                    self.assertEqual(dev[dev.index('--sysctl') + 1], 'net.ipv4.ping_group_range=1000 1000')
                    self.assertNotIn('net.ipv4.ping_group_range=1000 1000', proxy)
                    self.assertIn('--security-opt=no-new-privileges', dev)
                    self.assertIn('/absolute/path/to/project:/workspace:rw', dev)
                    self.assertIn('/absolute/path/to/agent:/pi-config:ro', dev)
                    self.assertFalse(any(arg.endswith((':z', ':Z', ',z', ',Z')) for arg in dev))

    def test_unrestricted_native_workspace_bypasses_proxy_for_local_development_servers(self):
        from ai_sandbox_factory import primary_agents
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'sandboxes' / 'demo'
            state.mkdir(parents=True)
            workspace = Path(tmp) / 'project'
            workspace.mkdir()
            config = dict(self.config, network='unrestricted', primary_agent='claude', profile={'name': 'base'},
                          uid=1000, gid=1000, workspace=str(workspace))
            (state / 'allowlist.txt').write_text('')
            sandbox.write_json(state / 'config.json', config)
            with (patch.object(primary_agents, 'up'), patch.object(primary_agents, 'check_ownership'),
                  patch.object(primary_agents, 'worker_start'), patch.object(sandbox, 'inspect', return_value=None),
                  patch.object(sandbox, 'image_names', return_value=('dev-image', 'proxy-image')),
                  patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 0)) as run):
                sandbox.up(config, state)
            command = next(call.args[0] for call in run.call_args_list if call.args[0][1] == 'run')
            self.assertIn('--http-proxy=false', command)
            self.assertIn('NO_PROXY=localhost,127.0.0.1,::1', command)
            self.assertIn('no_proxy=localhost,127.0.0.1,::1', command)
            self.assertIn(f'{state / "primary-runtime"}:/run/primary-runtime:ro', command)
            self.assertEqual(json.loads((state / 'primary-runtime/sandbox-state.json').read_text())['network'],
                             'unrestricted')

    def test_imported_categories_skip_refresh_until_first_full_start_succeeds(self):
        groups = {'dev-python': {'domains': ['source.example.org']}}
        self.config.update(imported_website_groups_pending=True, website_groups=groups)
        self.config['options']['website_groups'] = list(groups)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'allowlist.txt').write_text('')
            sandbox.activity.save_config(state, self.config)
            with patch.object(sandbox, 'inspect', return_value=self.container()), patch.object(
                    sandbox, 'run', return_value=subprocess.CompletedProcess([], 0)), patch.object(
                    sandbox.network_groups, 'snapshots', return_value=groups) as refresh, patch.object(
                    sandbox.profile_services, 'ready', side_effect=[ValueError('service probe failed'), None, None]):
                with self.assertRaisesRegex(ValueError, 'service probe failed'):
                    sandbox.up(self.config, state)
                self.assertTrue(json.loads((state / 'config.json').read_text())['imported_website_groups_pending'])
                sandbox.up(self.config, state, workspace_only=True)
                refresh.assert_not_called()
                self.assertTrue(self.config['imported_website_groups_pending'])
                sandbox.up(self.config, state)
                refresh.assert_not_called()
                self.assertNotIn('imported_website_groups_pending', self.config)
                sandbox.up(self.config, state)
                refresh.assert_called_once()
                self.assertEqual(self.config['website_groups'], groups)

    def test_temporary_start_for_maintenance_is_not_a_user_start(self):
        config = dict(self.config, network='unrestricted', uid=1000, gid=1000)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'allowlist.txt').write_text('')
            with patch.object(sandbox, 'inspect', return_value=None), \
                    patch.object(sandbox, 'image_names', return_value=('dev-image', 'proxy-image')), \
                    patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 0)):
                sandbox.up(config, state, prepare_sign_in=False, maintenance=True)
                sandbox.up(config, state, prepare_sign_in=False, workspace_only=True)
                self.assertIsNone(sandbox.activity.load(state)['started'])
                self.assertFalse(sandbox.activity.history(state))
                # A failed dashboard timestamp write must not undo a successful start.
                (state / 'activity/started.json').mkdir(parents=True)
                with patch('sys.stderr') as warning:
                    sandbox.up(config, state)
                    self.assertTrue(warning.write.called)
            self.assertEqual([row['outcome'] for row in sandbox.activity.history(state)], ['started'])

    def test_up_preserves_healthy_containers_without_requiring_image_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'allowlist.txt').write_text('example.com:443\n')
            with patch.object(sandbox, 'inspect', return_value=self.container()), \
                    patch.object(sandbox, 'image_names', side_effect=AssertionError('No image lookup needed')), \
                    patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
                sandbox.up(self.config, state)
            self.assertIsNone(sandbox.activity.load(state)['started'])
            self.assertFalse(sandbox.activity.history(state))
            self.assertTrue(run.call_args_list)
            self.assertTrue(all(call.args[0][1] == 'exec' for call in run.call_args_list))
            # Gateway readiness must be verified even when both containers exist.
            self.assertTrue(any(call.args[0][2] == self.proxy and 'proxy.sock' in call.args[0][-1]
                                for call in run.call_args_list))

    def test_up_recovers_stale_runtime_and_tolerates_stop_error_after_state_clears(self):
        for stale in (self.proxy, self.dev):
            with self.subTest(stale=stale), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                (state / 'allowlist.txt').write_text('example.com:443\n')
                containers = {self.proxy: self.container(), self.dev: self.container()}
                repaired = False
                actions = []

                def run(argv, **kwargs):
                    nonlocal repaired
                    actions.append(argv)
                    if argv[1:3] == ['exec', stale] and argv[-1] == 'true' and not repaired:
                        return subprocess.CompletedProcess(argv, 255, '', 'OCI runtime: container is not running')
                    if argv[1] == 'stop':
                        containers[stale] = self.container(False)
                        return subprocess.CompletedProcess(argv, 125, '', 'conmon exited prematurely')
                    if argv[1] == 'start':
                        containers[stale] = self.container()
                        repaired = True
                    return subprocess.CompletedProcess(argv, 0, '', '')

                with patch.object(sandbox, 'inspect', side_effect=lambda config, name: containers[name]), \
                        patch.object(sandbox, 'run', side_effect=run):
                    sandbox.up(self.config, state)
                self.assertEqual(sandbox.activity.load(state)['started'] is not None, stale == self.dev)
                self.assertTrue(repaired)
                self.assertEqual([a for a in actions if a[1] == 'start'], [['podman', 'start', stale]])
                self.assertEqual([a[-1] for a in actions if a[1] == 'stop'], [stale])
                self.assertFalse(any(a[1] in ('rm', 'run', 'volume', 'build') for a in actions))

    def test_other_exec_failures_do_not_restart_a_running_container(self):
        for error in ('permission denied', 'container engine unavailable', 'resource temporarily unavailable'):
            with self.subTest(error=error), patch.object(sandbox, 'run', return_value=
                    subprocess.CompletedProcess([], 1, '', error)) as run:
                with self.assertRaisesRegex(ValueError, 'was not restarted'):
                    sandbox.resume_existing(self.config, self.dev, self.container())
                self.assertEqual(len(run.call_args_list), 1)

    def test_restart_requires_verified_stopped_state_and_matching_ownership(self):
        for after in (self.container(), None):
            with self.subTest(after=after), \
                    patch.object(sandbox, 'inspect', side_effect=[self.container(), after]), \
                    patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 1)) as run:
                with self.assertRaisesRegex(ValueError, 'Could not stop'):
                    sandbox.restart_existing(self.config, self.proxy)
                self.assertFalse(any(c.args[0][1] == 'start' for c in run.call_args_list))
        unrelated = self.container()
        unrelated['Config']['Labels'][sandbox.LABEL] = 'other'
        with patch.object(sandbox, 'run', return_value=
                subprocess.CompletedProcess([], 0, json.dumps([unrelated]))) as run:
            with self.assertRaisesRegex(ValueError, 'unrelated'):
                sandbox.restart_existing(self.config, self.proxy)
            self.assertEqual(len(run.call_args_list), 1)

    def test_up_checks_both_ownership_labels_before_any_recovery(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(sandbox, 'inspect', side_effect=[self.container(False), ValueError('unrelated')]), \
                patch.object(sandbox, 'upgrade_gateway_config') as upgrade, \
                patch.object(sandbox, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'unrelated'):
                sandbox.up(self.config, Path(temporary))
            run.assert_not_called()
            upgrade.assert_not_called()

    def test_unresponsive_gateway_is_restarted_once_and_persistent_failure_is_reported(self):
        for succeeds in (True, False):
            results = [ValueError('Gateway did not become ready'), None if succeeds else ValueError('Still unavailable')]
            with self.subTest(succeeds=succeeds), \
                    patch.object(sandbox, 'wait_gateway', side_effect=results) as wait, \
                    patch.object(sandbox, 'restart_existing') as restart:
                if succeeds:
                    sandbox.ensure_gateway(self.config)
                else:
                    with self.assertRaisesRegex(ValueError, 'attempted once'):
                        sandbox.ensure_gateway(self.config)
                restart.assert_called_once_with(self.config, self.proxy)
                self.assertEqual(wait.call_count, 2)

    def test_gateway_gets_time_to_start_before_recovery(self):
        with patch.object(sandbox, 'run', side_effect=[subprocess.CompletedProcess([], 1),
                                                     subprocess.CompletedProcess([], 0)]), \
                patch.object(sandbox.time, 'sleep'), patch.object(sandbox, 'restart_existing') as restart:
            sandbox.ensure_gateway(self.config)
            restart.assert_not_called()


class BootstrapTests(unittest.TestCase):
    def test_workspace_trust_is_scoped_and_preserves_explicit_decisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'shared').mkdir()
            self.bootstrap(root)
            trust = root / 'home/.pi/agent/trust.json'
            self.assertEqual(json.loads(trust.read_text()), {'/workspace': True})
            self.assertEqual(trust.stat().st_mode & 0o777, 0o600)
            decisions = {'/workspace': False, '/workspace/app': True, '/other': False}
            trust.write_text('\ufeff' + json.dumps(decisions))
            self.bootstrap(root)
            self.assertEqual(trust.read_text(), '\ufeff' + json.dumps(decisions))
            trust.write_text('{"/":false}')
            self.bootstrap(root)
            self.assertEqual(json.loads(trust.read_text()), {'/': False})
            trust.write_text('{"/other":true}')
            self.bootstrap(root)
            self.assertEqual(json.loads(trust.read_text()), {'/other': True, '/workspace': True})

    def test_git_identity_applies_to_new_commits_and_preserves_local_overrides(self):
        from ai_sandbox_factory import git_settings
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory in ('shared', 'home', 'sandbox', 'repo'):
                (root / directory).mkdir()
            (root / 'home/.gitconfig').write_text('[user]\nname = Previous\nemail = previous@example.test\n[alias]\nst = status\n')
            identity = root / 'sandbox/git-identity.gitconfig'
            identity.write_text(git_settings.config({'name': 'Fixture Author', 'email': 'fixture@example.test'}))
            self.bootstrap(root)
            self.bootstrap(root)
            env = {'PATH': os.environ['PATH'], 'HOME': str(root / 'home'), 'GIT_CONFIG_NOSYSTEM': '1'}
            def git(*args):
                return subprocess.check_output(['git', '-C', str(root / 'repo'), *args], env=env, text=True).strip()
            git('init', '-q')
            self.assertEqual(git('config', 'user.name'), 'Fixture Author')
            self.assertEqual(git('config', 'alias.st'), 'status')
            git('-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', 'commit', '--allow-empty', '-qm', 'fixture')
            self.assertEqual(git('log', '-1', '--format=%an <%ae>'), 'Fixture Author <fixture@example.test>')
            self.assertEqual(len(git('config', '--global', '--get-all', 'include.path').splitlines()), 1)
            git('config', '--local', 'user.name', 'Repository Author')
            self.assertEqual(git('config', 'user.name'), 'Repository Author')
            identity.write_text(git_settings.config(None))
            self.bootstrap(root)
            self.assertEqual(git('config', 'user.name'), 'Repository Author')
            git('config', '--local', '--unset', 'user.name')
            self.assertEqual(git('config', 'user.name'), 'Previous')
            self.assertEqual(git('config', 'user.email'), 'previous@example.test')
            (root / 'home/.gitconfig').unlink()
            identity.write_text(git_settings.config({'name': 'Fixture Author', 'email': 'fixture@example.test'}))
            self.bootstrap(root)
            self.assertEqual(git('config', 'user.name'), 'Fixture Author')
            git('config', '--global', 'user.name', 'Manual Global Author')
            self.assertEqual(git('config', 'user.name'), 'Manual Global Author')
            self.bootstrap(root)
            self.assertEqual(git('config', 'user.name'), 'Fixture Author')
            identity.write_text(git_settings.config(None))
            self.bootstrap(root)
            self.assertEqual(git('config', 'user.name'), 'Manual Global Author')
            (root / 'home/.gitconfig').write_text('[malformed\n')
            self.bootstrap(root)
            self.assertEqual((root / 'home/.gitconfig').read_text(), '[malformed\n')

    def bootstrap(self, root, subagents=False):
        script = (sandbox.ROOT / 'containers/dev/bootstrap.py').read_text()
        for relative in ('sandbox/profile.md', 'recall/node_modules/pi-compaction-recall/src/index.ts'):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('Profile guidance' if relative.endswith('profile.md') else '')
        for original, relative in (('/home/node', 'home'), ('/pi-config', 'shared'), ('/opt/pi-goal', 'goals'),
                                   ('/opt/pi-security', 'security'),
                                   ('/opt/betterwright', 'betterwright'),
                                   ('/opt/pi-compaction-recall', 'recall'),
                                   ('/opt/rpiv-ask-user-question', 'ask'),
                                   ('/etc/sandbox-ssh', 'ssh'),
                                   ('/opt/sandbox', 'sandbox')):
            script = script.replace(original, str(root / relative))
        subprocess.run(['python3', '-c', script], check=True,
                       env=dict(os.environ, SANDBOX_SUBAGENTS='1' if subagents else '0'))

    def test_bootstrap_writes_browser_defaults_without_updating_desktop_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'shared').mkdir()
            legacy = root / 'home/.vscode-server/data/Machine/settings.json'
            legacy.parent.mkdir(parents=True)
            legacy.write_text('{"editor.fontSize":16}')
            self.bootstrap(root)
            self.assertEqual(legacy.read_text(), '{"editor.fontSize":16}')
            self.assertFalse((root / 'home/.vscode-server/extensions').exists())
            self.assertFalse((root / 'home/.vscode-server-insiders').exists())
            defaults = root / 'home/.local/share/pi-browser-editor/machine-defaults.json'
            settings = json.loads(defaults.read_text())
            self.assertEqual(settings['frostpi.pi.executable'], '/usr/local/bin/pi')
            self.assertEqual(settings['http.proxy'], 'http://127.0.0.1:3128')
            self.assertFalse(settings['git.terminalAuthentication'])

    def test_managed_ssh_guidance_tracks_saved_destinations_without_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory in ('shared', 'ssh'):
                (root / directory).mkdir()
            (root / 'ssh/targets.json').write_text(json.dumps([
                {'alias': 'repository', 'hostname': 'git.example.test', 'user': 'git',
                 'port': 2222, 'host_keys': ['ssh-ed25519 PUBLIC_FIXTURE']}]))
            self.bootstrap(root)
            agent = root / 'home/.pi/agent/AGENTS.md'
            prompt = agent.read_text()
            self.assertIn('- repository, git, git.example.test, 2222', prompt)
            for text in ('use bash_escalate directly', 'sandbox-ssh-status',
                         'Private keys are deliberately absent', 'must import or unlock',
                         'Preserve Git exit status'):
                self.assertIn(text, prompt)
            self.assertNotIn('PUBLIC_FIXTURE', prompt)
            for options, expected in (({'inner_sandbox': True, 'approval': 'off'}, 'Managed SSH is unavailable'),
                                      ({'inner_sandbox': False, 'approval': 'automatic'}, 'through ordinary bash')):
                (root / 'sandbox/options.json').write_text(json.dumps(options))
                self.bootstrap(root)
                ssh_prompt = agent.read_text().split('Managed SSH destinations')[1]
                self.assertIn(expected, ssh_prompt)
                self.assertNotIn('bash_escalate', ssh_prompt)
            agent.write_text('User guidance\n' + prompt)
            (root / 'ssh/targets.json').unlink()
            self.bootstrap(root)
            self.assertIn('User guidance', agent.read_text())
            self.assertNotIn('Managed SSH destinations', agent.read_text())

    def test_recall_defaults_to_lite_and_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'shared').mkdir()
            (root / 'shared/settings.json').write_text(json.dumps({
                'packages': ['npm:pi-compaction-recall@0.2.0', 'npm:unrelated'],
                'extensions': ['/custom/extension.ts']}))
            for mode in (None, 'full', 'off', 'lite'):
                if mode:
                    (root / 'sandbox/options.json').write_text(json.dumps({'compaction_recall': mode}))
                self.bootstrap(root)
                settings = json.loads((root / 'home/.pi/agent/settings.json').read_text())
                extension = str(root / 'recall/node_modules/pi-compaction-recall/src/index.ts')
                self.assertEqual(settings['extensions'].count(extension), 0 if mode == 'off' else 1)
                self.assertIn('/custom/extension.ts', settings['extensions'])
                self.assertEqual(settings['packages'], ['npm:unrelated'])

    def test_browser_uses_viewer_without_forwarding_its_debug_port(self):
        import re
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('shared', 'sandbox', 'betterwright'):
                (root / name).mkdir()
            (root / 'sandbox/options.json').write_text('{"browser":true}')
            (root / 'betterwright/extension.mjs').touch()
            (root / 'betterwright/browser.md').write_text((sandbox.ROOT / 'containers/dev/browser/browser.md').read_text())
            self.bootstrap(root)
            prompt = (root / 'home/.pi/agent/AGENTS.md').read_text()
            self.assertIn('share its link in a normal chat message', prompt)
            self.assertIn('browser link already shared in chat', prompt)
            self.assertIn('Do not put the URL in the question form', prompt)
            self.assertNotIn('include the link and the action\nin `ask_user_question`', prompt)
            settings = json.loads((root / 'home/.local/share/pi-browser-editor/machine-defaults.json').read_text())
            pattern, value = next(iter(settings['remote.portsAttributes'].items()))
            self.assertEqual(value['onAutoForward'], 'ignore')
            self.assertIsNotNone(re.search(pattern, '/opt/betterwright/chromium/betterchromium --headless=new'))
            self.assertIsNone(re.search(pattern, 'node /workspace/server.js'))

    def test_ask_loads_by_default_and_preserves_existing_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('shared', 'ask'):
                (root / name).mkdir(parents=True)
            extension = root / 'ask/index.ts'
            extension.touch()
            seed = {'packages': ['npm:@juicesharp/rpiv-ask-user-question@2.15.0', 'npm:other-package'],
                    'extensions': ['/custom/extension.ts'], 'defaultProvider': 'kept'}
            (root / 'shared/settings.json').write_text(json.dumps(seed))
            self.bootstrap(root)
            self.bootstrap(root)
            settings = json.loads((root / 'home/.pi/agent/settings.json').read_text())
            self.assertEqual(settings['extensions'].count(str(extension)), 1)
            self.assertIn('/custom/extension.ts', settings['extensions'])
            self.assertEqual(settings['packages'], ['npm:other-package'])
            self.assertEqual(settings['defaultProvider'], 'kept')
            self.assertEqual(json.loads((root / 'shared/settings.json').read_text()), seed)
            baseline = settings['extensions']
            for enabled in (False, False, True):
                (root / 'sandbox/options.json').write_text(json.dumps({'question_forms': enabled}))
                self.bootstrap(root)
                actual = json.loads((root / 'home/.pi/agent/settings.json').read_text())
                self.assertEqual(actual['extensions'], baseline if enabled else [p for p in baseline if p != str(extension)])
                self.assertEqual(actual['defaultProvider'], 'kept')

    def test_goals_registration_tracks_launcher_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('shared', 'sandbox', 'goals'):
                (root / name).mkdir(parents=True)
            extension = root / 'goals/index.js'
            extension.touch()
            (root / 'shared/settings.json').write_text(json.dumps({
                'packages': ['npm:@ethanthoma/pi-goal@0.2.1', 'npm:another-package'],
                'extensions': ['/custom/extension.ts']}))
            for enabled in (True, False, False, True):
                (root / 'sandbox/options.json').write_text(json.dumps({'goals': enabled}))
                self.bootstrap(root)
                settings = json.loads((root / 'home/.pi/agent/settings.json').read_text())
                self.assertEqual(settings['extensions'].count(str(extension)), int(enabled))
                self.assertIn('/custom/extension.ts', settings['extensions'])
                self.assertEqual(settings['packages'], ['npm:another-package'])

    def test_browser_registration_tracks_saved_choice_and_preserves_user_resources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('shared', 'sandbox', 'betterwright'):
                (root / name).mkdir()
            extension = root / 'betterwright/extension.mjs'
            extension.touch()
            (root / 'betterwright/browser.md').write_text('Browser guidance')
            choice = root / 'sandbox/options.json'
            choice.write_text(json.dumps({'browser': True}))
            self.bootstrap(root)
            settings_file = root / 'home/.pi/agent/settings.json'
            settings = json.loads(settings_file.read_text())
            self.assertIn(str(extension), settings['extensions'])
            settings['extensions'].append('/custom/extension.ts')
            settings['packages'] = ['npm:betterwright@2.8.9', 'npm:custom-package']
            settings_file.write_text(json.dumps(settings))
            choice.write_text(json.dumps({'browser': False}))
            self.bootstrap(root)
            settings = json.loads(settings_file.read_text())
            self.assertNotIn(str(extension), settings['extensions'])
            self.assertIn('/custom/extension.ts', settings['extensions'])
            self.assertEqual(settings['packages'], ['npm:custom-package'])
            self.assertNotIn('Browser guidance', (root / 'home/.pi/agent/AGENTS.md').read_text())

    def test_subagents_are_opt_in_and_can_be_disabled_without_losing_user_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'shared').mkdir()
            managed = [root / 'security/packages/pi-sandbox/src/container-subagents.ts',
                       root / 'security/node_modules/pi-subagents/index.js']
            for resource in managed:
                resource.parent.mkdir(parents=True, exist_ok=True)
                resource.touch()
            self.bootstrap(root)
            settings_file = root / 'home/.pi/agent/settings.json'
            self.assertFalse(set(map(str, managed)) & set(json.loads(settings_file.read_text())['extensions']))
            self.bootstrap(root, subagents=True)
            settings = json.loads(settings_file.read_text())
            self.assertTrue(set(map(str, managed)) <= set(settings['extensions']))
            settings['extensions'].append('/custom/extension.ts')
            settings['subagents']['agentScanDirs'].append('/custom/agents')
            settings['defaultProvider'] = 'kept'
            settings_file.write_text(json.dumps(settings))
            self.bootstrap(root)
            settings = json.loads(settings_file.read_text())
            self.assertFalse(set(map(str, managed)) & set(settings['extensions']))
            self.assertIn('/custom/extension.ts', settings['extensions'])
            self.assertEqual(settings['subagents']['agentScanDirs'], ['/custom/agents'])
            self.assertEqual(settings['defaultProvider'], 'kept')

    def test_automation_replaces_seeded_npm_registrations_without_duplicate_extensions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'shared').mkdir()
            seed = {'packages': ['npm:pi-goal@0.1.7', {'source': 'npm:pi-schedule-prompt'},
                                 'npm:pi-sandbox', {'source': 'npm:@gotgenes/pi-permission-system', 'autoload': False},
                                 'npm:unrelated-package'], 'defaultProvider': 'kept',
                    'extensions': [str(root / 'security/node_modules/pi-goal/.pi/extensions/pi-goal/index.ts')],
                    'skills': [str(root / 'security/node_modules/pi-goal/skills')]}
            (root / 'shared/settings.json').write_text(json.dumps(seed))
            resources = ['security/node_modules/pi-goal/.pi/extensions/pi-goal/index.ts',
                         'security/packages/pi-session-schedule/index.mjs',
                         'security/node_modules/pi-goal/skills/SKILL.md']
            for relative in resources:
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.touch()
            self.bootstrap(root)
            self.bootstrap(root)
            settings = json.loads((root / 'home/.pi/agent/settings.json').read_text())
            self.assertEqual(settings['packages'], ['npm:unrelated-package'])
            self.assertEqual(settings['defaultProvider'], 'kept')
            self.assertNotIn(str(root / resources[0]), settings['extensions'])
            self.assertEqual(settings['extensions'].count(str(root / resources[1])), 1)
            self.assertNotIn(str(root / 'security/node_modules/pi-goal/skills'), settings['skills'])
            self.assertEqual(json.loads((root / 'shared/settings.json').read_text()), seed)

    def test_fresh_private_configuration_is_empty_and_preserves_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'shared').mkdir()
            self.bootstrap(root)
            agent = root / 'home/.pi/agent'
            models = agent / 'models.json'
            self.assertEqual(json.loads(models.read_text()), {'providers': {}})
            self.assertFalse(models.is_symlink())
            self.assertEqual(models.stat().st_mode & 0o077, 0)
            settings_file = agent / 'settings.json'
            settings = json.loads(settings_file.read_text())
            self.assertEqual(settings['extensions'], [str(root / 'recall/node_modules/pi-compaction-recall/src/index.ts')])
            self.assertEqual(settings['skills'], [])
            settings['defaultProvider'] = 'custom'
            settings['skills'].append('/custom/skills')
            settings_file.write_text(json.dumps(settings))
            (agent / 'AGENTS.md').write_text('User instructions\n' + (agent / 'AGENTS.md').read_text())
            (agent / 'APPEND_SYSTEM.md').write_text('User append\n<!-- sandbox-profile -->\nOld managed guidance\n<!-- /sandbox-profile -->\n')
            models.write_text('{"providers":{"custom":{}}}')
            self.bootstrap(root)
            self.assertIn('custom', json.loads(models.read_text())['providers'])
            settings = json.loads(settings_file.read_text())
            self.assertEqual(settings['defaultProvider'], 'custom')
            self.assertEqual(settings['skills'], ['/custom/skills'])
            self.assertIn('/custom/skills', settings['skills'])
            prompt = (agent / 'AGENTS.md').read_text()
            self.assertIn('User instructions', prompt)
            self.assertEqual(prompt.count('Profile guidance'), 1)
            self.assertEqual((agent / 'APPEND_SYSTEM.md').read_text().strip(), 'User append')

    def test_profile_addendum_is_replaced_without_changing_user_instructions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'shared').mkdir()
            runtime = root / 'security/config/profile-system-prompt.json'
            runtime.parent.mkdir(parents=True)
            runtime.write_text(json.dumps({'text': 'Profile intent marker'}))
            self.bootstrap(root)
            agent = root / 'home/.pi/agent'
            context = agent / 'AGENTS.md'
            context.write_text('User instructions\n' + context.read_text())
            user_append = agent / 'APPEND_SYSTEM.md'
            user_append.write_text('User append remains\n')
            self.bootstrap(root)
            self.assertEqual(context.read_text().count('Profile intent marker'), 1)
            runtime.write_text(json.dumps({'text': ''}))
            self.bootstrap(root)
            self.assertNotIn('Profile intent marker', context.read_text())
            self.assertIn('User instructions', context.read_text())
            self.assertIn('Profile guidance', context.read_text())
            self.assertEqual(user_append.read_text(), 'User append remains\n')

    def test_seed_and_legacy_models_links_become_private_without_host_transactions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared = root / 'shared'
            shared.mkdir()
            (shared / 'models.json').write_text('{"providers":{"seed":{}}}')
            for suffix in ('lock', 'journal.json', 'backup.bak'):
                (shared / ('models.json.' + suffix)).write_text('host-only transaction')
            (shared / 'skills').mkdir()
            agent = root / 'home/.pi/agent'
            agent.mkdir(parents=True)
            for filename in ('models.json',):
                (agent / filename).symlink_to(shared / filename)
            self.bootstrap(root)
            for filename in ('models.json',):
                self.assertFalse((agent / filename).is_symlink())
                self.assertEqual((agent / filename).read_text(), (shared / filename).read_text())
                self.assertEqual((agent / filename).stat().st_mode & 0o077, 0)
            self.assertEqual((agent / 'skills').resolve(), shared / 'skills')
            self.assertFalse((agent / 'models.json.lock').exists())
            self.assertFalse((agent / 'models.json.journal.json').exists())
            self.assertFalse((agent / 'models.json.backup.bak').exists())
            (agent / 'models.json').write_text('{"providers":{"private":{}}}')
            self.bootstrap(root)
            self.assertIn('private', json.loads((agent / 'models.json').read_text())['providers'])
            self.assertIn('seed', json.loads((shared / 'models.json').read_text())['providers'])


if __name__ == '__main__':
    unittest.main()

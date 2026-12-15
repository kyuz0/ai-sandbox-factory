import json
import socket
import subprocess
import sys
import unittest
import tempfile
from pathlib import Path
from ai_sandbox_factory.sandbox_tui import Service, preset, DEFAULT_SETTINGS
from unittest.mock import patch
from types import SimpleNamespace
from ai_sandbox_factory import sandbox
from ai_sandbox_factory import sandbox_advisors as advisors

class AdvisorTests(unittest.TestCase):
    def test_readiness_requires_two_live_unix_endpoints_and_sends_no_request(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [str(Path(directory) / filename) for filename in ('advisor.sock', 'bus')]
            def probe():
                return subprocess.run([sys.executable, '-c', advisors.SOCKET_PROBE, *paths],
                                      text=True, capture_output=True)
            # A stopped process leaves an inode that still passes test -S.
            for stale in (0, 1):
                with self.subTest(stale=stale), socket.socket(socket.AF_UNIX) as listener:
                    listener.bind(paths[1 - stale])
                    listener.listen()
                    with socket.socket(socket.AF_UNIX) as closed:
                        closed.bind(paths[stale])
                    self.assertTrue(Path(paths[stale]).is_socket())
                    failed = probe()
                    self.assertNotEqual(failed.returncode, 0)
                    self.assertIn(paths[stale], failed.stderr)
                    self.assertIn('Connection refused', failed.stderr)
                    for path in paths:
                        Path(path).unlink()
            with socket.socket(socket.AF_UNIX) as advisor, socket.socket(socket.AF_UNIX) as bus:
                for listener, path in zip((advisor, bus), paths):
                    listener.bind(path)
                    listener.listen()
                result = probe()
                self.assertEqual(result.returncode, 0, result.stderr)
                for listener in (advisor, bus):
                    listener.setblocking(False)
                    with listener.accept()[0] as peer:
                        self.assertEqual(peer.recv(1), b'')

    def test_disabled_has_no_mount_or_provider_requirement(self):
        self.assertEqual(advisors.mounts({'name':'test'}), [])
        self.assertEqual(advisors.validate({}), {'providers':[]})

    def test_enable_before_antigravity_login(self):
        settings=advisors.validate({'providers':['agy']})
        provider=advisors.provider_config(settings)['providers']['agy']
        self.assertNotIn('setupOnly', provider)
        self.assertNotIn('models', provider)

    def test_explicit_gemini_model_and_quota_group(self):
        model = 'gemini-test-high-' + 'a' * 120
        settings=advisors.validate({'providers':['agy'], 'agy_model':model, 'agy_quota_group':'Gemini', 'agy_effort':'high'})
        self.assertEqual(advisors.provider_config(settings)['providers']['agy']['models']['default']['id'], model)
        native_variant = advisors.provider_config(advisors.validate({'providers': ['agy'], 'agy_model': 'other-model'}))
        self.assertEqual(native_variant['providers']['agy']['models']['default'], {'id': 'other-model', 'quotaGroup': ''})

    def test_only_selected_providers_and_subscription_auth(self):
        config=advisors.provider_config(advisors.validate({'providers':['codex']}))
        self.assertEqual(set(config['providers']), {'codex'})
        self.assertEqual(config['billingMode'], 'subscription')
        self.assertTrue(config['providers']['codex']['sharedHome'])
        for providers in [['other'],['codex','codex'],['codex',{}]]:
            with self.assertRaises(ValueError):advisors.validate({'providers':providers})

    def test_claude_settings_and_private_subscription_home(self):
        settings=advisors.validate({'providers':['claude']})
        provider=advisors.provider_config(settings)['providers']['claude']
        self.assertTrue(provider['sharedHome'])
        self.assertEqual(provider['claudeHome'], '/home/node/.claude')
        self.assertNotIn('defaultModel', provider)
        self.assertIn(('api.anthropic.com',443), advisors.rules(settings))
        self.assertNotIn(('api.openai.com',443), advisors.rules(settings))
        for model in ['--bad','sonnet; command']:
            with self.assertRaises(ValueError): advisors.validate({'providers':['claude'],'claude_model':model})

    def test_rpc_mount_contains_no_credentials_or_container_engine(self):
        config={'name':'test','advisors':{'providers':['codex']}}
        args=advisors.mounts(config)
        self.assertIn('pi-sandbox-factory-test-advisor-socket:/run/advisor:ro',args)
        self.assertFalse(any(x in ' '.join(args) for x in ['-home:', 'docker.sock', 'podman.sock']))

    def test_separate_network_rules_do_not_include_model_or_package_hosts(self):
        rules=advisors.rules({'providers':['codex']})
        self.assertIn(('auth.openai.com',443),rules)
        self.assertNotIn(('local-model.internal',8000),rules)
        self.assertNotIn(('pypi.org',443),rules)

    def test_volume_ownership_failure_precedes_mutation(self):
        calls=[]
        def run(args,**kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0,stdout=json.dumps([{'Labels':{sandbox.LABEL:'someone-else'}}]))
        with patch.object(sandbox,'inspect',return_value=None),patch.object(sandbox,'run',side_effect=run):
            with self.assertRaisesRegex(ValueError,'unrelated'):advisors.down({'engine':'podman','name':'test'},remove=True)
        self.assertTrue(all('inspect' in c for c in calls))

    def test_invalid_limits_and_hosts(self):
        for value in [0,-1,True,'10']:
            with self.assertRaises(ValueError):advisors.validate({'max_calls':value})
        for host in ['*.example.com:443','https://example.com',None]:
            with self.assertRaises(ValueError):advisors.validate({'extra_hosts':host})


class AdvisorCreationTests(unittest.TestCase):
    def test_cli_saves_advisors_before_any_build_and_leaves_login_separate(self):
        for providers in [[], ['codex'], ['agy'], ['claude'], ['codex', 'agy', 'claude']]:
            with self.subTest(providers=providers), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                workspace = root/'workspace'; workspace.mkdir()
                argv = ['sandbox.py', '--state-dir', str(root/'state'), 'create', 'test',
                        '--workspace', str(workspace), '--allow-domain', 'example.com:443']
                for provider in providers: argv += ['--advisor', provider]
                with patch('sys.argv', argv), patch.object(sandbox, 'choose_engine', return_value='podman'), \
                     patch.object(sandbox.operation_locks, 'private_runtime_dir', return_value=root), \
                     patch.object(sandbox.host_platform, 'is_mac', return_value=False), \
                     patch.object(sandbox.host_platform, 'check_local_engine', autospec=True) as probe, \
                     patch.object(sandbox.host_platform, 'check_engine', return_value=None), \
                     patch.object(sandbox, 'run', return_value=SimpleNamespace(stdout='true')), \
                     patch.object(sandbox, 'build') as build, patch.object(advisors, 'login') as login:
                    sandbox.main()
                config = json.loads((root/'state/test/config.json').read_text())
                probe.assert_called_once_with('podman')
                self.assertEqual(config['advisors']['providers'], providers)
                build.assert_not_called(); login.assert_not_called()
                self.assertEqual((root/'state/test/allowlist.txt').read_text(), 'example.com:443\n')

    def test_creation_service_passes_advisors_before_build_and_does_not_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = Service(Path(tmp))
            draft = preset('base', DEFAULT_SETTINGS)
            draft.update(name='demo', workspace='/workspace', profile='base', open_editor=False,
                         local_model_ports=None, advisors={'providers': ['codex', 'agy']})
            calls = []; output = []
            with patch.object(service, 'run', side_effect=lambda args, log: calls.append(args)), \
                 patch.object(service, 'setup'):
                service.create(draft, '', output.append)
            self.assertEqual(calls[0][-4:], ['--advisor', 'codex', '--advisor', 'agy'])
            self.assertEqual([c[0] for c in calls], ['create', 'build', 'up'])
            self.assertTrue(any('Settings → Advisors (Codex/Claude/Antigravity) to sign in' in s for s in output))

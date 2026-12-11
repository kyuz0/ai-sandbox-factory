"""Host adapters run against fixtures; real OS validation is in TESTING.md."""
import json
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import host_platform as host, editor_settings, browser_editor, folders


class HostTests(unittest.TestCase):
    def test_mac_connection_probes_leave_pipe_input_for_the_credential_handoff(self):
        import sys
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            consumed = root / 'probe-input'
            podman = root / 'podman'
            podman.write_text('#!/bin/sh\n/bin/cat >> "$FACTORY_PROBE_INPUT"\n'
                'if [ "$1" = system ]; then echo \'[{"Name":"local","URI":"ssh://core@127.0.0.1:53111/run/user/1000/podman/podman.sock","Default":true}]\'; '
                'else echo \'{"host":{"security":{"rootless":true}},"version":{"Version":"6.2.1"}}\'; fi\n')
            podman.chmod(0o700)
            script = (f'import sys;sys.path.insert(0,{str(Path(host.__file__).resolve().parents[1])!r});'
                'import platform;platform.system=lambda:"Darwin";'
                'from ai_sandbox_factory.host_platform import check_engine;'
                'check_engine("podman");'
                'assert sys.stdin.read()=="synthetic-private-handoff";print("handoff preserved")')
            environment = {**os.environ, 'PATH': str(root), 'FACTORY_PROBE_INPUT': str(consumed)}
            for key in ('CONTAINER_HOST', 'CONTAINER_CONNECTION'):
                environment.pop(key, None)
            reply = subprocess.run([sys.executable, '-I', '-c', script], input='synthetic-private-handoff',
                                   env=environment, capture_output=True, text=True)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            self.assertEqual(reply.stdout.strip(), 'handoff preserved')
            self.assertEqual(consumed.read_bytes(), b'')

    def test_mac_runtime_config_waits_for_actual_published_bytes_without_stdin(self):
        import hashlib, sys, threading, time
        from ai_sandbox_factory import sandbox
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / 'state'
            folder = state / 'runtime-config'
            folder.mkdir(parents=True)
            (folder / 'settings.json').write_text('{"enabled":true}')
            replica = root / 'vm'
            replica.mkdir()
            (replica / 'settings.json').write_text('{"enabled":false}')
            observed = root / 'observed'
            published = threading.Event()
            def publish():
                deadline = time.monotonic() + 10
                while not observed.exists() and time.monotonic() < deadline:
                    published.wait(.01)
                if observed.exists():
                    (replica / 'settings.json').write_bytes((folder / 'settings.json').read_bytes())
                    published.set()
            producer = threading.Thread(target=publish)
            producer.start()
            execute = subprocess.run
            def run(command, **kwargs):
                self.assertEqual(command[:5], ['podman', 'exec', 'a' * 64, 'python3', '-c'])
                self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
                expected = json.loads(command[-1])
                self.assertEqual(expected, {'settings.json': hashlib.sha256((folder / 'settings.json').read_bytes()).hexdigest()})
                self.assertNotIn('enabled', command[-1])
                # Use the shipped probe against a real delayed VM-file replica.
                prefix = ('from pathlib import Path\noriginal=Path.read_bytes\n'
                    'def read(path):\n value=original(path)\n'
                    f' Path({str(observed)!r}).write_text("read")\n return value\n'
                    'Path.read_bytes=read\n')
                script = command[-2].replace("Path('/opt/pi-security/config')", f'Path({str(replica)!r})')
                return execute([sys.executable, '-c', prefix + script, command[-1]], **kwargs)
            config = {'name': 'fixture', 'engine': 'podman', 'podman_connection': 'ssh://local-vm'}
            try:
                with patch.object(host, 'is_mac', return_value=True), \
                        patch.object(sandbox, 'inspect', return_value={'Id': 'a' * 64, 'State': {'Running': True}}), \
                        patch.object(host.subprocess, 'run', side_effect=run):
                    host.wait_for_runtime_config(config, state)
                self.assertTrue(published.is_set(), 'Probe returned before the new settings reached the VM')
            finally:
                producer.join(timeout=12)
                self.assertFalse(producer.is_alive())

    def test_runtime_config_probe_preserves_engine_errors_and_skips_other_hosts(self):
        from ai_sandbox_factory import sandbox
        config = {'name': 'fixture', 'engine': 'podman', 'podman_connection': 'ssh://local-vm'}
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            (state / 'runtime-config').mkdir()
            with patch.object(host, 'is_mac', return_value=False), patch.object(sandbox, 'inspect') as inspect:
                host.wait_for_runtime_config(config, state)
                inspect.assert_not_called()
            with patch.object(host, 'is_mac', return_value=True), \
                    patch.object(sandbox, 'inspect', return_value={'Id': 'a' * 64, 'State': {'Running': False}}), \
                    patch.object(host.subprocess, 'run') as run:
                host.wait_for_runtime_config(config, state)
                run.assert_not_called()
            with patch.object(host, 'is_mac', return_value=True), \
                    patch.object(sandbox, 'inspect', return_value={'Id': 'a' * 64, 'State': {'Running': True}}), \
                    patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess([], 125, '', 'VM connection refused')):
                with self.assertRaisesRegex(ValueError, r'exit 125.*VM connection refused'):
                    host.wait_for_runtime_config(config, state)

    def test_mac_editor_raises_only_its_own_file_limit(self):
        import resource, sys
        script = '''
import resource
from unittest.mock import patch
from ai_sandbox_factory import browser_editor, host_platform
soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
low = 256 if hard == resource.RLIM_INFINITY else min(256, hard)
resource.setrlimit(resource.RLIMIT_NOFILE, (low, hard))
with patch.object(host_platform, 'is_mac', return_value=False):
    browser_editor.Relay('a' * 64)
    assert resource.getrlimit(resource.RLIMIT_NOFILE) == (low, hard)
with patch.object(host_platform, 'is_mac', return_value=True):
    browser_editor.Relay('a' * 64)
    actual = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = 4096 if hard == resource.RLIM_INFINITY else min(4096, hard)
    assert actual == (wanted, hard), actual
'''
        before = resource.getrlimit(resource.RLIMIT_NOFILE)
        prefix = f'import sys; sys.path.insert(0, {str(Path(host.__file__).resolve().parents[1])!r}); '
        subprocess.run([sys.executable, '-I', '-c', prefix + script], check=True, capture_output=True, text=True)
        self.assertEqual(resource.getrlimit(resource.RLIMIT_NOFILE), before)

    def test_mac_setup_messages_cover_missing_tools_and_machine_states(self):
        with patch.object(host, 'is_mac', return_value=True), patch.object(host.shutil, 'which', return_value=None):
            issues = host.setup_issues()
        self.assertIn('Install Homebrew from https://brew.sh', issues[0])
        self.assertIn('brew install podman', issues[0])
        self.assertIn('brew install git', issues[1])
        with patch('platform.system', return_value='Darwin'), patch.dict(os.environ, {}, clear=True), \
                patch.object(host.shutil, 'which', return_value='/fixture/bin/tool'), \
                patch.object(host.subprocess, 'check_output', return_value='[]'):
            issues = host.setup_issues()
        self.assertEqual(len(issues), 1)
        self.assertIn('podman machine init --cpus 4 --memory 8192 --disk-size 60', issues[0])
        connection = json.dumps([dict(Name='local', URI='ssh://core@127.0.0.1:53111/run/user/1000/podman/podman.sock', Default=True)])
        failure = subprocess.CalledProcessError(125, ['podman', 'info'], stderr='fixture connection refused')
        with patch('platform.system', return_value='Darwin'), patch.dict(os.environ, {}, clear=True), \
                patch.object(host.shutil, 'which', return_value='/fixture/bin/tool'), \
                patch.object(host.subprocess, 'check_output', side_effect=[connection, failure]):
            issues = host.setup_issues()
        self.assertIn('podman machine start', issues[0])
        self.assertIn('fixture connection refused', issues[0])

    def test_mac_setup_preserves_timeout_bytes_and_empty_error_diagnostics(self):
        connection = json.dumps([dict(Name='local', URI='ssh://core@127.0.0.1:53111/run/user/1000/podman/podman.sock', Default=True)])
        failures = [
            (subprocess.TimeoutExpired(['podman', 'info'], 10, stderr=b'ssh warning\n'), 'ssh warning'),
            (subprocess.CalledProcessError(125, ['podman', 'info'], stderr=' \n'), 'exit status 125'),
        ]
        for failure, diagnostic in failures:
            with self.subTest(failure=type(failure).__name__), \
                    patch('platform.system', return_value='Darwin'), patch.dict(os.environ, {}, clear=True), \
                    patch.object(host.shutil, 'which', return_value='/fixture/bin/tool'), \
                    patch.object(host.subprocess, 'check_output', side_effect=[connection, failure]):
                issues = host.setup_issues()
                self.assertEqual(len(issues), 1)
                self.assertIn('podman machine start', issues[0])
                self.assertIn(diagnostic, issues[0])
                self.assertEqual(issues[0], issues[0].rstrip())

    def test_doctor_uses_real_tool_subprocesses_and_never_starts_a_machine(self):
        import sys
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls = root / 'calls'
            podman = root / 'podman'
            podman.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$FACTORY_FIXTURE_CALLS"\n'
                'if [ "$1" = system ]; then echo \'[{"Name":"local","URI":"ssh://core@127.0.0.1:53111/run/user/1000/podman/podman.sock","Default":true}]\'; '
                'else echo "fixture machine stopped" >&2; exit 125; fi\n')
            podman.chmod(0o700)
            git = root / 'git'; git.write_text('#!/bin/sh\nexit 0\n'); git.chmod(0o700)
            script = (f"import sys; sys.path.insert(0, {str(Path(host.__file__).resolve().parents[1])!r}); "
                "import platform,runpy; platform.system=lambda:'Darwin'; sys.argv=['factory','doctor']; runpy.run_module('ai_sandbox_factory',run_name='__main__')")
            environment = {**os.environ, 'PATH': str(root), 'FACTORY_FIXTURE_CALLS': str(calls)}
            for key in ('CONTAINER_HOST', 'CONTAINER_CONNECTION'): environment.pop(key, None)
            result = subprocess.run([sys.executable, '-I', '-c', script], env=environment, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn('podman machine start', result.stdout)
            self.assertIn('fixture machine stopped', result.stdout)
            self.assertNotIn('Traceback', result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ['system connection list --format json', 'info --format json'])

    def test_detached_child_is_retained_and_reaped_without_blocking(self):
        import sys
        child = subprocess.Popen([sys.executable,'-c','print("ready",flush=True); input()'],
                                 stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(),'ready')
            owner = host.reap_background(child)
            self.assertTrue(owner.is_alive())
            self.assertIsNone(child.poll())
            child.stdin.write('finish\n'); child.stdin.close()
            owner.join(timeout=10)
            self.assertFalse(owner.is_alive())
            self.assertEqual(child.returncode,0)
        finally:
            if child.poll() is None: child.kill(); child.wait()
            if not child.stdin.closed: child.stdin.close()
            child.stdout.close()

    def test_isolated_names_and_bind_addresses(self):
        for system, release in [('Darwin', '25.0'), ('Linux', '6.6-microsoft-standard-WSL2')]:
            with patch('platform.system', return_value=system), patch('platform.release', return_value=release):
                first, second = host.automatic_address(), host.automatic_address()
                self.assertRegex(first, r'^sbx-[a-f0-9]{24}\.localhost$')
                self.assertNotEqual(first, second)
                self.assertEqual(host.listen_address(first), '127.0.0.1')
                with tempfile.TemporaryDirectory() as folder:
                    state = Path(folder)
                    editor_settings.remember_connection(state, editor_settings.DEFAULTS, first, 54321)
                    self.assertEqual(editor_settings.connection(state, editor_settings.DEFAULTS), (first, 54321))
        with patch('platform.system', return_value='Linux'), patch('platform.release', return_value='6.12'):
            address = host.automatic_address()
            self.assertTrue(address.startswith('127.'))
            self.assertEqual(host.listen_address(address), address)

    def test_browser_launcher(self):
        url = 'http://sbx-' + 'a' * 24 + '.localhost:43210'
        with patch('platform.system', return_value='Darwin'), patch.object(host.subprocess, 'Popen') as spawn:
            host.open_url(url)
            self.assertEqual(spawn.call_args.args[0], ['open', url])
        with patch.object(host, 'is_wsl', return_value=True), patch('platform.system', return_value='Linux'), \
                patch.object(host.shutil, 'which', side_effect=lambda name: name == 'powershell.exe'), \
                patch.object(host.subprocess, 'Popen') as spawn:
            host.open_url(url)
            self.assertEqual(spawn.call_args.args[0][-1], "Start-Process '" + url + "'")

    def test_windows_path_conversion_and_private_folders(self):
        with patch.object(host, 'is_wsl', return_value=True), patch.object(host.subprocess, 'check_output', return_value='/mnt/c/Users/test/Project\n') as convert:
            self.assertEqual(host.local_path(r'C:\Users\test\Project'), Path('/mnt/c/Users/test/Project'))
            self.assertEqual(convert.call_args.args[0][:2], ['wslpath', '-u'])
            for path in ('/mnt/c', '/mnt/c/Windows', '/mnt/c/Users', '/mnt/c/Users/test',
                         '/mnt/c/Users/test/AppData/Local', '/mnt/c/Users/test/.SSH', '/mnt/c/Users/test/.config'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    host.validate_data_path(path)
            host.validate_data_path('/mnt/c/Users/test/Project')
            host.validate_data_path('/mnt/c/Users/test/.datasets/manuals')
            host.validate_data_path('/mnt/c/Users/test/.config/project-data')

    def test_mac_private_paths_and_short_control_socket(self):
        with patch('platform.system', return_value='Darwin'):
            for path in ('/System/Library', '/SYSTEM/library', str(Path.home() / 'library/Keychains'), '/etc', '/var/log', '/private', '/private/etc', str(Path.home() / 'Library/Keychains')):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    host.validate_data_path(path)
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / ('long-state-path-' * 12)
            sock = host.control_path(state)
            self.assertLess(len(os.fsencode(sock)), 104)
            self.assertEqual(sock.parent.stat().st_mode & 0o777, 0o700)
            self.assertNotEqual(sock, host.control_path(Path(folder) / 'different'))

    def test_machine_connection_rootless_and_version(self):
        uri = 'ssh://core@127.0.0.1:53111/run/user/1000/podman/podman.sock'
        connection = json.dumps([dict(Name='podman-machine-default', URI=uri, Default=True)])
        def check(info, expected=None):
            with patch('platform.system', return_value='Darwin'), patch.dict(os.environ, {}, clear=True), \
                    patch.object(host.subprocess, 'check_output', side_effect=[connection, json.dumps(info)]):
                return host.check_engine('podman', expected)
        info = dict(host=dict(security=dict(rootless=True)), version=dict(Version='5.6.2'))
        self.assertEqual(check(info), uri)
        with self.assertRaisesRegex(ValueError, 'different Podman'):
            check(info, 'ssh://other')
        info['host']['security']['rootless'] = False
        with self.assertRaisesRegex(ValueError, 'rootless'):
            check(info)
        info['host']['security']['rootless'] = True
        info['version']['Version'] = '5.5.0'
        with self.assertRaisesRegex(ValueError, '5.6'):
            check(info)
        with patch('platform.system', return_value='Linux'), patch.object(host.subprocess, 'check_output') as call:
            host.check_engine('podman')
            call.assert_not_called()

    def test_engine_lookup_respects_platform_and_explicit_selection(self):
        with patch('platform.system', return_value='Linux'), \
                patch.object(host.shutil, 'which', side_effect=lambda name: '/usr/bin/docker' if name == 'docker' else None):
            self.assertEqual(host.find_engine('auto'), 'docker')
            self.assertEqual(host.find_engine('docker'), 'docker')
            with self.assertRaisesRegex(ValueError, 'Podman was not found'):
                host.find_engine('podman')
        with patch('platform.system', return_value='Darwin'), \
                patch.object(host.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(ValueError, 'brew install podman'):
                host.find_engine('auto')
            with self.assertRaisesRegex(ValueError, 'On macOS'):
                host.find_engine('docker')

    def test_model_route_and_archive_architecture(self):
        with patch('platform.system', return_value='Darwin'):
            self.assertEqual(host.model_gateway_args(), ['--env', 'SANDBOX_MODEL_HOST=host.containers.internal'])
            self.assertEqual(host.bind_mode(), 'ro')
            self.assertEqual(host.gateway_labels(), ['--security-opt=label=disable'])
        with patch('platform.system', return_value='Linux'):
            self.assertIn('--network=pasta:--map-host-loopback,169.254.1.2', host.model_gateway_args())
            self.assertEqual(host.bind_mode(), 'ro,Z')
            self.assertEqual(host.gateway_labels(), [])
        self.assertIn('linux-amd64', browser_editor.release('x86_64')[0])
        self.assertIn('linux-arm64', browser_editor.release('aarch64')[0])
        self.assertNotEqual(browser_editor.release('x86_64')[1], browser_editor.release('aarch64')[1])
        with self.assertRaises(ValueError):
            browser_editor.release('unsupported')

    def test_helpers_ignore_workspace_python_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('json', 'asyncio', 'runpy', 'ai_sandbox_factory'):
                (root / (name + '.py')).write_text("raise RuntimeError('WORKSPACE CODE EXECUTED')")
            env = {**os.environ, 'PYTHONPATH': str(root)}
            result = subprocess.run(host.python_command('ai_sandbox_factory', '--help'),
                                    cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('usage: ai-sandbox-factory', result.stdout)

    def test_case_insensitive_host_boundaries(self):
        with patch.object(host, 'is_mac', return_value=True):
            self.assertTrue(folders.overlaps(Path('/Users/Alice/State'), Path('/users/alice/state/secrets')))
            self.assertFalse(folders.overlaps(Path('/Users/Alice/State'), Path('/Users/Alice/Project')))
        with patch.object(host, 'is_mac', return_value=False), patch.object(host, 'is_wsl', return_value=False):
            self.assertFalse(folders.overlaps(Path('/tmp/State'), Path('/tmp/state')))
        with patch.object(host, 'is_mac', return_value=False), patch.object(host, 'is_wsl', return_value=True):
            self.assertTrue(folders.overlaps(Path('/mnt/c/Users/Alice/State'), Path('/mnt/c/users/alice/state/secrets')))

    def test_vm_mount_check_selection(self):
        config = dict(workspace='/home/test/project', extra_folders=[])
        with patch.object(host, 'is_mac', return_value=True):
            self.assertTrue(host.needs_mount_check(config))
        with patch.object(host, 'is_mac', return_value=False), patch.object(host, 'is_wsl', return_value=False):
            self.assertFalse(host.needs_mount_check(config))
        with patch.object(host, 'is_mac', return_value=False), patch.object(host, 'is_wsl', return_value=True):
            self.assertFalse(host.needs_mount_check(config))
            self.assertTrue(host.needs_mount_check({**config, 'pi_config': '/mnt/c/Users/test/pi'}))
            self.assertTrue(host.needs_mount_check({**config, 'extra_folders': [dict(source='/mnt/c/Data')]}))

    def test_vm_loopback_addresses(self):
        digest = editor_settings.password_hash('test-password-long')
        with patch.object(host, 'is_mac', return_value=True):
            self.assertEqual(editor_settings.validate()['address'], '')
            self.assertEqual(editor_settings.validate(dict(address='127.0.0.1', password_hash=digest))['address'], '127.0.0.1')
            with self.assertRaisesRegex(ValueError, 'automatic addressing'):
                editor_settings.validate(dict(address='127.2.3.4', password_hash=digest))
        with patch.object(host, 'is_mac', return_value=False), patch.object(host, 'is_wsl', return_value=False):
            self.assertEqual(editor_settings.validate(dict(address='127.2.3.4', password_hash=digest))['address'], '127.2.3.4')

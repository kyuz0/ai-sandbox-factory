import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_sandbox_factory import sandbox, system_packages


class SystemPackagesTests(unittest.TestCase):
    config = {'name': 'example', 'engine': 'podman', 'network': 'allowlist'}
    container = {'Id': 'fixture-id', 'State': {'Running': True}, 'Config': {
        'Env': ['LD_AUDIT=/workspace/fixture.so', 'APT_CONFIG=/workspace/apt.conf', 'SECRET=fixture-secret'],
    }}

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        (self.state / 'allowlist.txt').write_text('deb.debian.org:80\n')
        probe = patch.object(system_packages, 'repository_destinations', autospec=True,
                             return_value=[{'host': 'deb.debian.org', 'port': 80}])
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def test_accepts_names_and_rejects_apt_flags_and_other_expressions(self):
        self.assertEqual(system_packages.package_names(['jq', 'g++', 'jq', 'python3.13']), ['g++', 'jq', 'python3.13'])
        for value in ('--allow-unauthenticated', 'curl-', 'curl=2', 'curl:amd64', '/tmp/pkg.deb', 'https://example.invalid', 'jq;id'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Debian package names') as raised:
                system_packages.package_names([value])
            self.assertIn(repr(value),str(raised.exception))

    def test_host_exec_passes_only_clean_environment_and_keeps_existing_egress(self):
        command = system_packages.command(self.config, self.container, ['jq'])
        self.assertEqual(command[:6], ['podman', 'exec', '--user', '0:0', '--workdir', '/'])
        for entry in ('LD_AUDIT=', 'APT_CONFIG=', 'SECRET=', 'http_proxy=http://127.0.0.1:3128'):
            self.assertIn(entry, command)
        self.assertNotIn('fixture-secret', ' '.join(command))
        self.assertNotIn('--privileged', command)
        self.assertEqual(command[-2:], ['factory-apt', 'jq'])
        self.assertIn('CapBnd:', system_packages.INSTALL)
        self.assertIn('NoNewPrivs:', system_packages.INSTALL)
        self.assertIn('--no-remove', system_packages.INSTALL)
        unrestricted = system_packages.command({**self.config, 'network': 'unrestricted'}, self.container, ['jq'])
        self.assertFalse(any('http_proxy=' in argument for argument in unrestricted))

    def test_stopped_or_cancelled_job_does_not_start_or_touch_the_container(self):
        with patch.object(sandbox, 'run') as run, patch.object(sandbox, 'inspect', return_value=None) as inspect:
            with self.assertRaisesRegex(ValueError, 'Step 1 of 2.*Start the sandbox'):
                system_packages.install(self.config, ['jq'], None, state=self.state)
            with TemporaryDirectory() as directory:
                inspect.return_value = self.container
                system_packages.install(self.config, ['jq'], Path(directory), state=self.state)
            run.assert_not_called()
            self.probe.assert_not_called()

    def test_package_error_exposes_phase_exit_status_and_repo_settings(self):
        with patch.object(sandbox, 'inspect', return_value=self.container), \
                patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 100)) as run:
            with self.assertRaisesRegex(ValueError, 'Step 2 of 2.*could not install jq.*100.*Network and Web Search'):
                system_packages.install(self.config, ['jq'], None, state=self.state)
            run.assert_called_once_with(system_packages.command(self.config, self.container, ['jq']), check=False)

    def test_missing_repository_is_reported_before_root_apt_starts(self):
        self.probe.return_value = [{'host': 'security.debian.org', 'port': 443}]
        with patch.object(sandbox, 'inspect', return_value=self.container), patch.object(sandbox, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'security.debian.org:443.*No APT installation started'):
                system_packages.install(self.config, ['jq'], None, state=self.state)
            run.assert_not_called()

    def test_unrestricted_install_does_not_request_or_probe_network(self):
        with patch.object(sandbox, 'inspect', return_value=self.container), \
                patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertTrue(system_packages.install({**self.config, 'network': 'unrestricted'}, ['jq'], None, state=self.state))
            run.assert_called_once()
            self.probe.assert_not_called()


class RepositoryDestinations(unittest.TestCase):
    def test_actual_apt_uri_output_is_reduced_to_exact_hosts_and_ports(self):
        output = """'http://deb.debian.org/debian/dists/trixie/InRelease' lists 0
'http://deb.debian.org/debian/dists/trixie/main/binary-amd64/Packages.xz' lists 0
'https://fixture-user:fixture-password@Repo.Example:8443/private/InRelease' lists 0
'file:/opt/repo/Packages' lists 0
N: Repository notice.
"""
        with patch.object(system_packages.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, output, '')) as run:
            result = system_packages.repository_destinations(SystemPackagesTests.config, SystemPackagesTests.container)
        self.assertEqual(result, [{'host': 'deb.debian.org', 'port': 80}, {'host': 'repo.example', 'port': 8443}])
        argv = run.call_args.args[0]
        self.assertNotIn('--user', argv)
        self.assertIn('APT_CONFIG=', argv)
        self.assertIn('LD_AUDIT=', argv)
        self.assertNotIn('fixture-secret', ' '.join(argv))
        self.assertEqual(argv[-3:], ['/bin/sh', '-c', system_packages.REPOSITORY_PROBE])
        self.assertIn('Dir::State::lists=', argv[-1])
        self.assertIs(run.call_args.kwargs['stdin'], subprocess.DEVNULL)

    def test_unsupported_or_invalid_destinations_never_expose_repo_credentials(self):
        for uri in ('ftp://fixture-user:fixture-password@repo.example/path', 'https://127.0.0.1/repo',
                    'https://repo.example:invalid/private'):
            with self.subTest(uri=uri), patch.object(system_packages.subprocess, 'run',
                    return_value=subprocess.CompletedProcess([], 0, f"'{uri}' lists 0\n", '')):
                with self.assertRaisesRegex(ValueError, 'HTTP/HTTPS') as raised:
                    system_packages.repository_destinations(SystemPackagesTests.config, SystemPackagesTests.container)
                self.assertNotIn('fixture-password', str(raised.exception))

    def test_failed_apt_discovery_cannot_be_mistaken_for_no_required_destinations(self):
        with patch.object(system_packages.subprocess, 'run', return_value=subprocess.CompletedProcess([], 100, '', 'bad repository')):
            with self.assertRaisesRegex(ValueError, 'repository destinations.*exit 100'):
                system_packages.repository_destinations(SystemPackagesTests.config, SystemPackagesTests.container)

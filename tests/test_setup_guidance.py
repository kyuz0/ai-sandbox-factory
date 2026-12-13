"""First-run guidance through the installed launcher's host checks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import host_platform as host


def info(version='5.7.0', rootless=True):
    return {'host': {'security': {'rootless': rootless}}, 'version': {'Version': version}}


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('platform.system', return_value='Linux'))
        self.enterContext(patch('platform.release', return_value='6.8.0'))
        self.enterContext(patch('platform.freedesktop_os_release', return_value={'ID': 'ubuntu'}))

    def test_doctor_over_real_path_and_subprocesses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            podman = root / 'podman'
            script = (f'import sys;sys.path.insert(0,{str(Path(host.__file__).resolve().parents[1])!r});'
                      'import platform,runpy;platform.system=lambda:"Linux";'
                      'platform.release=lambda:"6.8-microsoft-standard-WSL2";'
                      'platform.freedesktop_os_release=lambda:{"ID":"ubuntu"};'
                      'sys.argv=["factory","doctor"];runpy.run_module("ai_sandbox_factory",run_name="__main__")')
            def doctor(expected, status=1):
                result = subprocess.run([sys.executable, '-I', '-c', script], capture_output=True, text=True,
                                        env={**os.environ, 'PATH': directory, 'XDG_CONFIG_HOME': directory},
                                        input='unrelated input')
                self.assertEqual(result.returncode, status, result.stderr + result.stdout)
                self.assertEqual(result.stderr, '')
                self.assertIn(expected, result.stdout)
                if status:
                    self.assertIn('platforms.md#windows', result.stdout)
                return result.stdout
            self.assertNotIn('Git', doctor('sudo apt install podman uidmap passt'))
            def engine(output, exit_code=0):
                podman.write_text('#!/bin/sh\n[ "$*" = "info --format json" ] || exit 10\n'
                                  'if read line; then exit 11; fi\n'
                                  f"echo '{output}'\nexit {exit_code}\n")
                podman.chmod(0o700)
            engine('broken')
            doctor('Cannot read the Podman')
            engine(json.dumps(info('4.2.0')))
            doctor('Podman 4.2.0 is too old')
            engine(json.dumps(info(rootless=False)))
            doctor('regular user')
            engine(json.dumps(info()))
            doctor('sudo apt install git')
            (root / 'git').symlink_to('/bin/sh')
            self.assertEqual(doctor('ready', 0), 'Factory setup is ready.\n')

    def test_windows_and_mac_before_engine_lookup(self):
        with patch('platform.release', return_value='4.4.0-19041-Microsoft'):
            self.assertIn('wsl --set-version', host.setup_issues('podman')[0])
        with patch('platform.system', return_value='Darwin'), patch('platform.mac_ver', return_value=('14.2', (), 'arm64')):
            self.assertIn('macOS 15', host.setup_issues('podman')[0])
        with patch('platform.system', return_value='Darwin'), patch('platform.mac_ver', return_value=('15.2', (), 'arm64')), \
                patch.object(host.shutil, 'which', return_value='/bin/tool'), \
                patch.object(host.subprocess, 'check_output', return_value='{}'):
            self.assertIn('podman system connection list', host.setup_issues('podman')[0])

    def test_intel_python_on_apple_silicon(self):
        with patch('platform.system', return_value='Darwin'), patch('platform.mac_ver', return_value=('15.2', (), 'x86_64')), \
                patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '0', '')) as probe, \
                patch.object(host.shutil, 'which', return_value=None):
            self.assertIn('Intel processor', host.setup_issues('podman')[0])
            probe.return_value.stdout = '1'
            self.assertIn('brew install podman', host.setup_issues('podman')[0])

    def test_installer_matches_distribution(self):
        for distro, package in [('fedora', 'shadow-utils'), ('arch', 'shadow'), ('opensuse', 'shadow'), ('debian', 'uidmap')]:
            with patch('platform.freedesktop_os_release', return_value={'ID': distro}):
                self.assertEqual(host._install('uidmap').split()[-1], package)
        with patch('platform.freedesktop_os_release', return_value={'ID': 'ubuntu', 'VERSION_ID': '22.04'}):
            self.assertIn('Ubuntu 24.04', host._install('podman'))
            with patch('platform.release', return_value='6.8-microsoft-standard-WSL2'):
                self.assertIn('wsl --install -d Ubuntu-26.04', host._install('podman'))
        data = info()
        for rows in ([], [{'size': 1}]):
            data['host']['idMappings'] = {'uidmap': rows}
            host._validate_podman(data, machine=True)
            if not rows:
                host._validate_podman(data, machine=False)

    def test_selected_engine_and_feature_scope(self):
        def issues(engine, output='', error=''):
            with patch.object(host.shutil, 'which', return_value='/bin/tool'), \
                    patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess(
                        [], int(bool(error)), output, error)) as run:
                result = host.setup_issues(engine)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0][:2], [engine, 'info'])
                self.assertIs(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
                return result
        self.assertEqual(issues('docker', '"28.0"'), [])
        self.assertIn('Start Docker', issues('docker', error='permission denied')[0])
        self.assertEqual(issues('podman', json.dumps(info('4.3.0'))), [])
        self.assertIn('sudo apt install uidmap', issues('podman', error='newuidmap not found')[0])
        self.assertIn('disk space', issues('podman', error='no space left on device')[0])
        data = info()
        data['host']['idMappings'] = {'uidmap': [{'size': 1}]}
        self.assertIn('/etc/subuid', issues('podman', json.dumps(data))[0])
        for malformed in (None, [], {}, {'host': None}, info('xyz'), info(rootless='true')):
            self.assertIn('Cannot read', issues('podman', json.dumps(malformed))[0])

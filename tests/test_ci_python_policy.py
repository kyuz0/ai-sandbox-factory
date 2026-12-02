"""Check the Python release gates against the package's declared interpreter range."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
SETUP = './.github/actions/setup-python'


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())


class PythonPolicyTests(unittest.TestCase):
    def test_setup_uses_changed_package_floor_and_latest_stable(self):
        steps = yaml.safe_load((ROOT / SETUP / 'action.yml').read_text())['runs']['steps']
        read, minimum, latest = steps
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tools = root / 'tools'
            tools.mkdir()
            (tools / 'python3').symlink_to(sys.executable)
            ambient = root / 'ambient'
            ambient.mkdir()
            old_python = ambient / 'python3'
            old_python.write_text('#!/bin/sh\necho "Unexpected system Python" >&2\nexit 99\n')
            old_python.chmod(0o755)
            self.enterContext(patch.dict(os.environ, {'PATH': str(ambient) + os.pathsep + os.environ['PATH']}))
            environment = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH']}
            output = root / 'output'
            with (ROOT / 'pyproject.toml').open('rb') as source:
                declared = tomllib.load(source)['project']['requires-python']
            cases = [(declared, None), ('>=3.11,<3.16', '3.11'), ('>=3.12', '3.12')]
            for requirement, minor in cases:
                (root / 'pyproject.toml').write_text(f'[project]\nrequires-python = "{requirement}"\n')
                output.write_text('')
                subprocess.run(['bash', '-e', '-c', read['run']], cwd=root, check=True,
                               env={**environment, 'GITHUB_OUTPUT': str(output)})
                version = output.read_text().strip().removeprefix('version=')
                if minor is None:
                    self.assertIn(f'**Python {version}+**', (ROOT / 'README.md').read_text())
                else:
                    self.assertEqual(version, minor)
            for requirement in ('<3.16', '>=3.12,>=3.14'):
                (root / 'pyproject.toml').write_text(f'[project]\nrequires-python = "{requirement}"\n')
                result = subprocess.run(['bash', '-e', '-c', read['run']], cwd=root,
                                        capture_output=True, text=True,
                                        env={**environment, 'GITHUB_OUTPUT': str(output)})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(requirement, result.stderr)
        self.assertEqual(read['if'], minimum['if'])
        self.assertEqual(minimum['if'], "inputs.minimum == 'true'")
        self.assertEqual(minimum['with']['python-version'], '${{ steps.' + read['id'] + '.outputs.version }}')
        self.assertEqual(latest['if'], "inputs.minimum != 'true'")
        self.assertEqual(latest['with']['python-version-file'], 'pyproject.toml')
        for step in (minimum, latest):
            self.assertTrue(step['with']['check-latest'])
            self.assertFalse(step['with'].get('allow-prereleases', False))

    def test_each_interpreter_runs_every_shard_before_release(self):
        jobs = workflow('checks')['jobs']
        python = jobs['python']
        matrix = python['strategy']['matrix']
        self.assertCountEqual(matrix['runtime'], ['minimum', 'latest'])
        setup = next(s for s in python['steps'] if s.get('uses') == SETUP)
        self.assertEqual(setup['with']['minimum'], "${{ matrix.runtime == 'minimum' }}")
        command = next(s['run'] for s in python['steps'] if '--shard' in s.get('run', ''))
        groups = matrix['group']
        self.assertCountEqual(groups, range(1, len(groups) + 1))
        self.assertEqual(command.split('--shard ', 1)[1].strip(), '${{ matrix.group }} ' + str(len(groups)))
        self.assertIn('python', jobs['test']['needs'])
        self.assertIn('test "${{ needs.python.result }}" = success', jobs['test']['steps'][0]['run'])
        self.assertIn('test', jobs['release']['needs'])
        for name, job in jobs.items():
            if name != 'python':
                self.assertNotIn('runtime', job.get('strategy', {}).get('matrix', {}))

    def test_only_container_lock_compiler_selects_its_own_python(self):
        exceptions = []
        for name in ('checks', 'images', 'maintenance'):
            for job, spec in workflow(name)['jobs'].items():
                for step in spec.get('steps', []):
                    if step.get('uses', '').startswith('actions/setup-python@'):
                        exceptions.append((name, job, step['with']['python-version']))
        self.assertEqual(exceptions, [('maintenance', 'prepare', '3.13')])

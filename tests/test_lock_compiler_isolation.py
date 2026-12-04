"""Maintenance compiler code returns validated data without publisher access."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_image_dependency_updates import ROOT, updates


class CompilerIsolation(unittest.TestCase):
    def test_invocation_mounts_only_staged_inputs_and_output_without_host_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs = Path(directory)
            (inputs / 'package.json').write_text('{"dependencies":{}}')
            def run(args, **kwargs):
                self.assertEqual(args[:3], ['podman', 'run', '--rm'])
                self.assertIn('--http-proxy=false', args)
                self.assertIn('--userns=keep-id', args)
                self.assertIn('--cap-drop=ALL', args)
                self.assertIn('--security-opt=no-new-privileges', args)
                self.assertNotIn('--privileged', args)
                self.assertNotIn('--pid=host', args)
                self.assertNotIn('--env-host', args)
                self.assertNotIn('publisher-secret', ' '.join(args))
                mounts = [args[i + 1] for i, value in enumerate(args) if value == '--volume']
                self.assertEqual(len(mounts), 2)
                self.assertIn(str(inputs) + ':/inputs:ro,Z', mounts)
                output = Path(next(value.removesuffix(':/outputs:rw,Z') for value in mounts if value.endswith(':/outputs:rw,Z')))
                (output / 'package-lock.json').write_text('{"packages":{"":{}}}')
                return subprocess.CompletedProcess(args, 0)
            with patch.object(updates.shutil, 'which', return_value='/usr/bin/podman'), \
                 patch.dict(os.environ, {'GITHUB_TOKEN': 'publisher-secret'}), \
                 patch.object(updates.subprocess, 'run', side_effect=run):
                text = updates.compile_lock(updates.Edits(ROOT), 'node', inputs, 'true', 'package-lock.json')
            self.assertEqual(json.loads(text), {'packages': {'': {}}})

    def test_regular_output_is_read_but_symlinks_and_pipes_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'lock'
            path.write_text('safe')
            self.assertEqual(updates.compiler_output(path), 'safe')
            link = root / 'link'
            link.symlink_to(path)
            with self.assertRaisesRegex(ValueError, 'Cannot read compiler output link'):
                updates.compiler_output(link)
            pipe = root / 'pipe'
            os.mkfifo(pipe)
            with self.assertRaisesRegex(ValueError, 'not a regular file'):
                updates.compiler_output(pipe)

    def test_lock_cannot_change_the_trusted_root_declarations_or_fetch_other_sources(self):
        package = {'dependencies': {'tool': '1.2.3'}}
        allowed = {'packages': {'': package, 'node_modules/tool': {'resolved': 'https://registry.npmjs.org/tool/-/tool-1.2.3.tgz'}}}
        updates.validate_npm_lock(allowed, package)
        for value in ({'packages': {}}, {'packages': {'': {'dependencies': {'tool': '9.9.9'}}}},
                      {'packages': {'': package, 'node_modules/tool': {'resolved': 'https://unexpected.invalid/payload.tgz'}}},
                      {'packages': {'': package, 'node_modules/tool': {'resolved': '/host', 'link': True}}}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                updates.validate_npm_lock(value, package)

    def test_selected_python_image_is_derived_without_requiring_that_host_interpreter(self):
        reference = updates.compiler_image(updates.Edits(ROOT), 'python')
        self.assertTrue(reference.startswith('docker.io/library/python:'))
        self.assertIn('@sha256:', reference)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'ai_sandbox_factory/connectors/companion/Dockerfile'
            path.parent.mkdir(parents=True)
            path.write_text('FROM docker.io/library/python:3.99-slim-example@sha256:' + 'a' * 64 + '\n')
            self.assertIn('python:3.99-', updates.compiler_image(updates.Edits(root), 'python'))

    def test_python_compiler_directives_or_urls_cannot_be_published(self):
        for bad in ('--extra-index-url https://unexpected.invalid', '-r /host/secret', 'tool @ https://unexpected.invalid/tool.whl', 'tool>=1'):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for base in ('ai_sandbox_factory/containers/dev/document-requirements',
                             'ai_sandbox_factory/containers/aws-access/client/requirements'):
                    path = root / (base + '.txt')
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('tool==1.0.0\n')
                    path.with_suffix('.in').write_text('tool\n')
                with patch.object(updates, 'compile_lock', return_value=bad + '\n'):
                    result = updates.update(root, apply=True, components=['python'])
                self.assertEqual(result['python']['status'], 'failed')
                self.assertIn(bad, result['python']['error'])
                self.assertEqual((root / 'ai_sandbox_factory/containers/dev/document-requirements.txt').read_text(), 'tool==1.0.0\n')

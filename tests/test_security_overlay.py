"""A dependency canary must preserve the complete production-managed input tree."""
import json
import hashlib
import io
import os
import subprocess
from pathlib import Path
import shutil
import tempfile
import tarfile
import unittest
from unittest.mock import Mock, patch

import security_overlay as overlay


class SecurityOverlay(unittest.TestCase):
    def setUp(self):
        self.factory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.context = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.original = self.factory / overlay.SECURITY
        for name, value in {'install.sh': 'set -eu\n', 'agents/assistant.md': 'managed assistant',
                            'config/permissions.json': '{"permission":{"*":"ask"}}',
                            'sources.json': '{}', 'new-managed-module.mjs': 'export const marker = "new";'}.items():
            path = self.original / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
            path.chmod(0o644)
        self.source = {'commit': 'a' * 40, 'url': 'https://example.invalid/source', 'sha256': 'b' * 64}

    def test_new_production_inputs_arrive_without_a_fixture_allowlist_change(self):
        expected = overlay.stage(self.factory, self.context, self.source)
        overlay.verify(self.context, expected)
        for original in self.original.rglob('*'):
            if original.is_file() and original.name != 'sources.json':
                self.assertEqual((self.context / original.relative_to(self.original)).read_bytes(), original.read_bytes())
        self.assertIn('new-managed-module.mjs', expected)
        self.assertEqual(json.loads((self.context / 'sources.json').read_text()), {'pi-packages': self.source})

    def test_incomplete_staging_cannot_certify_itself_or_start_a_build(self):
        stage = overlay.stage
        def incomplete(*args):
            expected = stage(*args)
            shutil.rmtree(self.context / 'agents')
            return expected
        execute = Mock()
        with patch.object(overlay, 'stage', side_effect=incomplete), self.assertRaisesRegex(ValueError, 'agents/assistant.md.*missing or changed'):
            overlay.build(self.factory, self.context, self.output, self.source, 'fixture-base', 'fixture-tag', source_inputs={}, execute=execute)
        execute.assert_not_called()

    def test_content_and_permission_changes_are_detected_before_clients(self):
        expected = overlay.stage(self.factory, self.context, self.source)
        path = self.context / 'new-managed-module.mjs'
        path.write_text('changed')
        with self.assertRaisesRegex(ValueError, 'new-managed-module.mjs'):
            overlay.verify(self.context, expected)
        path.write_bytes((self.original / 'new-managed-module.mjs').read_bytes())
        path.chmod(0o600)
        with self.assertRaisesRegex(ValueError, 'new-managed-module.mjs'):
            overlay.verify(self.context, expected)

    def test_symlinked_managed_input_is_rejected_even_with_matching_content(self):
        expected = overlay.stage(self.factory, self.context, self.source)
        path = self.context / 'new-managed-module.mjs'
        path.unlink()
        path.symlink_to(self.original / path.name)
        with self.assertRaisesRegex(ValueError, 'new-managed-module.mjs.*missing or changed'):
            overlay.verify(self.context, expected)

    def test_installed_stamp_versions_and_duplicate_goal_are_checked(self):
        expected = overlay.stage(self.factory, self.context, self.source)
        (self.context / 'source-commit').write_text('a' * 40)
        selected = {name: '1.2.3' for name in overlay.ACTIVE}
        (self.context / 'package.json').write_text(json.dumps({'dependencies': selected}))
        for name in overlay.ACTIVE:
            path = self.context / 'node_modules' / name / 'package.json'
            path.parent.mkdir(parents=True)
            path.write_text('{"version":"1.2.3"}')
        self.assertEqual(overlay.verify(self.context, expected, 'a' * 40), selected)
        with self.assertRaisesRegex(ValueError, 'source stamp.*differs from reviewed commit'):
            overlay.verify(self.context, expected, 'b' * 40)
        package = self.context / 'node_modules' / overlay.ACTIVE[0] / 'package.json'
        package.write_text('{"version":"9.9.9"}')
        with self.assertRaisesRegex(ValueError, 'installed 9.9.9, selected 1.2.3'):
            overlay.verify(self.context, expected, 'a' * 40)
        package.write_text('{"version":"1.2.3"}')
        (self.context / 'node_modules/pi-goal').mkdir()
        with self.assertRaisesRegex(ValueError, 'pi-goal package remains installed'):
            overlay.verify(self.context, expected, 'a' * 40)

    def test_container_verification_rejects_non_root_managed_ownership(self):
        expected = overlay.stage(self.factory, self.context, self.source)
        # Files belong to this test's ordinary host user, unlike installed assets.
        if os.getuid() == 0:
            self.skipTest('The non-root ownership fixture requires an ordinary test user')
        with self.assertRaisesRegex(ValueError, 'Managed security input.*missing or changed'):
            overlay.verify(self.context, expected, require_root_owner=True)

    def test_container_verification_missing_manifest_is_an_argument_error(self):
        with patch('sys.argv', ['security_overlay.py', '--verify-root', str(self.context)]), \
             patch('sys.stderr', new_callable=io.StringIO) as error, self.assertRaises(SystemExit) as raised:
            overlay.main()
        self.assertEqual(raised.exception.code, 2)
        self.assertIn('--verify-root requires --manifest and --source-commit', error.getvalue())

    def test_failed_installer_stops_before_image_inspection_or_clients(self):
        execute = Mock(side_effect=ValueError('Production security installation exited 1: native compiler diagnostic'))
        inspect = Mock()
        with self.assertRaisesRegex(ValueError, 'native compiler diagnostic'):
            overlay.build(self.factory, self.context, self.output, self.source, 'fixture-base', 'fixture-tag', source_inputs={}, execute=execute, inspect=inspect)
        execute.assert_called_once()
        inspect.assert_not_called()

    def test_missing_host_prerequisite_names_the_fix(self):
        with self.assertRaisesRegex(ValueError, 'socat.*Install these host tools before building'):
            overlay.prerequisites(lambda name: '/usr/bin/podman' if name == 'podman' else None)

    def test_production_installer_stops_on_the_first_failed_command(self):
        tools = self.output / 'bin'
        tools.mkdir()
        trace = self.output / 'commands.txt'
        for name, code in (('python3', 17), ('npm', 0), ('rm', 0)):
            executable = tools / name
            executable.write_text('#!/bin/sh\nprintf "%s\\n" "' + name + ' $*" >> "$TRACE"\nexit ' + str(code) + '\n')
            executable.chmod(0o755)
        result = subprocess.run(['sh', str(overlay.ROOT / overlay.SECURITY / 'install.sh')],
                                env={'PATH': str(tools) + os.pathsep + os.defpath, 'TRACE': str(trace)}, capture_output=True)
        self.assertEqual(result.returncode, 17)
        self.assertEqual(trace.read_text().splitlines(), ['python3 /opt/pi-security/fetch.py'])

    def test_missing_prerequisite_prevents_imports_downloads_and_builds(self):
        with patch('sys.argv', ['security_overlay.py', '--source-commit', 'a' * 40, '--output', str(self.output)]), \
             patch.object(overlay, 'prerequisites', side_effect=ValueError('socat is missing')), \
             patch.object(overlay, 'build') as build, self.assertRaisesRegex(ValueError, 'socat'):
            overlay.main()
        build.assert_not_called()

    def test_missing_browser_prerequisite_prevents_downloads_and_builds(self):
        with patch('sys.argv', ['security_overlay.py', '--source-commit', 'a' * 40, '--output', str(self.output)]), \
             patch.object(overlay, 'prerequisites'), \
             patch.object(overlay, 'browser_prerequisite', side_effect=ValueError('Chromium executable is missing')), \
             patch.object(overlay.urllib.request, 'urlopen') as download, \
             patch.object(overlay, 'build') as build, self.assertRaisesRegex(ValueError, 'Chromium executable'):
            overlay.main()
        download.assert_not_called()
        build.assert_not_called()

    def test_installed_source_manifests_are_bound_to_the_original_archive(self):
        blob = io.BytesIO()
        values = {'package.json': b'{"dependencies":{}}', 'package-lock.json': b'{"lockfileVersion":3}'}
        with tarfile.open(fileobj=blob, mode='w:gz') as archive:
            for name, content in values.items():
                entry = tarfile.TarInfo('repo-commit/' + name)
                entry.size, entry.mode = len(content), 0o644
                archive.addfile(entry, io.BytesIO(content))
        inputs = overlay.archive_inputs(blob.getvalue())
        self.assertEqual(inputs['package.json'], {'sha256': hashlib.sha256(values['package.json']).hexdigest(), 'mode': 0o644})
        overlay.build(self.factory, self.context, self.output, self.source, 'fixture-base', 'fixture-tag',
                      source_inputs=inputs, execute=Mock(), inspect=Mock(return_value='c' * 64))
        expected = json.loads((self.output / 'managed-inputs.json').read_text())
        for name, content in values.items():
            installed = self.context / name
            installed.write_bytes(content)
            installed.chmod(inputs[name]['mode'])
        overlay.verify(self.context, expected)
        (self.context / 'package.json').write_text('{"dependencies":{"changed":"1.0.0"}}')
        with self.assertRaisesRegex(ValueError, 'package.json.*missing or changed'):
            overlay.verify(self.context, expected)
        empty = io.BytesIO()
        with tarfile.open(fileobj=empty, mode='w:gz'):
            pass
        with self.assertRaisesRegex(ValueError, 'missing its root'):
            overlay.archive_inputs(empty.getvalue())

    def test_dependency_installation_is_shared_with_the_production_recipe(self):
        docker = (overlay.ROOT / 'ai_sandbox_factory/containers/dev/Dockerfile').read_text()
        self.assertIn('COPY security/ /opt/pi-security/', docker)
        self.assertIn('RUN sh /opt/pi-security/install.sh', docker)
        self.assertNotIn('RUN python3 /opt/pi-security/fetch.py', docker)
        script = (overlay.ROOT / overlay.SECURITY / 'install.sh').read_text()
        self.assertIn('set -eu', script)
        self.assertIn('npm ci --omit=dev --prefix /opt/pi-security', script)
        self.assertIn('scripts/prepare-container.py', script)

    def test_overlay_uses_the_released_base_without_certifying_changed_recipes(self):
        index = self.output / 'index.json'
        reference = 'docker.io/kyuz0/ai-sandbox-factory-pi-stock@sha256:' + 'c' * 64
        index.write_text(json.dumps({'version': 1, 'images': {'released-recipe': {'linux/amd64': reference},
            'unrelated-recipe': {'linux/amd64': 'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:' + 'd' * 64}}}))
        self.assertEqual(overlay.released_base(index, 'linux/amd64'), reference)
        with self.assertRaisesRegex(ValueError, 'released pi-stock image for linux/arm64'):
            overlay.released_base(index, 'linux/arm64')
        value = json.loads(index.read_text())
        value['images']['ambiguous-recipe'] = {'linux/amd64': reference[:-1] + 'd'}
        index.write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, 'expected one digest-pinned'):
            overlay.released_base(index, 'linux/amd64')
        index.write_text(json.dumps({'version': 1, 'images': {'bad': {'linux/amd64': reference[:-1]}}}))
        with self.assertRaisesRegex(ValueError, 'digest-pinned'):
            overlay.released_base(index, 'linux/amd64')


if __name__ == '__main__':
    unittest.main()

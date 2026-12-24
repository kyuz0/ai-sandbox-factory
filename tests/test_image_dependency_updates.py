"""Update discovery must change complete, explicit pins or leave them intact."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('image_dependency_updates', ROOT / 'scripts/update_image_dependencies.py')
updates = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updates)


class DependencyUpdates(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in (updates.AGENTS, 'ai_sandbox_factory/containers/opencode/Dockerfile', 'ai_sandbox_factory/containers/dev/Dockerfile',
                     'ai_sandbox_factory/sandbox.py', 'ai_sandbox_factory/browser_editor.py',
                     'ai_sandbox_factory/containers/primary/Dockerfile',
                     'ai_sandbox_factory/containers/aws-access/client/Dockerfile',
                     'ai_sandbox_factory/containers/dev/extensions.lock.json',
                     'ai_sandbox_factory/connectors/companion/Dockerfile'):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        self.pins = json.loads((self.root / updates.AGENTS).read_text())

    def test_ci_tools_refresh_workflow_linter_with_scanner_and_keep_failure_atomic(self):
        workflow = self.root / '.github/workflows/checks.yml'
        workflow.parent.mkdir(parents=True)
        original = ('steps:\n  - uses: docker://rhysd/actionlint:1.7.11\n'
                    '  - uses: aquasecurity/setup-trivy@' + 'a' * 40 + ' # v0.3.0\n'
                    '    with:\n      version: v0.76.0\n')
        workflow.write_text(original)
        replies = [{'tag_name': 'v0.77.0'}, {'tag_name': 'v0.3.1'},
                   {'object': {'type': 'commit', 'sha': 'b' * 40}}, {'tag_name': 'v1.7.12'}]
        with patch.object(updates, 'request', side_effect=replies):
            result = updates.update(self.root, apply=True, components=['ci-tools'])
        self.assertEqual(result['ci-tools']['status'], 'updated')
        revised = workflow.read_text()
        self.assertIn('actionlint:1.7.12', revised)
        self.assertIn('setup-trivy@' + 'b' * 40, revised)
        self.assertIn('version: v0.77.0', revised)
        with patch.object(updates, 'request', side_effect=replies):
            self.assertEqual(updates.update(self.root, components=['ci-tools'])['ci-tools']['status'], 'current')
        for last in ({'tag_name': 'v1.7.10'}, {'tag_name': 'v2.0.0-beta.1'}, ValueError('HTTP 503')):
            with self.subTest(last=last), patch.object(updates, 'request', side_effect=[*replies[:3], last]):
                result = updates.update(self.root, apply=True, components=['ci-tools'])
                self.assertEqual(result['ci-tools']['status'], 'failed')
                self.assertEqual(workflow.read_text(), revised)

    def test_ci_scanner_and_setup_updates_reject_older_vendor_versions_atomically(self):
        workflow = self.root / '.github/workflows/checks.yml'
        workflow.parent.mkdir(parents=True)
        original = ('steps:\n  - uses: aquasecurity/setup-trivy@' + 'a' * 40 + ' # v0.3.1\n'
                    '    with:\n      version: v0.77.0\n')
        workflow.write_text(original)
        for scanner, setup in [('v0.76.0', 'v0.3.1'), ('v0.77.0', 'v0.3.0')]:
            replies = [{'tag_name': scanner}, {'tag_name': setup},
                       {'object': {'type': 'commit', 'sha': 'b' * 40}}]
            with self.subTest(scanner=scanner, setup=setup), patch.object(updates, 'request', side_effect=replies):
                result = updates.update(self.root, apply=True, components=['ci-tools'])
            self.assertEqual(result['ci-tools']['status'], 'failed')
            self.assertIn('exceeds upstream stable', result['ci-tools']['error'])
            self.assertEqual(workflow.read_text(), original)

    def test_ci_setup_reader_accepts_its_bare_tag_output_and_verified_unchanged_commit(self):
        workflow = self.root / '.github/workflows/checks.yml'
        workflow.parent.mkdir(parents=True)
        replies = [{'tag_name': 'v0.77.0'}, {'tag_name': '0.3.2'},
                   {'object': {'type': 'commit', 'sha': 'b' * 40}}]
        for annotation, commit, allowed in [('# v0.3.1', 'a', True), ('# 0.3.1', 'a', True),
                                             ('', 'b', True), ('', 'a', False)]:
            original = ('steps:\n  - uses: aquasecurity/setup-trivy@' + commit * 40 + ' ' + annotation + '\n'
                        '    with:\n      version: v0.77.0\n')
            workflow.write_text(original)
            with self.subTest(annotation=annotation, commit=commit), patch.object(updates, 'request', side_effect=replies):
                result = updates.update(self.root, apply=True, components=['ci-tools'])
            self.assertEqual(result['ci-tools']['status'], 'updated' if allowed else 'failed')
            if not allowed:
                self.assertEqual(workflow.read_text(), original)
                continue
            self.assertIn('# 0.3.2', workflow.read_text())
            with patch.object(updates, 'request', side_effect=replies):
                self.assertEqual(updates.update(self.root, components=['ci-tools'])['ci-tools']['status'], 'current')

    def test_available_update_does_not_claim_to_have_applied_or_write_files(self):
        path = self.root / updates.AGENTS
        before = path.read_bytes()
        with patch.object(updates, 'request', return_value={'version': '99.1.0'}):
            result = updates.update(self.root, components=['codex'])
        self.assertEqual(result['codex']['status'], 'available')
        self.assertEqual(path.read_bytes(), before)

    def test_codex_controller_and_advisor_share_the_updated_pin(self):
        with patch.object(updates, 'request', return_value={'version': '99.1.0'}):
            result = updates.update(self.root, apply=True, components=['codex'])
        self.assertEqual(result['codex']['status'], 'updated')
        self.assertEqual(json.loads((self.root / updates.AGENTS).read_text())['codex'], {'version': '99.1.0'})
        self.assertEqual(json.loads((self.root / updates.AGENTS).read_text())['claude'], self.pins['claude'])
        for name in ('primary', 'advisor'):
            source = (ROOT / f'ai_sandbox_factory/containers/{name}/Dockerfile').read_text()
            self.assertIn('agent-versions.json', source)
            self.assertIn('install-agent.py', source)
            self.assertNotIn('npm install -g @openai/codex\n', source)

    def test_same_version_is_current_but_older_upstream_needs_review(self):
        for version in (self.pins['codex']['version'], '0.1.0'):
            with self.subTest(version=version), patch.object(updates, 'request', return_value={'version': version}):
                result = updates.update(self.root, apply=True, components=['codex'])
                self.assertFalse(result['codex']['changed'])
                self.assertEqual(result['codex']['status'], 'current' if version == self.pins['codex']['version'] else 'failed')
                self.assertEqual(json.loads((self.root / updates.AGENTS).read_text()), self.pins)

    def test_missing_empty_prerelease_and_transport_error_never_count_as_current(self):
        path = self.root / updates.AGENTS
        original = path.read_bytes()
        for value in ({}, {'version': ''}, {'version': '99.1.0-beta.1'}, ValueError('HTTP 503 from registry')):
            with self.subTest(value=value):
                with patch.object(updates, 'request', **({'side_effect': value} if isinstance(value, Exception) else {'return_value': value})):
                    result = updates.update(self.root, apply=True, components=['codex'])
                self.assertEqual(result['codex']['status'], 'failed')
                self.assertTrue(result['codex']['error'])
                self.assertEqual(path.read_bytes(), original)

        # A partial GET must never be parsed as a successful version check.
        for recover in (True, False):
            partial = updates.http.client.IncompleteRead(b'{"version":"99.0.0"}', 17)
            complete = io.BytesIO(json.dumps({'version': self.pins['codex']['version']}).encode())
            with self.subTest(recover=recover), patch.object(
                    updates.urllib.request, 'urlopen', side_effect=[partial, complete if recover else partial]) as get:
                result = updates.update(self.root, apply=True, components=['codex'])
                self.assertEqual(get.call_count, 2)
                self.assertEqual(result['codex']['status'], 'current' if recover else 'failed')
                if not recover:
                    self.assertIn('IncompleteRead', result['codex']['error'])
                self.assertEqual(path.read_bytes(), original)

    def test_claude_update_includes_both_publisher_checksums(self):
        manifest = {'platforms': {'linux-x64': {'checksum': 'a' * 64}, 'linux-arm64': {'checksum': 'b' * 64}}}
        with patch.object(updates, 'request', side_effect=['99.1.0', manifest]):
            updates.update(self.root, apply=True, components=['claude'])
        pin = json.loads((self.root / updates.AGENTS).read_text())['claude']
        self.assertEqual(pin['version'], '99.1.0')
        self.assertEqual(pin['platforms']['amd64']['sha256'], 'a' * 64)
        self.assertEqual(pin['platforms']['arm64']['sha256'], 'b' * 64)
        self.assertIn('/99.1.0/', pin['platforms']['arm64']['url'])

    def test_incomplete_claude_manifest_keeps_old_pin_but_allows_codex_update(self):
        values = [{'version': '99.0.0'}, '99.1.0', {'platforms': {'linux-x64': {'checksum': 'a' * 64}}}]
        with patch.object(updates, 'request', side_effect=values):
            result = updates.update(self.root, apply=True, components=['codex', 'claude'])
        actual = json.loads((self.root / updates.AGENTS).read_text())
        self.assertEqual(actual['codex']['version'], '99.0.0')
        self.assertEqual(actual['claude'], self.pins['claude'])
        self.assertEqual(result['claude']['status'], 'failed')

    def test_invalid_checksum_and_architecture_release_skew_leave_agy_intact(self):
        first = {'version': '99.1.0', 'url': 'https://storage.googleapis.com/antigravity-public/antigravity-cli/99/linux-x64/cli.tar.gz', 'sha512': 'a' * 128}
        cases = [dict(first, sha512='not a hash'), dict(first, url='http://example.invalid/tool'), dict(first, version='99.2.0')]
        for second in cases:
            with self.subTest(second=second), patch.object(updates, 'request', side_effect=[first, second]):
                result = updates.update(self.root, apply=True, components=['agy'])
                self.assertEqual(result['agy']['status'], 'failed')
                self.assertEqual(json.loads((self.root / updates.AGENTS).read_text()), self.pins)

    def test_pi_changes_both_pins_and_rejects_existing_inconsistency(self):
        with patch.object(updates, 'request', return_value={'version': '99.0.0'}):
            result = updates.update(self.root, apply=True, components=['pi'])
        self.assertTrue(result['pi']['changed'])
        docker = self.root / 'ai_sandbox_factory/containers/dev/Dockerfile'
        python = self.root / 'ai_sandbox_factory/sandbox.py'
        self.assertIn('ARG PI_VERSION=99.0.0', docker.read_text())
        self.assertIn("PI_VERSION = '99.0.0'", python.read_text())
        docker.write_text(docker.read_text().replace('PI_VERSION=99.0.0', 'PI_VERSION=98.0.0'))
        result = updates.update(self.root, apply=True, components=['pi'])
        self.assertEqual(result['pi']['status'], 'failed')
        self.assertIn('differs', result['pi']['error'])
        self.assertIn("PI_VERSION = '99.0.0'", python.read_text())

    def test_editor_missing_checksum_does_not_change_version(self):
        file = self.root / 'ai_sandbox_factory/browser_editor.py'
        original = file.read_bytes()
        release = {'tag_name': 'v99.0.0', 'assets': [{'name': 'code-server-99.0.0-linux-amd64.tar.gz', 'digest': ''}]}
        with patch.object(updates, 'request', return_value=release):
            result = updates.update(self.root, apply=True, components=['editor'])
        self.assertEqual(result['editor']['status'], 'failed')
        self.assertEqual(file.read_bytes(), original)

    def test_base_refresh_ignores_stage_names_and_resolves_repeated_tag_once(self):
        directory = self.root / 'ai_sandbox_factory/containers'
        shutil.rmtree(directory.parent)
        directory.mkdir(parents=True)
        file = directory / 'Dockerfile'
        file.write_text('FROM docker.io/library/node:24 AS tools\nFROM tools\nFROM ${BASE_IMAGE}\nFROM docker.io/library/node:24 AS second\n')
        with patch.object(updates.subprocess, 'check_output', return_value=b'{"mediaType":"application/vnd.oci.image.index.v1+json"}') as inspect:
            result = updates.update(self.root, apply=True, components=['bases'])
        inspect.assert_called_once()
        self.assertTrue(result['bases']['changed'])
        self.assertIn('FROM tools\nFROM ${BASE_IMAGE}\n', file.read_text())
        self.assertEqual(file.read_text().count('@sha256:'), 2)

    def test_owned_frostpi_source_is_never_advanced_by_agent_updates(self):
        source = self.root / 'ai_sandbox_factory/containers/dev/extensions.lock.json'
        original = source.read_bytes()
        with patch.object(updates, 'request', return_value={'version': '99.1.0'}):
            updates.update(self.root, apply=True, components=['pi', 'codex'])
        self.assertEqual(source.read_bytes(), original)


    def next_aws_version(self):
        recipe = self.root / 'ai_sandbox_factory/containers/aws-access/client/Dockerfile'
        minor = re.search(r'aws-cli:2\.(\d+)\.', recipe.read_text()).group(1)
        return f'2.{int(minor) + 1}.0'

    def aws_release(self, url, **kwargs):
        # Other tools share this transaction. Keep them current as real pins advance.
        def pinned(name, pattern):
            recipe = self.root / 'ai_sandbox_factory/containers' / name / 'Dockerfile'
            return re.search(pattern, recipe.read_text()).group(1)

        if 'mitmproxy' in url:
            return {'info': {'version': pinned('primary', r'mitmproxy==([0-9.]+)')}}
        if '/aws/aws-cli/' in url:
            return [{'name': self.next_aws_version()}]
        if '/anomalyco/opencode/' in url:
            return {'tag_name': 'v' + pinned('opencode', r'/download/v([^/]+)/'),
                    'assets': [{'name': f'opencode-linux-{arch}.tar.gz',
                                'digest': 'sha256:' + pinned('opencode', rf'arch={arch}; sha=([a-f0-9]+)')}
                               for arch in ('x64', 'arm64')]}
        if '/sharkdp/fd/' in url:
            return {'tag_name': 'v' + pinned('dev', r'version=([0-9.]+); asset="fd-')}
        self.fail(f'Unexpected tool request: {url}')

    def test_opencode_requires_both_archives_and_rejects_replaced_bytes(self):
        edits = updates.Edits(self.root)
        release = self.aws_release('/anomalyco/opencode/')
        with patch.object(updates, 'request', return_value=release):
            self.assertEqual(updates.opencode_release(edits), [])
            release['assets'][0]['digest'] = 'sha256:' + 'b' * 64
            with self.assertRaisesRegex(ValueError, 'digest changed'):
                updates.opencode_release(edits)
            release['tag_name'] = 'v999.1.0'
            arm = release['assets'].pop()
            with self.assertRaisesRegex(ValueError, 'arm64'):
                updates.opencode_release(edits)
            self.assertFalse(edits.files)
            release['assets'].append(arm)
            with patch.object(updates, 'request', side_effect=[release, 'return uniqueID(id)']):
                with self.assertRaisesRegex(ValueError, '58323'):
                    updates.opencode_release(edits, apply=True)
            self.assertFalse(edits.files)
            adapter = 'if (mistral) return id.replace(/[^a-zA-Z0-9]/g, "").slice(0, 9).padEnd(9, "0")'
            with patch.object(updates, 'request', side_effect=[release, adapter]) as get:
                self.assertTrue(updates.opencode_release(edits, apply=True))
                self.assertIn('/v999.1.0/', get.call_args.args[0])
            recipe = edits.read('ai_sandbox_factory/containers/opencode/Dockerfile')
            self.assertIn('arch=x64; sha=' + 'b' * 64, recipe)
            self.assertIn('/download/v999.1.0/', recipe)

    def test_aws_tag_and_digest_advance_together_if_later_base_refresh_fails(self):
        name = 'ai_sandbox_factory/containers/aws-access/client/Dockerfile'
        version = self.next_aws_version()
        raw = b'{"schemaVersion":2,"test":"new aws manifest"}'
        with patch.object(updates, 'bundled_installers', return_value=[]), patch.object(updates, 'request', side_effect=self.aws_release), patch.object(
                updates.subprocess, 'check_output', side_effect=[raw, subprocess.CalledProcessError(1, ['skopeo'], stderr=b'registry unavailable')]) as inspect:
            result = updates.update(self.root, apply=True, components=['tools', 'bases'])
        self.assertEqual(result['tools']['status'], 'updated')
        self.assertEqual(result['bases']['status'], 'failed')
        self.assertIn(f'FROM docker.io/amazon/aws-cli:{version}@sha256:' + hashlib.sha256(raw).hexdigest(), (self.root / name).read_text())
        self.assertEqual(inspect.call_args_list[0].args[0], ['skopeo', 'inspect', '--raw', f'docker://docker.io/amazon/aws-cli:{version}'])
        self.assertNotIn('public.ecr.aws', (self.root / name).read_text())

    def test_failed_aws_digest_resolution_keeps_the_old_tag_and_digest(self):
        path = self.root / 'ai_sandbox_factory/containers/aws-access/client/Dockerfile'
        original = path.read_bytes()
        with patch.object(updates, 'request', side_effect=self.aws_release), patch.object(
                updates.subprocess, 'check_output', side_effect=subprocess.CalledProcessError(1, ['skopeo'], stderr=b'HTTP 503')) as inspect:
            result = updates.update(self.root, apply=True, components=['tools'])
        self.assertEqual(result['tools']['status'], 'failed')
        self.assertIn('HTTP 503', result['tools']['error'])
        self.assertEqual(path.read_bytes(), original)
        inspect.assert_called_once_with(['skopeo', 'inspect', '--raw', f'docker://docker.io/amazon/aws-cli:{self.next_aws_version()}'], stderr=subprocess.PIPE)

    def test_weekly_npm_refresh_updates_transitive_lock_with_unchanged_direct_version(self):
        folder = self.root / 'ai_sandbox_factory/containers/test-tool'
        folder.mkdir()
        package = {'dependencies': {'tool':'1.0.0'}}
        (folder / 'package.json').write_text(json.dumps(package))
        before = {'packages': {'':package,'node_modules/tool':{'version':'1.0.0'},'node_modules/child':{'version':'1.0.0'}}}
        (folder / 'package-lock.json').write_text(json.dumps(before))
        def compile(edits, language, staged, script, filename):
            self.assertEqual(language, 'node')
            self.assertIn('npm update --package-lock-only --ignore-scripts', script)
            output = staged / 'package-lock.json'
            value = json.loads(output.read_text())
            value['packages']['node_modules/child']['version'] = '1.0.1'
            (staged / 'package.json').write_text('{"scripts":{"install":"untrusted"}}')
            return json.dumps(value)
        with patch.object(updates, 'request', return_value={'version':'1.0.0'}), patch.object(updates,'compile_lock',side_effect=compile):
            result = updates.update(self.root, apply=True, components=['npm'])
        self.assertTrue(result['npm']['changed'])
        self.assertEqual(json.loads((folder / 'package.json').read_text()), package)
        self.assertEqual(json.loads((folder / 'package-lock.json').read_text())['packages']['node_modules/child']['version'], '1.0.1')

    def test_npm_only_registry_version_advances_are_advisories(self):
        folder = self.root / 'ai_sandbox_factory/containers/test-tool'
        folder.mkdir()
        package = {'dependencies': {'tool': '1.0.0'}}
        (folder / 'package.json').write_text(json.dumps(package))
        def entry(version, integrity):
            return {'version': version, 'resolved': 'https://registry.npmjs.org/tool/-/tool-' + version + '.tgz',
                    'integrity': integrity}
        before = {'packages': {'': package, 'node_modules/tool': entry('1.0.0', 'sha512-old'),
                               'node_modules/child': entry('1.0.0', 'sha512-child')}}
        (folder / 'package-lock.json').write_text(json.dumps(before))
        for bump in (False, True):
            candidate = {'packages': dict(before['packages'])}
            candidate['packages']['node_modules/child'] = entry('1.0.1' if bump else '1.0.0', 'sha512-new')
            with self.subTest(bump=bump), patch.object(updates, 'npm_version', return_value='1.0.0'), \
                    patch.object(updates, 'compile_lock', return_value=json.dumps(candidate)):
                row = updates.update(self.root, check_lock=True, components=['npm'])['npm']
            self.assertEqual(row['status'], 'available')
            self.assertIs(row['release_advisory'], bump)
            self.assertEqual(json.loads((folder / 'package-lock.json').read_text()), before)

    def test_python_compiler_refreshes_document_and_aws_sdk_locks(self):
        names = ['ai_sandbox_factory/containers/dev/document-requirements',
                 'ai_sandbox_factory/containers/aws-access/client/requirements']
        for name in names:
            path = self.root / (name + '.txt')
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text('fixture==1.0.0\n')
            path.with_suffix('.in').write_text('fixture\n')
        compiled = []
        def compile(edits, language, staged, script, filename):
            self.assertEqual(language, 'python')
            compiled.append((staged / 'requirements.in').read_text())
            self.assertIn('--no-emit-index-url', script)
            return 'fixture==1.0.1\n'
        with patch.object(updates,'compile_lock',side_effect=compile):
            result = updates.update(self.root,apply=True,components=['python'])
        self.assertEqual(result['python']['status'],'updated')
        self.assertEqual(len(compiled),2)
        for name in names:
            text = (self.root / (name+'.txt')).read_text()
            self.assertIn('fixture==1.0.1',text)
            self.assertNotIn('private.invalid',text)
    def test_bundled_npm_and_pip_versions_update_every_managed_stage_together(self):
        first=self.root/'ai_sandbox_factory/containers/Dockerfile-one'
        second=self.root/'ai_sandbox_factory/containers/Dockerfile-two'
        first.write_text('FROM node:24\nARG NPM_VERSION=12.0.0\nARG PIP_VERSION=26.0\n')
        second.write_text('FROM node:22\nARG NPM_VERSION=12.0.0\nFROM node:24\nARG NPM_VERSION=12.0.0\n')
        # Isolate the two synthetic recipes from the normal shared installer pins.
        with patch.object(updates,'npm_version',return_value='99.0.0'), patch.object(updates,'request',return_value={'info':{'version':'99.1'}}):
            # Test a private recipe tree, so this assertion is independent of
            # future additions to the actual public image set.
            fixture=Path(self.enterContext(tempfile.TemporaryDirectory()))
            (fixture/'ai_sandbox_factory').mkdir()
            a=fixture/'ai_sandbox_factory/Dockerfile-a';b=fixture/'ai_sandbox_factory/Dockerfile-b'
            a.write_bytes(first.read_bytes());b.write_bytes(second.read_bytes())
            edits=updates.Edits(fixture)
            changed=updates.bundled_installers(edits);edits.save()
        self.assertEqual(len(changed),2)
        self.assertEqual(b.read_text().count('ARG NPM_VERSION=99.0.0'),2)
        self.assertIn('ARG PIP_VERSION=99.1',a.read_text())

    def test_inconsistent_installer_pins_fail_without_writing_any_stage(self):
        fixture=Path(self.enterContext(tempfile.TemporaryDirectory()))
        (fixture/'ai_sandbox_factory').mkdir()
        for suffix,version in [('a','12.0.0'),('b','12.1.0')]:
            (fixture/f'ai_sandbox_factory/Dockerfile-{suffix}').write_text(f'FROM node:24\nARG NPM_VERSION={version}\n')
        edits=updates.Edits(fixture)
        with self.assertRaisesRegex(ValueError,'NPM_VERSION differs'):
            updates.bundled_installers(edits)
        self.assertEqual(edits.files,{})

    def test_npm_updates_consider_the_latest_stable_major(self):
        with patch.object(updates, 'request', return_value={'version': '12.2.3'}):
            self.assertEqual(updates.npm_version('npm'), '12.2.3')

    def test_selected_base_update_preserves_os_cache_on_success_and_failure(self):
        fixture = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = fixture / 'ai_sandbox_factory'
        folder.mkdir()
        docker = folder / 'Dockerfile'
        marker = 'ARG FACTORY_APT_REFRESH=fixture-marker\n'
        docker.write_text('FROM debian:trixie@sha256:' + '0' * 64 + '\n' + marker)
        raw = b'{"schemaVersion":2}'
        expected = 'FROM debian:trixie@sha256:' + hashlib.sha256(raw).hexdigest() + '\n' + marker
        with patch.object(updates.subprocess, 'check_output', return_value=raw):
            result = updates.update(fixture, apply=True, components=['bases'])
        self.assertEqual(result['bases']['status'], 'updated')
        self.assertEqual(docker.read_text(), expected)
        with patch.object(updates.subprocess, 'check_output', side_effect=OSError('offline')):
            result = updates.update(fixture, apply=True, components=['bases'])
        self.assertEqual(result['bases']['status'], 'failed')
        self.assertEqual(docker.read_text(), expected)

    def test_apt_cache_refresh_alone_is_not_reported_as_a_software_update(self):
        fixture=Path(self.enterContext(tempfile.TemporaryDirectory()))
        (fixture/'ai_sandbox_factory').mkdir()
        raw=b'{"schemaVersion":2}'
        digest=hashlib.sha256(raw).hexdigest()
        docker=fixture/'ai_sandbox_factory/Dockerfile'
        docker.write_text(f'FROM debian:trixie@sha256:{digest}\nARG FACTORY_APT_REFRESH=2000-01-01\nRUN apt-get update && apt-get upgrade -y\n')
        with patch.object(updates.subprocess,'check_output',return_value=raw):
            result=updates.update(fixture,apply=True,components=['bases'],refresh_os=True)
        self.assertFalse(result['bases']['changed'])
        self.assertNotIn('FACTORY_APT_REFRESH=2000-01-01',docker.read_text())

    def test_second_same_day_attempt_refreshes_local_cache_even_if_base_lookup_fails(self):
        fixture=Path(self.enterContext(tempfile.TemporaryDirectory()))
        (fixture/'ai_sandbox_factory').mkdir()
        raw=b'{"schemaVersion":2}'
        digest=hashlib.sha256(raw).hexdigest()
        docker=fixture/'ai_sandbox_factory/Dockerfile'
        docker.write_text(f'FROM debian:trixie@sha256:{digest}\nARG FACTORY_APT_REFRESH=old\n')
        with patch.dict(updates.os.environ,{'GITHUB_RUN_ID':'123','GITHUB_RUN_ATTEMPT':'1'}),patch.object(updates.subprocess,'check_output',return_value=raw):
            updates.update(fixture,apply=True,components=['bases'],refresh_os=True)
        self.assertIn('FACTORY_APT_REFRESH=123-1',docker.read_text())
        with patch.dict(updates.os.environ,{'GITHUB_RUN_ID':'123','GITHUB_RUN_ATTEMPT':'2'}),patch.object(updates.subprocess,'check_output',side_effect=subprocess.CalledProcessError(1,['skopeo'],stderr=b'registry unavailable')):
            result=updates.update(fixture,apply=True,components=['bases'],refresh_os=True)
        self.assertEqual(result['bases']['status'],'failed')
        self.assertIn('FACTORY_APT_REFRESH=123-2',docker.read_text())
        self.assertIn('FROM debian:trixie@sha256:'+digest,docker.read_text())


class EditorArchiveUpdates(unittest.TestCase):
    version = '99.0.0'
    workbench = 'lib/vscode/out/vs/code/browser/workbench'

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.editor = self.root / 'ai_sandbox_factory/browser_editor.py'
        self.editor.parent.mkdir()
        shutil.copyfile(ROOT / self.editor.relative_to(self.root), self.editor)
        self.original = self.editor.read_bytes()
        checker = self.root / 'verify-workspace.py'
        checker.write_text("""import sys
from pathlib import Path
assert sys.argv[1] == '--check'
files = {path.name: path.read_bytes() for path in Path(sys.argv[2]).rglob('*') if path.is_file()}
if files != {'workbench.js': b'known JS', 'workbench.html': b'known HTML'}:
    sys.exit('unrecognized workbench assets')
""")
        self.enterContext(patch.object(updates, 'WORKSPACE_PATCH', checker))
        self.assets = {}
        for arch in ('amd64', 'arm64'):
            self.make_archive(arch)

    def make_archive(self, arch, *, js=b'known JS', html=True, link=None, duplicate_js=False):
        stem = f'code-server-{self.version}-linux-{arch}'
        content = io.BytesIO()
        with tarfile.open(fileobj=content, mode='w:gz') as archive:
            for name, data in [('unrelated.txt', b'ignore'), (f'{self.workbench}/workbench.js', js),
                               (f'{self.workbench}/workbench.html', b'known HTML')]:
                if not html and name.endswith('.html'):
                    continue
                member = tarfile.TarInfo(f'{stem}/{name}')
                if link and name.endswith('.js'):
                    member.type = link
                    member.linkname = '../unrelated.txt'
                    archive.addfile(member)
                else:
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
                    if duplicate_js and name.endswith('.js'):
                        archive.addfile(member, io.BytesIO(data))
        self.assets[stem + '.tar.gz'] = content.getvalue()

    def resolve(self, *, components=('editor',), checksums=None, apply=True):
        release = {'tag_name': 'v' + self.version, 'assets': [
            {'name': name, 'digest': 'sha256:' + (checksums or {}).get(name, hashlib.sha256(data).hexdigest())}
            for name, data in self.assets.items()]}
        def download(url, **kwargs):
            expected = f'https://github.com/coder/code-server/releases/download/v{self.version}/'
            self.assertTrue(url.startswith(expected))
            return io.BytesIO(self.assets[url.removeprefix(expected)])
        def metadata(url):
            return release if '/coder/code-server/' in url else {'version': '98.0.0'}
        with patch.object(updates, 'request', side_effect=metadata), \
                patch.object(updates.urllib.request, 'urlopen', side_effect=download) as opened:
            result = updates.update(self.root, components=components, apply=apply)
        return result, opened

    def test_verified_archives_update_both_checksums_and_the_version_together(self):
        result, opened = self.resolve()
        self.assertEqual(result['editor']['status'], 'updated')
        self.assertEqual(opened.call_count, 2)
        pins = self.editor.read_text()
        self.assertIn(f"VERSION = '{self.version}'", pins)
        for field, name in zip(('SHA256', 'ARM64_SHA256'), self.assets):
            self.assertIn(f"{field} = '{hashlib.sha256(self.assets[name]).hexdigest()}'", pins.splitlines())

    def test_bad_arm64_workbench_preserves_editor_pins_and_allows_pi_and_codex_updates(self):
        self.make_archive('arm64', js=b'unknown JS')
        agents = self.root / updates.AGENTS
        agents.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / updates.AGENTS, agents)
        for name in ('ai_sandbox_factory/sandbox.py', 'ai_sandbox_factory/containers/dev/Dockerfile'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, path)
        result, opened = self.resolve(components=('pi', 'editor', 'codex'))
        self.assertEqual(opened.call_count, 2)
        self.assertEqual(result['editor']['status'], 'failed')
        self.assertIn('linux-arm64.tar.gz', result['editor']['error'])
        self.assertIn('workspace compatibility check exited 1: unrecognized workbench assets', result['editor']['error'])
        self.assertEqual(self.editor.read_bytes(), self.original)
        self.assertEqual(result['pi']['status'], 'updated')
        self.assertIn("PI_VERSION = '98.0.0'", (self.root / 'ai_sandbox_factory/sandbox.py').read_text())
        self.assertEqual(result['codex']['status'], 'updated')
        self.assertEqual(json.loads(agents.read_text())['codex']['version'], '98.0.0')

    def test_invalid_checksum_and_tar_layout_report_the_rejected_asset(self):
        name = next(iter(self.assets))
        for case, reason in [('checksum', 'expected ' + '0' * 64), ('corrupt', 'gzip'), ('truncated', 'end-of-stream'),
                             ('missing', 'missing workbench file'), ('duplicate', 'must appear once'),
                             ('symlink', 'regular file'), ('hardlink', 'regular file')]:
            with self.subTest(case=case):
                self.make_archive('amd64', html=case != 'missing', duplicate_js=case == 'duplicate',
                                  link={'symlink': tarfile.SYMTYPE, 'hardlink': tarfile.LNKTYPE}.get(case))
                if case == 'corrupt':
                    self.assets[name] = b'not an archive'
                elif case == 'truncated':
                    self.assets[name] = self.assets[name][:-5]
                result, opened = self.resolve(checksums={name: '0' * 64} if case == 'checksum' else None)
                self.assertEqual(opened.call_count, 1)
                self.assertEqual(result['editor']['status'], 'failed')
                self.assertIn(name, result['editor']['error'])
                self.assertIn(reason, result['editor']['error'])
                self.assertEqual(self.editor.read_bytes(), self.original)

    def test_truncated_network_response_preserves_the_pins_and_transport_error(self):
        name = next(iter(self.assets))
        release = {'tag_name': 'v' + self.version, 'assets': [
            {'name': filename, 'digest': 'sha256:' + 'a' * 64} for filename in self.assets]}
        with patch.object(updates, 'request', return_value=release), \
                patch.object(updates.urllib.request, 'urlopen', side_effect=updates.http.client.IncompleteRead(b'x', 5)):
            result = updates.update(self.root, apply=True, components=('editor',))
        self.assertEqual(result['editor']['status'], 'failed')
        self.assertIn(name, result['editor']['error'])
        self.assertIn('IncompleteRead', result['editor']['error'])
        self.assertEqual(self.editor.read_bytes(), self.original)

    def test_unchanged_release_skips_archive_downloads(self):
        self.version = self.editor.read_text().split("VERSION = '", 1)[1].split("'", 1)[0]
        result, opened = self.resolve()
        self.assertEqual(result['editor']['status'], 'current')
        opened.assert_not_called()
        self.assertEqual(self.editor.read_bytes(), self.original)


class AgentInstaller(unittest.TestCase):
    def test_corrupt_download_is_removed_before_it_can_be_installed(self):
        import io
        spec = importlib.util.spec_from_file_location('agent_installer', ROOT / 'ai_sandbox_factory/containers/primary/install-agent.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'agent'
            with patch.object(installer.urllib.request, 'urlopen', return_value=io.BytesIO(b'corrupt')):
                with self.assertRaisesRegex(ValueError, 'sha256 mismatch'):
                    installer.download({'url': 'https://example.invalid/agent', 'sha256': '0' * 64}, target)
            self.assertFalse(target.exists())




class RecipeInstallerUpdates(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'ai_sandbox_factory/containers/Dockerfile'
        self.path.parent.mkdir(parents=True)

    def test_build_compilers_and_python_installers_follow_latest_stable(self):
        self.path.write_text('RUN npm exec --package=pnpm@10.13.1 -- pnpm install\nRUN npm exec --package=pnpm@10.13.1 -- pnpm build\nRUN pip install session-migrate==0.13.0\n')
        with patch.object(updates, 'request', side_effect=[{'version': '12.26.0'}, {'info': {'version': '0.14.0'}}]):
            result = updates.update(self.root, apply=True, components=['installers'])
        self.assertEqual(result['installers']['status'], 'updated')
        self.assertEqual(self.path.read_text().count('pnpm@12.26.0'), 2)
        self.assertIn('session-migrate==0.14.0', self.path.read_text())

    def test_archive_version_and_verified_checksum_change_together(self):
        import base64
        blob = b'synthetic npm archive'
        metadata = {'version': '2.0.0', 'dist': {'tarball': 'https://registry.npmjs.org/@fixture/goal/-/goal-2.0.0.tgz',
                    'integrity': 'sha512-' + base64.b64encode(hashlib.sha512(blob).digest()).decode()}}
        self.path.write_text("RUN curl https://registry.npmjs.org/@fixture/goal/-/goal-1.0.0.tgz -o /tmp/goal.tgz && printf '%s  %s\\n' " + 'a' * 64 + ' /tmp/goal.tgz\n')
        original = self.path.read_bytes()
        with patch.object(updates, 'request', side_effect=[metadata, blob]):
            checked = updates.update(self.root, components=['installers'])
        self.assertEqual(checked['installers']['status'], 'available')
        self.assertEqual(self.path.read_bytes(), original)
        with patch.object(updates, 'request', side_effect=[metadata, blob]):
            applied = updates.update(self.root, apply=True, components=['installers'])
        self.assertEqual(applied['installers']['status'], 'updated')
        self.assertIn('goal-2.0.0.tgz', self.path.read_text())
        self.assertIn(hashlib.sha256(blob).hexdigest(), self.path.read_text())
        self.path.write_bytes(original)
        with patch.object(updates, 'request', side_effect=[metadata, b'corrupted archive']):
            rejected = updates.update(self.root, apply=True, components=['installers'])
        self.assertEqual(rejected['installers']['status'], 'failed')
        self.assertIn('published integrity', rejected['installers']['error'])
        self.assertEqual(self.path.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()

"""An unchanged source-fork revision cannot hide stale nested dependencies."""
import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from test_image_dependency_updates import updates


class SourceUpdates(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pin = self.root / 'ai_sandbox_factory/containers/dev/security/sources.json'
        self.pin.parent.mkdir(parents=True)
        self.current = 'a' * 40
        self.selected = self.current
        self.runtime = '0.0.79'
        self.available = '0.0.83'
        self.workflow = True
        self.extra = False
        self.pi_available = None
        self.pin.write_text(json.dumps({'pi-packages': {'commit': self.current,
            'url': 'https://codeload.github.com/kyuz0/pi-packages/tar.gz/' + self.current,
            'sha256': hashlib.sha256(self.archive()).hexdigest()}}, indent=2))

    def archive(self):
        data = {
            'package.json': {'name': 'security-fixture', 'dependencies': {'@anthropic-ai/sandbox-runtime': self.runtime}},
            'packages/tool/package.json': {'name': 'local-tool', 'dependencies': {'@anthropic-ai/sandbox-runtime': self.runtime}},
            'package-lock.json': {'packages': {'node_modules/@anthropic-ai/sandbox-runtime': {'version': self.runtime}}},
            'scripts/container-sources.json': {
                'sandbox-runtime': {'url': 'https://codeload.github.com/anthropics/sandbox-runtime/tar.gz/' + 'b' * 40, 'sha256': '1' * 64},
                'bubblewrap': {'url': 'https://codeload.github.com/containers/bubblewrap/tar.gz/' + 'c' * 40, 'sha256': '2' * 64}},
        }
        if self.pi_available:
            data['package.json']['dependencies']['@earendil-works/pi-ai'] = '1.9.1'
            data['packages/tool/package.json']['dependencies']['pi-compat-alias'] = 'npm:@earendil-works/pi-ai@^1.9.1'
            data['package-lock.json']['packages'].update({
                'node_modules/@earendil-works/pi-ai': {'version': '1.9.1'},
                'node_modules/pi-compat-alias': {'version': '1.9.1'},
            })
        if self.extra:
            data['packages/tool/package.json']['dependencies']['unresolved'] = 'https://unmanaged.invalid/package'
        blob = io.BytesIO()
        with tarfile.open(fileobj=blob, mode='w') as package:
            for name, value in data.items():
                content = json.dumps(value).encode()
                entry = tarfile.TarInfo('source/' + name); entry.size = len(content)
                package.addfile(entry, io.BytesIO(content))
        return gzip.compress(blob.getvalue(), mtime=0)

    def fetch(self, url, **kwargs):
        if url.endswith('/commits/main'): return {'sha': self.selected}
        if url.startswith('https://codeload.github.com/kyuz0/'): return self.archive()
        if 'registry.npmjs.org' in url: return {'version': self.pi_available if 'pi-ai' in url else self.available}
        if url.endswith('/releases/latest'): return {'tag_name': 'v0.13.1'}
        if '/git/ref/tags/' in url: return {'object': {'type': 'commit', 'sha': ('b' if 'sandbox-runtime' in url else 'c') * 40}}
        if 'actions/workflows' in url:
            return {'workflow_runs': [{'head_sha': self.selected, 'status': 'completed', 'conclusion': 'success'}] if self.workflow else []}
        raise AssertionError(url)

    def test_unchanged_fork_head_does_not_hide_newer_nested_dependency(self):
        before = self.pin.read_bytes()
        with patch.object(updates, 'request', side_effect=self.fetch):
            result = updates.update(self.root, apply=True, components=['security'])
        self.assertEqual(result['security']['status'], 'failed')
        self.assertIn('0.0.79 → 0.0.83', result['security']['error'])
        self.assertIn('despite its main revision', result['security']['error'])
        self.assertIn('compat-latest.yml', result['security']['error'])
        self.assertEqual(self.pin.read_bytes(), before)

    def test_pi_sdk_drift_is_advisory_only_for_release_and_keeps_the_exact_pin(self):
        self.available = self.runtime
        self.pi_available = '1.10.0'
        old = json.loads(self.pin.read_text())
        old['pi-packages']['sha256'] = hashlib.sha256(self.archive()).hexdigest()
        self.pin.write_text(json.dumps(old))
        before = self.pin.read_bytes()
        with patch.object(updates, 'request', side_effect=self.fetch):
            result = updates.update(self.root, release_check=True, components=['security'])['security']
            maintenance = updates.update(self.root, apply=True, components=['security'])['security']
        self.assertEqual(result['status'], 'available')
        self.assertIs(result['release_advisory'], True)
        self.assertEqual(result['current'], self.current)
        self.assertTrue(all('1.9.1 → 1.10.0' in entry for entry in result['available']))
        self.assertEqual(maintenance['status'], 'failed')
        self.assertEqual(self.pin.read_bytes(), before)

    def test_pi_sdk_drift_cannot_hide_native_drift_bad_archive_or_unverified_compatibility(self):
        self.pi_available = '1.10.0'
        old = json.loads(self.pin.read_text())
        old['pi-packages']['sha256'] = hashlib.sha256(self.archive()).hexdigest()
        self.pin.write_text(json.dumps(old))
        ahead = 'd' * 40
        for kind, message in (('runtime', 'sandbox-runtime'), ('archive', 'SHA-256'),
                              ('native', 'bubblewrap source must match'), ('workflow', 'no successful compatibility')):
            self.available = '0.0.83' if kind == 'runtime' else self.runtime
            self.selected = ahead if kind == 'archive' else self.current
            self.workflow = kind != 'workflow'
            def fetch(url, **kwargs):
                if kind == 'archive' and url.endswith(self.current):
                    return b'mismatched pinned archive'
                if kind == 'native' and '/containers/bubblewrap/git/ref/tags/' in url:
                    return {'object': {'type': 'commit', 'sha': 'e' * 40}}
                return self.fetch(url, **kwargs)
            with self.subTest(kind=kind), patch.object(updates, 'request', side_effect=fetch):
                result = updates.update(self.root, release_check=True, components=['security'])['security']
                self.assertEqual(result['status'], 'failed')
                self.assertIn(message, result['error'])

    def test_advanced_sdk_only_source_requires_scoped_diff_and_unchanged_other_locks(self):
        old = {
            'package.json': {'dependencies': {'@earendil-works/pi-ai': '1.9.1'}},
            'package-lock.json': {'lockfileVersion': 3, 'packages': {
                '': {'dependencies': {'@earendil-works/pi-ai': '1.9.1'}},
                'node_modules/@earendil-works/pi-ai': {
                    'version': '1.9.1', 'resolved': 'https://registry.npmjs.org/example/-/example-1.9.1.tgz',
                    'integrity': 'sha512-old'},
                'node_modules/other': {'version': '1.0.0'}}},
            'scripts/container-sources.json': {'fixed': 'unchanged'},
        }
        new = json.loads(json.dumps(old).replace('1.9.1', '1.10.0').replace('sha512-old', 'sha512-new'))
        compare = {'status': 'ahead', 'files': [
            {'filename': 'package.json', 'status': 'modified'},
            {'filename': 'package-lock.json', 'status': 'modified'},
        ]}
        self.assertTrue(updates.only_pi_sdk_refresh(old, new, compare))
        bad_file = {'filename': 'packages/pi-sandbox/index.ts', 'status': 'modified'}
        compare['files'].append(bad_file)
        self.assertFalse(updates.only_pi_sdk_refresh(old, new, compare))
        compare['files'].remove(bad_file)
        compare['files'] *= 150
        self.assertFalse(updates.only_pi_sdk_refresh(old, new, compare))
        compare['files'] = compare['files'][:2]
        new['package-lock.json']['packages']['node_modules/other']['version'] = '1.0.1'
        self.assertFalse(updates.only_pi_sdk_refresh(old, new, compare))

    def test_only_verified_indirect_patch_updates_are_release_advisories(self):
        self.available = self.runtime
        self.selected = 'd' * 40
        name = '@test/utility'

        def package(version):
            return {'version': version, 'resolved': f'https://registry.npmjs.org/{name}/-/utility-{version}.tgz',
                    'integrity': 'sha512-' + ('a' if version == '1.1.1' else 'b') * 86 + '=='}

        def archive(version):
            return {'package.json': {'dependencies': {'@anthropic-ai/sandbox-runtime': self.runtime}},
                    'scripts/container-sources.json': {
                        'sandbox-runtime': {'url': 'https://codeload.github.com/anthropics/sandbox-runtime/tar.gz/' + 'b' * 40},
                        'bubblewrap': {'url': 'https://codeload.github.com/containers/bubblewrap/tar.gz/' + 'c' * 40}},
                    'package-lock.json': {'lockfileVersion': 3, 'packages': {
                        'node_modules/@anthropic-ai/sandbox-runtime': {'version': self.runtime},
                        'node_modules/' + name: package(version)}}}

        previous, candidate = archive('1.1.1'), archive('1.1.2')
        comparison = {'status': 'ahead', 'behind_by': 0, 'base_commit': {'sha': self.current},
                      'merge_base_commit': {'sha': self.current},
                      'files': [{'filename': 'package-lock.json', 'status': 'modified'}]}
        before = self.pin.read_bytes()
        for issue in ('none', 'missing prior check', 'missing new check', 'wrong hash', 'wrong URL', 'unrelated'):
            def fetch(url, **kwargs):
                if '/compare/' in url:
                    return {**comparison, 'behind_by': int(issue == 'unrelated')}
                if 'actions/workflows' in url:
                    sha = self.current if self.current in url else self.selected
                    missing = 'missing prior check' if sha == self.current else 'missing new check'
                    return {'workflow_runs': [] if issue == missing else [
                        {'head_sha': sha, 'status': 'completed', 'conclusion': 'success'}]}
                if 'utility/' in url:
                    record = package(url.rsplit('/', 1)[1])
                    return {'dist': {'tarball': 'other' if issue == 'wrong URL' else record['resolved'],
                                     'integrity': 'other' if issue == 'wrong hash' else record['integrity']}}
                return self.fetch(url, **kwargs)

            with self.subTest(issue=issue), patch.object(updates, 'request', side_effect=fetch), \
                    patch.object(updates, 'archive_manifests', side_effect=[candidate, previous]):
                result = updates.update(self.root, release_check=True, components=['security'])['security']
                self.assertEqual(self.pin.read_bytes(), before)
                self.assertEqual(updates.routine_update('security', result), issue == 'none')
                if issue == 'none':
                    self.assertEqual(result['available'], [name + ' 1.1.1 → 1.1.2'])
                else:
                    self.assertEqual(result['status'], 'failed')

        for change in ('direct', 'different source', 'install script', 'minor', 'added', 'removed', 'downgrade',
                       'same version', 'changed dependencies', 'mixed', 'renamed', 'missing comparison'):
            old, new, diff = json.loads(json.dumps([previous, candidate, comparison]))
            entries = new['package-lock.json']['packages']
            target = entries['node_modules/' + name]
            if change == 'direct':
                for doc in (old, new):
                    doc['package.json']['dependencies'][name] = '^1.1.0'
            elif change == 'different source':
                new['scripts/container-sources.json'].clear()
            elif change == 'install script':
                target['hasInstallScript'] = True
            elif change == 'minor':
                target.update(package('1.2.0'))
            elif change == 'added':
                entries['node_modules/extra'] = target
            elif change == 'removed':
                entries.clear()
            elif change == 'downgrade':
                target.update(package('1.1.0'))
            elif change == 'same version':
                target['version'] = '1.1.1'
            elif change == 'changed dependencies':
                target['dependencies'] = {'extra': '*'}
            elif change == 'mixed':
                diff['files'].append({'filename': 'src/tool.ts', 'status': 'modified'})
            elif change == 'renamed':
                diff['files'][0]['status'] = 'renamed'
            else:
                diff.clear()
            with self.subTest(change=change), patch.object(updates, 'request', side_effect=fetch):
                self.assertFalse(updates.transitive_patches(old, new, diff))

    def test_verified_source_updates_commit_archive_and_checksum_together(self):
        self.runtime = self.available
        self.selected = 'd' * 40
        with patch.object(updates, 'request', side_effect=self.fetch):
            result = updates.update(self.root, apply=True, components=['security'])
        self.assertEqual(result['security']['status'], 'updated')
        value = json.loads(self.pin.read_text())['pi-packages']
        self.assertEqual(value['commit'], self.selected)
        self.assertTrue(value['url'].endswith(self.selected))
        self.assertEqual(value['sha256'], hashlib.sha256(self.archive()).hexdigest())

    def test_unknown_declaration_and_missing_exact_ci_keep_previous_source(self):
        self.runtime = self.available
        self.selected = 'd' * 40
        for extra in (False, True):
            self.extra = extra
            self.workflow = False
            before = self.pin.read_bytes()
            with self.subTest(extra=extra), patch.object(updates, 'request', side_effect=self.fetch):
                result = updates.update(self.root, apply=True, components=['security'])
            self.assertEqual(result['security']['status'], 'failed')
            self.assertEqual(self.pin.read_bytes(), before)
            self.assertIn('freshness resolver' if extra else 'no successful compatibility workflow', result['security']['error'])

    def test_exact_commit_listing_requires_completed_success_without_remote_status_filter(self):
        self.runtime = self.available
        self.selected = 'd' * 40
        before = self.pin.read_bytes()
        cases = [
            {'head_sha': self.selected, 'status': 'in_progress', 'conclusion': None},
            {'head_sha': self.selected, 'status': 'completed', 'conclusion': 'failure'},
            {'head_sha': 'e' * 40, 'status': 'completed', 'conclusion': 'success'},
            {'head_sha': self.selected, 'conclusion': 'success'},
        ]
        for accepted in (False, True):
            def fetch(url, **kwargs):
                if 'actions/workflows' in url:
                    self.assertIn('head_sha=' + self.selected, url)
                    self.assertNotIn('status=', url)
                    rows = list(cases)
                    if accepted:
                        rows.append({'head_sha': self.selected, 'status': 'completed', 'conclusion': 'success'})
                    return {'workflow_runs': rows}
                return self.fetch(url, **kwargs)
            with self.subTest(accepted=accepted), patch.object(updates, 'request', side_effect=fetch):
                result = updates.update(self.root, apply=True, components=['security'])
            self.assertEqual(result['security']['status'], 'updated' if accepted else 'failed')
            if not accepted:
                self.assertEqual(self.pin.read_bytes(), before)
        self.assertEqual(json.loads(self.pin.read_text())['pi-packages']['commit'], self.selected)

    def test_missing_lockfile_is_not_a_silent_npm_skip(self):
        path = self.root / 'ai_sandbox_factory/new-tool/package.json'
        path.parent.mkdir(parents=True)
        path.write_text('{"dependencies":{"new-tool":"1.0.0"}}')
        result = updates.update(self.root, components=['npm'])
        self.assertEqual(result['npm']['status'], 'failed')
        self.assertIn('without a lockfile', result['npm']['error'])

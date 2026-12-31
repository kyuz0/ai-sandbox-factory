"""Retained image tags must never move when release publication is retried."""
import io
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import factory_image_evidence as evidence

spec = importlib.util.spec_from_file_location('release_images', ROOT / 'scripts/release_factory_images.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseImageRetention(unittest.TestCase):

    def test_invalid_complete_index_fails_before_any_registry_operation(self):
        valid = {'linux/amd64': self.reference}
        cases = [[], {'version': 2, 'images': {'recipe': valid}}, {'version': 1, 'images': {}},
                 {'version': 1, 'images': {'first': valid, 'later': []}},
                 {'version': 1, 'images': {'first': valid, 'later': {'linux/amd64': 'untrusted.invalid/other@sha256:' + 'b' * 64}}},
                 {'version': 1, 'images': {'first': valid, 'stale-recipe': valid}},
                 {'version': 1, 'images': {'recipe': {
                     'linux/amd64': self.reference,
                     'linux/arm64': self.reference.replace('a' * 64, 'b' * 64)}}}]
        for value in cases:
            with self.subTest(value=value):
                self.index.write_text(json.dumps(value))
                run = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps({'Digest': self.digest}), ''))
                with self.assertRaises(ValueError):
                    release.retain('v2026.11.27.123456', self.auth, run=run)
                run.assert_not_called()

    def test_identical_manifest_for_multiple_platform_keys_remains_valid(self):
        self.index.write_text(json.dumps({'version': 1, 'images': {'recipe': {
            'linux/amd64': self.reference, 'linux/arm64': self.reference}}}))
        run = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps({'Digest': self.digest}), ''))
        release.retain('v2026.11.27.123456', self.auth, run=run)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.args[0][:2], ['skopeo', 'inspect'])
            self.assertEqual(call.args[0][-1],
                             'docker://' + self.reference.split('@')[0] + ':release-v2026.11.27.123456')

    def test_release_metadata_validation_imports_without_an_installed_factory(self):
        import os
        env = {name: value for name, value in os.environ.items() if name not in ('PYTHONPATH', 'PYTHONHOME')}
        result = subprocess.run([sys.executable, '-S', str(ROOT / 'scripts/release_factory_images.py'), '--help'],
                                cwd=self.root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Retain released image tags', result.stdout)

    def promotion_commit(self, candidate='42', **fields):
        (self.root / '.github').mkdir(exist_ok=True)
        report = {'candidate_run': candidate, 'components': {'pi': {'status': 'updated', 'changed': True}}}
        (self.root / evidence.REPORT).write_text(json.dumps({**report, **fields}))
        if not (self.root / '.git').exists():
            self.git('init', '-q')
        self.git('add', evidence.INDEX, evidence.REPORT)
        self.git('commit', '-qm', 'Synthetic image promotion')
        return self.git('rev-parse', 'HEAD')

    def git(self, *arguments):
        return subprocess.check_output(
            ['git', '-c', 'commit.gpgsign=false', '-c', 'user.name=Fixture',
             '-c', 'user.email=fixture@example.test', *arguments], cwd=self.root,
            text=True, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).strip()

    def test_changed_index_with_previous_candidate_report_fails_before_integration(self):
        old = {'version': 1, 'images': {'recipe': {'linux/amd64': self.reference.replace('a' * 64, 'b' * 64)}}}
        self.index.write_text(json.dumps(old))
        base = self.promotion_commit()
        current = {'version': 1, 'images': {'recipe': {'linux/amd64': self.reference}}}
        self.index.write_text(json.dumps(current))
        self.promotion_commit()
        with self.assertRaisesRegex(ValueError, 'differs from verified run 42'):
            evidence.verify_promotion_change(self.root, base, run=self.candidate_run(old))

    def test_changed_report_verifies_its_complete_index_against_the_main_base(self):
        base = self.promotion_commit('41')
        self.git('update-ref', 'refs/remotes/origin/main', base)
        self.promotion_commit('42')
        run = self.candidate_run(json.loads(self.index.read_text()))
        self.assertTrue(evidence.verify_promotion_change(self.root, run=run))
        self.assertEqual(len(run.call_args_list), 3)

    def test_changed_report_rejects_empty_results_failed_rows_and_wrong_index_hash(self):
        base = self.promotion_commit('41')
        for fields, diagnostic in [
                ({'components': {}}, 'nonempty component report'),
                ({'components': {'pi': 'current'}}, 'result object'),
                ({'components': {'pi': {'status': 'unchecked'}}}, 'unchecked'),
                ({'components': {'pi': {'status': 'failed', 'error': 'registry offline'}}}, 'registry offline'),
                ({'image_index_sha256': '0' * 64}, 'image index hash differs')]:
            with self.subTest(fields=fields):
                self.promotion_commit(**fields)
                run = Mock()
                with self.assertRaisesRegex(ValueError, diagnostic):
                    evidence.verify_promotion_change(self.root, base, run=run)
                run.assert_not_called()
        self.promotion_commit(image_index_sha256=evidence.hashlib.sha256(self.index.read_bytes()).hexdigest(),
                              components={'pi': {'status': 'current', 'changed': False}})
        self.assertTrue(evidence.verify_promotion_change(
            self.root, base, run=self.candidate_run(json.loads(self.index.read_text()))))

    def test_unchanged_pair_needs_no_live_actions_artifact_after_expiration(self):
        base = self.promotion_commit()
        (self.root / 'README.md').write_text('Unrelated fixture documentation')
        self.git('add', 'README.md')
        self.promotion_commit()
        run = Mock(side_effect=AssertionError('Unchanged inputs must not query expired artifacts'))
        self.assertFalse(evidence.verify_promotion_change(self.root, base, run=run))
        run.assert_not_called()

    def test_changed_bootstrap_index_and_first_push_have_explicit_behavior(self):
        self.index.write_text(json.dumps({'version': 1, 'images': {}}))
        base = self.promotion_commit('41')
        self.promotion_commit('42')
        run = Mock()
        self.assertFalse(evidence.verify_promotion_change(self.root, base, run=run))
        run.assert_not_called()
        self.index.write_text(json.dumps({'version': 1, 'images': {'recipe': {'linux/amd64': self.reference}}}))
        self.promotion_commit('43')
        run = self.candidate_run(json.loads(self.index.read_text()))
        # The candidate API fixture uses 42; restore that report in the first-push snapshot.
        self.promotion_commit('42')
        self.assertTrue(evidence.verify_promotion_change(self.root, '0' * 40, run=run))

    def test_changed_promotion_cannot_omit_its_report(self):
        base = self.promotion_commit()
        (self.root / evidence.REPORT).unlink()
        self.git('add', '-u')
        self.git('commit', '-qm', 'Synthetic missing promotion report')
        run = Mock()
        with self.assertRaisesRegex(ValueError, 'image-maintenance.json'):
            evidence.verify_promotion_change(self.root, base, run=run)
        run.assert_not_called()

    def test_clearing_previously_promoted_images_is_not_bootstrap(self):
        base = self.promotion_commit('41')
        self.index.write_text(json.dumps({'version': 1, 'images': {}}))
        self.promotion_commit('42')
        run = Mock()
        with self.assertRaisesRegex(ValueError, 'empty index would remove previously promoted images'):
            evidence.verify_promotion_change(self.root, base, run=run)
        run.assert_not_called()

    def test_malformed_promotion_is_not_accepted_as_an_empty_bootstrap_index(self):
        base = self.promotion_commit()
        for malformed in ({'version': 1, 'images': []}, {'version': 2, 'images': {}}, {'version': 1}):
            with self.subTest(index=malformed):
                self.index.write_text(json.dumps(malformed))
                self.promotion_commit()
                run = Mock()
                with self.assertRaisesRegex(ValueError, 'expected version 1 and an images object'):
                    evidence.verify_promotion_change(self.root, base, run=run)
                run.assert_not_called()

    def candidate_run(self, index, *, workflow='.github/workflows/maintenance.yml', event='workflow_dispatch',
                      repository=evidence.REPOSITORY, job='candidates / candidate-index', conclusion='success',
                      download_error=None):
        def respond(args, **kwargs):
            if args[:2] == ['gh', 'api']:
                path = args[2]
                endpoint = f'repos/{evidence.REPOSITORY}/actions/runs/42'
                if path == endpoint:
                    value = {'path': workflow, 'event': event, 'head_repository': {'full_name': repository},
                             'conclusion': 'failure'}  # The later host UI job failed.
                else:
                    self.assertEqual(path, endpoint + '/jobs?per_page=20')
                    self.assertIn('--paginate', args)
                    self.assertIn('--slurp', args)
                    value = [{'jobs': [{'name': 'prepare', 'conclusion': 'success'}]},
                             {'jobs': [{'name': job, 'conclusion': conclusion}]}]
                return subprocess.CompletedProcess(args, 0, json.dumps(value), '')
            self.assertEqual(args[:4], ['gh', 'run', 'download', '42'])
            self.assertEqual(args[args.index('--repo') + 1], evidence.REPOSITORY)
            self.assertEqual(args[args.index('--name') + 1], 'candidate-image-index')
            if download_error:
                return subprocess.CompletedProcess(args, 1, '', download_error)
            target = Path(args[args.index('--dir') + 1])
            (target / 'images.lock.json').write_text(json.dumps(index))
            return subprocess.CompletedProcess(args, 0, '', '')
        return Mock(side_effect=respond)

    def test_candidate_reuse_requires_the_run_artifact_to_match_its_selected_index(self):
        expected = {'version': 1, 'images': {'recipe': {'linux/amd64': self.reference}}}
        for source in ({}, {'workflow': '.github/workflows/images.yml', 'event': 'push', 'job': 'candidate-index'}):
            with self.subTest(source=source):
                evidence.verify_candidate_index('42', expected, run=self.candidate_run(expected, **source))
        with self.assertRaisesRegex(ValueError, 'differs from verified run 42'):
            evidence.verify_candidate_index('42', expected, run=self.candidate_run({'version': 1, 'images': {}}))
        for diagnostic in ('no artifact matches any of the names or patterns provided', 'HTTP 403: permission denied'):
            with self.assertRaisesRegex(ValueError, diagnostic):
                evidence.verify_candidate_index('42', expected, run=self.candidate_run(expected, download_error=diagnostic))
        with self.assertRaisesRegex(ValueError, 'no valid image verification run'):
            evidence.verify_candidate_index(None, expected)

    def test_untrusted_workflow_run_and_missing_image_gates_reject_artifacts_before_download(self):
        expected = {'version': 1, 'images': {'recipe': {'linux/amd64': self.reference}}}
        cases = [({'repository': 'example/fork'}, 'example/fork'), ({'workflow': '.github/workflows/other.yml'}, 'other.yml'),
                 ({'event': 'pull_request'}, 'pull_request'), ({'event': 'pull_request_target'}, 'pull_request_target'),
                 ({'job': 'index'}, 'did not succeed'), ({'conclusion': 'failure'}, 'did not succeed'),
                 ({'conclusion': 'skipped'}, 'did not succeed')]
        for provenance, reason in cases:
            with self.subTest(provenance=provenance):
                run = self.candidate_run(expected, **provenance)
                with self.assertRaisesRegex(ValueError, reason):
                    evidence.verify_candidate_index('42', expected, run=run)
                self.assertTrue(all(call.args[0][:2] == ['gh', 'api'] for call in run.call_args_list))

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(release, 'ROOT', self.root))
        (self.root / 'ai_sandbox_factory').mkdir()
        self.digest = 'sha256:' + 'a' * 64
        self.reference = 'docker.io/kyuz0/ai-sandbox-factory-gateway@' + self.digest
        self.index = self.root / 'ai_sandbox_factory/images.lock.json'
        self.index.write_text(json.dumps({'version':1,'images':{'recipe':{'linux/amd64':self.reference}}}))
        self.auth = self.root / 'registry-auth.json'

    def test_new_release_tag_preserves_the_exact_manifest(self):
        run = Mock(side_effect=[subprocess.CompletedProcess([],1,'','manifest unknown'),subprocess.CompletedProcess([],0)])
        release.retain('v2026.11.27.123456', self.auth, run=run)
        copied = run.call_args_list[1].args[0]
        self.assertIn('--preserve-digests', copied)
        self.assertEqual(copied[-2], 'docker://' + self.reference)
        self.assertEqual(copied[-1], 'docker://docker.io/kyuz0/ai-sandbox-factory-gateway:release-v2026.11.27.123456')

    def test_retry_of_same_release_does_not_copy_or_move_an_image(self):
        run = Mock(return_value=subprocess.CompletedProcess([],0,json.dumps({'Digest':self.digest}),''))
        release.retain('v2026.11.27.123456',self.auth,run=run)
        run.assert_called_once()

    def test_existing_release_with_different_digest_is_never_overwritten(self):
        run=Mock(return_value=subprocess.CompletedProcess([],0,json.dumps({'Digest':'sha256:'+'b'*64}),''))
        with self.assertRaisesRegex(ValueError,'Refusing to move'):
            release.retain('v2026.11.27.123456',self.auth,run=run)
        run.assert_called_once()

    def test_registry_transport_or_permission_failure_is_not_treated_as_missing_tag(self):
        for message in ('connection reset by peer','unauthorized: invalid token','TLS certificate error'):
            with self.subTest(message=message):
                run=Mock(return_value=subprocess.CompletedProcess([],1,'',message))
                with self.assertRaisesRegex(ValueError,'Cannot inspect'):
                    release.retain('v2026.11.27.123456',self.auth,run=run)
                run.assert_called_once()

    def test_missing_candidate_evidence_fails_instead_of_publishing_incomplete_release(self):
        (self.root / '.github').mkdir()
        (self.root / '.github/image-maintenance.json').write_text('{}')
        run=Mock()
        with self.assertRaisesRegex(ValueError,'no candidate run ID'):
            release.evidence('v2026.11.27.123456',run=run)
        run.assert_not_called()

    def test_release_creation_requires_a_confirmed_http_404(self):
        for status, allowed in [('404', True), ('502', False), ('401', False), ('', False)]:
            with self.subTest(status=status):
                diagnostic = 'HTTP ' + status + ': fixture service error'
                found = subprocess.CompletedProcess([], 1, 'HTTP/2.0 ' + status + ' Error\n', diagnostic)
                history = 'tag: v2026.11.27.9-rc1\ntag: v2026.11.26.3, tag: v2026.11.26.3-test\ntag: v2026.11.25.1\n'
                run = Mock(side_effect=[found, subprocess.CompletedProcess([], 0, history, ''), None])
                if allowed:
                    release.ensure_release('v2026.11.27.1', run)
                    cmd = run.call_args_list[-1].args[0]
                    self.assertEqual(cmd[:4], ['gh', 'release', 'create', 'v2026.11.27.1'])
                    self.assertIn('--verify-tag', cmd)
                    self.assertIn('--generate-notes', cmd)
                    self.assertEqual(cmd[cmd.index('--notes-start-tag') + 1], 'v2026.11.26.3')
                    intro = cmd[cmd.index('--notes') + 1]
                    self.assertIn('/blob/v2026.11.27.1/docs/usage.md#update-factory-and-sandboxes', intro)
                    self.assertTrue(intro.startswith('- After upgrading Factory, restart the manager.'))
                    self.assertIn('\n- [Update your sandboxes separately]', intro)
                    self.assertIn('security scan results', intro)
                else:
                    with self.assertRaisesRegex(ValueError, 'fixture service error'):
                        release.ensure_release('v2026.11.27.1', run)
                    run.assert_called_once()

    def test_retry_preserves_release_edits_and_first_release_has_no_baseline(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))
        release.ensure_release('v2026.11.27.1', run)
        run.assert_called_once()
        run = Mock(side_effect=[subprocess.CompletedProcess([], 1, 'HTTP/2 404\n', ''),
                                subprocess.CompletedProcess([], 0, '', ''), None])
        release.ensure_release('v2026.11.27.1', run)
        self.assertNotIn('--notes-start-tag', run.call_args.args[0])

    def test_notes_follow_release_parent_even_with_newer_and_unrelated_tags(self):
        with tempfile.TemporaryDirectory() as repo:
            def git(*args):
                subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                                *args], cwd=repo, check=True, capture_output=True)
            git('init', '-b', 'main')
            git('commit', '--allow-empty', '-m', 'base')
            git('tag', 'v2026.9.9.1')
            git('checkout', '-b', 'side')
            git('commit', '--allow-empty', '-m', 'side')
            git('tag', 'v2026.9.10.1')
            git('checkout', 'main')
            git('merge', '--no-ff', 'side', '-m', 'merge')
            git('tag', 'v2026.10.1.1rc1')
            git('commit', '--allow-empty', '-m', 'release')
            git('tag', 'v2026.10.1.1')
            git('commit', '--allow-empty', '-m', 'later')
            git('tag', 'v2026.10.2.1')
            git('checkout', '--detach', 'v2026.10.1.1')
            self.assertEqual(release.previous_release(lambda *a, **k: subprocess.run(*a, cwd=repo, **k)),
                             'v2026.9.9.1')

    def test_non_release_version_is_rejected_before_registry_access(self):
        run=Mock()
        with self.assertRaisesRegex(ValueError,'CalVer'):
            release.retain('latest',self.auth,run=run)
        run.assert_not_called()


class ReleaseImageEvidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(release, 'ROOT', self.root))
        self.refs = {
            role: 'docker.io/kyuz0/ai-sandbox-factory-' + role + '@sha256:' + digit * 64
            for role, digit in [('gateway', 'a'), ('editor', 'b')]
        }
        self.index = self.root / 'ai_sandbox_factory/images.lock.json'
        self.index.parent.mkdir()
        self.index.write_text(json.dumps({'version': 1, 'images': {
            role: {'linux/amd64': ref} for role, ref in self.refs.items()
        }}))
        self.report = self.root / '.github/image-maintenance.json'
        self.report.parent.mkdir()
        self.report.write_text(json.dumps({'candidate_run': 42}))
        self.baseline = 'f' * 40
        self.candidate = {}
        for role, reference in self.refs.items():
            directory = 'image-' + role + '/'
            image_id = ('1' if role == 'gateway' else '2') * 64
            self.candidate.update({
                directory + role + '-inventory.json': {
                    'source_commit': ('c' if role == 'gateway' else 'd') * 40,
                    'images': {role: {'role': role, 'recipe': role, 'reference': reference,
                                      'image_id': image_id, 'versions': {}}},
                },
                directory + role + '.cdx.json': {
                    'bomFormat': 'CycloneDX', 'components': [{'name': 'example'}],
                    'metadata': {'component': {'name': reference, 'properties': [
                        {'name': 'aquasecurity:trivy:ImageID', 'value': 'sha256:' + image_id}]}},
                },
                directory + role + '-scan.json': {
                    'Metadata': {'Reference': reference, 'ImageID': 'sha256:' + image_id},
                    'Results': [{'Target': 'example', 'Packages': [{'Name': 'example', 'Version': '1'}]}],
                },
                directory + role + '-review.json': {
                    'policy': 'blocking', 'requires_review': [], 'current': False, 'image': None,
                },
            })
        self.candidate['image-editor/raw.log'] = 'raw diagnostic output'
        self.candidate['image-editor/debug.json'] = {'log': 'raw diagnostic output'}
        self.archives = {}
        self.release_indices = {}
        self.release_reports = {}
        self.archive_downloads = []
        self.downloads = []
        self.uploads = []

    def run_command(self, args, **kwargs):
        if args[:2] == ['git', 'show']:
            tag, path = args[2].split(':', 1)
            if path == evidence.REPORT:
                value = self.report.read_text() if tag == self.baseline else self.release_reports[tag]
                return subprocess.CompletedProcess(args, 0, value, '')
            self.assertEqual(path, 'ai_sandbox_factory/images.lock.json')
            return subprocess.CompletedProcess(args, 0, self.release_indices[tag], '')
        self.assertEqual(args[0], 'gh')
        stdout = ''
        if args[1] == 'api':
            stdout = 'HTTP/2.0 200 OK\n' if '--include' in args else '\n'.join(self.archives)
        elif args[1:3] == ['release', 'download']:
            target = Path(args[args.index('--dir') + 1]) / 'factory-image-evidence.tar.gz'
            self.archive_downloads.append(args[3])
            target.write_bytes(self.archives[args[3]])
        elif args[1:3] == ['run', 'download']:
            self.downloads.append(args[3])
            self.assertEqual(args[3], str(json.loads(self.report.read_text())['candidate_run']))
            self.assertIsNotNone(self.candidate, 'Attempted to download an expired artifact')
            for name, value in self.candidate.items():
                target = Path(args[args.index('--dir') + 1]) / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(value))
        elif args[1:3] == ['release', 'upload']:
            self.uploads.append(args[3])
            self.release_indices[args[3]] = self.index.read_text()
            self.release_reports[args[3]] = self.report.read_text()
            self.archives[args[3]] = Path(args[4]).read_bytes()
        elif args[1:3] != ['release', 'view']:
            self.fail(f'Unexpected gh command {args}')
        return subprocess.CompletedProcess(args, 0, stdout, '')

    def test_release_archive_survives_artifact_expiry_and_republication(self):
        expected = {'images.lock.json', 'maintenance.json'} | {
            'images/' + name for name in self.candidate
            if name.endswith(('-inventory.json', '.cdx.json', '-scan.json', '-review.json'))
        }
        for serial in range(3):
            version = f'v2026.11.27.{serial}'
            release.evidence(version, run=self.run_command)
            archive = self.archives[version]
            with tarfile.open(fileobj=io.BytesIO(archive)) as package:
                self.assertCountEqual(package.getnames(), expected)
                self.assertEqual(package.extractfile('images.lock.json').read(), self.index.read_bytes())
            self.archives = {version: archive}
            self.candidate = None
        self.assertEqual(self.downloads, ['42'])
        self.assertEqual(self.archive_downloads, ['v2026.11.27.0', 'v2026.11.27.1'])

    def test_corrected_retained_report_survives_an_immutable_stale_tag_and_artifact_expiry(self):
        first = 'v2026.11.27.1'
        release.evidence(first, run=self.run_command)
        self.release_reports[first] = json.dumps({'candidate_run': 41})
        self.candidate = None
        release.evidence('v2026.11.27.2', run=self.run_command)
        self.assertEqual(self.archive_downloads, [first])
        self.assertEqual(self.downloads, ['42'])
        with tarfile.open(fileobj=io.BytesIO(self.archives['v2026.11.27.2'])) as archive:
            self.assertEqual(json.load(archive.extractfile('maintenance.json'))['candidate_run'], 42)

    def test_skips_unrelated_archive_before_reusing_a_matching_release(self):
        version = 'v2026.11.27.1'
        release.evidence(version, run=self.run_command)
        unrelated = 'v2026.11.27.2'
        self.release_indices[unrelated] = self.index.read_text().replace(
            self.refs['gateway'], self.refs['editor']
        )
        self.archives = {unrelated: b'unused archive', **self.archives}
        self.candidate = None
        release.evidence('v2026.11.27.3', run=self.run_command)
        self.assertEqual(self.archive_downloads, [version])
        self.assertEqual(self.downloads, ['42'])

    def test_corrupt_retained_maintenance_report_falls_back_to_the_promoted_run(self):
        version = 'v2026.11.27.1'
        release.evidence(version, run=self.run_command)

        def corrupt_report(tag, directory, run):
            evidence.download_release(tag, directory, run)
            (directory / 'maintenance.json').write_text('{')

        with patch.object(release, 'download_release', side_effect=corrupt_report):
            release.evidence('v2026.11.27.2', run=self.run_command)
        self.assertEqual(self.archive_downloads, [version])
        self.assertEqual(self.downloads, ['42', '42'])
        self.assertEqual(self.uploads[-1], 'v2026.11.27.2')

    def test_complementary_matching_release_archives_cover_the_set_after_artifact_expiry(self):
        first, second = 'v2026.11.27.1', 'v2026.11.27.2'
        for version in (first, second):
            release.evidence(version, run=self.run_command)
        self.candidate = None

        def partial_archive(tag, directory, run):
            evidence.download_release(tag, directory, run)
            absent = 'editor' if tag == first else 'gateway'
            (directory / 'images' / ('image-' + absent) / (absent + '-inventory.json')).unlink()

        with patch.object(release, 'download_release', side_effect=partial_archive):
            release.evidence('v2026.11.27.3', run=self.run_command)
        self.assertEqual(self.archive_downloads[-2:], [first, second])
        self.assertEqual(self.downloads, ['42'])
        with tarfile.open(fileobj=io.BytesIO(self.archives['v2026.11.27.3'])) as archive:
            for role, ref in self.refs.items():
                inventory = json.load(archive.extractfile(f'images/image-{role}/{role}-inventory.json'))
                self.assertEqual(inventory['images'][role]['reference'], ref)

    def test_changed_digest_requires_fresh_candidate_despite_matching_role(self):
        release.evidence('v2026.11.27.1', run=self.run_command)
        old = self.refs['editor']
        new = old.split('@')[0] + '@sha256:' + 'd' * 64
        self.index.write_text(self.index.read_text().replace(old, new))
        with self.assertRaisesRegex(ValueError, 'every promoted image digest'):
            release.evidence('v2026.11.27.2', run=self.run_command)
        self.assertEqual(self.uploads, ['v2026.11.27.1'])
        self.candidate['image-editor/editor-inventory.json']['images']['editor']['reference'] = new
        self.candidate['image-editor/editor.cdx.json']['metadata']['component']['name'] = new
        self.candidate['image-editor/editor-scan.json']['Metadata']['Reference'] = new
        release.evidence('v2026.11.27.2', run=self.run_command)
        self.assertEqual(self.downloads, ['42'] * 3)
        self.assertEqual(self.archive_downloads, [])
        with tarfile.open(fileobj=io.BytesIO(self.archives['v2026.11.27.2'])) as package:
            inventory = json.load(package.extractfile('images/image-editor/editor-inventory.json'))
            self.assertEqual(inventory['images']['editor']['reference'], new)

    def test_each_digest_requires_source_sbom_scan_and_review(self):
        for name, invalid in [
            ('editor-inventory.json', {'source_commit': 'HEAD', 'images': {
                'editor': {'reference': self.refs['editor']},
            }}),
            ('editor.cdx.json', {'components': []}),
            ('editor-scan.json', {'Results': []}),
            ('editor-review.json', {}),
        ]:
            key = 'image-editor/' + name
            for value in (None, invalid):
                with self.subTest(name=name, value=value), patch.dict(self.candidate):
                    if value is None:
                        del self.candidate[key]
                    else:
                        self.candidate[key] = value
                    with self.assertRaisesRegex(ValueError, 'every promoted image digest'):
                        release.evidence('v2026.11.27.1', run=self.run_command)
                    self.assertEqual(self.uploads, [])

    def test_reuse_stages_only_matching_role_files_from_a_release_and_baseline_run(self):
        release.evidence('v2026.11.27.1', run=self.run_command)
        expected = {role: (role, ref) for role, ref in self.refs.items()}
        old_editor = self.refs['editor']
        new_editor = old_editor.split('@')[0] + '@sha256:' + 'd' * 64
        expected['editor'] = ('editor', new_editor)
        # The two roles now come from separate builds and artifact layouts.
        self.candidate = {name.replace('image-editor/', 'image-candidate-reused/'): json.loads(
            json.dumps(value).replace(old_editor, new_editor)) for name, value in self.candidate.items()
            if name.startswith('image-editor/')}
        dest = self.root / 'planned'
        proven = evidence.load_reusable_evidence(expected, dest, baseline_commit=self.baseline, run=self.run_command)
        self.assertEqual(proven, {'gateway': '1' * 64, 'editor': '2' * 64})
        self.assertCountEqual((f.name for f in dest.iterdir()), [
            'gateway-inventory.json', 'gateway.cdx.json', 'editor-inventory.json', 'editor.cdx.json'])
        self.assertEqual(json.loads((dest / 'gateway-inventory.json').read_text())['source_commit'], 'c' * 40)
        self.assertEqual(json.loads((dest / 'editor-inventory.json').read_text())['source_commit'], 'd' * 40)
        self.assertEqual(self.archive_downloads, ['v2026.11.27.1'])
        self.assertEqual(self.downloads, ['42', '42'])

    def test_invalid_sbom_or_recipe_requires_rebuilding_only_the_affected_role(self):
        expected = {role: (role, ref) for role, ref in self.refs.items()}
        for file, change in [
            ('editor-inventory.json', lambda row: row['images']['editor'].update(recipe='another')),
            ('editor.cdx.json', lambda row: row['metadata']['component'].update(name=self.refs['gateway'])),
            ('editor.cdx.json', lambda row: row['metadata']['component']['properties'].append(
                {'name': 'aquasecurity:trivy:Reference', 'value': self.refs['gateway']})),
            ('editor-scan.json', lambda row: row['Metadata'].update(ImageID='sha256:' + 'f' * 64)),
            ('editor-review.json', lambda row: row.update(requires_review=[{'id': 'CVE-fixture'}])),
        ]:
            with self.subTest(file=file), patch.dict(self.candidate):
                name = 'image-editor/' + file
                edited = json.loads(json.dumps(self.candidate[name]))
                change(edited)
                self.candidate[name] = edited
                dest = self.root / file
                self.assertEqual(evidence.load_reusable_evidence(
                    expected, dest, baseline_commit=self.baseline, run=self.run_command), {'gateway': '1' * 64})
                self.assertFalse((dest / 'editor-inventory.json').exists())

    def test_grouped_pi_inventory_keeps_only_the_verified_sibling_on_a_partial_rebuild(self):
        expected, rows, files = {}, {}, {}
        for previous, role in [('gateway', 'pi-common'), ('editor', 'pi-stock')]:
            reference = self.refs[previous].replace(previous, role)
            expected[role] = role, reference
            for suffix in evidence.SUFFIXES:
                value = self.candidate['image-' + previous + '/' + previous + suffix]
                value = json.loads(json.dumps(value).replace(previous, role))
                if suffix == '-inventory.json':
                    rows[role] = value['images'][role]
                else:
                    if suffix == '-review.json':
                        value['policy'] = 'informational'
                    files['image-pi/' + role + suffix] = value
        files['image-pi/pi-inventory.json'] = {'source_commit': 'c' * 40, 'images': rows}
        self.candidate = files
        # A stock SBOM belonging to the common image must not taint the common
        # row or be copied alongside it from the same old build record.
        self.candidate['image-pi/pi-stock.cdx.json'] = self.candidate['image-pi/pi-common.cdx.json']
        dest = self.root / 'normalized'
        actual = evidence.load_reusable_evidence(expected, dest, baseline_commit=self.baseline, run=self.run_command)
        self.assertEqual(actual, {'pi-common': '1' * 64})
        self.assertCountEqual([p.name for p in dest.iterdir()], ['pi-common.cdx.json', 'pi-common-inventory.json'])
        self.assertEqual(evidence.read_object(dest / 'pi-common-inventory.json'),
                         {'source_commit': 'c' * 40, 'images': {'pi-common': rows['pi-common']}})

    def test_new_candidate_run_with_unchanged_digests_retains_its_own_reviews(self):
        release.evidence('v2026.11.27.1', run=self.run_command)
        self.report.write_text(json.dumps({'candidate_run': 43}))
        self.candidate['image-editor/editor-review.json'].update(image=self.refs['editor'], current=True)
        release.evidence('v2026.11.27.2', run=self.run_command)
        self.assertEqual(self.downloads, ['42', '43'])
        self.assertEqual(self.archive_downloads, ['v2026.11.27.1'])
        with tarfile.open(fileobj=io.BytesIO(self.archives['v2026.11.27.2'])) as archive:
            review = json.load(archive.extractfile('images/image-editor/editor-review.json'))
            self.assertEqual(review['image'], self.refs['editor'])

    def test_final_candidate_requires_a_current_review_bound_to_the_digest(self):
        dest = self.root / 'merged'
        dest.mkdir()
        expected = {role: (role, ref) for role, ref in self.refs.items()}
        for name, value in self.candidate.items():
            (dest / Path(name).name).write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, 'review'):
            evidence.validate_candidate_evidence(dest, expected)
        for role, ref in self.refs.items():
            path = dest / (role + '-review.json')
            path.write_text(json.dumps({**json.loads(path.read_text()), 'current': True, 'image': ref}))
        evidence.validate_candidate_evidence(dest, expected)
        path = dest / 'gateway-review.json'
        current = path.read_text()
        path.write_text(current.replace('blocking', 'informational'))
        normalized = self.root / 'normalized'
        self.assertIn('gateway', evidence.collect_roles(dest, expected, normalized, include_reviews=False))
        with self.assertRaisesRegex(ValueError, 'current blocking'):
            evidence.validate_candidate_evidence(dest, expected)
        path.write_text(current)
        path.write_text(path.read_text().replace(self.refs['gateway'], self.refs['editor']))
        with self.assertRaisesRegex(ValueError, 'gateway-review'):
            evidence.validate_candidate_evidence(dest, expected)

    def test_release_list_racing_the_fetched_tags_leaves_the_promoted_snapshot_usable(self):
        expected = {'gateway': ('gateway', self.refs['gateway'])}
        tag = 'v2026.11.30.99999'
        def run(args, **kwargs):
            if args[:2] == ['gh', 'api']:
                return subprocess.CompletedProcess(args, 0, tag + '\n', '')
            if args[:2] == ['git', 'show'] and args[2].startswith(tag + ':'):
                return subprocess.CompletedProcess(args, 128, '', f"fatal: invalid object name '{tag}'.\n")
            return self.run_command(args, **kwargs)
        proven = evidence.load_reusable_evidence(expected, self.root / 'roles', baseline_commit=self.baseline, run=run)
        self.assertEqual(proven, {'gateway': '1' * 64})
        self.assertEqual(self.downloads, ['42'])

    def test_expired_runs_allow_rebuild_and_registry_or_api_errors_stay_visible(self):
        messages = [('no valid artifacts found to download', True),
                    ('no artifact matches any of the names or patterns provided', True),
                    ('HTTP 403: permission denied', False)]
        for diagnostic, missing in messages:
            with self.subTest(diagnostic=diagnostic):
                result = subprocess.CompletedProcess([], 1, '', diagnostic)
                run = Mock(return_value=result)
                if missing:
                    self.assertFalse(evidence.download_run('42', self.root, {'pi-stock'}, run))
                else:
                    with self.assertRaisesRegex(ValueError, 'HTTP 403: permission denied'):
                        evidence.download_run('42', self.root, {'pi-stock'}, run)
                args = run.call_args.args[0]
                self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == '--pattern'],
                                 ['image-candidate-pi-common', 'image-candidate-pi-stock', 'image-candidate-reused',
                                  'image-pi', 'image-pi-stock'])

    def test_index_alone_cannot_be_published_as_evidence(self):
        self.report.unlink()
        with self.assertRaisesRegex(ValueError, 'No retained evidence'):
            release.evidence('v2026.11.27.1', run=self.run_command)
        self.assertEqual(self.downloads, [])
        self.assertEqual(self.uploads, [])


if __name__ == '__main__':
    unittest.main()

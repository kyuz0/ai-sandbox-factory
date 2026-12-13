"""A failed post-release step must resume its tag instead of skipping recovery."""
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
from unittest.mock import Mock, patch
import subprocess
import sys
import json
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('prepare_release',ROOT/'scripts/prepare_factory_release.py')
release=importlib.util.module_from_spec(spec);spec.loader.exec_module(release)
sys.path.insert(0, str(ROOT / 'scripts'))
import update_image_dependencies as dependency_updates


class ReleaseRetry(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.remote=self.root/'origin.git';self.checkout=self.root/'checkout'
        subprocess.run(['git','init','--bare','-q',str(self.remote)],check=True)
        self.git_global=['git','-c','protocol.file.allow=always']
        subprocess.run([*self.git_global,'clone','-q',str(self.remote),str(self.checkout)],check=True)
        self.git('config','user.name','Fixture');self.git('config','user.email','fixture@example.test')
        self.git('checkout','-b','main')
        (self.checkout/'ai_sandbox_factory').mkdir()
        (self.checkout/'ai_sandbox_factory/test.py').write_text('original\n')
        (self.checkout/'ai_sandbox_factory/images.lock.json').write_text('{"version":1,"images":{}}')
        (self.checkout/'MANIFEST.in').write_text('include test\n')
        (self.checkout/'pyproject.toml').write_text('[project]\nname = "fixture"\nversion = "2026.1.1.0"\n')
        self.git('add','.');self.git('commit','-qm','Fixture package');self.git('push','-q','origin','HEAD:main')
        self.tested=self.git('rev-parse','HEAD')
        self.output=self.root/'outputs'
        self.now=datetime(2026,11,27,12,34,56,tzinfo=timezone.utc)

    def git(self,*args):
        return subprocess.check_output([*self.git_global,*args],cwd=self.checkout,text=True,stderr=subprocess.PIPE).strip()

    def test_retry_resumes_existing_release_after_image_retention_failed(self):
        version=release.prepare(self.checkout,'123',self.output,now=self.now)
        first=self.git('rev-parse','HEAD')
        self.assertEqual(version,'v2026.11.27.123456')
        self.git('checkout','--detach',self.tested)
        result=release.prepare(self.checkout,'123',self.output,now=self.now)
        self.assertEqual(result,version)
        self.assertEqual(self.git('rev-parse','HEAD'),first)
        self.assertEqual(self.git('ls-remote','origin','refs/tags/v*').count('refs/tags/'),1)
        self.assertEqual(self.output.read_text().count('version='+version),2)

    def test_resolution_failure_and_real_update_have_different_next_steps(self):
        report = self.root / 'freshness.json'
        cases = [({'status': 'failed', 'error': 'Stale nested dependency. Refresh source and run compatibility checks.', 'changed': False},
                  'Refresh source and run compatibility checks', 'Stale nested'),
                 ({'status': 'failed', 'error': 'GitHub HTTP 502', 'changed': False},
                  'rerun the final check', 'HTTP 502'),
                 ({'status': 'available', 'available': ['tool 1 → 2'], 'changed': True},
                  'Prepare and test the affected update', 'tool 1 → 2')]
        for row, action, cause in cases:
            with self.subTest(row=row), patch.object(dependency_updates, 'update', return_value={'tools': row}):
                with self.assertRaises(ValueError) as caught:
                    release.check_freshness(self.checkout, report)
                self.assertIn(action, str(caught.exception))
                self.assertIn(cause, str(caught.exception))
                self.assertEqual(json.loads(report.read_text())['components'], {'tools': row})

    def test_cli_preflight_checks_current_checkout_without_preparing_a_release(self):
        report = self.root / 'preflight.json'
        index = self.checkout / 'ai_sandbox_factory/images.lock.json'
        with patch.object(release.Path, 'cwd', return_value=self.checkout), \
                patch.object(release, 'prepare', side_effect=AssertionError('publication from preflight')), \
                patch.object(dependency_updates, 'update', return_value={'tools': {'status': 'current'}}):
            release.main(['--check-only', '--freshness-report', str(report)])
        receipt = json.loads(report.read_text())
        self.assertEqual(receipt['source_commit'], self.tested)
        self.assertEqual(receipt['image_index_sha256'], release.hashlib.sha256(index.read_bytes()).hexdigest())
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v*'), '')
        self.assertFalse(self.output.exists())

    def test_cli_preflight_rejects_stale_inputs_and_retains_the_receipt(self):
        report = self.root / 'preflight.json'
        row = {'status': 'available', 'available': ['tool 1 → 2']}
        with patch.object(release.Path, 'cwd', return_value=self.checkout), \
                patch.object(release, 'prepare', side_effect=AssertionError('publication from preflight')), \
                patch.object(dependency_updates, 'update', return_value={'tools': row}):
            with self.assertRaisesRegex(ValueError, 'Release preflight failed.*tool 1 → 2'):
                release.main(['--check-only', '--freshness-report', str(report)])
        self.assertEqual(json.loads(report.read_text())['components'], {'tools': row})
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v*'), '')

    def test_routine_drift_keeps_preflight_and_final_green_without_changing_candidate(self):
        report = self.root / 'preflight.json'
        rows = {'pi': {'status': 'available', 'current': '1.9.1', 'available': '1.10.0', 'changed': True},
                'security': {'status': 'available', 'available': ['Pi SDK 1.9.1 → 1.10.0'],
                             'changed': True, 'release_advisory': True},
                'npm': {'status': 'available', 'available': ['compatible lock update'],
                        'changed': True, 'release_advisory': True}}
        with patch.object(release.Path, 'cwd', return_value=self.checkout), \
                patch.object(dependency_updates, 'update', return_value=rows):
            release.main(['--check-only', '--freshness-report', str(report)])
            release.check_freshness(self.checkout, report)
        self.assertEqual(json.loads(report.read_text())['advisory_components'], list(rows))
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.tested)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v*'), '')

    def test_prepared_release_tags_the_tested_source_when_drift_is_only_advisory(self):
        report = self.root / 'freshness.json'
        rows = {'pi': {'status': 'available', 'current': '1.9.1', 'available': '1.10.0', 'changed': True}}
        with patch.object(dependency_updates, 'update', return_value=rows):
            version = release.prepare(self.checkout, '123', self.output, now=self.now,
                                      freshness=lambda root: release.check_freshness(root, report))
        self.assertEqual(version, 'v2026.11.27.123456')
        self.assertEqual(self.git('rev-parse', 'HEAD^'), self.tested)
        self.assertEqual(self.git('diff', '--name-only', self.tested, 'HEAD'), 'pyproject.toml')
        self.assertEqual(json.loads(report.read_text())['advisory_components'], ['pi'])

    def test_routine_update_does_not_mask_security_unknown_or_unclassified_drift(self):
        for row in ({'status': 'failed', 'error': 'pinned SHA-256 mismatch'},
                    {'status': 'available', 'available': 'different native source', 'changed': True},
                    {'status': 'unexpected', 'release_advisory': True, 'changed': True}):
            report = self.root / 'preflight.json'
            rows = {'pi': {'status': 'available', 'current': '1.9.1', 'available': '1.10.0', 'changed': True},
                    'security': row}
            with self.subTest(row=row), patch.object(dependency_updates, 'update', return_value=rows):
                with self.assertRaisesRegex(ValueError, 'Stable publication stopped.*security'):
                    release.check_freshness(self.checkout, report)
                self.assertEqual(json.loads(report.read_text())['advisory_components'], ['pi'])

    def test_dirty_release_inputs_fail_before_resolution_and_are_preserved(self):
        path = self.checkout / 'ai_sandbox_factory/test.py'
        original = path.read_bytes()
        report = self.root / 'preflight.json'
        for state in ('unstaged', 'staged', 'untracked'):
            target = path if state != 'untracked' else path.with_name('Dockerfile-new')
            with self.subTest(state=state), patch.object(dependency_updates, 'update', autospec=True) as resolve:
                target.write_text('fixture edit\n')
                if state == 'staged':
                    self.git('add', target)
                with self.assertRaisesRegex(ValueError, 'committed candidate'):
                    release.check_freshness(self.checkout, report, preflight=True)
                resolve.assert_not_called()
                self.assertFalse(report.exists())
                self.assertEqual(target.read_text(), 'fixture edit\n')
            if state == 'untracked':
                target.unlink()
            else:
                path.write_bytes(original)
                self.git('add', path)

    def test_stale_committed_index_fails_before_dependency_resolution(self):
        index = self.checkout / 'ai_sandbox_factory/images.lock.json'
        index.write_text('{"version":1,"images":{"outdated":{}}}')
        self.git('add', index)
        self.git('commit', '-qm', 'Stale candidate index')
        report = self.root / 'preflight.json'
        with patch.object(dependency_updates, 'update', autospec=True) as resolve:
            with self.assertRaisesRegex(ValueError, 'no tested'):
                release.check_freshness(self.checkout, report, preflight=True)
            resolve.assert_not_called()
        self.assertFalse(report.exists())

    def test_final_freshness_uses_checked_source_without_importing_image_build_tools(self):
        report = self.root / 'final.json'
        with patch.dict(sys.modules, {'build_factory_images': None}), patch.object(
                dependency_updates, 'update', autospec=True,
                return_value={'tools': {'status': 'current'}}) as resolve:
            release.check_freshness(self.checkout, report)
        resolve.assert_called_once()
        self.assertEqual(json.loads(report.read_text())['source_commit'], self.tested)

    def test_changed_source_during_resolution_cannot_produce_a_receipt(self):
        report = self.root / 'preflight.json'
        def resolve(*args, **kwargs):
            self.git('commit', '--allow-empty', '-qm', 'New candidate head')
            return {'tools': {'status': 'current'}}
        with patch.object(dependency_updates, 'update', side_effect=resolve):
            with self.assertRaisesRegex(ValueError, 'candidate changed during'):
                release.check_freshness(self.checkout, report)
        self.assertFalse(report.exists())

    def test_external_report_keeps_unrelated_local_notes_outside_checked_inputs(self):
        notes = self.checkout / 'notes.txt'
        notes.write_text('private notes\n')
        with patch.object(dependency_updates, 'update', autospec=True) as resolve:
            with self.assertRaisesRegex(ValueError, 'outside the checkout'):
                release.check_freshness(self.checkout, notes)
            resolve.assert_not_called()
            resolve.return_value = {'tools': {'status': 'current'}}
            report = self.root / 'receipt.json'
            release.check_freshness(self.checkout, report)
        self.assertEqual(json.loads(report.read_text())['source_commit'], self.tested)
        self.assertEqual(notes.read_text(), 'private notes\n')

    def test_preflight_blocks_long_jobs_but_does_not_replace_final_freshness(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/checks.yml').read_text())
        jobs = workflow['jobs']
        for name in ('python', 'package', 'fresh-sandbox', 'prebuilt-images', 'released-upgrade', 'published-plan'):
            self.assertEqual(jobs[name]['needs'], 'release-preflight', name)
        for name in ('published-native', 'published-helpers'):
            self.assertEqual(jobs[name]['needs'], 'published-plan', name)
        preflight = jobs['release-preflight']['steps']
        fast = next(step for step in preflight if '--preflight' in step.get('run', ''))
        self.assertNotIn('if', fast)
        setup = next(step for step in preflight if step.get('uses') == './.github/actions/setup-python')
        self.assertEqual(setup['with']['minimum'], 'true')
        self.assertNotIn('if', setup)
        download = next(step for step in preflight if 'actions/download-artifact@' in step.get('uses', ''))
        self.assertEqual(download['if'], "inputs.candidate_index != ''")
        self.assertEqual(download['with']['name'], '${{ inputs.candidate_index }}')
        comparison = next(step for step in preflight if 'validate_preflight_index(' in step.get('run', ''))
        self.assertIn(download['with']['path'] + '/images.lock.json', comparison['env']['CANDIDATE_INDEX_FILE'])
        self.assertLess(preflight.index(download), preflight.index(comparison))
        for command in ('scripts/check_dependency_main.py', 'validate_preflight_index('):
            check_input = next(step for step in preflight if command in step.get('run', ''))
            self.assertNotIn('if', check_input)
        self.assertTrue(any(step.get('uses', '').startswith('docker://rhysd/actionlint:') for step in preflight))
        promotion = next(step for step in preflight if 'scripts/factory_image_evidence.py' in step.get('run', ''))
        self.assertEqual(promotion['if'], "inputs.candidate_index == ''")
        self.assertIn('github.event.pull_request.base.sha', promotion['env']['PROMOTION_BASE'])
        self.assertIn('github.event.before', promotion['env']['PROMOTION_BASE'])
        self.assertEqual(promotion['env']['GITHUB_TOKEN'], '${{ github.token }}')
        self.assertEqual(jobs['release-preflight']['permissions'], {'contents': 'read', 'actions': 'read'})
        self.assertLess(preflight.index(promotion), preflight.index(next(
            step for step in preflight if '--check-only' in step.get('run', ''))))
        self.assertFalse(any('check_dependency_main.py' in step.get('run', '') for step in jobs['package']['steps']))
        classify = next(step for step in preflight if step.get('id') == 'package')
        for condition in ("github.event_name == 'push'", "github.ref == 'refs/heads/main'", "inputs.candidate_index == ''"):
            self.assertIn(condition, classify['if'])
        check = next(step for step in preflight if '--check-only' in step.get('run', ''))
        self.assertIn("steps.retained.outputs.exists != 'true'", check['if'])
        self.assertIn("steps.package.outputs.changed == 'true'", check['if'])
        self.assertIn('release-preflight', jobs['test']['needs'])
        self.assertIn('release-preflight', jobs['release']['needs'])
        final = next(step for step in jobs['release']['steps'] if step.get('id') == 'release')
        self.assertIn('--freshness-report', final['run'])
        self.assertNotIn('--check-only', final['run'])

    def test_only_normal_pull_requests_cancel_superseded_checks(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/checks.yml').read_text())
        concurrency = workflow['concurrency']
        guard = "github.event_name == 'pull_request' && inputs.ref == '' && inputs.candidate_index == ''"
        self.assertEqual(concurrency['cancel-in-progress'], '${{ ' + guard + ' }}')
        self.assertIn(guard, concurrency['group'])
        self.assertIn("format('pr-{0}', github.event.pull_request.number)", concurrency['group'])
        self.assertIn("format('ref-{0}', inputs.ref || github.ref)", concurrency['group'])

    def test_failed_final_freshness_cannot_create_a_stable_tag(self):
        freshness = Mock(side_effect=ValueError('sandbox-runtime newer stable version'))
        with self.assertRaisesRegex(ValueError, 'sandbox-runtime newer'):
            release.prepare(self.checkout, '123', self.output, now=self.now, freshness=freshness)
        freshness.assert_called_once_with(self.checkout)
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v*'), '')
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/heads/main').split()[0], self.tested)
        self.assertFalse(self.output.exists())

    def test_resuming_existing_release_does_not_replace_its_original_resolution(self):
        freshness = Mock()
        release.prepare(self.checkout, '123', self.output, now=self.now, freshness=freshness)
        freshness.assert_called_once_with(self.checkout)
        self.git('checkout', '--detach', self.tested)
        release.prepare(self.checkout, '123', self.output, now=self.now,
                        freshness=Mock(side_effect=AssertionError('reselected an already published release')))

    def test_changed_release_scripts_defer_to_the_new_checked_run(self):
        (self.checkout / 'scripts').mkdir()
        (self.checkout / 'scripts/release.py').write_text('new release behavior')
        self.git('add', '.'); self.git('commit', '-qm', 'New release logic'); self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('checkout', '--detach', self.tested)
        self.assertIsNone(release.prepare(self.checkout, '123', self.output, now=self.now))
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v*'), '')

    def test_checked_inputs_and_main_push_triggers_agree(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/checks.yml').read_text())
        triggers = workflow.get('on', workflow.get(True))['push']['paths']
        expected = {path + '**' if path.endswith('/') else path for path in release.CHECKED_SOURCE}
        self.assertEqual(set(triggers), expected)

    def test_new_test_action_policy_and_evidence_changes_defer_release(self):
        for name in ['tests/fixture.py', '.github/actions/setup-python/action.yml',
                     '.github/image-security-exceptions.json', '.github/image-maintenance.json']:
            with self.subTest(name=name):
                target = self.checkout / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('New checked input\n')
                self.git('add', '.'); self.git('commit', '-qm', 'New checked input')
                self.git('push', '-q', 'origin', 'HEAD:main')
                self.git('checkout', '--detach', self.tested)
                self.assertIsNone(release.prepare(self.checkout, '123', self.output, now=self.now))
                self.git('checkout', '--detach', 'FETCH_HEAD')
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v*'), '')

    def test_readme_only_successor_does_not_require_repeating_product_tests(self):
        (self.checkout / 'README.md').write_text('User documentation\n')
        self.git('add', '.'); self.git('commit', '-qm', 'Documentation'); self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('checkout', '--detach', self.tested)
        self.assertEqual(release.prepare(self.checkout, '123', self.output, now=self.now), 'v2026.11.27.123456')

    def test_lost_atomic_push_reply_recovers_the_same_release_and_outputs(self):
        real_run = subprocess.run
        def lost_reply(args, **kwargs):
            result = real_run(args, **kwargs)
            if args[:3] == ['git', 'push', '--atomic'] and result.returncode == 0:
                return subprocess.CompletedProcess(args, 1, '', 'connection reset after server committed')
            return result
        with patch.object(release.subprocess, 'run', side_effect=lost_reply):
            result = release.prepare(self.checkout, '123', self.output, now=self.now)
        self.assertEqual(result, 'v2026.11.27.123456')
        self.assertIn('version=' + result, self.output.read_text())
        self.assertEqual(self.git('ls-remote', 'origin', 'refs/tags/v*').count('refs/tags/'), 1)

    def test_resume_cannot_adopt_different_verification_scripts(self):
        target = self.checkout / 'scripts/release.py'
        target.parent.mkdir()
        target.write_text('Untested script\n')
        self.git('add', '.'); self.git('commit', '-qm', 'Unverified release\n\nFactory-Release-Run: 123')
        self.git('push', '--atomic', 'origin', 'HEAD:main', 'HEAD:refs/tags/v2026.1.1.0')
        self.git('checkout', '--detach', self.tested)
        with self.assertRaisesRegex(ValueError, 'differs from this run'):
            release.prepare(self.checkout, '123', self.output, now=self.now)

    def test_a_newer_product_change_is_left_for_its_own_check_run(self):
        (self.checkout/'ai_sandbox_factory/test.py').write_text('newer package\n')
        self.git('add','.');self.git('commit','-qm','New package');self.git('push','-q','origin','HEAD:main')
        self.git('checkout','--detach',self.tested)
        self.assertIsNone(release.prepare(self.checkout,'123',self.output,now=self.now))
        self.assertFalse(self.output.exists())
        self.assertEqual(self.git('ls-remote','origin','refs/tags/v*'),'')

    def test_retry_does_not_retag_a_release_that_lost_its_remote_tag(self):
        version=release.prepare(self.checkout,'123',self.output,now=self.now)
        self.git('push','origin',':refs/tags/'+version)
        self.git('checkout','--detach',self.tested)
        with self.assertRaisesRegex(ValueError,'matching remote tag'):
            release.prepare(self.checkout,'123',self.output,now=self.now)


if __name__=='__main__':unittest.main()

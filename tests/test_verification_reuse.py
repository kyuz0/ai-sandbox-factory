"""Original PR proof, exact host inputs and fresh-test fallback at the CI boundary."""
import copy
from hashlib import sha256
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
spec = importlib.util.spec_from_file_location('factory_verification_reuse', SCRIPTS / 'verification_reuse.py')
reuse = importlib.util.module_from_spec(spec)
with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
    spec.loader.exec_module(reuse)


class VerificationReuse(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-verification-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.test')
        workflow = self.root / reuse.WORKFLOW
        workflow.parent.mkdir(parents=True)
        workflow.write_bytes((ROOT / reuse.WORKFLOW).read_bytes())
        index = self.root / reuse.INDEX
        index.parent.mkdir()
        index.write_text(json.dumps({'version': 1, 'images': {'recipe': {'linux/amd64': 'docker.io/example/factory@sha256:' + 'a' * 64}}}))
        self.commit('Base')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.git('checkout', '-qb', 'change')
        (self.root / 'source.txt').write_text('Reviewed change\n')
        self.commit('Change')
        self.head = self.git('rev-parse', 'HEAD').strip()
        self.git('checkout', '-qb', 'synthetic', self.base)
        self.git('merge', '--no-ff', '-qm', 'GitHub test merge', self.head)
        self.tested = self.git('rev-parse', 'HEAD').strip()
        self.host = {'runner': {'ImageOS': 'ubuntu24', 'ImageVersion': '20261207.1', 'RUNNER_ARCH': 'X64'},
                     'python': 'Python 3.15.2', 'python_packages': 'setuptools-and-runtime-digest',
                     'runtime_packages': ['podman=5 installed', 'socat=1 installed'], 'pasta': 'pasta fixture',
                     'browsers': ['chromium-1254', 'firefox-1550'],
                     'container_runtime': {'podman': 'fixture', 'rootless': True},
                     'user_namespaces': {'kernel/unprivileged_userns_clone': '1'},
                     'observations': {'kernel': 'fixture-kernel', 'system_packages': ['cloud-agent=1'],
                                      'user_namespaces': {'user/max_user_namespaces': '55554'}}}
        self.env = {'GITHUB_REPOSITORY': reuse.REPOSITORY, 'GITHUB_JOB': 'fresh-sandbox',
                    'GITHUB_RUN_ID': '101', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': self.tested,
                    'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_REF': 'refs/pull/7/merge',
                    'GITHUB_WORKFLOW_REF': f'{reuse.REPOSITORY}/{reuse.WORKFLOW}@refs/pull/7/merge',
                    'VERIFICATION_SOURCE_REF': '', 'CANDIDATE_INDEX_FILE': ''}
        with patch.object(reuse, 'environment', return_value=copy.deepcopy(self.host)):
            self.receipt = reuse.snapshot(self.root, 'fresh-sandbox', self.env)
        self.receipt['sealed'] = True
        self.receipt['host_probe'] = True
        self.git('checkout', '-q', 'main')
        self.git('merge', '--no-ff', '-qm', 'Reviewed merge', self.head)
        self.merged = self.git('rev-parse', 'HEAD').strip()
        self.env.update(GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/main', GITHUB_SHA=self.merged,
                        GITHUB_WORKFLOW_REF=f'{reuse.REPOSITORY}/{reuse.WORKFLOW}@refs/heads/main', GITHUB_RUN_ID='202')
        with patch.object(reuse, 'environment', return_value=copy.deepcopy(self.host)):
            self.current = reuse.snapshot(self.root, 'fresh-sandbox', self.env)
        self.current['host_probe'] = True
        self.pull = {'number': 7, 'merged_at': '2026-12-07T00:00:00Z', 'merge_commit_sha': self.merged,
                     'head': {'sha': self.head, 'repo': {'full_name': reuse.REPOSITORY}},
                     # GitHub can retain an old base snapshot after the branch advances.
                     'base': {'ref': 'main', 'sha': 'c' * 40, 'repo': {'full_name': reuse.REPOSITORY}}}
        self.source = {'id': 101, 'run_attempt': 1, 'run_number': 1, 'repository': {'full_name': reuse.REPOSITORY},
                       'head_repository': {'full_name': reuse.REPOSITORY}, 'path': reuse.WORKFLOW,
                       'workflow_id': 55, 'event': 'pull_request', 'head_sha': self.head,
                       'status': 'completed', 'conclusion': 'success'}
        self.consumer = {**self.source, 'id': 202, 'event': 'push', 'head_sha': self.merged}
        self.select_job('fresh-sandbox')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True, stderr=subprocess.PIPE)

    def commit(self, message):
        self.git('add', '.')
        self.git('commit', '-qm', message)

    def select_job(self, key):
        self.env['GITHUB_JOB'] = key
        self.current['job'] = self.receipt['job'] = key
        self.job = {'id': 13, 'run_id': 101, 'run_attempt': 1, 'head_sha': self.head,
                    'status': 'completed', 'conclusion': 'success', 'name': reuse.JOBS[key]}
        workflow = yaml.safe_load((self.root / reuse.WORKFLOW).read_text())
        self.job['steps'] = [{'name': step['name'], 'status': 'completed', 'conclusion': 'success'}
                             for step in workflow['jobs'][key]['steps'] if 'run' in step]
        next(step for step in self.job['steps'] if step['name'] == reuse.OPTIONAL_STEP)['conclusion'] = 'skipped'
        self.preflight = {**self.job, 'id': 11, 'name': 'Release dependency preflight',
                          'steps': [{'name': 'Verification source ' + self.tested, 'status': 'completed', 'conclusion': 'success'}]}
        self.aggregate = {**self.job, 'id': 12, 'name': 'test', 'steps': []}
        self.jobs = [self.preflight, self.aggregate, self.job]
        self.artifact = {'id': 14, 'name': f'verification-{key}-1', 'expired': False,
                         'workflow_run': {'id': 101, 'head_sha': self.head}}

    def responses(self):
        prefix = f'repos/{reuse.REPOSITORY}'
        return {f'{prefix}/commits/{self.merged}/pulls?per_page=100': [[self.pull]],
                f'{prefix}/actions/workflows/checks.yml': {'id': 55},
                f'{prefix}/actions/runs/202': self.consumer,
                f'{prefix}/actions/workflows/55/runs?event=pull_request&head_sha={self.head}&per_page=100': [{'workflow_runs': [self.source]}],
                f'{prefix}/actions/runs/101': self.source,
                f'{prefix}/actions/runs/101/attempts/{self.source["run_attempt"]}/jobs?per_page=100': [{'jobs': self.jobs}],
                **{f'{prefix}/actions/runs/101/attempts/{attempt}/jobs?per_page=100': [{'jobs': jobs}]
                   for attempt, jobs in getattr(self, 'earlier_jobs', {}).items()},
                f'{prefix}/actions/runs/101/artifacts?per_page=100': [{'artifacts': [self.artifact]}]}

    def decide(self):
        replies = self.responses()
        def api(path, *, paginate=False):
            self.assertEqual(paginate, '?' in path)
            return copy.deepcopy(replies[path])
        with patch.object(reuse, 'api', side_effect=api, autospec=True), \
                patch.object(reuse, 'download', return_value=copy.deepcopy(self.receipt), autospec=True):
            return reuse.decide(self.current, self.env, root=self.root)

    def rejected(self):
        proof, reason = self.decide()
        self.assertIsNone(proof)
        self.assertTrue(reason)

    def test_original_merge_proof_survives_different_commit_and_stale_pr_base(self):
        self.assertNotEqual(self.tested, self.merged)
        for job in reuse.JOBS:
            with self.subTest(job=job):
                self.select_job(job)
                proof, reason = self.decide()
                self.assertEqual(proof, {'run_id': 101, 'attempt': 1, 'job_id': 13, 'pr': 7})
                self.assertEqual(reason, '')

    def test_python_results_are_bound_to_actual_interpreter_group_and_full_tree(self):
        for state in (self.current, self.receipt):
            state.update(job='python', lane='minimum-1')
            state.pop('host_probe')
        self.artifact['name'] = 'verification-python-minimum-1-1'
        workflow = yaml.safe_load((self.root / reuse.WORKFLOW).read_text())
        steps = workflow['jobs']['python']['steps']
        self.job.update(name='Python tests (minimum, group 1)', steps=[
            {'name': step['name'], 'status': 'completed', 'conclusion': 'success'} for step in steps if 'run' in step])
        self.assertIsNotNone(self.decide()[0])
        for change in ({'lane': 'latest-1'}, {'lane': 'minimum-2'}, {'tree': 'a' * 40}, {'sealed': False}):
            with self.subTest(change=change), patch.dict(self.receipt, change):
                self.rejected()
        with patch.dict(self.receipt['environment'], python_packages='changed'):
            self.rejected()
        with patch.dict(self.job, name='Python tests (latest, group 1)'):
            self.rejected()
        step = next(s for s in self.job['steps'] if s['name'] == 'Run Python test group')
        with patch.dict(step, conclusion='skipped'):
            self.rejected()
        with patch.dict(self.artifact, expired=True):
            self.rejected()

    def test_dashboard_checks_require_original_evidence_on_the_actual_base(self):
        self.git('checkout', '-qb', 'notice')
        path = self.root / 'ai_sandbox_factory/web_ui/src/App.tsx'
        path.parent.mkdir(parents=True)
        path.write_text('dashboard')
        self.commit('Change dashboard')
        head = self.git('rev-parse', 'HEAD').strip()
        self.git('checkout', '-q', 'main')
        self.git('merge', '--no-ff', '-qm', 'Test merge', head)
        commit = self.git('rev-parse', 'HEAD').strip()
        self.env.update(GITHUB_EVENT_NAME='pull_request', GITHUB_REF='refs/pull/8/merge',
                        GITHUB_BASE_REF='main', GITHUB_SHA=commit)
        self.current.update(commit=commit, tree=self.git('rev-parse', 'HEAD^{tree}').strip(),
                            workflow_ref=f'{reuse.REPOSITORY}/{reuse.WORKFLOW}@refs/pull/8/merge')
        self.consumer.update(event='pull_request', head_sha=head)
        for key in reuse.JOBS:
            self.select_job(key)
            self.assertEqual(self.decide()[0]['pr'], 7)
            with patch.dict(self.receipt, reused=True):
                self.rejected()
            with patch.dict(self.receipt, tree=self.current['tree']):
                self.rejected()
            with patch.dict(self.consumer, head_repository={'full_name': 'fork/repo'}):
                self.rejected()
            with patch.dict(self.env, GITHUB_BASE_REF='other'):
                self.rejected()
            with patch.dict(self.artifact, expired=True):
                self.rejected()
        self.env.update(GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/main')
        self.current.update(workflow_ref=f'{reuse.REPOSITORY}/{reuse.WORKFLOW}@refs/heads/main')
        self.consumer.update(event='push', head_sha=commit)
        self.assertEqual(self.decide()[0]['pr'], 7)

    def test_scoped_diff_rejects_mixed_paths_renames_deletions_and_symlinks(self):
        app = self.root / 'ai_sandbox_factory/web_ui/src/App.tsx'
        app.parent.mkdir(parents=True)
        app.write_text('view')
        self.commit('Dashboard')
        self.assertTrue(reuse.dashboard_only(self.root, self.merged, 'HEAD', 'fresh-sandbox'))
        self.assertFalse(reuse.dashboard_only(self.root, self.merged, 'HEAD', 'python'))
        (self.root / 'ai_sandbox_factory/sandbox_tui.py').write_text('terminal')
        self.commit('TUI')
        self.assertFalse(reuse.dashboard_only(self.root, self.merged, 'HEAD', 'released-upgrade'))
        self.assertTrue(reuse.dashboard_only(self.root, self.merged, 'HEAD', 'prebuilt-images'))
        app.unlink()
        app.symlink_to('App')
        self.commit('Link')
        self.assertFalse(reuse.dashboard_only(self.root, self.merged, 'HEAD', 'fresh-sandbox'))
        app.unlink()
        (self.root / 'source.txt').rename(app)
        self.commit('Move runtime source into a dashboard path')
        self.assertFalse(reuse.dashboard_only(self.root, self.merged, 'HEAD', 'fresh-sandbox'))
        app.unlink()
        self.commit('Delete')
        self.assertFalse(reuse.dashboard_only(self.root, self.merged, 'HEAD', 'fresh-sandbox'))

    def test_squash_merge_with_identical_tree_and_head_is_supported(self):
        self.git('checkout', '-qb', 'squashed', self.base)
        self.git('merge', '--squash', self.head)
        self.git('commit', '-qm', 'Squash reviewed change')
        self.current['commit'] = self.git('rev-parse', 'HEAD').strip()
        self.merged = self.current['commit']
        self.consumer['head_sha'] = self.merged
        self.pull['merge_commit_sha'] = self.merged
        self.assertIsNotNone(self.decide()[0])

    def test_source_receipt_cannot_claim_other_tree_commit_or_parent(self):
        for key, value in (('tree', 'd' * 40), ('commit', self.merged), ('raw_commit', self.receipt['raw_commit'] + '\n'),
                           ('image_index', 'changed'), ('mode', 'candidate'), ('run_id', 999), ('run_attempt', 2),
                           ('job', 'prebuilt-images'), ('repository', 'foreign/repo'), ('reused', True), ('format', True),
                           ('sealed', False), ('format', 1), ('host_probe', False),
                           ('workflow_ref', f'{reuse.REPOSITORY}/{reuse.WORKFLOW}@refs/heads/change')):
            with self.subTest(key=key), patch.dict(self.receipt, {key: value}):
                self.rejected()
        raw = self.receipt['raw_commit'].replace('parent ' + self.head, 'parent ' + self.base)
        digest = reuse.command(['git', 'hash-object', '-t', 'commit', '--stdin'], root=self.root, input=raw).strip()
        with patch.dict(self.receipt, {'raw_commit': raw, 'commit': digest}), \
                patch.dict(self.preflight['steps'][0], {'name': 'Verification source ' + digest}):
            self.rejected()

    def test_real_source_change_after_review_invalidates_tree_identity(self):
        (self.root / 'new-input.txt').write_text('New input on main\n')
        self.commit('Main advanced')
        self.merged = self.git('rev-parse', 'HEAD').strip()
        self.env['GITHUB_SHA'] = self.merged
        with patch.object(reuse, 'environment', return_value=copy.deepcopy(self.host)):
            self.current = reuse.snapshot(self.root, 'fresh-sandbox', self.env)
        self.current['host_probe'] = True
        self.consumer['head_sha'] = self.merged
        self.pull['merge_commit_sha'] = self.merged
        self.rejected()

    def test_each_host_input_change_requires_fresh_checks(self):
        for key in self.host:
            if key == 'observations':
                continue
            with self.subTest(key=key), patch.dict(self.receipt['environment'], {key: 'different'}):
                self.rejected()

    def test_cloud_observations_may_differ_but_probe_and_runtime_contract_must_match(self):
        self.receipt['environment']['observations'] = {
            'kernel': '7.0-azure', 'system_packages': ['walinuxagent=1'],
            'user_namespaces': {'user/max_user_namespaces': '58121'}}
        self.assertIsNotNone(self.decide()[0])
        with patch.dict(self.current, {'host_probe': False}):
            proof, reason = self.decide()
        self.assertIsNone(proof)
        self.assertIn('current runner', reason)
        with patch.dict(self.receipt['environment'], {'runtime_packages': ['podman=changed installed']}):
            proof, reason = self.decide()
        self.assertIsNone(proof)
        self.assertIn('runtime_packages: original=', reason)
        self.assertIn('current=', reason)

    def test_browser_dependency_capture_is_scoped_and_rejects_changed_or_repeated_requests(self):
        original_path = os.environ['PATH']
        requests = [['install', '-s', '--no-install-recommends', 'libbrowser1', 'fonts-example'],
                    ['install', '-y', 'libbrowser1'],
                    ['install', '-s', '--no-install-recommends', '--unexpected']]
        for request in requests:
            def run(argv, *, root=reuse.ROOT, input=None, env=None):
                self.assertEqual(argv[1:], ['-m', 'playwright', 'install-deps', '--dry-run', 'chromium', 'firefox'])
                subprocess.run([str(Path(env['PATH'].split(os.pathsep)[0]) / 'apt-get'), *request],
                               env=env, check=True, capture_output=True)
                return 'All system dependencies are installed.\n'
            with self.subTest(request=request), patch.object(reuse, 'command', side_effect=run, autospec=True):
                if request == requests[0]:
                    self.assertEqual(reuse.browser_packages(), ['fonts-example', 'libbrowser1'])
                else:
                    with self.assertRaisesRegex(ValueError, 'dry run'):
                        reuse.browser_packages()
            self.assertEqual(os.environ['PATH'], original_path)
        def repeat(argv, *, root=reuse.ROOT, input=None, env=None):
            wrapper = str(Path(env['PATH'].split(os.pathsep)[0]) / 'apt-get')
            subprocess.run([wrapper, *requests[0]], env=env, check=True, capture_output=True)
            second = subprocess.run([wrapper, *requests[0]], env=env, capture_output=True)
            self.assertNotEqual(second.returncode, 0)
            return 'The simulated client ignored a repeated request failure.\n'
        with patch.object(reuse, 'command', side_effect=repeat, autospec=True):
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                reuse.browser_packages()

    def test_runtime_identity_keeps_enforcement_and_versions_without_host_counters(self):
        profile = self.root / 'seccomp.json'
        profile.write_text('{"defaultAction":"SCMP_ACT_ERRNO"}')
        tool = {'version': 'fixture1', 'package': 'fixture=1', 'path': '/usr/bin/fixture'}
        info = {'version': {'Version': '5'}, 'store': {'graphDriverName': 'overlay', 'graphOptions': {}},
                'host': {'security': {'rootless': True, 'seccompProfilePath': str(profile),
                         'apparmorEnabled': True, 'seccompEnabled': True, 'selinuxEnabled': False, 'capabilities': 'fixture'},
                         'ociRuntime': {**tool, 'name': 'crun'}, 'conmon': tool,
                         'networkBackendInfo': {**tool, 'dns': tool}, 'networkBackend': 'netavark',
                         'cgroupVersion': 'v2', 'cgroupManager': 'systemd', 'cgroupControllers': ['pids', 'memory', 'cpu'],
                         'idMappings': {'uidmap': [{'host_id': 1001, 'size': 1}]}}}
        value = reuse.runtime_identity(info)
        self.assertEqual(value['cgroups']['controllers'], ['cpu', 'memory', 'pids'])
        self.assertEqual(value['id_mappings'], info['host']['idMappings'])
        profile.write_text('{"defaultAction":"SCMP_ACT_ALLOW"}')
        self.assertNotEqual(value['seccomp_profile'], reuse.runtime_identity(info)['seccomp_profile'])
        with patch.dict(info['host']['security'], {'rootless': False}):
            with self.assertRaisesRegex(ValueError, 'rootless'):
                reuse.runtime_identity(info)
        with patch.dict(info['host'], {'networkBackendInfo': {}}):
            with self.assertRaises(KeyError):
                reuse.runtime_identity(info)

    def test_rootless_probe_preserves_readonly_input_and_requires_the_writable_result(self):
        reference = 'docker.io/example/gateway@sha256:' + 'a' * 64
        with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            import build_factory_images
        calls = []
        def execute(argv, *, root=reuse.ROOT, input=None, env=None):
            calls.append(argv)
            if argv[1] != 'run':
                return ''
            self.assertIn('--userns=keep-id', argv)
            self.assertIn('--network=private', argv)
            self.assertIn(reference, argv)
            mounts = [argv[i + 1].split(':') for i, value in enumerate(argv) if value == '--volume']
            self.assertEqual([parts[-1] for parts in mounts], ['ro', 'rw'])
            Path(mounts[1][0], 'result').write_text('captured')
            return ''
        with patch.object(build_factory_images, 'validate_index', return_value={'gateway': reference}, autospec=True), \
                patch.object(reuse, 'command', side_effect=execute, autospec=True), \
                patch.object(reuse.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', ''), autospec=True):
            reuse.host_probe(self.root)
            self.assertEqual(len(calls), 1)
        with patch.object(build_factory_images, 'validate_index', return_value={'gateway': reference}, autospec=True), \
                patch.object(reuse, 'command', return_value='', autospec=True), \
                patch.object(reuse.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', ''), autospec=True):
            with self.assertRaises(FileNotFoundError):
                reuse.host_probe(self.root)

    def test_probe_restores_only_its_own_image_even_after_failed_or_uncertain_pull(self):
        with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            import build_factory_images
        reference = 'docker.io/example/gateway@sha256:' + 'a' * 64
        for present, pull_error, remaining in ((True, False, 0), (False, False, 0), (False, True, 0), (False, True, 1)):
            calls = []
            def execute(argv, *, root=reuse.ROOT, input=None, env=None):
                calls.append(argv)
                if argv[1] == 'rmi':
                    self.assertEqual(argv, ['podman', 'rmi', '--no-prune', reference])
                if argv[1] == 'pull' and pull_error:
                    raise ValueError('pull reply lost')
                return ''
            statuses = [subprocess.CompletedProcess([], 0 if present else 1, '', '')]
            if not present:
                statuses.append(subprocess.CompletedProcess([], remaining, '', ''))
            with self.subTest(present=present, pull_error=pull_error, remaining=remaining), \
                    patch.object(build_factory_images, 'validate_index', return_value={'gateway': reference}, autospec=True), \
                    patch.object(reuse, 'command', side_effect=execute, autospec=True), \
                    patch.object(reuse, '_run_host_probe', autospec=True), \
                    patch.object(reuse.subprocess, 'run', side_effect=statuses, autospec=True):
                if pull_error:
                    with self.assertRaisesRegex(ValueError, 'pull reply lost'):
                        reuse.host_probe(self.root)
                else:
                    reuse.host_probe(self.root)
            self.assertEqual([call[1] for call in calls],
                             [] if present else ['pull', *(['rmi'] if remaining == 0 else [])])
        with patch.object(build_factory_images, 'validate_index', return_value={'gateway': reference}, autospec=True), \
                patch.object(reuse, '_run_host_probe', side_effect=ValueError('probe failed'), autospec=True), \
                patch.object(reuse, 'command', side_effect=[None, ValueError('image removal denied')], autospec=True), \
                patch.object(reuse.subprocess, 'run', side_effect=[subprocess.CompletedProcess([], n, '', '') for n in (1, 0)], autospec=True):
            with self.assertRaisesRegex(reuse.HostProbeCleanupError, 'image removal denied.*original probe error: probe failed'):
                reuse.host_probe(self.root)

    def test_absent_default_inputs_are_ordinary_but_each_explicit_candidate_input_is_not(self):
        env = {key: value for key, value in self.env.items()
               if key not in ('VERIFICATION_SOURCE_REF', 'CANDIDATE_INDEX_FILE')}
        for settings, mode in (({}, 'ordinary'), ({'VERIFICATION_SOURCE_REF': self.head}, 'candidate'),
                               ({'CANDIDATE_INDEX_FILE': '/tmp/candidate/index.json'}, 'candidate'),
                               ({'CANDIDATE_INDEX_FILE': reuse.INDEX}, 'candidate')):
            with self.subTest(settings=settings), patch.object(reuse, 'environment', return_value=self.host):
                value = reuse.snapshot(self.root, 'fresh-sandbox', {**env, **settings})
                self.assertEqual(value['mode'], mode)

    def test_untrusted_run_status_event_workflow_or_repository_is_not_proof(self):
        changes = [('event', 'push'), ('event', 'workflow_dispatch'), ('path', '.github/workflows/maintenance.yml'),
                   ('workflow_id', 99), ('head_sha', self.base), ('repository', {'full_name': 'foreign/repo'}),
                   ('head_repository', {'full_name': 'foreign/repo'}), ('status', 'in_progress')]
        changes.extend(('conclusion', value) for value in ('failure', 'cancelled', 'skipped', 'timed_out', None))
        for key, value in changes:
            with self.subTest(key=key, value=value), patch.dict(self.source, {key: value}):
                self.rejected()

    def test_only_current_direct_main_workflow_may_consume_proof(self):
        for key, value in (('GITHUB_EVENT_NAME', 'pull_request'), ('GITHUB_EVENT_NAME', 'workflow_dispatch'),
                           ('GITHUB_REF', 'refs/heads/change')):
            with self.subTest(key=key, value=value), patch.dict(self.env, {key: value}):
                self.rejected()
        for key, value in (('repository', 'foreign/repo'), ('mode', 'candidate'),
                           ('workflow_ref', f'{reuse.REPOSITORY}/.github/workflows/maintenance.yml@refs/heads/main')):
            with self.subTest(key=key), patch.dict(self.current, {key: value}):
                self.rejected()
        with patch.dict(self.consumer, {'path': '.github/workflows/maintenance.yml'}):
            self.rejected()

    def test_foreign_unmerged_or_ambiguous_pr_association_runs_fresh(self):
        for target, key, value in ((self.pull, 'merged_at', None), (self.pull, 'merge_commit_sha', self.base),
                                    (self.pull['base'], 'ref', 'other'),
                                    (self.pull['head'], 'repo', {'full_name': 'foreign/repo'})):
            with self.subTest(key=key), patch.dict(target, {key: value}):
                self.rejected()
        replies = self.responses()
        replies[next(key for key in replies if '/pulls?' in key)] = [[self.pull, self.pull]]
        with patch.object(reuse, 'api', side_effect=lambda path, **kwargs: copy.deepcopy(replies[path])):
            self.assertIsNone(reuse.decide(self.current, self.env, root=self.root)[0])

    def test_jobs_and_latest_attempt_must_be_complete_successful_and_unique(self):
        for job in self.jobs:
            for key, value in (('status', 'in_progress'), ('conclusion', 'failure'), ('conclusion', 'skipped'),
                               ('run_attempt', 2), ('run_id', 999), ('head_sha', self.base)):
                with self.subTest(job=job['name'], key=key, value=value), patch.dict(job, {key: value}):
                    self.rejected()
        with patch.object(self, 'jobs', [self.preflight, self.aggregate]):
            self.rejected()
        with patch.object(self, 'jobs', [*self.jobs, self.job]):
            self.rejected()

    def test_every_functional_step_must_have_run_even_when_job_is_green(self):
        for key in reuse.JOBS:
            self.select_job(key)
            for step in self.job['steps']:
                if step['name'] == reuse.OPTIONAL_STEP:
                    continue
                with self.subTest(job=key, step=step['name']), patch.dict(step, {'conclusion': 'skipped'}):
                    self.rejected()
        self.preflight['steps'].clear()
        self.rejected()

    def test_missing_expired_or_wrong_attempt_receipt_runs_fresh(self):
        for key, value in (('name', 'verification-fresh-sandbox-0'), ('expired', True),
                           ('workflow_run', {'id': 999, 'head_sha': self.head}),
                           ('workflow_run', {'id': 101, 'head_sha': self.base})):
            with self.subTest(key=key), patch.dict(self.artifact, {key: value}):
                self.rejected()

    def test_source_rerun_starting_during_validation_invalidates_proof(self):
        replies = self.responses()
        reads = []
        def api(path, *, paginate=False):
            value = copy.deepcopy(replies[path])
            if path.endswith('/runs/101'):
                reads.append(path)
                if len(reads) > 1:
                    value.update(run_attempt=2, status='in_progress', conclusion=None)
            return value
        with patch.object(reuse, 'api', side_effect=api, autospec=True), \
                patch.object(reuse, 'download', return_value=self.receipt, autospec=True):
            proof, reason = reuse.decide(self.current, self.env, root=self.root)
        self.assertIsNone(proof)
        self.assertIn('changed attempt or outcome', reason)

    def test_newer_failed_run_cannot_be_hidden_by_an_older_green_run(self):
        replies = self.responses()
        newer = {**self.source, 'id': 303, 'run_number': 2, 'conclusion': 'failure'}
        listing = next(key for key in replies if '/runs?event=' in key)
        replies[listing] = [{'workflow_runs': [self.source]}, {'workflow_runs': [newer]}]
        replies[f'repos/{reuse.REPOSITORY}/actions/runs/303'] = newer
        with patch.object(reuse, 'api', side_effect=lambda path, **kwargs: copy.deepcopy(replies[path])):
            proof, reason = reuse.decide(self.current, self.env, root=self.root)
        self.assertIsNone(proof)
        self.assertIn('Latest PR run 303', reason)

    def test_new_run_starting_during_validation_invalidates_proof(self):
        replies = self.responses()
        reads = []
        def api(path, *, paginate=False):
            value = copy.deepcopy(replies[path])
            if '/runs?event=' in path:
                reads.append(path)
                if len(reads) > 1:
                    value[0]['workflow_runs'].append({**self.source, 'id': 303, 'run_number': 2})
            return value
        with patch.object(reuse, 'api', side_effect=api, autospec=True), \
                patch.object(reuse, 'download', return_value=self.receipt, autospec=True):
            proof, reason = reuse.decide(self.current, self.env, root=self.root)
        self.assertIsNone(proof)
        self.assertIn('newer PR run appeared', reason)

    def test_final_run_catalog_cannot_hide_an_attempt_started_after_metadata_read(self):
        replies = self.responses()
        reads = []
        def api(path, *, paginate=False):
            value = copy.deepcopy(replies[path])
            if '/runs?event=' in path:
                reads.append(path)
                if len(reads) > 1:
                    value[0]['workflow_runs'][0].update(run_attempt=2, status='in_progress', conclusion=None)
            return value
        with patch.object(reuse, 'api', side_effect=api, autospec=True), \
                patch.object(reuse, 'download', return_value=self.receipt, autospec=True):
            proof, reason = reuse.decide(self.current, self.env, root=self.root)
        self.assertIsNone(proof)
        self.assertIn('newer PR run appeared', reason)

    def test_complete_second_attempt_can_supply_original_verification(self):
        self.source['run_attempt'] = self.receipt['run_attempt'] = 2
        self.artifact['name'] = 'verification-fresh-sandbox-2'
        for job in self.jobs:
            job['run_attempt'] = 2
        self.assertEqual(self.decide()[0]['attempt'], 2)

    def partial_retry(self, count=2):
        self.earlier_jobs = {}
        for job in (self.preflight, self.job):
            job.update(runner_id=71, started_at='2026-12-01T01:02:03Z', completed_at='2026-12-01T01:24:00Z')
        for attempt in range(1, count):
            self.earlier_jobs[attempt] = copy.deepcopy(self.jobs)
            self.earlier_jobs[attempt][1]['conclusion'] = 'failure'
            for job in self.jobs:
                job.update(id=job['id'] + 100, run_attempt=attempt + 1)
        self.source['run_attempt'] = count

    def test_failed_only_retry_reports_the_original_successful_execution(self):
        for key in reuse.JOBS:
            with self.subTest(key=key):
                self.select_job(key)
                self.partial_retry(3)
                proof, reason = self.decide()
                self.assertEqual(proof, {'run_id': 101, 'attempt': 1, 'job_id': 13, 'pr': 7}, reason)

    def test_retry_requires_continuous_success_and_identical_execution_records(self):
        self.partial_retry(3)
        for job in (self.preflight, self.job, self.earlier_jobs[2][2], self.earlier_jobs[1][0]):
            for field, value in [('runner_id', 72), ('started_at', ''), ('completed_at', 'later'),
                                 ('steps', []), ('conclusion', 'failure'), ('head_sha', self.base)]:
                with self.subTest(job=job['id'], field=field), patch.dict(job, {field: value}):
                    self.rejected()
        with patch.dict(self.earlier_jobs, {2: []}):
            self.rejected()
        with patch.dict(self.aggregate, conclusion='failure'):
            self.rejected()
        with patch.dict(self.receipt, run_attempt=2):
            self.rejected()
        with patch.dict(self.artifact, expired=True):
            self.rejected()

    def test_retry_never_looks_past_a_newer_expired_or_duplicate_receipt(self):
        self.partial_retry()
        for extra in (dict(self.artifact, name='verification-fresh-sandbox-2', expired=True),
                      dict(self.artifact, expired=True)):
            replies = self.responses()
            artifact_key = next(key for key in replies if '/artifacts?' in key)
            replies[artifact_key][0]['artifacts'].append(extra)
            with self.subTest(artifact=extra), patch.object(self, 'responses', return_value=replies):
                self.rejected()

    def test_original_receipt_is_sealed_only_while_source_and_host_remain_unchanged(self):
        original = {**copy.deepcopy(self.receipt), 'sealed': False}
        path = self.root / 'original.json'
        reuse.write_receipt(path, original)
        pr_env = {**self.env, 'GITHUB_EVENT_NAME': 'pull_request'}
        reuse.seal(path, original, pr_env)
        self.assertIs(json.loads(path.read_text())['sealed'], True)
        with patch.dict(original['environment'], {'python': 'different'}):
            with self.assertRaisesRegex(ValueError, 'inputs changed'):
                reuse.seal(path, original, pr_env)
        with self.assertRaisesRegex(ValueError, 'Only an original'):
            reuse.seal(path, original, self.env)
        (self.root / 'source.txt').write_text('Uncommitted source\n')
        with patch.object(reuse, 'environment', return_value=self.host):
            with self.assertRaisesRegex(ValueError, 'Tracked source differs'):
                reuse.snapshot(self.root, 'fresh-sandbox', self.env)

    def test_environment_fingerprint_includes_backend_and_excludes_literal_urls(self):
        browser = self.root / 'browsers'
        browser.mkdir()
        (browser / 'chromium-1').mkdir()
        (browser / 'firefox-1').mkdir()
        env = {**self.host['runner'], 'GITHUB_JOB': 'fresh-sandbox', 'PLAYWRIGHT_BROWSERS_PATH': str(browser)}
        policy = self.root / 'policy' / 'user' / 'max_user_namespaces'
        policy.parent.mkdir(parents=True)
        policy.write_text('55554')
        def measured(version):
            def command(argv, *, root=reuse.ROOT, input=None, env=None):
                if 'freeze' in argv:
                    return f'setuptools=={version}\ndirect @ https://user:synthetic-secret@example.test/a\n'
                if argv[0] == 'dpkg-query':
                    return 'z=2 installed\na=1 installed\n' if len(argv) > 4 else 'z=2\na=1\n'
                if argv[0] == 'podman':
                    return '{}'
                return 'fixture\n'
            with patch.object(reuse, 'command', side_effect=command, autospec=True), \
                    patch.object(reuse, 'browser_packages', return_value=['libbrowser']) as browser_query, \
                    patch.object(reuse, 'runtime_identity', return_value={'rootless': True}):
                result = reuse.environment(env, policy_root=self.root / 'policy')
                if env.get('GITHUB_JOB') in ('fresh-sandbox', 'released-upgrade'):
                    browser_query.assert_called_once_with()
                else:
                    browser_query.assert_not_called()
                return result
        first, second = measured('80.0'), measured('81.0')
        self.assertNotEqual(first['python_packages'], second['python_packages'])
        self.assertEqual(first['browsers'], ['chromium-1', 'firefox-1'])
        self.assertEqual(first['observations']['system_packages'], ['a=1', 'z=2'])
        self.assertNotIn('synthetic-secret', json.dumps(first))
        env['GITHUB_JOB'] = 'released-upgrade'
        self.assertEqual(measured('80.0')['browsers'], first['browsers'])
        env['GITHUB_JOB'] = 'prebuilt-images'
        self.assertEqual(measured('80.0')['browsers'], [])
        env['GITHUB_JOB'] = 'fresh-sandbox'
        (browser / 'firefox-1').rmdir()
        with self.assertRaisesRegex(ValueError, 'Chromium and Firefox'):
            measured('80.0')
        with self.assertRaisesRegex(ValueError, 'runner image identity'):
            reuse.environment({})

    def test_archive_hash_and_single_json_file_are_required(self):
        for filenames, correct_digest in ((['receipt.json'], True), (['receipt.json'], False),
                                          (['../receipt.json'], True), (['receipt.json', 'execute.sh'], True)):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, 'w') as archive:
                for name in filenames:
                    archive.writestr(name, json.dumps(self.receipt))
            content = buffer.getvalue()
            artifact = {'id': 14, 'size_in_bytes': len(content),
                        'digest': 'sha256:' + (sha256(content).hexdigest() if correct_digest else '0' * 64)}
            response = subprocess.CompletedProcess([], 0, content, b'')
            with self.subTest(filenames=filenames, digest=correct_digest), \
                    patch.object(reuse, 'receipt_limit', return_value=1024 * 1024), \
                    patch.object(reuse.subprocess, 'run', return_value=response) as run:
                if filenames == ['receipt.json'] and correct_digest:
                    self.assertEqual(reuse.download(artifact), self.receipt)
                else:
                    with self.assertRaises((ValueError, zipfile.BadZipFile)):
                        reuse.download(artifact)
                self.assertIn('--allow-escape-sequences', run.call_args.args[0])

    def test_optional_proof_resource_guard_rejects_oversized_download_and_expansion(self):
        with patch.object(reuse, 'receipt_limit', return_value=4096), \
                patch.object(reuse.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'proof parsing budget'):
                reuse.download({'id': 14, 'size_in_bytes': 4097})
            run.assert_not_called()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('receipt.json', 'x' * 8192)
        content = buffer.getvalue()
        artifact = {'id': 14, 'size_in_bytes': len(content), 'digest': 'sha256:' + sha256(content).hexdigest()}
        self.assertLess(len(content), 4096)
        with patch.object(reuse, 'receipt_limit', return_value=4096), \
                patch.object(reuse.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, content, b'')):
            with self.assertRaisesRegex(ValueError, 'Expanded verification receipt'):
                reuse.download(artifact)

    def test_actual_cli_uses_api_attempt_proof_and_preserves_error_fallback(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('receipt.json', json.dumps(self.receipt))
        data = buffer.getvalue()
        self.artifact['digest'] = 'sha256:' + sha256(data).hexdigest()
        self.artifact['size_in_bytes'] = len(data)
        (self.root / 'receipt.zip').write_bytes(data)
        (self.root / 'api.json').write_text(json.dumps(self.responses()))
        (self.root / 'host.json').write_text(json.dumps(self.host))
        commands = self.root / 'commands'
        commands.mkdir()
        gh = commands / 'gh'
        gh.write_text('#!' + sys.executable + '\n' + '''import json,os,sys
from pathlib import Path
root=Path(os.environ['FAKE_GITHUB_ROOT'])
endpoint=next(value for value in sys.argv if value.startswith('repos/'))
if (root/'api-error').exists():
    print('HTTP 403: verification metadata denied '+os.environ.get('GITHUB_TOKEN',''),file=sys.stderr);raise SystemExit(1)
if endpoint.endswith('/zip'):sys.stdout.buffer.write((root/'receipt.zip').read_bytes())
else:print(json.dumps(json.loads((root/'api.json').read_text())[endpoint]))
''')
        gh.chmod(0o700)
        wrapper = self.root / 'invoke.py'
        wrapper.write_text('''import json,os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import verification_reuse as reuse
reuse.ROOT=Path(os.environ['FAKE_GITHUB_ROOT'])
reuse.environment=lambda environ:json.loads((reuse.ROOT/'host.json').read_text())
reuse.receipt_limit=lambda:1024*1024
def probe(root):
    if (root/'cleanup-error').exists():raise reuse.HostProbeCleanupError('probe-owned cache restoration denied')
    if (root/'probe-error').exists():raise ValueError('rootless fixture probe denied')
reuse.host_probe=probe
raise SystemExit(reuse.main(['--job','fresh-sandbox','--receipt',str(reuse.ROOT/'current-receipt.json'),*sys.argv[2:]]))
''')
        env = {**os.environ, **self.env, 'FAKE_GITHUB_ROOT': str(self.root),
               'GITHUB_TOKEN': 'synthetic-verifier-token',
               'PATH': str(commands) + os.pathsep + os.environ['PATH'],
               'GITHUB_OUTPUT': str(self.root / 'output'), 'GITHUB_STEP_SUMMARY': str(self.root / 'summary')}
        command = [sys.executable, str(wrapper), str(SCRIPTS)]
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'output').read_text(), 'reused=true\n')
        self.assertIn('reused original PR #7', result.stdout)
        self.assertIn('/actions/runs/101/job/13', (self.root / 'summary').read_text())
        self.assertIn('attempt 1', (self.root / 'summary').read_text())
        self.assertFalse((self.root / 'current-receipt.json').exists(), 'Reused main run minted an original receipt')
        (self.root / 'api-error').touch()
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / 'output').read_text().endswith('reused=false\n'))
        self.assertIn('HTTP 403', result.stdout)
        self.assertNotIn(env['GITHUB_TOKEN'], result.stdout)
        self.assertNotIn(env['GITHUB_TOKEN'], (self.root / 'summary').read_text())
        self.assertNotIn(env['GITHUB_TOKEN'], (self.root / 'inputs.json').read_text())
        self.assertIn('HTTP 403', (self.root / 'inputs.json').read_text())
        # The producer path uses absent ordinary inputs, writes unsealed proof,
        # and only seals it after the independently checked functional steps.
        self.git('checkout', '-q', '--detach', self.tested)
        env.update(GITHUB_EVENT_NAME='pull_request', GITHUB_REF='refs/pull/7/merge', GITHUB_SHA=self.tested,
                   GITHUB_WORKFLOW_REF=f'{reuse.REPOSITORY}/{reuse.WORKFLOW}@refs/pull/7/merge', GITHUB_RUN_ID='101')
        env.pop('VERIFICATION_SOURCE_REF', None)
        env.pop('CANDIDATE_INDEX_FILE', None)
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = self.root / 'current-receipt.json'
        self.assertEqual(json.loads(receipt.read_text())['mode'], 'ordinary')
        self.assertIs(json.loads(receipt.read_text())['sealed'], False)
        result = subprocess.run([*command, '--seal'], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIs(json.loads(receipt.read_text())['sealed'], True)
        env['CANDIDATE_INDEX_FILE'] = '/tmp/candidate/index.json'
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(receipt.exists(), 'Candidate mode left an original ordinary PR receipt')
        env.pop('CANDIDATE_INDEX_FILE')
        (self.root / 'probe-error').touch()
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('rootless fixture probe denied', result.stdout)
        self.assertFalse(receipt.exists())
        self.assertNotIn('host_probe', json.loads((self.root / 'inputs.json').read_text()))
        self.assertIn('rootless fixture probe denied', json.loads((self.root / 'inputs.json').read_text())['error'])
        (self.root / 'cleanup-error').touch()
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('cache restoration denied', result.stdout)
        self.assertFalse(receipt.exists())

    def test_integration_resolver_uses_the_same_recent_merge_parents(self):
        script = SCRIPTS / 'integration_pip.sh'
        jobs = yaml.safe_load((ROOT / reuse.WORKFLOW).read_text())['jobs']
        self.assertEqual({key for key, job in jobs.items() for step in job.get('steps', [])
                          if 'source scripts/integration_pip.sh' in step.get('run', '')}, set(reuse.JOBS))

        def cutoff(commit, event, candidate=''):
            self.git('checkout', '-q', '--detach', commit)
            env = dict(os.environ, GITHUB_EVENT_NAME=event, CANDIDATE_INDEX_FILE=candidate)
            env.pop('PIP_UPLOADED_PRIOR_TO', None)
            return subprocess.check_output(
                ['bash', '-eu', '-c', 'source "$1"; printf %s "${PIP_UPLOADED_PRIOR_TO:-}"', 'test', str(script)],
                cwd=self.root, env=env, text=True)

        original = cutoff(self.tested, 'pull_request')
        self.assertEqual(original, self.git('show', '-s', '--format=%cI', self.head).strip())
        self.assertEqual(original, cutoff(self.merged, 'push'))
        self.assertEqual(cutoff(self.merged, 'workflow_dispatch'), '')
        self.assertEqual(cutoff(self.merged, 'push', '/candidate'), '')
        self.assertEqual(cutoff(self.head, 'push'), '')

        def dated_commit(date, *parents):
            cmd = ['git', 'commit-tree', 'HEAD^{tree}', '-m', 'timestamp fixture']
            for parent in parents:
                cmd.extend(['-p', parent])
            return subprocess.check_output(cmd, cwd=self.root, text=True,
                                           env=dict(os.environ, GIT_COMMITTER_DATE=date)).strip()

        old = dated_commit('2020-01-01T00:00:00Z')
        stale = dated_commit('2020-01-02T00:00:00Z')
        future = dated_commit('2099-01-01T00:00:00Z')
        for left, right in ((old, stale), (self.head, future)):
            self.assertEqual(cutoff(dated_commit('2020-02-01T00:00:00Z', left, right), 'push'), '')

    def test_workflow_keeps_live_gates_and_only_gates_original_entry_steps(self):
        workflow = yaml.safe_load((ROOT / reuse.WORKFLOW).read_text())
        jobs = workflow['jobs']
        source_step = next(step for step in jobs['release-preflight']['steps'] if step.get('name', '').startswith('Verification source'))
        self.assertEqual(source_step['if'], "inputs.ref == ''")
        for key in reuse.JOBS:
            steps = jobs[key]['steps']
            verify = next(step for step in steps if step.get('id') == 'verification')
            self.assertEqual(verify['env']['GITHUB_TOKEN'], '${{ github.token }}')
            setup = next(step for step in steps if step.get('name') in ('Install browser test prerequisites', 'Install image test prerequisites'))
            self.assertIn('build-system', setup['run'])
            self.assertIn('--no-build-isolation', setup['run'])
            self.assertLess(steps.index(setup), steps.index(verify))
            upload = next(step for step in steps if str(step.get('with', {}).get('name', '')).startswith('verification-') and not str(step.get('with', {}).get('name', '')).startswith('verification-inputs-'))
            self.assertIn('success()', upload['if'])
            self.assertIn("github.event_name == 'pull_request'", upload['if'])
            self.assertIn('github.run_attempt', upload['with']['name'])
            self.assertEqual(upload['with']['if-no-files-found'], 'warn')
            self.assertIs(upload['continue-on-error'], True)
            diagnostics = next(step for step in steps if step.get('name') == 'Retain verification input diagnostics')
            self.assertIs(diagnostics['continue-on-error'], True)
            self.assertEqual(diagnostics['if'], 'always()')
            self.assertEqual(verify['env']['VERIFICATION_SOURCE_REF'], '${{ inputs.ref }}')
            self.assertTrue(all(step.get('name') for step in steps if 'run' in step))
            seal = next(step for step in steps if step.get('name') == 'Seal original PR verification')
            self.assertIn('success()', seal['if'])
            self.assertIn("github.event_name == 'pull_request'", seal['if'])
            self.assertIn('--seal', seal['run'])
            self.assertIn(f'needs.{key}.result', jobs['test']['steps'][0]['run'])
            self.assertNotIn('skipped', jobs['test']['steps'][0]['run'])
        fresh = jobs['fresh-sandbox']['steps']
        launch, = [s for s in fresh if 'tests/browser_manager_startup.py' in s.get('run', '')]
        self.assertNotIn('if', launch)
        self.assertIn('factory-installed', launch['run'])
        self.assertLess(fresh.index(launch), next(i for i, step in enumerate(fresh) if step.get('id') == 'verification'))
        controlled = [step for step in fresh if step.get('name') == 'Check toolbar editor navigation in Chromium and Firefox' or step.get('id') == 'fresh']
        self.assertEqual(len(controlled), 2)
        for step in controlled:
            self.assertEqual(step['if'], "steps.verification.outputs.reused != 'true'")
        for step in fresh[fresh.index(controlled[-1]) + 1:]:
            if 'run' in step and step.get('name') != 'Seal original PR verification':
                self.assertIn("steps.fresh.outcome == 'success'", step['if'])
        prebuilt = jobs['prebuilt-images']['steps']
        controlled = [step for step in prebuilt if 'verification.outputs.reused' in step.get('if', '') and 'run' in step]
        self.assertEqual([step['name'] for step in controlled], [
            'Require prebuilt acquisition, pull cancellation, and profile recovery', 'Seal original PR verification'])
        images, seal = controlled
        self.assertIn('--seal', seal['run'])
        self.assertIn('tests/prebuilt_images_integration.py', images['run'])
        self.assertIn('--profiles', images['run'])
        self.assertNotIn('continue-on-error', images)
        python = jobs['python']['steps']
        group = next(step for step in python if '--shard' in step.get('run', ''))
        self.assertEqual(group['if'], "steps.verification.outputs.reused != 'true'")
        self.assertIn('matrix.runtime', jobs['python']['env']['PYTHON_LANE'])
        self.assertIn('matrix.group', jobs['python']['env']['PYTHON_LANE'])
        for key in (*reuse.JOBS, 'python'):
            seal = next(step for step in jobs[key]['steps'] if step.get('name') == 'Seal original PR verification')
            self.assertIn("steps.verification.outputs.reused != 'true'", seal['if'])
        for key in ('package', 'published-plan', 'published-native', 'published-helpers', 'release'):
            self.assertNotIn('verification.outputs', json.dumps(jobs[key]), key)

    def test_upgrade_always_runs_and_only_verified_independent_checks_can_move_off_the_main_path(self):
        jobs = yaml.safe_load((ROOT / reuse.WORKFLOW).read_text())['jobs']
        steps = jobs['released-upgrade']['steps']
        upgrade, = [s for s in steps if '--previous-image' in s.get('run', '')]
        self.assertNotIn('if', upgrade)
        self.assertNotIn('continue-on-error', upgrade)
        verify = next(s for s in steps if s.get('id') == 'verification')
        seal = next(s for s in steps if s.get('name') == 'Seal original PR verification')
        self.assertIn('--job released-upgrade', verify['run'])
        self.assertIn('--job released-upgrade', seal['run'])
        self.assertTrue(any('playwright install --with-deps chromium firefox' in s.get('run', '')
                            for s in steps[:steps.index(verify)]))
        self.assertTrue(any('check_model_gateway' in s.get('run', '') for s in steps[:steps.index(verify)]))
        self.select_job('released-upgrade')
        for fixture in ('cli_lifecycle_integration.py', 'settings_requests_lifecycle.py',
                        'sandbox_jobs_integration.py', 'service_data_integration.py',
                        'profile_commit_integration.py', 'browser_editor_updates.py'):
            with self.subTest(fixture=fixture):
                owner, = [key for key, job in jobs.items() for s in job.get('steps', [])
                          if fixture in s.get('run', '')]
                self.assertEqual(owner, 'released-upgrade')
                step = next(s for s in steps if fixture in s.get('run', ''))
                self.assertIn(' | tee /tmp/factory-lifecycle/', step['run'])
                self.assertLess(steps.index(verify), steps.index(step))
                self.assertLess(steps.index(step), steps.index(seal))
                self.assertEqual(step['if'], "steps.verification.outputs.reused != 'true'")
                self.assertNotIn('continue-on-error', step)
                self.assertEqual(step['shell'], 'bash')
                subprocess.run(['bash', '-n'], input=step['run'], text=True, check=True)
                original = next(s for s in self.job['steps'] if s['name'] == step['name'])
                for outcome in ('skipped', 'failure'):
                    original['conclusion'] = outcome
                    self.rejected()
                original['conclusion'] = 'success'
                self.assertIsNotNone(self.decide()[0])

    def test_reusable_checks_permissions_do_not_exceed_maintenance_caller(self):
        checks = yaml.safe_load((ROOT / reuse.WORKFLOW).read_text())
        maintenance = yaml.safe_load((ROOT / '.github/workflows/maintenance.yml').read_text())
        caller = maintenance['jobs']['verify']['permissions']
        rank = {'none': 0, 'read': 1, 'write': 2}
        for name, job in checks['jobs'].items():
            for permission, level in job.get('permissions', checks['permissions']).items():
                with self.subTest(job=name, permission=permission):
                    self.assertLessEqual(rank[level], rank[caller.get(permission, 'none')])


if __name__ == '__main__':
    unittest.main()

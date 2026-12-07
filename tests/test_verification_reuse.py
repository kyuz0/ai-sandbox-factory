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
                     'system_packages': ['podman=5', 'socat=1'], 'pasta': 'pasta fixture',
                     'browsers': ['chromium-1254', 'firefox-1550'], 'kernel': 'fixture-kernel',
                     'user_namespaces': {'kernel/unprivileged_userns_clone': '1'}}
        self.env = {'GITHUB_REPOSITORY': reuse.REPOSITORY, 'GITHUB_JOB': 'fresh-sandbox',
                    'GITHUB_RUN_ID': '101', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': self.tested,
                    'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_REF': 'refs/pull/7/merge',
                    'GITHUB_WORKFLOW_REF': f'{reuse.REPOSITORY}/{reuse.WORKFLOW}@refs/pull/7/merge',
                    'VERIFICATION_SOURCE_REF': '', 'CANDIDATE_INDEX_FILE': ''}
        with patch.object(reuse, 'environment', return_value=copy.deepcopy(self.host)):
            self.receipt = reuse.snapshot(self.root, 'fresh-sandbox', self.env)
        self.receipt['sealed'] = True
        self.git('checkout', '-q', 'main')
        self.git('merge', '--no-ff', '-qm', 'Reviewed merge', self.head)
        self.merged = self.git('rev-parse', 'HEAD').strip()
        self.env.update(GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/main', GITHUB_SHA=self.merged,
                        GITHUB_WORKFLOW_REF=f'{reuse.REPOSITORY}/{reuse.WORKFLOW}@refs/heads/main', GITHUB_RUN_ID='202')
        with patch.object(reuse, 'environment', return_value=copy.deepcopy(self.host)):
            self.current = reuse.snapshot(self.root, 'fresh-sandbox', self.env)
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
                           ('sealed', False),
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
        self.consumer['head_sha'] = self.merged
        self.pull['merge_commit_sha'] = self.merged
        self.rejected()

    def test_each_host_input_change_requires_fresh_checks(self):
        for key in self.host:
            with self.subTest(key=key), patch.dict(self.receipt['environment'], {key: 'different'}):
                self.rejected()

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
        env = {**self.host['runner'], 'PLAYWRIGHT_BROWSERS_PATH': str(browser)}
        def measured(version):
            def command(argv, *, root=reuse.ROOT, input=None):
                if 'freeze' in argv:
                    return f'setuptools=={version}\ndirect @ https://user:synthetic-secret@example.test/a\n'
                if argv[0] == 'dpkg-query':
                    return 'z=2\na=1\n'
                return 'fixture\n'
            with patch.object(reuse, 'command', side_effect=command, autospec=True):
                return reuse.environment(env)
        first, second = measured('80.0'), measured('81.0')
        self.assertNotEqual(first['python_packages'], second['python_packages'])
        self.assertEqual(first['browsers'], ['chromium-1'])
        self.assertEqual(first['system_packages'], ['a=1', 'z=2'])
        self.assertNotIn('synthetic-secret', json.dumps(first))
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
            upload = next(step for step in steps if str(step.get('with', {}).get('name', '')).startswith('verification-'))
            self.assertIn('success()', upload['if'])
            self.assertIn("github.event_name == 'pull_request'", upload['if'])
            self.assertIn('github.run_attempt', upload['with']['name'])
            self.assertEqual(upload['with']['if-no-files-found'], 'warn')
            self.assertEqual(verify['env']['VERIFICATION_SOURCE_REF'], '${{ inputs.ref }}')
            self.assertTrue(all(step.get('name') for step in steps if 'run' in step))
            seal = next(step for step in steps if step.get('name') == 'Seal original PR verification')
            self.assertIn('success()', seal['if'])
            self.assertIn("github.event_name == 'pull_request'", seal['if'])
            self.assertIn('--seal', seal['run'])
            self.assertIn(f'needs.{key}.result', jobs['test']['steps'][0]['run'])
            self.assertNotIn('skipped', jobs['test']['steps'][0]['run'])
        fresh = jobs['fresh-sandbox']['steps']
        controlled = [step for step in fresh if step.get('name') == 'Check toolbar editor navigation in Chromium and Firefox' or step.get('id') == 'fresh']
        self.assertEqual(len(controlled), 2)
        for step in controlled:
            self.assertEqual(step['if'], "steps.verification.outputs.reused != 'true'")
        for step in fresh[fresh.index(controlled[-1]) + 1:]:
            if 'run' in step and step.get('name') != 'Seal original PR verification':
                self.assertIn("steps.fresh.outcome == 'success'", step['if'])
        prebuilt = jobs['prebuilt-images']['steps']
        controlled = [step for step in prebuilt if 'verification.outputs.reused' in step.get('if', '') and 'run' in step]
        self.assertEqual([step['name'] for step in controlled], ['Require prebuilt acquisition, pull cancellation, and profile recovery'])
        for key in ('python', 'package', 'released-upgrade', 'published-plan', 'published-native', 'published-helpers', 'release'):
            self.assertNotIn('verification.outputs', json.dumps(jobs[key]), key)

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

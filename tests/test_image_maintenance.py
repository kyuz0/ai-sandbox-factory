"""Weekly updates may be promoted only from the exact verified candidate commit."""
from datetime import datetime, timezone, timedelta
import base64
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import yaml

REAL_RUN=subprocess.run
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import image_maintenance as maintenance
import build_factory_images as publisher

SHA='a'*40
OTHER='b'*40
OLD='c'*40
STAGING=maintenance.BRANCH+'-staging-123-1'
RUN='https://github.com/kyuz0/ai-sandbox-factory/actions/runs/123'


class MaintenanceCLI(unittest.TestCase):
    def test_verification_link_names_the_actual_run_attempt(self):
        environment = {'GITHUB_SERVER_URL': 'https://github.com',
                       'GITHUB_REPOSITORY': maintenance.REPOSITORY, 'GITHUB_RUN_ID': '123'}
        for attempt in ('1', '2'):
            with self.subTest(attempt=attempt), patch.dict(os.environ, dict(environment, GITHUB_RUN_ATTEMPT=attempt)), \
                    patch.object(sys, 'argv', ['image_maintenance.py', 'pr', '--sha', SHA, '--branch', STAGING]), \
                    patch.object(maintenance, 'pull_request') as publish:
                maintenance.main()
                publish.assert_called_once_with(SHA, STAGING, RUN + '/attempts/' + attempt)

    def test_review_branch_preserves_unmerged_manual_work_and_accepts_merged_work(self):
        bot = '41898282+github-actions[bot]@users.noreply.github.com'
        for authors, accepted in [('', True), (bot, True), ('maintainer@example.invalid', False),
                                   (bot + '\nmaintainer@example.invalid', False)]:
            with self.subTest(authors=authors), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / '.github').mkdir()
                report = root / 'updates.json'
                report.write_text('{}')
                def git(*args, **kwargs):
                    if args[:2] == ('git', 'rev-parse'):
                        return SHA
                    if args[:2] == ('git', 'ls-remote'):
                        return OLD + '\trefs/heads/' + maintenance.BRANCH
                    if args[:2] == ('git', 'log'):
                        self.assertEqual(args[-1], SHA + '..FETCH_HEAD')
                        return authors
                    return ''
                with patch.object(maintenance, 'ROOT', root), patch.object(maintenance, 'command', side_effect=git), \
                        patch.object(maintenance, 'git_author'), patch.dict(os.environ, {'GITHUB_RUN_ID': '123'}):
                    if accepted:
                        maintenance.prepare(report)
                        saved = json.loads((root / maintenance.REPORT).read_text())
                        self.assertEqual(saved['review_head'], OLD)
                    else:
                        with self.assertRaisesRegex(ValueError, 'maintainer commit'):
                            maintenance.prepare(report)


class Promotion(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(maintenance,'ROOT',self.root))
        report=self.root/maintenance.REPORT;report.parent.mkdir()
        report.write_text(json.dumps({'base_commit':OTHER,'review_head':OLD,'components':{'pi':{'current':'1.0.0','available':'1.1.0','changed':True,'status':'updated'}}}))
        self.api=self.enterContext(patch.object(maintenance,'api',return_value=[]))
        self.command=self.enterContext(patch.object(maintenance,'command',side_effect=lambda *args,**kwargs:
            SHA if args[1]=='rev-parse' else (OTHER if args[-1]=='refs/heads/main' else SHA)+'\trefs/heads/'+STAGING))
        self.diff=self.enterContext(patch.object(maintenance.subprocess,'run',side_effect=lambda args, **kwargs:
            subprocess.CompletedProcess(args, 1 if args[:3] == ['git', 'merge-base', '--is-ancestor'] else 0, '', '')))
        self.verified=self.enterContext(patch.object(maintenance,'verified_head',return_value=True))
        self.enterContext(patch.dict(os.environ,{'FACTORY_AUTOMATED_PRS':''}))
        self.enterContext(patch.dict(os.environ,{},clear=False))

    def test_a_new_commit_after_verification_prevents_status_and_pr_creation(self):
        self.command.side_effect=[SHA,OTHER+'\trefs/heads/'+maintenance.BRANCH]
        with self.assertRaisesRegex(ValueError,'changed during testing'):
            maintenance.pull_request(SHA,STAGING,RUN)
        self.api.assert_not_called()

    def test_a_wrong_checkout_cannot_claim_the_tested_status(self):
        self.command.return_value=OTHER;self.command.side_effect=None
        with self.assertRaisesRegex(ValueError,'does not match'):
            maintenance.pull_request(SHA,STAGING,RUN)
        self.api.assert_not_called()

    def test_default_mode_provides_verified_branch_without_requesting_broader_permissions(self):
        maintenance.pull_request(SHA,STAGING,RUN)
        self.assertEqual(len(self.api.call_args_list),1)
        method,path,data=self.api.call_args.args
        self.assertEqual((method,path),('POST',f'repos/{maintenance.REPOSITORY}/statuses/{SHA}'))
        self.assertEqual(data['context'],'maintenance/verified')

    def test_approved_pr_mode_sets_status_on_exact_commit_and_opens_one_pr(self):
        with patch.dict(os.environ,{'FACTORY_AUTOMATED_PRS':'true'}):
            maintenance.pull_request(SHA,STAGING,RUN)
        self.assertEqual(self.api.call_args.args[:2],('POST',f'repos/{maintenance.REPOSITORY}/pulls'))
        self.assertEqual(self.api.call_args.args[2]['head'],maintenance.BRANCH)
        self.assertEqual(self.api.call_args.args[2]['base'],'main')
        self.assertIn('1.1.0',self.api.call_args.args[2]['body'])
        self.assertNotIn('/merge',str(self.api.call_args_list))

    def test_partial_update_remains_incomplete_after_verified_safe_subset(self):
        report=self.root/maintenance.REPORT
        report.write_text(json.dumps({'base_commit':OTHER,'review_head':OLD,'components':{'agy':{'status':'failed','error':'Upstream HTTP 503','changed':False}}}))
        with self.assertRaisesRegex(ValueError,'Dependency update is incomplete.*HTTP 503'):
            maintenance.pull_request(SHA,STAGING,RUN)
        self.api.assert_not_called()
        self.assertFalse(any(call.args[:2] == ('git', 'push') for call in self.command.call_args_list))

    def test_existing_verified_branch_moves_only_with_its_original_lease(self):
        maintenance.pull_request(SHA,STAGING,RUN)
        pushes=[call.args for call in self.command.call_args_list if call.args[:2]==('git','push')]
        self.assertEqual(len(pushes),1)
        self.assertIn('--force-with-lease=refs/heads/'+maintenance.BRANCH+':'+OLD,pushes[0])
        self.assertEqual(pushes[0][-1],SHA+':refs/heads/'+maintenance.BRANCH)

    def test_source_drift_on_main_preserves_the_previous_verified_branch(self):
        self.diff.side_effect = None
        self.diff.return_value=subprocess.CompletedProcess([],1,'','')
        with self.assertRaisesRegex(ValueError,'changed on main'):
            maintenance.pull_request(SHA,STAGING,RUN)
        self.assertFalse(any(call.args[:2]==('git','push') for call in self.command.call_args_list))
        self.api.assert_not_called()

    def test_failed_component_is_not_hidden_by_an_identical_inventory_or_test_mode(self):
        report=self.root/maintenance.REPORT
        report.write_text(json.dumps({'components':{'agy':{'status':'failed','error':'HTTP 503','changed':False}}}))
        with patch.dict(os.environ,{'FACTORY_PROMOTION_INVENTORIES':str(self.root)}),patch.object(maintenance,'meaningful_update',return_value=False):
            with self.assertRaisesRegex(ValueError,'Dependency update is incomplete'):
                maintenance.pull_request(SHA,STAGING,RUN)
        with self.assertRaisesRegex(ValueError,'Dependency update is incomplete'):
            maintenance.pull_request(SHA,maintenance.BRANCH+'-test-123-1',RUN)
        self.api.assert_not_called()

    def test_identical_package_inventory_does_not_create_a_needless_update(self):
        directory=self.root/'inventories'
        old=directory/'image-scan-fixture';new=directory/'image-gateway'
        old.mkdir(parents=True);new.mkdir()
        (old/'factory-image-review.json').write_text(json.dumps({'current':True,'image':'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'+'a'*64}))
        value={'components':[{'name':'curl','version':'1.0','purl':'pkg:deb/curl@1.0'}]}
        (old/'factory-image.cdx.json').write_text(json.dumps(value));(new/'gateway.cdx.json').write_text(json.dumps(value))
        report={'base_commit':OTHER,'components':{'pi':{'changed':False}}}
        self.assertFalse(maintenance.meaningful_update(report,directory))
        value['components'][0]['version']='1.1'
        (new/'gateway.cdx.json').write_text(json.dumps(value))
        self.assertTrue(maintenance.meaningful_update(report,directory))

    def test_grouped_candidate_rerun_compares_only_the_digest_that_passed_verification(self):
        directory = self.root / 'inventories'
        stable = directory / 'image-scan-stable'
        stable.mkdir(parents=True)
        prefix = 'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'
        selected, stale = prefix + 'a' * 64, prefix + 'b' * 64
        index = self.root / maintenance.INDEX
        index.parent.mkdir(parents=True)
        index.write_text(json.dumps({'images': {'recipe': {'linux/amd64': selected}}}))
        (stable / 'factory-image-review.json').write_text(json.dumps({'current': True, 'image': selected}))
        current = {'components': [{'name': 'fixture', 'version': '2'}], 'metadata': {'component': {'name': selected}}}
        (stable / 'factory-image.cdx.json').write_text(json.dumps(current))
        report = {'base_commit': OTHER, 'components': {'bases': {'changed': False}}}
        groups = [directory / 'image-candidate-gateway', directory / 'image-candidate-reused']
        for group in groups:
            group.mkdir()
        previous = {'components': [{'name': 'fixture', 'version': '1'}], 'metadata': {'component': {'name': stale}}}
        for target, leftover in (groups, reversed(groups)):
            (target / 'gateway.cdx.json').write_text(json.dumps(current))
            (leftover / 'gateway.cdx.json').write_text(json.dumps(previous))
            self.assertFalse(maintenance.meaningful_update(report, directory))
            (target / 'gateway.cdx.json').unlink()
            with self.assertRaisesRegex(ValueError, selected):
                maintenance.meaningful_update(report, directory)

    def test_pending_identical_proposal_keeps_its_verified_commit(self):
        directory=self.root/'inventories'
        prior=directory/'image-scan-pending';candidate=directory/'image-gateway'
        prior.mkdir(parents=True);candidate.mkdir()
        value={'components':[{'name':'tool','version':'1.1','purl':None},{'name':'tool','version':'1.1','purl':'pkg:test'}]}
        (prior/'factory-image-review.json').write_text(json.dumps({'current':True,'kind':'pending','image':'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'+'b'*64}))
        (prior/'factory-image.cdx.json').write_text(json.dumps(value))
        (candidate/'gateway.cdx.json').write_text(json.dumps(value))
        index={'images':{'same-recipe':{'linux/amd64':'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'+'b'*64}}}
        (self.root/maintenance.INDEX).parent.mkdir(parents=True)
        (self.root/maintenance.INDEX).write_text(json.dumps(index))
        self.api.return_value={'content':base64.b64encode(json.dumps(index).encode()).decode()}
        report={'review_head':OLD,'components':{'pi':{'changed':True}}}
        self.assertFalse(maintenance.meaningful_update(report,directory))
        changed_index={'images':{'same-recipe':{'linux/amd64':'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'+'c'*64}}}
        self.api.return_value={'content':base64.b64encode(json.dumps(changed_index).encode()).decode()}
        self.assertTrue(maintenance.meaningful_update(report,directory))
        self.api.return_value={'content':base64.b64encode(json.dumps(index).encode()).decode()}
        value['components'][0]['version']='1.2'
        (candidate/'gateway.cdx.json').write_text(json.dumps(value))
        self.assertTrue(maintenance.meaningful_update(report,directory))

    def test_pending_images_cannot_suppress_host_changes_or_unverified_or_merged_heads(self):
        self.test_pending_identical_proposal_keeps_its_verified_commit()
        directory = self.root / 'inventories'
        # Restore the unchanged candidate after the previous fixture's changed-package check.
        (directory / 'image-gateway/gateway.cdx.json').write_bytes(
            (directory / 'image-scan-pending/factory-image.cdx.json').read_bytes())
        report = {'review_head': OLD, 'components': {'host': {'changed': True}}}
        def changed_host(args, **kwargs):
            return subprocess.CompletedProcess(args, 1 if args[:3] == ['git', 'merge-base', '--is-ancestor']
                or args[:3] == ['git', 'diff', '--quiet'] and 'pyproject.toml' in args else 0, '', '')
        self.diff.side_effect = changed_host
        self.assertTrue(maintenance.meaningful_update(report, directory))
        self.diff.side_effect = lambda args, **kwargs: subprocess.CompletedProcess(
            args, 1 if args[:3] == ['git', 'merge-base', '--is-ancestor'] else 0, '', '')
        self.assertFalse(maintenance.meaningful_update(report, directory))
        self.verified.return_value = False
        self.assertTrue(maintenance.meaningful_update(report, directory))
        self.verified.return_value = True
        self.diff.side_effect = None
        self.diff.return_value = subprocess.CompletedProcess([], 0, '', '')
        self.assertTrue(maintenance.meaningful_update(report, directory))

    def test_rerun_preparation_uses_an_independent_attempt_branch(self):
        report=self.root/'updates.json';report.write_text('{}')
        self.command.side_effect=None;self.command.return_value=''
        with patch.dict(os.environ,{'GITHUB_RUN_ID':'123','GITHUB_RUN_ATTEMPT':'2'}):
            maintenance.prepare(report,test=True)
        branches=[call.args[-1] for call in self.command.call_args_list if call.args[:3]==('git','checkout','-B')]
        self.assertEqual(branches,[maintenance.BRANCH+'-test-123-2'])

    def test_promotion_has_git_authentication_and_runs_only_after_verification(self):
        import yaml
        workflow=yaml.safe_load((ROOT/'.github/workflows/maintenance.yml').read_text())
        jobs=workflow['jobs']
        self.assertIn('verify',jobs['review']['needs'])
        # Existing image scans deliberately fail on actionable findings. Every
        # replacement stage must proceed from its own successful prerequisite,
        # rather than inheriting a default success() from that failed ancestor.
        for name in ('candidates','index','verify','review'):
            self.assertIn('always()',jobs[name]['if'])
            self.assertIn("== 'success'",jobs[name]['if'])
        self.assertEqual(jobs['review']['permissions']['contents'],'write')
        self.assertEqual(jobs['review']['permissions']['statuses'],'write')
        self.assertEqual(jobs['plan']['permissions']['statuses'],'read')
        maintenance.pull_request(SHA,STAGING,RUN)
        calls=[call.args for call in self.command.call_args_list]
        auth=calls.index(('gh','auth','setup-git'))
        push=next(i for i,call in enumerate(calls) if call[:2]==('git','push'))
        self.assertLess(auth,push)

    def test_real_git_comparison_ignores_only_the_apt_cache_marker(self):
        def git(*args):
            return REAL_RUN(['git',*args],cwd=self.root,check=True,capture_output=True,text=True).stdout.strip()
        git('init','-q');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
        recipe=self.root/'ai_sandbox_factory/containers/inference/Dockerfile';recipe.parent.mkdir(parents=True)
        recipe.write_text('FROM debian:trixie\nARG FACTORY_APT_REFRESH=2026-11-20\nRUN true\n')
        reference='docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'+'a'*64
        prior_index={'images':{'old':{'linux/amd64':reference}}}
        self.api.return_value={'content':base64.b64encode(json.dumps(prior_index).encode()).decode()}
        index=self.root/maintenance.INDEX;index.write_text(json.dumps(prior_index))
        git('add','.');git('commit','-qm','Initial fixture');base=git('rev-parse','HEAD')
        git('checkout','-qb','pending');git('commit','--allow-empty','-qm','Verified pending proposal')
        prior=git('rev-parse','HEAD');git('checkout','--detach',base)
        recipe.write_text(recipe.read_text().replace('2026-11-20','2026-11-27'))
        index.write_text('{"images":{"different-digest":{}}}')
        git('add','.');git('commit','-qm','Refresh cache')
        directory=self.root/'inventories';old=directory/'image-scan-pending';new=directory/'image-gateway'
        old.mkdir(parents=True);new.mkdir()
        (old/'factory-image-review.json').write_text(json.dumps({'current':True,'kind':'pending','image':'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'+'a'*64}))
        inventory=json.dumps({'components':[{'name':'fixture','version':'1'}]})
        (old/'factory-image.cdx.json').write_text(inventory);(new/'gateway.cdx.json').write_text(inventory)
        self.diff.side_effect=REAL_RUN
        report={'review_head':prior,'base_commit':base,'components':{'bases':{'changed':False}}}
        self.assertTrue(maintenance.same_image_sources(prior))
        self.assertFalse(maintenance.meaningful_update(report,directory))
        host=self.root/'ai_sandbox_factory/updates.py';host.write_text('HOST_ONLY_CHANGE = True\n')
        git('add',str(host));git('commit','-qm','Host-only change')
        self.assertTrue(maintenance.same_image_sources(prior))
        self.assertTrue(maintenance.meaningful_update(report,directory))
        recipe.write_text(recipe.read_text().replace('RUN true','RUN false'))
        git('add',str(recipe));git('commit','-qm','Change runtime')
        self.assertFalse(maintenance.same_image_sources(prior))

    def test_shared_stable_digest_is_also_in_the_pending_proposal(self):
        directory=self.root/'inventories';old=directory/'image-scan-shared';new=directory/'image-gateway'
        old.mkdir(parents=True);new.mkdir()
        reference='docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'+'a'*64
        (old/'factory-image-review.json').write_text(json.dumps({'current':True,'kind':'stable','image':reference}))
        inventory=json.dumps({'components':[{'name':'fixture','version':'1'}]})
        (old/'factory-image.cdx.json').write_text(inventory);(new/'gateway.cdx.json').write_text(inventory)
        index={'images':{'recipe':{'linux/amd64':reference}}}
        self.api.return_value={'content':base64.b64encode(json.dumps(index).encode()).decode()}
        report={'review_head':OLD,'components':{'pi':{'changed':True}}}
        self.assertFalse(maintenance.meaningful_update(report,directory))

    def test_committed_failure_report_keeps_cause_and_links_full_artifact_without_stack_frames(self):
        report=self.root/'version-report.json'
        original={'python':{'status':'failed','changed':False,'error':'pip-compile exited 1\nTraceback (most recent call last):\n  PRIVATE_STACK_FRAME\nImportError: missing compiler API'}}
        report.write_text(json.dumps(original))
        public=maintenance.published_components(report,'123')
        self.assertNotIn('PRIVATE_STACK_FRAME',json.dumps(public))
        self.assertIn('pip-compile exited 1',public['python']['error'])
        self.assertIn('ImportError: missing compiler API',public['python']['error'])
        self.assertEqual(public['python']['diagnostic_url'],RUN)
        self.assertEqual(json.loads(report.read_text()),original)


class CandidateIndex(unittest.TestCase):
    def test_source_drift_missing_role_and_wrong_platform_fail_before_pulling(self):
        config=publisher.public_config()
        images={publisher.image_sources.recipe(config,role):{'linux/amd64':publisher.REPOSITORY+role+'@sha256:'+'a'*64} for role in publisher.SMOKE}
        with tempfile.TemporaryDirectory() as temporary:
            file=Path(temporary)/'images.json'
            file.write_text(json.dumps({'version':1,'images':images}))
            self.assertEqual(set(publisher.validate_index(file)),set(publisher.SMOKE))
            key=publisher.image_sources.recipe(config,'gateway')
            original=images[key]
            for wrong in ({'linux/arm64':original['linux/amd64']},{'linux/amd64':'docker.io/kyuz0/ai-sandbox-factory-aws@sha256:'+'a'*64},{}):
                images[key]=wrong;file.write_text(json.dumps({'version':1,'images':images}))
                with self.subTest(wrong=wrong),self.assertRaisesRegex(ValueError,'gateway'):
                    publisher.validate_index(file)
            del images[key];file.write_text(json.dumps({'version':1,'images':images}))
            with self.assertRaisesRegex(ValueError,'Rebuild'):
                publisher.validate_index(file)

    def test_wrong_installed_version_fails_even_when_the_process_exits_zero(self):
        result=subprocess.CompletedProcess([],0,'Claude Code 0.0.1','')
        with patch.object(publisher.sandbox,'run',return_value=result),self.assertRaisesRegex(ValueError,'expected'):
            publisher.smoke('controller-claude','sha256:'+'a'*64)


class CadenceAndRetention(unittest.TestCase):
    def test_workflow_identifies_weekly_and_dependency_reviews_separately(self):
        review=yaml.safe_load((ROOT/'.github/workflows/maintenance.yml').read_text())['jobs']['review']
        self.assertEqual(review['name'],
                         "Prepare verified ${{ needs.plan.outputs.weekly == 'true' && 'weekly' || 'dependency' }} update")
        self.assertIn('plan',review['needs'])

    def test_cadence_is_separately_retryable_without_image_or_version_work(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/maintenance.yml').read_text())['jobs']
        self.assertNotIn('overdue', str(jobs['daily-check']))
        self.assertEqual(jobs['cadence']['steps'][-1]['run'], 'python3 scripts/image_maintenance.py overdue')
        self.assertFalse(any(step.get('uses', '').endswith('setup-python') for step in jobs['cadence']['steps']))
        self.assertNotIn('cadence', str(jobs['prepare']['needs']))
        self.assertIn('EXPECTED_SCAN_MATRIX', jobs['security-update']['steps'][-1]['env'])

    def test_partial_scan_reports_cannot_claim_the_planned_images_are_clean(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            present = 'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:' + 'a' * 64
            missing = 'docker.io/kyuz0/ai-sandbox-factory-editor@sha256:' + 'b' * 64
            (directory / 'factory-image-review.json').write_text(json.dumps(
                {'current': True, 'image': present, 'kind': 'stable', 'requires_review': []}))
            plan = json.dumps({'include': [{'image': present, 'kind': 'stable', 'current': True},
                                              {'image': missing, 'kind': 'stable', 'current': True}]})
            with patch.dict(os.environ, EXPECTED_SCAN_MATRIX=plan):
                with self.assertRaisesRegex(ValueError, 'incomplete.*' + missing):
                    maintenance.scan_summary(directory)
            with patch.dict(os.environ, EXPECTED_SCAN_MATRIX=json.dumps({'include': [{'image': present, 'kind': 'stable', 'current': True}]})), \
                    patch.object(maintenance, 'output') as output:
                maintenance.scan_summary(directory)
                output.assert_called_once_with(urgent='false')

    def test_test_tag_cannot_satisfy_production_cadence_but_manual_main_can(self):
        now = datetime.now(timezone.utc)
        old = (now - timedelta(days=10)).isoformat()
        test = {'id': 1, 'status': 'completed', 'event': 'push', 'head_branch': 'image-maintenance-test-fixture',
                'created_at': old, 'updated_at': now.isoformat()}
        manual = dict(test, id=2, event='workflow_dispatch', head_branch='main')
        def api(method, path, *args):
            if '/pulls?' in path: return []
            if '/jobs?' in path:
                self.assertIn('/runs/2/', path)
                return {'jobs': [{'name': 'Prepare verified weekly update', 'conclusion': 'success'}]}
            return {'workflow_runs': [test, manual]}
        with patch.object(maintenance, 'api', side_effect=api):
            maintenance.overdue()
        with patch.object(maintenance, 'api', side_effect=lambda method, path: [] if '/pulls?' in path else {'workflow_runs': [test]}):
            with self.assertRaisesRegex(ValueError, 'No successful weekly'):
                maintenance.overdue()

    def test_retired_clean_pending_scan_cannot_suppress_a_planned_finding(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            image = 'docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:' + 'a' * 64
            row = {'current': True, 'image': image, 'kind': 'stable', 'requires_review': ['fix']}
            (directory / 'current').mkdir(); (directory / 'retired').mkdir()
            (directory / 'current/factory-image-review.json').write_text(json.dumps(row))
            (directory / 'retired/factory-image-review.json').write_text(json.dumps(
                dict(row, image=image.replace('a' * 64, 'b' * 64), kind='pending', requires_review=[])))
            planned = {'include': [{'image': image, 'kind': 'stable', 'current': True}]}
            with patch.dict(os.environ, EXPECTED_SCAN_MATRIX=json.dumps(planned)), patch.object(maintenance, 'output') as output:
                maintenance.scan_summary(directory)
                output.assert_called_once_with(urgent='true')
                (directory / 'retired/factory-image-review.json').write_text(json.dumps(row))
                with self.assertRaisesRegex(ValueError, 'ambiguous'):
                    maintenance.scan_summary(directory)

    def test_daily_success_does_not_masquerade_as_a_successful_weekly_cycle(self):
        now=datetime.now(timezone.utc)
        run={'event':'schedule','head_branch':'main','id':123,'status':'completed','conclusion':'success','created_at':(now-timedelta(days=10)).isoformat(), 'updated_at':now.isoformat()}
        for job in ({'name':'Prepare verified weekly update','conclusion':'skipped'},
                    {'name':'Prepare verified dependency update','conclusion':'success'}):
            def api(method,path,*args):
                if '/pulls?' in path:return []
                if path.endswith('/jobs?per_page=100'):return {'jobs':[job]}
                return {'workflow_runs':[run]}
            with self.subTest(job=job),patch.object(maintenance,'api',side_effect=api),self.assertRaisesRegex(ValueError,'No successful weekly'):
                maintenance.overdue()

    def test_completed_weekly_review_satisfies_the_weekly_cadence(self):
        now=datetime.now(timezone.utc)
        run={'event':'schedule','head_branch':'main','id':123,'status':'completed','created_at':now.isoformat(),'updated_at':now.isoformat()}
        def api(method,path,*args):
            if '/pulls?' in path:return []
            if '/jobs?' in path:return {'jobs':[{'name':'Prepare verified weekly update','conclusion':'success'}]}
            return {'workflow_runs':[run]}
        with patch.object(maintenance,'api',side_effect=api):
            maintenance.overdue()

    def test_initial_week_is_allowed_before_first_scheduled_weekly_cycle(self):
        now=datetime.now(timezone.utc)
        run={'event':'schedule','head_branch':'main','id':123,'status':'completed','conclusion':'success','created_at':now.isoformat(),'updated_at':now.isoformat()}
        def api(method,path,*args):
            if '/pulls?' in path:return []
            if '/jobs?' in path:return {'jobs':[]}
            return {'workflow_runs':[run]}
        with patch.object(maintenance,'api',side_effect=api):maintenance.overdue()

    def test_retention_keeps_images_from_every_release_and_never_deletes(self):
        refs=['docker.io/kyuz0/ai-sandbox-factory-gateway@sha256:'+v*64 for v in ('a','b')]
        results=[subprocess.CompletedProcess([],0,json.dumps({'version':1,'images':{'old':{'linux/amd64':ref}}}),'') for ref in refs]
        with patch.object(maintenance,'command',return_value='v2026.1.1.1\nv2026.2.1.1'),patch.object(maintenance.subprocess,'run',side_effect=results) as run,patch('builtins.print') as output:
            maintenance.retention()
        report=json.loads(output.call_args.args[0])
        self.assertEqual(set(report['released_images_to_keep']),set(refs))
        self.assertFalse(report['registry_deletion'])
        self.assertTrue(all(call.args[0][:2]==['git','show'] for call in run.call_args_list))

    def test_corrupt_release_inventory_prevents_retention_decisions(self):
        with patch.object(maintenance,'command',return_value='v2026.1.1.1'),patch.object(maintenance.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'{"version":0,"images":{}}','')),self.assertRaisesRegex(ValueError,'must not delete'):
            maintenance.retention()


class ScanInventory(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        path=self.root/maintenance.INDEX;path.parent.mkdir()
        self.stable='docker.io/kyuz0/ai-sandbox-factory-inference@sha256:'+'a'*64
        self.pending='docker.io/kyuz0/ai-sandbox-factory-inference@sha256:'+'b'*64
        path.write_text(json.dumps({'version':1,'images':{'stable':{'linux/amd64':self.stable}}}))
        self.command=self.enterContext(patch.object(maintenance,'command',return_value=''))
        self.output=self.enterContext(patch.object(maintenance,'output'))

    def test_empty_current_index_cannot_be_replaced_by_retained_release_coverage(self):
        (self.root/maintenance.INDEX).write_text('{"version":1,"images":{}}')
        with patch.object(maintenance,'api') as api,self.assertRaisesRegex(ValueError,'current Factory image index is empty'):
            maintenance.image_sets(self.root)
        api.assert_not_called();self.command.assert_not_called();self.output.assert_not_called()

    def test_pending_pr_needs_success_on_its_exact_current_head(self):
        for statuses,accepted in [([],False),([{'context':'maintenance/verified','state':'failure'},{'context':'maintenance/verified','state':'success'}],False),([{'context':'maintenance/verified','state':'success'}],True)]:
            with self.subTest(statuses=statuses):
                def api(method,path,*args):
                    if '/pulls?' in path:return [{'head':{'sha':SHA,'repo':{'full_name':maintenance.REPOSITORY}}}]
                    if path.endswith('/status'):
                        self.assertIn(SHA,path);return {'statuses':statuses}
                    if '/contents/' in path:
                        self.assertTrue(accepted)
                        value={'version':1,'images':{'pending':{'linux/amd64':self.pending}}}
                        return {'content':base64.b64encode(json.dumps(value).encode()).decode()}
                    self.fail('Unexpected GitHub request '+path)
                self.output.reset_mock()
                with patch.object(maintenance,'api',side_effect=api):maintenance.image_sets(self.root)
                rows=json.loads(self.output.call_args.kwargs['matrix'])['include']
                self.assertEqual(any(row['image']==self.pending for row in rows),accepted)

    def test_manual_branch_counts_until_its_head_is_merged_into_stable(self):
        def git(directory, *args):
            result = subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', *args],
                                    cwd=directory, text=True, capture_output=True, check=True)
            return result.stdout.strip()

        index = self.root / maintenance.INDEX
        stable_index = index.read_bytes()
        git(self.root, 'init', '-q', '-b', 'main')
        git(self.root, 'add', maintenance.INDEX)
        git(self.root, 'commit', '-qm', 'Initial stable index')
        remote = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'remote'
        git(self.root, 'clone', '-q', '.', str(remote))
        git(self.root, 'remote', 'add', 'origin', str(remote))
        git(remote, 'checkout', '-qb', maintenance.BRANCH)
        pending_index = json.dumps({'version': 1, 'images': {'proposal': {'linux/amd64': self.pending}}}).encode()
        (remote / maintenance.INDEX).write_bytes(pending_index)
        git(remote, 'commit', '-qam', 'Propose a replacement image')
        sha = git(remote, 'rev-parse', 'HEAD')

        def api(method, path):
            if '/pulls?' in path:
                return []
            if path.endswith('/git/ref/heads/' + maintenance.BRANCH):
                return {'object': {'sha': sha}}
            if path.endswith('/commits/' + sha + '/status'):
                return {'statuses': [{'context': 'maintenance/verified', 'state': 'success'}]}
            if path.endswith('/contents/' + maintenance.INDEX + '?ref=' + sha):
                return {'content': base64.b64encode(pending_index).decode()}
            self.fail('Unexpected GitHub request ' + path)

        self.command.side_effect = lambda executable, *args, cwd=self.root: git(cwd, *args)
        with patch.object(maintenance, 'api', side_effect=api):
            maintenance.image_sets(self.root)
            rows = json.loads(self.output.call_args.kwargs['matrix'])['include']
            self.assertEqual({row['image']: row['kind'] for row in rows}, {self.stable: 'stable', self.pending: 'pending'})

            git(self.root, 'merge', '--no-ff', '-qm', 'Merge the verified branch', sha)
            index.write_bytes(stable_index)
            git(self.root, 'commit', '-qam', 'Change the stable image after the merge')
            maintenance.image_sets(self.root)
            rows = json.loads(self.output.call_args.kwargs['matrix'])['include']
            self.assertEqual({row['image']: row['kind'] for row in rows}, {self.stable: 'stable'})


class ScanSummary(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output=self.enterContext(patch.object(maintenance,'output'))

    def review(self,name,role,kind,blocked):
        folder=self.folder/name;folder.mkdir()
        (folder/'factory-image-review.json').write_text(json.dumps({'image':'docker.io/kyuz0/ai-sandbox-factory-'+role+'@sha256:'+'a'*64,'kind':kind,'current':kind!='previous','requires_review':[{'id':'CVE-fixture'}] if blocked else []}))

    def test_verified_pending_fix_prevents_rebuilding_the_same_proposal_each_day(self):
        self.review('stable','inference','stable',True)
        self.review('pending','inference','pending',False)
        self.review('previous','ssh','previous',True)
        maintenance.scan_summary(self.folder)
        self.output.assert_called_once_with(urgent='false')

    def test_new_finding_in_pending_or_another_current_role_starts_an_update(self):
        for role,kind in [('inference','pending'),('ssh','stable')]:
            with self.subTest(role=role,kind=kind):
                for path in self.folder.glob('*/*'):path.unlink()
                for path in self.folder.iterdir():path.rmdir()
                self.review('stable','inference','stable',True)
                self.review('pending','inference','pending',False)
                self.review('new',role,kind,True)
                self.output.reset_mock()
                maintenance.scan_summary(self.folder)
                self.output.assert_called_once_with(urgent='true')

    def test_missing_scan_output_is_an_error_not_a_clean_report(self):
        with self.assertRaisesRegex(ValueError,'No completed current image scan'):
            maintenance.scan_summary(self.folder)
        self.output.assert_not_called()

    def test_previous_only_reports_do_not_count_as_current_coverage(self):
        self.review('previous','inference','previous',False)
        with self.assertRaisesRegex(ValueError,'current image scan'):
            maintenance.scan_summary(self.folder)
        self.output.assert_not_called()


if __name__=='__main__':unittest.main()

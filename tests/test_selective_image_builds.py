"""Publication reuses only the verified image matching each role's current recipe."""
from contextlib import chdir, redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import build_factory_images as publisher
from factory_image_evidence import recorded_run
import plan_factory_images as planner


class ChangedImageRoles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = self.root / 'reused'
        self.enterContext(redirect_stdout(io.StringIO()))
        self.config = publisher.public_config()
        self.common = self.root / 'common'
        shutil.copytree(self.config['common']['path'], self.common)
        self.config['common']['path'] = str(self.common)
        self.enterContext(patch.object(planner, 'public_config', return_value=self.config))
        self.recipes = {role: publisher.image_sources.recipe(self.config, role) for role in publisher.SMOKE}
        self.refs = {role: publisher.REPOSITORY + role + '@sha256:' + sha256(role.encode()).hexdigest()
                     for role in self.recipes}
        self.index = {'version': 1, 'images': {recipe: {publisher.PLATFORM: self.refs[role]}
                                               for role, recipe in self.recipes.items()}}
        self.missing = set()
        self.evidence = self.enterContext(patch.object(planner, 'load_reusable_evidence', side_effect=self.records))
        self.registry = self.enterContext(patch.object(planner, 'registry_image', return_value=True))

    def records(self, expected, directory, *, baseline_commit):
        self.assertEqual(baseline_commit, 'a' * 40)
        receipts = {}
        for role in expected:
            if role not in self.missing:
                (directory / (role + '-inventory.json')).write_text(role)
                (directory / (role + '.cdx.json')).write_text(role)
                receipts[role] = sha256(('image-' + role).encode()).hexdigest()
        return receipts

    def plan(self):
        return planner.plan(self.index, 'a' * 40, self.directory)

    def test_repeated_unchanged_plans_reuse_all_roles_without_builds(self):
        first = self.plan()
        second = self.plan()
        self.assertEqual(first, second)
        self.assertEqual(first['matrix'], {'include': []})
        self.assertEqual((first['build_count'], first['reuse_count']), (0, len(self.refs)))
        for role, recipe in self.recipes.items():
            fragment = json.loads((self.directory / (role + '.json')).read_text())
            self.assertEqual(fragment['images'], {recipe: {publisher.PLATFORM: self.refs[role]}})

    def test_single_reuse_artifact_is_extracted_directly_into_the_download_directory(self):
        plan = self.plan()
        with patch.object(planner, 'validate_candidate_evidence') as validate, \
                patch.object(publisher, 'public_config', return_value=self.config):
            index = planner.candidate_index(self.directory, plan['matrix'], plan['recipes'])
            self.assertEqual(index, self.index)
            self.assertEqual(validate.call_count, len(self.recipes))
            for role, recipe in self.recipes.items():
                validate.assert_any_call(self.directory, {role: (recipe, self.refs[role])})
            (self.directory / 'gateway.json').unlink()
            with self.assertRaisesRegex(OSError, 'gateway.json'):
                planner.candidate_index(self.directory, plan['matrix'], plan['recipes'])

    def test_frostpi_pin_selects_only_common_and_stock_in_one_build_group(self):
        lock = self.common / 'extensions.lock.json'
        pins = json.loads(lock.read_text())
        pins['extensions']['frostpi']['commit'] = 'b' * 40
        lock.write_text(json.dumps(pins))
        plan = self.plan()
        self.assertEqual(plan['matrix'], {'include': [{'name': 'pi-common', 'roles': 'pi-common pi-stock'}]})
        self.assertEqual((plan['build_count'], plan['reuse_count']), (2, len(self.refs) - 2))
        self.assertIsNone(plan['common_parent'])
        for role in ('pi-common', 'pi-stock'):
            self.assertFalse((self.directory / (role + '.json')).exists())
        self.assertIn('advisor', self.evidence.call_args.args[0])

    def test_changed_editor_builds_only_stock_and_uses_its_unchanged_common_digest(self):
        with patch.object(publisher.browser_editor, 'VERSION', 'fixture-updated-editor'):
            plan = self.plan()
        self.assertEqual(plan['matrix'], {'include': [{'name': 'pi-stock', 'roles': 'pi-stock'}]})
        self.assertEqual(plan['common_parent']['reference'], self.refs['pi-common'])
        self.assertEqual(plan['common_parent']['recipe'], self.recipes['pi-common'])

    def test_weekly_os_refresh_is_part_of_the_current_recipe(self):
        dockerfile = self.common / 'Dockerfile'
        old = dockerfile.read_text()
        marker = next(line for line in old.splitlines() if line.startswith('ARG FACTORY_APT_REFRESH='))
        dockerfile.write_text(old.replace(marker, 'ARG FACTORY_APT_REFRESH=weekly-fixture'))
        plan = self.plan()
        self.assertEqual(plan['matrix']['include'], [{'name': 'pi-common', 'roles': 'pi-common pi-stock'}])

    def test_missing_proof_and_missing_manifest_rebuild_only_the_affected_roles(self):
        self.plan()
        self.missing.add('gateway')
        self.registry.side_effect = lambda ref, image_id, auth: ref != self.refs['pi-common']
        plan = self.plan()
        self.assertEqual({g['roles'] for g in plan['matrix']['include']}, {'gateway', 'pi-common'})
        self.assertTrue((self.directory / 'pi-stock.json').is_file())
        self.assertFalse((self.directory / 'gateway.cdx.json').exists())
        self.assertFalse((self.directory / 'pi-common-inventory.json').exists())

    def test_transient_registry_failure_prevents_a_plan(self):
        self.registry.side_effect = ValueError('registry: toomanyrequests')
        with self.assertRaisesRegex(ValueError, 'toomanyrequests'):
            self.plan()
        self.assertFalse(list(self.directory.glob('*.json')))

    def test_an_empty_baseline_builds_every_role_with_no_downloads(self):
        self.index['images'] = {}
        plan = self.plan()
        self.evidence.assert_not_called()
        self.registry.assert_not_called()
        self.assertEqual((plan['build_count'], plan['reuse_count']), (len(self.refs), 0))
        self.assertCountEqual([role for group in plan['matrix']['include'] for role in group['roles'].split()],
                              self.refs)

    def test_plan_rejects_a_cross_role_digest_from_the_promoted_index(self):
        self.index['images'][self.recipes['gateway']][publisher.PLATFORM] = self.refs['inference']
        with self.assertRaisesRegex(ValueError, 'Invalid published gateway digest'):
            self.plan()
        self.evidence.assert_not_called()

    def test_index_uses_each_planned_artifact_and_rejects_a_partial_group(self):
        plan = self.plan()
        self.directory.rename(self.root / 'image-candidate-reused')
        built = self.root / 'image-candidate-gateway'
        built.mkdir()
        recipe = self.recipes['gateway']
        new = publisher.REPOSITORY + 'gateway@sha256:' + '1' * 64
        (built / 'gateway.json').write_text(json.dumps({'version': 1, 'images': {recipe: {publisher.PLATFORM: new}}}))
        matrix = {'include': [{'name': 'gateway', 'roles': 'gateway'}]}
        with patch.object(planner, 'validate_candidate_evidence') as validate, \
                patch.object(publisher, 'public_config', return_value=self.config):
            index = planner.candidate_index(self.root, matrix, self.recipes)
            validate.assert_any_call(built, {'gateway': (recipe, new)})
            self.assertEqual(index['images'], {**self.index['images'], recipe: {publisher.PLATFORM: new}})
            self.assertEqual(validate.call_count, len(self.recipes))
            (built / 'gateway.json').unlink()
            with self.assertRaisesRegex(OSError, 'image-candidate-gateway'):
                planner.candidate_index(self.root, matrix, self.recipes)
            stale = {**plan['recipes'], 'gateway': 'changed-after-planning'}
            with self.assertRaisesRegex(ValueError, 'differs from the candidate plan'):
                planner.candidate_index(self.root, matrix, stale)


class PromotionBaseline(unittest.TestCase):
    def test_explicit_reuse_requires_ancestor_and_the_original_successful_image_index(self):
        with tempfile.TemporaryDirectory() as temporary, chdir(temporary):
            def git(*args):
                return subprocess.check_output(['git', *args], stderr=subprocess.PIPE, text=True).strip()

            git('init', '-b', 'main')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            index = Path('ai_sandbox_factory/images.lock.json')
            index.parent.mkdir()
            value = {'version': 1, 'images': {}}
            index.write_text(json.dumps(value))
            report = Path('.github/image-maintenance.json')
            report.parent.mkdir()
            report.write_text(json.dumps({'candidate_run': '101'}))
            git('add', '.')
            git('commit', '-m', 'Promoted fixture')
            main = git('rev-parse', 'HEAD')
            git('update-ref', 'refs/remotes/origin/main', main)
            git('switch', '-c', 'candidate')
            report.write_text(json.dumps({'candidate_run': '202'}))
            git('commit', '-am', 'Indexed candidate fixture')
            candidate = git('rev-parse', 'HEAD')
            Path('host-fix').write_text('synthetic host-only fix')
            git('add', 'host-fix')
            git('commit', '-m', 'Fix host callback')
            fixed = git('rev-parse', 'HEAD')
            with patch.object(planner, 'verify_candidate_index') as verify:
                self.assertEqual(planner.promoted_index(), (main, value))
                verify.assert_not_called()
                self.assertEqual(planner.promoted_index(candidate), (candidate, value))
                verify.assert_called_once_with('202', value)
            git('switch', '-c', 'unrelated', main)
            Path('unrelated').write_text('synthetic unrelated branch')
            git('add', '.')
            git('commit', '-m', 'Unrelated candidate')
            unrelated = git('rev-parse', 'HEAD')
            git('switch', '--detach', fixed)
            with self.assertRaisesRegex(ValueError, 'not an ancestor'):
                planner.promoted_index(unrelated)
            with self.assertRaisesRegex(ValueError, 'full 40-character'):
                planner.promoted_index('candidate')

    def test_unmerged_lock_and_in_flight_maintenance_report_do_not_replace_the_promoted_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary, chdir(temporary):
            def git(*args):
                return subprocess.check_output(['git', *args], stderr=subprocess.PIPE, text=True).strip()

            git('init', '-b', 'main')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            path = Path('ai_sandbox_factory/images.lock.json')
            path.parent.mkdir()
            stable = {'version': 1, 'images': {}}
            path.write_text(json.dumps(stable))
            report = Path('.github/image-maintenance.json')
            report.parent.mkdir()
            report.write_text(json.dumps({'candidate_run': '101'}))
            git('add', str(path), str(report))
            git('commit', '-m', 'Promoted fixture')
            report.write_text(json.dumps({'candidate_run': '102'}))
            git('commit', '-am', 'Record fresh verification of the same digests')
            baseline = git('rev-parse', 'HEAD')
            git('update-ref', 'refs/remotes/origin/main', baseline)
            git('switch', '-c', 'candidate')
            path.write_text(json.dumps({'version': 1, 'images': {'unmerged': {}}}))
            report.write_text(json.dumps({'candidate_run': '103'}))
            git('commit', '-am', 'Unpublished candidate')
            source, index = planner.promoted_index()
            self.assertEqual((source, index), (baseline, stable))
            self.assertEqual(recorded_run(source, subprocess.run), '102')


class ReusedSecurityChecks(unittest.TestCase):
    def test_fresh_scan_covers_following_roles_after_a_blocking_finding_without_image_layers(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for role in ('gateway', 'inference'):
                ref = publisher.REPOSITORY + role + '@sha256:' + 'c' * 64
                (directory / (role + '.json')).write_text(json.dumps({'images': {'recipe': {publisher.PLATFORM: ref}}}))
                (directory / (role + '.cdx.json')).write_text('{}')

            def trivy(command, *, check):
                self.assertTrue(check)
                self.assertEqual(command[:2], ['trivy', 'sbom'])
                self.assertTrue(Path(command[-1]).is_file())
                target = Path(command[command.index('--output') + 1])
                target.write_text(json.dumps({'Results': [{'Target': target.stem, 'Packages': [
                    {'Name': 'fixture', 'Version': '1'}], 'Vulnerabilities': [
                    {'VulnerabilityID': 'CVE-FIXTURE', 'PkgName': 'fixture', 'InstalledVersion': '1',
                     'Severity': 'HIGH', 'FixedVersion': '2'}]}]}))
            feed = io.BytesIO(json.dumps({'vulnerabilities': [{'cveID': 'CVE-FIXTURE'}]}).encode())
            with patch.object(planner.urllib.request, 'urlopen', return_value=feed), \
                    patch.object(planner.subprocess, 'run', side_effect=trivy) as scans, \
                    self.assertRaisesRegex(ValueError, 'CVE-FIXTURE'):
                planner.scan(directory)
            self.assertEqual(scans.call_count, 2)
            for role in ('gateway', 'inference'):
                result = json.loads((directory / (role + '-review.json')).read_text())
                self.assertTrue(result['current'])
                self.assertEqual(result['kind'], 'pending')
                self.assertEqual(result['requires_review'][0]['id'], 'CVE-FIXTURE')


class RegistryManifest(unittest.TestCase):
    def verify(self, *, architecture='amd64', response=None, bad_manifest=False, bad_config=False):
        config = json.dumps({'os': 'linux', 'architecture': architecture}).encode()
        image_id = sha256(config).hexdigest()
        raw = json.dumps({'config': {'digest': 'sha256:' + image_id}}).encode()
        ref = publisher.REPOSITORY + 'gateway@sha256:' + sha256(raw).hexdigest()
        responses = [response or subprocess.CompletedProcess([], 0, raw + (b' ' if bad_manifest else b''), b''),
                     subprocess.CompletedProcess([], 0, config + (b' ' if bad_config else b''), b'')]
        with patch.object(planner.subprocess, 'run', side_effect=responses) as invoke:
            result = planner.registry_image(ref, image_id, '/tmp/candidate-auth.json')
            for call in invoke.call_args_list:
                self.assertEqual(call.args[0][:4], ['skopeo', 'inspect', '--authfile', '/tmp/candidate-auth.json'])
                self.assertEqual(call.args[0][-1], 'docker://' + ref)
            return result

    def test_manifest_and_config_are_verified_without_layer_downloads(self):
        self.assertTrue(self.verify())
        for arguments in ({'architecture': 'arm64'}, {'bad_manifest': True}, {'bad_config': True}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.verify(**arguments)

    def test_only_absent_manifests_are_rebuilt(self):
        absent = subprocess.CompletedProcess([], 1, b'', b'reading manifest: manifest unknown')
        self.assertFalse(self.verify(response=absent))
        for error in ('toomanyrequests: Data limit exceeded', 'unauthorized', 'connection reset'):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self.verify(response=subprocess.CompletedProcess([], 1, b'', error.encode()))


class PiCommonParent(unittest.TestCase):
    def test_cli_transfers_the_parent_in_an_artifact_not_secret_filtered_job_outputs(self):
        for parent in (None, {'recipe': 'common-recipe', 'image_id': 'a' * 64,
                             'reference': 'docker.io/fixture-account/pi-common@sha256:' + 'b' * 64}):
            with self.subTest(parent=parent), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                directory = root / 'reused'
                directory.mkdir()
                output = root / 'github-output'
                planned = {'matrix': {'include': [{'name': 'pi-stock', 'roles': 'pi-stock'}]},
                           'build_count': 1, 'reuse_count': 0 if parent is None else 11,
                           'common_parent': parent, 'recipes': {'pi-stock': 'stock-recipe'}}
                with patch.object(planner, 'promoted_index', return_value=('c' * 40, {})), \
                        patch.object(planner, 'plan', return_value=planned), \
                        patch.object(planner.subprocess, 'check_output', return_value='d' * 40), \
                        patch.dict(os.environ, {'GITHUB_OUTPUT': str(output)}, clear=True), \
                        patch.object(sys, 'argv', ['plan_factory_images.py', 'plan', '--directory', str(directory)]):
                    planner.main()
                # Actions drops a job output containing a configured secret,
                # including a login name also used in public image references.
                outputs = dict(line.split('=', 1) for line in output.read_text().splitlines()
                               if 'fixture-account' not in line)
                self.assertNotIn('common_parent', outputs)
                self.assertEqual(json.loads(outputs['recipes']), planned['recipes'])
                artifact = root / 'downloaded-plan.json'
                shutil.copyfile(directory / 'plan.json', artifact)
                with patch.dict(os.environ, {}, clear=True), patch.object(planner, 'build_group') as build, \
                        patch.object(sys, 'argv', ['plan_factory_images.py', 'build', '--roles', 'pi-stock',
                                                  '--directory', str(root / 'built'), '--plan', str(artifact)]):
                    planner.main()
                build.assert_called_once_with(['pi-stock'], root / 'built', parent, planned['recipes'],
                                              publish=False, authfile=None,
                                              cache=Path.home() / '.cache/ai-sandbox-factory')

    def test_group_passes_its_verified_parent_to_stock_for_published_and_local_builds(self):
        recipes = {role: 'r-' + role for role in ('pi-common', 'pi-stock')}
        for publish in (True, False):
            with self.subTest(publish=publish), tempfile.TemporaryDirectory() as tmp:
                parent = {'role': 'pi-common', 'recipe': recipes['pi-common'], 'image_id': 'a' * 64}
                def build(roles, cache, *, publishing, authfile, inventory, common_parent):
                    role, = roles
                    if role == 'pi-common':
                        self.assertIsNone(common_parent)
                    else:
                        self.assertEqual(common_parent, parent)
                    row = parent if role == 'pi-common' else {'role': role, 'recipe': recipes[role], 'image_id': 'b' * 64}
                    if publishing:
                        row['reference'] = publisher.REPOSITORY + role + '@sha256:' + '0' * 64
                        inventory[role] = row
                        return {'version': 1, 'images': {row['recipe']: {publisher.PLATFORM: row['reference']}}}
                    return {'local_images': [row]}
                with patch.object(planner, 'candidates', side_effect=build) as builds, \
                        patch.object(planner, 'require_planned_recipe'):
                    planner.build_group(list(recipes), Path(tmp), None, recipes, publish=publish, authfile=None, cache=tmp)
                self.assertEqual([call.args[0] for call in builds.call_args_list], [['pi-common'], ['pi-stock']])
                self.assertEqual((Path(tmp) / 'pi-common-inventory.json').exists(), publish)
                self.assertTrue((Path(tmp) / 'pi-stock.json').is_file())

    def test_verified_parent_seeding_leaves_stock_recipe_unchanged(self):
        config = publisher.public_config()
        role = 'pi-common'
        recipe = publisher.image_sources.recipe(config, role)
        original = publisher.image_sources.recipe(config, 'pi-stock')
        reference = publisher.REPOSITORY + role + '@sha256:' + 'c' * 64
        parent = {'recipe': recipe, 'image_id': 'd' * 64, 'reference': reference}
        with patch.object(publisher.image_sources, '_inspect', return_value=None), \
                patch.object(publisher.sandbox, 'run') as run, \
                patch.object(publisher, 'inspect_image', return_value=(parent['image_id'], [reference])):
            publisher.prepare_common_parent(config, parent, 'auth.json')
            run.assert_called_once_with(['podman', 'pull', '--authfile', 'auth.json', reference])
        self.assertEqual(config['image_refs'], {role: reference})
        self.assertEqual(publisher.image_sources.recipe(config, 'pi-stock'), original)
        with patch.object(publisher.image_sources, '_inspect', return_value={'Id': parent['image_id']}), \
                patch.object(publisher.sandbox, 'run') as run:
            self.assertEqual(publisher.image_builds.common(config), reference)
            run.assert_not_called()

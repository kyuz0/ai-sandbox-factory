"""Portable applied inputs, destination-owned storage and update provenance."""
import copy
import io
import json
from contextlib import nullcontext
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_sandbox_factory import (connector_settings, connectors, container_updates, creation, hosted_models, inference, operation_locks, operations,
                                frozen_inputs, image_builds, model_providers, network_groups, profile_runtime, registry,
                                sandbox, settings_archive, settings_plan, settings_transfer, updates)


class FrozenInputTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / 'sender'
        self.source.mkdir()
        self.profile = sandbox.snapshot_profile(sandbox.load_profile('base'), self.source)
        self.config = dict(profile=self.profile, name='sender', model_providers=[], advisors={})
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='factory-import-project-')))

    def test_capture_lineage_and_mode_change_without_registry(self):
        self.config.update(env_file='/private/credential', pi_config='/local/home')
        with patch.object(updates, 'installed_version', return_value='2.1'), patch.object(
                registry, 'resolve', side_effect=AssertionError('Destination registry consulted')):
            saved = frozen_inputs.capture(self.config, self.source)
            self.assertNotIn('/private/credential', json.dumps(saved))
            self.assertEqual(saved['profile']['import_origin'], dict(name='base', factory_version='2.1', matched_installed=True))
            self.assertEqual(frozen_inputs.imported_profile(saved)['registry_name'], 'base')
            executable = Path(self.profile['path']) / 'profile.md'
            executable.chmod(executable.stat().st_mode ^ 0o100)
            self.assertEqual(sandbox.tree_digest(executable.parent), self.profile['digest'])
            profile = frozen_inputs.imported_profile(saved)
            self.assertTrue(frozen_inputs.saved_profile_only({'profile': profile}))
            for version, matched, installed, expected in (
                ('2.1', True, '2.2', 'available'), ('2.1', True, '2.1', 'different'),
                ('2.1', False, '2.1', 'available'), ('2.1', False, '2.2', 'available'),
                ('2.2', False, '2.1', 'different'), ('not-a-release', False, '2.2', 'different'),
                ('0.0.0+source', False, '2.1', 'different'), ('2.1', False, '0.0.0+source', 'different')):
                with self.subTest(version=version, matched=matched, installed=installed):
                    profile['import_origin'].update(factory_version=version, matched_installed=matched)
                    self.assertEqual(container_updates.imported_lineage(profile, installed), expected)
                    self.assertEqual(frozen_inputs.capture({'profile': profile}, self.source)['profile']['import_origin'],
                                     profile['import_origin'])
            profile['import_origin']['name'] = 'absent'
            self.assertEqual(container_updates.imported_lineage(profile, '2.2'), 'custom')
            custom = dict(self.profile, registry_name='base', customized_from={'name':'base','digest':'0123'})
            saved = frozen_inputs.capture({'profile': custom}, self.source)
            self.assertNotIn('import_origin', saved['profile'])
            self.assertIsNone(container_updates.builtin({'profile': frozen_inputs.imported_profile(saved)}))

    def test_approved_starter_snapshot_preserves_modes_and_previous_files_for_rollback(self):
        target = self.root / 'recipient'
        staged = Path(self.profile['path'])
        installed = sandbox.load_profile('base')
        mode = (Path(installed['path']) / 'profile.md').stat().st_mode & 0o777
        (staged / 'profile.md').chmod(mode ^ 0o100)
        (staged / 'empty-package-dir').mkdir()
        imported = sandbox.snapshot_profile(self.profile, target)
        current = sandbox.snapshot_profile(installed, target)
        self.assertEqual(imported['digest'], current['digest'])
        self.assertNotEqual(imported['path'], current['path'])
        self.assertEqual((Path(imported['path']) / 'profile.md').stat().st_mode & 0o777, mode ^ 0o100)
        self.assertTrue((Path(imported['path']) / 'empty-package-dir').is_dir())
        self.assertEqual((Path(current['path']) / 'profile.md').stat().st_mode & 0o777, mode)
        self.assertFalse((Path(current['path']) / 'empty-package-dir').exists())
        self.assertEqual(sandbox.snapshot_profile(installed, target)['path'], current['path'])
        self.assertNotEqual(profile_runtime.identity(dict(profile=imported, common=installed), 'identical-image'),
                            profile_runtime.identity(dict(profile=current, common=installed), 'identical-image'))

    def test_private_staging_is_consumed_by_normal_create(self):
        skill = self.source / 'skill'
        skill.mkdir()
        (skill / 'SKILL.md').write_text('---\nname: 1-tool\n---\n')
        self.config['extra_skills'] = [dict(name='1-tool', path=str(skill), digest=sandbox.tree_digest(skill),
                                           repo='/home/sender/library', commit='synthetic')]
        provider = sandbox.ROOT.parent / 'examples/provider'
        self.config['model_providers'] = [dict(name='team', path=str(provider), digest=sandbox.tree_digest(provider),
            manifest=registry.manifest('provider', provider), settings={'model':'chosen'})]
        self.config['model_providers'] += model_providers.prepare({'local': {}}, self.source)
        self.config.update(advisors={'providers':['claude'], 'claude_model':'test-model'},
                           website_groups={'dev-python': {'domains':['docs.example.org']}})
        descriptor = frozen_inputs.capture(self.config, self.source)
        self.assertNotIn('repo', descriptor['extra_skills'][0])
        self.assertEqual(descriptor['model_providers'][1], {'name':'local','settings':{}})
        inputs = self.root / 'inputs.json'
        inputs.write_text(json.dumps(descriptor))
        provider_file = self.root / 'providers.json'
        provider_file.write_text(json.dumps({'team':{'model':'reviewed'}, 'local':{}}))
        options = self.root / 'options.json'
        options.write_text(json.dumps({'website_groups':['dev-python']}))
        target = self.root / 'target'
        args = SimpleNamespace(name='target', engine='docker', frozen_inputs=str(inputs), profile=None,
            workspace=str(self.workspace), pi_config=None, env_file=None, memory=None,
            advisor=['claude'], allowlist=None, allow_domain=['models.example.com:443'],
            options_file=str(options), providers_file=str(provider_file))
        with patch.object(creation, 'resource_conflicts', return_value=creation.ResourceConflicts('docker', None, (), ())), patch.object(
                sandbox, 'choose_engine', return_value='docker'), patch.object(sandbox.host_platform, 'check_engine', return_value=None), patch.object(
                network_groups, 'fetch', side_effect=AssertionError('Unexpected category refresh')):
            sandbox.create(args, target)
        shutil.rmtree(self.source)
        config = json.loads((target/'config.json').read_text())
        self.assertTrue(config['imported_website_groups_pending'])
        self.assertEqual(config['website_groups'], self.config['website_groups'])
        self.assertEqual(config['advisors']['claude_model'], 'test-model')
        self.assertEqual(config['profile']['registry_name'], 'base')
        self.assertEqual(config['model_providers'][0]['settings']['model'], 'reviewed')
        with patch.object(registry, 'resolve', side_effect=AssertionError('Rebuild picked a Library alias')):
            retained = model_providers.prepare({'team': {'model': 'updated'}}, target,
                                               saved=config['model_providers'], refresh=True)
        self.assertTrue(retained[0]['imported_setup'])
        self.assertEqual(retained[0]['digest'], config['model_providers'][0]['digest'])
        for row in [config['profile'], *config['model_providers'], *config['extra_skills']]:
            self.assertTrue(Path(row['path']).is_relative_to(target))
            self.assertEqual(sandbox.tree_digest(Path(row['path'])), row['digest'])

    def test_import_preserves_explicit_metadata_named_files_and_special_permissions(self):
        package = Path(self.profile['path'])
        extra = package / '.git' / 'selected-source'
        extra.parent.mkdir()
        extra.write_text('explicitly included')
        extra.chmod(0o2755)
        descriptor = frozen_inputs.capture(self.config, self.source)
        imported = frozen_inputs.imported_profile(descriptor)
        self.assertTrue(imported['imported_setup'])
        installed = sandbox.snapshot_profile(imported, self.root / 'recipient')
        copied = Path(installed['path']) / '.git/selected-source'
        self.assertEqual(copied.read_text(), 'explicitly included')
        self.assertEqual(copied.stat().st_mode & 0o7777, 0o2755)
        extra.write_text('different selected source')
        later = sandbox.snapshot_profile(imported, self.root / 'recipient')
        self.assertNotEqual(later['path'], installed['path'])
        self.assertEqual(copied.read_text(), 'explicitly included')

    def test_imported_workspace_image_accounts_for_each_packages_read_permissions(self):
        tags = {}
        folder = Path(self.profile['path'])
        for mode in (0o600, 0o644):
            (folder / 'profile.md').chmod(mode)
            installed = sandbox.snapshot_profile(dict(self.profile, portable_files=True), self.root / str(mode))
            for agent in ('pi', 'codex'):
                for field in ('profile', 'extra_skills', 'model_providers'):
                    if field == 'model_providers' and agent != 'pi':
                        continue
                    config = dict(primary_agent=agent, uid=1000, gid=1000, common=sandbox.common_profile(),
                                  profile=sandbox.load_profile('base'))
                    config[field] = installed if field == 'profile' else [dict(installed, settings={})]
                    tags[mode, agent, field] = sandbox.image_names(config)[0]
        for mode, agent, field in tags:
            self.assertNotEqual(tags[0o600, agent, field], tags[0o644, agent, field])

    def test_stock_image_only_substitutes_an_exact_imported_build_context(self):
        folder = Path(self.profile['path'])
        config = dict(profile=dict(self.profile, portable_files=True))
        self.assertTrue(image_builds.stock_eligible(config))
        (folder / 'empty').mkdir()
        self.assertFalse(image_builds.stock_eligible(config))
        (folder / 'empty').rmdir()
        (folder / '.git').mkdir()
        (folder / '.git' / 'selected').write_text('build input')
        self.assertFalse(image_builds.stock_eligible(config))
        shutil.rmtree(folder / '.git')
        data = folder / 'profile.md'
        data.chmod(data.stat().st_mode ^ 0o020)
        self.assertFalse(image_builds.stock_eligible(config))

    def test_import_rollback_and_delete_remove_readonly_snapshot_directories(self):
        source = Path(self.profile['path']) / 'readonly'
        source.mkdir()
        (source / 'content').write_text('build input')
        source.chmod(0o555)
        inputs = self.root / 'inputs.json'
        config = dict(self.config, profile=dict(self.profile, digest=sandbox.tree_digest(source.parent)))
        inputs.write_text(json.dumps(frozen_inputs.capture(config, self.source)))
        target = self.root / 'target'
        args = SimpleNamespace(name=target.name, engine='docker', frozen_inputs=str(inputs), profile=None,
            workspace=str(self.workspace), pi_config=None, env_file=None, memory=None, advisor=[],
            allowlist=None, allow_domain=[])
        with patch.object(creation, 'resource_conflicts', return_value=creation.ResourceConflicts('docker', None, (), ())), patch.object(
                sandbox, 'choose_engine', return_value='docker'), patch.object(sandbox.host_platform, 'check_engine', return_value=None):
            with patch('ai_sandbox_factory.skill_library.snapshot', side_effect=ValueError('skill setup interrupted')):
                with self.assertRaisesRegex(ValueError, 'skill setup interrupted'):
                    sandbox.create(args, target)
            self.assertFalse(target.exists())
            sandbox.create(args, target)
        saved = json.loads((target / 'config.json').read_text())
        self.assertEqual((Path(saved['profile']['path']) / 'readonly').stat().st_mode & 0o777, 0o555)
        with patch.object(sandbox, 'inspect', return_value=None), patch.object(sandbox, 'run') as run, \
                patch.object(inference, 'check_ownership', autospec=True), \
                patch.object(inference, 'delete_volumes', autospec=True) as delete_inference:
            run.return_value.stdout = ''
            sandbox.delete(saved, target)
            delete_inference.assert_called_once_with(saved)
        self.assertFalse(target.exists())
        self.assertTrue(self.workspace.is_dir())
        self.assertEqual(source.stat().st_mode & 0o777, 0o555)

    def test_removing_incomplete_state_preserves_readonly_package_until_deletion(self):
        state = self.root / 'incomplete'
        package = state / 'profiles' / 'snapshot'
        package.mkdir(parents=True)
        (package / 'content').write_text('keep until delete')
        package.chmod(0o555)
        sandbox.delete_incomplete(state)
        self.assertFalse(state.exists())

    def test_imported_profile_named_base_survives_settings_and_all_ordinary_rebuild_options(self):
        authored = Path(self.profile['path'])
        (authored/'profile.md').write_text('imported customization')
        profile = {**self.profile, 'digest':sandbox.tree_digest(authored)}
        profile.pop('factory_profile')
        profile.pop('factory_profile_digest')
        imported = frozen_inputs.imported_profile(frozen_inputs.capture({'profile':profile}, self.source))
        state = self.root/'target'
        state.mkdir()
        config = dict(name='target', engine='docker', profile=sandbox.snapshot_profile(imported, state),
                      network='allowlist', uid=1000, gid=1000, workspace=str(self.workspace),
                      imported_website_groups_pending=True, website_groups={'dev-python':{'domains':['exact.example.org']}},
                      options={'website_groups':['dev-python']})
        sandbox.write_json(state/'config.json', config)
        (state/'allowlist.txt').write_text('')
        (state/'squid.conf').write_text('')
        def replace(old, new, path, **kwargs):
            self.assertEqual(Path(new['profile']['path']).joinpath('profile.md').read_text(), 'imported customization')
            sandbox.activity.save_config(path, new)
        with patch.object(registry, 'resolve', side_effect=AssertionError('Rebuild resolved a different source')), patch.object(
                sandbox, 'image_graph', return_value=nullcontext()), patch.object(sandbox, 'common_profile', return_value=self.profile), patch.object(
                sandbox, 'build'), patch('ai_sandbox_factory.profile_replacement.apply', side_effect=replace), patch.object(
                network_groups, 'snapshots', side_effect=AssertionError('Unrelated change refreshed categories')):
            for flag, value in ((None, None), ('browser', False), ('image_source', 'local'), ('subagents', False)):
                args = SimpleNamespace(command='recreate', name='target', subagents=None, browser=None,
                                       image_source=None, profile=None, apply_gate=None)
                if flag:
                    setattr(args, flag, value)
                sandbox.sandbox_command(args, state, None)
            sandbox.apply_settings(config, state, {'memory':'4g'})
        updated = json.loads((state/'config.json').read_text())
        self.assertTrue(updated['imported_website_groups_pending'])
        self.assertEqual(updated['website_groups'], config['website_groups'])
        refreshed = {'dev-python':{'domains':['changed.example.org']}}
        with patch.object(sandbox, 'inspect', return_value=None), patch.object(network_groups, 'snapshots', return_value=refreshed):
            sandbox.apply_settings(updated, state, {'allowlist':'explicit.example.org:443'})
        changed = json.loads((state/'config.json').read_text())
        self.assertNotIn('imported_website_groups_pending', changed)
        self.assertEqual(changed['website_groups'], refreshed)

    def test_applied_git_source_imports_after_the_origin_disappears(self):
        repository = self.root / 'local-git'
        repository.mkdir()
        subprocess.run(['git', 'init', '--quiet', str(repository)], check=True)
        (repository / 'release').write_text('frozen revision')
        subprocess.run(['git', '-C', str(repository), 'add', 'release'], check=True)
        subprocess.run(['git', '-C', str(repository), '-c', 'user.name=Fixture',
                        '-c', 'user.email=fixture@example.test', 'commit', '--quiet', '-m', 'fixture'], check=True)
        author = self.root / 'author'
        shutil.copytree(self.profile['path'], author)
        manifest = json.loads((author / 'profile.json').read_text())
        manifest['git_source'] = str(repository)
        (author / 'profile.json').write_text(json.dumps(manifest))
        applied = sandbox.snapshot_profile(sandbox.load_profile(str(author)), self.source)
        self.config.update(profile=applied, engine='docker', network='allowlist', workspace=str(self.workspace),
                           subagents=False)
        sandbox.write_json(self.source / 'config.json', self.config)
        (self.source / 'allowlist.txt').write_text('')
        output = self.root / 'applied.zip'
        with patch.object(operation_locks, 'private_runtime_dir', return_value=self.root):
            settings_transfer.export(self.source, output)
        shutil.rmtree(repository)
        with settings_archive.open_settings(output) as opened:
            imported = frozen_inputs.imported_profile(opened.inputs)
            self.assertEqual(imported['source_commit'], applied['source_commit'])
            install = sandbox.snapshot_profile(imported, self.root / 'recipient')
            self.assertEqual((Path(install['path']) / 'source/release').read_text(), 'frozen revision')
        with self.assertRaisesRegex(ValueError, 'requires Git source files'):
            frozen_inputs.capture({'profile': sandbox.load_profile(str(author))}, self.source)

    def test_cached_curlie_assignment_is_not_attached_by_an_unrelated_prestart_setting(self):
        category = next(name for name, row in network_groups.catalog().items() if row.get('curlie'))
        config = {'network':'allowlist', 'options':{'website_groups':[category]}, 'imported_website_groups_pending':True}
        with patch.object(network_groups.curlie_catalog, 'metadata', return_value={'revision':'a'*32}):
            self.assertEqual(settings_plan.normalize(config, self.source, {'memory':'6g'}), {'memory':'6g'})

    def test_saved_category_metadata_rejects_unknown_fields_and_invalid_timestamps(self):
        row = {'domains':['docs.example.org']}
        for payload in ({'local_path':'/private'}, {'updated_at':float('inf')}, {'updated_at':True},
                        {'curlie_download':{'downloaded_at':1, 'revision':'a'*32, 'cache':'site-local'}},
                        {'curlie_download':{'downloaded_at':float('nan'), 'revision':'a'*32}},
                        {'curlie_download':{'downloaded_at':True, 'revision':'a'*32}}):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, 'unknown fields|finite'):
                network_groups.restore(['dev-python'], {'dev-python':{**row, **payload}})
        info = {'downloaded_at':0.0, 'revision':'0'*32, 'etag':None}
        saved = {'dev-python':{**row, 'curlie_download':info}}
        self.assertEqual(network_groups.restore(['dev-python'], saved), saved)

    def test_policy_switch_preserves_dormant_selections_without_exporting_active_rules(self):
        state = self.source
        self.config.update(engine='podman', workspace=str(self.workspace), network='allowlist', subagents=False,
                           options={'website_groups':['dev-python']},
                           website_groups={'dev-python': {'domains':['applied.example.org']}})
        sandbox.write_json(state / 'config.json', self.config)
        (state/'allowlist.txt').write_text('')
        args = SimpleNamespace(command='policy', name='sender', network='unrestricted', allowlist=None)
        def persist(original, proposed, path, **kwargs):
            sandbox.activity.save_config(path, proposed)
        with patch('ai_sandbox_factory.profile_replacement.apply', side_effect=persist):
            sandbox.sandbox_command(args, state, None)
        self.assertEqual(json.loads((state/'config.json').read_text())['website_groups'], self.config['website_groups'])
        archive = self.root / 'switched.zip'
        with patch.object(operation_locks, 'private_runtime_dir', return_value=self.root):
            settings_transfer.export(state, archive)
        with settings_archive.open_settings(archive) as opened:
            value = settings_transfer.creation_settings(opened, {})
            self.assertEqual(value['network'], 'unrestricted')
            self.assertEqual(value['options']['website_groups'], ['dev-python'])
            self.assertEqual(opened.inputs['website_groups'], {})

    def test_credential_setup_after_first_start_keeps_imported_rules_for_entire_job(self):
        service = operations.Service(self.root)
        groups = {'dev-python': {'domains': ['applied.example.org']}}
        self.config['website_groups'] = groups
        frozen = frozen_inputs.capture(self.config, self.source)
        draft = operations.preset('base', operations.DEFAULT_SETTINGS)
        draft.update(name='recipient', profile=self.profile['path'], workspace=str(self.workspace), engine='docker',
                     _frozen_inputs=frozen, open_editor=False, subagents=False, model_providers={},
                     advisors={}, primary_agent='pi', network='allowlist',
                     _hosted_changes={'openrouter': {'provider':'openrouter', 'key':'synthetic-hosted'}})
        draft['options'].update(website_groups=['dev-python'], browser=False,
                                web_access={'enabled':True, 'mode':'brave', 'providers':{'brave':{}}})
        state = self.root / 'recipient'
        def stages(args, log):
            if args[0] == 'create':
                with patch.object(sys, 'argv', ['factory', '--state-dir', str(self.root), *args]):
                    sandbox.main()
            elif args[0] == 'up':
                sandbox.up(service.config('recipient'), state)
            else:
                self.assertEqual(args[0], 'build')
        def capture(command, name, *flags, payload=None):
            self.assertEqual(command, 'web-key')
            args = SimpleNamespace(command=command, name=name, status=False, export_keys=False,
                                   keys_stdin=True, bindings=False, expected_endpoints=None)
            with patch.object(sys, 'stdin', io.StringIO(payload)), patch.object(
                    subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '{"brave":true}', '')):
                sandbox.sandbox_command(args, state, None)
            return subprocess.CompletedProcess([], 0, '', '')
        live = {'State': {'Running': True}}
        def inspect(config, name):
            return live if name == sandbox.names(config)[0] else None
        with patch.object(operation_locks, 'private_runtime_dir', return_value=self.root), patch.object(
                service, 'run', side_effect=stages), patch.object(service, 'capture', side_effect=capture), patch.object(
                creation, 'resource_conflicts', return_value=creation.ResourceConflicts('docker', None, (), ())), patch.object(
                sandbox, 'choose_engine', return_value='docker'), patch.object(sandbox.host_platform, 'check_engine', return_value=None), patch.object(
                sandbox, '_up'), patch.object(sandbox, 'inspect', side_effect=inspect), patch.object(
                sandbox, 'prepare_options'), patch.object(hosted_models, 'request', return_value={}), patch.object(
                inference, 'up'), patch.object(inference, 'credentials', return_value={}), patch.object(
                network_groups, 'fetch', side_effect=AssertionError('Unrequested category fetch')), patch.object(
                network_groups.curlie_catalog, 'refresh', side_effect=AssertionError('Unrequested Curlie refresh')):
            service.create(draft, {'brave':'synthetic-search'}, lambda line: None)
        saved = service.config('recipient')
        self.assertEqual(saved['website_groups'], groups)
        self.assertNotIn('imported_website_groups_pending', saved)
        self.assertTrue(saved['options']['web_access']['providers']['brave']['has_key'])
        self.assertIn('openrouter', saved['hosted_connections'])
        self.assertIn('applied.example.org', (state / 'squid.conf').read_text())
        self.assertTrue((state / 'runtime-config/provider-connection-checks.json').is_file())

    def test_invalid_fields_and_secret_provider_setting(self):
        provider = sandbox.ROOT.parent / 'examples/provider'
        self.config['model_providers'] = [dict(name='alias', path=str(provider), digest=sandbox.tree_digest(provider),
            manifest=registry.manifest('provider', provider), settings={'key':'sentinel'})]
        with self.assertRaisesRegex(ValueError, 'non-secret'):
            frozen_inputs.capture(self.config, self.source)
        self.config['model_providers'][0]['settings'] = {}
        saved = frozen_inputs.capture(self.config, self.source)
        extra = copy.deepcopy(saved)
        extra['profile']['registry_name'] = '/sender/library'
        with self.assertRaisesRegex(ValueError, 'Saved software'):
            frozen_inputs.validate(extra)
        saved['profile']['digest'] = 'outdated'
        with self.assertRaisesRegex(ValueError, 'expected.*outdated'):
            frozen_inputs.validate(saved)

    def test_saved_connector_manifest_is_used_without_library_installation(self):
        raw = dict(version=1,id='team-api',title='Team API',description='Status',documentation='Team docs',
                   operations={'read':'https://example.org/status'})
        with patch.object(connectors, 'directory', return_value=self.root/'empty-catalog'):
            connector_settings.capture(['team-api'], self.source, manifests={'team-api':raw})
            self.config['connector_ids'] = ['team-api']
            saved = frozen_inputs.capture(self.config, self.source)
        self.assertEqual(saved['connector_manifests'], {'team-api':raw})
        self.assertFalse((self.root/'empty-catalog').exists())

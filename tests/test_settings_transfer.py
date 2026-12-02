"""Portable declarations retain intent without inheriting host identity or secrets."""
import copy
import ast
import io
import json
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from ai_sandbox_factory import (editor_settings, operation_locks, sandbox, settings_archive,
                                settings_projection as projection, settings_transfer as transfer)


class SettingsTransferTests(unittest.TestCase):
    def test_repository_choices_survive_export_without_the_private_token(self):
        from ai_sandbox_factory import repositories
        row, = repositories.settings([{'url':'https://github.com/example/project','mode':'read'}])
        config = json.loads((self.state/'config.json').read_text())
        config.update(repositories=[row],_repository_tokens={'synthetic-id':'synthetic-repository-secret'})
        (self.state/'config.json').write_text(json.dumps(config))
        path = self.root/'repositories.zip'
        transfer.export(self.state,path)
        with settings_archive.open_settings(path) as opened:
            self.assertEqual(opened.document['settings']['repositories'],[row])
            self.assertNotIn('synthetic-repository-secret',json.dumps(opened.document))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / 'source'
        self.state.mkdir()
        self.enterContext(patch.object(operation_locks, 'private_runtime_dir', return_value=self.root / 'locks'))
        (self.root / 'locks').mkdir()
        profile = self.state / 'software'
        profile.mkdir()
        (profile / 'profile.json').write_text('{"name":"example", "version":1}')
        (profile / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
        (profile / 'profile.md').write_text('Use this software for the project.')
        (profile / '.env.example').write_text('EXAMPLE=public-example')
        self.config = dict(name='source', primary_agent='pi', engine='podman', network='allowlist',
            workspace='/sender/project', working_directory='app', memory='8g', subagents=False,
            image_source='local', local_model_ports=None, advisors={},
            profile=sandbox.load_profile(str(profile)), model_providers=[],
            extra_folders=[{'name': 'reports', 'source': '/sender/reports', 'read_only': True}],
            options={'browser': False, 'git_identity': {'name': 'Sender', 'email': 'sender@example.test'},
                     'web_access': {'enabled': True, 'providers': {'brave': {'has_key': True}}}},
            env_file='/sender/private.env', pi_config='/sender/private-home', uid=1234, gid=1234,
            aws_access={'profile': 'sender-login', 'profile_id': 'a' * 32, 'profile_name': 'Sender account',
                        'region': 'eu-west-1', 'role': 'arn:aws:iam::123456789012:role/test',
                        'grants': [{'Action': 's3:GetObject', 'Resource': 'arn:aws:s3:::example/*'}]})
        (self.state / 'allowlist.txt').write_text('example.test:443\n')
        (self.state / 'private-credentials.json').write_text('MANAGED_SECRET_SENTINEL')
        (self.state / 'editor.json').write_text(json.dumps({**editor_settings.DEFAULTS, 'port': 18234,
                                                          'mode': 'browser', 'allow_uploads': True}))
        self.save()

    def save(self):
        (self.state / 'config.json').write_text(json.dumps(self.config))

    def test_portable_classifies_local_choices_and_keeps_all_explicit_options(self):
        value, requirements = projection.portable(self.config, self.state)
        text = json.dumps(value)
        for private in ('/sender/', 'sender-login', 'Sender account', 'sender@example.test', '18234', 'profile_id'):
            self.assertNotIn(private, text)
        self.assertEqual(value['primary_auth'], 'login')
        self.assertEqual(value['working_directory'], 'app')
        self.assertEqual(value['aws_access']['grants'], self.config['aws_access']['grants'])
        self.assertEqual(requirements, {'extra_folders': [{'name': 'reports', 'read_only': True}],
                                        'aws_access': {'profile': True}})
        self.assertEqual(value['editor'], {'mode': 'browser', 'allow_uploads': True})
        self.assertFalse(value['options']['web_access']['providers']['brave']['has_key'])
        self.assertFalse(value['options']['browser'])
        self.assertEqual(value['options'].keys(), projection.options().keys())
        self.assertTrue(self.config['options']['web_access']['providers']['brave']['has_key'])

    def test_declared_connections_prompts_and_approval_model_survive_export(self):
        from ai_sandbox_factory import prompt_library
        self.config.update(hosted_connections={'azure': {'endpoint': 'https://example.openai.azure.com'},
                                               'amazon-bedrock': {'region': 'eu-west-1', 'method': 'iam'}},
                           ssh={'hosts': [{'alias': 'build', 'hostname': 'build.example.test', 'port': 22,
                                           'user': 'builder', 'host_keys': ['ssh-ed25519 AAAA']}]},
                           advisors={'providers': ['claude'], 'claude_model': 'test-model'})
        self.config['options']['approval_model'] = 'azure/reviewer'
        prompt_file = self.state / prompt_library.SANDBOX_FILE
        prompt_file.parent.mkdir(parents=True)
        prompt_file.write_text(json.dumps({'custom': {'name': 'Project guide', 'text': 'Use the project test suite.'}}))
        self.save()
        transfer.export(self.state, self.root / 'connections.zip')
        with settings_archive.open_settings(self.root / 'connections.zip') as opened:
            value = transfer.inspect(opened)['settings']
            for field in ('ssh', 'hosted_connections', 'advisors'):
                self.assertEqual(value[field], self.config[field])
            self.assertEqual(value['options']['approval_model'], 'azure/reviewer')
            self.assertEqual(value['system_prompt'], {'name': 'Project guide', 'text': 'Use the project test suite.'})
        self.assertEqual(projection.local_copy(self.config, self.state)['options']['approval_model'], 'current')

    def test_native_agent_exports_remain_native_without_host_login_copy(self):
        for agent in ('codex', 'claude', 'agy'):
            self.config.update(primary_agent=agent, primary_auth='copy')
            self.save()
            path = self.root / (agent + '.zip')
            transfer.export(self.state, path)
            with settings_archive.open_settings(path) as opened:
                value = transfer.inspect(opened)['settings']
                self.assertEqual(value['primary_agent'], agent)
                self.assertEqual(value['primary_auth'], 'login')
                self.assertEqual(value['model_providers'], {})

    def test_existing_local_policies_remain_distinct_from_portable_binding(self):
        self.config.update(primary_agent='codex', primary_auth='login')
        local = projection.local_copy(self.config, self.state)
        recipe = projection.saved(self.config, self.state)
        self.assertNotIn('aws_access', local)
        self.assertEqual(local['working_directory'], '.')
        self.assertEqual(local['extra_folders'], self.config['extra_folders'])
        self.assertEqual(recipe['working_directory'], 'app')
        self.assertEqual(recipe['aws_access'], self.config['aws_access'])
        self.assertEqual(recipe['primary_auth'], 'login')
        self.assertEqual(local['primary_auth'], 'copy')
        for value in (local, recipe):
            self.assertNotIn('env_file', value)
            self.assertNotIn('pi_config', value)
            self.assertNotIn('uid', value)

    def test_independent_export_import_with_explicit_recipient_choices(self):
        path = self.root / 'shared.zip'
        result = transfer.export(self.state, path)
        shutil.rmtree(self.state)
        with settings_archive.open_settings(path, expected_digest=result['sha256']) as opened:
            summary = transfer.inspect(opened)
            self.assertEqual(summary['software'], 'example')
            self.assertNotIn('MANAGED_SECRET_SENTINEL', json.dumps(opened.document))
            self.assertEqual((Path(opened.inputs['profile']['path']) / '.env.example').read_text(), 'EXAMPLE=public-example')
            with self.assertRaisesRegex(ValueError, 'reports.*AWS profile'):
                transfer.creation_settings(opened, {'workspace': '/recipient/project'})
            actual = transfer.creation_settings(opened, {'workspace': '/recipient/project', 'extra_folders': [],
                'aws_access': {}, 'options': {'goals': False}, 'editor': {'mode': 'pi'}})
            self.assertEqual(actual['profile'], opened.inputs['profile']['path'])
            self.assertEqual(actual['extra_folders'], [])
            self.assertEqual(actual['aws_access'], {})
            self.assertFalse(actual['options']['browser'])
            self.assertFalse(actual['options']['goals'])
            self.assertTrue(actual['editor']['allow_uploads'])
            self.assertEqual(actual['editor']['mode'], 'pi')

    def test_unknown_private_settings_or_requirements_fail_with_details(self):
        settings, requirements = projection.portable(self.config, self.state)
        with self.assertRaisesRegex(ValueError, 'credential_refs'):
            projection.validate_portable({**settings, 'credential_refs': {'example': 'local-id'}}, requirements)
        with self.assertRaisesRegex(ValueError, 'host paths'):
            projection.validate_portable(settings, {**requirements, 'extra_folders': self.config['extra_folders']})
        with self.assertRaisesRegex(ValueError, 'connection details'):
            projection.validate_portable({**settings, 'editor': {'password_hash': 'secret'}}, requirements)
        for field, value in (('allowlist', []), ('local_model_ports', False), ('options', []), ('aws_access', ''),
                             ('model_providers', []), ('hosted_connections', [])):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                projection.validate_portable({**settings, field: value}, requirements)
        with self.assertRaisesRegex(ValueError, 'local model ports'):
            projection.validate_portable({**settings, 'local_model_ports': ''}, requirements)
        for cwd in ('../escape', '/absolute'):
            with self.subTest(cwd=cwd), self.assertRaisesRegex(ValueError, 'starting directory'):
                projection.validate_portable({**settings, 'working_directory': cwd}, requirements)
        with self.assertRaisesRegex(ValueError, 'apply only to Pi'):
            projection.validate_portable({**settings, 'primary_agent': 'codex', 'model_providers': {'local': {}}}, requirements)

    def test_nested_override_changes_only_selected_options(self):
        settings, _ = projection.portable(self.config, self.state)
        value = projection.merge_import(settings, {'options': {'web_access': {'enabled': False}}})
        self.assertFalse(value['options']['web_access']['enabled'])
        self.assertEqual(value['options']['web_access']['providers'], settings['options']['web_access']['providers'])
        self.assertTrue(settings['options']['web_access']['enabled'])
        self.assertEqual(projection.merge_import(settings, {'editor': 'pi'})['editor'], {'mode': 'pi', 'allow_uploads': True})
        for field in ('options', 'editor'):
            for value in (None, False, []):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, field):
                    projection.merge_import(settings, {field: value})
                with self.subTest(requirement=True, field=field, value=value), self.assertRaisesRegex(ValueError, field):
                    projection.unresolved({'knowledge_embedding': True}, {field: value})

    def test_recipient_bindings_and_legacy_embedding_are_resolved_before_creation(self):
        self.config['options']['knowledge_embedding'] = 'local'
        self.save()
        path = self.root / 'bindings.zip'
        transfer.export(self.state, path)
        with settings_archive.open_settings(path) as opened:
            with self.assertRaisesRegex(ValueError, 'embedding server'):
                transfer.creation_settings(opened, {'extra_folders': [], 'aws_access': {'profile': 'recipient'}})
            bound = transfer.creation_settings(opened, {'extra_folders': [], 'aws_access': {'profile': 'recipient'},
                                                        'options': {'knowledge_embedding': 'off'}})
            self.assertEqual(bound['aws_access'], {**opened.settings['aws_access'], 'profile': 'recipient'})
            for field in ('extra_folders', 'aws_access'):
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                    transfer.creation_settings(opened, {field: None})
            with self.assertRaisesRegex(ValueError, 'profile, role, region'):
                transfer.creation_settings(opened, {'extra_folders': [], 'aws_access': {'region': 'eu-west-2'},
                                                    'options': {'knowledge_embedding': 'off'}})
        with self.assertRaisesRegex(ValueError, 'closed'):
            transfer.inspect(opened)

    def test_field_matrix_covers_lifecycle_writes_and_every_option(self):
        policies = projection.FIELD_POLICY
        classified = set().union(*policies.values())
        self.assertEqual(sum(map(len, policies.values())), len(classified), 'Each field has one policy')
        written = set()
        for name in ('sandbox.py', 'operations.py', 'updating.py', 'container_update_apply.py',
                     'profile_edit.py', 'profile_replacement.py', 'profile_services.py', 'service_data.py'):
            for node in ast.walk(ast.parse((sandbox.ROOT / name).read_text())):
                if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
                        and isinstance(node.value, ast.Name) and node.value.id in ('config', 'updated', 'target', 'original')
                        and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)):
                    written.add(node.slice.value)
                if (isinstance(node, ast.Assign) and any(isinstance(item, ast.Name) and item.id in ('config', 'updated', 'target') for item in node.targets)
                        and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == 'dict'):
                    written.update(key.arg for key in node.value.keywords if key.arg)
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'update'
                        and isinstance(node.func.value, ast.Name) and node.func.value.id in ('config', 'updated', 'target')):
                    written.update(key.arg for key in node.keywords if key.arg)
        self.assertFalse(written - classified, f'Classify these new saved fields: {written - classified}')
        self.assertEqual(set().union(*projection.OPTION_POLICY.values()), projection.options().keys())
        self.assertEqual(projection.STATE_POLICY['other'], 'not exported')

    def test_import_credentials_use_included_routes_and_explicit_installed_choices(self):
        from ai_sandbox_factory import connectors, provider_credentials
        manifest = {'id': 'status', 'version': 1, 'title': 'Status', 'description': 'Service status',
                    'documentation': 'Read status.', 'operations': {'latest': 'https://included.test/latest'}}
        included = connectors._parse(manifest, 'status')
        installed = connectors._parse({**manifest, 'operations': {'latest': 'https://installed.test/latest'}}, 'status')
        added = connectors._parse({**manifest, 'id': 'extra'}, 'extra')
        draft = {'_frozen_inputs': {'connector_manifests': {'status': manifest}}, 'connector_ids': ['status']}
        with patch.object(connectors, 'has_token', return_value=False) as has_token:
            with self.assertRaisesRegex(ValueError, "connector-login status --from-settings '/tmp/shared settings.zip'"):
                transfer.check_start(draft, '/tmp/shared settings.zip', starting=False)
            self.assertEqual(has_token.call_args.args[0].routes, included.routes)
        with patch.object(connectors, 'catalog', return_value=(installed, added)), patch.object(connectors, 'has_token', return_value=True) as has_token:
            draft['connector_ids'] = ['status', 'extra']
            transfer.check_start(draft)
            self.assertEqual([call.args[0].routes for call in has_token.call_args_list], [included.routes, added.routes])
            self.assertEqual(transfer.reviewed_connectors(['extra:latest'], {})['routes'], {'extra': dict(added.routes)})
        draft['connector_ids'] = []
        draft['_hosted_changes'] = {'azure': {'endpoint': 'https://example.openai.azure.com'}}
        transfer.check_start(draft, starting=False)
        with self.assertRaisesRegex(ValueError, 'Azure / Foundry needs credentials'):
            transfer.check_start(draft)
        draft['_hosted_changes']['azure']['credential'] = {'ref': 'selected-key'}
        with patch.object(provider_credentials, 'read', return_value='synthetic') as read:
            transfer.check_start(draft)
            self.assertEqual(read.call_args.args[0], 'selected-key')
        draft['_hosted_changes'] = {'amazon-bedrock': {'region': 'eu-west-1', 'method': 'iam',
                                                      'access_key': 'synthetic', 'secret_key': 'synthetic'}}
        transfer.check_start(draft)
        draft['_hosted_changes']['amazon-bedrock']['credential'] = {'key': 'synthetic'}
        with self.assertRaisesRegex(ValueError, 'different credential flow'):
            transfer.check_start(draft)
        for mixed in ({'ref': 'saved', 'key': 'synthetic'}, {'ref': 'saved', 'label': 'new'},
                      {'ref': 'saved', 'replace': 'another'}):
            draft['_hosted_changes'] = {'azure': {'endpoint': 'https://example.openai.azure.com', 'credential': mixed}}
            with self.assertRaisesRegex(ValueError, 'Choose a saved key or enter a new one'):
                transfer.check_start(draft)

    def test_export_to_creation_chain_survives_source_removal_failure_and_retry(self):
        from ai_sandbox_factory import cli_lifecycle, connectors, creation, model_providers, operations, registry
        provider = self.state / 'model-adapter'
        shutil.copytree(sandbox.ROOT.parent / 'examples/provider', provider)
        self.config['model_providers'] = [dict(name='team', path=str(provider), digest=sandbox.tree_digest(provider),
            manifest=registry.manifest('provider', provider), settings={'model': 'chosen'})]
        self.config['connector_ids'] = ['status']
        directory = self.state / 'connector-manifests'
        directory.mkdir()
        (directory / 'status.json').write_text(json.dumps({'id': 'status', 'version': 1, 'title': 'Status',
            'description': 'Synthetic status', 'documentation': 'Use latest.',
            'operations': {'latest': 'https://source.example.test/latest'}}))
        self.save()
        path = self.root / 'independent.zip'
        transfer.export(self.state, path)
        destination = self.root / 'recipient'
        self.enterContext(patch.object(registry, 'root', return_value=self.root / 'empty-library'))
        workspace = self.root / 'project'
        (workspace / 'app').mkdir(parents=True)
        with settings_archive.open_settings(path) as opened:
            shutil.rmtree(self.state)
            path.unlink()
            values = transfer.creation_settings(opened, {'workspace': str(workspace), 'extra_folders': [],
                                                         'aws_access': {}, 'engine': 'docker'})
            with patch.object(registry, 'resolve', side_effect=AssertionError('Recipient registry must not substitute imported packages')):
                draft = cli_lifecycle.complete_draft(values, SimpleNamespace(name='imported'), staged_inputs=opened.inputs)
                manager = operations.Service(destination)
                def run(arguments, log):
                    with patch.object(sys, 'argv', ['factory', '--state-dir', str(destination), *arguments]):
                        sandbox.main()
                with patch.object(manager, 'run', side_effect=run), patch.object(sandbox, 'choose_engine', return_value='docker'), \
                        patch.object(sandbox.host_platform, 'check_engine', return_value=None), \
                        patch.object(creation, 'resource_conflicts', return_value=creation.ResourceConflicts('docker', None, (), ())), \
                        patch.object(sandbox.os, 'getuid', return_value=1000), patch.object(sandbox.os, 'getgid', return_value=1000), \
                        patch.object(connectors, 'catalog', side_effect=AssertionError('No recipient connector substitution')), \
                        patch.object(connectors, 'require_tokens'):
                    with patch.object(model_providers, 'prepare', side_effect=ValueError('Synthetic adapter setup failure')):
                        with self.assertRaisesRegex((ValueError, SystemExit), 'Synthetic adapter setup failure'):
                            manager.save_configuration(draft, lambda text: None)
                    self.assertFalse((destination / 'imported').exists())
                    manager.save_configuration(draft, lambda text: None)
                    config = manager.config('imported')
                    self.assertEqual(config['model_providers'][0]['name'], 'team')
                    self.assertEqual(config['model_providers'][0]['settings'], {'model': 'chosen'})
                    self.assertEqual(config['working_directory'], 'app')
                    self.assertEqual(dict(connectors.saved(config, destination / 'imported')[0].routes),
                                     {'latest': 'https://source.example.test/latest'})
                    self.assertTrue(config['profile']['imported_setup'])
                    self.assertTrue(Path(config['profile']['path']).is_relative_to(destination))
        self.assertIn('FROM ${BASE_IMAGE}', (Path(config['profile']['path']) / 'Dockerfile').read_text())
        self.assertTrue((Path(config['model_providers'][0]['path']) / 'provider.json').is_file())

    def test_unrestricted_export_keeps_dormant_categories_without_frozen_rules(self):
        self.config['network'] = 'unrestricted'
        self.config['options']['website_groups'] = ['dev-python']
        self.save()
        transfer.export(self.state, self.root / 'unrestricted.zip')
        with settings_archive.open_settings(self.root / 'unrestricted.zip') as opened:
            self.assertEqual(transfer.inspect(opened)['settings']['options']['website_groups'], ['dev-python'])
            self.assertEqual(opened.inputs['website_groups'], {})
            self.assertEqual(opened.settings['allowlist'], '')

    def test_connector_removal_and_narrowing_rebuilds_review_without_registry(self):
        self.config['connector_ids'] = ['status', 'reports']
        self.config['connector_operations'] = {'status': ['latest', 'previous'], 'reports': ['latest']}
        directory = self.state / 'connector-manifests'
        directory.mkdir()
        for identifier in self.config['connector_ids']:
            (directory / (identifier + '.json')).write_text(json.dumps({'id': identifier, 'version': 1,
                'title': identifier, 'description': 'Synthetic status service', 'documentation': 'Use latest.',
                'operations': {'latest': 'https://example.test/latest', 'previous': 'https://example.test/previous'}}))
        self.save()
        path = self.root / 'connectors.zip'
        transfer.export(self.state, path)
        from ai_sandbox_factory import connectors
        with settings_archive.open_settings(path) as opened, patch.object(connectors, 'catalog', side_effect=AssertionError('No registry lookup')):
            value = transfer.creation_settings(opened, {'extra_folders': [], 'aws_access': {}, 'connectors': ['status:latest']})
            self.assertEqual(set(value['connector_review']['routes']), {'status'})
            self.assertEqual(value['connector_review']['operations'], {'status': ['latest']})
            plugin = connectors._parse(opened.inputs['connector_manifests']['status'], 'status')
            self.assertEqual(dict(connectors.permitted_routes(plugin, {'connector_operations': value['connector_review']['operations']})),
                             {'latest': 'https://example.test/latest'})
            value = transfer.creation_settings(opened, {'extra_folders': [], 'aws_access': {}, 'connectors': []})
            self.assertEqual(value['connector_review'], {'routes': {}, 'agent_instructions': {}, 'operations': {}})

    def test_uncommitted_update_is_not_exported_or_recovered_by_export(self):
        (self.state / 'profile-preparation').mkdir()
        journal = self.state / 'profile-preparation/record.json'
        journal.write_text('{"committed":false}')
        with self.assertRaisesRegex(ValueError, 'source.*needs recovery.*ai-sandbox-factory up source'):
            transfer.export(self.state, self.root / 'partial.zip')
        self.assertFalse((self.root / 'partial.zip').exists())
        self.assertTrue(journal.exists())
        journal.write_text('{"committed":true}')
        transfer.export(self.state, self.root / 'committed.zip')
        self.assertTrue(journal.exists(), 'Read-only export must not run recovery cleanup')

    def test_export_respects_an_independent_lifecycle_operation(self):
        script = ('from pathlib import Path\n'
                  'from ai_sandbox_factory import operation_locks, settings_transfer\n'
                  f'operation_locks.private_runtime_dir = lambda: Path({str(self.root / "locks")!r})\n'
                  f'settings_transfer.export(Path({str(self.state)!r}), Path({str(self.root / "busy.zip")!r}))\n')
        with operation_locks.sandbox('source', 'update'):
            child = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30)
        self.assertNotEqual(child.returncode, 0)
        self.assertIn('another Factory operation is using this sandbox', child.stderr)
        self.assertFalse((self.root / 'busy.zip').exists())

    def test_baseline_mismatch_cannot_lookup_other_packages_or_category_rules(self):
        path = self.root / 'shared.zip'
        transfer.export(self.state, path)
        with settings_archive.open_settings(path) as opened:
            original = copy.deepcopy(opened.settings)
            for change, message in (({'model_providers': {'other': {}}}, 'provider selections'),
                    ({'options': {'website_groups': ['dev-python']}}, 'category choices'),
                    ({'advisors': {'providers': ['codex']}}, 'advisor choices'),
                    ({'connectors': ['other']}, 'connector choices')):
                opened.settings = projection.merge_import(original, change)
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                    transfer.inspect(opened)

    def test_unapplied_edits_notice_is_conditional_and_exports_applied_files(self):
        editable = self.root / 'editable'
        shutil.copytree(self.config['profile']['path'], editable)
        self.config['editable_profile'] = {'path': str(editable)}
        self.save()
        self.assertEqual(transfer.export(self.state, io.BytesIO())['notices'], [])
        (editable / 'Dockerfile').chmod(0o664)
        self.assertEqual(transfer.export(self.state, io.BytesIO())['notices'], [])
        (editable / 'empty-directory').mkdir()
        self.assertEqual(transfer.export(self.state, io.BytesIO())['notices'], ['Unapplied container profile edits are not included.'])
        (editable / 'empty-directory').rmdir()
        (editable / 'Dockerfile').write_text('broken pending edit')
        result = transfer.export(self.state, self.root / 'applied.zip')
        self.assertEqual(result['notices'], ['Unapplied container profile edits are not included.'])
        with settings_archive.open_settings(self.root / 'applied.zip') as opened:
            self.assertIn('FROM ${BASE_IMAGE}', (Path(opened.inputs['profile']['path']) / 'Dockerfile').read_text())

    def test_unreadable_editable_comparison_keeps_diagnostic_out_of_shared_file(self):
        editable = self.root / 'private-editable'
        self.config['editable_profile'] = {'path': str(editable)}
        self.save()
        result = transfer.export(self.state, self.root / 'diagnostic.zip')
        self.assertIn(str(editable), result['notices'][0])
        with settings_archive.open_settings(self.root / 'diagnostic.zip') as opened:
            self.assertNotIn(str(editable), json.dumps(opened.document))
            self.assertEqual(opened.notices, [])


if __name__ == '__main__':
    unittest.main()

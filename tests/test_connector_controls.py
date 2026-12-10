"""Exercise browser grant changes using installed manifests and immutable sandbox copies."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import connector_controls, connector_settings, connectors, operations
from ai_sandbox_factory.sandbox_options import write_json


class ConnectorControls(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.state = self.root / 'sandboxes/demo'
        self.state.mkdir(parents=True)
        self.config = {'name':'demo', 'network':'allowlist',
                       'ssh':{'identity_file':'/host/private/identity-file'},
                       'env_file':'/host/private/private-env-file'}
        write_json(self.state / 'config.json', self.config)
        (self.state / 'allowlist.txt').touch()
        self.enterContext(patch('ai_sandbox_factory.registry.root', return_value=self.root / 'registry'))
        self.installed = self.root / 'plugins'
        self.enterContext(patch.object(connectors, 'directory', return_value=self.installed))
        runtime = self.root / 'locks'
        runtime.mkdir()
        self.enterContext(patch('ai_sandbox_factory.operation_locks.private_runtime_dir',return_value=runtime))
        self.plugin = {'id':'test-results', 'version':1, 'title':'Test results', 'description':'Project results.',
                       'documentation':'Use a read-only service token.', 'agent_instructions':'Inspect approved results.',
                       'operations':{'latest':{'url':'https://results.example.test/latest','instructions':'Read the newest result.'},
                                     'archive':'https://results.example.test/archive'}}
        self.install(self.plugin)

    def install(self, plugin):
        folder = self.installed / plugin['id']
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / 'connector.json', plugin)

    def child(self, identifier='test-results'):
        group = connector_controls.describe(self.config, self.state)
        return next(child for child in group['children'] if child['id'] == 'connector:' + identifier)

    def prepare(self, descriptor, **values):
        return connector_controls.prepare(self.config, self.state, descriptor['id'],
                                          {'settings_revision':descriptor['settings_revision'], **values})

    def test_dynamic_catalog_includes_new_services_and_reports_invalid_manifests(self):
        self.install({**self.plugin,'id':'lab-jobs','title':'Lab jobs'})
        self.install({**self.plugin,'id':'bad-plugin','operations':{}})
        with patch.object(connectors, 'has_token', side_effect=AssertionError('read credentials during catalog polling')):
            group = connector_controls.describe(self.config, self.state)
        self.assertIn('connector:lab-jobs', [child['id'] for child in group['children']])
        self.assertTrue(any('bad-plugin' in error for error in group['errors']))
        self.assertNotIn('planned', group)
        descriptor = self.child()
        self.assertEqual(descriptor['status'], 'Off')
        self.assertEqual(descriptor['setup_command'], 'ai-sandbox-factory connector-login test-results')
        self.assertEqual(descriptor['fields'][1]['value'], [])
        self.assertIn('https://results.example.test/latest', json.dumps(descriptor))
        self.assertNotIn('/host/private/', json.dumps(descriptor))

    def test_creation_and_saved_settings_share_explicit_service_grant_preparation(self):
        from ai_sandbox_factory import manager_creation_services
        descriptor = self.child()
        section = {'section': descriptor['id'], 'values': {
            'enabled': True, 'settings_revision': descriptor['settings_revision']}}
        with patch.object(connectors, 'has_token', return_value=True):
            with self.assertRaises(ValueError):
                self.prepare(descriptor, enabled=True)
            with self.assertRaises(ValueError):
                manager_creation_services.apply_sections(dict(self.config), [section], {}, {})
        section['values']['operations'] = ['latest']
        with patch.object(connectors, 'has_token', return_value=False):
            with self.assertRaisesRegex(ValueError, 'connector-login test-results'):
                manager_creation_services.apply_sections(dict(self.config), [section], {}, {})
            # A pending token is validated separately before admission. It does not save a key here.
            section['values']['write_token'] = True
            draft, intents = dict(self.config), {}
            manager_creation_services.apply_sections(draft, [section], {}, intents)
        self.assertEqual(draft['connector_ids'], ['test-results'])
        self.assertEqual(draft['connector_operations'], {'test-results': ['latest']})
        self.assertEqual(intents['connector_tokens:test-results']['routing']['operations'], ['latest'])
        # An unchanged copied grant must remain explicit for the new connection.
        copied = {**self.config, 'connector_ids': ['test-results'],
                  'connector_operations': {'test-results': ['archive']}}
        revision = connector_controls._external(connectors._parse(self.plugin, 'test-results'), copied)['settings_revision']
        with patch.object(connectors, 'has_token', return_value=True):
            manager_creation_services.apply_sections(copied, [
                {'section': descriptor['id'], 'values': {'settings_revision': revision}}], {}, {})
        self.assertEqual(copied['connector_operations'], {'test-results': ['archive']})

    def test_unreadable_builtin_library_preserves_other_connectors(self):
        with patch.object(connectors.ADAPTERS['aws'], 'browser_describe',
                          side_effect=ValueError('Saved profile has invalid JSON at line 6')):
            group = connector_controls.describe(self.config, self.state)
        children = {child['id']:child for child in group['children']}
        self.assertEqual(children['connector:aws']['status'], 'Unavailable')
        self.assertEqual(children['connector:aws']['fields'], [])
        self.assertIn('invalid JSON at line 6', children['connector:aws']['description'])
        self.assertFalse(any('line 6' in error for error in group['errors']))
        self.assertEqual(children['connector:test-results']['status'], 'Off')
        self.assertTrue(children['connector:ssh']['fields'])

    def test_new_grant_preserves_peers_and_checks_reviewed_routes_and_instructions_at_apply(self):
        self.install({**self.plugin,'id':'peer'})
        self.config.update(connector_ids=['peer'], connector_operations={'peer':['archive']})
        connectors.snapshot(['peer'], self.state)
        write_json(self.state / 'config.json', self.config)
        descriptor = self.child()
        with patch.object(connectors, 'has_token', return_value=False):
            with self.assertRaisesRegex(ValueError, 'connector-login test-results'):
                self.prepare(descriptor, enabled=True, operations=['latest'])
        # Stored bearer token contents never become part of the form, review or update request.
        with patch('ai_sandbox_factory.connectors.runtime._saved_token', return_value='synthetic-bearer-token'):
            plan = self.prepare(descriptor, enabled=True, operations=['latest'])
        self.assertNotIn('synthetic-bearer-token', json.dumps([descriptor, plan]))
        changes = plan['changes']
        self.assertEqual(changes['expected_connector_ids'], ['peer'])
        self.assertEqual(changes['connector_operations'], {'peer':['archive'], 'test-results':['latest']})
        self.assertIn('Read the newest result.', json.dumps(plan['instructions']))
        preview = operations.Service(self.state.parent).preview_settings('demo', changes)
        self.assertEqual(preview['runtime_effect'], 'connectors')
        self.assertFalse((self.state/'connector-manifests/test-results.json').exists())
        for key, changed, reason in (
                ('operations', {'latest':'https://changed.example.test/latest'}, 'requests changed'),
                ('agent_instructions', 'Use the updated service.', 'instructions.*changed')):
            with self.subTest(key=key):
                self.install({**self.plugin, key:changed})
                with self.assertRaisesRegex(ValueError, reason):
                    with patch('ai_sandbox_factory.sandbox.inspect', return_value=None):
                        connector_settings.apply(self.config, self.state, changes, None)
                with self.assertRaisesRegex(ValueError, 'Discard edits'):
                    self.prepare(descriptor, enabled=True, operations=['latest'])
        with self.assertRaisesRegex(ValueError, 'connectors for this sandbox changed'):
            connector_settings.proposed_settings({**self.config, 'connector_ids':[],'connector_operations':{}}, changes)

    def test_rotation_uses_the_service_urls_in_the_saved_sandbox(self):
        self.config['connector_ids'] = ['test-results']
        connectors.snapshot(['test-results'], self.state)
        self.assertEqual(self.child()['setup_command'], 'ai-sandbox-factory connector-login test-results --sandbox demo')
        self.install({**self.plugin, 'operations':{'latest':'https://different.example.test/latest'}})
        rotated = self.child()
        self.assertEqual(rotated['setup_command'], 'ai-sandbox-factory connector-login test-results --sandbox demo')
        self.assertNotIn('different.example.test', json.dumps(rotated))
        self.assertEqual(self.prepare(rotated, enabled=False)['changes']['connector_ids'], [])

    def test_builtin_drafts_are_bound_to_ssh_pins_and_aws_profile_contents(self):
        self.config['ssh'] = {'hosts':[{'alias':'build', 'hostname':'build.example.test', 'user':'git',
                                        'port':22, 'host_keys':['ssh-ed25519 AAAA']}]}
        original = self.child('ssh')
        self.config['ssh']['hosts'][0]['host_keys'] = ['ssh-ed25519 BBBB']
        with self.assertRaisesRegex(ValueError, 'Discard edits'):
            self.prepare(original, git_enabled=True, git_name='Builder', git_email='builder@example.test')
        access = {'profile':'fixture','region':'eu-west-1','role':'arn:aws:iam::123456789012:role/Fixture',
                  'grants':[{'Action':'ec2:DescribeRegions','Resource':'*'}],
                  'profile_id':'a'*32,'profile_name':'Deploy'}
        with patch('ai_sandbox_factory.aws_profiles.entries', return_value={access['profile_id']:access}):
            aws = self.child('aws')
        changed = {**access,'region':'us-east-1'}
        with patch('ai_sandbox_factory.aws_profiles.entries', return_value={access['profile_id']:changed}):
            with self.assertRaisesRegex(ValueError, 'Discard edits'):
                self.prepare(aws, access_profile=access['profile_id'])
        with patch('ai_sandbox_factory.aws_profiles.entries', return_value={}):
            self.config['aws_access'] = access
            old = self.child('aws')
            self.config['aws_access'] = changed
            with self.assertRaisesRegex(ValueError, 'Discard edits'):
                self.prepare(old, access_profile='custom', grants=[])

    def test_assigned_connector_edits_saved_routes_and_damaged_snapshot_can_be_revoked(self):
        self.config.update(connector_ids=['test-results'], connector_operations={'test-results':['latest']})
        connectors.snapshot(['test-results'], self.state)
        self.install({**self.plugin,'operations':{'foreign':'https://changed.example.test'}})
        descriptor = self.child()
        self.assertIn('https://results.example.test/archive', json.dumps(descriptor))
        self.assertNotIn('changed.example.test', json.dumps(descriptor))
        with patch.object(connectors, 'has_token', side_effect=AssertionError('existing grant required a new token')):
            plan = self.prepare(descriptor, operations=['archive'])
            self.assertTrue(connector_settings.preview(self.config, self.state, plan['changes']))
            self.assertEqual(plan['changes']['connector_operations'], {'test-results':['archive']})
            self.assertEqual(self.prepare(descriptor, operations=['latest'])['changes'], {})
            (self.state/'connector-manifests/test-results.json').write_text('broken')
            broken = self.child()
            self.assertEqual(broken['status'], 'Configuration unreadable')
            self.assertEqual([field['key'] for field in broken['fields']], ['enabled'])
            changes = self.prepare(broken, enabled=False)['changes']
            self.assertTrue(connector_settings.preview(self.config, self.state, changes))
            self.assertEqual(changes['connector_ids'], [])
            self.assertEqual(changes['connector_operations'], {})

    def test_single_request_defaults_to_an_explicit_grant_and_legacy_grants_show_all_requests(self):
        self.install({**self.plugin, 'id':'network', 'operations':{'apply':'https://result.example.test/apply'}})
        single = self.child('network')
        self.assertEqual(single['fields'][1]['value'], ['apply'])
        with patch.object(connectors, 'has_token', return_value=True):
            changes = self.prepare(single, enabled=True)['changes']
        self.assertEqual(changes['connector_operations'], {'network':['apply']})
        self.config.update(connector_ids=['test-results'])
        connectors.snapshot(['test-results'], self.state)
        legacy = self.child()
        self.assertEqual(legacy['fields'][1]['value'], ['archive', 'latest'])
        self.assertEqual(self.prepare(legacy, operations=['latest','archive'])['changes'], {})
        self.assertEqual(self.prepare(legacy, enabled=False, operations=['archive'])['changes']['connector_operations'], {})

    def test_locked_keyring_error_does_not_reveal_a_stored_token_or_create_a_snapshot(self):
        descriptor = self.child()
        with patch('ai_sandbox_factory.provider_credentials.os_store') as store:
            store.return_value.get_password.side_effect = RuntimeError('secret-diagnostic-canary')
            with self.assertRaisesRegex(ValueError, 'Unlock the system credential store') as error:
                self.prepare(descriptor, enabled=True, operations=['latest'])
        self.assertNotIn('secret-diagnostic-canary', str(error.exception))
        self.assertFalse((self.state/'connector-manifests').exists())

    def test_aws_review_binds_runtime_effect_and_grants_to_the_shared_apply_path(self):
        from ai_sandbox_factory import sandbox
        grant = {'profile':'fixture','region':'eu-west-1','role':'arn:aws:iam::123456789012:role/Fixture',
                 'grants':[{'Action':'ec2:DescribeRegions','Resource':'*'}]}
        service = operations.Service(self.state.parent)
        for effect in ('ready', 'gateway', 'restart', 'replace', 'prepare'):
            with self.subTest(effect=effect), patch.object(sandbox, 'aws_installation', return_value=(effect, {})):
                plan = service.preview_settings('demo', {'aws_access':grant})
                self.assertEqual(plan['runtime_effect'], effect)
                self.assertEqual(plan['changes']['expected_aws_installation'], effect)
                self.assertEqual(plan['changes']['expected_aws_access'], {})
                self.assertEqual(service.preview_settings('demo', plan['changes'])['runtime_effect'], effect)
                if effect == 'restart':
                    self.assertIn('manually installed system packages', ' '.join(plan['notes']))
        with patch.object(sandbox, 'aws_installation', return_value=('restart', {})), patch.object(sandbox, 'build') as build:
            with self.assertRaisesRegex(ValueError, 'sandbox changed while AWS access was open'):
                sandbox.apply_settings(self.config, self.state, plan['changes'], revision=plan['revision'])
            build.assert_not_called()

    def test_schema_and_permissions_reject_unreviewed_inputs(self):
        descriptor = self.child()
        for fields, reason in (
                ({'token':'synthetic'}, 'Remove token'), ({'enabled':'yes'}, 'on or off'),
                ({'enabled':True,'operations':[]}, 'at least one'), ({'enabled':True,'operations':'latest'}, 'list'),
                ({'enabled':True,'operations':['latest','latest']}, 'unique'),
                ({'enabled':True,'operations':['other']}, 'declared')):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, reason):
                self.prepare(descriptor, **fields)
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            connector_controls.prepare(self.config, self.state, 'connector:not-installed', {})
        with self.assertRaisesRegex(ValueError, 'Discard edits'):
            connector_controls.prepare(self.config, self.state, descriptor['id'], {'enabled':True})
        original = copy.deepcopy(self.config)
        self.assertEqual(self.prepare(descriptor, enabled=False)['changes'], {})
        self.assertEqual(self.config, original)

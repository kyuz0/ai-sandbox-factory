"""Built-in browser adapters reuse the host connector grants and validators."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory.connectors.builtin import ADAPTERS
from ai_sandbox_factory import aws_access, aws_profiles, sandbox_ssh
from ai_sandbox_factory.sandbox_options import options


class BuiltinConnectorControls(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='factory-builtin-controls-')
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / 'example'
        self.state.mkdir()
        self.config = {'name': 'example', 'options': options({'goals': False}), 'ssh': {'hosts': []}}
        self.entries = patch.object(aws_profiles, 'entries', return_value={})
        self.entries_mock = self.entries.start()
        self.addCleanup(self.entries.stop)
        self.ssh = ADAPTERS['ssh']
        self.aws = ADAPTERS['aws']
        self.host = {'alias': 'build', 'user': 'developer', 'hostname': 'build.example.test',
                     'port': 22, 'host_keys': ['ssh-ed25519 AAAA']}
        self.access = {'profile': 'research', 'role': 'arn:aws:iam::123456789012:role/Sandbox',
                       'region': 'eu-west-1', 'grants': [{'Action': 'ec2:DescribeRegions', 'Resource': '*'}]}

    def fields(self, adapter):
        return {field['key']: field for field in adapter.browser_describe(self.config, self.state)['fields']}

    def row(self, host=None):
        return {key: value for key, value in (host or self.host).items() if key != 'host_keys'}

    def test_builtin_adapters_expose_data_not_frontend_connector_switches(self):
        for adapter in ADAPTERS.values():
            described = adapter.browser_describe(self.config, self.state)
            for field in described['fields']:
                self.assertTrue({'key', 'label', 'type', 'value', 'choices', 'help', 'depends'} <= field.keys())

    def test_ssh_setup_uses_bound_state_name_and_existing_cli_commands(self):
        self.config.pop('name')
        described = self.ssh.browser_describe(self.config, self.state)
        for command in ('ssh-import-key', 'ssh-unlock', 'ssh-generate-key', 'ssh-public-key'):
            self.assertIn(f'ai-sandbox-factory {command} example', described['setup_command'])

    def test_ssh_rows_exclude_keys_and_have_consistent_condition(self):
        self.config['ssh']['hosts'] = [self.host]
        fields = self.fields(self.ssh)
        self.assertEqual(fields['hosts']['value'], [self.row()])
        self.assertEqual(fields['hosts']['visible_when'], {'source': 'destinations'})
        self.assertEqual(fields['aliases']['visible_when'], {'source': 'aliases'})
        self.assertNotIn('host_keys', json.dumps(fields['hosts']))
        self.assertEqual(fields['git_name']['depends'], 'git_enabled')

    def test_git_only_change_preserves_ssh_pins_and_other_options(self):
        self.config['ssh']['hosts'] = [self.host]
        original = copy.deepcopy(self.config)
        with patch.object(sandbox_ssh, 'trusted_keys', side_effect=AssertionError('must not read known_hosts')):
            result = self.ssh.browser_prepare(self.config, self.state, {
                'git_enabled': True, 'git_name': 'Example Author', 'git_email': 'author@example.test'})
        self.assertEqual(set(result['changes']), {'options'})
        self.assertEqual(result['changes']['options']['git_identity'], {'name': 'Example Author', 'email': 'author@example.test'})
        self.assertFalse(result['changes']['options']['goals'])
        self.assertEqual(self.config, original)

    def test_new_ssh_target_loads_keys_but_unchanged_target_keeps_pins(self):
        self.config['ssh']['hosts'] = [self.host]
        new = {**self.row(), 'alias': 'staging', 'hostname': 'staging.example.test'}
        with patch.object(sandbox_ssh, 'trusted_keys', return_value=['ssh-ed25519 BBBB']) as keys:
            result = self.ssh.browser_prepare(self.config, self.state, {'hosts': [self.row(), new]})
        keys.assert_called_once_with('staging.example.test', 22, str(Path.home() / '.ssh/known_hosts'))
        self.assertEqual(result['changes']['ssh']['hosts'][0], self.host)
        self.assertEqual(result['changes']['ssh']['hosts'][1]['host_keys'], ['ssh-ed25519 BBBB'])

    def test_ssh_import_uses_existing_alias_resolution_and_ignores_hidden_rows(self):
        with patch.object(sandbox_ssh, 'import_aliases', return_value={'hosts': [self.host]}) as aliases:
            result = self.ssh.browser_prepare(self.config, self.state, {
                'source': 'aliases', 'aliases': 'build', 'hosts': [{'not': 'a destination'}]})
        aliases.assert_called_once_with('build')
        self.assertEqual(result['changes']['ssh']['hosts'], [self.host])

    def test_ssh_import_key_only_change_is_explicit_in_review(self):
        self.config['ssh']['hosts'] = [self.host]
        replacement = {**self.host, 'host_keys': ['ssh-ed25519 BBBB']}
        with patch.object(sandbox_ssh, 'import_aliases', return_value={'hosts': [replacement]}):
            result = self.ssh.browser_prepare(self.config, self.state, {'source': 'aliases', 'aliases': 'build'})
        self.assertEqual(result['changes']['ssh']['hosts'], [replacement])
        self.assertEqual(result['summary'], [{'label': 'Trusted SSH host keys · build',
                                             'before': 'ssh-ed25519 AAAA', 'after': 'ssh-ed25519 BBBB',
                                             'type': 'textarea', 'expanded': True, 'choices': []}])

    def test_ssh_explicit_known_hosts_change_refreshes_saved_pins(self):
        self.config['ssh']['hosts'] = [self.host]
        with patch.object(sandbox_ssh, 'trusted_keys', return_value=['ssh-ed25519 BBBB']) as keys:
            result = self.ssh.browser_prepare(self.config, self.state, {'known_hosts': '/new/trusted-hosts', 'refresh_host_keys': True})
        keys.assert_called_once_with(self.host['hostname'], 22, '/new/trusted-hosts')
        self.assertEqual(result['changes']['ssh']['hosts'][0]['host_keys'], ['ssh-ed25519 BBBB'])
        self.assertEqual(result['summary'][0]['label'], 'Trusted SSH host keys · build')
        self.assertTrue(result['summary'][0]['expanded'])

    def test_ssh_refresh_is_available_only_for_existing_destinations(self):
        self.assertNotIn('refresh_host_keys', self.fields(self.ssh))
        self.config['ssh']['hosts'] = [self.host]
        field = self.fields(self.ssh)['refresh_host_keys']
        self.assertFalse(field['value'])
        self.assertEqual(field['visible_when'], {'source': 'destinations'})

    def test_ssh_same_file_key_rotation_requires_explicit_refresh(self):
        self.config['ssh']['hosts'] = [self.host]
        with patch.object(sandbox_ssh, 'trusted_keys', return_value=['ssh-ed25519 BBBB']) as keys:
            self.assertEqual(self.ssh.browser_prepare(self.config, self.state, {})['changes'], {})
            keys.assert_not_called()
            result = self.ssh.browser_prepare(self.config, self.state, {'refresh_host_keys': True})
        keys.assert_called_once_with(self.host['hostname'], 22, str(Path.home() / '.ssh/known_hosts'))
        self.assertEqual(result['changes']['ssh']['hosts'][0]['host_keys'], ['ssh-ed25519 BBBB'])

    def test_ssh_new_target_custom_file_preserves_existing_pins(self):
        self.config['ssh']['hosts'] = [self.host]
        other = {**self.row(), 'alias': 'other', 'hostname': 'other.example.test'}
        def lookup(hostname, port, filename):
            if hostname == self.host['hostname']:
                raise sandbox_ssh.MissingHostKey('Existing host is absent from the custom file.')
            self.assertEqual((hostname, port, filename), ('other.example.test', 22, '/custom/known_hosts'))
            return ['ssh-ed25519 BBBB']
        with patch.object(sandbox_ssh, 'trusted_keys', side_effect=lookup) as keys:
            result = self.ssh.browser_prepare(self.config, self.state, {'hosts': [self.row(), other],
                                                                       'known_hosts': '/custom/known_hosts'})
        self.assertEqual(keys.call_count, 1)
        self.assertEqual(result['changes']['ssh']['hosts'][0], self.host)

    def test_ssh_reordered_keys_are_noop_for_refresh_and_alias_import(self):
        host = {**self.host, 'host_keys': ['ssh-ed25519 BBBB', 'ssh-ed25519 AAAA']}
        self.config['ssh']['hosts'] = [host]
        reordered = {**host, 'host_keys': list(reversed(host['host_keys']))}
        with patch.object(sandbox_ssh, 'trusted_keys', return_value=reordered['host_keys']):
            result = self.ssh.browser_prepare(self.config, self.state, {'refresh_host_keys': True})
        self.assertEqual(result['changes'], {})
        self.assertEqual(result['summary'], [])
        with patch.object(sandbox_ssh, 'import_aliases', return_value={'hosts': [reordered]}):
            result = self.ssh.browser_prepare(self.config, self.state, {'source': 'aliases', 'aliases': 'build'})
        self.assertEqual(result['changes'], {})
        self.assertEqual(self.config['ssh']['hosts'][0]['host_keys'], ['ssh-ed25519 BBBB', 'ssh-ed25519 AAAA'])

    def test_ssh_trims_text_cells_and_reports_row_value_and_constraint(self):
        row = {key: ' ' + value + ' ' if isinstance(value, str) else value for key, value in self.row().items()}
        with patch.object(sandbox_ssh, 'trusted_keys', return_value=['ssh-ed25519 AAAA']):
            result = self.ssh.browser_prepare(self.config, self.state, {'hosts': [row]})
        self.assertEqual(result['changes']['ssh']['hosts'], [self.host])
        for key, value, message in (('port', '', "Port '' must be a whole number from 1 to 65535"),
                                    ('user', 'bad user', "Username 'bad user' must start"),
                                    ('hostname', 'bad host', "Hostname 'bad host' must be an exact")):
            with self.subTest(key=key), self.assertRaises(ValueError) as error:
                self.ssh.browser_prepare(self.config, self.state, {'hosts': [{**self.row(), key: value}]})
            self.assertIn("SSH destination 1 ('build')", str(error.exception))
            self.assertIn(message, str(error.exception))

    def test_ssh_remove_all_and_identity_disable(self):
        self.config['ssh']['hosts'] = [self.host]
        self.config['options']['git_identity'] = {'name': 'Author', 'email': 'author@example.test'}
        result = self.ssh.browser_prepare(self.config, self.state, {'hosts': [], 'git_enabled': False})
        self.assertEqual(result['changes']['ssh'], {'hosts': []})
        self.assertIsNone(result['changes']['options']['git_identity'])

    def test_ssh_noop_does_not_require_current_host_files(self):
        self.config['ssh']['hosts'] = [self.host]
        with patch.object(sandbox_ssh, 'trusted_keys', side_effect=AssertionError('must not read known_hosts')):
            self.assertEqual(self.ssh.browser_prepare(self.config, self.state, {})['changes'], {})

    def test_ssh_row_validation_precedes_host_key_lookup(self):
        for row in ({'alias': 'only'}, {**self.row(), 'port': '22'}, {**self.row(), 'alias': '../key'},
                    {**self.row(), 'port': 0}, {**self.row(), 'hostname': 'bad name'}):
            with self.subTest(row=row), patch.object(sandbox_ssh, 'trusted_keys') as keys, self.assertRaises(ValueError):
                self.ssh.browser_prepare(self.config, self.state, {'hosts': [row]})
            keys.assert_not_called()

    def test_ssh_missing_host_key_error_is_preserved(self):
        with patch.object(sandbox_ssh, 'trusted_keys', side_effect=sandbox_ssh.MissingHostKey('No trusted host key for build.example.test. Verify this host from your host terminal first.')):
            with self.assertRaisesRegex(ValueError, 'build.example.test.*host terminal'):
                self.ssh.browser_prepare(self.config, self.state, {'hosts': [self.row()]})

    def test_ssh_duplicate_destinations_are_rejected(self):
        self.config['ssh']['hosts'] = [self.host]
        with self.assertRaisesRegex(ValueError, 'Duplicate SSH alias'):
            self.ssh.browser_prepare(self.config, self.state, {'hosts': [self.row(), self.row()]})

    def test_ssh_git_validation_is_shared(self):
        with self.assertRaisesRegex(ValueError, 'email'):
            self.ssh.browser_prepare(self.config, self.state, {'git_enabled': True, 'git_name': 'Author', 'git_email': 'invalid'})

    def test_aws_saved_profile_selected_as_complete_snapshot(self):
        saved = {**self.access, 'profile_id': 'a' * 32, 'profile_name': 'Research'}
        self.entries_mock.return_value = {'a' * 32: saved}
        result = self.aws.browser_prepare(self.config, self.state, {'access_profile': 'a' * 32})
        self.assertEqual(result['changes'], {'aws_access': saved})
        self.assertIn(('Research', 'a' * 32), self.fields(self.aws)['access_profile']['choices'])
        self.assertIn('ec2:DescribeRegions *', json.dumps(result['summary']))

    def test_aws_current_uses_assigned_snapshot_not_newer_library_profile(self):
        assigned = {**self.access, 'profile_id': 'a' * 32, 'profile_name': 'Research'}
        self.config['aws_access'] = assigned
        self.entries_mock.return_value = {'a' * 32: {**assigned, 'region': 'us-east-1'}}
        self.assertEqual(self.aws.browser_prepare(self.config, self.state, {'access_profile': 'current'})['changes'], {})
        result = self.aws.browser_prepare(self.config, self.state, {'access_profile': 'a' * 32})
        self.assertEqual(result['changes']['aws_access']['region'], 'us-east-1')
        self.assertEqual(self.config['aws_access']['region'], 'eu-west-1')

    def test_aws_custom_fields_only_show_for_custom_configuration(self):
        self.config['aws_access'] = self.access
        fields = self.fields(self.aws)
        self.assertEqual(fields['access_profile']['value'], 'current')
        for key in ('profile', 'role', 'region', 'grants'):
            self.assertEqual(fields[key]['visible_when'], {'access_profile': 'custom'})
        self.assertEqual(fields['grants']['value'], [{'action': 'ec2:DescribeRegions', 'resource': '*'}])
        facts = self.aws.browser_describe(self.config, self.state)['facts']
        self.assertEqual([fact['value'] for fact in facts], [self.access['role'], 'eu-west-1', 'ec2:DescribeRegions *'])

    def test_aws_custom_changes_are_local_to_sandbox(self):
        self.config['aws_access'] = {**self.access, 'profile_id': 'a' * 32, 'profile_name': 'Research'}
        with patch.object(aws_profiles, 'save', side_effect=AssertionError('must not mutate library')):
            result = self.aws.browser_prepare(self.config, self.state, {'access_profile': 'custom', 'region': 'us-east-1'})
        self.assertEqual(result['changes']['aws_access'], {**self.access, 'region': 'us-east-1'})
        self.assertNotIn('profile_id', result['changes']['aws_access'])
        self.assertEqual(result['summary'][0]['before'], 'Research')
        self.assertEqual(result['summary'][0]['after'], 'Configured for this sandbox')

    def test_aws_review_names_saved_profile_and_expands_grants(self):
        saved = {**self.access, 'profile_id': 'a' * 32, 'profile_name': 'Research'}
        self.entries_mock.return_value = {'a' * 32: saved}
        result = self.aws.browser_prepare(self.config, self.state, {'access_profile': 'a' * 32})
        self.assertEqual(result['summary'][0]['after'], 'Research')
        grants = next(item for item in result['summary'] if item['label'] == 'Allowed actions and resources')
        self.assertEqual(grants['type'], 'textarea')
        self.assertTrue(grants['expanded'])

    def test_aws_library_is_read_once_to_validate_and_resolve_review(self):
        saved = {**self.access, 'profile_id': 'a' * 32, 'profile_name': 'Research'}
        library = {'a' * 32: saved}
        self.entries_mock.return_value = library
        revision = self.aws.browser_describe(self.config, self.state)['settings_revision']
        self.entries_mock.reset_mock()
        self.entries_mock.side_effect = [library, AssertionError('must use the same captured library')]
        result = self.aws.browser_prepare(self.config, self.state, {'access_profile': 'a' * 32}, expected_revision=revision)
        self.entries_mock.assert_called_once_with()
        self.assertEqual(result['changes']['aws_access'], saved)

    def test_builtin_adapter_revisions_reject_stale_edits(self):
        for adapter, key, value, edit in (
                (self.ssh, 'ssh', {'hosts': [self.host]}, {'git_enabled': False}),
                (self.aws, 'aws_access', self.access, {'access_profile': 'off'})):
            with self.subTest(key=key):
                revision = adapter.browser_describe(self.config, self.state)['settings_revision']
                self.config[key] = value
                with self.assertRaisesRegex(ValueError, 'Discard edits'):
                    adapter.browser_prepare(self.config, self.state, edit, expected_revision=revision)

    def test_aws_custom_validates_actions_resources_and_role(self):
        values = {'access_profile': 'custom', **{key: self.access[key] for key in ('profile', 'role', 'region')},
                  'grants': [{'action': 'ec2:DescribeRegions', 'resource': '*'}]}
        self.assertEqual(self.aws.browser_prepare(self.config, self.state, values)['changes'], {'aws_access': self.access})
        for changed in ({'grants': [{'action': 'sts:AssumeRole', 'resource': '*'}]},
                        {'grants': [{'action': 'ec2:*', 'resource': '*'}]}, {'role': 'not-an-arn'},
                        {'grants': [{'action': 'ec2:DescribeRegions'}]}, {'grants': []}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.aws.browser_prepare(self.config, self.state, {**values, **changed})

    def test_aws_iam_resources_with_spaces_are_preserved(self):
        self.config['aws_access'] = self.access
        result = self.aws.browser_prepare(self.config, self.state, {'access_profile': 'custom',
            'grants': [{'action': 's3:GetObject', 'resource': 'arn:aws:s3:::example/a file'}]})
        self.assertEqual(result['changes']['aws_access']['grants'][0]['Resource'], 'arn:aws:s3:::example/a file')

    def test_aws_disconnect_ignores_hidden_custom_fields(self):
        self.config['aws_access'] = self.access
        result = self.aws.browser_prepare(self.config, self.state, {'access_profile': 'off', 'role': 'bad', 'grants': [{}]})
        self.assertEqual(result['changes'], {'aws_access': {}})

    def test_aws_removed_library_profile_has_actionable_error(self):
        with self.assertRaisesRegex(ValueError, 'no longer saved.*Reload'):
            self.aws.browser_prepare(self.config, self.state, {'access_profile': 'a' * 32})

    def test_adapters_reject_unknown_inputs_and_wrong_types(self):
        for adapter, cases in ((self.ssh, ({'git_enabled': 'false'}, {'hosts': 'build'}, {'token': 'secret'})),
                               (self.aws, ({'region': False}, {'grants': 'ec2:DescribeRegions *'}, {'token': 'secret'}))):
            for values in cases:
                with self.subTest(values=values), self.assertRaises(ValueError):
                    adapter.browser_prepare(self.config, self.state, values)

    def test_public_descriptors_exclude_credentials(self):
        self.config.update(ssh={'hosts': [self.host], 'identity_file': '/private/secret-key'},
                           aws_access={**self.access, 'secret': 'synthetic-secret'},
                           primary_auth={'path': '/private/login'})
        for adapter in (self.ssh, self.aws):
            text = json.dumps(adapter.browser_describe(self.config, self.state))
            self.assertNotIn('synthetic-secret', text)
            self.assertNotIn('/private/', text)
            self.assertNotIn('AAAA', text)


if __name__ == '__main__':
    unittest.main()

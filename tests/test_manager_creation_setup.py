"""Creation setup uses the same credential recipients as the supervised native child."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import (creation_workspace, hosted_models, manager_creation_setup as setup,
                                manager_creation_choices, provider_credentials)
from ai_sandbox_factory.sandbox_options import options


class Setup(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.temp / 'config'),
                                                   'XDG_DATA_HOME': str(self.temp / 'data')}))
        self.draft = {'name': 'fixture', 'workspace': str(self.temp / 'project'), 'primary_agent': 'pi',
                      'local_model_ports': '8007', 'model_providers': {'local': {}},
                      'options': options({}), 'editor': {'mode': 'browser'}}
        Path(self.draft['workspace']).mkdir()
        self.values = {'hosted': {'amazon-bedrock': {'access_key': 'fixture-id', 'secret_key': 'fixture-secret'}},
                       'local_model_keys': {'8007': 'local-fixture-key'}}

    def forms(self, **values):
        return manager_creation_choices.flatten(setup.controls(self.draft, [], **values))

    def test_iam_and_local_key_bind_to_native_setup_without_durable_values(self):
        sections = [{'section': 'hosted:amazon-bedrock',
                     'values': {'enabled': True, 'region': 'eu-west-1', 'method': 'iam'}},
                    {'section': 'local-key:8007', 'values': {'credential': 'enter'}}]
        form = self.forms(form_values={sections[0]['section']: sections[0]['values']})['hosted:amazon-bedrock']
        fields = {item['key']: item for item in form['fields']}
        self.assertTrue(fields['secret_key']['secret'])
        self.assertEqual(fields['secret_key']['visible_when'], {'method': 'iam'})
        setup.apply_sections(self.draft, sections, [])
        for row in sections:
            self.assertEqual(setup.public_values(row['section'], row['values'], self.forms()[row['section']]), row['values'])
        with self.assertRaisesRegex(ValueError, 'public'):
            setup.public_values(form['id'], {'secret_key': 'fixture-secret'}, form)
        with self.assertRaisesRegex(ValueError, 'credential|IAM'):
            setup.bind_private(self.draft, {})
        with self.assertRaisesRegex(ValueError, 'outside'):
            setup.bind_private(self.draft, {**self.values, 'repository_tokens': {'other-project': 'fixture-token'}})
        bound = setup.bind_private(self.draft, self.values)
        self.assertEqual(bound.draft['_local_model_keys'], {'8007': {'key': 'local-fixture-key'}})
        self.assertEqual(hosted_models.validate(bound.draft['_hosted_changes']['amazon-bedrock'])['access_key'], 'fixture-id')
        self.assertNotIn('fixture-secret', json.dumps(self.draft))
        self.assertNotIn('local-fixture-key', json.dumps(self.draft))

    def test_saved_key_requires_exact_scope_and_replacement_material(self):
        ref = 'a' * 32
        binding = hosted_models.credential_scope({'provider':'openrouter'})
        record = {'label': 'Fixture key', 'scope': binding}
        def entries(actual):
            return {ref: record} if actual == binding else {}
        self.enterContext(patch.object(provider_credentials, 'entries', autospec=True, side_effect=entries))
        read = self.enterContext(patch.object(provider_credentials, 'read', autospec=True, return_value='first-value'))
        rows = [{'section':'hosted:openrouter', 'values':{'enabled': True, 'credential': ref}}]
        setup.apply_sections(self.draft, rows, [])
        first = setup.bind_private(self.draft, {})
        read.return_value = 'second-value'
        second = setup.bind_private(self.draft, {})
        self.assertNotEqual(first.proof, second.proof)
        self.assertEqual(second.draft['_hosted_changes']['openrouter']['credential'], {'ref':ref})
        with self.assertRaisesRegex(ValueError, 'saved-key'):
            setup.bind_private(self.draft, {'hosted':{'openrouter':'unreviewed-value'}})
        rows[0] = {'section':'hosted:azure', 'values':{'enabled': True, 'endpoint':'https://fixture.example.invalid',
                                                     'credential': ref}}
        with self.assertRaisesRegex(ValueError, 'saved key'):
            setup.apply_sections(self.draft, rows, [])

    def test_private_editor_and_slack_receivers_and_inactive_selection(self):
        rows = [{'section':'editor-connection', 'values':{'address':'127.0.0.1', 'set_password': True}},
                {'section':'communications', 'values':{'slack':True, 'set_botToken': True}}]
        setup.apply_sections(self.draft, rows, [])
        supplied = {'editor':{'password':'fixture editor password'}, 'communication_keys':{'botToken':'xoxb-fixture'}}
        bound = setup.bind_private(self.draft, supplied)
        self.assertEqual(bound.draft['_communication_keys'], supplied['communication_keys'])
        self.assertTrue(bound.draft['editor']['password_hash'])
        self.assertNotIn('password_hash', self.draft['editor'])
        with self.assertRaisesRegex(ValueError, 'outside'):
            setup.bind_private(self.draft, {**supplied, 'provider_keys':{'disabled-plugin':'unused'}})
        self.assertNotIn('xoxb-', json.dumps(self.draft))


class Workspace(unittest.TestCase):
    def test_nested_creation_only_after_review_and_no_adoption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / 'new' / 'project'
            selected, receipt = creation_workspace.requested(str(path), mkdir=True)
            creation_workspace.check(selected, receipt)
            self.assertFalse(path.parent.exists())
            creation_workspace.create(selected, receipt)
            (path / 'work').write_text('preserve')
            with self.assertRaisesRegex(ValueError, 'changed'):
                creation_workspace.create(selected, receipt)
            self.assertEqual((path / 'work').read_text(), 'preserve')

    def test_parent_replacement_preserves_new_owner_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            parent = root / 'selected'
            parent.mkdir()
            path = parent / 'new'
            selected, receipt = creation_workspace.requested(str(path), mkdir=True)
            parent.rename(root / 'old')
            parent.mkdir()
            with self.assertRaisesRegex(ValueError, 'changed'):
                creation_workspace.create(selected, receipt)
            self.assertFalse(path.exists())

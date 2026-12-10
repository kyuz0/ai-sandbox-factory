"""Slack permission forms use the existing public option and network owners."""
import json
import secrets
import unittest
from unittest.mock import patch

from ai_sandbox_factory import communications, sandbox, settings_batch, settings_controls
from ai_sandbox_factory.sandbox_options import options, write_json
import test_manager as fixture


class Communications(fixture.ManagerFixture, unittest.TestCase):
    def test_pi_host_category_exposes_only_permission_without_credentials(self):
        matches = [row for row in self.app.settings('example')['controls'] if row['id'] == 'communications']
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]['category'], 'communications')
        self.assertEqual([row['key'] for row in matches[0]['fields']], ['slack'])
        self.assertNotIn('communications', [row['id'] for row in settings_controls.describe(self.config, self.state)])
        self.assertNotIn('communications', [row['id'] for row in settings_controls.describe_host({**self.config, 'primary_agent': 'codex'}, self.state)])

    def test_combined_serialized_apply_reaches_native_permissions_and_network_policy(self):
        plan = settings_batch.prepare_forms(self.app.service, 'example', [
            {'section': 'communications', 'values': {'slack': True}},
            {'section': 'features', 'values': {'goals': False}},
            {'section': 'resources', 'values': {'memory': '12g'}}])
        plan = json.loads(json.dumps(plan))
        received = []

        def apply(config, state, changes, *, apply_gate=None):
            final = {**config, **changes}
            selected = options(final['options'])
            received.append(communications.settings(selected['communications']))
            self.assertIn('slack.com', sandbox.network_policy(final, []))
            self.assertFalse(selected['goals'])
            write_json(state / 'config.json', final)

        with patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply):
            result = settings_batch.execute(self.state, plan, plan['revision'], secrets.token_hex(16), 0)
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(received, [{'slack': True}])
        self.assertEqual(self.app.service.config('example')['memory'], '12g')
        disabled = settings_controls.prepare(self.app.service.config('example'), self.state, 'communications', {'slack': False})
        self.assertEqual(disabled['changes']['options']['communications'], {'slack': False})
        self.assertNotIn('slack.com', sandbox.network_policy({'options': disabled['changes']['options']}, []))

    def test_private_or_invalid_values_are_rejected_and_saved_drafts_are_preserved(self):
        body = {'id': secrets.token_hex(16), 'instance': self.generation(), 'revision': 0,
                'sections': [{'section': 'communications', 'values': {'slack': True}}]}
        saved = self.app.save_draft('example', body)
        for values in ({'slack': True, 'botToken': 'xoxb-synthetic-private'},
                       {'slack': True, 'userToken': 'xoxp-synthetic-private'}, {'slack': 'yes'}):
            with self.subTest(values=list(values)), self.assertRaises(ValueError) as error:
                self.app.save_draft('example', {**body, 'revision': saved['revision'],
                    'sections': [{'section': 'communications', 'values': values}]})
            self.assertNotIn('xoxb-synthetic-private', str(error.exception))
            self.assertNotIn('xoxp-synthetic-private', str(error.exception))
        self.assertEqual(self.app.draft(saved['id']), saved)
        for field in ('botToken', 'userToken'):
            with self.assertRaises(ValueError):
                settings_controls.prepare(self.config, self.state, 'communications', {field: 'synthetic-private'})
        with self.assertRaisesRegex(ValueError, 'only to Pi'):
            settings_controls.prepare({**self.config, 'primary_agent': 'codex'}, self.state, 'communications', {'slack': True})
        write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex'})
        with self.assertRaises(ValueError):
            self.app.save_draft('example', {**body, 'revision': saved['revision']})
        self.assertEqual(self.app.draft(saved['id']), saved)

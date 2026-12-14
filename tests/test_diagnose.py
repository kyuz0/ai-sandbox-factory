import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, call

from ai_sandbox_factory import diagnose, operations, sandbox


class Diagnosis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'example'
        self.state.mkdir()
        self.config = dict(name='example', workspace=str(self.root), engine='podman',
                           network='unrestricted', local_model_ports='8000', local_model_gateway=True)
        (self.state / 'config.json').write_text(json.dumps(self.config))
        self.policy = self.state / 'squid.conf'
        self.old = sandbox.squid_config([('example.org', 443)])
        self.policy.write_text(self.old)
        self.running = {'Id': 'a' * 64, 'State': {'Running': True}}

    def test_restricted_rule_without_gateway_needs_review(self):
        config = dict(self.config, network='allowlist', local_model_ports=None, local_model_gateway=False)
        (self.state / 'allowlist.txt').write_text('local-model.internal:5003\n')
        with patch.object(sandbox, 'inspect', autospec=True, return_value=None):
            result = diagnose.check(config, self.state)
        self.assertRegex(' '.join(result['issues']), 'local-model.internal:5003.*disabled.*Request')
        self.assertFalse(result['repair'])

    def test_old_website_policy_repaired_without_crash_or_allowlist(self):
        inode = self.policy.stat().st_ino
        with patch.object(sandbox, 'restart_existing', autospec=True) as restart, \
                patch.object(sandbox, 'wait_gateway', autospec=True):
            self.assertTrue(sandbox.restore_local_policy(self.config, self.state, self.running))
            self.assertFalse(sandbox.restore_local_policy(self.config, self.state, self.running))
            restart.assert_called_once_with(self.config, sandbox.names(self.config)[1])
        self.assertEqual(self.policy.stat().st_ino, inode)
        self.assertEqual(self.policy.read_text(), sandbox.squid_config([('local-model.internal', 8000)]))

    def test_restricted_policy_preserved_and_stopped_gateway_stays_stopped(self):
        with patch.object(sandbox, 'restart_existing', autospec=True) as restart:
            for config in (dict(self.config, network='allowlist'), dict(self.config, local_model_gateway=False)):
                self.assertFalse(sandbox.restore_local_policy(config, self.state, self.running))
                self.assertEqual(self.policy.read_text(), self.old)
            sandbox.restore_local_policy(self.config, self.state, {'State': {'Running': False}})
            restart.assert_not_called()
        self.assertIn('port 8000', self.policy.read_text())

    def test_failed_restart_restores_policy(self):
        with patch.object(sandbox, 'restart_existing', autospec=True) as restart, \
                patch.object(sandbox, 'wait_gateway', side_effect=ValueError('unavailable')):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                sandbox.restore_local_policy(self.config, self.state, self.running)
            self.assertEqual(restart.call_args_list, [call(self.config, sandbox.names(self.config)[1])] * 2)
        self.assertEqual(self.policy.read_text(), self.old)

    def test_policy_and_stopped_gateway_reported_independently(self):
        service = operations.Service(self.root)
        self.addCleanup(service.close)
        with patch.object(sandbox, 'inspect', autospec=True,
                          side_effect=[self.running, {'State': {'Running': False}}, self.running]), \
                patch.object(diagnose, '_probe', return_value=True):
            result = service.diagnose('example')
        self.assertEqual(result['repair'], ['policy', 'gateway'])
        self.assertEqual(self.policy.read_text(), self.old)

    def test_offline_gateway_alert_reaches_only_affected_running_workspaces(self):
        record = dict(config=self.config, dev='running', proxy='exited')
        self.assertIn('diagnose', [item.action for item in operations.sandbox_alerts(record)])
        for other in (dict(record, dev='exited'), dict(record, proxy='running'),
                      dict(record, config=dict(self.config, local_model_gateway=False))):
            self.assertNotIn('diagnose', [item.action for item in operations.sandbox_alerts(other)])

    def test_model_down_does_not_trigger_restart(self):
        self.policy.write_text(sandbox.network_policy(self.config, []))
        with patch.object(sandbox, 'inspect', autospec=True, return_value=self.running), \
                patch.object(diagnose, '_probe', side_effect=[True, True, True, True, False]):
            result = diagnose.check(self.config, self.state)
        self.assertFalse(result['repair'])
        self.assertIn('8000', result['issues'][0])

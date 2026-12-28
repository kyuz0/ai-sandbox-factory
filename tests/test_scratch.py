"""Host policy, generation ownership and recovery across the driver boundary."""
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import create_autospec, patch

from ai_sandbox_factory import (host_platform, manager_store, scratch, scratch_dispatch,
                                scratch_gateway, scratch_policy as rules)


class Host(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / ('vm-' + secrets.token_hex(6))
        self.state.mkdir()
        self.config = dict(name=self.state.name, engine='podman', scratch_vm=dict(ports=[3000], allow=['start']))
        (self.state / 'config.json').write_text(json.dumps(self.config))
        (self.state / 'allowlist.txt').write_text('example.org:443\n')
        self.enterContext(patch.object(host_platform, 'private_runtime_dir', return_value=self.root))
        self.capacity = self.enterContext(patch.object(host_platform, 'scratch_capacity', return_value=(8, 24, 16)))
        self.disk = self.enterContext(patch.object(rules.shutil, 'disk_usage'))
        self.disk.return_value.free = 72 * rules.GIB
        self.enterContext(patch.object(host_platform, 'require_scratch'))
        self.driver = create_autospec(scratch.Driver, instance=True, spec_set=True)
        self.enterContext(patch.object(host_platform, 'scratch_driver', return_value=self.driver))
        self.published = self.enterContext(patch.object(scratch_dispatch, 'publish', autospec=True))
        self.enterContext(patch.object(scratch_dispatch, 'pause', autospec=True))
        self.enterContext(patch.object(scratch_dispatch, 'ensure', autospec=True))
        self.driver.inspect.return_value = dict(state='running', ready=True, size=rules.shape(rules.defaults()))

    def apply(self, action, **params):
        return scratch.apply(self.state, scratch.plan(self.state, action, **params))

    def test_strict_schema_and_host_limits(self):
        self.assertEqual(rules.defaults()['allow'], [])
        for extra in (dict(ports=[3128]), dict(ports=[3000, 3000]), dict(internet=1), dict(driver='command'),
                      dict(allow=['resize']), dict(allow=['start', 'start']), dict(memory_gib=True)):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                rules.normalize(extra)
        self.capacity.return_value = (2, 8, 7)
        size = rules.shape(rules.defaults())
        self.assertEqual(size, dict(cpus=1, memory_gib=2, disk_gib=12))
        rules.admit(self.state, size)
        with self.assertRaisesRegex(ValueError, 'together'):
            rules.admit(self.state, size, [size])
        self.disk.return_value.free = 31 * rules.GIB
        with self.assertRaisesRegex(ValueError, '32 GiB'):
            rules.admit(self.state, size)
        rules.admit(self.state, size, allocate=False)
        self.capacity.return_value = (2, 8, 5)
        with self.assertRaisesRegex(ValueError, 'available memory'):
            rules.admit(self.state, size, allocate=False)

    def test_review_bound_to_operation_name_and_current_slot(self):
        plan = scratch.plan(self.state, 'create')
        for change in (dict(automatic=True), dict(summary=[]), dict(params={'cpus': 8})):
            with self.assertRaises(ValueError):
                scratch.apply(self.state, {**plan, **change})
        with self.assertRaises(ValueError):
            scratch.execute(self.state, plan, delegated=True)
        self.driver.prepare.assert_not_called()
        self.apply('create')
        self.apply('delete')
        with self.assertRaisesRegex(ValueError, 'changed'):
            scratch.apply(self.state, plan)
        self.driver.prepare.assert_called_once()
        stale = scratch.plan(self.state, 'create')
        (self.state / 'allowlist.txt').write_text('example.net:443\n')
        with self.assertRaisesRegex(ValueError, 'changed'):
            scratch.apply(self.state, stale)

    def test_creation_status_does_not_claim_browser_identity(self):
        revision = scratch.status(self.state)['revision']
        self.assertFalse((self.state / '.manager-instance').exists())
        manager_store.atomic_json(self.state / '.manager-instance', secrets.token_hex(16))
        self.assertEqual(scratch.status(self.state)['revision'], revision)

    def test_policy_failure_revokes_unconfirmed_automatic_permissions(self):
        scratch_dispatch.ensure.side_effect = [OSError('dispatcher failed'), None]
        with self.assertRaisesRegex(OSError, 'dispatcher failed'):
            self.apply('configure', policy={'allow': ['reset', 'delete']})
        self.assertEqual(scratch.status(self.state)['policy']['allow'], ['start'])

    def test_lost_delete_reply_inspects_without_repeating_the_erase(self):
        self.apply('create')
        self.driver.remove.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.apply('delete')
        self.driver.removed.return_value = False
        self.assertNotEqual(self.apply('recover')['state'], 'absent')
        self.driver.remove.assert_called_once()
        with self.assertRaises(KeyboardInterrupt):
            self.apply('delete')
        self.driver.removed.return_value = True
        self.driver.remove.side_effect = None
        self.assertEqual(self.apply('recover')['state'], 'absent')
        self.assertTrue(self.driver.remove.call_args.kwargs['staged'])

    def test_lost_ssh_publish_reply_preserves_the_published_disk(self):
        self.driver.connect.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.apply('create')
        current = scratch._slot(self.state)
        self.assertNotIn('staging', current)
        self.apply('recover')
        self.assertEqual(scratch._slot(self.state)['generation'], current['generation'])
        self.driver.remove.assert_not_called()

    def test_reset_failure_keeps_previous_generation_and_only_removes_staging(self):
        self.apply('create')
        initial = scratch._slot(self.state)
        self.driver.boot.side_effect = ValueError('failed boot')
        with self.assertRaisesRegex(ValueError, 'failed boot'):
            self.apply('reset')
        self.assertEqual(scratch._slot(self.state)['generation'], initial['generation'])
        staging = self.driver.boot.call_args.args[2]
        self.assertNotEqual(staging, initial['generation'])
        self.driver.remove.assert_called_once_with(self.state, staging, staged=True)
        self.assertEqual(self.published.call_count, 2)

    def test_interrupted_first_boot_blocks_delete_and_does_not_retry(self):
        self.driver.boot.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.apply('create')
        self.assertEqual(scratch.status(self.state)['state'], 'uncertain')
        with self.assertRaises(ValueError):
            scratch.parent_stop(self.config, self.state, delete=True)
        self.assertEqual(self.apply('recover')['state'], 'absent')
        self.driver.boot.assert_called_once()
        self.driver.remove.assert_called_once()

    def test_network_subset_survives_deletion_and_refresh(self):
        self.apply('create')
        for params in ({'ports':[3001]}, {'internet':'off'}, {'ports':[19431]}):
            with self.assertRaises(ValueError):
                self.apply('network', **params)
        self.apply('network', internet=False, ports=[])
        self.driver.disconnect.assert_called_once()
        self.apply('delete')
        result = self.apply('create')
        self.assertFalse(result['internet'])
        self.assertEqual(result['ports'], [])
        self.assertEqual(self.driver.boot.call_args.args[-1], dict(internet=False, ports=[]))
        scratch.started(self.config, self.state)
        self.assertEqual(self.driver.connect.call_args.args[-1], dict(internet=False, ports=[]))

    def test_owner_revocation_and_disk_shrink(self):
        self.apply('create')
        self.driver.inspect.return_value.update(state='stopped', ready=False)
        start = scratch.plan(self.state, 'start')
        self.assertTrue(start['automatic'])
        self.apply('configure', policy={'allow': [], 'internet': False})
        with self.assertRaisesRegex(ValueError, 'changed'):
            scratch.apply(self.state, start)
        with self.assertRaisesRegex(ValueError, 'cannot shrink'):
            self.apply('resize', disk_gib=12)
        with self.assertRaises(ValueError):
            self.apply('network', internet=True)
        self.driver.resize.assert_not_called()

    def test_delegation_churn_and_reserved_slot_across_roots(self):
        for _ in range(3):
            scratch._check_churn(self.state)
        with self.assertRaisesRegex(ValueError, 'seconds'):
            scratch._check_churn(self.state)
        scratch._reserve(self.state, rules.shape(rules.defaults()), allocate=True)
        self.disk.return_value.free = 44 * rules.GIB
        with self.assertRaisesRegex(ValueError, 'free'):
            scratch._reserve(self.root / 'other', rules.shape(rules.defaults()), allocate=True)

    def test_reject_stale_disk_identity(self):
        self.apply('create')
        manager_store.atomic_json(self.state / '.manager-instance', secrets.token_hex(16))
        with self.assertRaisesRegex(ValueError, 'different sandbox'):
            self.apply('delete')
        self.driver.remove.assert_not_called()

    def test_web_subset_omits_internal_routes(self):
        (self.state / 'allowlist.txt').write_text('example.org:443\n10.0.0.8:443\nlocal-model.internal:80\nexample.net:22\n')
        for mode in ('allowlist', 'unrestricted'):
            policy = scratch_gateway.policy({**self.config, 'network': mode}, self.state)
            self.assertNotIn('10.0.0.8', policy)
            self.assertNotIn('example.net', policy)
            self.assertNotIn('local-model.internal', policy)
            self.assertEqual('example.org' in policy, mode == 'allowlist')
            self.assertLess(policy.index('http_access deny scratch_local'), policy.index('http_access allow'))
            self.assertIn('http_access deny scratch_connect !scratch_tls', policy)

    def test_no_resolution_before_authority_check_even_with_literal_rules(self):
        allow = self.state / 'allowlist.txt'
        allow.write_text('1.1.1.1:443\nexample.org:443\n')
        text = scratch_gateway.policy(self.config, self.state)
        self.assertLess(text.index('http_access deny !sandbox_hosts'), text.index('http_access deny scratch_local'))
        self.assertIn('dst -n 1.1.1.1/32', text)
        self.assertNotIn('dst -n 1.1.1.1/32', scratch_gateway.policy(self.config, self.state, ['1.1.1.1']))
        for content in ('', '1.1.1.1:443\n'):
            allow.write_text(content)
            self.assertNotIn('acl scratch_local dst', scratch_gateway.policy(self.config, self.state))

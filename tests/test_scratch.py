"""Host policy, generation ownership and recovery across the driver boundary."""
import asyncio
from functools import partial
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import MagicMock, create_autospec, patch

from ai_sandbox_factory import (host_platform, manager_store, scratch, scratch_bridge, scratch_dispatch,
                                sandbox, scratch_policy as rules, scratch_preview)


class Preview(unittest.TestCase):
    def test_idle_listener_survives_until_relay_removal_or_replacement(self):
        for removed in (True, False):
            with self.subTest(removed=removed), patch.object(scratch_preview, 'RELAY') as relay, \
                    patch('time.monotonic', return_value=0) as clock, \
                    patch.object(scratch_preview.subprocess, 'Popen') as ssh:
                listener, stream = MagicMock(), MagicMock()
                relay.stat.return_value.st_ctime_ns = 1

                def accept():
                    if listener.accept.call_count == 1:
                        clock.return_value += 86400
                        raise TimeoutError
                    if listener.accept.call_count == 2:
                        return stream, None
                    self.assertEqual(listener.accept.call_count, 3)
                    if removed:
                        relay.stat.side_effect = FileNotFoundError
                    else:
                        relay.stat.return_value.st_ctime_ns = 2
                    return stream, None

                listener.accept.side_effect = accept
                scratch_preview.serve(listener, 8080, 1)
                self.assertEqual(listener.accept.call_count, 3)
                ssh.assert_called_once_with(['ssh', '-T', '-W', '127.0.0.1:8080', 'scratch'],
                                            stdin=stream, stdout=stream)


class Relay(unittest.IsolatedAsyncioTestCase):
    async def test_close_while_a_client_keeps_the_connection_open(self):
        clients = set()
        relay = partial(scratch_bridge._stream, command=['cat'], env=None, clients=clients)
        async with await asyncio.start_server(relay, '127.0.0.1', 0) as listener:
            reader, writer = await asyncio.open_connection(*listener.sockets[0].getsockname())
            try:
                writer.write(b'still connected\n')
                self.assertEqual(await asyncio.wait_for(reader.readline(), 5), b'still connected\n')
                await asyncio.wait_for(scratch_bridge._disconnect([listener], clients), 5)
                self.assertEqual(await asyncio.wait_for(reader.read(), 5), b'')
                self.assertFalse(clients)
                self.assertFalse(listener.is_serving())
            finally:
                writer.close()
                await writer.wait_closed()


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
        self.enterContext(patch.object(host_platform, 'require_scratch'))
        self.driver = create_autospec(scratch.Driver, instance=True, spec_set=True)
        self.driver.free_disk_bytes.return_value = 72 * rules.GIB
        self.driver.host_addresses.return_value = []
        self.enterContext(patch.object(host_platform, 'scratch_driver', return_value=self.driver))
        self.published = self.enterContext(patch.object(scratch_dispatch, 'publish', autospec=True))
        self.enterContext(patch.object(scratch_dispatch, 'pause', autospec=True))
        self.enterContext(patch.object(scratch_dispatch, 'ensure', autospec=True))
        self.driver.inspect.return_value = dict(state='running', ready=True, size=rules.shape(rules.defaults()))

    def apply(self, action, **params):
        return scratch.apply(self.state, scratch.plan(self.state, action, **params))

    def test_ssh_requires_a_provisioned_slot_and_no_pending_transition(self):
        self.enterContext(patch('sys.stdin.isatty', return_value=True))
        run = self.enterContext(patch.object(sandbox, 'run'))
        with self.assertRaisesRegex(ValueError, 'create the scratch VM'):
            scratch.ssh(self.state)
        record = dict(generation='a' * 32, pending='reset')
        scratch._store(self.state, record)
        with self.assertRaisesRegex(ValueError, 'unfinished'):
            scratch.ssh(self.state)
        self.driver.ssh_target.assert_not_called()
        run.assert_not_called()
        del record['pending']
        scratch._store(self.state, record)
        self.driver.ssh_target.return_value = 'checked-workspace'
        scratch.ssh(self.state)
        self.driver.inspect.assert_not_called()
        run.assert_called_once_with(['podman', 'exec', '-it', 'checked-workspace', 'ssh', '-t', 'scratch'])

    def test_change_link_before_first_start_only_saves_settings(self):
        self.enterContext(patch.object(host_platform, 'scratch_supported', return_value=True))
        self.enterContext(patch.object(sandbox, 'inspect', return_value=None))
        build = self.enterContext(patch.object(sandbox, 'build'))
        up = self.enterContext(patch.object(sandbox, 'up'))
        path = self.state / 'squid.conf'
        path.write_text(sandbox.network_policy(self.config, [('example.org', 443)]))
        self.apply('configure', policy={'enabled': False})
        self.assertFalse(scratch.status(self.state)['policy']['enabled'])
        self.assertNotIn('name=scratch', path.read_text())
        before = path.read_text()
        scratch_dispatch.ensure.side_effect = [OSError('publish failed'), None]
        with self.assertRaisesRegex(OSError, 'publish failed'):
            self.apply('configure', policy={'enabled': True})
        self.assertEqual(path.read_text(), before)
        self.assertFalse(scratch.status(self.state)['policy']['enabled'])
        scratch_dispatch.ensure.side_effect = None
        self.apply('configure', policy={'enabled': True})
        self.assertTrue(scratch.status(self.state)['policy']['enabled'])
        self.assertIn('name=scratch', path.read_text())
        self.assertIn('example.org', path.read_text())
        build.assert_not_called()
        up.assert_not_called()

    def test_review_first_vm_size_without_allocating_or_changing_grants(self):
        before = scratch.status(self.state)
        planned = scratch.plan(self.state, 'resize', disk_gib=24)
        self.assertFalse(planned['automatic'])
        self.assertIn('No VM will be created', planned['summary'][0])
        with self.assertRaisesRegex(ValueError, 'changed'):
            scratch.execute(self.state, planned, delegated=True)
        self.assertEqual(scratch.status(self.state)['policy'], before['policy'])
        reviewed = scratch.apply(self.state, planned)
        self.assertEqual(reviewed['state'], 'absent')
        self.assertEqual(reviewed['policy'], {**before['policy'], 'disk_gib': 24})
        self.assertEqual(reviewed['size']['disk_gib'], 24)
        self.assertNotEqual(reviewed['revision'], before['revision'])
        with self.assertRaisesRegex(ValueError, 'changed'):
            scratch.apply(self.state, planned)
        self.driver.prepare.assert_not_called()
        self.driver.resize.assert_not_called()
        self.assertEqual(self.apply('resize', disk_gib=12)['size']['disk_gib'], 12)
        self.apply('create')
        self.assertEqual(self.driver.prepare.call_args.args[-1]['disk_gib'], 12)

    def test_inventory_lists_only_provisioned_guests_and_isolates_errors(self):
        self.assertEqual(scratch.inventory(self.root), [])
        self.apply('create')
        row, = scratch.inventory(self.root)
        self.assertEqual((row['name'], row['ready'], row['state']), (self.state.name, True, 'running'))
        other = self.root / ('broken-' + secrets.token_hex(6)) / 'scratch'
        other.mkdir(parents=True)
        (other / 'slot.json').write_text('invalid')
        broken, healthy = scratch.inventory(self.root)
        self.assertEqual(broken['state'], 'uncertain')
        self.assertFalse(broken['ready'])
        self.assertEqual(healthy, row)
        self.apply('delete')
        self.assertEqual(scratch.inventory(self.root), [broken])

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
        self.driver.free_disk_bytes.return_value = 31 * rules.GIB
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

    def test_status_keeps_the_cause_when_recovery_is_required(self):
        import subprocess
        self.apply('create')
        original = self.driver.inspect.return_value
        self.driver.inspect.side_effect = [original, original, subprocess.SubprocessError('probe failed')]
        self.driver.boot.side_effect = ValueError('Cannot start the VM.')
        with self.assertRaisesRegex(ValueError, 'Cannot start the VM'):
            self.apply('reset')
        self.driver.inspect.side_effect = subprocess.SubprocessError('probe failed')
        result = scratch.status(self.state)
        self.assertEqual(result['state'], 'uncertain')
        self.assertFalse(result['ready'])
        for message in ('Cannot start the VM.', 'probe failed', 'Review recovery'):
            self.assertIn(message, result['error'])

    def test_interrupted_network_change_requires_recovery_before_replacing_gateway(self):
        from ai_sandbox_factory import profile_replacement
        self.apply('create')
        self.driver.connect.side_effect = ValueError('Gateway unavailable.')
        with self.assertRaisesRegex(ValueError, 'Gateway unavailable'):
            self.apply('network', ports=[])
        self.driver.inspect.return_value['connected'] = dict(internet=False, ports=[])
        result = scratch.status(self.state)
        self.assertEqual(result['state'], 'uncertain')
        self.assertFalse(result['internet'])
        self.assertIn('Gateway unavailable.', result['error'])
        self.assertIn('Review recovery', result['error'])
        self.assertNotIn('Stop and start', result['error'])
        gateway = sandbox.names(self.config)[1]
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
                self.assertRaisesRegex(ValueError, 'Recover the interrupted scratch VM'):
            with profile_replacement.prepared_services(
                    self.config, self.config.copy(), self.state, replacement_names={gateway}):
                self.fail('An interrupted VM cannot reconnect during replacement or rollback')
        self.assertFalse((self.state / 'profile-preparation').exists())

    def test_interrupted_web_enable_cannot_assume_the_vm_is_still_offline(self):
        self.apply('create')
        self.apply('network', internet=False)
        self.driver.connect.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.apply('network', internet=True)
        with self.assertRaisesRegex(ValueError, 'Recover the interrupted scratch VM'):
            scratch.check_reconnect(self.config, self.state, web_only=True)

    def test_gateway_change_reconnects_only_running_vms_with_web_access(self):
        def changed():
            scratch.reconnect(self.config, self.state, web_only=True)
        changed()
        self.driver.inspect.assert_not_called()
        self.apply('create')
        self.driver.connect.reset_mock()
        changed()
        self.driver.connect.assert_called_once()
        self.assertEqual(self.driver.connect.call_args.args[-1], dict(internet=True, ports=[3000]))
        self.driver.connect.reset_mock()
        self.driver.inspect.return_value['state'] = 'stopped'
        changed()
        self.driver.connect.assert_not_called()
        self.driver.inspect.return_value['state'] = 'running'
        self.apply('network', internet=False)
        self.driver.connect.reset_mock()
        self.driver.inspect.reset_mock()
        changed()
        self.driver.inspect.assert_not_called()
        self.driver.connect.assert_not_called()

    def test_network_review_names_removed_services_without_listing_empty_grants(self):
        self.apply('create')
        review = scratch.plan(self.state, 'network', internet=False, ports=[])
        self.assertIn('The VM will lose access to workspace:3000.', review['summary'])
        self.apply('network', internet=False, ports=[])
        self.assertEqual(rules.connectivity(scratch.status(self.state)), 'Internet off.')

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

    def test_network_rollback_restores_live_gateway_before_guest_reconnect(self):
        self.apply('create')
        path = self.state / 'squid.conf'
        old = sandbox.network_policy(self.config, [('example.org', 443)])
        path.write_text(old)
        current = {'State': {'Running': True}}
        self.enterContext(patch.object(sandbox, 'inspect', return_value=current))
        events = []
        self.enterContext(patch.object(sandbox, 'restart_existing',
                                       side_effect=lambda *_: events.append('restart')))

        def ready(config):
            events.append('ready')
            if path.read_text() != old:
                raise RuntimeError('gateway failed')

        check = self.enterContext(patch.object(sandbox, 'ensure_gateway', side_effect=ready))
        self.driver.connect.side_effect = lambda *_: events.append('connect')
        with self.assertRaisesRegex(RuntimeError, 'gateway failed'):
            sandbox.update_network(self.config, self.state, 'new.example.org:443')
        self.assertEqual(events, ['restart', 'ready', 'restart', 'ready', 'connect'])
        self.assertEqual(path.read_text(), old)
        self.assertEqual((self.state / 'allowlist.txt').read_text(), 'example.org:443\n')

        # A broken VM relay cannot strand the parent on the rejected rules.
        events.clear()
        check.side_effect = lambda *_: events.append('ready')
        self.driver.connect.side_effect = RuntimeError('connect failed')
        self.driver.disconnect.side_effect = [None, RuntimeError('relay failed')]
        with self.assertRaisesRegex(RuntimeError, 'relay failed'):
            sandbox.update_network(self.config, self.state, 'new.example.org:443')
        self.assertEqual(events, ['restart', 'ready', 'restart', 'ready'])
        self.assertEqual(path.read_text(), old)
        self.assertEqual(json.loads((self.state / 'config.json').read_text()), self.config)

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
        self.driver.free_disk_bytes.return_value = 44 * rules.GIB
        with self.assertRaisesRegex(ValueError, 'free'):
            scratch._reserve(self.root / 'other', rules.shape(rules.defaults()), allocate=True)

    def test_reject_stale_disk_identity(self):
        self.apply('create')
        manager_store.atomic_json(self.state / '.manager-instance', secrets.token_hex(16))
        with self.assertRaisesRegex(ValueError, 'different sandbox'):
            self.apply('delete')
        self.driver.remove.assert_not_called()

    def test_public_web_restart_keeps_parent_grants_and_guest_boundaries(self):
        self.enterContext(patch.object(host_platform, 'scratch_supported', return_value=True))
        self.driver.host_addresses.return_value = ['1.1.1.1']
        config = dict(self.config, network='public-web')
        self.assertTrue(sandbox.needs_gateway(config))
        (self.state / 'allowlist.txt').write_text('example.org:443\n10.0.0.8:443\n')
        text = sandbox.local_policy_update(config, self.state)
        self.assertIn('acl host_0 dstdomain -n example.org', text)
        self.assertIn('http_access allow ip_1 port_1 !scratch', text)
        self.assertIn(' 1.1.1.1', text)
        self.assertNotIn('deny !sandbox_hosts', text)
        guard = text.index('http_access deny scratch scratch_local')
        self.assertLess(guard, text.index('http_access allow host_0 port_0'))
        self.assertLess(guard, text.index('http_access allow web_https CONNECT web_resolved'))
        (self.state / 'squid.conf').write_text(text)
        self.assertIsNone(sandbox.local_policy_update(config, self.state))
        self.assertIn('http_access deny scratch scratch_local',
                      sandbox.squid_config([], public_web=True, guest_addresses=[]))

    def test_activity_save_failure_keeps_the_vm_and_disk(self):
        from ai_sandbox_factory import activity_archive
        config = dict(self.config, workspace=str(self.root / 'work'))
        for owner in (sandbox.sandbox_advisors, sandbox.sandbox_ssh, sandbox.inference, sandbox.repository_access):
            self.enterContext(patch.object(owner, 'check_ownership'))
        self.enterContext(patch.object(sandbox, 'inspect', return_value=None))
        self.enterContext(patch.object(sandbox, 'run')).return_value.stdout = ''
        self.apply('create')
        save = self.enterContext(patch.object(activity_archive, 'save', side_effect=OSError('no space')))
        with self.assertRaisesRegex(ValueError, 'Deletion did not start'):
            sandbox._delete(config, self.state, preserve_activity=True)
        save.assert_called_once_with(self.state)
        self.driver.stop.assert_not_called()
        self.assertTrue(scratch.present(self.state))

    def test_guest_shares_web_rules_but_not_private_or_service_routes(self):
        self.enterContext(patch.object(host_platform, 'scratch_supported', return_value=True))
        self.driver.host_addresses.return_value = ['1.1.1.1']
        allow = [('example.org', 443), ('10.0.0.8', 443), ('local-model.internal', 80), ('example.net', 22)]
        for mode in ('allowlist', 'unrestricted'):
            config = {**self.config, 'network': mode}
            self.assertTrue(sandbox.needs_gateway(config))
            policy = sandbox.network_policy(config, allow)
            self.assertIn('acl scratch myportname scratch', policy)
            self.assertIn('http_access deny scratch scratch_connect !scratch_tls', policy)
            self.assertIn('http_access deny scratch !scratch_connect !scratch_http', policy)
            self.assertIn('http_access deny scratch scratch_internal', policy)
            self.assertEqual('example.org' in policy, mode == 'allowlist')
            guard = policy.index('http_access deny scratch scratch_local')
            if mode == 'allowlist':
                self.assertIn('http_access allow ip_1 port_1 !scratch', policy)
                self.assertLess(guard, policy.index('http_access allow host_0 port_0'))
                self.assertLess(policy.index('http_access deny scratch scratch_internal'), guard)
            else:
                self.assertLess(guard, policy.index('http_access allow scratch'))
        policy = sandbox.squid_config(allow, services=[('api.example.org', 443)], guest_addresses=[])
        self.assertIn('http_access allow host_4 port_4 !scratch', policy)

    def test_no_resolution_before_authority_check_even_with_literal_rules(self):
        allow = [('1.1.1.1', 443), ('example.org', 443)]
        text = sandbox.squid_config(allow, guest_addresses=[])
        self.assertLess(text.index('http_access deny !sandbox_hosts'), text.index('http_access deny scratch scratch_local'))
        self.assertIn('dst -n 1.1.1.1/32', text)
        self.assertIn('http_access allow ip_0 port_0 !scratch',
                      sandbox.squid_config(allow, guest_addresses=['1.1.1.1']))
        for ruleset in ([], allow[:1]):
            self.assertNotIn('acl scratch_local dst', sandbox.squid_config(ruleset, guest_addresses=[]))

    def test_existing_gateway_upgrade_preserves_destinations_and_skips_disabled_hosts(self):
        old = sandbox.squid_config([('example.org', 443)])
        (self.state / 'squid.conf').write_text(old)
        supported = self.enterContext(patch.object(host_platform, 'scratch_supported', return_value=True))
        lookup = self.driver.host_addresses
        updated = sandbox.local_policy_update(self.config, self.state)
        self.assertIn('name=scratch', updated)
        self.assertIn('example.org', updated)
        (self.state / 'squid.conf').write_text(updated)
        self.assertIsNone(sandbox.local_policy_update(self.config, self.state))
        lookup.side_effect = OSError('ip missing')
        self.assertNotIn('name=scratch', sandbox.network_policy(self.config, []))
        lookup.reset_mock()
        unrestricted = dict(self.config, network='unrestricted')
        self.assertFalse(sandbox.needs_gateway(dict(unrestricted, scratch_vm={'enabled': False})))
        supported.return_value = False
        self.assertFalse(sandbox.needs_gateway(unrestricted))
        self.assertIsNone(sandbox.local_policy_update(self.config, self.state))
        lookup.assert_not_called()

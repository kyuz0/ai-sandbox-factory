"""UI subscriptions own their processes and never exec on every refresh."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

from ai_sandbox_factory import request_access, request_feed

PRODUCER = '''
import json,sys
value=json.loads(sys.argv[1])
print(json.dumps({'ok':True,'revision':0,'result':[value]}),flush=True)
for line in sys.stdin:
 value.update(json.loads(line))
 print(json.dumps({'ok':True,'revision':1,'result':[value]}),flush=True)
'''


class RequestFeed(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'example'
        self.state.mkdir()
        self.config = {'name': 'example', 'engine': 'podman'}
        self.instance = secrets.token_hex(16)
        request_access._write(request_access.directory(self.state) / 'enrollment.json', {
            'version': 1, 'root': request_access.identity(self.config, self.root), 'name': 'example',
            'instance': self.instance, 'token': secrets.token_urlsafe(32), 'committed': True})
        self.row = {'instance': self.instance, 'state': 'pending', 'id': secrets.token_hex(16), 'intent': 'add_destinations'}
        self.spawned = []
        self.real_spawn = subprocess.Popen
        self.feed = request_feed.Feed(self.root)
        self.addCleanup(self.feed.close)

    def spawn(self, argv, **kw):
        self.assertEqual(argv[:3], ['podman', 'exec', '-i'])
        self.assertEqual(argv[-1], '--watch')
        process = self.real_spawn([sys.executable, '-c', PRODUCER, json.dumps(self.row)], **kw)
        self.spawned.append(process)
        return process

    def wait(self, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.01)
        self.fail('The synthetic request watch did not publish the expected event.')

    def test_cached_initial_and_changed_snapshots_use_one_process_for_repeated_reads(self):
        with patch.object(request_feed.subprocess, 'Popen', side_effect=self.spawn):
            self.wait(lambda: self.feed.snapshot(self.config, self.state)['state'] == 'pending')
            for _ in range(100):
                self.assertEqual(self.feed.snapshot(self.config, self.state)['id'], self.row['id'])
            self.assertEqual(len(self.spawned), 1)
            process = self.spawned[0]
            process.stdin.write(json.dumps({'state': 'cancelled'}) + '\n')
            process.stdin.flush()
            self.wait(lambda: self.feed.snapshot(self.config, self.state)['state'] == 'cancelled')
            self.feed.close()
        self.assertEqual(process.returncode, 0)
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)
        self.assertEqual(self.feed.snapshot(self.config, self.state), {'state': 'none'})

    def test_instance_rotation_cannot_reuse_previous_sandbox_status(self):
        with patch.object(request_feed.subprocess, 'Popen', side_effect=self.spawn):
            self.wait(lambda: self.feed.snapshot(self.config, self.state)['state'] == 'pending')
            value = request_access.enrollment(self.config, self.state)
            value['instance'] = secrets.token_hex(16)
            request_access._write(request_access.directory(self.state) / 'enrollment.json', value)
            self.assertEqual(self.feed.snapshot(self.config, self.state)['state'], 'none')
            self.feed.close()
        self.assertEqual(len(self.spawned), 1)

    def test_shutdown_during_process_creation_reaps_the_late_process(self):
        creating, release, closed = Event(), Event(), Event()
        def blocked(argv, **kw):
            creating.set()
            self.assertTrue(release.wait(10))
            return self.spawn(argv, **kw)
        with patch.object(request_feed.subprocess, 'Popen', side_effect=blocked):
            self.feed.snapshot(self.config, self.state)
            self.assertTrue(creating.wait(10))
            closer = Thread(target=lambda: (self.feed.close(), closed.set()))
            closer.start()
            release.set()
            self.assertTrue(closed.wait(10))
            closer.join()
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self.spawned[0].returncode, 0)
        self.assertEqual(self.feed.snapshot(self.config, self.state), {'state': 'none'})

    def test_unenrolled_or_pending_installation_does_not_start_a_process(self):
        value = request_access.enrollment(self.config, self.state)
        value['committed'] = False
        request_access._write(request_access.directory(self.state) / 'enrollment.json', value)
        with patch.object(request_feed.subprocess, 'Popen') as spawn:
            self.assertEqual(self.feed.snapshot(self.config, self.state), {'state': 'none'})
            (request_access.directory(self.state) / 'enrollment.json').unlink()
            self.assertEqual(self.feed.snapshot(self.config, self.state), {'state': 'none'})
        spawn.assert_not_called()

    def test_last_sandbox_removal_closes_watch_but_feed_can_accept_a_new_sandbox(self):
        with patch.object(request_feed.subprocess, 'Popen', side_effect=self.spawn):
            self.wait(lambda: self.feed.snapshot(self.config, self.state)['state'] == 'pending')
            self.feed.retain([])
            self.assertEqual(self.spawned[0].returncode, 0)
            self.wait(lambda: self.feed.snapshot(self.config, self.state)['state'] == 'pending')
            self.assertEqual(len(self.spawned), 2)
            self.feed.close()


    def test_shutdown_owns_stream_disposal_even_with_an_incomplete_watch_line(self):
        from threading import get_ident
        closed_by = []
        close = request_feed.Watch.close_process
        def dispose(process):
            closed_by.append(get_ident())
            close(process)
        def partial(argv, **kw):
            process = self.real_spawn([sys.executable,'-c',
                'import sys;sys.stdout.write("{\\\"ok\\\":");sys.stdout.flush();sys.stdin.read()'], **kw)
            self.spawned.append(process)
            return process
        with patch.object(request_feed.subprocess, 'Popen', side_effect=partial), \
             patch.object(request_feed.Watch, 'close_process', side_effect=dispose):
            self.feed.snapshot(self.config, self.state)
            self.wait(lambda: bool(self.spawned))
            self.feed.close()
        self.assertEqual(len(closed_by), 1)
        self.assertNotEqual(closed_by[0], get_ident())
        self.assertEqual(self.spawned[0].returncode, 0)

    def test_cached_applying_status_recovers_only_after_lifecycle_owner_releases(self):
        from unittest.mock import Mock
        from ai_sandbox_factory import operation_locks, operations, settings_requests
        locks = self.root / 'locks'; locks.mkdir()
        service = operations.Service(self.root)
        self.addCleanup(service.close)
        feed = service._request_feed = Mock()
        applying = {'state':'applying', 'id':self.row['id']}
        feed.snapshot.return_value = applying
        with patch.object(operation_locks, 'private_runtime_dir', return_value=locks), \
             patch.object(settings_requests.Requests, 'show', return_value={'state':'none'}) as show:
            with operation_locks.sandbox('example', 'apply'):
                self.assertEqual(service.request_status(self.config, self.state), applying)
                show.assert_not_called()
            self.assertEqual(service.request_status(self.config, self.state)['state'], 'none')
            show.assert_called_once_with('example', self.row['id'])
            feed.snapshot.return_value = {'state':'none'}
            service.request_status(self.config, self.state)
            self.assertEqual(show.call_count, 1)


    def test_non_object_watch_snapshot_is_reported_and_reconnects(self):
        def malformed_then_valid(argv, **kw):
            if not self.spawned:
                process = self.real_spawn([sys.executable,'-c','import sys;print("[]",flush=True);sys.stdin.read()'], **kw)
                self.spawned.append(process)
                return process
            return self.spawn(argv, **kw)
        with patch.object(request_feed.subprocess, 'Popen', side_effect=malformed_then_valid):
            self.wait(lambda: self.feed.snapshot(self.config,self.state)['state'] == 'unavailable')
            self.assertIn('JSON must be an object', self.feed.snapshot(self.config,self.state)['message'])
            self.assertIn('Received: []', self.feed.snapshot(self.config,self.state)['message'])
            self.wait(lambda: self.feed.snapshot(self.config,self.state)['state'] == 'pending')
            self.feed.close()
        self.assertEqual(len(self.spawned), 2)
        self.assertTrue(all(process.returncode == 0 for process in self.spawned))


class FeedQuit(unittest.IsolatedAsyncioTestCase):
    async def test_real_quit_keys_close_the_owned_request_watch(self):
        from ai_sandbox_factory import operations
        from ai_sandbox_factory.sandbox_tui import Cockpit
        from test_tui import FakeService
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(root / 'config'),
                                                  'SANDBOX_REGISTRY_DIR': str(root / 'packages')}))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        self.enterContext(patch('ai_sandbox_factory.host_platform.setup_issues', autospec=True, return_value=[]))
        state = root / 'example'
        state.mkdir()
        config = {'name': 'example', 'engine': 'podman'}
        instance = secrets.token_hex(16)
        request_access._write(request_access.directory(state) / 'enrollment.json', {
            'version': 1, 'name': 'example', 'root': request_access.identity(config, root),
            'instance': instance, 'token': secrets.token_urlsafe(32), 'committed': True})
        row = {'instance': instance, 'state': 'pending', 'id': secrets.token_hex(16), 'intent': 'add_destinations'}
        spawn = subprocess.Popen
        for key in ('q', 'ctrl+q'):
            with self.subTest(key=key):
                manager = operations.Service(root)
                processes = []
                def launch(argv, **kw):
                    process = spawn([sys.executable, '-c', PRODUCER, json.dumps(row)], **kw)
                    processes.append(process)
                    return process
                fake = FakeService([])
                fake.close = manager.close
                app = Cockpit(root, fake)
                with patch.object(request_feed.subprocess, 'Popen', side_effect=launch):
                    async with app.run_test() as pilot:
                        deadline = time.monotonic() + 10
                        while manager.request_status(config, state)['state'] != 'pending' and time.monotonic() < deadline:
                            await asyncio.sleep(.01)
                        self.assertEqual(manager.request_status(config, state)['state'], 'pending')
                        await pilot.press(key)
                self.assertTrue(manager._closed)
                self.assertEqual(len(processes), 1)
                self.assertEqual(processes[0].returncode, 0)
                self.assertEqual(manager.request_status(config, state), {'state': 'none'})


if __name__ == '__main__':
    unittest.main()

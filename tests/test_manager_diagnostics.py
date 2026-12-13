"""Native troubleshooting identity, bounded output and cancellation contracts."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import cli_management, container_logs, manager_diagnostics, manager_http, manager_lifecycle, operation_locks, sandbox
from test_manager import ManagerFixture


class Diagnostics(ManagerFixture, unittest.TestCase):
    def test_diagnose_requires_current_instance_and_cannot_execute_repairs(self):
        current = self.app.instance(self.state)
        with patch.object(self.app.service, 'diagnose', autospec=True) as check:
            for request in ({}, {'instance': 'old'}, {'instance': current, 'repair': True}):
                with self.assertRaises(ValueError):
                    self.app.diagnose('example', request)
            check.assert_not_called()
            self.app.diagnose('example', {'instance': current})
            check.assert_called_once_with('example')

    def test_projection_uses_native_container_roles_and_preserves_guide_as_text(self):
        profile = self.root / 'profile'
        profile.mkdir()
        (profile / 'start-here.md').write_text('<script>not executed</script>\n\nProfile instructions')
        self.config['profile']['path'] = str(profile)
        from ai_sandbox_factory.sandbox_options import write_json
        write_json(self.state / 'config.json', self.config)
        rows = sandbox.describe_containers(self.config, {sandbox.names(self.config)[0]: 'running'}, self.state)
        record = {'name': 'example', 'config': self.config, 'containers': rows,
                  'settings_request': {'id': 'request-1', 'attention': True, 'state': 'pending', 'label': 'Web Search'},
                  'internal_secret': 'synthetic-never-public'}
        with patch.object(self.app.service, 'inventory', autospec=True, return_value=[record]) as inventory:
            result = self.app.diagnostics('example')
        inventory.assert_called_once_with(recover_requests=False)
        self.assertEqual(result['containers'], rows)
        self.assertEqual(result['profile']['guide'], (profile / 'start-here.md').read_text())
        self.assertEqual(result['alerts'][0]['title'], 'Settings request')
        self.assertNotIn('synthetic-never-public', json.dumps(result))
        (profile / 'start-here.md').write_bytes(b'\xff')
        with patch.object(self.app.service, 'inventory', autospec=True, return_value=[record]):
            result = self.app.diagnostics('example')
        self.assertIn('UTF-8', result['profile']['guide_error'])
        self.assertEqual(result['containers'], rows)
        with patch.object(self.app.service, 'inventory', autospec=True, return_value=[{**record, 'containers': None}]):
            self.assertIsNone(self.app.diagnostics('example')['containers'])
        applied = self.state / 'profile-runtime' / 'applied.json'
        applied.parent.mkdir()
        applied.write_text('{invalid')
        with patch.object(self.app.service, 'inventory', autospec=True, return_value=[record]):
            result = self.app.diagnostics('example')
        self.assertTrue(result['profile']['information_error'])
        self.assertEqual(result['containers'], rows)

    def test_log_target_is_owned_immutable_and_lifecycle_is_released(self):
        instance = self.generation()
        container = sandbox.names(self.config)[0]
        body = {'instance': instance, 'container': container, 'tail': 100}
        with patch.object(manager_lifecycle, 'containers', autospec=True, return_value=[['a' * 64, container, 'running']]), \
                patch.object(sandbox, 'inspect', autospec=True, return_value={'Id': 'a' * 64}), \
                patch.object(manager_diagnostics.host_platform, 'check_engine', autospec=True) as engine:
            command, target = manager_diagnostics.log_target(self.app, 'example', body)
            self.assertEqual(command, ['podman', 'logs', '--tail', '100', 'a' * 64])
            self.assertEqual(target['container_id'], 'a' * 64)
            engine.assert_called_with('podman', None, full=False)
            with self.assertRaisesRegex(ValueError, 'no longer owned'):
                manager_diagnostics.log_target(self.app, 'example', {**body, 'container': 'another-sandbox'})
            with self.assertRaisesRegex(ValueError, 'recreated'):
                manager_diagnostics.log_target(self.app, 'example', {**body, 'instance': 'b' * 32})
        from concurrent.futures import ThreadPoolExecutor
        def independent():
            with operation_locks.sandbox('example', 'test released diagnostic ownership for'):
                return True
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertTrue(pool.submit(independent).result(5))
        for change in ({'tail': True}, {'tail': 1.5}, {'tail': 0}, {'command': 'exec'}, {'instance': None}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                manager_diagnostics.log_target(self.app, 'example', {**body, **change})

    def test_native_command_keeps_cli_follow_and_default_contract(self):
        from types import SimpleNamespace
        args = SimpleNamespace(name='example', container=None, tail=None, follow=True)
        with patch.object(cli_management, 'service', autospec=True, return_value=self.app.service), \
                patch.object(sandbox, 'inspect', autospec=True, return_value={'Id': 'native'}), \
                patch.object(cli_management.subprocess, 'run', autospec=True, return_value=subprocess.CompletedProcess([], 0)) as run:
            cli_management.logs(args)
        run.assert_called_once_with(['podman', 'logs', '--follow', sandbox.names(self.config)[0]])
        with patch.object(sandbox, 'inspect', autospec=True, return_value=None):
            with self.assertRaisesRegex(ValueError, 'does not exist'):
                container_logs.command(self.config, 'missing', tail=100)


class LogReader(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-log-reader-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        from types import SimpleNamespace
        self.app = SimpleNamespace(store=SimpleNamespace(root=self.root))
        self.body = {'instance': 'b' * 32, 'container': 'fixture-container', 'tail': 100}
        self.target = {'name': 'example', **self.body, 'container_id': 'a' * 64}

    def script(self, after):
        return ('import json,os,sys,time\n'
                'json.load(sys.stdin)\n'
                f'print({json.dumps(self.target)!r},flush=True)\n'
                'os.dup2(1,2)\n' + after)

    async def milestone(self, path):
        async with asyncio.timeout(10):
            while not path.exists():
                await asyncio.sleep(.01)
        return int(path.read_text())

    async def test_large_split_header_final_chunks_stderr_and_native_exit_are_preserved(self):
        script = self.script("os.write(1,b'Authorization: Bearer '+b'private-value'*100000+b'\\n')\n"
                             "os.write(1,b'final stdout\\n')\nos.write(2,b'final stderr\\n')\nsys.exit(7)\n")
        with patch.object(manager_diagnostics.host_platform, 'python_command', autospec=True,
                          return_value=[sys.executable, '-I', '-c', script]):
            result = await self.app_logs()
        self.assertEqual(result['exit_status'], 7)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['output'], 'final stdout\nfinal stderr')
        self.assertNotIn('private-value', result['output'])
        self.assertLessEqual(len(result['output'].encode()), manager_lifecycle.DIAGNOSTIC_BYTES)

    async def app_logs(self):
        return await manager_diagnostics.logs(self.app, 'example', self.body)

    async def test_stderr_lookup_warning_does_not_corrupt_successful_header(self):
        script = 'import os\nos.write(2,b"lookup warning\\n")\n' + self.script('print("engine output",flush=True)\n')
        with patch.object(manager_diagnostics.host_platform, 'python_command', autospec=True,
                          return_value=[sys.executable, '-I', '-c', script]):
            result = await self.app_logs()
        self.assertEqual(result['output'], 'engine output')
        self.assertEqual(result['lookup_output'], 'lookup warning')
        self.assertEqual(result['exit_status'], 0)

    async def test_structured_lookup_failure_keeps_bounded_diagnostic_without_late_signal(self):
        script = ('import json,os,sys\njson.load(sys.stdin)\n'
                  'os.write(2,b"Authorization: Bearer "+b"sensitive"*100000+b"\\n")\n'
                  'os.write(2,b"native lookup failed\\n")\n'
                  'print(json.dumps({"error":"Could not select container"}),flush=True)\nsys.exit(2)\n')
        with patch.object(manager_diagnostics.host_platform, 'python_command', autospec=True,
                          return_value=[sys.executable, '-I', '-c', script]), \
                patch.object(manager_diagnostics, 'reap', autospec=True) as reap:
            with self.assertRaisesRegex(ValueError, r'Could not select container \(exit 2\)\nnative lookup failed') as error:
                await self.app_logs()
        self.assertNotIn('sensitive', str(error.exception))
        reap.assert_not_called()

    async def test_window_keeps_complete_boundary_line_and_names_omitted_partial_line(self):
        limit = manager_lifecycle.DIAGNOSTIC_BYTES
        for payload, expected, partial in [(b'x\n' + b'a' * (limit - 1) + b'\n', 'a' * (limit - 1) + '\n', False),
                                            (b'Authorization: Bearer ' + b'x' * (limit * 2), '', True)]:
            stream = asyncio.StreamReader()
            stream.feed_data(payload)
            stream.feed_eof()
            output, truncated, omitted = await manager_diagnostics.window(stream)
            self.assertEqual(output, expected)
            self.assertTrue(truncated)
            self.assertEqual(omitted, partial)

    async def test_cancel_during_lookup_and_during_read_reaps_owned_group(self):
        for before_header in (True, False):
            marker = self.root / str(before_header)
            wait = f'open({str(marker)!r},"w").write(str(os.getpid()))\nwhile True: time.sleep(1)\n'
            script = ('import os,time\n' + wait) if before_header else self.script(wait)
            with self.subTest(before_header=before_header), patch.object(manager_diagnostics.host_platform, 'python_command', autospec=True,
                    return_value=[sys.executable, '-I', '-c', script]):
                task = asyncio.create_task(self.app_logs())
                pid = await self.milestone(marker)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 15)
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    async def test_cancel_during_subprocess_creation_retains_and_reaps_handle(self):
        marker = self.root / 'spawn'
        script = self.script(f'open({str(marker)!r},"w").write(str(os.getpid()))\nwhile True: time.sleep(1)\n')
        original = asyncio.create_subprocess_exec
        attached, release = asyncio.Event(), asyncio.Event()
        handles = []
        async def delayed(*args, **kwargs):
            process = await original(*args, **kwargs)
            handles.append(process)
            attached.set()
            await release.wait()
            return process
        with patch.object(manager_diagnostics.host_platform, 'python_command', autospec=True,
                return_value=[sys.executable, '-I', '-c', script]), \
                patch.object(manager_diagnostics.asyncio, 'create_subprocess_exec', side_effect=delayed):
            task = asyncio.create_task(self.app_logs())
            try:
                await asyncio.wait_for(attached.wait(), 10)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done(), 'Cancellation abandoned creation before receiving its child')
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 15)
        self.assertEqual(len(handles), 1)
        self.assertIsNotNone(handles[0].returncode)
        with self.assertRaises(ProcessLookupError):
            os.kill(handles[0].pid, 0)

    async def test_http_disconnect_and_stop_cancel_active_reader(self):
        from types import SimpleNamespace
        for stop in (False, True):
            entered, finished = asyncio.Event(), asyncio.Event()
            async def read(name, body):
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    finished.set()
            http = manager_http.HTTP(self.root, 'http://127.0.0.1:9876', application=SimpleNamespace(container_logs=read))
            receive = asyncio.Queue()
            request = SimpleNamespace(receive=receive.get)
            task = asyncio.create_task(http.container_logs(request, 'example', self.body))
            await asyncio.wait_for(entered.wait(), 5)
            if stop:
                http.stop_reads()
            else:
                await receive.put({'type': 'http.disconnect'})
            if stop:
                with self.assertRaisesRegex(ValueError, 'stopped this log read'):
                    await asyncio.wait_for(task, 5)
            else:
                self.assertEqual(await asyncio.wait_for(task, 5), {'cancelled': True})
            self.assertTrue(finished.is_set())
            self.assertFalse(http.log_tasks)
            if stop:
                with self.assertRaisesRegex(ValueError, 'stopping'):
                    await http.container_logs(request, 'example', self.body)

    async def test_second_cancellation_and_queued_disconnect_preserve_reader_ownership(self):
        from types import SimpleNamespace
        entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []
        async def read(name, body):
            calls.append(name)
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cleaning.set()
                cleanup = asyncio.create_task(release.wait())
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        continue
        http = manager_http.HTTP(self.root, 'http://127.0.0.1:9876', application=SimpleNamespace(container_logs=read))
        first_receive, second_receive = asyncio.Queue(), asyncio.Queue()
        first = asyncio.create_task(http.container_logs(SimpleNamespace(receive=first_receive.get), 'example', self.body))
        await asyncio.wait_for(entered.wait(), 5)
        second = asyncio.create_task(http.container_logs(SimpleNamespace(receive=second_receive.get), 'example', self.body))
        await second_receive.put({'type': 'http.disconnect'})
        self.assertEqual(await asyncio.wait_for(second, 5), {'cancelled': True})
        self.assertEqual(calls, ['example'], 'Disconnected queued read started another helper')
        first.cancel()
        await asyncio.wait_for(cleaning.wait(), 5)
        first.cancel()
        await asyncio.sleep(0)
        self.assertEqual(len(http.log_tasks), 1)
        self.assertFalse(first.done(), 'Repeated cancellation abandoned the reader cleanup')
        http.stop_reads()
        self.assertEqual(len(http.log_tasks), 1)
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(first, 5)
        self.assertFalse(http.log_tasks)

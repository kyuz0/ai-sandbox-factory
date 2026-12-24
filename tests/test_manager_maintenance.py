"""Reviewed browser maintenance uses Factory's existing operation and lifecycle owners."""
import asyncio
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from ai_sandbox_factory import (browser_editor, browser_shell, container_update_apply,
                                container_updates, editor_settings, manager_jobs, manager_lifecycle,
                                manager_maintenance as maintenance, operation_locks, operations, sandbox)
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class Maintenance(fixture.ManagerFixture, TestCase):
    def setUp(self):
        super().setUp()
        Path(self.config['workspace']).mkdir()
        self.session = 'synthetic session'
        self.container = ['example-container-id', sandbox.names(self.config)[0], 'running']
        self.runtime = patch.object(manager_lifecycle, 'containers', autospec=True, return_value=[self.container]).start()
        self.addCleanup(patch.stopall)
        self.instance = self.app.instance(self.state)

    def review(self, action):
        review = self.app.lifecycle_review('example', {'action': action}, self.session)
        return review, {'review': review['id'], 'instance': review['instance'],
                        'invocation': secrets.token_hex(16), 'confirmation': ''}

    @staticmethod
    def run_worker(store, job, fd):
        manager_lifecycle.execute(store.root, job['id'], os.dup(fd))

    def apply(self, body):
        return self.app.lifecycle_apply('example', body, self.session)

    def test_agent_settings_follow_the_terminal_catalog_and_have_no_empty_areas(self):
        from ai_sandbox_factory import primary_workspace, settings_catalog
        for agent in primary_workspace.AGENTS:
            with self.subTest(agent=agent):
                write_json(self.state / 'config.json', {**self.config, 'primary_agent': agent})
                data = self.app.settings('example')
                expected = settings_catalog.categories(agent)
                self.assertEqual(data['categories'], [{'id': key, 'label': item.label} for key, item in expected.items()])
                areas = {row['id']: row['category'] for row in data['controls']}
                populated = set(areas.values())
                if agent in ('hermes', 'opencode'):
                    self.assertEqual(areas['editor'], 'editor-settings')
                    if agent == 'opencode':
                        self.assertEqual(areas['browser'], 'primary-browser')
                    else:
                        self.assertNotIn('browser', areas)
                    self.assertNotIn('sign_in', data)
                    self.assertEqual(areas['models'], 'models')
                    self.assertNotIn('approvals', areas)
                    self.assertNotIn('skills', areas)
                elif agent != 'pi':
                    self.assertEqual(data['sign_in']['label'], primary_workspace.AGENTS[agent])
                    self.assertEqual(areas['approvals'], 'primary-approvals')
                    self.assertEqual(areas['browser'], 'primary-browser')
                    populated.add('primary-sign-in')
                else:
                    self.assertNotIn('sign_in', data)
                self.assertEqual(populated, set(expected))

    def test_existing_agent_login_is_one_use_and_bound_to_its_instance_and_agent(self):
        from ai_sandbox_factory import manager_creation_followups as setup
        target = {'action': 'primary-login', 'instance': self.instance}
        with self.assertRaisesRegex(ValueError, 'For Pi'):
            maintenance.handoff(self.app, 'example', target)
        with self.assertRaisesRegex(ValueError, 'cannot copy'):
            self.review('primary-import')
        write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex'})
        def command():
            result = maintenance.handoff(self.app, 'example', target)
            return shlex.split(result['command'])[-2:]
        with patch.object(sys.stdin, 'isatty', return_value=True), \
                patch.object(setup.subprocess, 'run', autospec=True, return_value=subprocess.CompletedProcess([], 0)) as run:
            first = command()
            setup.terminal(self.app, *first)
            self.assertEqual(run.call_args.args[0], self.app.service.command('primary-login', 'example'))
            with self.assertRaisesRegex(ValueError, 'no longer available'):
                setup.terminal(self.app, *first)
            second = command()
            write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'claude'})
            with self.assertRaisesRegex(ValueError, 'changed'):
                setup.terminal(self.app, *second)
            with self.assertRaisesRegex(ValueError, 'recreated'):
                maintenance.handoff(self.app, 'example', {**target, 'instance': secrets.token_hex(16)})
            run.assert_called_once()

    def test_copy_primary_sign_in_is_reviewed_and_keeps_private_output_out_of_jobs(self):
        write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex'})
        review, body = self.review('primary-import')
        self.assertIn('Codex', review['summary'][0])
        def copy(service, args, log):
            self.assertTrue(operation_locks.in_use('example'))
            self.assertEqual(args, ['primary-import', 'example'])
            log('synthetic-private-output')
        with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=self.run_worker), \
                patch.object(operations.Service, 'run', autospec=True, side_effect=copy) as run:
            job = self.apply(body)
            self.assertEqual(job['status'], 'succeeded', job)
            self.assertEqual(self.apply(body)['id'], job['id'])
            self.assertNotIn('synthetic-private-output', json.dumps(self.app.job(job['id'])))
            run.assert_called_once()
        with patch.object(maintenance.primary_workspace, 'can_copy_sign_in', return_value=False):
            self.assertFalse(self.app.settings('example')['sign_in']['can_copy'])
            with self.assertRaisesRegex(ValueError, 'cannot copy'):
                self.review('primary-import')

    def test_handoffs_have_exact_quoted_arguments_and_observation_never_opens_a_session(self):
        with patch.object(maintenance.cli_recipes, 'command', autospec=True, return_value=('/path with spaces/factory',)), \
                patch.object(operations.Service, 'run', autospec=True) as run:
            prefix = ['/path with spaces/factory', '--state-dir', str(self.root)]
            for action, commands in [('shell', [['up', 'example'], ['shell', 'example']]),
                                     ('open-cli', [['open', 'example', '--editor', 'cli']])]:
                result = maintenance.handoff(self.app, 'example', {'action': action, 'instance': self.instance})
                self.assertEqual(result['argv'], [prefix + command for command in commands])
                self.assertEqual([shlex.split(command) for command in result['command'].split(' && ')], result['argv'])
                self.assertEqual(result['instance'], self.instance)
            self.assertEqual(maintenance.status(self.app, 'example', {'instance': self.instance})['status'], 'running')
            self.runtime.return_value = []
            self.assertEqual(maintenance.status(self.app, 'example', {'instance': self.instance})['status'], 'missing')
            self.runtime.side_effect = OSError('engine unavailable')
            with self.assertRaisesRegex(OSError, 'engine unavailable'):
                maintenance.status(self.app, 'example', {'instance': self.instance})
            run.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'Choose the agent CLI'):
            maintenance.handoff(self.app, 'example', {'action': 'exec', 'instance': self.instance})
        with self.assertRaisesRegex(ValueError, 'recreated'):
            maintenance.handoff(self.app, 'example', {'action': 'open-cli', 'instance': secrets.token_hex(16)})

    def test_inventory_open_uses_the_current_saved_choice_and_exact_instance(self):
        row = {'name': 'example', 'config': {**self.config, 'private': 'synthetic-private-value'}}
        with patch.object(self.app.service, 'inventory', autospec=True, return_value=[row]):
            browser = self.app.inventory()['sandboxes'][0]
            self.assertEqual((browser['default_client'], browser['instance']), ('browser', self.instance))
            self.assertNotIn('synthetic-private-value', json.dumps(browser))
            selected = {'action': 'saved-cli', 'instance': self.instance}
            with self.assertRaisesRegex(ValueError, 'choice changed'):
                maintenance.handoff(self.app, 'example', selected)
            editor_settings.save(self.state, {'mode': 'pi'}, record_edit=False)
            cli = self.app.inventory()['sandboxes'][0]
            self.assertEqual((cli['default_client'], cli['instance']), ('pi', self.instance))
            result = maintenance.handoff(self.app, 'example', selected)
            self.assertEqual(result['argv'][0][-6:], ['--state-dir', str(self.root), 'open', 'example', '--editor', 'cli'])
            with self.assertRaisesRegex(ValueError, 'recreated'):
                maintenance.handoff(self.app, 'example', {**selected, 'instance': secrets.token_hex(16)})
            self.assertEqual(self.app.store.list('jobs'), [])

    def test_mcp_list_uses_only_the_exact_running_pi_container_and_preserves_diagnostics(self):
        body = {'instance': self.instance, 'container_id': self.container[0]}
        command = ['podman', 'exec', '--workdir', '/workspace', self.container[0], 'pi', 'mcp', 'list', '--json']
        report = {'servers': [{'name': 'My local server', 'state': 'connected', 'tools': ['search'],
                               'transport': '/bin/tool --token synthetic-private'}], 'errors': []}
        with patch.object(sandbox, 'run', autospec=True, return_value=subprocess.CompletedProcess(
                command, 0, stdout=json.dumps(report))) as run:
            result = maintenance.mcp_list(self.app, 'example', body)
            run.assert_called_once_with(command, capture=True, check=False, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.assertIn('My local server: connected', result['output'])
            self.assertNotIn('synthetic-private', result['output'])
            self.assertEqual(self.app.store.list('jobs'), [])
            report['errors'] = ['bad config: synthetic-private']
            run.return_value = subprocess.CompletedProcess(command, 1, stdout=json.dumps(report))
            partial = maintenance.mcp_list(self.app, 'example', body)
            self.assertEqual(partial['exit_code'], 1)
            self.assertIn('MCP configuration errors', partial['output'])
            self.assertNotIn('synthetic-private', partial['output'])
            run.return_value = subprocess.CompletedProcess(command, 9, stdout='Connection refused')
            with self.assertRaisesRegex(ValueError, 'status 9.*valid server report'):
                maintenance.mcp_list(self.app, 'example', body)
            for extra in ({'args': ['other-program']}, {'container_id': 'another-id'}):
                with self.assertRaises(ValueError):
                    maintenance.mcp_list(self.app, 'example', {**body, **extra})
            self.container[2] = 'exited'
            with self.assertRaisesRegex(ValueError, 'no longer running'):
                maintenance.mcp_list(self.app, 'example', body)
            self.container[2] = 'running'
            write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex'})
            with self.assertRaisesRegex(ValueError, 'Pi sandboxes'):
                maintenance.mcp_list(self.app, 'example', body)
            self.assertEqual(run.call_count, 3)

    def test_updates_use_reviewed_native_plan_and_real_cli_receiver_keeps_stopped_state(self):
        self.container[2] = 'exited'
        plan = {'status': 'available', 'revision': 'native-recipe-revision',
                'changes': [{'role': 'gateway', 'label': 'Network gateway'}], 'roles': ['gateway'],
                'workspace': False, 'effects': ['Only the listed Factory helper containers restart.'],
                'unknown': ['SSH applied version']}
        with patch.object(container_updates, 'plan', autospec=True, return_value=plan), \
                patch.object(container_update_apply, 'apply', autospec=True) as update:
            meta = maintenance.metadata(self.app, 'example')
            self.assertEqual(meta['updates'], plan)
            self.assertEqual(meta['status'], 'exited')
            review, body = self.review('container-updates')
            for text in ('Network gateway', 'Only the listed', 'Cannot compare SSH', 'stopped sandbox stays stopped'):
                self.assertIn(text, ' '.join(review['summary']))

            def native_cli(service, args, log):
                self.assertEqual(args, ['update-containers', 'example', '--revision', plan['revision']])
                self.assertTrue(operation_locks.in_use('example'))
                # Feed the command to the real inner CLI after its foreground supervisor's gate.
                with patch.object(sys, 'argv', ['ai-sandbox-factory', '--state-dir', str(service.state),
                                                *args, '--apply-gate', str(self.root / 'test-gate')]):
                    sandbox.main()

            with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=self.run_worker), \
                    patch.object(operations.Service, 'run', autospec=True, side_effect=native_cli), \
                    patch.object(operations.Service, 'start', autospec=True) as start:
                job = self.apply(body)
            self.assertEqual(job['status'], 'succeeded')
            update.assert_called_once_with(self.config, self.state, plan, apply_gate=self.root / 'test-gate')
            start.assert_not_called()
            shutil.rmtree(self.state)
            self.assertEqual(self.apply(body)['id'], job['id'])
            self.assertEqual(self.app.job(job['id'])['status'], 'succeeded')

    def test_stale_or_forged_updates_refuse_effects_before_or_after_admission(self):
        plan = {'status': 'available', 'revision': 'first recipe',
                'changes': [{'label': 'Network gateway'}], 'effects': []}
        with patch.object(container_updates, 'plan', autospec=True, return_value=plan), \
                patch.object(operations.Service, 'run', autospec=True) as effect:
            _, body = self.review('container-updates')
            with self.assertRaisesRegex(ValueError, 'another session'):
                self.app.lifecycle_apply('example', body, 'different session')
            with self.assertRaisesRegex(ValueError, 'exact lifecycle'):
                self.apply({**body, 'roles': ['workspace']})
            plan['revision'] = 'changed recipe'
            with self.assertRaisesRegex(ValueError, 'maintenance operation changed'):
                self.apply(body)
            plan['status'] = 'unknown'
            with self.assertRaisesRegex(ValueError, 'No container update'):
                self.apply(body)
            plan['status'] = 'available'
            _, new = self.review('container-updates')
            def changed_before_start(store, job, fd):
                plan['revision'] = 'third recipe'
                with self.assertRaisesRegex(ValueError, 'maintenance operation changed'):
                    self.run_worker(store, job, fd)
            with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=changed_before_start):
                self.assertEqual(self.apply(new)['status'], 'failed')
            effect.assert_not_called()

    def test_rebuild_tracks_library_or_saved_profile_and_native_rebuild_uses_saved_inputs(self):
        profile = sandbox.load_profile('base')
        write_json(self.state / 'config.json', {**self.config, 'profile': profile})
        with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=self.run_worker), \
                patch.object(operations.Service, 'run', autospec=True) as run, \
                patch.object(operations, 'profile_titles', autospec=True, return_value={'base': 'Base'}) as titles:
            review, body = self.review('rebuild')
            self.assertEqual(review['title'], 'Update sources and recreate')
            self.assertIn('current Library profile base', review['summary'][0])
            titles.return_value = {}
            with self.assertRaisesRegex(ValueError, 'maintenance operation changed'):
                self.apply(body)
            _, fallback = self.review('rebuild')
            self.assertEqual(self.apply(fallback)['status'], 'succeeded')
            self.assertEqual(run.call_args.args[1], ['recreate', 'example', '--profile', profile['path']])
            titles.return_value = {'base': 'Base'}
            self.assertEqual(self.apply(body)['status'], 'succeeded')
            self.assertEqual(run.call_args.args[1], ['recreate', 'example', '--profile', 'base'])
            write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex'})
            review, native = self.review('rebuild')
            self.assertEqual(review['title'], 'Rebuild sandbox')
            self.assertEqual(self.apply(native)['status'], 'succeeded')
            self.assertEqual(run.call_args.args[1], ['recreate', 'example'])

    def test_stop_editor_binds_the_reviewed_process_and_keeps_its_secret_out_of_records(self):
        editor = {'pid': 42, 'container': self.container[0], 'token': 'synthetic process token'}
        with patch.object(browser_editor, 'runtime', autospec=True, return_value=editor), \
                patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=self.run_worker), \
                patch.object(operations.Service, 'run', autospec=True) as run:
            _, body = self.review('stop-editor')
            self.assertNotIn(editor['token'], json.dumps(self.app.store.list('reviews')))
            editor['token'] = 'another process token'
            with self.assertRaisesRegex(ValueError, 'maintenance operation changed'):
                self.apply(body)
            run.assert_not_called()
            _, current = self.review('stop-editor')
            job = self.apply(current)
            self.assertEqual(job['status'], 'succeeded')
            self.assertEqual(run.call_args.args[1], ['browser-editor', 'example', '--stop'])
            self.assertNotIn(editor['token'], json.dumps(self.app.store.list('jobs')))

    def test_live_rebuild_and_lost_terminal_receipt_are_never_run_twice(self):
        write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex'})
        review, body = self.review('rebuild')
        def rebuilding(service, args, log):
            self.assertEqual(args, ['recreate', 'example'])
            with ThreadPoolExecutor(max_workers=1) as reader:
                self.assertEqual(reader.submit(self.app.job, review['id']).result()['status'], 'running')
                self.assertEqual(reader.submit(self.apply, body).result()['id'], review['id'])
                with self.assertRaises(operation_locks.LockBusy):
                    reader.submit(maintenance.status, self.app, 'example', {'instance': self.instance}).result()

        save = manager_jobs.atomic_json
        def fail_terminal(path, value):
            if value.get('status') == 'succeeded':
                raise OSError('synthetic storage failure')
            save(path, value)

        def launch(store, job, fd):
            with patch.object(manager_jobs, 'atomic_json', side_effect=fail_terminal), \
                    self.assertRaisesRegex(OSError, 'synthetic storage failure'):
                self.run_worker(store, job, fd)

        with patch.object(operations.Service, 'run', autospec=True, side_effect=rebuilding) as run, \
                patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=launch):
            job = self.apply(body)
            self.assertEqual(job['status'], 'uncertain')
            self.assertEqual(job['steps'][0]['status'], 'completed')
            self.assertEqual(self.apply(body)['id'], job['id'])
            run.assert_called_once()

    def test_explicit_browser_open_keeps_cli_default_and_binds_link_to_current_preferences(self):
        editor_settings.save(self.state, {'mode': 'pi'}, record_edit=False)
        _, body = self.review('open-browser')
        with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=self.run_worker), \
                patch.object(operations.Service, 'start', autospec=True), \
                patch.object(browser_shell, 'open_editor', autospec=True) as open_editor, \
                patch.object(sandbox, 'inspect', autospec=True, return_value={'Id': self.container[0], 'State': {'Running': True}}), \
                patch.object(browser_editor, 'runtime', autospec=True, return_value={'container': self.container[0]}), \
                patch.object(browser_shell, 'origin', autospec=True, return_value='http://127.0.0.1:2345'), \
                patch.object(browser_shell, 'control', autospec=True, return_value='http://127.0.0.1:2345/#pair=' + secrets.token_urlsafe(32)) as pair:
            job = self.apply(body)
            self.assertEqual(job['status'], 'succeeded')
            open_editor.assert_called_once_with(self.config, self.state, background=True, open_tab=False)
            self.assertEqual(editor_settings.load(self.state)['mode'], 'pi')
            self.assertEqual(self.app.editor_link(job['id'])['url'], pair.return_value)
            editor_settings.save(self.state, {'mode': 'pi', 'allow_uploads': True}, record_edit=False)
            with self.assertRaisesRegex(ValueError, 'preferences changed'):
                self.app.editor_link(job['id'])
            self.assertEqual(pair.call_count, 1)
            self.assertNotIn(pair.return_value, json.dumps(self.app.store.list('jobs')))


class RootWorkerDispatch(TestCase):
    def test_real_service_worker_receives_its_private_envelope_under_sandbox_ownership(self):
        import time
        from ai_sandbox_factory import host_platform
        fixture.ManagerFixture.setUp(self)
        name = 'service-worker-' + secrets.token_hex(5)
        state = self.state.rename(self.root / name)
        write_json(state / 'config.json', {**self.config, 'name': name})
        key = secrets.token_hex(16)
        secret = 'synthetic-service-secret'
        saved = {'id': key, 'kind': 'service-key', 'name': name, 'instance': self.app.instance(state),
                 'revision': 'fixture', 'operation_digest': 'fixture', 'plan': {'title': 'Service setup'}}
        self.app.store.put('reviews', key, saved)
        with patch.object(operation_locks, 'private_runtime_dir', host_platform.private_runtime_dir), \
                operation_locks.sandbox(name, 'test the private worker for'), manager_lifecycle.claim(self.app.store, key) as fd:
            job, _ = manager_jobs.admit(self.app.store, key, secrets.token_hex(16), 'fixture', saved)
            # A malformed private envelope must reach this designated worker
            # and produce its sanitized rejection before any native operation.
            manager_lifecycle.launch(self.app.store, job, fd, private_input=json.dumps({'token': secret}))
        deadline = time.monotonic() + 30
        while job['status'] not in manager_jobs.TERMINAL:
            self.assertLess(time.monotonic(), deadline, 'Service worker did not return its validation result')
            time.sleep(.02)
            job = self.app.store.get('jobs', key)
        self.assertEqual(job['status'], 'failed')
        self.assertIn('Service validation failed before execution', job['error'])
        self.assertEqual(job['steps'][0]['id'], 'service-key')
        self.assertFalse(any(secret.encode() in path.read_bytes() for path in self.app.store.path.rglob('*') if path.is_file()))

    def test_private_defaults_input_reaches_only_the_real_root_worker(self):
        import tempfile
        import time
        from ai_sandbox_factory import manager_application, manager_defaults
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'),
                                    XDG_DATA_HOME=str(root / 'data')))
        app = manager_application.Application(root / 'state')
        self.addCleanup(app.close)
        key = 'synthetic-private-brave-input'
        baseline = manager_defaults.metadata(app)
        draft = manager_defaults.save_draft(app, {
            'id': secrets.token_hex(16), 'revision': 0, 'receipt': baseline['receipt'],
            'sections': [{'section': 'search-provider:brave', 'values': {'included': True}}],
            'search_key_providers': ['brave']})
        review = manager_defaults.preview(app, {'draft': draft['id'], 'revision': draft['revision'],
                                               'search_private': {'brave': key}}, 'session')
        body = {'review': review['id'], 'invocation': secrets.token_hex(16), 'search_private': {'brave': key}}
        with patch.object(operation_locks, 'factory_child', autospec=True, side_effect=AssertionError('unexpected sandbox lock')):
            job = manager_defaults.apply(app, body, 'session')
        deadline = time.monotonic() + 30
        while job['status'] not in manager_jobs.TERMINAL:
            if time.monotonic() >= deadline:
                self.fail(f'Defaults worker did not confirm completion: {job["status"]}')
            time.sleep(.02)
            job = manager_defaults.observe(app.store, app.store.get('jobs', job['id']))
        self.assertEqual(job['status'], 'succeeded', job.get('error', ''))
        saved = operations.load_defaults()
        self.assertTrue(operations.default_search_keys(saved['options']['web_access']).get('brave') == key)
        self.assertFalse(any(key.encode() in path.read_bytes() for path in app.store.path.rglob('*') if path.is_file()),
                         'Worker input appeared in the manager records or log')

    def test_non_credential_worker_refuses_private_input_before_process_start(self):
        fixture.ManagerFixture.setUp(self)
        key = secrets.token_hex(16)
        self.app.store.put('jobs', key, {'kind': 'lifecycle', 'id': key, 'title': 'Stop sandbox',
                                         'name': 'example', 'status': 'admitted'})
        with manager_lifecycle.claim(self.app.store, key) as fd, \
                patch.object(manager_lifecycle.subprocess, 'Popen') as spawn:
            manager_lifecycle.launch(self.app.store, self.app.store.get('jobs', key), fd,
                                     private_input='synthetic-private-input')
        spawn.assert_not_called()
        job = self.app.store.get('jobs', key)
        self.assertEqual(job['status'], 'failed')
        self.assertNotIn('synthetic-private-input', json.dumps(job))


class MCPReadOwnership(fixture.ManagerFixture, IsolatedAsyncioTestCase):
    async def test_disconnect_during_process_creation_and_read_reaps_each_exact_reader(self):
        from ai_sandbox_factory import manager_http
        from types import SimpleNamespace
        body = {'instance': self.app.instance(self.state), 'container_id': 'synthetic-container'}
        original = asyncio.create_subprocess_exec
        for phase in ('spawn', 'read'):
            with self.subTest(phase=phase):
                attached, release = asyncio.Event(), asyncio.Event()
                handles = []
                marker = self.root / phase
                code = ('import json,sys,time,pathlib\njson.load(sys.stdin)\n'
                        'pathlib.Path(sys.argv[1]).write_text("reading")\ntime.sleep(600)\n')
                async def spawn(*args, **kwargs):
                    child = await original(*args, **kwargs)
                    handles.append(child)
                    attached.set()
                    if phase == 'spawn':
                        await release.wait()
                    return child
                with patch.object(maintenance.host_platform, 'python_command', autospec=True,
                                  return_value=[sys.executable, '-I', '-c', code, str(marker)]), \
                        patch.object(asyncio, 'create_subprocess_exec', side_effect=spawn):
                    http = manager_http.HTTP(self.root, 'http://127.0.0.1:9876', application=self.app)
                    receive = asyncio.Queue()
                    task = asyncio.create_task(http.container_logs(SimpleNamespace(receive=receive.get), 'example', body, mcp=True))
                    try:
                        await asyncio.wait_for(attached.wait(), 10)
                        if phase == 'read':
                            async with asyncio.timeout(10):
                                while not marker.exists():
                                    await asyncio.sleep(.01)
                        await receive.put({'type': 'http.disconnect'})
                        await asyncio.sleep(0)
                    finally:
                        release.set()
                    self.assertEqual(await asyncio.wait_for(task, 15), {'cancelled': True})
                    self.assertFalse(http.log_tasks)
                with self.assertRaises(ProcessLookupError):
                    os.kill(handles[0].pid, 0)

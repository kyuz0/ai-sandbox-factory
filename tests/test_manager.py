"""Web manager authority, observed inventory and recoverable host draft contracts."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx

from ai_sandbox_factory import manager, manager_application, manager_http, manager_jobs, manager_store, operation_locks, operations, settings_batch
from ai_sandbox_factory.sandbox_options import write_json


class ManagerFixture:
    def setUp(self):
        from ai_sandbox_factory import gpu_access, updates
        # Synthetic manager records must not discover workstation GPUs or send
        # a driver probe through a mocked worker subprocess launcher.
        inventory = patch.object(gpu_access, 'inventory', return_value=([], []))
        inventory.start()
        self.addCleanup(inventory.stop)
        checker = patch.object(updates, 'available_update', autospec=True, return_value=None)
        self.update_check = checker.start()
        self.addCleanup(checker.stop)
        temporary = tempfile.TemporaryDirectory(prefix='factory-manager-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'example'
        self.state.mkdir()
        self.config = {'name': 'example', 'engine': 'podman', 'network': 'allowlist', 'options': {},
                       'model_providers': [], 'workspace': str(self.root / 'workspace'),
                       'subagents': False, 'memory': '4g', 'profile': {'name': 'base'}}
        write_json(self.state / 'config.json', self.config)
        (self.state / 'allowlist.txt').write_text('example.test:443\n')
        self.locks = self.root / 'locks'
        self.locks.mkdir()
        lock = patch('ai_sandbox_factory.operation_locks.private_runtime_dir', return_value=self.locks)
        lock.start()
        self.addCleanup(lock.stop)
        self.app = manager_application.Application(self.root)
        self.addCleanup(self.app.close)

    def generation(self):
        return self.app.settings('example')['instance']

    def body(self, sections=None):
        return {'id': secrets.token_hex(16), 'instance': self.generation(), 'revision': 0,
                'sections': sections or [{'section': 'resources', 'values': {'memory': '8g'}}]}



class ManagerTests(ManagerFixture, unittest.TestCase):
    def test_settings_autosave_survives_native_ownership_and_raced_replacement_stays_bound(self):
        body = self.body()
        entered, release = threading.Event(), threading.Event()
        def operation():
            with operation_locks.sandbox('example', 'hold a native operation for'):
                entered.set()
                release.wait()
        with ThreadPoolExecutor(max_workers=1) as executor:
            owner = executor.submit(operation)
            try:
                self.assertTrue(entered.wait(5), 'native operation never acquired ownership')
                saved = self.app.save_draft('example', body)
                self.assertEqual(saved['revision'], 1)
            finally:
                release.set()
                owner.result(5)
        config = self.app.service.config
        replacement = secrets.token_hex(16)
        def replace(name):
            value = config(name)
            manager_store.atomic_json(self.state / '.manager-instance', replacement)
            return value
        with patch.object(self.app.service, 'config', side_effect=replace):
            raced = self.app.save_draft('example', {**body, 'revision': 1})
        self.assertEqual(raced['instance'], body['instance'])
        self.assertEqual(manager_store.sandbox_instance(self.state), replacement)
        with self.assertRaisesRegex(ValueError, 'recreated'):
            self.app.preview('example', {'instance': body['instance'], 'sections': body['sections']}, 'session')
        self.assertEqual(self.app.draft(body['id']), raced)

    def test_save_restore_conflict_and_explicit_discard_leave_configuration_untouched(self):
        before = (self.state / 'config.json').read_bytes()
        body = self.body()
        saved = self.app.save_draft('example', body)
        self.assertEqual(saved['revision'], 1)
        reopened = manager_application.Application(self.root)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.draft(body['id']), saved)
        with self.assertRaisesRegex(ValueError, 'another view'):
            reopened.save_draft('example', body)
        with self.assertRaisesRegex(ValueError, 'newer saved edits'):
            reopened.store.discard_draft(body['id'], 0)
        self.assertEqual(reopened.draft(body['id']), saved)
        reopened.store.discard_draft(body['id'], 1)
        self.assertEqual(before, (self.state / 'config.json').read_bytes())
        with self.assertRaisesRegex(ValueError, 'no longer exists'):
            reopened.draft(body['id'])

    def test_failed_atomic_save_preserves_acknowledged_work(self):
        body = self.body()
        saved = self.app.save_draft('example', body)
        with patch.object(manager_store.os, 'replace', side_effect=OSError('synthetic disk failure')):
            with self.assertRaisesRegex(OSError, 'synthetic disk failure'):
                self.app.save_draft('example', {**body, 'revision': 1, 'sections': []})
        self.assertEqual(self.app.draft(body['id']), saved)

    def test_credential_unknown_duplicate_profile_and_null_instance_rejected(self):
        body = self.body()
        bad = [
            [{"section": "resources", "values": {"api_key": "synthetic-secret"}}],
            [{"section": "resources", "values": {"memory": 8}}],
            [{"section": "profile", "values": {"destination": "/must-not-recover"}}],
            [body['sections'][0], body['sections'][0]],
        ]
        for sections in bad:
            with self.subTest(sections=sections), self.assertRaises(ValueError):
                self.app.save_draft('example', {**body, 'sections': sections})
        for instance in (None, '', '../example'):
            with self.subTest(instance=instance), self.assertRaises(ValueError):
                self.app.save_draft('example', {**body, 'instance': instance})
        self.assertEqual(self.app.store.list('drafts'), [])

    def test_recreated_instance_cannot_receive_previous_draft_and_failed_config_is_not_marked(self):
        body = self.body()
        saved = self.app.save_draft('example', body)
        (self.state / '.manager-instance').unlink()
        self.assertNotEqual(self.generation(), body['instance'])
        with self.assertRaisesRegex(ValueError, 'recreated'):
            self.app.save_draft('example', {**body, 'revision': 1})
        self.assertEqual(self.app.draft(body['id']), saved)
        broken = self.root / 'broken'
        broken.mkdir()
        with self.assertRaises((OSError, ValueError)):
            self.app.settings('broken')
        self.assertFalse((broken / '.manager-instance').exists())

    def test_preview_uses_actual_compiler_and_persists_only_private_review_authority(self):
        generation = self.generation()
        forms = [{'section': 'resources', 'values': {'memory': '8g'}},
                 {'section': 'features', 'values': {'goals': not self.config['options'].get('goals', True)}}]
        # Only the engine-dependent effect inspection is substituted. The real
        # application adapter and combined settings compiler remain in the call.
        with patch.object(self.app.service, 'preview_settings', return_value={'revision': 'synthetic-revision', 'notes': ['Restart once'], 'runtime_effect': 'replace'}):
            reviewed = self.app.preview('example', {'instance': generation, 'sections': forms}, 'synthetic-private-bearer')
        self.assertEqual(len(reviewed['groups']), 2)
        self.assertNotIn('synthetic-private-bearer', json.dumps(reviewed))
        saved = self.app.store.list('reviews')
        self.assertEqual(len(saved), 1)
        self.assertNotIn('synthetic-private-bearer', json.dumps(saved))
        self.assertEqual(saved[0]['operation_digest'], manager_jobs.digest(manager_jobs.executable(saved[0]['plan'])))

    def test_revision_metadata_survives_draft_but_stale_owner_review_rejects_it(self):
        settings = self.app.settings('example')
        search = next(row for row in settings['controls'] if row['id'] == 'web-search')
        body = self.body([{'section': 'web-search', 'values': {'enabled': True, 'settings_revision': search['settings_revision']}}])
        saved = self.app.save_draft('example', body)
        self.assertEqual(saved['sections'][0]['values']['settings_revision'], search['settings_revision'])
        with self.assertRaisesRegex(ValueError, 'changed|Review|review|settings'):
            self.app.preview('example', {'instance': body['instance'], 'sections': [
                {'section': 'web-search', 'values': {'enabled': True, 'settings_revision': 'stale'}}]}, 'session')

    def test_inventory_projection_does_not_publish_configuration_or_run_recovery(self):
        row = {'name': 'example', 'config': {**self.config, 'private_key': 'synthetic-secret'},
               'workspace': str(self.root), 'dev': 'running', 'settings_request': {'state': 'pending'}}
        with patch.object(self.app.service, 'inventory', return_value=[row]) as inventory:
            result = self.app.inventory()
        inventory.assert_called_once_with(recover_requests=False)
        self.assertNotIn('synthetic-secret', json.dumps(result))
        self.assertNotIn('config', result['sandboxes'][0])

    def test_inventory_exposes_mac_setup_guidance_without_installing_tools(self):
        from ai_sandbox_factory import host_platform
        with patch.object(self.app.service, 'inventory', return_value=[]), \
                patch.object(host_platform, 'is_mac', return_value=True), \
                patch.object(host_platform, 'setup_issues', return_value=['Run: podman machine start.']) as check:
            result = self.app.inventory()
        self.assertEqual(result['setup_issues'], ['Run: podman machine start.'])
        check.assert_called_once_with()

    def test_polling_reuses_setup_check_until_explicit_refresh(self):
        from ai_sandbox_factory import host_platform
        with patch.object(self.app.service, 'inventory', return_value=[]), \
                patch.object(host_platform, 'setup_platform', return_value='windows'), \
                patch.object(host_platform, 'setup_issues', side_effect=[['Install Podman'], []]) as probe:
            initial = self.app.inventory()
            self.assertEqual(initial['setup_platform'], 'windows')
            self.assertEqual(initial['setup_issues'], ['Install Podman'])
            self.assertEqual(self.app.inventory(polling=True)['setup_issues'], initial['setup_issues'])
            self.assertEqual(self.app.inventory()['setup_issues'], [])
            self.assertEqual(self.app.inventory(polling=True)['setup_issues'], [])
            self.assertEqual(probe.call_count, 2)

    def test_inventory_marks_owned_client_lookup_busy_without_reading_unowned_settings(self):
        from ai_sandbox_factory import editor_settings, manager_creation_cleanup
        entered, release = threading.Event(), threading.Event()
        def operation():
            with operation_locks.sandbox('example', 'hold a native operation for'):
                entered.set()
                release.wait()
        with ThreadPoolExecutor(max_workers=1) as executor:
            owner = executor.submit(operation)
            try:
                self.assertTrue(entered.wait(5), 'native operation never acquired ownership')
                for creation in (None, 'interrupted'):
                    row = {'name': 'example', 'config': self.config, 'dev': 'running', 'creation': creation}
                    with self.subTest(creation=creation), \
                            patch.object(self.app.service, 'inventory', return_value=[row]), \
                            patch.object(editor_settings, 'load', autospec=True) as client, \
                            patch.object(self.app, 'instance', autospec=True) as instance, \
                            patch.object(manager_creation_cleanup, 'incomplete_instance', autospec=True) as incomplete:
                        result = self.app.inventory()['sandboxes'][0]
                        self.assertIs(result['client_busy'], True)
                        for key in ('client_error', 'default_client', 'instance', 'creation_instance'):
                            self.assertNotIn(key, result)
                        client.assert_not_called()
                        instance.assert_not_called()
                        incomplete.assert_not_called()
            finally:
                release.set()
                owner.result(5)
        with patch.object(self.app.service, 'inventory', return_value=[{**row, 'creation': None}]):
            result = self.app.inventory()['sandboxes'][0]
        self.assertNotIn('client_busy', result)
        self.assertNotIn('client_error', result)
        self.assertEqual(result['default_client'], editor_settings.load(self.state)['mode'])
        self.assertEqual(result['instance'], manager_store.sandbox_instance(self.state))

    def test_inventory_retains_unsafe_lock_and_inherited_descriptor_diagnostics_as_errors(self):
        lock = operation_locks._path('sandbox:example')
        original = (self.state / 'config.json').read_bytes()
        for creation in (None, 'interrupted'):
            row = {'name': 'example', 'config': self.config, 'creation': creation}
            with self.subTest(creation=creation), patch.object(self.app.service, 'inventory', return_value=[row]):
                lock.symlink_to(self.state / 'config.json')
                try:
                    result = self.app.inventory()['sandboxes'][0]
                    self.assertIn(str(lock), result['client_error'])
                    self.assertNotIn('client_busy', result)
                finally:
                    lock.unlink()
                lock.touch(mode=0o600)
                try:
                    with (self.state / 'config.json').open('rb') as unrelated, \
                            patch.object(operation_locks, '_inherited', ['example', unrelated.fileno()]):
                        result = self.app.inventory()['sandboxes'][0]
                    self.assertIn('inherited descriptor does not refer to the sandbox lock file', result['client_error'])
                    self.assertNotIn('client_busy', result)
                finally:
                    lock.unlink()
                for key in ('default_client', 'instance', 'creation_instance'):
                    self.assertNotIn(key, result)
        self.assertEqual((self.state / 'config.json').read_bytes(), original)

    def test_observation_only_request_snapshot_does_not_settle_live_request(self):
        from ai_sandbox_factory import request_feed, settings_requests
        with patch.object(request_feed.Feed, 'snapshot', return_value={'state': 'applying', 'id': 'synthetic-request'}), patch.object(settings_requests.Requests, 'show') as recover:
            status = self.app.service.request_status(self.config, self.state, recover=False)
        self.assertEqual(status['state'], 'applying')
        recover.assert_not_called()

    def test_manager_storage_is_private_and_symlinks_or_public_records_are_rejected(self):
        self.assertEqual(self.app.store.path.stat().st_mode & 0o777, 0o700)
        body = self.body()
        self.app.save_draft('example', body)
        path = self.app.store.path / 'drafts' / (body['id'] + '.json')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'private regular file'):
            self.app.draft(body['id'])
        path.unlink()
        path.symlink_to(self.state / 'config.json')
        with self.assertRaises(OSError):
            self.app.draft(body['id'])

    def test_corrupt_private_record_keeps_content_and_identifies_its_path(self):
        body = self.body()
        self.app.save_draft('example', body)
        path = self.app.store.path / 'drafts' / (body['id'] + '.json')
        path.write_bytes(b'{broken synthetic record')
        with self.assertRaisesRegex(ValueError, 'Cannot read private manager record') as failure:
            self.app.draft(body['id'])
        self.assertIn(str(path), str(failure.exception))
        self.assertEqual(path.read_bytes(), b'{broken synthetic record')

    def test_real_inventory_forwards_observation_flag_and_retains_shared_watch(self):
        row = {'name': 'example', 'config': self.config}
        reply = subprocess.CompletedProcess([], 0, stdout=json.dumps([row]))
        with patch.object(operations.subprocess, 'run', return_value=reply), patch.object(self.app.service, 'request_status', return_value={'state': 'none'}) as status:
            self.app.service.inventory(recover_requests=False)
        status.assert_called_once_with(self.config, self.state, recover=False)

    def test_private_markers_and_private_flagged_fields_are_checked(self):
        self.generation()
        marker = self.state / '.manager-instance'
        marker.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'private regular file'):
            self.app.settings('example')
        marker.chmod(0o600)
        private = {'id': 'resources', 'fields': [{'key': 'private_text', 'type': 'text', 'label': 'Private', 'private': True}]}
        with patch.object(manager_application.settings_controls, 'describe', return_value=[private]):
            with self.assertRaisesRegex(ValueError, 'private field'):
                self.app.safe_sections(self.config, self.state, [{'section': 'resources', 'values': {'private_text': 'synthetic'}}])

    def test_control_reads_a_complete_stream_frame(self):
        connection = unittest.mock.MagicMock()
        connection.__enter__.return_value = connection
        connection.recv.side_effect = [b'{"port":', b'12345}', b'']
        with patch.object(manager.socket, 'socket', return_value=connection):
            self.assertEqual(manager.control(self.root, 'status'), {'port': 12345})

    def test_real_controller_reuses_singleton_and_refuses_foreground_takeover(self):
        first = manager.start(self.root)
        self.addCleanup(lambda: manager.stop(self.root))
        second = manager.start(self.root)
        self.assertEqual(first.split('/#')[0], second.split('/#')[0])
        self.assertNotEqual(first, second)
        before = manager.control(self.root, 'status')
        takeover = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory.manager', 'serve', '--root', str(self.root)], capture_output=True, text=True)
        self.assertNotEqual(takeover.returncode, 0)
        self.assertIn('already owns this state root', takeover.stderr)
        self.assertEqual(manager.control(self.root, 'status'), before)
        fd = os.open(self.root / 'unrelated.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            forged = subprocess.run([sys.executable, '-m', 'ai_sandbox_factory.manager', 'serve', '--root', str(self.root), '--lock-fd', str(fd)], pass_fds=(fd,), capture_output=True, text=True)
        finally:
            os.close(fd)
        self.assertNotEqual(forged.returncode, 0)
        self.assertIn('does not match its private server lock', forged.stderr)
        self.assertEqual(manager.control(self.root, 'status'), before)


class ManagerHTTP(ManagerFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.http = manager_http.HTTP(self.root, 'http://127.0.0.1:12345', application=self.app)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.http.app()), base_url=self.http.origin)
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {'Origin': self.http.origin}

    async def pair_browser(self):
        code = self.http.pair().split('#pair=')[1]
        response = await self.client.post('/api/pair', json={'code': code}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return code, {**self.headers, 'Authorization': 'Bearer ' + response.json()['token']}

    async def test_application_update_uses_native_detection_with_shared_cache_and_browser_authority(self):
        self.assertEqual((await self.client.get('/api/application-update')).status_code, 403)
        self.update_check.assert_not_called()
        _, headers = await self.pair_browser()
        self.update_check.return_value = '2026.12.29.2'
        from ai_sandbox_factory import updates
        with patch.object(updates, 'installed_version', autospec=True, return_value='2026.12.25.1'), \
                patch.object(updates, 'pipx_install', autospec=True, return_value=True):
            responses = await asyncio.gather(*(self.client.get('/api/application-update', headers=headers) for _ in range(3)))
            for response in responses:
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {'installed':'2026.12.25.1', 'available':'2026.12.29.2',
                    'links': updates.release_links('2026.12.25.1', '2026.12.29.2'),
                    'notes_url': updates.REPOSITORY + '/releases/tag/v2026.12.29.2',
                    'command':['pipx','upgrade','ai-sandbox-factory'], 'pipx':True})
            self.update_check.assert_called_once_with('2026.12.25.1')
            self.http.update_checked -= 901
            self.update_check.return_value = None
            self.assertIsNone((await self.client.get('/api/application-update', headers=headers)).json()['available'])
            self.assertEqual(self.update_check.call_count, 2)

    async def test_application_update_retry_after_failure_and_abandoned_waiter_keeps_shared_owner(self):
        self.update_check.side_effect = [OSError('synthetic update owner failure'), '9.2.0']
        with self.assertRaisesRegex(OSError, 'synthetic update owner failure'):
            await self.http.application_update()
        self.assertEqual((await self.http.application_update())['available'], '9.2.0')
        self.assertEqual(self.update_check.call_count, 2)
        entered, release = threading.Event(), threading.Event()
        def held_check(installed):
            entered.set()
            release.wait()
            return '9.3.0'
        self.update_check.side_effect = held_check
        self.http.update_checked -= 901
        first = asyncio.create_task(self.http.application_update())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 5), 'update owner never started')
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            self.assertFalse(self.http.update_task.done(), 'a cancelled request cancelled shared update ownership')
            second = asyncio.create_task(self.http.application_update())
            release.set()
            self.assertEqual((await second)['available'], '9.3.0')
            self.assertEqual(self.update_check.call_count, 3)
        finally:
            release.set()
            await asyncio.gather(first, self.http.update_task, return_exceptions=True)

    async def test_folder_metadata_needs_browser_authority_and_never_returns_file_content(self):
        with tempfile.TemporaryDirectory(prefix='factory-folder-http-') as directory:
            folder = Path(directory)
            (folder / 'project').mkdir()
            (folder / 'private.env').write_text('synthetic-file-content')
            body = {'path': str(folder)}
            with patch.object(self.app, 'folders', wraps=self.app.folders) as read:
                self.assertEqual((await self.client.post('/api/folders/list', json=body, headers=self.headers)).status_code, 403)
                read.assert_not_called()
                _, headers = await self.pair_browser()
                for changes, status in (({'Origin': 'https://unrelated.example'}, 403), ({'Host': 'unrelated.example'}, 403), ({'X-Factory-Build': 'obsolete'}, 409)):
                    response = await self.client.post('/api/folders/list', json=body, headers={**headers, **changes})
                    self.assertEqual(response.status_code, status)
                read.assert_not_called()
                response = await self.client.post('/api/folders/list', json=body, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([row['name'] for row in response.json()['entries']], ['project'])
            self.assertNotIn('private.env', response.text)
            self.assertNotIn('synthetic-file-content', response.text)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            refused = await self.client.post('/api/folders/list', json={'path': str(self.root)}, headers=headers)
            self.assertEqual(refused.status_code, 409)
            self.assertIn('Factory private state', refused.json()['error'])

    async def test_private_reads_pair_replay_wrong_origin_missing_origin_and_permitted_draft(self):
        for path in ('/api/inventory', '/api/jobs', '/api/drafts/' + 'a' * 32):
            self.assertEqual((await self.client.get(path)).status_code, 403)
        code, headers = await self.pair_browser()
        self.assertEqual((await self.client.post('/api/pair', json={'code': code}, headers=self.headers)).status_code, 403)
        self.assertEqual((await self.client.get('/api/jobs', headers={**headers, 'Origin': 'https://unrelated.example'})).status_code, 403)
        self.assertEqual((await self.client.get('/api/jobs', headers={**headers, 'Host': 'unrelated.example'})).status_code, 403)
        body = self.body()
        response = await self.client.post('/api/sandboxes/example/draft', json=body, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        without_origin = {key: value for key, value in headers.items() if key != 'Origin'}
        self.assertEqual((await self.client.post('/api/logout', json={}, headers=without_origin)).status_code, 403)
        response = await self.client.get('/api/drafts/' + body['id'], headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['sections'], body['sections'])
        self.assertIn("frame-ancestors 'none'", response.headers['content-security-policy'])
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertEqual((await self.client.post('/api/logout', json={}, headers=headers)).status_code, 200)
        self.assertEqual((await self.client.get('/api/jobs', headers=headers)).status_code, 403)

    async def test_expired_pair_stale_build_and_profile_preview_have_no_side_effects(self):
        code = self.http.pair().split('#pair=')[1]
        self.http.pairs[code] = 0
        self.assertEqual((await self.client.post('/api/pair', json={'code': code}, headers=self.headers)).status_code, 403)
        _, headers = await self.pair_browser()
        self.assertEqual((await self.client.get('/api/jobs', headers={**headers, 'X-Factory-Build': 'older-build'})).status_code, 409)
        with patch.object(settings_batch, 'prepare_forms') as compiler:
            response = await self.client.post('/api/sandboxes/example/preview', json={'instance': self.generation(), 'sections': [{'section': 'profile', 'values': {}}]}, headers=headers)
        self.assertEqual(response.status_code, 409)
        compiler.assert_not_called()

    async def test_creation_routes_require_pairing_and_preserve_partial_drafts(self):
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root/'host-config'), SANDBOX_REGISTRY_DIR=str(self.root/'registry')))
        self.assertEqual((await self.client.get('/api/creation')).status_code, 403)
        for path in ('/api/creation/draft', '/api/creation/template', '/api/creation/choices', '/api/creation/review',
                     '/api/creation/apply', '/api/jobs/' + 'a' * 32 + '/cancel'):
            with self.subTest(path=path):
                self.assertEqual((await self.client.post(path, json={}, headers=self.headers)).status_code, 403)
        self.assertFalse((self.state / '.manager-instance').exists())
        _, headers = await self.pair_browser()
        metadata = (await self.client.get('/api/creation', headers=headers)).json()
        selected = {**metadata['values'], 'primary_agent':'codex'}
        response = await self.client.post('/api/creation/choices', json={'values':selected}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        forms = {row['id']:row for row in response.json()['controls']}
        self.assertIn('primary-approvals', forms)
        self.assertEqual([f['key'] for f in forms['codex-search']['fields']], ['codex_web_search'])
        self.assertNotIn('web-search', forms)
        body = {'id': secrets.token_hex(16), 'revision': 0, 'values': {'name': 'Still typing my name'}}
        response = await self.client.post('/api/creation/draft', json=body, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        invalid = {**body, 'revision': 1, 'values': {**body['values'], 'api_key': 'synthetic-secret'}}
        response = await self.client.post('/api/creation/draft', json=invalid, headers=headers)
        self.assertEqual(response.status_code, 409)
        self.assertIn('non-credential', response.json()['error'])
        recovered = await self.client.get('/api/drafts/' + body['id'], headers=headers)
        self.assertEqual(recovered.json()['sections'][0]['values'], body['values'])
        self.assertEqual(self.app.store.list('jobs'), [])

    async def test_model_routes_require_pairing_and_keep_credentials_out_of_drafts(self):
        base = '/api/sandboxes/example/models'
        self.assertEqual((await self.client.get(base)).status_code, 403)
        for action in ('catalogue', 'draft', 'review', 'apply'):
            self.assertEqual((await self.client.post(base + '/' + action, json={}, headers=self.headers)).status_code, 403)
        self.assertFalse((self.state / '.manager-instance').exists())
        _, headers = await self.pair_browser()
        value = await self.client.get(base, headers=headers)
        self.assertEqual(value.status_code, 200, value.text)
        body = {'id': secrets.token_hex(16), 'instance': value.json()['instance'], 'revision': 0,
                'values': {'source': 'approval', 'provider': '', 'model': 'Still typing'}}
        saved = await self.client.post(base + '/draft', json=body, headers=headers)
        self.assertEqual(saved.status_code, 200, saved.text)
        rejected = await self.client.post(base + '/draft', json={**body, 'revision': 1,
            'values': {**body['values'], 'api_key': 'synthetic-secret'}}, headers=headers)
        self.assertEqual(rejected.status_code, 409)
        self.assertNotIn('synthetic-secret', rejected.text)
        self.assertEqual(self.app.draft(body['id'])['sections'][0]['values'], body['values'])
        self.assertEqual(self.app.settings('example')['drafts'], [])

    async def test_provider_key_routes_require_pairing_and_keep_review_families_separate(self):
        from ai_sandbox_factory import inference, provider_credentials
        base = '/api/sandboxes/example/provider-keys'
        self.assertEqual((await self.client.get(base)).status_code, 403)
        for action in ('keys', 'draft', 'review', 'forget-review', 'apply'):
            self.assertEqual((await self.client.post(base + '/' + action, headers=self.headers, json={})).status_code, 403)
        self.config['local_model_ports'] = '18080'
        from ai_sandbox_factory.sandbox_options import write_json
        write_json(self.state / 'config.json', self.config)
        _, headers = await self.pair_browser()
        with patch.object(provider_credentials, 'index_path', return_value=self.root / 'synthetic-key-index.json'), \
                patch.object(inference, 'credentials', autospec=True, return_value={'configured': [], 'assignments': {}}):
            metadata = await self.client.get(base, headers=headers)
            self.assertEqual(metadata.status_code, 200, metadata.text)
            generation = metadata.json()['instance']
            draft = await self.client.post(base + '/draft', headers=headers, json={'id': secrets.token_hex(16),
                'instance': generation, 'revision': 0, 'values': {'provider': 'local-18080', 'refresh': 'no'}})
            self.assertEqual(draft.status_code, 200, draft.text)
            review = await self.client.post(base + '/review', headers=headers, json={'instance': generation,
                'draft': draft.json()['id'], 'revision': 1, 'action': 'assign', 'credentials': {'key': 'synthetic-private-key'}})
            self.assertEqual(review.status_code, 200, review.text)
            body = {'review': review.json()['id'], 'instance': generation, 'invocation': secrets.token_hex(16),
                    'credentials': {'key': 'synthetic-private-key'}}
            refused = await self.client.post('/api/sandboxes/example/connections/apply', headers=headers, json=body)
            self.assertEqual(refused.status_code, 409, refused.text)
            self.assertEqual(refused.json()['admission'], 'not-admitted')
            self.assertIn('different model-connection controls', refused.json()['error'])
            self.assertNotIn('synthetic-private-key', json.dumps([self.app.store.list(kind) for kind in ('drafts', 'reviews', 'jobs')]))
            self.assertEqual(self.app.store.list('jobs'), [])

    async def test_provider_key_metadata_exposes_only_explicit_ownership_contention_as_busy(self):
        from ai_sandbox_factory import provider_credentials
        _, headers = await self.pair_browser()
        entered, release = threading.Event(), threading.Event()
        def hold():
            with operation_locks.sandbox('example', 'hold a completed credential worker for'):
                entered.set()
                if not release.wait(10):
                    raise AssertionError('Credential-worker release gate was not opened')
        with patch.object(provider_credentials, 'index_path', return_value=self.root / 'synthetic-key-index.json'), ThreadPoolExecutor(max_workers=1) as executor:
            worker = executor.submit(hold)
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5), 'Credential worker never took ownership')
                response = await self.client.get('/api/sandboxes/example/provider-keys', headers=headers)
                self.assertEqual(response.status_code, 409, response.text)
                self.assertIs(response.json()['busy'], True)
                self.assertNotIn('admission', response.json())
            finally:
                release.set()
                worker.result(5)
            response = await self.client.get('/api/sandboxes/example/provider-keys', headers=headers)
            self.assertEqual(response.status_code, 200, response.text)

    async def test_speech_discovery_requires_pairing_and_only_reads_explicit_metadata(self):
        from ai_sandbox_factory import voice_input
        url = '/api/voice/catalogue'
        body = {'source': 'local', 'port': '8081', 'url': ''}
        with patch.object(voice_input, 'catalogue', autospec=True, return_value=['synthetic-asr']) as owner:
            self.assertEqual((await self.client.post(url, json=body, headers=self.headers)).status_code, 403)
            owner.assert_not_called()
            _, headers = await self.pair_browser()
            found = await self.client.post(url, json=body, headers=headers)
            self.assertEqual(found.status_code, 200, found.text)
            self.assertEqual(found.json(), {'models': ['synthetic-asr']})
            owner.assert_called_once_with('local', port='8081', url='')
            for extra in ({'key': 'synthetic-secret'}, {'url': 'https://unrelated.invalid/v1'}, {'port': 8081}):
                with self.subTest(extra=extra):
                    refused = await self.client.post(url, json={**body, **extra}, headers=headers)
                    self.assertEqual(refused.status_code, 409, refused.text)
            self.assertEqual(owner.call_count, 1)
        with patch.object(voice_input, '_get', autospec=True) as transport:
            for invalid in ({**body, 'port': '70000'}, {**body, 'source': 'unknown'},
                            {'source': 'custom', 'port': '8081', 'url': 'https://speech.invalid/v1'},
                            {'source': 'custom', 'port': '', 'url': 'https://user:secret@example.invalid/v1'}):
                refused = await self.client.post(url, json=invalid, headers=headers)
                self.assertEqual(refused.status_code, 409, refused.text)
            transport.assert_not_called()
        with patch.object(voice_input, 'catalogue', autospec=True, side_effect=ValueError('Speech discovery HTTP503 fixture-request-503: synthetic upstream unavailable; Authorization: Bearer synthetic-leaked-token')):
            failed = await self.client.post(url, json=body, headers=headers)
            self.assertEqual(failed.status_code, 409)
            self.assertIn('HTTP503 fixture-request-503', failed.json()['error'])
            self.assertNotIn('synthetic-leaked-token', failed.json()['error'])
        self.assertEqual(self.app.store.list('drafts'), [])
        self.assertEqual(self.app.store.list('reviews'), [])
        self.assertEqual(self.app.store.list('jobs'), [])

    async def test_speech_discovery_bounds_inflight_reads_and_owns_them_after_disconnect(self):
        _, headers = await self.pair_browser()
        entered = [threading.Event() for _ in range(4)]
        release = threading.Event()
        def read(body):
            entered[int(body['port']) - 8080].set()
            if not release.wait(10):
                raise AssertionError('Speech discovery gates were not released')
            return {'models': ['synthetic-speech-model']}
        with patch.object(self.app, 'speech_models', side_effect=read) as owner:
            tasks = [asyncio.create_task(self.client.post('/api/voice/catalogue', headers=headers,
                json={'source': 'local', 'port': str(port), 'url': ''})) for port in range(8080, 8084)]
            try:
                for event in entered:
                    self.assertTrue(await asyncio.to_thread(event.wait, 5), 'Discovery did not reach its gate')
                tasks[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await tasks[0]
                self.assertEqual(len(self.http.catalogue_tasks), 4)
                refused = await self.client.post('/api/voice/catalogue', headers=headers,
                    json={'source': 'local', 'port': '8085', 'url': ''})
                self.assertEqual(refused.status_code, 409)
                self.assertTrue(refused.json().get('error'))
                self.assertEqual(owner.call_count, 4)
                with patch.object(self.app, 'embedding_catalogue', autospec=True) as embedding:
                    refused = await self.client.post('/api/sandboxes/example/embedding-catalogue', headers=headers,
                        json={'instance': self.generation(), 'provider': 'openrouter'})
                    self.assertEqual(refused.status_code, 409)
                    self.assertTrue(refused.json().get('error'))
                    embedding.assert_not_called()
            finally:
                release.set()
                responses = await asyncio.gather(*tasks[1:])
                await asyncio.gather(*self.http.catalogue_tasks)
            self.assertTrue(all(reply.status_code == 200 for reply in responses))
            self.assertEqual(len(self.http.catalogue_tasks), 0)

    async def test_speech_shutdown_waits_for_disconnected_metadata_owner(self):
        entered, release = threading.Event(), threading.Event()
        ordering = []
        def read(body):
            entered.set()
            if not release.wait(10):
                raise AssertionError('Speech shutdown gate was not released')
            ordering.append('read-done')
            return {'models': ['synthetic-speech-model']}
        asgi = self.http.app()
        lifespan = asgi.router.lifespan_context(asgi)
        await lifespan.__aenter__()
        shutdown_entered = asyncio.Event()
        async def shutdown():
            shutdown_entered.set()
            await lifespan.__aexit__(None, None, None)
        original_close = self.app.close
        def close_application():
            ordering.append('close')
            original_close()
        with patch.object(self.app, 'speech_models', side_effect=read), patch.object(self.app, 'close', side_effect=close_application) as close:
            caller = asyncio.create_task(self.http.speech_catalogue({'source': 'local', 'port': '8081', 'url': ''}))
            closing = None
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5), 'Speech owner did not reach its shutdown gate')
                caller.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await caller
                closing = asyncio.create_task(shutdown())
                await shutdown_entered.wait()
                close.assert_not_called()
                self.assertFalse(closing.done(), 'Controller shutdown abandoned its in-flight speech owner')
                self.assertEqual(len(self.http.catalogue_tasks), 1)
            finally:
                release.set()
                if closing:
                    await closing
                else:
                    await lifespan.__aexit__(None, None, None)
                await asyncio.gather(caller, return_exceptions=True)
            close.assert_called_once_with()
            self.assertEqual(ordering, ['read-done', 'close'])
            self.assertEqual(len(self.http.catalogue_tasks), 0)

    async def test_connection_refusal_distinguishes_validation_from_admission_uncertainty(self):
        from ai_sandbox_factory import manager_connections, manager_lifecycle
        base = '/api/sandboxes/example/connections'
        self.assertEqual((await self.client.get(base)).status_code, 403)
        _, headers = await self.pair_browser()
        metadata = await self.client.get(base, headers=headers)
        self.assertEqual(metadata.status_code, 200, metadata.text)
        generation = metadata.json()['instance']
        draft = await self.client.post(base + '/draft', json={'id': secrets.token_hex(16), 'instance': generation,
            'revision': 0, 'values': {'provider': 'huggingface'}}, headers=headers)
        self.assertEqual(draft.status_code, 200, draft.text)
        with patch.object(manager_connections, 'companion_running', return_value=False), \
                patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Refused review must not launch')):
            review = await self.client.post(base + '/review', json={'instance': generation, 'draft': draft.json()['id'],
                'revision': 1, 'action': 'save', 'credentials': {'key': 'synthetic-secret'}}, headers=headers)
            self.assertEqual(review.status_code, 200, review.text)
            body = {'review': review.json()['id'], 'instance': generation, 'invocation': secrets.token_hex(16),
                    'credentials': {'key': 'changed-secret'}, 'confirmation': ''}
            refused = await self.client.post(base + '/apply', json=body, headers=headers)
            self.assertEqual(refused.status_code, 409, refused.text)
            self.assertEqual(refused.json()['admission'], 'not-admitted')
            self.assertIn('password input changed', refused.json()['error'])
            self.assertNotIn('changed-secret', refused.text)
            with patch.object(manager_jobs, 'admit', side_effect=ValueError('Synthetic admission recording refusal')):
                uncertain = await self.client.post(base + '/apply', json={**body, 'credentials': {'key': 'synthetic-secret'}}, headers=headers)
            self.assertEqual(uncertain.status_code, 409, uncertain.text)
            self.assertNotIn('admission', uncertain.json())
            self.assertIn('Synthetic admission recording refusal', uncertain.text)
        self.assertEqual(self.app.store.list('jobs'), [])

    async def test_busy_duplicate_cannot_claim_no_admission_before_other_caller_admits(self):
        from ai_sandbox_factory import manager_connections, manager_lifecycle
        base = '/api/sandboxes/example/connections'
        _, headers = await self.pair_browser()
        generation = (await self.client.get(base, headers=headers)).json()['instance']
        draft = await self.client.post(base + '/draft', json={'id': secrets.token_hex(16), 'instance': generation,
            'revision': 0, 'values': {'provider': 'huggingface'}}, headers=headers)
        with patch.object(manager_connections, 'companion_running', return_value=False):
            review = await self.client.post(base + '/review', json={'instance': generation, 'draft': draft.json()['id'],
                'revision': 1, 'action': 'save', 'credentials': {'key': 'synthetic-secret'}}, headers=headers)
        self.assertEqual(review.status_code, 200, review.text)
        key, invocation = review.json()['id'], secrets.token_hex(16)
        body = {'review': key, 'instance': generation, 'invocation': invocation, 'confirmation': ''}
        fingerprint = manager_jobs.digest({'name': 'example', **body})
        saved = self.app.store.get('reviews', key)
        entered, release = threading.Event(), threading.Event()
        def original_caller():
            with operation_locks.sandbox('example', 'hold the original admission for'), manager_lifecycle.claim(self.app.store, key):
                entered.set()
                release.wait()
                return manager_jobs.admit(self.app.store, key, invocation, fingerprint, saved)[0]
        with ThreadPoolExecutor(max_workers=1) as executor:
            original = executor.submit(original_caller)
            try:
                self.assertTrue(entered.wait(5), 'Original caller did not acquire ownership before its admission gate')
                blocked = await self.client.post(base + '/apply', json={**body, 'credentials': {'key': 'synthetic-secret'}}, headers=headers)
                self.assertEqual(blocked.status_code, 409, blocked.text)
                self.assertNotIn('admission', blocked.json())
                self.assertEqual(self.app.store.list('jobs'), [])
            finally:
                release.set()
                admitted = original.result(5)
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('A retry must not redispatch the original admission')):
            recovered = await self.client.post(base + '/apply', json=body, headers=headers)
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json()['id'], admitted['id'])
        self.assertEqual(self.app.job(admitted['id'])['status'], 'uncertain')

    async def test_http_settings_actual_combined_review_and_revisioned_discard(self):
        _, headers = await self.pair_browser()
        response = await self.client.get('/api/sandboxes/example/settings', headers=headers)
        self.assertEqual(response.status_code, 200)
        generation = response.json()['instance']
        body = self.body()
        saved = await self.client.post('/api/sandboxes/example/draft', json=body, headers=headers)
        self.assertEqual(saved.status_code, 200)
        with patch.object(self.app.service, 'preview_settings', return_value={'revision': 'synthetic', 'notes': ['Restart once'], 'runtime_effect': 'replace'}):
            response = await self.client.post('/api/sandboxes/example/preview', json={'instance': generation, 'sections': body['sections']}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        change = response.json()['groups'][0]['changes'][0]
        self.assertEqual((change['label'], change['before'], change['after']), ('Memory limit', '4g', '8g'))
        response = await self.client.post('/api/drafts/' + body['id'] + '/discard', json={'revision': 1}, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual((await self.client.get('/api/drafts/' + body['id'], headers=headers)).status_code, 409)

    async def test_manual_check_behind_poll_refreshes_setup(self):
        started, release = threading.Event(), threading.Event()
        def produce(*, polling=False):
            if polling:
                started.set()
                release.wait()
            return {'setup_issues': ['old'] if polling else []}
        with patch.object(self.app, 'inventory', side_effect=produce):
            poll = asyncio.create_task(self.http.inventory(polling=True))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                check = asyncio.create_task(self.http.inventory())
                await asyncio.sleep(0)
            finally:
                release.set()
                await poll
            self.assertEqual((await check)['setup_issues'], [])

    async def test_concurrent_inventory_reads_share_owned_producer(self):
        started, release = threading.Event(), threading.Event()
        count = 0
        def produce():
            nonlocal count
            count += 1
            started.set()
            release.wait()
            return {'sandboxes': []}
        # Gate the actual sync producer, keeping the real to_thread consumer.
        with patch.object(self.app, 'inventory', side_effect=produce):
            first = asyncio.create_task(self.http.inventory())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5), 'Inventory producer never started')
                second = asyncio.create_task(self.http.inventory())
                await asyncio.sleep(0)
                release.set()
                self.assertEqual(await first, await second)
            finally:
                release.set()
                await first
        self.assertEqual(count, 1)


if __name__ == '__main__':
    unittest.main()

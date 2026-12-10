"""Durable transfer receipts around Factory's native archive producers and receivers."""
import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import httpx

from ai_sandbox_factory import (chat_history, editor_settings, manager_http, manager_jobs, manager_lifecycle,
                                manager_transfers as transfers, operations, sandbox, session_archive,
                                settings_archive)
from ai_sandbox_factory.manager_application import Application
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class Transfers(fixture.ManagerFixture, TestCase):
    def setUp(self):
        super().setUp()
        external = self.enterContext(tempfile.TemporaryDirectory())
        self.external = Path(external)
        (Path(self.config["workspace"]) / "different").mkdir(parents=True)
        self.home = self.external / 'private-home'
        self.home.mkdir()
        self.source = self.external / 'history.jsonl'
        self.source.write_text(json.dumps({'type': 'session', 'id': 'example-id', 'cwd': '/another'}) + '\n'
                               + '{"type":"message","text":"private chat sentinel"}\n')
        self.source.chmod(0o664)
        profile = self.state / 'software'
        profile.mkdir()
        (profile / 'profile.md').write_text('Use the selected tools.')
        (profile / 'profile.json').write_text('{"name":"example","version":1}')
        (profile / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
        self.config.update(profile=sandbox.load_profile(str(profile)), primary_agent='pi', uid=1000, gid=1000)
        write_json(self.state / 'config.json', self.config)
        self.instance = self.app.instance(self.state)
        self.store = self.app.store
        self.session = 'current browser session'
        self.volume = sandbox.names(self.config)[3]
        self.container = {'Id': 'workspace-id', 'Image': 'workspace-image',
                          'State': {'Status': 'running'},
                          'Mounts': [{'Type': 'volume', 'Name': self.volume, 'Destination': '/home/node'}]}
        self.enterContext(patch.object(sandbox, 'inspect', autospec=True, return_value=self.container))
        self.enterContext(patch.object(sandbox, 'run', autospec=True, side_effect=self.engine_read))
        # Exercise the native container scripts on a local home instead of starting an engine.
        self.real_transfer = chat_history.transfer
        self.transfer = self.enterContext(patch.object(chat_history, 'transfer', autospec=True, side_effect=self.local_receiver))
        self.launch = self.enterContext(patch.object(manager_lifecycle, 'launch', autospec=True,
                                                   side_effect=lambda store, job, fd: transfers.execute(store.root, job['id'], os.dup(fd))))

    def engine_read(self, args, **kwargs):
        if args[1:3] == ['volume', 'ls']:
            out = self.volume
        elif args[1:3] == ['volume', 'inspect']:
            out = json.dumps([{'Labels': {sandbox.LABEL: 'example'}}])
        elif args[1:3] == ['image', 'inspect']:
            out = '[]'
        else:
            self.fail(f'Unexpected engine invocation {args[:3]}')
        return subprocess.CompletedProcess(args, 0, stdout=out)

    def local_receiver(self, command, **streams):
        script = command.index('-I')
        argv = command[script:]
        argv[argv.index('/chat-home')] = str(self.home)
        return self.real_transfer([sys.executable, *argv], **streams)

    def values(self, action, **fields):
        if action == 'import-chats':
            return {'action': action, 'source': str(self.source), **fields}
        return {'action': action, 'directory': str(self.external), 'filename': action + '.zip', **fields}

    def draft(self, action, **fields):
        return transfers.save_draft(self.app, 'example', {'id': secrets.token_hex(16), 'instance': self.instance,
            'revision': 0, 'values': self.values(action, **fields)})

    def preview(self, draft):
        return transfers.preview(self.app, 'example', {'instance': self.instance, 'draft': draft['id'],
                                'revision': draft['revision']}, self.session)

    def reviewed(self, action, **fields):
        draft = self.draft(action, **fields)
        review = self.preview(draft)
        return review, {'review': review['id'], 'instance': self.instance, 'invocation': secrets.token_hex(16)}

    def apply(self, body):
        return transfers.apply(self.app, 'example', body, self.session)

    def staged(self, body):
        return self.store.path / 'transfers' / (body['review'] + self.source.suffix)

    def test_metadata_drafts_formats_and_private_roots(self):
        meta = transfers.metadata(self.app, 'example', {'instance': self.instance})
        self.assertEqual((meta['directory'], meta['settings_filename']), (str(Path.home()), 'example-settings.zip'))
        for action, fields in [('export-settings', {'filename': ''}), ('export-chats', {'filename': '../x.zip'}),
                               ('export-settings', {'directory': str(self.state)}),
                               ('import-chats', {'source': str(self.state / 'config.json')})]:
            with self.subTest(action=action, fields=fields), self.assertRaises(ValueError):
                self.preview(self.draft(action, **fields))
        alias = self.external / 'alias'
        alias.symlink_to(self.store.path, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'private state'):
            self.preview(self.draft('export-chats', directory=str(alias)))
        dangling = self.external / 'dangling.zip'
        dangling.symlink_to(self.external / 'not-there')
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.preview(self.draft('export-settings', filename=dangling.name))
        with self.assertRaises(ValueError):
            self.draft('import-chats', content='browser-supplied bytes')
        self.assertEqual(len(transfers.metadata(self.app, 'example', {'instance': self.instance})['drafts']), 6)
        self.assertFalse((self.store.path / 'transfers').exists())

    def test_settings_export_native_bytes_matching_digest_and_no_overwrite(self):
        review, body = self.reviewed('export-settings')
        self.assertIsNone(review['count'])
        job = self.apply(body)
        self.assertEqual(job['status'], 'succeeded', job)
        path = Path(review['path'])
        with settings_archive.open_settings(path) as opened:
            self.assertEqual(opened.settings['memory'], '4g')
        archive_digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(job['transfer_result'], {'path': str(path), 'notices': [], 'sha256': archive_digest})
        self.assertEqual(self.apply(body), job)
        self.launch.assert_called_once()
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.reviewed('export-settings')

    def test_host_output_identity_and_settings_sidecars_are_checked_after_review(self):
        directory = self.external / 'selected'
        directory.mkdir()
        _, body = self.reviewed('export-settings', directory=str(directory))
        directory.rename(self.external / 'original')
        directory.mkdir()
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'directory changed'):
            self.apply(body)
        _, body = self.reviewed('export-settings')
        write_json(self.state / 'editor.json', {**editor_settings.DEFAULTS, 'allow_uploads': not editor_settings.DEFAULTS['allow_uploads']})
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'inputs changed'):
            self.apply(body)
        _, body = self.reviewed('export-settings')
        (self.state / 'software' / 'Dockerfile').write_text('FROM changed\n')
        with self.assertRaises(manager_jobs.ReviewRefused):
            self.apply(body)
        self.launch.assert_not_called()

    def test_import_and_export_real_pi_chats_only_bounded_durable_results(self):
        original = self.source.read_bytes()
        review, body = self.reviewed('import-chats')
        self.assertEqual(review['count'], 1)
        job = self.apply(body)
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(job['transfer_result'], {'added': 1, 'skipped': 0, 'path': str(self.source),
            'sha256': hashlib.sha256(original).hexdigest()})
        self.assertFalse(self.staged(body).exists())
        self.assertEqual(self.source.read_bytes(), original)
        installed, = self.home.rglob('*.jsonl')
        self.assertIn('private chat sentinel', installed.read_text())
        self.assertEqual(json.loads(installed.read_text().splitlines()[0])['cwd'], '/workspace')
        review, body = self.reviewed('export-chats')
        job = self.apply(body)
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(job['transfer_result'], {'path': review['path'], 'count': 1})
        with ZipFile(review['path']) as archive:
            self.assertEqual(len(session_archive.archive_members(archive)), 1)
        review, body = self.reviewed('import-chats', source=review['path'])
        self.assertEqual(self.apply(body)['transfer_result']['skipped'], 1)
        for kind in ('drafts', 'reviews', 'jobs'):
            self.assertNotIn('private chat sentinel', json.dumps(self.store.list(kind)))

    def test_failed_admission_retains_draft_and_original_but_no_derived_copy(self):
        draft = self.draft('import-chats')
        review = self.preview(draft)
        body = {'review': review['id'], 'instance': self.instance, 'invocation': secrets.token_hex(16)}
        transfers.save_draft(self.app, 'example', {'id': draft['id'], 'instance': self.instance, 'revision': 1,
            'values': self.values('import-chats', source='')})
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'draft changed'):
            self.apply(body)
        self.assertFalse(self.staged(body).exists())
        self.assertEqual(self.store.get('drafts', draft['id'])['revision'], 2)
        _, body = self.reviewed('import-chats')
        self.source.write_bytes(self.source.read_bytes() + b'\n')
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'backup changed'):
            self.apply(body)
        self.assertEqual(self.store.list('jobs'), [])
        self.assertFalse(self.staged(body).exists())
        self.launch.assert_not_called()

    def test_worker_uses_staged_bytes_if_original_replaced_and_lost_reply_returns_once(self):
        self.launch.side_effect = None
        _, body = self.reviewed('import-chats')
        original = self.source.read_bytes()
        admitted = self.apply(body)
        self.assertEqual(admitted['status'], 'admitted')
        copied = self.staged(body)
        self.assertEqual(copied.read_bytes(), original)
        self.assertEqual(copied.stat().st_mode & 0o777, 0o400)
        self.source.write_text('replacement host content')
        with manager_lifecycle.claim(self.store, body['review']) as fd:
            self.assertTrue(transfers.execute(self.root, body['review'], os.dup(fd)))
        job = self.apply(body)
        self.assertEqual(job['status'], 'succeeded')
        self.assertFalse(copied.exists())
        self.assertEqual(self.source.read_text(), 'replacement host content')
        self.assertIn('private chat sentinel', next(self.home.rglob('*.jsonl')).read_text())
        self.launch.assert_called_once()
        cold = Application(self.root)
        self.addCleanup(cold.close)
        with patch.object(cold, 'sandbox', side_effect=AssertionError('retry must use the receipt first')):
            self.assertEqual(transfers.apply(cold, 'example', body, 'reconnected session'), job)
        with self.assertRaisesRegex(ValueError, 'already been submitted'):
            self.apply({**body, 'invocation': secrets.token_hex(16)})
        with manager_lifecycle.claim(self.store, body['review']) as fd, self.assertRaisesRegex(ValueError, 'unconsumed'):
            transfers.execute(self.root, body['review'], os.dup(fd))

    def test_failed_and_uncertain_admitted_imports_retain_private_copy_without_replay(self):
        self.launch.side_effect = None
        _, body = self.reviewed('import-chats')
        self.apply(body)
        self.container['Id'] = 'replacement-id'
        with manager_lifecycle.claim(self.store, body['review']) as fd:
            self.assertFalse(transfers.execute(self.root, body['review'], os.dup(fd)))
        self.assertEqual(self.apply(body)['status'], 'failed')
        self.assertTrue(self.staged(body).exists())
        self.transfer.assert_not_called()
        _, body = self.reviewed('import-chats')
        self.apply(body)
        self.transfer.side_effect = ValueError('private chat sentinel')
        with manager_lifecycle.claim(self.store, body['review']) as fd:
            self.assertFalse(transfers.execute(self.root, body['review'], os.dup(fd)))
        job = self.apply(body)
        self.assertEqual(job['status'], 'uncertain')
        self.assertNotIn('private chat sentinel', json.dumps(job))
        self.assertTrue(self.staged(body).exists())
        self.transfer.assert_called_once()

    def test_unavailable_native_agent_stopped_condition_and_manifest(self):
        self.config['primary_agent'] = 'codex'
        write_json(self.state / 'config.json', self.config)
        with self.assertRaisesRegex(ValueError, 'Stop sandbox'):
            self.reviewed('export-chats')
        self.container['State']['Status'] = 'exited'
        backup = self.external / 'native.zip'
        chat_history.backup_zip({**self.config, 'working_directory': 'different'}, backup, io.BytesIO(b'opaque native backup'))
        with self.assertRaisesRegex(ValueError, 'different starting folder'):
            self.reviewed('import-chats', source=str(backup))
        backup.unlink()
        chat_history.backup_zip({**self.config, 'primary_agent': 'claude'}, backup, io.BytesIO(b'opaque native backup'))
        with self.assertRaisesRegex(ValueError, 'Claude'):
            self.reviewed('import-chats', source=str(backup))
        backup.unlink()
        chat_history.backup_zip(self.config, backup, io.BytesIO(b'opaque native backup'))
        review, body = self.reviewed('import-chats', source=str(backup))
        self.assertIsNone(review['count'])
        self.assertIn('stopped', ' '.join(review['notes']))
        self.launch.side_effect = None
        self.apply(body)
        self.container['State']['Status'] = 'running'
        with manager_lifecycle.claim(self.store, body['review']) as fd:
            self.assertFalse(transfers.execute(self.root, body['review'], os.dup(fd)))
        self.assertIn('Stop sandbox', self.apply(body)['error'])
        self.assertTrue((self.store.path / 'transfers' / (body['review'] + '.zip')).exists())
        self.transfer.assert_not_called()

    def test_forged_requests_stale_sessions_and_changed_output_rejected(self):
        review, body = self.reviewed('export-chats')
        for invalid in ({**body, 'path': '/tmp/unreviewed.zip'}, {**body, 'instance': '1' * 32}):
            with self.assertRaises(ValueError):
                self.apply(invalid)
        with self.assertRaisesRegex(ValueError, 'session'):
            transfers.apply(self.app, 'example', body, 'different session')
        self.launch.side_effect = None
        self.apply(body)
        path = Path(review['path'])
        path.write_bytes(b'keep existing file')
        with manager_lifecycle.claim(self.store, body['review']) as fd:
            self.assertFalse(transfers.execute(self.root, body['review'], os.dup(fd)))
        self.assertEqual(self.apply(body)['status'], 'failed')
        self.assertEqual(path.read_bytes(), b'keep existing file')
        self.transfer.assert_not_called()

    def test_archive_revision_covers_modes_and_empty_package_directories(self):
        _, body = self.reviewed('export-settings')
        instructions = self.state / 'software' / 'profile.md'
        instructions.chmod(instructions.stat().st_mode ^ 0o020)
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'inputs changed'):
            self.apply(body)
        _, body = self.reviewed('export-settings')
        (self.state / 'software' / 'empty').mkdir()
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'inputs changed'):
            self.apply(body)
        self.launch.assert_not_called()

    def test_selected_alias_suffix_and_replacement_between_check_and_native_import(self):
        alias = self.external / 'selected.JSONL'
        data = self.source.rename(self.external / 'saved-data')
        alias.symlink_to(data)
        wrong_format = self.external / 'wrong.zip'
        wrong_format.symlink_to(data)
        with self.assertRaisesRegex(ValueError, 'damaged'):
            self.reviewed('import-chats', source=str(wrong_format))
        review, body = self.reviewed('import-chats', source=str(alias))
        self.assertEqual(review['path'], str(alias))
        restore = operations.Service.import_chats
        replacement = b'preserve the other file'
        def swap(service, name, path, *, source=None):
            self.assertEqual(path.suffix, '.JSONL')
            self.assertEqual(source.tell(), 0)
            path.rename(path.with_suffix('.moved'))
            path.write_bytes(replacement)
            return restore(service, name, path, source=source)
        with patch.object(operations.Service, 'import_chats', autospec=True, side_effect=swap):
            job = self.apply(body)
        self.assertEqual(job['status'], 'succeeded', job)
        staged = self.store.path / 'transfers' / (body['review'] + '.JSONL')
        self.assertEqual(staged.read_bytes(), replacement)
        self.assertIn('private chat sentinel', next(self.home.rglob('*.jsonl')).read_text())
        self.assertTrue(alias.is_symlink())

    def test_lost_admission_ack_keeps_staging_and_never_relaunches(self):
        _, body = self.reviewed('import-chats')
        real_admit = manager_jobs.admit
        def lose_ack(store, review, invocation, fingerprint, saved, *, job_id=None):
            real_admit(store, review, invocation, fingerprint, saved, job_id=job_id)
            raise OSError('simulated lost admission acknowledgment')
        with patch.object(manager_jobs, 'admit', autospec=True, side_effect=lose_ack), self.assertRaisesRegex(OSError, 'acknowledgment'):
            self.apply(body)
        self.assertEqual(self.apply(body)['status'], 'admitted')
        self.assertEqual(self.staged(body).read_bytes(), self.source.read_bytes())
        abandoned = manager_lifecycle.observe(self.store, self.store.get('jobs', body['review']))
        self.assertEqual(abandoned['status'], 'uncertain')
        self.assertEqual(self.apply(body)['status'], 'uncertain')
        self.assertTrue(self.staged(body).exists())
        self.launch.assert_not_called()

    def test_destination_swap_during_native_publication_cannot_write_factory_state(self):
        export = operations.Service.export_settings
        for portable in (False, True):
            selected = self.external / ('portable' if portable else 'host')
            selected.mkdir()
            review, body = self.reviewed('export-settings', directory=str(selected))
            moved = selected.with_name(selected.name + '-original')
            def redirect(service, name, output):
                selected.rename(moved)
                selected.symlink_to(self.state, target_is_directory=True)
                return export(service, name, output)
            with patch.object(operations.Service, 'export_settings', autospec=True, side_effect=redirect):
                if portable:
                    with patch.object(transfers, '_descriptor_path', autospec=True, return_value=None):
                        job = self.apply(body)
                else:
                    job = self.apply(body)
            self.assertEqual(job['status'], 'uncertain', job)
            leaf = Path(review['path']).name
            self.assertFalse((self.state / leaf).exists())
            with settings_archive.open_settings(moved / leaf) as opened:
                self.assertEqual(opened.settings['memory'], '4g')

    def test_stopped_native_backup_and_restore_report_file_counts_without_reading_tar_at_review(self):
        self.config['primary_agent'] = 'codex'
        write_json(self.state / 'config.json', self.config)
        self.container['State']['Status'] = 'exited'
        previous = self.home / '.codex' / 'history.jsonl'
        previous.parent.mkdir()
        previous.write_bytes(b'{"text":"native history sentinel"}\n')
        review, body = self.reviewed('export-chats')
        job = self.apply(body)
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(job['transfer_result'], {'count': None, 'path': review['path']})
        self.assertEqual(previous.read_bytes(), b'{"text":"native history sentinel"}\n')
        self.home = self.external / 'empty-home'
        self.home.mkdir()
        review, body = self.reviewed('import-chats', source=review['path'])
        self.assertIsNone(review['count'])
        job = self.apply(body)
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(job['transfer_result']['added'], 1)
        self.assertEqual(job['transfer_result']['skipped'], 0)
        self.assertEqual((self.home / '.codex' / 'history.jsonl').read_bytes(), previous.read_bytes())
        self.assertEqual(self.container['State']['Status'], 'exited')

    def test_discard_cleans_only_verified_unadmitted_copies_and_preserves_receipts(self):
        for state in ('unused', 'changed', 'failed', 'uncertain', 'admitted'):
            with self.subTest(state=state):
                draft = self.draft('import-chats')
                review = self.preview(draft)
                body = {'review': review['id'], 'instance': self.instance, 'invocation': secrets.token_hex(16)}
                path = self.staged(body)
                if state in ('unused', 'changed'):
                    plan = self.store.get('reviews', review['id'])['plan']
                    path = transfers._stage_path(self.store, review['id'], plan)
                    transfers._stage(self.store, review['id'], plan, self.config, path)
                    if state == 'changed':
                        path.unlink()
                        path.write_text('preserve replacement')
                else:
                    self.launch.side_effect = None
                    self.apply(body)
                    if state != 'admitted':
                        manager_jobs.publish(self.store, review['id'], {'status': state}, expected=('admitted',))
                with self.assertRaisesRegex(ValueError, 'current saved'):
                    transfers.discard_draft(self.store, draft['id'], draft['revision'] + 1)
                self.assertTrue(path.exists())
                transfers.discard_draft(self.store, draft['id'], draft['revision'])
                self.assertIsNone(self.store.get('drafts', draft['id']))
                self.assertEqual(path.exists(), state != 'unused')
                if state not in ('unused', 'changed'):
                    self.assertEqual(self.apply(body)['status'], state)
                self.assertTrue(self.source.exists())

    def test_paired_http_review_apply_discard_and_cold_job_result(self):
        async def workflow():
            http = manager_http.HTTP(self.root, 'http://127.0.0.1:12345', application=self.app)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=http.app()), base_url=http.origin) as client:
                base = '/api/sandboxes/example/transfers/'
                response = await client.post(base + 'metadata', json={'instance': self.instance})
                self.assertEqual(response.status_code, 403)
                origin = {'Origin': http.origin}
                paired = await client.post('/api/pair', headers=origin, json={'code': http.pair().split('#pair=')[1]})
                headers = {**origin, 'Authorization': 'Bearer ' + paired.json()['token']}
                async def post(path, body):
                    response = await client.post(path, headers=headers, json=body)
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()
                meta = await post(base + 'metadata', {'instance': self.instance})
                draft = await post(base + 'draft', {'instance': meta['instance'], 'id': secrets.token_hex(16),
                    'revision': 0, 'values': self.values('export-settings')})
                review = await post(base + 'review', {'instance': self.instance, 'draft': draft['id'], 'revision': 1})
                body = {'instance': self.instance, 'review': review['id'], 'invocation': secrets.token_hex(16)}
                job = await post(base + 'apply', body)
                self.assertEqual(job['status'], 'succeeded', job)
                self.assertEqual(job['steps'][0]['status'], 'completed')
                await post('/api/drafts/' + draft['id'] + '/discard', {'revision': 1})
                self.assertEqual((await post(base + 'metadata', {'instance': self.instance}))['drafts'], [])
                cold = await client.get('/api/jobs/' + job['id'], headers=headers)
                self.assertEqual(cold.json()['transfer_result'], job['transfer_result'])
                self.assertEqual((await post(base + 'apply', body))['id'], job['id'])
                self.assertEqual(job['transfer_result']['sha256'], hashlib.sha256(Path(review['path']).read_bytes()).hexdigest())
        asyncio.run(workflow())

    def test_transfer_results_belong_only_to_confirmed_transfer_jobs(self):
        result = {'path': str(self.external / 'settings.zip'), 'sha256': 'b' * 64, 'notices': []}
        for kind, status in [('transfer', 'running'), ('transfer', 'uncertain'), ('lifecycle', 'succeeded')]:
            self.assertNotIn('transfer_result', manager_jobs.public({'kind': kind, 'status': status, 'transfer_result': result}))

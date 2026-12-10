"""The web adapter preserves the native immutable chat preview and exact admission."""
import copy
import json
import os
from pathlib import Path
import secrets
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from ai_sandbox_factory import (chat_history, manager_chat_copy as copying, manager_jobs,
                                manager_lifecycle, manager_store, manager_transfers,
                                sandbox, session_archive, session_transfer)
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class ChatCopy(fixture.ManagerFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.config.update(primary_agent='pi', uid=os.getuid(), gid=os.getgid())
        write_json(self.state / 'config.json', self.config)
        self.target_state = self.root / 'destination'
        self.target_state.mkdir()
        self.target = {**self.config, 'name': 'destination', 'workspace': str(self.root / 'another-workspace')}
        Path(self.config['workspace']).mkdir()
        Path(self.target['workspace']).mkdir()
        write_json(self.target_state / 'config.json', self.target)
        (self.target_state / 'allowlist.txt').write_text('example.test:443\n')
        self.instance = self.app.instance(self.state)
        self.target_instance = self.app.instance(self.target_state)
        self.store, self.session = self.app.store, 'browser session'
        self.calls = []
        self.enterContext(patch.object(session_transfer, 'build', autospec=True))
        self.export = self.enterContext(patch.object(chat_history, 'export_chats', autospec=True, side_effect=self.export_chats))
        self.enterContext(patch.object(sandbox, 'inspect', autospec=True, return_value={'Id': 'container', 'State': {'Status': 'exited'}}))
        self.enterContext(patch.object(manager_transfers, '_binding', autospec=True, return_value={'workspace': 'destination-container'}))
        self.enterContext(patch.object(session_transfer.Transfer, 'run', autospec=True, side_effect=self.convert))
        self.launch = self.enterContext(patch.object(manager_lifecycle, 'launch', autospec=True,
            side_effect=lambda store, job, fd: copying.execute(store.root, job['id'], os.dup(fd))))

    def export_chats(self, config, state, output):
        with ZipFile(output, 'w') as archive:
            archive.comment = session_archive.FORMAT
            archive.writestr('sessions/--workspace--/chat.jsonl', '{"type":"session","id":"source-id","cwd":"/workspace"}\n')
        return output, 1

    def convert(self, transfer, request, target=None):
        self.assertTrue((transfer.source / 'sessions/--workspace--/chat.jsonl').is_file())
        request['source_agent'] = transfer.agent
        self.calls.append(copy.deepcopy(request))
        if request['operation'] == 'list':
            return [{'path': 'sessions/--workspace--/chat.jsonl', 'title': 'Earlier conversation', 'cwd': '/workspace'},
                    {'path': 'sessions/--workspace--/broken.jsonl', 'error': 'private parser sentinel'}]
        return {'source': {'events': {'message': 3}}, 'dropped_events': {'thinking:unsupported': 2},
                'warnings': [{'message': 'Unsupported display content omitted.'}],
                'conversion_preferences': {'model_provider': 'local', 'model': 'example'}}

    def capture(self):
        return copying.capture(self.app, 'example', {'instance': self.instance, 'id': secrets.token_hex(16)})

    def review(self):
        source = self.capture()
        values = {'snapshot': source['id'], 'path': source['rows'][0]['path'],
                  'target': 'destination', 'target_instance': self.target_instance}
        draft = copying.save_draft(self.app, 'example', {'instance': self.instance, 'id': secrets.token_hex(16),
                        'revision': 0, 'values': values})
        review = copying.preview(self.app, 'example', {'instance': self.instance, 'draft': draft['id'], 'revision': draft['revision']}, self.session)
        return source, draft, review, {'instance': self.instance, 'review': review['id'], 'invocation': secrets.token_hex(16)}

    def test_native_capture_preview_and_worker_restore_exact_request_without_reexport(self):
        source, draft, review, body = self.review()
        self.assertNotIn('private parser sentinel', json.dumps(source))
        self.assertNotIn('config', source)
        self.assertEqual(review['messages'], 3)
        expected = copy.deepcopy(self.store.get('reviews', review['id'])['plan']['request'])
        self.assertEqual(expected['expected_preferences'], {'model_provider': 'local', 'model': 'example'})
        # The immutable snapshot outlives the original source sandbox.
        (self.state / 'config.json').unlink()
        job = copying.apply(self.app, 'example', body, self.session)
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(copying.apply(self.app, 'example', body, self.session), job)
        self.assertEqual(self.calls[-1], {**expected, 'operation': 'apply'})
        self.assertEqual([row['operation'] for row in self.calls], ['list', 'preview', 'apply'])
        self.export.assert_called_once()
        self.launch.assert_called_once()
        self.assertTrue(copying._path(self.store, source['id']).exists())
        self.assertEqual(self.store.get('drafts', draft['id'])['revision'], 1)

    def test_source_digest_and_parsing_identity_are_bound_at_admission_and_worker(self):
        for field in ('sha256', 'config'):
            with self.subTest(field=field):
                source, _, review, body = self.review()
                record = self.store.get('reviews', source['id'])
                if field == 'sha256':
                    record[field] = '0' * 64
                else:
                    record[field]['primary_agent'] = 'codex'
                self.store.put('reviews', source['id'], record)
                with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'source snapshot changed'):
                    copying.apply(self.app, 'example', body, self.session)
                self.assertIsNone(self.store.get('jobs', review['id']))
        source, _, review, body = self.review()
        self.launch.side_effect = None
        copying.apply(self.app, 'example', body, self.session)
        record = self.store.get('reviews', source['id'])
        record['sha256'] = 'f' * 64
        self.store.put('reviews', source['id'], record)
        before = len(self.calls)
        with manager_lifecycle.claim(self.store, review['id']) as fd:
            self.assertFalse(copying.execute(self.root, review['id'], os.dup(fd)))
        self.assertEqual(len(self.calls), before)
        self.assertEqual(self.store.get('jobs', review['id'])['status'], 'failed')

    def test_target_replacement_and_draft_changes_refuse_before_admission(self):
        _, draft, review, body = self.review()
        manager_store.atomic_json(self.target_state / '.manager-instance', secrets.token_hex(16))
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'recreated'):
            copying.apply(self.app, 'example', body, self.session)
        manager_store.atomic_json(self.target_state / '.manager-instance', self.target_instance)
        copying.save_draft(self.app, 'example', {'instance': self.instance, 'id': draft['id'], 'revision': 1,
                                               'values': {**draft['sections'][0]['values'], 'path': ''}})
        with self.assertRaisesRegex(manager_jobs.ReviewRefused, 'draft'):
            copying.apply(self.app, 'example', body, self.session)
        self.assertIsNone(self.store.get('jobs', review['id']))

    def test_explicit_selection_no_same_source_and_private_stage_substitution(self):
        source = self.capture()
        values = {'snapshot': source['id'], 'path': source['rows'][0]['path'], 'target': 'example', 'target_instance': self.instance}
        with self.assertRaisesRegex(ValueError, 'different destination'):
            copying.save_draft(self.app, 'example', {'instance': self.instance, 'id': secrets.token_hex(16), 'revision': 0, 'values': values})
        source, _, review, body = self.review()
        path = copying._path(self.store, source['id'])
        replacement = self.root / 'replacement.zip'
        path.rename(replacement)
        path.symlink_to(replacement)
        with self.assertRaises(OSError):
            copying.apply(self.app, 'example', body, self.session)
        self.assertIsNone(self.store.get('jobs', review['id']))

    def test_uncertain_write_retains_inputs_and_exact_retry_never_replays(self):
        source, draft, review, body = self.review()
        original = session_transfer.Transfer.apply
        def interrupted(transfer):
            original(transfer)
            raise ValueError('private transcript sentinel after write')
        with patch.object(session_transfer.Transfer, 'apply', autospec=True, side_effect=interrupted):
            job = copying.apply(self.app, 'example', body, self.session)
        self.assertEqual(job['status'], 'uncertain')
        self.assertNotIn('private transcript sentinel', json.dumps(job))
        self.assertTrue(copying._path(self.store, source['id']).is_file())
        self.assertIsNotNone(self.store.get('drafts', draft['id']))
        self.assertEqual(copying.apply(self.app, 'example', body, self.session), job)
        self.assertEqual(sum(row['operation'] == 'apply' for row in self.calls), 1)

    def test_interrupted_capture_finishes_exact_staged_zip_without_source_or_reexport(self):
        key = secrets.token_hex(16)
        publish = self.store.put
        def interrupted(kind, item, value):
            if value.get('kind') == 'chat-source':
                raise OSError('synthetic process exit before final receipt')
            return publish(kind, item, value)
        with patch.object(self.store, 'put', autospec=True, side_effect=interrupted):
            with self.assertRaises(OSError):
                copying.capture(self.app, 'example', {'instance': self.instance, 'id': key})
        self.assertEqual(self.store.get('reviews', key)['kind'], 'chat-source-pending')
        (self.state / 'config.json').unlink()
        recovered = copying.capture(self.app, 'example', {'instance': self.instance, 'id': key})
        self.assertEqual(recovered['id'], key)
        self.export.assert_called_once()
        self.assertEqual(self.store.get('reviews', key)['kind'], 'chat-source')
        self.assertEqual(copying.capture(self.app, 'example', {'instance': self.instance, 'id': key}), recovered)

    def test_partial_capture_is_retained_and_parser_diagnostics_stay_private(self):
        key = secrets.token_hex(16)
        self.store.put('reviews', key, {'kind': 'chat-source-pending', 'root': self.store.identity, 'id': key,
                    'name': 'example', 'instance': self.instance, 'created': 1, 'config': self.config})
        path = copying._path(self.store, key)
        path.write_bytes(b'private incomplete transcript sentinel')
        path.chmod(0o600)
        with self.assertRaisesRegex(ValueError, 'cannot be verified') as caught:
            copying.capture(self.app, 'example', {'instance': self.instance, 'id': key})
        self.assertNotIn('sentinel', str(caught.exception))
        self.assertEqual(path.read_bytes(), b'private incomplete transcript sentinel')
        self.export.assert_not_called()
        source = self.capture()
        values = {'snapshot': source['id'], 'path': source['rows'][0]['path'], 'target': 'destination', 'target_instance': self.target_instance}
        draft = copying.save_draft(self.app, 'example', {'instance': self.instance, 'id': secrets.token_hex(16), 'revision': 0, 'values': values})
        with patch.object(session_transfer.Transfer, 'preview', autospec=True, side_effect=ValueError('private converter transcript sentinel')):
            with self.assertRaises(ValueError) as caught:
                copying.preview(self.app, 'example', {'instance': self.instance, 'draft': draft['id'], 'revision': 1}, self.session)
        self.assertNotIn('sentinel', str(caught.exception))

    def test_existing_capture_record_cannot_redirect_its_exact_id(self):
        source = self.capture()
        other = secrets.token_hex(16)
        record = self.store.get('reviews', source['id'])
        self.store.put('reviews', other, record)
        with self.assertRaisesRegex(ValueError, 'another source'):
            copying.capture(self.app, 'example', {'instance': self.instance, 'id': other})
        self.export.assert_called_once()

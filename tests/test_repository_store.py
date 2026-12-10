from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory.connectors.companion.repository_store import Store, identity


class RepositoryTokens(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'tokens.json'
        self.repo = {'url': 'https://gitlab.example.com/team/project', 'forge': 'gitlab'}

    def test_new_private_volume_does_not_require_a_keyring_or_token(self):
        store = Store(self.path)
        self.assertEqual(store.records, {})
        self.assertEqual(store.metadata(), {})
        self.assertFalse(self.path.exists())

    def test_token_persists_but_metadata_never_contains_it(self):
        store = Store(self.path)
        identifier = store.save(self.repo, 'synthetic-private-token')
        restored = Store(self.path)
        self.assertEqual(restored.records[identifier]['token'], 'synthetic-private-token')
        self.assertEqual(restored.metadata()[identifier]['url'], self.repo['url'])
        self.assertNotIn('synthetic-private-token', json.dumps(restored.metadata()))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_rotation_replaces_only_the_selected_repository_token(self):
        store = Store(self.path)
        first = store.save(self.repo, 'synthetic-first')
        second = store.save({**self.repo, 'url': self.repo['url'] + '-other'}, 'synthetic-other')
        store.save(self.repo, 'synthetic-replacement')
        self.assertEqual(store.records[first]['token'], 'synthetic-replacement')
        self.assertEqual(store.records[second]['token'], 'synthetic-other')

    def test_revision_changes_on_tied_clock_saves_and_reads_legacy_records(self):
        key = identity(self.repo)
        instant = datetime(2026, 1, 2, tzinfo=timezone.utc)
        record = {**self.repo, 'saved_at': instant.isoformat(timespec='seconds'), 'token': 'synthetic-original'}
        self.path.write_text(json.dumps({'version': 1, 'tokens': {key: record}}))
        os.utime(self.path, (instant.timestamp(), instant.timestamp()))
        store = Store(self.path)
        revisions = [store.metadata()[key]['revision']]
        with patch('ai_sandbox_factory.connectors.companion.repository_store.datetime', wraps=datetime) as clock:
            clock.now.return_value = instant
            for token in ('synthetic-first', 'synthetic-second'):
                store.save(self.repo, token)
                store = Store(self.path)
                metadata = store.metadata()[key]
                self.assertEqual(set(metadata), {'url', 'forge', 'saved_at', 'revision'})
                self.assertNotIn(token, json.dumps(metadata))
                self.assertEqual(set(store.records[key]), set(record))
                self.assertEqual(datetime.fromisoformat(metadata['saved_at']).replace(microsecond=0), instant)
                revisions.append(metadata['revision'])
            # A prior v1 helper can rewrite an unrelated project after a
            # backwards clock step, leaving an mtime older than this token.
            peer = {**self.repo, 'url': self.repo['url'] + '-other'}
            store.save(peer, 'synthetic-peer')
            os.utime(self.path, (instant.timestamp()-1, instant.timestamp()-1))
            store = Store(self.path)
            self.assertTrue(store.forget(key))
            store = Store(self.path)
            store.save(self.repo, 'synthetic-first')
            revisions.append(store.metadata()[key]['revision'])
            self.assertGreater(datetime.fromisoformat(store.metadata()[key]['saved_at']),
                               datetime.fromisoformat(metadata['saved_at']))
            self.assertEqual(store.records[identity(peer)]['token'], 'synthetic-peer')
        self.assertEqual(len(set(revisions)), 4)

    def test_failed_save_keeps_previous_file_and_in_memory_credentials(self):
        store = Store(self.path)
        identifier = store.save(self.repo, 'synthetic-original')
        before = self.path.read_bytes()
        with patch('os.replace', side_effect=OSError('fixture disk failure')):
            with self.assertRaisesRegex(ValueError, 'fixture disk failure'):
                store.save(self.repo, 'synthetic-new-token')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(store.records[identifier]['token'], 'synthetic-original')
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_forgetting_a_token_is_explicit_and_idempotent(self):
        store = Store(self.path)
        identifier = store.save(self.repo, 'synthetic-token')
        self.assertTrue(store.forget(identifier))
        self.assertFalse(store.forget(identifier))
        self.assertEqual(Store(self.path).records, {})

    def test_failed_forget_preserves_the_private_file_and_saved_token(self):
        store = Store(self.path)
        identifier = store.save(self.repo,'synthetic-token')
        before = self.path.read_bytes()
        with patch('os.replace',side_effect=OSError('fixture disk failure')), self.assertRaisesRegex(ValueError,'fixture disk failure'):
            store.forget(identifier)
        self.assertEqual(store.records[identifier]['token'],'synthetic-token')
        self.assertEqual(self.path.read_bytes(),before)

    def test_credentials_cannot_be_rebound_to_another_repository(self):
        store = Store(self.path)
        identifier = store.save(self.repo, 'synthetic-token')
        value = json.loads(self.path.read_text())
        value['tokens'][identifier]['url'] += '-other'
        self.path.write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, 'invalid repository binding'):
            Store(self.path)
        self.assertEqual(identifier, identity(self.repo))

    def test_authentication_header_values_are_validated_without_echoing_them(self):
        for token in ('', 'token with spaces', 'token\nHeader: value', 'token\rHeader: value', '非ASCII'):
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, 'ASCII repository access token') as caught:
                Store(self.path).save(self.repo, token)
            if token:
                self.assertNotIn(token, str(caught.exception))

    def test_damaged_store_is_not_silently_replaced(self):
        self.path.write_text('{"version":1,"tokens":')
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'line 1, column'):
            Store(self.path)
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()

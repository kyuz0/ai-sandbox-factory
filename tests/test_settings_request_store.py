"""Durable single slots and the receiver's atomic decision boundaries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
import hashlib
from pathlib import Path
import secrets
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from ai_sandbox_factory.connectors.companion import request_store
from ai_sandbox_factory.connectors.companion.request_store import Store


class RequestStore(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'requests.sqlite'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.instance = secrets.token_hex(16)
        self.token = secrets.token_urlsafe(32)
        self.capabilities = ['add_destinations', 'set_web_search_enabled']
        self.store.register(self.instance, hashlib.sha256(self.token.encode()).hexdigest(), self.capabilities)
        self.request = {'version': 1, 'intent': {'type': 'add_destinations', 'destinations': [
            {'host': 'docs.example.com', 'port': 443}]}, 'reason': 'Read documentation needed for the task.'}

    def test_permission_activity_retention_restart_and_forget(self):
        peer = secrets.token_hex(16)
        self.store.register(peer, hashlib.sha256(b'other').hexdigest(), self.capabilities)
        receipt = self.store.submit(peer, self.request)
        self.store.decide(peer, receipt['id'], 'cancelled')
        ids = []
        for _ in range(202):
            value = self.store.submit(self.instance, self.request)
            ids.append(value['id'])
            self.store.decide(self.instance, value['id'], 'rejected')
        current = self.store.submit(self.instance, self.request)
        self.store.disable(self.instance)
        self.store.close()
        self.store = Store(self.path)
        result = self.store.history(self.instance)
        self.assertFalse(result['incomplete'])
        self.assertEqual([r['id'] for r in result['rows']], [current['id'], *reversed(ids[2:])])
        self.assertNotIn(self.request['reason'], str(result))
        self.assertNotIn(self.token, str(result))
        self.store.revoke(self.instance)
        self.assertEqual([r['id'] for r in self.store.history(peer)['rows']], [receipt['id']])
        self.assertEqual(self.store.database.execute('SELECT count(*) FROM request_history').fetchone()[0], 1)
        self.store.reconcile([])
        self.assertEqual(self.store.database.execute('SELECT count(*) FROM request_history').fetchone()[0], 0)

    def test_failed_permission_result_after_approval_and_duplicate_delivery(self):
        value = self.store.submit(self.instance, self.request)
        job = secrets.token_hex(16)
        self.store.claim(self.instance, value['id'], self.store.get(self.instance)['hash'], job)
        self.assertEqual(self.store.history(self.instance)['rows'][0]['state'], 'applying')
        for _ in range(2):
            self.assertTrue(self.store.settle(self.instance, value['id'], job, 'failed', 'private diagnostic')['settled'])
        row, = self.store.history(self.instance)['rows']
        self.assertTrue(row['claimed_at'])
        self.assertEqual(row['state'], 'failed')
        self.assertNotIn('private diagnostic', str(row))
        self.assertEqual(row['target'], 'docs.example.com:443')
        self.assertEqual(row['sequence'], 1)

    def test_history_storage_fault_never_reverses_a_decision(self):
        def decide():
            request = self.store.submit(self.instance, self.request)
            return self.store.decide(self.instance, request['id'], 'rejected')
        decide()
        self.store.database.execute("""CREATE TRIGGER storage_failure BEFORE INSERT ON request_history
                                       BEGIN SELECT RAISE(ROLLBACK, 'full'); END""")
        value = decide()
        self.assertEqual(self.store.get(self.instance)['state'], 'rejected')
        self.assertEqual(self.store.history(self.instance)['rows'][0]['id'], value['id'])
        self.store.database.execute('DROP TRIGGER storage_failure')
        decide()
        self.store.close()
        self.store = Store(self.path)
        self.assertTrue(self.store.history(self.instance)['incomplete'])

    def test_retry_conflict_cancel_and_latest_receipt(self):
        first = self.store.submit(self.instance, self.request)
        self.assertEqual(self.store.submit(self.instance, self.request), first)
        other = {**self.request, 'reason': 'Another task.'}
        with self.assertRaisesRegex(ValueError, first['id']):
            self.store.submit(self.instance, other)
        self.assertEqual(self.store.decide(self.instance, first['id'], 'cancelled')['state'], 'cancelled')
        second = self.store.submit(self.instance, other)
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(self.store.get(self.instance, first['id'])['state'], 'cancelled')
        self.assertEqual(self.store.get(self.instance)['id'], second['id'])
        with self.assertRaises(ValueError):
            self.store.decide(self.instance, first['id'], 'rejected')
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')

    def test_expired_scratch_request_cannot_be_claimed_or_block_the_next_request(self):
        self.store.register(self.instance, hashlib.sha256(self.token.encode()).hexdigest(),
                            [*self.capabilities, 'scratch_vm'])
        request = dict(version=2, changes=[dict(type='scratch_vm', action='reset', revision='b' * 64)],
                       reason='Reset the scratch VM for a clean build.')
        with patch.object(request_store, 'SCRATCH_LIFETIME', timedelta(seconds=-1)):
            submitted = self.store.submit(self.instance, request)
        with self.assertRaisesRegex(ValueError, 'no longer pending'):
            self.store.claim(self.instance, submitted['id'], request_store.contract.digest(request), secrets.token_hex(16))
        latest, = self.store.summaries()
        self.assertEqual(latest['state'], 'cancelled')
        self.assertIn('expired', latest['message'])
        self.assertNotIn('expires_at', self.store.submit(self.instance, self.request))

    def test_every_bundle_member_is_checked_before_submission_and_again_at_claim(self):
        bundle = {'version': 2, 'changes': [self.request['intent'],
            {'type': 'install_system_packages', 'packages': ['jq']},
            {'type': 'set_web_search_enabled', 'enabled': True}], 'reason': self.request['reason']}
        with self.assertRaisesRegex(ValueError, 'not available'):
            self.store.submit(self.instance, bundle)
        self.assertIsNone(self.store.get(self.instance))
        capabilities = ['install_system_packages', 'add_destinations', 'set_web_search_enabled']
        digest = hashlib.sha256(self.token.encode()).hexdigest()
        self.store.register(self.instance, digest, capabilities)
        submitted = self.store.submit(self.instance, bundle)
        self.assertEqual(set(submitted['intent_types']), set(capabilities))
        self.assertEqual(self.store.submit(self.instance, {**bundle, 'changes': list(reversed(bundle['changes']))}), submitted)
        self.store.register(self.instance, digest, ['install_system_packages', 'set_web_search_enabled'])
        current = self.store.get(self.instance)
        with self.assertRaisesRegex(ValueError, 'no longer available'):
            self.store.claim(self.instance, current['id'], current['hash'], secrets.token_hex(16))
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        self.store.register(self.instance, digest, list(reversed(capabilities)))
        claimed = self.store.claim(self.instance, current['id'], current['hash'], secrets.token_hex(16))
        self.assertEqual(claimed['state'], 'applying')

    def test_namespaces_tokens_and_rotation_do_not_mix_requests(self):
        peer, peer_token = secrets.token_hex(16), secrets.token_urlsafe(32)
        self.store.register(peer, hashlib.sha256(peer_token.encode()).hexdigest(), self.capabilities)
        receipt = self.store.submit(self.instance, self.request)
        self.assertEqual(self.store.authenticate(self.token), self.instance)
        self.assertEqual(self.store.authenticate(peer_token), peer)
        with self.assertRaises(ValueError):
            self.store.get(peer, receipt['id'])
        replacement_token = secrets.token_urlsafe(32)
        self.store.register(self.instance, hashlib.sha256(replacement_token.encode()).hexdigest(), self.capabilities)
        with self.assertRaises(PermissionError):
            self.store.authenticate(self.token)
        self.assertEqual(self.store.authenticate(replacement_token), self.instance)
        self.assertEqual(self.store.get(self.instance)['id'], receipt['id'])
        self.store.revoke(self.instance)
        with self.assertRaises(PermissionError):
            self.store.authenticate(replacement_token)
        self.assertIsNone(self.store.get(peer))

    def test_restart_keeps_registration_and_request_without_a_host_ui(self):
        first = self.store.submit(self.instance, self.request)
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.authenticate(self.token), self.instance)
        self.assertEqual(self.store.public(self.store.get(self.instance)), first)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_teardown_disables_access_before_removal_and_failed_delete_retains_pending(self):
        pending = self.store.submit(self.instance, self.request)
        current = self.store.get(self.instance)
        self.store.disable(self.instance)
        self.store.close()
        self.store = Store(self.path)
        with self.assertRaises(PermissionError):
            self.store.authenticate(self.token)
        with self.assertRaises(ValueError):
            self.store.claim(self.instance, pending['id'], current['hash'], secrets.token_hex(16))
        with self.assertRaisesRegex(ValueError, 'being deleted'):
            self.store.submit(self.instance, self.request)
        self.store.register(self.instance, hashlib.sha256(self.token.encode()).hexdigest(), self.capabilities)
        self.assertEqual(self.store.authenticate(self.token), self.instance)
        self.assertEqual(self.store.get(self.instance)['id'], pending['id'])
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        self.store.disable(self.instance)
        self.store.revoke(self.instance)
        with self.assertRaises(PermissionError):
            self.store.authenticate(self.token)

    def test_unknown_ledger_version_is_preserved_and_rejected(self):
        path = Path(self.directory.name) / 'future.sqlite'
        with closing(sqlite3.connect(path)) as future:
            future.execute('PRAGMA user_version=2')
        with self.assertRaisesRegex(ValueError, 'ledger uses version 2'):
            Store(path)
        with closing(sqlite3.connect(path)) as future:
            self.assertEqual(future.execute('PRAGMA user_version').fetchone()[0], 2)

    def test_competing_submissions_fill_only_one_slot(self):
        gate = Barrier(10)

        def submit(number):
            gate.wait(timeout=30)
            try:
                return self.store.submit(self.instance, {**self.request, 'reason': f'Task {number}'})
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=10) as executor:
            outcomes = list(executor.map(submit, range(10)))
        self.assertEqual(sum(value is not None for value in outcomes), 1)
        self.assertEqual(len(self.store.summaries()), 1)
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')

    def test_cancel_and_claim_have_one_winner(self):
        for first in ('cancel', 'claim'):
            with self.subTest(first=first):
                receipt = self.store.submit(self.instance, self.request)
                current = self.store.get(self.instance)
                job = secrets.token_hex(16)
                if first == 'cancel':
                    self.store.decide(self.instance, receipt['id'], 'cancelled')
                    with self.assertRaises(ValueError):
                        self.store.claim(self.instance, receipt['id'], current['hash'], job)
                else:
                    self.store.claim(self.instance, receipt['id'], current['hash'], job)
                    with self.assertRaises(ValueError):
                        self.store.decide(self.instance, receipt['id'], 'cancelled')
                    with self.assertRaisesRegex(ValueError, 'applying'):
                        self.store.submit(self.instance, {**self.request, 'reason': 'New request'})
                    self.assertEqual(self.store.settle(self.instance, receipt['id'], job, 'applied'), {'settled': True})

    def test_stale_or_replayed_settlement_cannot_replace_new_work(self):
        receipt = self.store.submit(self.instance, self.request)
        current = self.store.get(self.instance)
        job = secrets.token_hex(16)
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            self.store.claim(self.instance, receipt['id'], '0' * 64, job)
        self.store.claim(self.instance, receipt['id'], current['hash'], job)
        self.assertFalse(self.store.settle(self.instance, receipt['id'], secrets.token_hex(16), 'applied')['settled'])
        self.store.settle(self.instance, receipt['id'], job, 'failed', 'The gateway rejected the update; the previous rules were restored.')
        second = self.store.submit(self.instance, {**self.request, 'reason': 'Retry after repair.'})
        self.assertTrue(self.store.settle(self.instance, receipt['id'], job, 'failed',
                                        'The gateway rejected the update; the previous rules were restored.')['settled'])
        self.assertEqual(self.store.get(self.instance)['id'], second['id'])
        with self.assertRaisesRegex(ValueError, 'different terminal receipt'):
            self.store.settle(self.instance, receipt['id'], job, 'applied')
        self.store.revoke(self.instance)
        self.assertFalse(self.store.settle(self.instance, receipt['id'], job, 'applied')['settled'])
        self.store.register(self.instance, hashlib.sha256(self.token.encode()).hexdigest(), self.capabilities)
        self.assertIsNone(self.store.get(self.instance))

    def test_cancel_resubmit_does_not_accumulate_request_history(self):
        for _ in range(100):
            receipt = self.store.submit(self.instance, self.request)
            self.store.decide(self.instance, receipt['id'], 'cancelled')
        row = self.store.database.execute('SELECT active,latest FROM instances').fetchone()
        self.assertIsNone(row['active'])
        self.assertEqual(self.store.database.execute('SELECT count(*) FROM instances').fetchone()[0], 1)
        self.assertEqual(self.store.get(self.instance)['id'], receipt['id'])

    def test_database_space_failure_rolls_back_without_clearing_the_slot(self):
        receipt = self.store.submit(self.instance, self.request)
        original = self.store.get(self.instance)
        pages = self.store.database.execute('PRAGMA page_count').fetchone()[0]
        self.store.database.execute(f'PRAGMA max_page_count={pages}')
        large = {**self.request, 'reason': 'x' * 50000}
        self.store.decide(self.instance, receipt['id'], 'cancelled')
        with self.assertRaises(sqlite3.DatabaseError):
            self.store.submit(self.instance, large)
        self.assertEqual(self.store.get(self.instance)['id'], original['id'])
        self.assertEqual(self.store.get(self.instance)['state'], 'cancelled')
        self.store.database.execute('PRAGMA max_page_count=2147483646')
        self.assertEqual(self.store.submit(self.instance, large)['state'], 'pending')


if __name__ == '__main__':
    unittest.main()

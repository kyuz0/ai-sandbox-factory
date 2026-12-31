"""Receiver-private settings request slots; host jobs own application outcomes."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
from threading import RLock

if __package__:
    from ...containers.dev.shared import request_contract as contract
else:
    import request_contract as contract

TERMINAL = frozenset(('applied', 'rejected', 'cancelled', 'failed', 'interrupted', 'already_satisfied'))
SCRATCH_LIFETIME = timedelta(hours=1)


HISTORY_LIMIT = 200


def activity_summary(value):
    """Only validated intent fields cross the history boundary."""
    row = {key: value[key] for key in ('id', 'state', 'created_at', 'claimed_at', 'updated_at', 'sequence') if key in value}
    targets = []
    for intent in contract.intents(value['request']):
        kind = intent['type']
        if kind == contract.DESTINATIONS:
            entries = intent['destinations']
            first = entries[0]
            target = f"{first['host']}:{first['port']}"
            if len(entries) > 1:
                target += f" (+{len(entries) - 1})"
        elif kind == contract.SEARCH:
            target = 'Web Search on' if intent['enabled'] else 'Web Search off'
        elif kind == contract.PACKAGES:
            target = f"Install {len(intent['packages'])} package(s)"
        else:
            target = contract.INTENTS[kind]['title']
        targets.append(target)
    return {**row, 'target': ', '.join(targets)}


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _read(value):
    return json.loads(value) if value else None


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = RLock()
        self.history_incomplete = set()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        try:
            os.chmod(self.path, 0o600)
            self.database.row_factory = sqlite3.Row
            version = self.database.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1):
                raise ValueError(f'The settings-request ledger uses version {version}; this Factory supports version 1. Update Factory before opening it.')
            self.database.execute('PRAGMA journal_mode=WAL')
            self.database.execute('PRAGMA synchronous=FULL')
            self.database.execute('''CREATE TABLE IF NOT EXISTS instances (
                instance TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
                capabilities TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                active TEXT, latest TEXT)''')
            self.database.execute('PRAGMA user_version=1')
        except BaseException:
            self.database.close()
            raise

    def close(self):
        with self.lock:
            self.database.close()

    @contextmanager
    def transaction(self):
        with self.lock:
            self.database.execute('BEGIN IMMEDIATE')
            try:
                yield
                self.database.commit()
            except BaseException:
                self.database.rollback()
                raise

    def _instance(self, instance):
        row = self.database.execute('SELECT * FROM instances WHERE instance=?', (instance,)).fetchone()
        if row is None:
            raise ValueError('This sandbox is no longer registered for settings requests. Ask the user to reopen it from Factory.')
        return row

    def register(self, instance, token_hash, capabilities):
        contract.identifier(instance)
        if (not isinstance(token_hash, str) or len(token_hash) != 64
                or any(c not in '0123456789abcdef' for c in token_hash)):
            raise ValueError('Registration requires a SHA-256 submission-token hash.')
        if not isinstance(capabilities, list) or any(not isinstance(value, str) or value not in contract.INTENTS for value in capabilities):
            raise ValueError('Registration capabilities must be supported settings-request intent names.')
        with self.transaction():
            self.database.execute('''INSERT INTO instances(instance,token_hash,capabilities) VALUES(?,?,?)
                ON CONFLICT(instance) DO UPDATE SET token_hash=excluded.token_hash, capabilities=excluded.capabilities, enabled=1''',
                (instance, token_hash, json.dumps(sorted(set(capabilities)))))
        return {'registered': True}

    def disable(self, instance):
        """Revoke access before teardown while retaining a failed deletion's slot."""
        contract.identifier(instance)
        with self.transaction():
            self.database.execute('UPDATE instances SET enabled=0 WHERE instance=?', (instance,))
        return {'disabled': True}

    def _purge_history(self):
        if self.database.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='request_history'").fetchone():
            self.database.execute('DELETE FROM request_history WHERE instance NOT IN (SELECT instance FROM instances)')

    def revoke(self, instance):
        contract.identifier(instance)
        with self.lock:
            with self.transaction():
                self.database.execute('DELETE FROM instances WHERE instance=?', (instance,))
                self._purge_history()
            self.history_incomplete.discard(instance)
        return {'revoked': True}

    def reconcile(self, instances):
        """Forget namespaces whose host-owned saved sandbox no longer exists."""
        if not isinstance(instances, list):
            raise ValueError('Namespace reconciliation requires a list of current instance IDs.')
        valid = {contract.identifier(value) for value in instances}
        with self.lock:
            with self.transaction():
                obsolete = [row[0] for row in self.database.execute('SELECT instance FROM instances') if row[0] not in valid]
                self.database.executemany('DELETE FROM instances WHERE instance=?', ((value,) for value in obsolete))
                self._purge_history()
            self.history_incomplete.intersection_update(valid)
        return {'revoked': len(obsolete)}

    def _finish(self, instance, active):
        # A monotonic ordinal in the existing receipt exposes missing summaries
        # even after a crash between committing a decision and writing history.
        previous = _read(self._instance(instance)['latest']) or {}
        active['sequence'] = previous.get('sequence', 0) + 1
        self.database.execute('UPDATE instances SET active=NULL,latest=? WHERE instance=?', (json.dumps(active), instance))

    def _archive(self, instance, value):
        # Never use the decision transaction here. SQLITE_FULL can roll it
        # back even through a savepoint. Older receivers ignore this table.
        try:
            with self.transaction():
                db = self.database
                db.execute("""CREATE TABLE IF NOT EXISTS request_history (
                    instance TEXT NOT NULL, request_id TEXT NOT NULL, summary TEXT NOT NULL,
                    UNIQUE(instance, request_id))""")
                db.execute("""INSERT OR IGNORE INTO request_history
                    SELECT instance, ?, ? FROM instances WHERE instance=?""",
                    (value['id'], json.dumps(activity_summary(value)), instance))
                db.execute("""DELETE FROM request_history WHERE instance=? AND rowid NOT IN
                    (SELECT rowid FROM request_history WHERE instance=? ORDER BY rowid DESC LIMIT ?)""",
                    (instance, instance, HISTORY_LIMIT))
        except (sqlite3.Error, ValueError, TypeError, KeyError, IndexError):
            if instance is not None:
                self.history_incomplete.add(instance)

    def history(self, instance):
        """Host-only snapshot. Active and latest cover pending or unarchived decisions."""
        with self.lock:
            current = self._instance(contract.identifier(instance))
            rows = {}
            for field in ('active', 'latest'):
                if value := _read(current[field]):
                    rows[value['id']] = activity_summary(value)
            incomplete = instance in self.history_incomplete
            try:
                if self.database.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='request_history'").fetchone():
                    for record in self.database.execute(
                            'SELECT summary FROM request_history WHERE instance=? ORDER BY rowid DESC LIMIT ?',
                            (instance, HISTORY_LIMIT)):
                        entry = _read(record[0])
                        rows.setdefault(entry['id'], entry)
            except (sqlite3.Error, ValueError, TypeError, KeyError):
                incomplete = True
            results = list(rows.values())
            terminal = [entry for entry in results if entry['state'] in TERMINAL][:HISTORY_LIMIT]
            latest = terminal[0].get('sequence', 0) if terminal else 0
            if latest:
                expected = range(latest, max(0, latest - HISTORY_LIMIT), -1)
                incomplete |= [item.get('sequence') for item in terminal[:len(expected)]] != list(expected)
            return {'rows': [entry for entry in results if entry['state'] not in TERMINAL] + terminal,
                    'incomplete': incomplete}

    def authenticate(self, token):
        if (not isinstance(token, str) or len(token) != 43
                or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in token)):
            raise PermissionError('Settings-request access is not recognized. Ask the user to reopen the sandbox from Factory.')
        digest = _hash(token)
        with self.lock:
            row = self.database.execute('SELECT instance,token_hash FROM instances WHERE token_hash=? AND enabled=1', (digest,)).fetchone()
        if row is None or not hmac.compare_digest(row['token_hash'], digest):
            raise PermissionError('Settings-request access was revoked or reset. Ask the user to reopen the sandbox from Factory.')
        return row['instance']

    def capabilities(self, instance):
        with self.lock:
            return _read(self._instance(instance)['capabilities'])

    def _slots(self, row):
        active = _read(row['active'])
        if (active and active['state'] == 'pending' and active.get('expires_at')
                and timestamp() >= active['expires_at']):
            active.update(state='cancelled', updated_at=timestamp(),
                          message='The scratch VM request expired. Check status and submit a fresh request if needed.')
            self.database.execute('UPDATE instances SET active=NULL,latest=? WHERE instance=?',
                                  (json.dumps(active), row['instance']))
            return None, active
        return active, _read(row['latest'])

    def get(self, instance, request_id=None):
        if request_id is not None:
            contract.identifier(request_id)
        with self.lock:
            active, latest = self._slots(self._instance(instance))
            if request_id is None:
                return active or latest
            result = next((value for value in (active, latest) if value and value['id'] == request_id), None)
            if result is None:
                raise ValueError(f'Request {request_id} is not current or retained for this sandbox. Check status without an ID.')
            return result

    def summaries(self):
        with self.lock:
            return [{'instance': row['instance'], **self.public(active or latest)}
                    for row in self.database.execute('SELECT * FROM instances ORDER BY instance').fetchall()
                    for active, latest in (self._slots(row),)]

    @staticmethod
    def public(value):
        if value is None:
            return {'state': 'none'}
        result = {key: value[key] for key in ('id', 'state', 'created_at', 'updated_at', 'message', 'expires_at') if key in value}
        # Status stays compact even when the submitted destination list is long.
        types = [item['type'] for item in contract.intents(value['request'])]
        result['intent'] = types[0] if len(types) == 1 else 'settings_changes'
        result['intent_types'] = types
        return result

    def submit(self, instance, value):
        value = contract.validate(value)
        digest = contract.digest(value)
        with self.transaction():
            row = self._instance(instance)
            if not row['enabled']:
                raise ValueError('This sandbox is being deleted or has been disconnected from settings requests. Reopen it from Factory before requesting changes.')
            if any(item['type'] not in _read(row['capabilities']) for item in contract.intents(value)):
                raise ValueError('This settings change is not available for this sandbox. Check sandbox_request schema.')
            active, _ = self._slots(row)
            if active:
                if active['hash'] == digest:
                    return self.public(active)
                raise ValueError(f'Request {active["id"]} is {active["state"]}. Check its status; cancel it only while pending before submitting a different request.')
            current = {'id': secrets.token_hex(16), 'state': 'pending', 'hash': digest,
                       'request': value, 'created_at': timestamp()}
            if contract.intents(value)[0]['type'] in contract.SCRATCH:
                current['expires_at'] = (datetime.now(timezone.utc) + SCRATCH_LIFETIME).isoformat(timespec='seconds')
            self.database.execute('UPDATE instances SET active=? WHERE instance=?', (json.dumps(current), instance))
            return self.public(current)

    def _pending(self, instance, request_id):
        contract.identifier(request_id)
        row = self._instance(instance)
        active = self._slots(row)[0] if row['enabled'] else None
        if not active or active['id'] != request_id or active['state'] != 'pending':
            raise ValueError(f'Request {request_id} is no longer pending. Check its current status before deciding.')
        return active

    def decide(self, instance, request_id, state):
        if state not in ('cancelled', 'rejected'):
            raise ValueError('A pending request may be cancelled by the agent or rejected by the user.')
        with self.lock:
            with self.transaction():
                active = self._pending(instance, request_id)
                active.update(state=state, updated_at=timestamp())
                self._finish(instance, active)
            self._archive(instance, active)
        return self.public(active)

    def claim(self, instance, request_id, digest, job_id):
        contract.identifier(job_id)
        with self.transaction():
            active = self._pending(instance, request_id)
            available = _read(self._instance(instance)['capabilities'])
            if any(item['type'] not in available for item in contract.intents(active['request'])):
                raise ValueError('One or more requested settings are no longer available for this sandbox. Review its current settings before approving.')
            if not isinstance(digest, str) or not hmac.compare_digest(active['hash'], digest):
                raise ValueError('The request changed after review. Review it again in Factory.')
            active.update(state='applying', job_id=job_id, updated_at=timestamp())
            active['claimed_at'] = active['updated_at']
            self.database.execute('UPDATE instances SET active=? WHERE instance=?', (json.dumps(active), instance))
            return self.public(active)

    def settle(self, instance, request_id, job_id, state, message=''):
        contract.identifier(instance)
        contract.identifier(request_id)
        contract.identifier(job_id)
        if (not isinstance(state, str) or state not in TERMINAL - {'cancelled', 'rejected'}
                or not isinstance(message, str)):
            raise ValueError('Job settlement needs a terminal job result and a public diagnostic string.')
        with self.lock:
            with self.transaction():
                row = self.database.execute('SELECT * FROM instances WHERE instance=?', (instance,)).fetchone()
                if row is None:
                    return {'settled': False}  # Never resurrect deleted/replaced namespaces.
                active, latest = _read(row['active']), _read(row['latest'])
                if latest and latest['id'] == request_id and latest.get('job_id') == job_id:
                    if latest['state'] != state or latest.get('message', '') != message:
                        raise ValueError('This request already has a different terminal receipt. Inspect its host job before settling again.')
                    return {'settled': True}
                if (not active or active['id'] != request_id or active.get('job_id') != job_id
                        or active['state'] != 'applying'):
                    return {'settled': False}
                active.update(state=state, updated_at=timestamp())
                if message:
                    active['message'] = message
                self._finish(instance, active)
            self._archive(instance, active)
        return {'settled': True}

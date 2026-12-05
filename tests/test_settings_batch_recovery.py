"""Connector files follow the actual durable replacement decision through recovery."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_sandbox_factory import (browser_editor, connector_settings, connectors, profile_replacement,
                                request_access, runtime_context, sandbox)
from ai_sandbox_factory.sandbox_options import write_json


class ManifestRecovery(unittest.TestCase):
    def exercise(self, committed, prior_manifest, lost_commit_reply=False):
        with tempfile.TemporaryDirectory(prefix='factory-batch-recovery-') as temporary:
            state = Path(temporary)
            original = {'name': 'demo', 'engine': 'podman', 'primary_agent': 'pi',
                        'profile': sandbox.load_profile('base'), 'connector_ids': ['removed'],
                        'connector_operations': {'removed': ['read']}}
            updated = {**copy.deepcopy(original), 'connector_ids': ['added'],
                       'connector_operations': {'added': ['read']}}
            write_json(state / 'config.json', original)
            (state / 'allowlist.txt').write_text('example.test:443\n')
            (state / 'squid.conf').write_text('original policy')
            directory = state / 'connector-manifests'
            directory.mkdir()
            added, removed = directory / 'added.json', directory / 'removed.json'
            removed.write_bytes(b'{"original":"removed"}\n')
            if prior_manifest is not None:
                added.write_bytes(prior_manifest)
            workspace = sandbox.names(original)[0]
            containers = {workspace: {'Id': 'previous', 'Name': workspace, 'State': {'Running': True}}}
            failure = True
            write_record = profile_replacement.write_record
            lost = False

            def publish(path, value):
                nonlocal lost
                write_record(path, value)
                if lost_commit_reply and value.get('committed') and not lost:
                    lost = True
                    raise OSError('synthetic commit acknowledgement lost')

            def inspect(config, name):
                return copy.deepcopy(next((entry for key, entry in containers.items()
                                           if key == name or entry['Id'] == name), None))

            def run(argv, **kwargs):
                operation = argv[1]
                if operation in ('container', 'volume', 'network'):
                    return subprocess.CompletedProcess(argv, 1, '', '')
                if operation in ('start', 'stop', 'rename', 'rm'):
                    identifier = argv[3] if operation == 'rm' and argv[2] == '-f' else argv[2]
                    key = next((key for key, entry in containers.items() if key == identifier or entry['Id'] == identifier), None)
                    if operation == 'rm':
                        if failure and not lost_commit_reply and (identifier == 'previous' if committed else identifier == 'candidate'):
                            raise subprocess.CalledProcessError(125, argv, stderr='synthetic engine cleanup refused')
                        containers.pop(key, None)
                    elif operation == 'rename':
                        if argv[3] in containers:
                            raise ValueError('synthetic target name still occupied')
                        entry = containers.pop(key)
                        entry['Name'] = argv[3]
                        containers[argv[3]] = entry
                    elif key:
                        containers[key]['State']['Running'] = operation == 'start'
                return subprocess.CompletedProcess(argv, 0, '', '')

            def capture(ids, current, *args):
                record = json.loads((state / 'profile-preparation/record.json').read_text())
                self.assertEqual(record['connector_manifests']['removed'], ['removed'])
                self.assertEqual(record['connector_manifests']['added'],
                                 {'added': prior_manifest.hex() if prior_manifest is not None else None})
                self.assertEqual(ids, ['added'])
                self.assertEqual(Path(current), state)
                added.write_bytes(b'{"candidate":"added"}\n')

            def up(config, current, **kwargs):
                if containers.get(workspace, {}).get('Id') != 'previous':
                    raise ValueError('synthetic previous runtime is not restored')
                containers[workspace]['State']['Running'] = True

            grants = {'connector_ids': ['added'], 'connector_operations': {'added': ['read']},
                      'expected_connector_ids': ['removed'], 'expected_connector_operations': {'removed': ['read']}}
            with patch.object(sandbox, 'inspect', side_effect=inspect), patch.object(sandbox, 'run', side_effect=run), \
                    patch.object(sandbox, 'up', side_effect=up), \
                    patch.object(connector_settings, 'capture', side_effect=capture), \
                    patch.object(connectors, 'require_tokens'), \
                    patch.object(connectors, 'saved', return_value=[SimpleNamespace(id='added')]), \
                    patch.object(connectors, 'permitted_routes'), \
                    patch.object(profile_replacement, 'write_record', side_effect=publish), \
                    patch.object(browser_editor, 'replacement_connection', return_value=None), \
                    patch.object(request_access, 'restore_connection'), \
                    patch.object(runtime_context, 'publish_saved'):
                with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                    with profile_replacement.prepared_services(original, updated, state,
                            defer_preparation=True, connector_changes=grants):
                        run(['podman', 'rename', 'previous', workspace + '-previous'])
                        containers[workspace] = {'Id': 'candidate', 'Name': workspace, 'State': {'Running': True}}
                        write_json(state / 'config.json', updated)
                        if not committed:
                            raise ValueError('synthetic candidate failed')
                journal = state / 'profile-preparation'
                self.assertTrue(journal.exists())
                self.assertEqual(added.read_bytes(), b'{"candidate":"added"}\n')
                self.assertTrue(removed.exists())
                self.assertEqual(json.loads((journal / 'record.json').read_text()).get('committed', False), committed)
                if lost_commit_reply:
                    self.assertTrue(lost)
                    self.assertIsNotNone(inspect(original, 'previous'))
                failure = False
                current = json.loads((state / 'config.json').read_text())
                restored = sandbox.recover_profile(current, state)
                self.assertEqual(restored['connector_ids'], ['added'] if committed else ['removed'])
                self.assertEqual(containers[workspace]['Id'], 'candidate' if committed else 'previous')
                self.assertTrue(containers[workspace]['State']['Running'])
                if committed:
                    self.assertEqual(added.read_bytes(), b'{"candidate":"added"}\n')
                    self.assertFalse(removed.exists())
                else:
                    self.assertTrue(removed.exists())
                    if prior_manifest is None:
                        self.assertFalse(added.exists())
                    else:
                        self.assertEqual(added.read_bytes(), prior_manifest)
                self.assertFalse(journal.exists())
                self.assertEqual(sandbox.recover_profile(restored, state), restored)

    def test_committed_cleanup_failure_keeps_candidate_files_until_start_recovery(self):
        for previous in (None, b'{"prior":"unused-snapshot"}\n'):
            with self.subTest(previous=previous is not None):
                self.exercise(True, previous)

    def test_unfinished_rollback_keeps_candidate_files_and_restores_the_prior_bytes_on_start(self):
        for previous in (None, b'{"prior":"unused-snapshot"}\n'):
            with self.subTest(previous=previous is not None):
                self.exercise(False, previous)

    def test_lost_commit_acknowledgement_preserves_both_runtimes_until_durable_start_recovery(self):
        self.exercise(True, None, lost_commit_reply=True)


if __name__ == '__main__':
    unittest.main()

"""Activity uses gateway records and the receiver, even with no manager running."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import activity, activity_archive, recent_activity, sandbox
from ai_sandbox_factory.containers.proxy.network_events import GAP


class Activity(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.state = self.root / 'demo'
        self.folder = self.state / 'activity/network'
        self.folder.mkdir(parents=True, mode=0o700)
        self.config = dict(name='demo', engine='podman')
        (self.state / 'config.json').write_text(json.dumps(self.config))
        self.current = self.folder / 'current'
        self.current.touch(mode=0o600)
        self.current.write_bytes(b'1798623051.499 GET site.example 443 TCP_MISS 403\n'
                                 + GAP + b'1798623052.000 GET site.example 80 TCP_DENIED 403\n'
                                 + b'1798623053.001 CONNECT ::1 443 TCP_TUNNEL 200\n')

    def test_lifecycle_snapshot_is_independent_of_engine_and_gateway(self):
        activity.record(self.state, 'created')
        activity.record(self.state, 'edited')
        activity.record(self.state, 'started')
        activity.lifecycle(self.state, 'stopped')
        activity.lifecycle(self.state, 'rebuilt')
        activity.lifecycle(self.state, 'updated', 'Containers · Network gateways')
        with patch.object(recent_activity.request_access, 'enrollment', side_effect=AssertionError), \
                patch.object(recent_activity, 'network', side_effect=AssertionError):
            data = recent_activity.query(self.root, kind='lifecycle')
        self.assertEqual([r['outcome'] for r in data['rows']], ['updated', 'rebuilt', 'stopped', 'started', 'created'])
        self.assertEqual(data['rows'][3]['time'], activity.load(self.state)['started'])
        self.assertEqual(data['rows'][4]['time'], activity.load(self.state)['created'])
        self.assertEqual(recent_activity.query(self.root)['total'], 8)
        copy = activity_archive.save(self.state)
        self.assertEqual(copy['count'], 8)
        self.assertIn('lifecycle', copy['captured'])
        for key in ('', copy['id']):
            update = recent_activity.query(self.root, saved=key, kind='lifecycle', outcome='updated', search='gateway')
            self.assertEqual(update['rows'], data['rows'][:1])
            with self.assertRaises(ValueError):
                recent_activity.query(self.root, saved=key, kind='network', outcome='updated')

    def test_lifecycle_truncates_privately_and_never_fails_a_completed_operation(self):
        with patch.object(activity, 'HISTORY_LIMIT', 2):
            for outcome in ('started', 'stopped', 'rebuilt'):
                activity.lifecycle(self.state, outcome)
        path = self.state / 'activity/lifecycle.json'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([r['outcome'] for r in activity.history(self.state)], ['stopped', 'rebuilt'])
        with patch.object(activity, 'write_json', side_effect=OSError('full')), patch('sys.stderr') as error:
            activity.lifecycle(self.state, 'updated')
            self.assertTrue(error.write.called)
        self.assertEqual(len(activity.history(self.state)), 2)
        for payload in ('{}', '[' * 1200, 'x' * 262145, '[{"time":"bad","target":"Sandbox","outcome":"started"}]'):
            path.write_text(payload)
            result = recent_activity.query(self.root)
            self.assertTrue(result['errors'])
            self.assertEqual(result['total'], 3)
        path.unlink()
        path.symlink_to(self.state / 'config.json')
        with patch('sys.stderr'):
            activity.lifecycle(self.state, 'stopped')
        self.assertTrue(path.is_symlink())
        self.assertEqual(json.loads(path.read_text()), self.config)
        with self.assertRaisesRegex(ValueError, 'lifecycle'):
            activity_archive.save(self.state)

    def test_newest_first_even_for_same_millisecond_across_pages(self):
        self.current.write_bytes(b''.join(
            f'1798623054.000 GET site{i}.example 80 TCP_MISS 200\n'.encode() for i in range(26)))
        key = activity_archive.save(self.state)['id']
        for saved in ('', key):
            first = recent_activity.query(self.root, saved=saved)
            second = recent_activity.query(self.root, saved=saved, number=2)
            self.assertEqual([r['target'] for r in first['rows'] + second['rows']],
                             [f'site{i}.example:80' for i in reversed(range(26))])

    def test_damaged_permission_time_does_not_hide_other_sources(self):
        access = recent_activity.request_access
        record = dict(id='one', target='example.org:443', state='pending', created_at=recent_activity.now())
        data = {'demo': dict(rows=[record, dict(record, id='two')], incomplete=False)}
        with (patch.object(access, 'enrollment', return_value=dict(instance='demo')),
              patch.object(recent_activity.host_platform, 'check_engine'),
              patch.object(access, '_owned', return_value={'Id':'owner', 'State':{'Running':True}}),
              patch.object(access, 'control', return_value=data)):
            result = recent_activity.query(self.root)
            self.assertFalse(result['errors'])
            self.assertEqual([r['request_id'] for r in result['rows'] if r['type'] == 'permission'], ['one', 'two'])
            for field, stamp in [('created_at', 'invalid'), ('updated_at', '2026-01-01'), ('claimed_at', 1)]:
                data['demo']['rows'][0] = dict(record, **{field: stamp})
                result = recent_activity.query(self.root)
                self.assertIn('Permission history unavailable', str(result['errors']))
                self.assertEqual(result['total'], 3)

    def test_gateway_outcomes_interruption_and_change_to_direct(self):
        with patch.object(sandbox, 'run', side_effect=AssertionError('unexpected engine command')):
            data = recent_activity.query(self.root)
        self.assertEqual([r['outcome'] for r in data['rows']], ['allowed', 'blocked', 'error'])
        self.assertEqual(data['rows'][0]['target'], '[::1]:443')
        self.assertTrue(data['interrupted'])
        self.assertIn('interrupted', str(data['notes']))
        self.assertEqual(data['last_network'], data['rows'][0]['time'])
        (self.state / 'config.json').write_text(json.dumps(dict(self.config, network='unrestricted')))
        data = recent_activity.query(self.root, kind='network', search='SITE', outcome='blocked')
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['direct'], 1)
        self.assertIn('Direct connections', str(data['notes']))
        with self.assertRaises(ValueError):
            recent_activity.query(self.root, kind='permission', outcome='blocked')

    def test_rotation_paging_and_preserved_copy_with_reused_name(self):
        self.current.rename(self.folder / 'previous')
        self.current.touch(mode=0o600)
        self.current.write_bytes(b'1798623054.000 GET example.org 80 TCP_MISS 200\n' * 50 + b'179862')
        first = recent_activity.query(self.root, name='demo')
        self.assertEqual((len(first['rows']), first['total']), (25, 53))
        last = recent_activity.query(self.root, number=10)
        self.assertEqual((last['page'], last['total'], len(last['rows'])), (3, 53, 3))
        copy = activity_archive.save(self.state)
        self.state.rename(self.root / '.old')
        self.state.mkdir()
        (self.state / 'config.json').write_text(json.dumps(self.config))
        with self.assertRaisesRegex(ValueError, 'replaced'):
            recent_activity.query(self.root, name='demo', identity=first['sandboxes']['demo'])
        self.assertEqual(recent_activity.query(self.root)['total'], 0)
        with patch.object(sandbox, 'run', side_effect=AssertionError('engine offline')):
            entry, = activity_archive.listing(self.root, search='DEMO')['rows']
            self.assertEqual(entry['count'], 53)
            self.assertEqual(entry['id'], copy['id'])
            data = recent_activity.query(self.root, saved=copy['id'], number=3)
            self.assertEqual(data['saved_at'], copy['time'])
            self.assertEqual(data['rows'], last['rows'])
            with self.assertRaises(ValueError):
                activity_archive.remove(self.root, copy['id'], 'different')
            activity_archive.remove(self.root, copy['id'], copy['id'])
            self.assertEqual(activity_archive.listing(self.root)['total'], 0)

    def test_broken_sources_and_partial_results(self):
        other = self.root / 'second'
        other.mkdir()
        (other / 'config.json').write_text('{')
        partial = recent_activity.query(self.root)
        self.assertEqual(partial['total'], 3)
        self.assertIn('second', str(partial['errors']))
        self.current.write_text('broken\n')
        with self.assertRaises(ValueError):
            activity_archive.save(self.state)
        self.assertFalse((self.root / activity_archive.DIRECTORY).exists())
        self.current.unlink()
        self.current.symlink_to(self.state / 'config.json')
        with self.assertRaises(ValueError):
            activity_archive.save(self.state)
        self.assertTrue(recent_activity.query(self.root)['errors'])

    def test_damaged_saved_copy_isolated_from_healthy_copy(self):
        bad = activity_archive.save(self.state)['id']
        good = activity_archive.save(self.state)['id']
        path = self.root / activity_archive.DIRECTORY / (bad + '.ndjson')
        path.write_text('broken\n')
        data = activity_archive.listing(self.root)
        self.assertEqual(data['rows'][0]['id'], good)
        self.assertEqual(len(data['errors']), 1)
        with self.assertRaisesRegex(ValueError, 'damaged'):
            recent_activity.query(self.root, saved=bad)
        with self.assertRaises(ValueError):
            activity_archive.listing(self.root, search=1)
        with self.assertRaises(ValueError):
            activity_archive.remove(self.root, '../test', '../test')

    def test_image_support_and_unavailable_optional_mount(self):
        with patch.object(sandbox, 'run') as inspect:
            inspect.return_value.returncode = 0
            inspect.return_value.stdout = '1\n'
            args = sandbox.gateway_activity_mount(self.config, self.state, 'gateway')
            self.assertIn(str(self.folder) + ':/run/factory-activity:rw', args[1])
            self.folder.chmod(0o755)
            self.assertFalse(sandbox.gateway_activity_mount(self.config, self.state, 'gateway'))
            inspect.return_value.stdout = ''
            self.assertFalse(sandbox.gateway_activity_mount(self.config, self.state, 'legacy'))

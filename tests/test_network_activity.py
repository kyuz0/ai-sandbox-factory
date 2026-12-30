"""Unit tests for external-activity parsing, redaction, and ring-buffer collection."""
import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ai_sandbox_factory import network_activity as activity  # noqa: E402


class NetworkActivityTests(unittest.TestCase):
    def test_squid_connect_and_denied_lines(self):
        allowed = activity.parse_line(
            '2026-12-29T16:10:00.123Z 1767024600.123 42 127.0.0.1 TCP_TUNNEL/200 1843 CONNECT api.github.com:443 - HIER_DIRECT/140.82.121.6 -',
            sandbox_name='dev',
            agent='pi',
            container='pi-sandbox-factory-dev-proxy',
            source='gateway',
            network_mode='allowlist',
        )
        self.assertIsNotNone(allowed)
        self.assertEqual(allowed['outcome'], 'allowed')
        self.assertEqual(allowed['method'], 'CONNECT')
        self.assertEqual(allowed['destination'], 'api.github.com:443')
        self.assertEqual(allowed['status'], 200)
        self.assertEqual(allowed['duration_ms'], 42)
        self.assertEqual(allowed['bytes'], 1843)

        denied = activity.parse_line(
            '1767024601.500 0 127.0.0.1 TCP_DENIED/403 341 GET https://evil.example/secret?token=abc123 - HIER_NONE/- text/html',
            sandbox_name='dev',
            agent='pi',
            container='pi-sandbox-factory-dev-proxy',
            source='gateway',
            network_mode='allowlist',
        )
        self.assertIsNotNone(denied)
        self.assertEqual(denied['outcome'], 'denied')
        self.assertEqual(denied['destination'], 'evil.example/secret')
        self.assertNotIn('abc123', json.dumps(denied))
        self.assertNotIn('token=', json.dumps(denied))

    def test_phase2_activity_json_events(self):
        inference = activity.parse_line(
            json.dumps({
                'event': 'activity',
                'timestamp': '2026-12-29T16:11:00Z',
                'source': 'inference',
                'request_id': 'req-123',
                'route': 'openrouter',
                'method': 'POST',
                'path': '/api/v1/chat/completions',
                'status': 200,
                'duration_ms': 950,
                'bytes_in': 512,
                'bytes_out': 2048,
                'outcome': 'allowed',
            }),
            sandbox_name='dev',
            agent='pi',
            container='pi-sandbox-factory-dev-inference',
            source='inference',
        )
        self.assertEqual(inference['source'], 'inference')
        self.assertEqual(inference['destination'], 'openrouter/api/v1/chat/completions')
        self.assertEqual(inference['bytes'], 2560)
        self.assertEqual(inference['outcome'], 'allowed')

        ssh = activity.parse_line(
            json.dumps({
                'event': 'activity',
                'time': '2026-12-29T16:11:05Z',
                'source': 'ssh',
                'method': 'SSH',
                'alias': 'github-project',
                'host': 'github.com',
                'port': 22,
                'duration_ms': 320,
                'bytes_up': 100,
                'bytes_down': 400,
                'outcome': 'allowed',
            }),
            sandbox_name='dev',
            agent='pi',
            container='pi-sandbox-factory-dev-ssh',
            source='ssh',
        )
        self.assertEqual(ssh['destination'], 'github.com:22')
        self.assertEqual(ssh['bytes'], 500)
        self.assertIn('alias=github-project', ssh['detail'])

        aws = activity.parse_line(
            json.dumps({
                'event': 'activity',
                'time': '2026-12-29T16:11:06Z',
                'source': 'aws',
                'method': 'GET',
                'service': 's3',
                'host': 's3.us-east-1.amazonaws.com',
                'region': 'us-east-1',
                'status': 403,
                'duration_ms': 80,
                'bytes': 0,
                'outcome': 'denied',
            }),
            sandbox_name='dev',
            agent='pi',
            container='pi-sandbox-factory-dev-aws',
            source='aws',
        )
        self.assertEqual(aws['outcome'], 'denied')
        self.assertEqual(aws['status'], 403)
        self.assertIn('region=us-east-1', aws['detail'])

    def test_existing_broker_error_records_and_auth_fallback(self):
        err = activity.parse_line(
            json.dumps({
                'timestamp': '2026-12-29T16:12:00Z',
                'request_id': 'inf-err',
                'route': 'openrouter',
                'method': 'POST',
                'stage': 'upstream_http',
                'status': 429,
                'message': 'Authorization: Bearer sk-secret-value',
            }),
            sandbox_name='dev',
            agent='pi',
            container='pi-sandbox-factory-dev-inference',
            source='inference',
        )
        self.assertEqual(err['outcome'], 'error')
        self.assertEqual(err['status'], 429)
        self.assertNotIn('sk-secret-value', err['detail'])

        auth = activity.parse_line(
            'WARNING:root:Claude upstream HTTP 401: POST api.anthropic.com/v1/messages; request abc-9',
            sandbox_name='claude-box',
            agent='claude',
            container='pi-sandbox-factory-claude-box-agent',
            source='auth',
        )
        self.assertEqual(auth['outcome'], 'denied')
        self.assertEqual(auth['status'], 401)
        self.assertEqual(auth['request_id'], 'abc-9')

    def test_collector_ring_buffer_filters_and_subscribers(self):
        class FakeApp:
            pass

        async def scenario():
            collector = activity.ActivityCollector(FakeApp(), max_events=3)
            target = {
                'sandbox': 'dev',
                'agent': 'pi',
                'container': 'pi-sandbox-factory-dev-proxy',
                'source': 'gateway',
                'network_mode': 'allowlist',
            }
            with patch.object(collector, 'ensure_started'):
                queue = collector.subscribe()
            for i in range(5):
                collector.ingest_line(
                    target,
                    f'176702460{i}.000 10 127.0.0.1 TCP_TUNNEL/200 {100 + i} CONNECT host{i}.example:443 - HIER_DIRECT/1.2.3.4 -',
                )
            snap = collector.snapshot()
            self.assertEqual(len(snap['events']), 3)
            self.assertEqual([e['destination'] for e in snap['events']], [
                'host2.example:443',
                'host3.example:443',
                'host4.example:443',
            ])
            filtered = collector.snapshot(query='host3')
            self.assertEqual(len(filtered['events']), 1)
            self.assertEqual(queue.qsize(), 5)
            collector.unsubscribe(queue)

        asyncio.run(scenario())

    def test_classify_container_roles(self):
        try:
            import packaging  # noqa: F401
        except ImportError:
            self.skipTest('packaging dependency not installed in this Python environment')
        config = {'name': 'demo', 'engine': 'podman', 'primary_agent': 'pi', 'profile': {'name': 'base'}}
        self.assertEqual(activity.classify_container(config, None, 'pi-sandbox-factory-demo-proxy'), 'gateway')
        self.assertEqual(activity.classify_container(config, None, 'pi-sandbox-factory-demo-inference'), 'inference')
        self.assertEqual(activity.classify_container(config, None, 'pi-sandbox-factory-demo-ssh'), 'ssh')
        self.assertEqual(activity.classify_container(config, None, 'pi-sandbox-factory-demo-aws'), 'aws')
        self.assertEqual(activity.classify_container(config, None, 'pi-sandbox-factory-demo-agent'), 'auth')
        self.assertEqual(activity.classify_container(config, None, 'pi-sandbox-factory-demo-agent-proxy'), 'agent-gateway')
        self.assertEqual(activity.classify_container(config, None, 'pi-sandbox-factory-connector-deadbeef'), 'connector')
        self.assertIsNone(activity.classify_container(config, None, 'pi-sandbox-factory-demo'))

    def test_discover_targets_reads_list_json_dev_and_proxy_keys(self):
        from contextlib import contextmanager
        from types import SimpleNamespace

        class FakeApp:
            store = SimpleNamespace(root=Path('/tmp/fake-root'))
            service = SimpleNamespace(
                inventory=lambda recover_requests=False: [
                    {'name': 'dev', 'dev': 'running', 'proxy': 'running'},
                    {'name': 'stopped', 'dev': 'exited', 'proxy': 'exited'},
                ]
            )

            @contextmanager
            def sandbox(self, name):
                yield (Path('/tmp/fake-root') / name, 'gen', {'name': name, 'engine': 'podman', 'network': 'allowlist'})

        fake_sandbox = SimpleNamespace(network_mode=lambda cfg: cfg.get('network', 'allowlist'))
        fake_primary = SimpleNamespace(agent=lambda cfg: 'pi')
        fake_host = SimpleNamespace(check_engine=lambda *a, **kw: None)
        fake_lifecycle = SimpleNamespace(
            validate_config=lambda cfg, name: None,
            containers=lambda cfg: [['cid1', 'pi-sandbox-factory-dev-proxy', 'running']],
            diagnostic=lambda text: text,
        )
        import ai_sandbox_factory as pkg
        collector = activity.ActivityCollector(FakeApp())
        with patch.object(pkg, 'sandbox', fake_sandbox, create=True), \
             patch.object(pkg, 'primary_workspace', fake_primary, create=True), \
             patch.object(pkg, 'host_platform', fake_host, create=True), \
             patch.object(pkg, 'manager_lifecycle', fake_lifecycle, create=True), \
             patch.object(activity, 'classify_container', return_value='gateway'):
            targets, sandboxes, unrestricted, errors = collector._discover_targets()
        self.assertEqual(errors, [])
        self.assertEqual(unrestricted, [])
        self.assertEqual(sandboxes[0]['status'], 'running')
        self.assertEqual(sandboxes[1]['status'], 'exited')
        self.assertEqual(list(targets.keys()), ['cid1'])
        self.assertEqual(targets['cid1']['source'], 'gateway')


if __name__ == '__main__':
    unittest.main()

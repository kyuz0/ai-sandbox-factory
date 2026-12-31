"""Actual receiver sockets: authorization, isolation and asynchronous ownership."""
import asyncio
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest

from ai_sandbox_factory.containers.dev.shared import request_contract as contract
from ai_sandbox_factory.connectors.companion.request_broker import Receiver
from ai_sandbox_factory.connectors.companion.request_store import Store


class RequestReceiver(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = Store(self.root / 'requests.sqlite')
        self.receiver = Receiver(self.store)
        self.public = self.root / 'public.sock'
        self.private = self.root / 'private.sock'
        self.servers = [await asyncio.start_unix_server(self.receiver.handle, path=self.public, limit=contract.FRAME_BYTES),
                        await asyncio.start_unix_server(lambda r, w: self.receiver.handle(r, w, private=True),
                                                        path=self.private, limit=contract.FRAME_BYTES)]
        self.instance = secrets.token_hex(16)
        self.token = secrets.token_urlsafe(32)
        await self.control({'operation': 'register', 'instance': self.instance,
                            'token_hash': hashlib.sha256(self.token.encode()).hexdigest(),
                            'capabilities': list(contract.INTENTS)})
        self.request = {'version': 1, 'intent': {'type': 'set_web_search_enabled', 'enabled': True},
                        'reason': 'Search for documentation needed by the task.'}

    async def asyncTearDown(self):
        for server in self.servers:
            server.close()
            await server.wait_closed()
        await self.receiver.close()
        self.store.close()
        self.directory.cleanup()

    async def exchange(self, path, value):
        reader, writer = await asyncio.open_unix_connection(path)
        writer.write(contract.frame(value))
        await writer.drain()
        try:
            return contract.loads(await asyncio.wait_for(reader.readline(), 10))
        finally:
            writer.close()
            await writer.wait_closed()

    async def call(self, action, body=None, **extra):
        return await self.exchange(self.public, {'version': 1, 'token': self.token,
                                                 'action': action, 'body': {} if body is None else body, **extra})

    async def control(self, value):
        return await self.exchange(self.private, value)

    async def test_history_is_private_redacted_and_scoped_to_the_requested_instances(self):
        submitted = (await self.call('submit', self.request))['result']
        other = secrets.token_hex(16)
        await self.control({'operation': 'register', 'instance': other,
                            'token_hash': hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                            'capabilities': list(contract.INTENTS)})
        self.assertFalse((await self.call('history', {'instances': [self.instance]}))['ok'])
        query = {'operation': 'history', 'instances': [other]}
        response = await self.control(query)
        self.assertEqual(response['result'], {other: {'rows': [], 'incomplete': False}})
        query['instances'] = [other, self.instance]
        for outcome in ('pending', 'cancelled'):
            if outcome == 'cancelled':
                await self.call('cancel', {'id': submitted['id']})
            response = await self.control(query)
            self.assertNotIn(self.request['reason'], json.dumps(response))
            self.assertNotIn(self.token, json.dumps(response))
            row, = response['result'][self.instance]['rows']
            self.assertEqual((row['id'], row['state']), (submitted['id'], outcome))
            self.assertEqual(response['result'][other]['rows'], [])
        self.assertFalse((await self.control(dict(query, instances=[self.instance] * 33)))['ok'])

    async def test_shared_receiver_keeps_older_instance_schema_and_submission_limits(self):
        older = [contract.DESTINATIONS, contract.SEARCH]
        await self.control({'operation':'register','instance':self.instance,
                           'token_hash':hashlib.sha256(self.token.encode()).hexdigest(),'capabilities':older})
        schema = (await self.call('schema'))['result']
        self.assertCountEqual(schema['capabilities'],older)
        self.assertEqual(schema['schema'],contract.schema(older))
        package = {'version':1,'intent':{'type':contract.PACKAGES,'packages':['hello']},'reason':'Use hello for the task.'}
        self.assertFalse((await self.call('submit',package))['ok'])
        self.assertTrue((await self.call('submit',self.request))['ok'])
        current = (await self.call('status'))['result']
        await self.call('cancel',{'id':current['id']})
        await self.control({'operation':'register','instance':self.instance,
                           'token_hash':hashlib.sha256(self.token.encode()).hexdigest(),'capabilities':list(contract.INTENTS)})
        self.assertTrue((await self.call('submit',package))['ok'])

    async def test_capability_order_preserves_schema_and_pending_request(self):
        current = (await self.call('submit', self.request))['result']
        for capabilities in (list(contract.INTENTS), list(reversed(contract.INTENTS))):
            with self.subTest(capabilities=capabilities):
                await self.control({'operation': 'register', 'instance': self.instance,
                                    'token_hash': hashlib.sha256(self.token.encode()).hexdigest(),
                                    'capabilities': capabilities})
                schema = (await self.call('schema'))['result']
                self.assertCountEqual(schema['capabilities'], capabilities)
                self.assertEqual(schema['schema'], contract.schema(capabilities))
                pending = (await self.call('status'))['result']
                self.assertEqual((pending['id'], pending['state']), (current['id'], 'pending'))

    async def test_status_returns_only_the_host_scratch_snapshot_and_cannot_operate_the_vm(self):
        helper = Path(__file__).parents[1] / 'ai_sandbox_factory/containers/dev'
        (self.root / 'settings-request.json').write_text(json.dumps(dict(version=1, token=self.token)))
        public = dict(state='absent', ready=False, revision='f' * 64)
        (self.root / 'scratch-status.json').write_text(json.dumps(public))
        script = """
import sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
import request_client
request_client.CONFIGURATIONS = (Path('settings-request.json'),)
request_client.SOCKET = sys.argv[3]
sys.argv = ['sandbox-request', 'status']
request_client.main()
"""
        child = await asyncio.create_subprocess_exec(sys.executable, '-I', '-c', script,
            str(helper / 'cli-tools'), str(helper / 'shared'), str(self.public),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=self.root)
        out, err = await child.communicate()
        self.assertEqual(child.returncode, 0, err)
        self.assertEqual(json.loads(out), {'state': 'none', 'scratch': public})
        self.assertFalse((await self.call('scratch', {'action': 'create'}))['ok'])
        self.assertFalse((await self.call('status', {'scratch': {'approved': True}}))['ok'])
        self.assertIsNone(self.store.get(self.instance))

    def test_lifecycle_assertion_details_exclude_request_tokens(self):
        from container_updates_lifecycle import enrollment_details
        details = enrollment_details({'instance': self.instance, 'capabilities': list(contract.INTENTS),
                                      'committed': True, 'token': self.token})
        self.assertEqual(details['instance'], self.instance)
        self.assertNotIn(self.token, json.dumps(details))
        self.assertNotIn('token', details)

    async def test_submit_status_cancel_and_host_decision_use_separate_channels(self):
        submitted = await self.call('submit', self.request)
        request_id = submitted['result']['id']
        self.assertEqual((await self.call('status', {'id': request_id}))['result']['state'], 'pending')
        current = (await self.control({'operation': 'get', 'instance': self.instance, 'id': request_id}))['result']
        for action in ('claim', 'settle', 'reject', 'register', 'exec', 'approve'):
            with self.subTest(action=action), redirect_stdout(io.StringIO()):
                denied = await self.call(action, {'id': request_id})
                self.assertFalse(denied['ok'])
        job = secrets.token_hex(16)
        claimed = await self.control({'operation': 'claim', 'instance': self.instance,
                                      'id': request_id, 'hash': current['hash'], 'job': job})
        self.assertEqual(claimed['result']['state'], 'applying')
        with redirect_stdout(io.StringIO()):
            self.assertFalse((await self.call('cancel', {'id': request_id}))['ok'])
        await self.control({'operation': 'settle', 'instance': self.instance,
                            'id': request_id, 'job': job, 'state': 'applied'})
        self.assertEqual((await self.call('status'))['result']['state'], 'applied')

    async def test_public_identity_is_token_bound_and_errors_keep_diagnostics_without_token(self):
        submitted = await self.call('submit', self.request)
        peer, token = secrets.token_hex(16), secrets.token_urlsafe(32)
        await self.control({'operation': 'register', 'instance': peer, 'token_hash': hashlib.sha256(token.encode()).hexdigest(),
                            'capabilities': list(contract.INTENTS)})
        with redirect_stdout(io.StringIO()) as logs:
            forged = await self.call('status', {'id': submitted['result']['id']}, token=token)
            bad_token = await self.call('status', token='x' * 43)
            extra = await self.call('status', instance=self.instance)
            wrong_id = await self.call('status', {'id': None})
        for response in (forged, bad_token, extra, wrong_id):
            self.assertFalse(response['ok'])
            self.assertIn(response['request_id'], logs.getvalue())
        self.assertNotIn(self.token, logs.getvalue())
        self.assertNotIn(token, logs.getvalue())
        self.assertIn('not current or retained', forged['error'])
        self.assertEqual((await self.call('status'))['result']['state'], 'pending')

    async def test_lost_reply_keeps_the_submitted_request(self):
        _, writer = await asyncio.open_unix_connection(self.public)
        writer.write(contract.frame({'version': 1, 'token': self.token, 'action': 'submit', 'body': self.request}))
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        # Wait for that operation, not an arbitrary polling-timer interval.
        for _ in range(100):
            status = await self.call('status')
            if status['result']['state'] == 'pending':
                break
            await asyncio.sleep(0)
        self.assertEqual(status['result']['state'], 'pending')
        same = await self.call('submit', self.request)
        self.assertEqual(same['result']['id'], status['result']['id'])

    async def test_idle_watch_and_incomplete_public_frame_do_not_block_control_or_peers(self):
        watch_reader, watch_writer = await asyncio.open_unix_connection(self.private)
        watch_writer.write(contract.frame({'operation': 'watch'}))
        await watch_writer.drain()
        initial = contract.loads(await asyncio.wait_for(watch_reader.readline(), 10))
        slow = []
        try:
            for _ in range(10):
                _, writer = await asyncio.open_unix_connection(self.public)
                writer.write(b'{"version":')
                await writer.drain()
                slow.append(writer)
            submitted = await asyncio.wait_for(self.call('submit', self.request), 10)
            request_id = submitted['result']['id']
            rejected = await asyncio.wait_for(self.control({'operation': 'reject', 'instance': self.instance, 'id': request_id}), 10)
            self.assertEqual(rejected['result']['state'], 'rejected')
            changed = contract.loads(await asyncio.wait_for(watch_reader.readline(), 10))
            self.assertGreater(changed['revision'], initial['revision'])
            watch_writer.close()
            await watch_writer.wait_closed()
            for _ in range(100):
                if len(self.receiver.tasks) == len(slow):
                    break
                await asyncio.sleep(0)
            self.assertEqual(len(self.receiver.tasks), len(slow), 'Disconnected watch retained its reader/task')
        finally:
            with redirect_stdout(io.StringIO()):
                for writer in slow:
                    writer.close()
                    await writer.wait_closed()
                watch_writer.close()
                await watch_writer.wait_closed()

    async def test_oversized_and_malformed_frames_leave_the_next_request_usable(self):
        for data in (b'{"version":1,"version":1}\n', b'[' * 2000 + b']' * 2000 + b'\n',
                     b'x' * (contract.FRAME_BYTES + 1) + b'\n'):
            reader, writer = await asyncio.open_unix_connection(self.public)
            with redirect_stdout(io.StringIO()):
                writer.write(data)
                await writer.drain()
                result = contract.loads(await asyncio.wait_for(reader.readline(), 10))
                self.assertFalse(result['ok'])
            writer.close()
            await writer.wait_closed()
            self.assertTrue((await self.call('schema'))['ok'])


if __name__ == '__main__':
    unittest.main()

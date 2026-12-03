"""Request approval uses the existing exact-origin, bearer-authenticated controls."""
import hashlib
import asyncio
from threading import Event
import json
import secrets
from unittest.mock import patch

import test_browser_shell as fixture
from ai_sandbox_factory import request_access, settings_jobs
from ai_sandbox_factory.connectors.companion.request_broker import Receiver
from ai_sandbox_factory.connectors.companion.request_store import Store
from ai_sandbox_factory.containers.dev.shared import request_contract as contract


class BrowserRequests(fixture.ShellFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.store = Store(self.state.parent / 'receiver.sqlite')
        self.addCleanup(self.store.close)
        self.instance, self.token = secrets.token_hex(16), secrets.token_urlsafe(32)
        request_access._write(request_access.directory(self.state) / 'enrollment.json', {
            'version': 1, 'name': self.state.name, 'root': request_access.identity(self.config, self.state.parent),
            'instance': self.instance, 'token': self.token})
        self.store.register(self.instance, hashlib.sha256(self.token.encode()).hexdigest(), list(contract.INTENTS))
        self.receiver = Receiver(self.store)
        self.enterContext(patch.object(request_access, 'control', side_effect=lambda config, root, value, **kw: self.receiver.control(value)))
        self.pending = self.store.submit(self.instance, {'version': 1, 'intent': {'type': contract.DESTINATIONS,
            'destinations': [{'host': 'docs.example', 'port': 443}]}, 'reason': 'Read task documentation.'})

    async def test_legitimate_review_and_approval_use_exact_request_and_host_review_id(self):
        code, _, data = await self.request('/request-status')
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)['id'], self.pending['id'])
        code, _, data = await self.request('/request-review', {'id': self.pending['id']})
        self.assertEqual(code, 200)
        review = json.loads(data)
        self.assertEqual(review['summary'], ['Allow docs.example:443'])
        self.assertNotIn(self.token, data.decode())
        with patch.object(settings_jobs, 'start_job', return_value={'id': 'synthetic-job', 'status': 'running'}) as launch:
            code, _, data = await self.request('/request-approve', {'review_id': review['review_id']})
        self.assertEqual(code, 200, data)
        self.assertEqual(json.loads(data)['state'], 'applying')
        launch.assert_called_once()
        code, _, data = await self.request('/request-approve', {'review_id': review['review_id']})
        self.assertEqual(code, 400)
        self.assertIn('no longer current', data.decode())

    async def test_navigation_forms_cross_origin_and_stolen_request_id_cannot_approve(self):
        code, _, data = await self.request('/request-review', {'id': self.pending['id']})
        review_id = json.loads(data)['review_id']
        for route, body in (('/request-approve', {'review_id': review_id}), ('/request-reject', {'id': self.pending['id']})):
            with self.subTest(route=route):
                for headers in ({'Host': self.host}, {**self.headers, 'Origin': 'https://attacker.example'},
                                {**self.headers, 'Content-Type': 'application/x-www-form-urlencoded'},
                                {**self.headers, 'Authorization': 'Bearer ' + self.token}):
                    code, _, data = await self.request(route, body, headers=headers)
                    self.assertIn(code, (400, 403), data)
                for suffix in ('', '?review_id=' + review_id, '#approve'):
                    code, _, _ = await self.request(route + suffix, method='GET', headers={'Host': self.host})
                    self.assertEqual(code, 404)
        code, _, data = await self.request('/request-approve', {'id': self.pending['id']})
        self.assertEqual(code, 400)
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')

    async def test_duplicate_fields_and_malformed_review_id_fail_without_a_server_error(self):
        for raw in (b'{"id":"first","id":"second"}',):
            code, _, data = await self.request('/request-review', raw=raw)
            self.assertEqual(code, 400, data)
            self.assertIn('Duplicate JSON field', data.decode())
        code, _, data = await self.request('/request-approve', {'review_id': '\u202e invalid'})
        self.assertEqual(code, 400, data)
        self.assertIn('Review ID', data.decode())
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')

    async def test_extra_sandbox_changes_or_commands_are_not_accepted(self):
        for route, body in (('/request-status', {'name': 'other'}),
                            ('/request-review', {'id': self.pending['id'], 'changes': {'network': 'unrestricted'}}),
                            ('/request-approve', {'review_id': 'unknown', 'command': 'execute'}),
                            ('/request-reject', {'id': self.pending['id'], 'instance': 'other'})):
            with self.subTest(route=route):
                code, _, data = await self.request(route, body)
                self.assertEqual(code, 400, data)
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        code, _, data = await self.request('/request-reject', {'id': self.pending['id']})
        self.assertEqual(code, 200, data)
        self.assertEqual(json.loads(data)['state'], 'rejected')

    async def test_status_recovery_does_not_block_other_browser_requests(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def blocked(*args):
            entered.set()
            if not release.wait(10):
                raise ValueError('Test status gate was not released while the event loop was responsive.')
            return {'state':'none'}
        with patch.object(self.shell.request_service, 'request_status', side_effect=blocked):
            status = asyncio.create_task(self.request('/state'))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait,10))
                code, _, data = await self.request('/request-status')
                self.assertEqual(code, 200, data)
                self.assertFalse(status.done())
            finally:
                release.set()
                code, _, data = await status
            self.assertEqual(code, 200, data)

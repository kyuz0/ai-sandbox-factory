"""Document search uses its existing settings and catalogue receiving contracts."""
import json
import asyncio
import os
import secrets
import threading
import unittest
from unittest.mock import patch

import httpx

from ai_sandbox_factory import document_search_controls as controls
from ai_sandbox_factory import embedding_models, manager_http, model_providers, operation_locks, registry, sandbox, settings_batch, settings_controls
from ai_sandbox_factory.sandbox_options import options, write_json
import test_manager as fixture


class DocumentSearch(fixture.ManagerFixture, unittest.TestCase):
    def form(self, values, config=None):
        config = config or self.app.service.config('example')
        return {'section': 'document-search', 'values': {
            'settings_revision': controls.describe(config)['settings_revision'], **values}}

    def test_host_form_keeps_category_and_existing_offline_model_without_offering_a_new_one(self):
        data = self.app.settings('example')
        form = next(row for row in data['controls'] if row['id'] == 'document-search')
        self.assertEqual(form['category'], 'document-search')
        self.assertNotIn('document-search', [row['id'] for row in settings_controls.describe(self.config, self.state)])
        self.assertNotIn('local', [key for _, key in form['fields'][0]['choices']])
        self.assertIsNone(controls.describe({**self.config, 'primary_agent': 'codex'}))
        offline = {**self.config, 'options': {'knowledge_embedding': 'local'}}
        self.assertIn('local', [key for _, key in controls.describe(offline)['fields'][0]['choices']])
        self.assertEqual(controls.prepare(offline, self.form({'knowledge_embedding': 'local'}, offline)['values'])['changes'], {})

    def test_serialized_combined_review_and_apply_reach_native_options_without_losing_other_edits(self):
        values = {'knowledge_embedding': 'endpoint', 'knowledge_embedding_provider': '@custom',
                  'knowledge_embedding_url': ' https://embed.fixture.test/v1/ ', 'knowledge_embedding_model': ' embed-fixture '}
        forms = [self.form(values), {'section': 'resources', 'values': {'memory': '12g'}}]
        # The browser preserves incomplete input, while Review owns final URL normalization.
        safe = self.app.safe_sections(self.config, self.state, forms)
        plan = json.loads(json.dumps(settings_batch.prepare_forms(self.app.service, 'example', safe)))
        received = []

        def apply(config, state, changes, *, apply_gate=None):
            received.append(options(changes['options']))
            write_json(state / 'config.json', {**config, **changes})

        with patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply):
            result = settings_batch.execute(self.state, plan, plan['revision'], secrets.token_hex(16), 0)
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(received[0]['knowledge_embedding_url'], 'https://embed.fixture.test/v1')
        self.assertEqual(received[0]['knowledge_embedding_model'], 'embed-fixture')
        self.assertEqual(self.app.service.config('example')['memory'], '12g')
        self.assertEqual([(row['id'], row['status']) for row in result['steps']], [('configuration', 'completed')])
        self.assertEqual([group['id'] for group in plan['groups']], ['document-search', 'resources'])

    def test_configured_and_legacy_sources_use_the_actual_receiving_url(self):
        config = {**self.config, 'hosted_connections': {'openrouter': {}}}
        source = embedding_models.sources(config)['openrouter']['url']
        legacy = {**config, 'options': {'knowledge_embedding': 'endpoint', 'knowledge_embedding_url': source,
                                      'knowledge_embedding_model': 'retained-model'}}
        form = controls.describe(legacy)
        self.assertEqual(form['fields'][1]['value'], 'openrouter')
        values = self.form({'knowledge_embedding': 'endpoint', 'knowledge_embedding_provider': 'openrouter',
            'knowledge_embedding_url': 'https://unrelated.fixture.test', 'knowledge_embedding_model': 'new-model'}, legacy)['values']
        plan = controls.prepare(legacy, values)
        self.assertEqual(plan['changes']['options']['knowledge_embedding_url'], source)
        removed = {**config, 'options': {'knowledge_embedding': 'endpoint', 'knowledge_embedding_provider': 'removed',
                                      'knowledge_embedding_url': 'https://removed.fixture.test', 'knowledge_embedding_model': 'kept'}}
        selected = controls.describe(removed)
        self.assertIn(('removed (not configured)', 'removed'), selected['fields'][1]['choices'])
        with self.assertRaisesRegex(ValueError, 'no longer configured'):
            controls.prepare(removed, self.form({}, removed)['values'])
        cleared = controls.prepare(removed, self.form({'knowledge_embedding': 'off'}, removed)['values'])
        self.assertEqual([cleared['changes']['options'][key] for key in controls.FIELDS[1:]], ['', '', ''])

    def test_unknown_private_and_stale_choices_fail_without_saving_private_text(self):
        body = {'id': secrets.token_hex(16), 'instance': self.generation(), 'revision': 0,
                'sections': [self.form({'knowledge_embedding_url': 'https://name:synthetic-private@embed.fixture.test/v1'})]}
        with self.assertRaises(ValueError) as error:
            self.app.save_draft('example', body)
        self.assertNotIn('synthetic-private', str(error.exception))
        self.assertEqual(self.app.store.list('drafts'), [])
        with self.assertRaisesRegex(ValueError, 'displayed mode'):
            controls.prepare(self.config, {**self.form({})['values'], 'key': 'synthetic-private'})
        with self.assertRaisesRegex(ValueError, 'providers changed'):
            controls.prepare(self.config, {'settings_revision': 'stale'})


class Catalogue(fixture.ManagerFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        write_json(self.state / 'config.json', {**self.config, 'hosted_connections': {'openrouter': {}}})
        self.http = manager_http.HTTP(self.root, 'http://127.0.0.1:12345', application=self.app)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.http.app()), base_url=self.http.origin)
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {'Origin': self.http.origin}

    async def paired_headers(self):
        code = self.http.pair().split('#pair=')[1]
        result = await self.client.post('/api/pair', json={'code': code}, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        return {**self.headers, 'Authorization': 'Bearer ' + result.json()['token']}

    async def test_public_read_releases_lifecycle_and_non_pi_never_reaches_transport(self):
        headers = await self.paired_headers()
        body = {'instance': self.generation(), 'provider': 'openrouter'}
        entered, release = threading.Event(), threading.Event()

        def read(route, key):
            self.assertIsNone(key)
            entered.set()
            self.assertTrue(release.wait(10), 'Public catalogue gate was not released')
            return 200, b'{"data":[{"id":"fixture-model"}]}'

        with patch.object(embedding_models, '_direct', autospec=True, side_effect=read):
            task = asyncio.create_task(self.client.post('/api/sandboxes/example/embedding-catalogue', headers=headers, json=body))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5), 'Public catalogue did not enter its transport')
                with operation_locks.sandbox('example', 'prove public metadata releases lifecycle for'):
                    pass
            finally:
                release.set()
                response = await task
        self.assertEqual(response.status_code, 200, response.text)
        write_json(self.state / 'config.json', {**self.config, 'primary_agent': 'codex'})
        with patch.object(embedding_models, '_direct', autospec=True) as transport:
            response = await self.client.post('/api/sandboxes/example/embedding-catalogue', headers=headers, json=body)
            self.assertEqual(response.status_code, 409)
            self.assertIn('only to Pi', response.json()['error'])
            transport.assert_not_called()

    async def test_managed_read_keeps_instance_owned_and_draft_autosave_live_through_success_and_failure(self):
        headers = await self.paired_headers()
        self.enterContext(patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(self.root / 'registry')}))
        source = self.root / 'source'
        source.mkdir()
        (source / 'adapter.mjs').write_text('export default () => ({models: []});\n')
        route = {'origin': 'https://models.fixture.test', 'basePath': '/api', 'auth': {'type': 'bearer'},
                 'operations': [{'method': 'GET', 'path': '/api/v1/models', 'query': {}}],
                 'embeddingCatalogue': {'basePath': '/api/v1', 'path': '/api/v1/models'}}
        write_json(source / 'provider.json', {'name': 'company', 'description': 'Fixture embeddings', 'entry': 'adapter.mjs',
                                            'settings': {}, 'network': [], 'inference': route})
        registry.add('provider', 'company', str(source))
        providers = model_providers.prepare({'company': {}}, self.state)
        config = {**self.config, 'model_providers': providers}
        write_json(self.state / 'config.json', config)
        instance = self.generation()
        for success in (True, False):
            entered, release = threading.Event(), threading.Event()

            def read(config, provider, route):
                entered.set()
                self.assertTrue(release.wait(10), 'Managed catalogue gate was not released')
                return (200, b'{"data":[{"id":"fixture-model"}]}') if success else (503, b'synthetic upstream unavailable')

            with self.subTest(success=success), patch.object(embedding_models, '_managed', autospec=True, side_effect=read):
                task = asyncio.create_task(self.client.post('/api/sandboxes/example/embedding-catalogue', headers=headers,
                    json={'instance': instance, 'provider': 'company'}))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 5), 'Managed catalogue did not enter its transport')
                    with self.assertRaises(operation_locks.LockBusy):
                        with operation_locks.sandbox('example', 'replace while metadata owns its instance'):
                            self.fail('Managed metadata released its instance before finishing')
                    saved = await self.client.post('/api/sandboxes/example/draft', headers=headers,
                        json={'id': secrets.token_hex(16), 'instance': instance, 'revision': 0,
                              'sections': [{'section': 'resources', 'values': {'memory': '8g'}}]})
                    self.assertEqual(saved.status_code, 200, saved.text)
                finally:
                    release.set()
                    response = await task
                self.assertEqual(response.status_code, 200 if success else 409, response.text)
                with operation_locks.sandbox('example', 'continue after metadata completed'):
                    pass

    async def test_authenticated_public_catalogue_uses_fixed_embedding_route_and_no_inference(self):
        url = '/api/sandboxes/example/embedding-catalogue'
        body = {'instance': self.generation(), 'provider': 'openrouter'}
        self.assertEqual((await self.client.post(url, json=body, headers=self.headers)).status_code, 403)
        code = self.http.pair().split('#pair=')[1]
        paired = await self.client.post('/api/pair', json={'code': code}, headers=self.headers)
        headers = {**self.headers, 'Authorization': 'Bearer ' + paired.json()['token']}
        reply = {'data': [{'id': 'text-fixture', 'architecture': {'input_modalities': ['text'], 'output_modalities': ['embeddings']}},
                          {'id': 'chat-fixture', 'architecture': {'output_modalities': ['text']}}]}
        with patch.object(embedding_models, '_direct', autospec=True, return_value=(200, json.dumps(reply))) as request:
            response = await self.client.post(url, json=body, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {'models': ['text-fixture']})
            route, key = request.call_args.args
            self.assertEqual(embedding_models._request_path(route), '/api/v1/embeddings/models')
            self.assertIsNone(key)
            request.reset_mock()
            for invalid in ({**body, 'provider': '@custom'}, {**body, 'url': 'https://other.fixture.test'},
                            {**body, 'instance': secrets.token_hex(16)}):
                response = await self.client.post(url, json=invalid, headers=headers)
                self.assertEqual(response.status_code, 409, response.text)
            request.assert_not_called()
        with patch.object(embedding_models, '_direct', return_value=(401, b'private upstream detail')):
            response = await self.client.post(url, json=body, headers=headers)
            self.assertEqual(response.status_code, 409)
            self.assertIn('rejected access', response.json()['error'])
            self.assertNotIn('private upstream', response.text)

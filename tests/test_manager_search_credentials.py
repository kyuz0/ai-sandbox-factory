"""Web Search secrets travel only with an independently admitted settings job."""
import io
import json
import os
import secrets
import subprocess
import unittest
from unittest.mock import Mock, patch

from ai_sandbox_factory import (browser_features, host_platform, manager_application, operations, runtime_context,
                                sandbox, settings_batch, settings_jobs, settings_plan)
from ai_sandbox_factory.sandbox_options import options, write_json
from test_manager import ManagerFixture


class SearchCredentials(ManagerFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.secret = 'synthetic-search-registration'
        self.old = 'https://before.example/search'
        self.new = 'https://after.example/search'
        self.config['options'] = options({'web_access': {'enabled': True, 'providers': {
            'openai': {'endpoint': self.old, 'has_key': True}}}})
        write_json(self.state / 'config.json', self.config)
        self.revision = browser_features.web_search(self.config)['settings_revision']
        self.instance = self.generation()
        self.enterContext(patch.object(sandbox, 'inspect', autospec=True, return_value={'State': {'Running': True}}))
        self.enterContext(patch.object(operations.Service, 'preview_settings', autospec=True,
            side_effect=lambda service, name, changes: {'revision': settings_plan.revision(self.state),
                'notes': [], 'runtime_effect': 'replace' if changes else 'none'}))

    def provider(self, **fields):
        return {'section': 'search-provider:openai', 'values': {'settings_revision': self.revision, **fields}}

    def review(self, sections, private):
        return self.app.preview('example', {'instance': self.instance, 'sections': sections, 'search_private': private}, 'session')

    def apply_body(self, review, private):
        return {'instance': self.instance, 'review': review['id'], 'invocation': secrets.token_hex(16),
                'search_private': private}

    def admit(self, sections, private):
        draft = self.app.save_draft('example', self.body(sections))
        review = self.review(sections, private)
        body = self.apply_body(review, private)
        # Exercise the real dispatch serializer and capture only its private
        # pipe, while leaving the actual receiver to the worker tests below.
        with patch.object(settings_jobs.subprocess, 'Popen', autospec=True) as popen, \
                patch.object(host_platform, 'reap_background', autospec=True):
            pipe = popen.return_value.stdin = Mock(spec=io.TextIOBase)
            self.app.apply('example', body, 'session')
        envelope = json.loads(pipe.write.call_args.args[0])
        self.assertNotIn(self.secret, repr(popen.call_args))
        self.assertNotIn(self.secret, json.dumps([draft, review]))
        self.assert_private_files(envelope['keys'].get('verifier', ''))
        return body, envelope

    def assert_private_files(self, verifier):
        for path in self.root.rglob('*'):
            if path.is_file():
                data = path.read_bytes()
                self.assertNotIn(self.secret.encode(), data, path.name)
                if verifier:
                    self.assertNotIn(verifier.encode(), data, path.name)

    def run_receivers(self, body, envelope, *, fail=False, tamper_child=False):
        sent = []
        saved = self.app.store.get('reviews', body['review'])

        def run(argv, **kwargs):
            if argv[:-5] == host_platform.python_command('ai_sandbox_factory.settings_batch'):
                payload = json.loads(kwargs['input'])
                self.assertNotIn(self.secret, json.dumps(payload['plan']))
                if tamper_child:
                    payload['keys']['openai'] = 'synthetic-wrong'
                with patch('sys.argv', [argv[0], *argv[-5:]]), patch('sys.stdin', io.StringIO(json.dumps(payload))):
                    code = settings_batch.main() or 0
                return subprocess.CompletedProcess(argv, code)
            self.assertIn('web-key', argv)
            self.assertNotIn(self.secret, repr(argv))
            if '--bindings' in argv:
                return subprocess.CompletedProcess(argv, 0, '{"expected_endpoints":true}', '')
            if '--export-keys' in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({'openai':{'endpoint': self.old, 'key':'synthetic-old'}}), '')
            self.assertIn('--keys-stdin', argv)
            sent.append((json.loads(argv[argv.index('--expected-endpoints') + 1]), json.loads(kwargs['input'])))
            return subprocess.CompletedProcess(argv, 3 if fail else 0, '', self.secret if fail else '')

        def apply(config, state, changes, *, apply_gate=None):
            write_json(state / 'config.json', {**config, **changes})

        with settings_jobs.claim_slot(self.state) as fd, patch.object(settings_jobs.subprocess, 'run', side_effect=run), \
                patch.object(sandbox, 'apply_settings', autospec=True, side_effect=apply), \
                patch.object(runtime_context, 'publish_saved', autospec=True):
            settings_jobs.run_job(self.state, saved['revision'], os.dup(fd), envelope['keys'], envelope['remove'],
                                  manager_job=body['review'], editor_private=envelope['editor_private'])
        self.assert_private_files(envelope['keys'].get('verifier', ''))
        return self.app.job(body['review']), sent

    def test_key_only_combined_endpoint_replacement_and_exact_retry_after_lost_reply(self):
        for combined in (False, True):
            with self.subTest(combined=combined):
                sections = [self.provider(endpoint=self.new), {'section':'resources', 'values':{'memory':'12g'}}] if combined else [self.provider()]
                body, envelope = self.admit(sections, {'openai':self.secret})
                job, sent = self.run_receivers(body, envelope)
                self.assertEqual(job['status'], 'succeeded', job)
                expected = [({'openai':self.old}, {'openai':''})] if combined else []
                expected.append(({'openai':self.new if combined else self.old}, {'openai':self.secret}))
                self.assertEqual(sent, expected)
                stages = ['clear-keys','configuration','save-keys'] if combined else ['save-keys']
                self.assertEqual([(step['id'], step['status']) for step in job['steps']], [(stage,'completed') for stage in stages])
                restarted = manager_application.Application(self.root)
                self.addCleanup(restarted.close)
                with patch.object(settings_jobs, 'start_job', autospec=True) as launch:
                    retried = restarted.apply('example', {k:v for k,v in body.items() if k != 'search_private'}, 'new session')
                    self.assertEqual(retried['id'], job['id'])
                    launch.assert_not_called()
        self.assertEqual(self.app.service.config('example')['memory'], '12g')

    def test_explicit_remove_uses_empty_key_and_member_removal_clears_only_old_endpoint(self):
        for values, stages in (({'remove_key':True}, ['save-keys']), ({'included':False}, ['clear-keys','configuration'])):
            with self.subTest(values=values):
                body, envelope = self.admit([self.provider(**values)], {})
                job, sent = self.run_receivers(body, envelope)
                self.assertEqual(job['status'], 'succeeded', job)
                self.assertEqual(sent, [({'openai':self.old}, {'openai':''})])
                self.assertEqual([step['id'] for step in job['steps']], stages)

    def test_review_requires_own_provider_and_excludes_private_values_from_drafts(self):
        for sections, private in (([self.provider()], {'brave':self.secret}), ([self.provider(included=False)], {'openai':self.secret}),
                                  ([self.provider(remove_key=True)], {'openai':self.secret}), ([self.provider()], {'searxng':self.secret}),
                                  ([self.provider()], {'openai':''}), ([self.provider()], {'openai':'\ud800'})):
            with self.subTest(providers=list(private)), self.assertRaises(ValueError):
                self.review(sections, private)
        for fields in ({'api_key':self.secret}, {'endpoint':f'https://user:{self.secret}@search.example/'}):
            with self.assertRaises(ValueError):
                self.app.save_draft('example', self.body([self.provider(**fields)]))
        self.assertEqual(self.app.store.list('reviews'), [])
        self.assertEqual(self.app.store.list('drafts'), [])

    def test_changed_omitted_stale_or_restarted_private_input_refuses_before_admission(self):
        body = self.apply_body(self.review([self.provider()], {'openai':self.secret}), {'openai':self.secret})
        restarted = manager_application.Application(self.root)
        self.addCleanup(restarted.close)
        with patch.object(settings_jobs, 'start_job', autospec=True) as launch:
            for app, private in ((self.app, {}), (self.app, {'openai':'other'}), (self.app, {'brave':self.secret}),
                                 (restarted, {'openai':self.secret})):
                with self.assertRaises(ValueError):
                    app.apply('example', {**body, 'search_private':private}, 'session')
            write_json(self.state / 'config.json', {**self.config, 'memory':'16g'})
            with self.assertRaises(ValueError):
                self.app.apply('example', body, 'session')
            launch.assert_not_called()
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_both_worker_boundaries_reject_changed_or_missing_input_before_effects(self):
        for forged in ('omit', 'wrong', 'child'):
            body, envelope = self.admit([self.provider()], {'openai':self.secret})
            if forged == 'omit':
                envelope['keys'] = {}
            elif forged == 'wrong':
                envelope['keys']['openai'] = 'synthetic-wrong'
            with patch.object(sandbox, 'recover_profile', autospec=True) as recover:
                job, sent = self.run_receivers(body, envelope, tamper_child=forged == 'child')
                self.assertEqual(job['status'], 'failed')
                self.assertFalse(sent)
                recover.assert_not_called()

    def test_helper_failure_redacts_private_input_from_terminal_records(self):
        body, envelope = self.admit([self.provider()], {'openai':self.secret})
        job, sent = self.run_receivers(body, envelope, fail=True)
        self.assertTrue(sent)
        self.assertEqual(job['status'], 'failed')
        self.assertIn('[redacted]', job['error'])

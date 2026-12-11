"""A reviewed package installation belongs to one running workspace and one durable job."""
import secrets
import subprocess
from unittest import TestCase
from unittest.mock import patch

from ai_sandbox_factory import manager_jobs, manager_lifecycle, manager_packages, sandbox, system_packages
from ai_sandbox_factory.sandbox_options import write_json
from test_manager import ManagerFixture


class PackageActions(ManagerFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.instance = self.app.instance(self.state)
        self.runtime = [['owned-container', sandbox.names(self.config)[0], 'running']]
        self.enterContext(patch.object(manager_lifecycle, 'containers', autospec=True, side_effect=lambda config: self.runtime))
        self.launch = self.enterContext(patch.object(manager_lifecycle, 'launch', autospec=True))
        self.enterContext(patch.object(system_packages, 'repository_destinations', autospec=True, return_value=[]))
        self.container = {'Id': 'owned-container', 'State': {'Running': True}, 'Config': {'Env': []}}

    def review(self, packages=None):
        return self.app.lifecycle_review('example', {'action': manager_packages.ACTION, 'instance': self.instance,
            'packages': ['jq', 'g++', 'jq'] if packages is None else packages}, 'paired')

    def admission(self):
        review = self.review()
        body = {'review': review['id'], 'instance': self.instance, 'invocation': secrets.token_hex(16), 'confirmation': ''}
        job = self.app.lifecycle_apply('example', body, 'paired')
        return job, body

    def run_job(self, job):
        manager_lifecycle.execute(self.root, job['id'], None)
        return self.app.job(job['id'])

    def test_draft_preserves_incomplete_text_and_session_bound_review_validates_normalized_names(self):
        body = {'id': secrets.token_hex(16), 'instance': self.instance, 'revision': 0, 'text': 'jq,\n  g++,, '}
        saved = manager_packages.save_draft(self.app, 'example', body)
        self.assertEqual(manager_packages.metadata(self.app, 'example', {'instance': self.instance})['drafts'], [saved])
        self.assertEqual(saved['sections'][0]['values']['text'], body['text'])
        self.assertEqual(self.app.settings('example')['drafts'], [])
        with self.assertRaisesRegex(ValueError, 'another view'):
            manager_packages.save_draft(self.app, 'example', body)
        for bad in (['--allow-downgrades'], ['pkg=2'], ['/tmp/x.deb'], ['a b'], 'jq', []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.review(bad)
        review = self.review()
        self.assertIn('g++, jq', review['summary'][0])
        self.assertTrue(set(system_packages.INSTALL_NOTES).issubset(review['summary']))
        saved = self.app.store.get('reviews', review['id'])
        self.assertEqual(saved['plan']['installation'], {'container': 'owned-container', 'packages': ['g++', 'jq']})
        self.runtime[0][2] = 'exited'
        with self.assertRaisesRegex(ValueError, 'Start the sandbox'):
            self.review()
        self.assertFalse(self.launch.called)

    def test_exact_install_reaches_native_receiver_and_retry_returns_original_receipt(self):
        job, body = self.admission()
        self.assertTrue(job['package_install'])
        with patch.object(sandbox, 'inspect', autospec=True, return_value=self.container), \
                patch.object(sandbox, 'run', autospec=True, return_value=subprocess.CompletedProcess([], 0)) as run:
            result = self.run_job(job)
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(run.call_args.args[0], system_packages.command(self.config, self.container, ['g++', 'jq']))
        self.assertTrue(run.call_args.kwargs['pass_fds'])
        self.assertEqual(self.app.lifecycle_apply('example', body, 'paired')['id'], job['id'])
        self.launch.assert_called_once()

    def test_replacement_after_worker_inspection_refuses_native_exec(self):
        job, _ = self.admission()
        with patch.object(sandbox, 'inspect', autospec=True, return_value={**self.container, 'Id':'replacement'}), \
                patch.object(sandbox, 'run', autospec=True) as run, self.assertRaisesRegex(ValueError, 'workspace container changed'):
            self.run_job(job)
        run.assert_not_called()
        self.assertEqual(self.app.job(job['id'])['status'], 'failed')

    def test_session_instance_configuration_and_tampered_review_cannot_install(self):
        review = self.review()
        body = {'review':review['id'], 'instance':self.instance, 'invocation':secrets.token_hex(16), 'confirmation':''}
        for changes, session in (({}, 'other'), ({'instance':secrets.token_hex(16)}, 'paired')):
            with self.assertRaises(ValueError):
                self.app.lifecycle_apply('example', {**body, **changes}, session)
        saved = self.app.store.get('reviews', review['id'])
        saved['plan']['installation']['packages'] = ['curl']
        self.app.store.put('reviews', review['id'], saved)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.app.lifecycle_apply('example', body, 'paired')
        second = self.review()
        write_json(self.state / 'config.json', {**self.config, 'memory':'11g'})
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.app.lifecycle_apply('example', {**body, 'review':second['id']}, 'paired')
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_cancellation_and_native_partial_failure_are_not_replayed(self):
        cancelled, _ = self.admission()
        self.assertEqual(manager_packages.cancel(self.app, cancelled['id'])['cancel_status'], 'accepted')
        with patch.object(sandbox, 'inspect', autospec=True, return_value=self.container), patch.object(sandbox, 'run', autospec=True) as run:
            self.assertEqual(self.run_job(cancelled)['status'], 'cancelled')
            run.assert_not_called()
        failed, body = self.admission()
        def apt_started(*args, **kwargs):
            self.assertEqual(manager_packages.cancel(self.app, failed['id'])['cancel_status'], 'too_late')
            return subprocess.CompletedProcess([], 100)
        with patch.object(sandbox, 'inspect', autospec=True, return_value=self.container), \
                patch.object(sandbox, 'run', autospec=True, side_effect=apt_started), self.assertRaisesRegex(ValueError, '100'):
            self.run_job(failed)
        result = self.app.lifecycle_apply('example', body, 'paired')
        self.assertEqual(result['status'], 'failed')
        self.assertIn('some packages', result['error'])
        self.assertEqual(self.launch.call_count, 2)
        # Same sandbox, unrelated lifecycle review must not gain a package cancellation gate.
        review = self.app.lifecycle_review('example', {'action': 'stop', 'instance':self.instance}, 'paired')
        other = self.app.lifecycle_apply('example',{**body, 'review':review['id'], 'invocation':secrets.token_hex(16)}, 'paired')
        with self.assertRaisesRegex(ValueError, 'exact package installation'):
            manager_packages.cancel(self.app, other['id'])

    def test_worker_loss_and_exact_retry_keep_the_reviewed_job_without_running_apt_again(self):
        job, body = self.admission()
        manager_jobs.publish(self.app.store, job['id'], {'status':'running', 'steps':[
            {'id':'lifecycle','label':'Install system packages','status':'running'}]})
        with patch.object(system_packages, 'install', autospec=True) as apt:
            result = self.app.job(job['id'])
            self.assertEqual((result['status'], result['steps'][0]['status']), ('uncertain','uncertain'))
            self.assertEqual(self.app.lifecycle_apply('example', body, 'paired')['id'], job['id'])
            self.assertEqual(manager_packages.cancel(self.app, job['id'])['status'], 'uncertain')
            apt.assert_not_called()
        self.launch.assert_called_once()

    def test_saved_cli_recipe_uses_actual_owner_and_public_rendering_without_a_job(self):
        # The saved CLI projection reads the concrete profile path from a real saved configuration.
        write_json(self.state / 'config.json', {**self.config, 'profile': {'name':'base','path':str(self.root / 'base')},
            'options':{'communications':{'slack':True}}})
        (self.root / 'example-copy').mkdir()
        value = manager_packages.cli_recipe(self.app, 'example', {'instance':self.instance})
        recipe = self.app.service.cli_recipe('example', existing_names=['example-copy'])
        self.assertEqual(value, {'name':'example', 'instance':self.instance, 'title':recipe.title,
                                 'notes':list(recipe.notes), 'commands':recipe.render()})
        self.assertIn('example-copy-2', value['commands'])
        self.assertIn('credential_prompts', value['commands'])
        self.assertIn('botToken', value['commands'])
        for shape in ({}, {'instance':secrets.token_hex(16)}, {'instance':self.instance, 'command':'echo no'}):
            with self.assertRaises(ValueError):
                manager_packages.cli_recipe(self.app, 'example', shape)
        self.assertEqual(self.app.store.list('jobs'), [])

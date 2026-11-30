import asyncio
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button, Input, Static

from ai_sandbox_factory import aws_profiles, editor_settings, provider_credentials
from ai_sandbox_factory.aws_ui import AWSProfileChoices, AWSProfilePicker
from ai_sandbox_factory.credentials_ui import CredentialDialog, CredentialFields
from ai_sandbox_factory.models_ui import HostedProviders, ModelDialog
from ai_sandbox_factory.reviewer_ui import ReviewerFields
from ai_sandbox_factory.sandbox_tui import Cockpit, ModelsScreen
from test_hosted_models_ui import ModelService


class ModelWorkerLifetimes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        (self.root / 'demo').mkdir()
        editor_settings.save(self.root / 'demo', {'mode': 'pi'})

    async def test_current_catalogue_survives_older_success_and_failure(self):
        for fail_initial in (False, True):
            with self.subTest(fail_initial=fail_initial):
                entered, release = Event(), Event()
                service = ModelService([])
                catalogue = service.hosted_request

                def request(*args, **kwargs):
                    first = not entered.is_set()
                    if first:
                        entered.set()
                        release.wait()
                        if fail_initial:
                            raise ValueError('Earlier catalogue unavailable')
                    result = catalogue(*args, **kwargs)
                    result['models'][0]['id'] = 'earlier' if first else 'current'
                    result['warning'] = 'Earlier warning' if first else 'Current warning'
                    return result

                service.hosted_request = request
                app = Cockpit(self.root, service)
                async with app.run_test() as pilot:
                    await app.workers.wait_for_complete()
                    dialog = ModelDialog('demo', 'openrouter')
                    await app.push_screen(dialog)
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                        dialog.query_one('#model-search', Input).value = 'current'
                        dialog.query_one('#model-refresh', Button).press()
                        async with asyncio.timeout(10):
                            while not dialog.models:
                                await pilot.pause()
                        self.assertIs(app.screen, dialog)
                        self.assertEqual(dialog.models[0]['id'], 'current')
                    finally:
                        release.set()
                    await app.workers.wait_for_complete()
                    self.assertEqual([row['id'] for row in dialog.filtered], ['current'])
                    self.assertEqual(str(dialog.query_one('#model-error').render()), 'Current warning')

    async def test_failed_refresh_can_be_retried_while_the_initial_read_is_pending(self):
        entered, release = Event(), Event()
        service = ModelService([])
        catalogue = service.hosted_request
        attempts = []

        def request(*args, **kwargs):
            attempts.append(None)
            if len(attempts) == 1:
                entered.set()
                release.wait()
                raise ValueError('Old initial error')
            if len(attempts) == 2:
                raise ValueError('Refresh connection reset')
            return catalogue(*args, **kwargs)

        service.hosted_request = request
        app = Cockpit(self.root, service)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            dialog = ModelDialog('demo', 'openrouter')
            await app.push_screen(dialog)
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                dialog.query_one('#model-refresh', Button).press()
                async with asyncio.timeout(10):
                    while not app.jobs or app.jobs[-1].result is None:
                        await pilot.pause()
                self.assertIn('Refresh connection reset', app.jobs[-1].error)
                await pilot.click('#job-hide')
                self.assertIs(app.screen, dialog)
                dialog.query_one('#model-refresh', Button).press()
                async with asyncio.timeout(10):
                    while not dialog.models:
                        await pilot.pause()
            finally:
                release.set()
            await app.workers.wait_for_complete()
            self.assertEqual(dialog.models[0]['id'], 'model-1')
            self.assertEqual(str(dialog.query_one('#model-error').render()), '')

    async def test_model_read_completes_during_partial_application_shutdown(self):
        for fail in (False, True):
            entered, release = Event(), Event()
            service = ModelService([])
            catalogue = service.hosted_request

            def request(*args, **kwargs):
                entered.set()
                release.wait()
                if fail:
                    raise ValueError('Late catalogue failure')
                return catalogue(*args, **kwargs)

            service.hosted_request = request
            app = Cockpit(self.root, service)
            dialog = ModelDialog('demo', 'openrouter')
            close_all = app._close_all
            async def close_with_late_result():
                self.assertFalse(app.is_running)
                await dialog.query_one('#model-search').remove()
                previous = str(status.render())
                release.set()
                await app.workers.wait_for_complete()
                self.assertFalse(dialog.models)
                self.assertEqual(str(status.render()), previous)
                await close_all()

            try:
                with patch.object(app, '_close_all', close_with_late_result):
                    async with app.run_test():
                        await app.workers.wait_for_complete()
                        await app.push_screen(dialog)
                        self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                        status = dialog.query_one('#model-error', Static)
            finally:
                release.set()

    async def test_delayed_provider_status_preserves_saved_and_removed_connections(self):
        entered, release = Event(), Event()
        service = ModelService([])
        catalogue = service.hosted_request

        def request(name, action, **kwargs):
            if action == 'status':
                entered.set()
                release.wait()
                return {'providers': [
                    {'provider': 'together', 'configured': True, 'label': 'Earlier'},
                    {'provider': 'openrouter', 'configured': True},
                ]}
            return catalogue(name, action, **kwargs)

        service.hosted_request = request
        service.hosted_remove = lambda name, provider: None
        app = Cockpit(self.root, service)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            origin = ModelsScreen({'name': 'demo', 'config': {'model_providers': []}})
            await app.push_screen(origin)
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                fields = origin.query_one(HostedProviders)
                fields.save({'provider': 'together', 'key': 'synthetic'})
                async with asyncio.timeout(10):
                    while not isinstance(app.screen, ModelDialog):
                        await pilot.pause()
                self.assertIn('together', fields.saved)
                await pilot.press('escape')
                fields.remove('together')
                async with asyncio.timeout(10):
                    while 'together' in fields.saved:
                        await pilot.pause()
            finally:
                release.set()
            await app.workers.wait_for_complete()
            self.assertIs(app.screen, origin)
            self.assertEqual(set(fields.saved), {'openrouter'})
            self.assertIn('Connection removed', str(fields.query_one('#hosted-message').render()))

    async def test_earlier_approval_job_cannot_overwrite_a_later_saved_choice(self):
        for fail_first in (False, True):
            with self.subTest(fail_first=fail_first):
                entered, release = Event(), Event()
                service = ModelService([])
                service.approval_models = lambda name: []
                def save(name, model, log):
                    if model == 'openrouter/first':
                        entered.set()
                        release.wait()
                        if fail_first:
                            raise ValueError('Earlier save failed')
                service.save_approval_model = save
                app = Cockpit(self.root, service)
                async with app.run_test() as pilot:
                    dialog = ModelDialog('demo', 'openrouter', approval_model='current')
                    await app.push_screen(dialog)
                    await app.workers.wait_for_complete()
                    fields = dialog.query_one(ReviewerFields)
                    try:
                        await fields.select_model('openrouter/first')
                        self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                        await pilot.pause()
                        await pilot.click('#job-hide')
                    finally:
                        release.set()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    earlier = app.jobs[-1]
                    self.assertIsNotNone(earlier.followup)
                    await fields.select_model('openrouter/current')
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertEqual(fields.selected, 'openrouter/current')
                    app.show_job(earlier)
                    await pilot.pause()
                    await pilot.click('#job-continue')
                    await pilot.pause()
                    self.assertIs(app.screen, dialog)
                    self.assertEqual(fields.selected, 'openrouter/current')
                    self.assertEqual(fields.status, '')

    async def test_hidden_jobs_resumed_after_their_settings_were_replaced(self):
        for operation in ('save', 'new connection', 'remove', 'reviewer', 'reviewer failure', 'forget', 'AWS'):
            with self.subTest(operation=operation):
                entered, release, applied = Event(), Event(), []
                service = ModelService([])

                def work(*args):
                    entered.set()
                    release.wait()
                    if operation == 'reviewer failure':
                        raise ValueError('Approval model changed on server')
                    applied.append(operation)
                    if operation in ('save', 'new connection'):
                        return {'provider': args[1]['provider'], 'configured': True}

                service.hosted_save = service.hosted_remove = service.save_approval_model = work
                service.approval_models = lambda _: []
                app = Cockpit(self.root, service)
                with patch.object(provider_credentials, 'forget', work), \
                     patch.object(provider_credentials, 'entries', return_value={'k': {'label': 'Fixture'}}), \
                     patch.object(aws_profiles, 'apply_selected', work), \
                     patch.object(aws_profiles, 'pending', return_value={'demo': {}}), \
                     patch.object(aws_profiles, 'entries', return_value={}):
                    async with app.run_test() as pilot:
                        await app.workers.wait_for_complete()
                        try:
                            if operation in ('save', 'new connection', 'remove'):
                                origin = ModelsScreen({'name': 'demo', 'config': {'model_providers': []}})
                                await app.push_screen(origin)
                                await app.workers.wait_for_complete()
                                fields = origin.query_one(HostedProviders)
                                if operation in ('save', 'new connection'):
                                    provider = 'together' if operation == 'new connection' else 'openrouter'
                                    fields.save({'provider': provider, 'key': 'synthetic'})
                                else:
                                    fields.remove('openrouter')
                            elif operation.startswith('reviewer'):
                                origin = ModelDialog('demo', 'openrouter', approval_model='current')
                                await app.push_screen(origin)
                                await app.workers.wait_for_complete()
                                await origin.query_one(ReviewerFields).select_model('openrouter/fixture')
                            elif operation == 'forget':
                                origin = CredentialDialog('Fixture provider', None)
                                await app.push_screen(origin)
                                fields = origin.query_one(CredentialFields)
                                fields.saved = {'k': {'label': 'Fixture'}}
                                fields.forget('k')
                            else:
                                origin = AWSProfilePicker()
                                await app.push_screen(origin)
                                origin.query_one(AWSProfileChoices).choose_targets({'profile_name': 'Fixture'})
                                await pilot.pause()
                                app.screen.dismiss({'demo': {}})
                            self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                            await pilot.pause()
                            await pilot.click('#job-hide')
                            self.assertIs(app.screen, origin)
                            await app.pop_screen()
                            replacement = Screen()
                            await app.push_screen(replacement)
                        finally:
                            release.set()
                        await app.workers.wait_for_complete()
                        await pilot.pause()
                        job = app.jobs[-1]
                        self.assertIsNotNone(job.followup)
                        app.show_job(job)
                        await pilot.pause()
                        await pilot.click('#job-continue')
                        await pilot.pause()
                        if operation == 'new connection':
                            self.assertIsInstance(app.screen, ModelDialog)
                            self.assertEqual(app.screen.provider, 'together')
                            self.assertIs(app.screen_stack[-2], replacement)
                        else:
                            self.assertIs(app.screen, replacement)
                        self.assertIsNone(job.followup)
                        if operation == 'reviewer failure':
                            self.assertIn('Approval model changed on server', job.error)
                        else:
                            self.assertEqual(applied, [operation])

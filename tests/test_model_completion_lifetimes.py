"""Model settings receive completed jobs while their progress views are hidden."""
import asyncio
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button, OptionList, Static

from ai_sandbox_factory.models_ui import HostedProviders, ModelDialog
from ai_sandbox_factory.sandbox_tui import Cockpit, ModelsScreen
from test_hosted_models_ui import ModelService
from test_sandbox_jobs import wait_for


class HiddenModelJobs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        self.service = ModelService([])

    async def finish_behind_cover(self, app, pilot, entered, release):
        job = app.jobs[-1]
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 10))
            details = app.screen
            await wait_for(pilot, lambda: details.is_mounted)
            details.query_one('#job-hide', Button).press()
            await wait_for(pilot, lambda: app.screen is not details)
            cover = Screen()
            await app.push_screen(cover)
        finally:
            release.set()
        await wait_for(pilot, lambda: job not in app.job_completions)
        self.assertIs(app.screen, cover)
        return job, cover

    async def test_hidden_connection_save_remove_failure_and_retry_refresh_rows(self):
        app = Cockpit(self.root, self.service)
        async with app.run_test() as pilot:
            origin = ModelsScreen({'name': 'demo', 'config': {'model_providers': []}})
            await app.push_screen(origin)
            await app.workers.wait_for_complete()
            fields = origin.query_one(HostedProviders)
            for operation, fail in [('save', True), ('save', False), ('remove', True), ('remove', False)]:
                with self.subTest(operation=operation, fail=fail):
                    entered, release = Event(), Event()

                    def request(name, payload):
                        entered.set()
                        release.wait()
                        if fail:
                            raise ValueError('Provider configuration rejected the change')
                        return {'provider': 'together', 'configured': True, 'has_key': True}

                    self.service.hosted_save = self.service.hosted_remove = request
                    if operation == 'save':
                        fields.save({'provider': 'together', 'key': 'synthetic-secret'})
                    else:
                        fields.remove('together')
                    job, cover = await self.finish_behind_cover(app, pilot, entered, release)
                    self.assertEqual(job.result, 'Failed' if fail else 'Complete')
                    if operation == 'save' and not fail:
                        saved_job = job
                    connected = operation == 'save' and not fail or operation == 'remove' and fail
                    self.assertEqual('together' in fields.saved, connected)
                    await wait_for(pilot, lambda: any(b.name == 'edit:together'
                                                     for b in fields.query('.hosted-row Button')) == connected)
                    buttons = [b.name for b in fields.query('.hosted-row Button')]
                    self.assertEqual('edit:together' in buttons, connected)
                    status = str(fields.query_one('#hosted-message').render())
                    self.assertIn('rejected' if fail else 'saved' if operation == 'save' else 'removed', status)
                    self.assertNotIn('synthetic-secret', status + repr(fields.saved))
                    self.assertIs(app.screen, cover)
                    await app.pop_screen()
                    await pilot.pause()
                    self.assertIs(app.screen, origin)
                    if operation == 'save' and not fail:
                        # The next settings screen reads the saved connection back.
                        providers = list(fields.saved.values())
                        await app.pop_screen()
                        origin = ModelsScreen({'name': 'demo', 'config': {'model_providers': []}})
                        with patch.object(self.service, 'hosted_request', return_value={'providers': providers}):
                            await app.push_screen(origin)
                            await app.workers.wait_for_complete()
                        fields = origin.query_one(HostedProviders)
                        self.assertIn('together', fields.saved)

            # A past save still has an optional model-selection follow-up in Jobs.
            app.show_job(saved_job)
            await pilot.pause()
            await pilot.click('#job-continue')
            await pilot.pause()
            self.assertIs(app.screen, origin)
            self.assertNotIn('together', fields.saved)
            fields.save({'provider': 'together', 'key': 'synthetic-secret'})
            await wait_for(pilot, lambda: isinstance(app.screen, ModelDialog))
            self.assertEqual(app.screen.provider, 'together')

    async def test_hidden_catalogue_refresh_updates_live_picker_and_preserves_filter(self):
        app = Cockpit(self.root, self.service)
        async with app.run_test() as pilot:
            dialog = ModelDialog('demo', 'openrouter')
            await app.push_screen(dialog)
            await app.workers.wait_for_complete()
            initial = self.service.hosted_request
            for fail in (True, False):
                entered, release = Event(), Event()

                def catalogue(*args, **kwargs):
                    entered.set()
                    release.wait()
                    if fail:
                        raise ValueError('Catalogue connection refused')
                    reply = initial(*args, **kwargs)
                    reply['models'][0]['id'] = 'fresh-model'
                    reply['warning'] = 'Updated catalogue'
                    return reply

                self.service.hosted_request = catalogue
                dialog.query_one('#model-search').value = 'fresh'
                dialog.refresh_catalogue()
                job, _ = await self.finish_behind_cover(app, pilot, entered, release)
                message = str(dialog.query_one('#model-error', Static).render())
                self.assertEqual(message, 'Catalogue connection refused' if fail else 'Updated catalogue')
                self.assertEqual(job.result, 'Failed' if fail else 'Complete')
                self.assertEqual([m['id'] for m in dialog.models], ['model-1' if fail else 'fresh-model'])
                self.assertEqual([m['id'] for m in dialog.filtered], [] if fail else ['fresh-model'])
                await app.pop_screen()

    async def test_hidden_model_test_and_selection_report_results_without_dismissing_the_picker(self):
        for test in (True, False):
            with self.subTest(test=test):
                app = Cockpit(self.root, self.service)
                received = []
                async with app.run_test() as pilot:
                    dialog = ModelDialog('demo', 'openrouter')
                    await app.push_screen(dialog, received.append)
                    await app.workers.wait_for_complete()
                    picker = dialog.query_one(OptionList)
                    picker.highlighted = 0
                    await pilot.pause()
                    for fail in (True, False):
                        entered, release = Event(), Event()

                        def request(*args, **kwargs):
                            entered.set()
                            release.wait()
                            if fail:
                                raise ValueError('Provider rejected model-1')

                        self.service.hosted_test = self.service.hosted_select = request
                        dialog.apply(test)
                        job, cover = await self.finish_behind_cover(app, pilot, entered, release)
                        self.assertEqual(job.result, 'Failed' if fail else 'Complete')
                        message = str(dialog.query_one('#model-error').render())
                        if fail:
                            self.assertIn('Provider rejected model-1', message)
                        else:
                            self.assertIn('model-1', message)
                            self.assertIn('responded' if test else 'Selected', message)
                        self.assertIs(app.screen, cover)
                        self.assertEqual(received, [])
                        await app.pop_screen()
                        self.assertIs(app.screen, dialog)
                    app.show_job(job)
                    await pilot.pause()
                    await pilot.click('#job-continue')
                    await pilot.pause()
                    self.assertEqual(received, [] if test else ['model-1'])

    async def test_older_selection_followup_preserves_a_different_azure_deployment(self):
        app = Cockpit(self.root, self.service)
        async with app.run_test() as pilot:
            dialog = ModelDialog('demo', 'azure')
            saved = []
            await app.push_screen(dialog, saved.append)
            await app.workers.wait_for_complete()
            dialog.query_one(OptionList).highlighted = 0
            deployment = dialog.query_one('#model-deployment')
            deployment.value = 'first-deployment'
            await pilot.pause()
            entered, release = Event(), Event()

            def select(*args, **kwargs):
                entered.set()
                release.wait()

            self.service.hosted_select = select
            dialog.apply(False)
            job, _ = await self.finish_behind_cover(app, pilot, entered, release)
            await app.pop_screen()
            deployment.value = 'second-deployment'
            await pilot.pause()
            app.show_job(job)
            await pilot.pause()
            await pilot.click('#job-continue')
            await pilot.pause()
            self.assertIs(app.screen, dialog)
            self.assertEqual(deployment.value, 'second-deployment')
            self.assertEqual(saved, [])
            dialog.apply(False)
            await wait_for(pilot, lambda: bool(saved))
            self.assertEqual(saved, ['model-1'])

    async def test_hidden_refresh_keeps_a_later_highlight_by_model_id(self):
        app = Cockpit(self.root, self.service)
        original = self.service.hosted_request
        entered, release = Event(), Event()

        def catalogue(*args, **kwargs):
            reply = original(*args, **kwargs)
            first = reply['models'][0]
            second = {**first, 'id': 'model-2', 'name': 'Second model'}
            reply['models'] = [first, second]
            return reply

        self.service.hosted_request = catalogue
        async with app.run_test() as pilot:
            dialog = ModelDialog('demo', 'openrouter')
            await app.push_screen(dialog)
            await app.workers.wait_for_complete()

            def refresh(*args, **kwargs):
                entered.set()
                release.wait()
                reply = catalogue(*args, **kwargs)
                reply['models'].reverse()
                return reply

            self.service.hosted_request = refresh
            dialog.refresh_catalogue()
            job = app.jobs[-1]
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                details = app.screen
                await wait_for(pilot, lambda: details.is_mounted)
                details.query_one('#job-hide', Button).press()
                await wait_for(pilot, lambda: app.screen is dialog)
                results = dialog.query_one(OptionList)
                results.highlighted = 1
                await pilot.pause()
                self.assertEqual(dialog.filtered[results.highlighted]['id'], 'model-2')
                held = []
                post = results.post_message

                def delay_highlight(message):
                    if isinstance(message, OptionList.OptionHighlighted):
                        held.append(message)
                        return True
                    return post(message)

                with patch.object(results, 'post_message', side_effect=delay_highlight):
                    release.set()
                    await wait_for(pilot, lambda: job not in app.job_completions)
                    self.assertEqual(results.highlighted, 0)
                    self.assertEqual(dialog.filtered[results.highlighted]['id'], 'model-2')
                    self.assertTrue(held, 'The refreshed selection event was not gated')
                    self.assertTrue(dialog.query_one('#model-save', Button).disabled)
                    for message in held:
                        post(message)
                    await wait_for(pilot, lambda: results.highlighted == 0 and
                                   dialog.filtered[0]['id'] == 'model-2' and
                                   not dialog.query_one('#model-save', Button).disabled)
            finally:
                release.set()
            self.assertEqual(results.highlighted, 0)
            self.assertEqual(dialog.filtered[results.highlighted]['id'], 'model-2')
            self.assertFalse(dialog.query_one('#model-save', Button).disabled)

    async def test_earlier_connection_read_error_preserves_a_newer_save_failure(self):
        read_started, finish_read = Event(), Event()
        entered, release = Event(), Event()
        initial = self.service.hosted_request

        def status(name, action, **kwargs):
            if action == 'status':
                read_started.set()
                finish_read.wait()
                raise ValueError('Earlier provider list could not be read')
            return initial(name, action, **kwargs)

        def save(*args):
            entered.set()
            release.wait()
            raise ValueError('Provider rejected new connection settings')

        self.service.hosted_request = status
        self.service.hosted_save = save
        app = Cockpit(self.root, self.service)
        async with app.run_test() as pilot:
            origin = ModelsScreen({'name': 'demo', 'config': {'model_providers': []}})
            try:
                await app.push_screen(origin)
                self.assertTrue(await asyncio.to_thread(read_started.wait, 10))
                fields = origin.query_one(HostedProviders)
                fields.save({'provider': 'together', 'key': 'synthetic-secret'})
                _, cover = await self.finish_behind_cover(app, pilot, entered, release)
                message = fields.query_one('#hosted-message')
                self.assertIn('Provider rejected new connection settings', str(message.render()))
            finally:
                finish_read.set()
                release.set()
            await app.workers.wait_for_complete()
            self.assertIs(app.screen, cover)
            self.assertIn('Provider rejected new connection settings', str(message.render()))
            self.assertNotIn('together', fields.saved)

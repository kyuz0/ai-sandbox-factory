"""Plugin-key jobs update their live settings independently of Return navigation."""
import asyncio
import copy
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from textual.screen import Screen
from textual.widgets import Button, OptionList

from ai_sandbox_factory.models_ui import ModelDialog
from ai_sandbox_factory.sandbox_tui import Cockpit, ModelsScreen
from test_document_search_ui import embedding_provider_fixture
from test_hosted_models_ui import ModelService
from test_sandbox_jobs import wait_for


class PluginCompletionLifetimes(unittest.IsolatedAsyncioTestCase):
    async def test_hidden_key_changes_refresh_the_covered_owner_and_old_followups_do_no_work(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        service = ModelService([])
        service.plugin_model = Mock(side_effect=service.hosted_request)
        status = {'configured': [], 'assignments': {}}
        lookups = []
        def key_status(name):
            lookups.append(name)
            return copy.deepcopy(status)
        service.provider_key_status = key_status
        record = {'name': 'example', 'config': {'model_providers': [embedding_provider_fixture()]}}
        app = Cockpit(root, service)
        async with app.run_test() as pilot:
            form = ModelsScreen(record)
            await app.push_screen(form)
            await wait_for(pilot, lambda: form.key_status == status)
            first_job = None
            for disconnect, partial_failure in ((False, False), (True, True), (True, False), (False, False)):
                with self.subTest(disconnect=disconnect, partial_failure=partial_failure):
                    started, release = Event(), Event()
                    def change(*args):
                        started.set()
                        release.wait()
                        status['configured'] = [] if disconnect else ['example']
                        status['assignments'] = {} if disconnect else {'example': {'label': 'Updated key'}}
                        if partial_failure:
                            raise ValueError('Synthetic key change stopped after updating its assignment')
                    service.assign_provider_key = change
                    service.disconnect_provider_key = change
                    form.change_key('example', {'disconnect': True} if disconnect else {'ref': 'synthetic-key-ref'})
                    try:
                        self.assertTrue(await asyncio.to_thread(started.wait, 10))
                        job = app.jobs[-1]
                        app.screen.query_one('#job-hide', Button).press()
                        await wait_for(pilot, lambda: app.screen is form)
                        cover = Screen()
                        await app.push_screen(cover)
                    finally:
                        release.set()
                    await app.workers.wait_for_complete()
                    await wait_for(pilot, lambda: form.key_status == status)
                    self.assertIs(app.screen, cover)
                    caption = str(form.query_one('#assigned-provider-key').render())
                    self.assertIn('None assigned' if disconnect else 'Updated key', caption)
                    self.assertEqual(job.result, 'Failed' if partial_failure else 'Complete')
                    await app.pop_screen()
                    if first_job is None:
                        first_job = job
                        self.assertEqual(first_job.followup[0], 'Choose a model')
                        await app.pop_screen()
                        form = ModelsScreen(record)
                        await app.push_screen(form)
                        await wait_for(pilot, lambda: form.key_status == status)
                    elif disconnect and not partial_failure:
                        lookups_before = len(lookups)
                        app.show_job(first_job)
                        await pilot.pause()
                        app.screen.query_one('#job-continue', Button).press()
                        await wait_for(pilot, lambda: first_job.followup is None)
                        self.assertIs(app.screen, form)
                        self.assertEqual(len(lookups), lookups_before)
                        self.assertIn('None assigned', str(form.query_one('#assigned-provider-key').render()))
            app.show_job(job)
            await pilot.pause()
            app.screen.query_one('#job-continue', Button).press()
            await wait_for(pilot, lambda: isinstance(app.screen, ModelDialog))
            dialog = app.screen
            self.assertEqual(dialog.provider, 'example')
            await wait_for(pilot, lambda: bool(dialog.models))
            await app.workers.wait_for_complete()
            models = dialog.query_one('#model-results', OptionList)
            self.assertEqual(models.get_option_at_index(0).prompt.plain, 'Example model · model-1')
            service.plugin_model.assert_called_once_with('example', 'catalogue', provider='example', refresh=False)

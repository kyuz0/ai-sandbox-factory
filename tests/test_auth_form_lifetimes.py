"""Queued choices and model reads belong to the settings view that requested them."""
import asyncio
import unittest
from threading import Event
from unittest.mock import Mock, patch

from textual.screen import Screen
from textual.widgets import Button, Input, OptionList, Select

from ai_sandbox_factory import embedding_models
from ai_sandbox_factory.document_search_ui import CUSTOM, DocumentSearchDialog, DocumentSearchHelp
from ai_sandbox_factory.reviewer_ui import ReviewerFields, ReviewerPicker
from ai_sandbox_factory.tui_widgets import Checkbox
from test_document_search_ui import embedding_provider_fixture
from tui_geometry import StyledApp


MODELS = [
    {'provider': 'alpha', 'id': 'one', 'name': 'First'},
    {'provider': 'beta', 'id': 'two', 'name': 'Second'},
]


def search_dialog(mode='off', provider='example'):
    current = dict(knowledge_embedding=mode, knowledge_embedding_provider=provider,
                   knowledge_embedding_url='', knowledge_embedding_model='')
    return DocumentSearchDialog(current, False, {'model_providers': [embedding_provider_fixture()]}, {}, None)


class AuthFormLifetimes(unittest.IsolatedAsyncioTestCase):
    async def test_reviewer_models_arrive_after_a_save_starts(self):
        for save_error in ('', 'Reviewer save rejected'):
            with self.subTest(save_error=save_error):
                entered, release = Event(), Event()

                def catalogue(name):
                    entered.set()
                    release.wait()
                    return MODELS

                app = StyledApp()
                app.service = Mock(approval_models=catalogue)
                app.start_task = Mock(return_value=object())
                async with app.run_test() as pilot:
                    fields = ReviewerFields('demo', 'alpha/one', save_on_choice=True)
                    await app.screen.mount(fields)
                    load = fields.load()
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                        check = fields.query_one(Checkbox)
                        check.toggle()
                        await pilot.pause()
                        app.start_task.assert_called_once()
                        completed = app.start_task.call_args.kwargs
                        if save_error:
                            completed['on_failure'](save_error)
                        else:
                            completed['on_success']('current')
                    finally:
                        release.set()
                    await load.wait()
                    self.assertEqual(fields.models, MODELS)
                    self.assertFalse(check.disabled)
                    self.assertEqual(str(fields.query_one('#review-status').render()), save_error)
                    if not save_error:
                        check.toggle()
                        await pilot.pause()
                        self.assertIsInstance(app.screen, ReviewerPicker)

    async def test_reviewer_picker_drops_a_selection_from_the_previous_provider(self):
        app = StyledApp()
        delivered = []
        async with app.run_test() as pilot:
            picker = ReviewerPicker(MODELS, 'current')
            await app.push_screen(picker, delivered.append)
            await pilot.pause()
            provider = picker.query_one(Select)
            self.assertIs(picker.focused, provider)
            results = picker.query_one(OptionList)
            stale = OptionList.OptionSelected(results, results.get_option_at_index(0), 0)
            provider.value = 'beta'
            await pilot.pause()
            self.assertEqual(results.get_option_at_index(0).id, 'beta/two')
            picker.post_message(stale)
            await pilot.pause()
            self.assertIs(app.screen, picker)
            self.assertEqual(delivered, [])
            results.focus()
            await pilot.press('enter')
            self.assertEqual(delivered, ['beta/two'])

    async def test_covered_reviewer_fields_ignore_queued_actions(self):
        app = StyledApp()
        app.start_task = Mock()
        async with app.run_test() as pilot:
            fields = ReviewerFields('demo', 'alpha/one', save_on_choice=True)
            await app.screen.mount(fields)
            fields.models = MODELS
            fields.update_controls()
            check = fields.query_one(Checkbox)
            button = fields.query_one('#review-choose', Button)
            check.toggle()
            button.press()
            cover = Screen()
            await app.push_screen(cover)
            await pilot.pause()
            self.assertIs(app.screen, cover)
            app.start_task.assert_not_called()
            await app.pop_screen()
            await pilot.pause()
            button.press()
            await pilot.pause()
            picker = app.screen
            self.assertIsInstance(picker, ReviewerPicker)
            self.assertIs(picker.focused, picker.query_one(Input))
            await pilot.press('f', 'i')
            self.assertEqual(picker.query_one(Input).value, 'fi')
            await pilot.press('escape')
            self.assertIs(app.screen, fields.screen)

    async def test_empty_catalogue_retry_cannot_update_a_reselected_provider(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                entered, release = Event(), Event()
                calls = []

                def catalogue(config, provider, **kwargs):
                    calls.append(provider)
                    if len(calls) == 1:
                        return []
                    if len(calls) == 2:
                        entered.set()
                        release.wait()
                        if fail:
                            raise ValueError('Earlier connection closed')
                        return ['earlier-model']
                    return ['current-model']

                app = StyledApp()
                dialog = search_dialog('endpoint')
                with patch.object(embedding_models, 'catalogue', catalogue):
                    async with app.run_test() as pilot:
                        await app.push_screen(dialog)
                        await app.workers.wait_for_complete()
                        retry = dialog.query_one('#retry-embedding-catalogue', Button)
                        self.assertTrue(retry.display)
                        retry.press()
                        try:
                            self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                            provider = dialog.query_one('#embedding-provider', Select)
                            provider.value = CUSTOM
                            await pilot.pause()
                            provider.value = 'example'
                            await pilot.pause()
                            field = dialog.query_one('#embedding-model', Input)
                            field.value = 'typed-choice'
                            await pilot.pause()
                            message = dialog.query_one('#embedding-catalogue-message')
                            self.assertIn('No embedding models', str(message.render()))
                        finally:
                            release.set()
                        await app.workers.wait_for_complete()
                        self.assertEqual(dialog.catalogues['example'], [])
                        self.assertIn('No embedding models', str(message.render()))
                        self.assertEqual(field.value, 'typed-choice')
                        self.assertTrue(retry.display)
                        retry.press()
                        await pilot.pause()
                        await app.workers.wait_for_complete()
                        self.assertEqual(calls, ['example'] * 3)
                        self.assertEqual(dialog.catalogues['example'], ['current-model'])
                        self.assertEqual(dialog.model_id(), 'typed-choice')

    async def test_queued_dialog_actions_preserve_the_cover(self):
        for dialog, button_id in ((search_dialog(), 'save-document-search'),
                                  (DocumentSearchHelp(), 'close-document-search-help'),
                                  (ReviewerPicker(MODELS, 'alpha/one'), 'review-use')):
            with self.subTest(button=button_id):
                app = StyledApp()
                received = []
                async with app.run_test() as pilot:
                    await app.push_screen(dialog, received.append)
                    await pilot.pause()
                    dialog.query_one('#' + button_id, Button).press()
                    cover = Screen()
                    await app.push_screen(cover)
                    await pilot.pause()
                    self.assertIs(app.screen, cover)
                    self.assertEqual(received, [])
                    await app.pop_screen()
                    await pilot.press('escape')
                    self.assertEqual(received, [None])

    async def test_save_queued_before_an_invalid_custom_url_keeps_the_draft(self):
        app = StyledApp()
        dialog = search_dialog('endpoint', CUSTOM)
        saved = []
        async with app.run_test() as pilot:
            await app.push_screen(dialog, saved.append)
            url = dialog.query_one('#embedding-url', Input)
            url.value = 'https://example.test/v1'
            dialog.query_one('#embedding-model', Input).value = 'model'
            await pilot.pause()
            save = dialog.query_one('#save-document-search', Button)
            self.assertFalse(save.disabled)
            save.press()
            url.value = 'invalid-url'
            await pilot.pause()
            self.assertIs(app.screen, dialog)
            self.assertEqual(saved, [])
            self.assertTrue(dialog.query_one('#embedding-url-error').display)
            self.assertTrue(save.disabled)
            url.value = 'https://corrected.example.test/v1'
            await pilot.pause()
            save.press()
            await pilot.pause()
            self.assertEqual(saved[0]['knowledge_embedding_url'], url.value)

    async def test_accepted_reviewer_starts_its_job_before_another_screen_opens(self):
        app = StyledApp()
        progress = Screen()
        app.start_task = Mock(side_effect=lambda *args, **kwargs: app.push_screen(progress))
        async with app.run_test() as pilot:
            fields = ReviewerFields('demo', 'alpha/one', save_on_choice=True)
            await app.screen.mount(fields)
            fields.models = MODELS
            fields.update_controls()
            fields.query_one('#review-choose', Button).press()
            await pilot.pause()
            picker = app.screen
            picker.query_one(Select).value = 'beta'
            await pilot.pause()

            blocked, release, popped = asyncio.Event(), asyncio.Event(), asyncio.Event()

            async def hold_caller():
                blocked.set()
                await release.wait()

            pop = app.pop_screen
            def observe_pop():
                result = pop()
                if picker not in app.screen_stack:
                    popped.set()
                return result

            fields.call_later(hold_caller)
            try:
                await asyncio.wait_for(blocked.wait(), 10)
                with patch.object(app, 'pop_screen', observe_pop):
                    picker.query_one('#review-use', Button).press()
                    await asyncio.wait_for(popped.wait(), 10)
                cover = Screen()
                app.push_screen(cover)
            finally:
                release.set()
            await pilot.pause()
            app.start_task.assert_called_once()
            self.assertIs(app.screen, cover)
            self.assertIs(app.screen_stack[-2], progress)

    async def test_queued_picker_press_after_models_disappear_preserves_fields(self):
        app = StyledApp()
        async with app.run_test() as pilot:
            fields = ReviewerFields('demo', 'alpha/one')
            screen = app.screen
            await screen.mount(fields)
            fields.models = MODELS
            fields.update_controls()
            button = fields.query_one('#review-choose', Button)
            button.press()
            fields.models = []
            fields.update_controls()
            await pilot.pause()
            self.assertIs(app.screen, screen)
            self.assertTrue(button.disabled)

    async def test_document_search_mount_after_pop_skips_configuration(self):
        app = StyledApp()
        dialog = search_dialog()
        async with app.run_test() as pilot:
            with patch.object(dialog, 'configure_mode', wraps=dialog.configure_mode) as configure:
                mounting = app.push_screen(dialog)
                popping = app.pop_screen()
                await mounting
                await popping
                await pilot.pause()
                configure.assert_not_called()

    async def test_queued_mode_change_finishes_after_the_dialog_leaves_the_stack(self):
        app = StyledApp()
        dialog = search_dialog()
        entered, release, delivered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async with app.run_test() as pilot:
            await app.push_screen(dialog)
            await pilot.pause()
            mode = dialog.query_one('#knowledge-embedding', Select)
            dispatch = dialog._dispatch_message

            async def hold_change(message):
                if isinstance(message, Select.Changed) and message.select is mode:
                    entered.set()
                    await release.wait()
                    await dispatch(message)
                    delivered.set()
                else:
                    await dispatch(message)

            with patch.object(dialog, '_dispatch_message', hold_change), patch.object(dialog, 'load_catalogue') as load:
                mode.value = 'endpoint'
                try:
                    await asyncio.wait_for(entered.wait(), 10)
                    popped = app.pop_screen()
                    self.assertTrue(dialog.is_attached)
                    self.assertNotIn(dialog, app.screen_stack)
                finally:
                    release.set()
                await asyncio.wait_for(delivered.wait(), 10)
                await popped
            load.assert_not_called()

    async def test_queued_reviewer_selection_checks_the_current_filter_before_rebuild(self):
        app = StyledApp()
        delivered = []
        async with app.run_test() as pilot:
            picker = ReviewerPicker(MODELS, 'alpha/one')
            await app.push_screen(picker, delivered.append)
            await pilot.pause()
            results = picker.query_one(OptionList)
            picker.post_message(OptionList.OptionSelected(results, results.get_option_at_index(0), 0))
            picker.query_one(Input).value = 'no matching model'
            await pilot.pause()
            self.assertIs(app.screen, picker)
            self.assertEqual(delivered, [])
            self.assertTrue(picker.query_one('#review-use', Button).disabled)

    async def test_queued_save_cannot_combine_a_new_provider_with_the_previous_model(self):
        app = StyledApp()
        saved = []
        dialog = search_dialog('endpoint', CUSTOM)
        with patch.object(embedding_models, 'catalogue', return_value=['new-model']):
            async with app.run_test() as pilot:
                await app.push_screen(dialog, saved.append)
                dialog.query_one('#embedding-url', Input).value = 'https://example.test/v1'
                dialog.query_one('#embedding-model', Input).value = 'custom-model'
                await pilot.pause()
                dialog.query_one('#save-document-search', Button).press()
                dialog.query_one('#embedding-provider', Select).value = 'example'
                await pilot.pause()
                await app.workers.wait_for_complete()
                self.assertIs(app.screen, dialog)
                self.assertEqual(saved, [])
                self.assertTrue(dialog.query_one('#save-document-search', Button).disabled)
                dialog.query_one('#embedding-catalogue', Select).value = 'new-model'
                await pilot.pause()
                dialog.query_one('#save-document-search', Button).press()
                await pilot.pause()
                self.assertEqual(saved[0]['knowledge_embedding_model'], 'new-model')
                self.assertEqual(saved[0]['knowledge_embedding_provider'], 'example')

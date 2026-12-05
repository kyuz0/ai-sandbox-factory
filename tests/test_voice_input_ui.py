"""Speech discovery owns its async results and preserves entered model IDs."""
import asyncio
from threading import Event
import unittest
from unittest.mock import patch
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from ai_sandbox_factory.sandbox_tui import Cockpit
from textual.widgets import Input, Select, Static
from ai_sandbox_factory import voice_input
from ai_sandbox_factory.voice_input_ui import VoiceInputFields


class VoiceApp(App):
    CSS = Cockpit.CSS

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield VoiceInputFields(voice_input.settings({'voice_input_port': '8081'}))


async def wait_until(pilot, predicate):
    async with asyncio.timeout(12):
        while not predicate():
            await pilot.pause(.02)


class VoiceUI(unittest.IsolatedAsyncioTestCase):
    async def test_edit_port_then_find_and_select_without_changing_chat_settings(self):
        app = VoiceApp()
        with patch.object(voice_input, 'catalogue', return_value=['speech-one', 'speech-two']) as catalogue:
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                app.query_one('#voice-port', Input).value = '9001'
                await pilot.pause()
                await pilot.click('#voice-discover')
                await wait_until(pilot, lambda: app.query_one('#voice-catalogue').display)
                picker = app.query_one('#voice-catalogue', Select)
                picker.value = 'speech-two'
                await pilot.pause()
                self.assertEqual(app.query_one('#voice-model', Input).value, 'speech-two')
                self.assertEqual(catalogue.call_args.kwargs['port'], '9001')
                fields = app.query_one(VoiceInputFields).collect()
                self.assertEqual(fields['voice_input_model'], 'speech-two')
                self.assertFalse(app.query_one('#voice-custom').display)
                self.assertTrue(app.query_one('#voice-local').display)

    async def test_queued_changes_from_old_values_cannot_invalidate_current_discovery(self):
        app = VoiceApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            fields = app.query_one(VoiceInputFields)
            source = app.query_one('#voice-source', Select)
            port = app.query_one('#voice-port', Input)
            fields._catalogue_owner = current = object()
            fields.source_changed(Select.Changed(source, 'openrouter'))
            fields.endpoint_changed(Input.Changed(port, '9002'))
            self.assertIs(fields._catalogue_owner, current)
            fields.source_changed(Select.Changed(source, source.value))
            self.assertIsNone(fields._catalogue_owner)

    async def test_required_controls_are_readable_in_the_production_styles_at_80_by_24(self):
        app = VoiceApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            checked = set()
            for identifier in ('voice-source', 'voice-port', 'voice-discover', 'voice-model', 'voice-language'):
                control = app.query_one('#' + identifier)
                control.scroll_visible(animate=False)
                await pilot.pause()
                self.assertGreater(control.region.width, 15, identifier)
                self.assertGreaterEqual(control.region.height, 1, identifier)
                self.assertTrue(control.region.overlaps(app.screen.region), identifier)
                checked.add(identifier)
            self.assertEqual(len(checked), 5)

    async def test_old_result_after_source_change_or_removal_is_discarded_and_live_error_can_retry(self):
        for remove in (False, True):
            entered, release, finished = Event(), Event(), Event()
            def delayed(*args, **kwargs):
                entered.set(); release.wait(); finished.set(); return ['obsolete']
            app = VoiceApp()
            with self.subTest(remove=remove), patch.object(voice_input, 'catalogue', side_effect=delayed):
                async with app.run_test(size=(80, 24)) as pilot:
                    await pilot.pause()
                    await pilot.click('#voice-discover')
                    await wait_until(pilot, entered.is_set)
                    fields = app.query_one(VoiceInputFields)
                    if remove:
                        await fields.remove()
                    else:
                        app.query_one('#voice-source', Select).value = 'openrouter'
                        await pilot.pause()
                    release.set()
                    await wait_until(pilot, finished.is_set)
                    await fields.workers.wait_for_complete()
                    if not remove:
                        self.assertFalse(app.query_one('#voice-catalogue').display)
                        self.assertFalse(app.query_one('#voice-discover').disabled)
                        self.assertEqual(str(app.query_one('#voice-discovery-status', Static).content), '')
        app = VoiceApp()
        with patch.object(voice_input, 'catalogue', side_effect=[ValueError('Speech catalogue HTTP 503: service restarting. Retry.'), ['recovered']]):
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                app.query_one('#voice-model', Input).value = 'typed-model'
                await pilot.click('#voice-discover')
                await wait_until(pilot, lambda: not app.query_one('#voice-discover').disabled)
                self.assertIn('HTTP 503', str(app.query_one('#voice-discovery-status', Static).content))
                self.assertEqual(app.query_one('#voice-model', Input).value, 'typed-model')
                await wait_until(pilot, lambda: not app.query_one('#voice-discover').has_class('-active'))
                await pilot.click('#voice-discover')
                await wait_until(pilot, lambda: app.query_one('#voice-catalogue').display)
                self.assertEqual(app.query_one('#voice-model', Input).value, 'typed-model')

"""Editor selection, private connection settings and terminal layout."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Button, Collapsible, Footer, Input, OptionList, Select, Static
from ai_sandbox_factory import editor_settings, operations, operation_locks
from ai_sandbox_factory.editor_ui import EditorFields, EditorScreen, OpenWith
from ai_sandbox_factory.sandbox_tui import Cockpit
from ai_sandbox_factory.sandbox_jobs_ui import JobDetails
from ai_sandbox_factory.tui_widgets import Checkbox
from test_tui import FakeService
from tui_geometry import settle_scroll


class EditorUI(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / 'demo'
        self.state.mkdir()
        (self.state / 'config.json').write_text(json.dumps({'name': 'demo', 'engine': 'podman', 'workspace': str(self.root)}))
        locks = self.root / 'locks'
        locks.mkdir()
        private_locks = patch.object(operation_locks, 'private_runtime_dir', return_value=locks)
        private_locks.start()
        self.addCleanup(private_locks.stop)
        for name in ('available_update',):
            mock = patch('ai_sandbox_factory.updates.' + name, return_value=None)
            mock.start(); self.addCleanup(mock.stop)
        self.app = Cockpit(self.root, FakeService([]))
        self.app.service.save_editor = operations.Service(self.root).save_editor

    async def ready(self, pilot):
        await pilot.pause()
        await self.app.workers.wait_for_complete()
        await pilot.pause()

    async def test_mobile_stays_with_hermes_when_switching_clients(self):
        (self.state / 'config.json').write_text(json.dumps({'primary_agent': 'hermes', 'engine': 'podman'}))
        for size in ((80, 24), (120, 40)):
            self.app = Cockpit(self.root, FakeService([]))
            async with self.app.run_test(size=size) as pilot:
                await self.ready(pilot)
                await self.app.push_screen(EditorScreen('demo'))
                await pilot.pause()
                screen = self.app.screen
                fields = screen.query_one(EditorFields)
                mobile = fields.query_one('#editor-mobile', Collapsible)
                self.assertTrue(mobile.collapsed)
                mobile.collapsed = False
                await settle_scroll(pilot, mobile, screen.query_one('.form'))
                enabled = fields.query_one('#editor-mobile-enabled', Checkbox)
                self.assertFalse(enabled.value)
                enabled.focus()
                await pilot.press('space')
                port = fields.query_one('#editor-mobile-port', Input)
                await settle_scroll(pilot, mobile, screen.query_one('.form'))
                self.assertEqual(port.value, '9120')
                port.value = '9121'
                fields.query_one('#editor-mode', Select).value = 'pi'
                await pilot.pause()
                port.scroll_visible(animate=False, immediate=True)
                await pilot.pause()
                self.assertTrue(port.region.height and port.region.right <= mobile.content_region.right)
                self.assertLess(port.region.bottom, screen.query_one('.wizard-actions').region.y)
                mobile.collapsed = True
                self.assertTrue(fields.collect()['hermes_mobile'])
                self.assertEqual(fields.collect()['hermes_mobile_port'], '9121')
                self.assertEqual(fields.collect()['mode'], 'pi')
                port.value = '99999'
                enabled.value = False
                self.assertFalse(fields.collect()['hermes_mobile'])
                self.assertEqual(fields.collect()['hermes_mobile_port'], '9120')

    async def test_default_connection_password_and_layout(self):
        for size in ((80, 24), (120, 40)):
            self.app = Cockpit(self.root, FakeService([]))
            async with self.app.run_test(size=size) as pilot:
                await self.ready(pilot)
                await self.app.push_screen(EditorScreen('demo'))
                await pilot.pause()
                screen = self.app.screen
                fields = screen.query_one(EditorFields)
                self.assertEqual(fields.collect(), editor_settings.DEFAULTS)
                uploads = screen.query_one('#editor-uploads', Checkbox)
                self.assertFalse(uploads.value)
                uploads.value = True
                self.assertTrue(fields.collect()['allow_uploads'])
                screen.query_one('#editor-connection', Collapsible).collapsed = False
                screen.query_one('#editor-auth', Checkbox).value = True
                await settle_scroll(pilot, screen.query_one('#editor-connection'), screen.query_one('.form'))
                screen.query_one('#editor-password').scroll_visible(animate=False, immediate=True)
                await pilot.pause()
                password = screen.query_one('#editor-password', Input)
                generate = screen.query_one('#editor-generate', Button)
                self.assertEqual(password.region.height, 1)
                self.assertEqual(generate.region.height, password.region.height)
                self.assertEqual(generate.region.y, password.region.y)
                await pilot.click('#editor-generate')
                await pilot.pause()
                self.assertGreaterEqual(len(password.value), 24)
                self.assertFalse(password.password)
                self.assertLess(generate.region.right, screen.query_one('#editor-connection').content_region.right)
                self.assertTrue(fields.collect()['password_hash'].startswith('$argon2id$'))
                save = screen.query_one('#editor-save')
                actions = screen.query_one('.wizard-actions')
                self.assertEqual(save.region.right, actions.content_region.right)
                self.assertLess(save.region.bottom, screen.query_one(Footer).region.y)
                self.app.save_screenshot(filename=f'editor-settings-{size[0]}.svg', path='/tmp')
                await pilot.press('escape')
                self.assertFalse((self.state / 'editor.json').exists())

    async def test_invalid_port_feedback_visible_above_save(self):
        async with self.app.run_test(size=(80, 24)) as pilot:
            await self.ready(pilot)
            await self.app.push_screen(EditorScreen('demo'))
            screen = self.app.screen
            screen.query_one('#editor-connection', Collapsible).collapsed = False
            screen.query_one('#editor-port', Input).value = 'invalid'
            await settle_scroll(pilot, screen.query_one('#editor-connection'), screen.query_one('.form'))
            await pilot.click('#editor-save')
            await pilot.pause()
            feedback = screen.query_one('#editor-port-error')
            self.assertIn('Enter a port', str(feedback.render()))
            self.assertEqual(screen.focused.id, 'editor-port')
            self.assertGreaterEqual(feedback.region.y, screen.query_one('.form').content_region.y)
            self.assertLessEqual(feedback.region.bottom, screen.query_one('.wizard-actions').region.y)
            screen.query_one('#editor-port', Input).value = '8443'
            await pilot.pause()
            self.assertFalse(screen.query_one('#editor-port', Input).has_class('-invalid'))
            self.assertEqual(str(feedback.render()), '')
            self.assertFalse(feedback.display)

    async def test_password_is_visible_when_reached_by_keyboard(self):
        async with self.app.run_test(size=(80, 24)) as pilot:
            await self.ready(pilot)
            await self.app.push_screen(EditorScreen('demo'))
            screen = self.app.screen
            screen.query_one('#editor-connection', Collapsible).collapsed = False
            screen.query_one('#editor-auth', Checkbox).value = True
            await settle_scroll(pilot, screen.query_one('#editor-connection'), screen.query_one('.form'))
            screen.query_one('#editor-auth', Checkbox).focus()
            await pilot.press('tab')
            await pilot.wait_for_scheduled_animations()
            password = screen.query_one('#editor-password', Input)
            self.assertIs(screen.focused, password)
            self.assertGreaterEqual(password.region.y, screen.query_one('.form').content_region.y)
            self.assertLessEqual(password.region.bottom, screen.query_one('.wizard-actions').region.y)

    async def test_restart_notice_requires_an_actual_change(self):
        with patch('ai_sandbox_factory.browser_editor.active', return_value=True):
            async with self.app.run_test(size=(80, 24)) as pilot:
                await self.ready(pilot)
                await self.app.push_screen(EditorScreen('demo'))
                await pilot.pause()
                notice = self.app.screen.query_one('#editor-restart-notice')
                uploads = self.app.screen.query_one('#editor-uploads', Checkbox)
                self.assertFalse(notice.display)
                uploads.value = True
                await pilot.pause()
                self.assertTrue(notice.display)
                uploads.value = False
                await pilot.pause()
                self.assertFalse(notice.display)

    async def test_save_without_recreating_and_password_stays_masked(self):
        async with self.app.run_test(size=(80, 24)) as pilot:
            await self.ready(pilot)
            await self.app.push_screen(EditorScreen('demo'))
            await pilot.pause()
            screen = self.app.screen
            screen.query_one('#editor-auth', Checkbox).value = True
            screen.query_one('#editor-password', Input).value = 'synthetic-password-only'
            with patch('ai_sandbox_factory.browser_editor.active', return_value=True), patch('ai_sandbox_factory.browser_editor.stop') as stop:
                await pilot.click('#editor-save')
                await self.ready(pilot)
                stop.assert_called_once_with(self.state)
            self.assertIsInstance(self.app.screen, JobDetails)
            self.assertEqual(self.app.screen.job.result, 'Complete')
            self.assertEqual(self.app.service.calls, [])
            value = editor_settings.load(self.state)
            await pilot.press('escape')
            await self.app.push_screen(EditorScreen('demo'))
            await pilot.pause()
            password = self.app.screen.query_one('#editor-password', Input)
            self.assertEqual(password.value, '')
            self.assertTrue(password.password)
            self.assertEqual(self.app.screen.query_one(EditorFields).collect(), value)
            with patch('ai_sandbox_factory.browser_editor.stop') as stop:
                await pilot.click('#editor-save'); await pilot.pause()
                stop.assert_not_called()

    async def test_stale_form_preserves_a_password_changed_from_the_cli(self):
        original = editor_settings.validate({'password_hash': editor_settings.password_hash('original-editor-password')})
        editor_settings.save(self.state, original)
        async with self.app.run_test(size=(80, 24)) as pilot:
            await self.ready(pilot)
            await self.app.push_screen(EditorScreen('demo'))
            await pilot.pause()
            rotated = editor_settings.password_hash('rotated-editor-password')
            editor_settings.save(self.state, {**original, 'password_hash': rotated})
            with patch('ai_sandbox_factory.browser_editor.stop') as stop:
                await pilot.click('#editor-save')
                await self.ready(pilot)
                stop.assert_not_called()
            self.assertEqual(editor_settings.load(self.state)['password_hash'], rotated)
            await self.app.push_screen(EditorScreen('demo'))
            await pilot.pause()
            second = editor_settings.password_hash('second-rotated-password')
            editor_settings.save(self.state, {**original, 'password_hash': second})
            self.app.screen.query_one('#editor-uploads', Checkbox).value = True
            with patch('ai_sandbox_factory.browser_editor.active', return_value=False):
                await pilot.click('#editor-save')
                await self.ready(pilot)
            saved = editor_settings.load(self.state)
            self.assertEqual(saved['password_hash'], second)
            self.assertTrue(saved['allow_uploads'])

    async def test_defaults_show_only_the_client_and_summary_updates(self):
        from ai_sandbox_factory.sandbox_tui import DEFAULT_SETTINGS, SettingsForm, preset
        import copy
        async with self.app.run_test(size=(80, 24)) as pilot:
            await self.ready(pilot)
            await self.app.push_screen(SettingsForm(preset('base', copy.deepcopy(DEFAULT_SETTINGS)), defaults=True))
            await pilot.pause()
            screen = self.app.screen
            self.assertFalse(screen.query('#editor-address, #editor-password, #editor-connection'))
            fields = screen.query_one(EditorFields)
            uploads = screen.query_one('#editor-uploads', Checkbox)
            uploads.value = True
            self.assertTrue(fields.collect()['allow_uploads'])
            self.assertFalse(screen.query('#frostpi-upload-fields, #frostpi-download-fields'))
            screen.query_one('#editor-mode', Select).value = 'browser'
            await pilot.pause()
            self.assertTrue(screen.query_one('#editor-upload-fields').display)
            self.assertTrue(uploads.value)
            uploads.value = False
            screen.query_one('#editor-mode', Select).value = 'pi'
            await pilot.pause()
            self.assertEqual(screen.query_one('#editor-section', Collapsible).title, 'Editor · Pi CLI')
            self.assertEqual(screen.query_one(EditorFields).collect(), {**editor_settings.DEFAULTS, 'mode': 'pi'})

    async def test_remote_validation_and_mode_selection(self):
        async with self.app.run_test(size=(80, 24)) as pilot:
            await self.ready(pilot)
            await self.app.push_screen(EditorScreen('demo'))
            await pilot.pause()
            screen = self.app.screen
            screen.query_one('#editor-address', Input).value = '192.0.2.1'
            await pilot.pause()
            self.assertTrue(screen.query_one('#editor-tls-fields').display)
            await pilot.click('#editor-save'); await pilot.pause()
            self.assertIn('password', str(screen.query_one('#editor-error', Static).render()))
            screen.query_one('#editor-address', Input).value = ''
            screen.query_one('#editor-mode', Select).value = 'pi'
            await pilot.pause()
            self.assertFalse(screen.query_one('#editor-connection').display)
            self.assertFalse(screen.query_one('#editor-upload-fields').display)
            self.assertEqual(screen.query_one(EditorFields).collect()['mode'], 'pi')
            await pilot.press('escape')
            result = []
            await self.app.push_screen(OpenWith(), result.append)
            await pilot.pause()
            menu = self.app.screen.query_one(OptionList)
            self.assertEqual([str(option.prompt) for option in menu.options], ['Browser editor', 'Pi CLI'])
            menu.highlighted = 1; menu.focus()
            await pilot.press('enter'); await pilot.pause()
            self.assertEqual(result, ['pi'])

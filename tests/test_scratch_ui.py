"""Scratch VM consent, draft, status and operation paths in the terminal."""
import asyncio
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from textual.containers import VerticalScroll
from textual.widgets import Button, Collapsible, Input, Select, Static

from ai_sandbox_factory import manager_scratch, operation_locks, sandbox, scratch, settings_controls
from ai_sandbox_factory.chat_history_ui import DeleteSandbox, delete_confirmation
from ai_sandbox_factory.sandbox_tui import Cockpit, Confirm, DEFAULT_SETTINGS, MoreActions, SettingsForm, preset
from ai_sandbox_factory.scratch_ui import ScratchEditor, ScratchFields, ScratchManager
from ai_sandbox_factory.settings_workspace_ui import Review, SettingsWorkspace
from ai_sandbox_factory.tui_widgets import Checkbox, Command, Feedback
from test_sandbox_jobs import wait_for
from test_settings_workspace_ui import descriptors
from test_tui import FakeService
from tui_geometry import check_checkbox_alignment, check_dropdown_layout, check_input_layout, settle_scroll


class ScratchTerminal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = asyncio.Runner()

    @classmethod
    def tearDownClass(cls):
        cls.runner.close()

    def _callTestMethod(self, method):
        self.runner.run(method())

    def setUp(self):
        self.enterContext(patch('ai_sandbox_factory.host_platform.require_scratch'))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.name = 'scratch-' + uuid4().hex[:12]
        self.record = dict(name=self.name, profile='base', engine='podman', dev='running', proxy='running',
                           workspace=temporary.name, config={'name': self.name, 'engine': 'podman'})
        self.state = self.root / self.name
        self.state.mkdir()
        (self.state / 'config.json').write_text(json.dumps(self.record['config']))
        self.enterContext(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.root / 'config'),
                                                  'SANDBOX_REGISTRY_DIR': str(self.root / 'registry')}))
        for target, kwargs in [
            ('ai_sandbox_factory.sandbox_tui.load_defaults', dict(side_effect=lambda: copy.deepcopy(DEFAULT_SETTINGS))),
            ('ai_sandbox_factory.updates.available_update', dict(return_value=None)),
            ('ai_sandbox_factory.settings_controls.describe', dict(side_effect=lambda *args: descriptors())),
        ]:
            module = patch(target, **kwargs)
            module.start()
            self.addCleanup(module.stop)
        self.app = Cockpit(self.root, FakeService([self.record]))

    async def press(self, pilot, selector, key='enter'):
        control = self.app.screen.query_one(selector)
        if isinstance(control, Button):
            await wait_for(pilot, lambda: not control.has_class('-active'))
        control.focus()
        control.scroll_visible(animate=False)
        await pilot.pause()
        self.assertIs(control, self.app.focused)
        await pilot.press(key)
        await pilot.pause()

    async def wait_for_review(self, pilot, manager):
        await wait_for(pilot, lambda: not manager.checking and (manager.plan or manager.query(Feedback)))
        self.assertIsNotNone(manager.plan, ' '.join(str(item.render()) for item in manager.query(Feedback)))

    async def expand(self, pilot, screen):
        section = screen.query_one('#scratch-vm', Collapsible)
        self.assertTrue(section.collapsed)
        enabled = screen.query_one('#scratch-enabled', Checkbox)
        self.assertEqual(section.title, 'Scratch VM · Ask each time' if enabled.value else 'Scratch VM · Off')
        await self.press(pilot, '#scratch-vm > CollapsibleTitle')
        await settle_scroll(pilot, section, screen.query_one(VerticalScroll))
        self.assertFalse(section.collapsed)
        if not enabled.value:
            self.assertFalse(screen.query_one('#scratch-allow').is_on_screen)
            await self.press(pilot, '#scratch-enabled', 'space')
            self.assertEqual(section.title, 'Scratch VM · Ask each time')

    def check_footer(self):
        screen = self.app.screen
        for button in screen.query('.dialog-actions Button'):
            if button.display:
                self.assertEqual(button.region.height, 1)
                self.assertGreaterEqual(button.region.y, screen.query_one(VerticalScroll).region.bottom)
                self.assertLessEqual(button.region.bottom, screen.region.bottom)
                self.assertIs(self.app.get_widget_at(*button.region.center)[0], button)

    async def test_creation_opt_in_is_a_draft_and_survives_back(self):
        async with self.app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            for agent in ('pi', 'hermes', 'codex'):
                draft = preset('base', copy.deepcopy(DEFAULT_SETTINGS))
                draft.update(name=self.name, primary_agent=agent, workspace=str(self.root), subagents=False)
                saved = []
                screen = SettingsForm(draft)
                await self.app.push_screen(screen, saved.append)
                await pilot.pause()
                self.assertNotIn('scratch_vm', screen.collect()[0])
                self.assertFalse(screen.query('#scratch-manage'))
                section = screen.query_one('#resources-section', Collapsible)
                self.assertIn(section, screen.query_one(ScratchFields).ancestors)
                section.collapsed = False
                await settle_scroll(pilot, section, screen.query_one(VerticalScroll))
                await self.expand(pilot, screen)
                check_checkbox_alignment(screen)
                switch = screen.query_one('#scratch-allow', Checkbox)
                help_text = switch.parent.query_one('.setting-help', Static)
                before = (str(switch.label), str(help_text.render()))
                await self.press(pilot, '#scratch-allow', 'space')
                self.assertEqual(before, (str(switch.label), str(help_text.render())))
                self.assertIn('Reset and delete', before[1])
                button = screen.query_one('#scratch-actions', Button)
                self.assertIn('Choose actions…', button.render_line(0).text)
                self.assertEqual(screen.collect()[0]['scratch_vm']['allow'], list(scratch.ACTIONS))
                await pilot.press('escape')
                await pilot.pause()
                self.assertEqual(saved[0]['scratch_vm']['allow'], list(scratch.ACTIONS))

    async def test_scratch_draft_settings_navigation_validation_and_review(self):
        self.record['config']['scratch_vm'] = scratch.normalize({})
        (self.state / 'config.json').write_text(json.dumps(self.record['config']))
        async with self.app.run_test(size=(80, 24)) as pilot:
            screen = SettingsWorkspace(self.name, initial='resources')
            await self.app.push_screen(screen)
            await wait_for(pilot, lambda: screen.current == 'resources' and not screen._render_owner)
            await self.expand(pilot, screen)
            await self.press(pilot, '#scratch-actions')
            self.assertIsInstance(self.app.screen, ScratchEditor)
            self.check_footer()
            await self.press(pilot, '#scratch-all')
            self.assertTrue(all(box.value for box in self.app.screen.query(Checkbox)))
            await self.press(pilot, '#scratch-none')
            self.assertFalse(any(box.value for box in self.app.screen.query(Checkbox)))
            await self.press(pilot, '#grant-start', 'right')
            self.assertEqual(str(self.app.screen.query_one('#grant-start').parent.query_one('.scratch-verdict').render()), 'Allow')
            await self.press(pilot, '#scratch-done')
            self.assertIs(screen, self.app.screen)
            self.assertEqual(self.app.focused.id, 'scratch-actions')
            self.assertEqual(screen.model.forms()[0]['values']['scratch_vm']['allow'], ['start'])
            self.assertTrue(screen.query_one('#scratch-manage').disabled)
            self.assertIn('Save', str(screen.query_one('#scratch-saved', Static).render()))
            await self.press(pilot, '#scratch-allow', 'space')
            self.assertFalse(screen.model.forms())
            self.assertFalse(screen.query_one('#scratch-manage').disabled)
            await self.press(pilot, '#scratch-allow', 'space')
            self.assertEqual(screen.model.forms()[0]['values']['scratch_vm']['allow'], ['start'])
            await self.press(pilot, '#scratch-limits')
            editor = self.app.screen
            for width, height in ((120, 40), (220, 50), (80, 24)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                self.check_footer()
                self.assertEqual(check_input_layout(editor), ['cpus', 'memory_gib', 'disk_gib'])
                inputs = list(editor.query(Input))
                for first, second in zip(inputs, inputs[1:]):
                    self.assertEqual(second.parent.region.y - first.region.bottom, 1)
            editor.query_one('#cpus', Input).value = '0'
            for _ in range(2):
                await self.press(pilot, '#scratch-done')
                self.assertEqual(self.app.focused.id, 'cpus')
                self.assertTrue(editor.query_one(Feedback).display)
                self.check_footer()
            editor.query_one('#cpus', Input).value = '3'
            await self.press(pilot, '#scratch-done')
            await self.press(pilot, '#scratch-network')
            editor = self.app.screen
            check_dropdown_layout(editor)
            await self.press(pilot, '#auto-network')
            self.assertTrue(editor.query_one('#confirm-box').content_region.contains_region(
                editor.query_one('#auto-network SelectOverlay').region))
            await pilot.press('escape')
            editor.query_one('#internet', Select).value = False
            editor.query_one('#auto-network', Select).value = True
            ports = editor.query_one('#ports', Input)
            ports.value = '3000, 0'
            await self.press(pilot, '#scratch-done')
            self.assertIs(self.app.focused, ports)
            self.check_footer()
            ports.value = '4567, 3000'
            await self.press(pilot, '#scratch-done')
            await self.press(pilot, '#scratch-network')
            self.app.screen.query_one('#ports', Input).value = ''
            await pilot.press('escape')
            await pilot.pause()
            self.assertIs(self.app.screen, screen)
            self.assertEqual(self.app.focused.id, 'scratch-network')
            await screen.show_section('directory')
            await screen.show_section('resources')
            await pilot.pause()
            expected = dict(scratch.normalize({}), allow=['start'], cpus=3, internet=False,
                            auto_network=True, ports=[3000, 4567])
            self.assertEqual(screen.query_one(ScratchFields).policy, expected)
            self.assertEqual(screen.model.forms(), [{'section': 'resources', 'values': {'scratch_vm': expected}}])
            operation = settings_controls.prepare(self.record['config'], self.state, 'resources', {'scratch_vm': expected})
            self.assertEqual(operation['changes'], {'scratch_vm': expected})
            review = Review(screen, {'groups': [{'label': operation['title'], 'changes': operation['summary']}],
                                     'runtime_effect': 'update', 'notes': []})
            await self.app.push_screen(review)
            await pilot.pause()
            self.assertIn('3000', str(review.query_one('Details').render()))
            self.assertTrue(review.query_one('#review-apply').region.height)
            await pilot.press('escape')
            await self.press(pilot, '#settings-discard')
            self.assertFalse(screen.model.forms())

    async def test_dashboard_scratch_list_filter_and_manage(self):
        policy = scratch.normalize({})
        status = dict(state='running', revision='one', policy=policy, error='', ready=True, dispatcher=False,
                      internet=True, ports=[], size=policy)
        with patch.object(scratch, 'status', return_value=status), patch.object(
                scratch, 'inventory', return_value=[dict(name=self.name, **status)]):
            async with self.app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                await self.press(pilot, '#scratch-list')
                await wait_for(pilot, lambda: bool(self.app.screen.query('#vm-filter')))
                search = self.app.screen.query_one('#vm-filter', Input)
                button = self.app.screen.query_one('#vm-manage')
                await wait_for(pilot, lambda: not button.disabled)
                search.value = 'unrelated'
                await wait_for(pilot, lambda: button.disabled)
                search.value = self.name
                await wait_for(pilot, lambda: not button.disabled)
                await self.press(pilot, '#vm-manage')
                await wait_for(pilot, lambda: isinstance(self.app.screen, ScratchManager)
                               and bool(self.app.screen.query('#scratch-ssh')))
                self.assertEqual(self.app.screen.sandbox_name, self.name)

    async def test_actions_review_destructive_choice_and_stale_status(self):
        self.assertNotIn('scratch-vm', dict(MoreActions(self.record).actions).values())
        self.record['config']['scratch_vm'] = policy = scratch.normalize({})
        self.assertIn('scratch-vm', dict(MoreActions(self.record).actions).values())
        status = dict(state='running', revision='one', policy=policy, error='', ready=True, dispatcher=False,
                      internet=True, ports=[], size=policy)
        with patch.object(scratch, 'status', side_effect=lambda state: status.copy()), patch.object(scratch, 'apply') as apply:
            async with self.app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                self.app.perform('scratch-vm', record=self.record)
                await wait_for(pilot, lambda: isinstance(self.app.screen, ScratchManager)
                               and bool(self.app.screen.query('#scratch-stop')))
                manager = self.app.screen
                self.assertEqual(str(manager.query_one(Command).render()), 'ssh scratch')
                await self.press(pilot, '#scratch-delete')
                await self.wait_for_review(pilot, manager)
                self.assertIn('erase', ' '.join(manager.plan['summary']))
                self.assertEqual(self.app.focused.id, 'scratch-close')
                self.check_footer()
                await pilot.press('escape')
                await wait_for(pilot, lambda: not manager.checking and manager.plan is None)
                apply.assert_not_called()
                status['revision'] = 'two'
                await self.press(pilot, '#scratch-reset')
                await wait_for(pilot, lambda: bool(manager.query(Feedback)))
                self.assertIn('changed', str(manager.query_one(Feedback).render()))
                apply.assert_not_called()
                await self.press(pilot, '#scratch-refresh')
                await wait_for(pilot, lambda: not manager.checking)
                await self.press(pilot, '#scratch-stop')
                await self.wait_for_review(pilot, manager)
                plan = manager.plan
                apply.return_value = dict(status, state='stopped')
                await self.press(pilot, '#scratch-apply')
                await wait_for(pilot, lambda: apply.called)
                apply.assert_called_once_with(self.state, plan)
                self.assertEqual(plan['revision'], 'two')

    async def test_unprovisioned_management_recovery_network_and_resize(self):
        policy = scratch.policy({'scratch_vm': {'ports': [3000]}})
        self.record['config']['scratch_vm'] = policy
        (self.state / 'config.json').write_text(json.dumps(self.record['config']))
        status = dict(state='absent', revision='one', policy=policy, error='', ready=False, dispatcher=False,
                      internet=False, ports=[], size=policy)
        with patch.object(scratch, 'status', side_effect=lambda state: status.copy()), \
                patch.object(scratch, 'apply') as apply, patch('ai_sandbox_factory.scratch_policy.admit') as admit:
            async with self.app.run_test(size=(80, 24)) as pilot:
                screen = SettingsWorkspace(self.name, initial='resources')
                await self.app.push_screen(screen)
                await wait_for(pilot, lambda: screen.current == 'resources' and not screen._render_owner)
                await self.expand(pilot, screen)
                await self.press(pilot, '#scratch-manage')
                manager = self.app.screen
                await wait_for(pilot, lambda: bool(manager.query('#scratch-create')))
                await self.press(pilot, '#scratch-create')
                await self.wait_for_review(pilot, manager)
                self.assertEqual(manager.plan['action'], 'create')
                status.update(state='uncertain', error='Check the interrupted operation.')
                await pilot.press('escape')
                await wait_for(pilot, lambda: bool(manager.query('#scratch-recover')))
                self.assertFalse(manager.query('#scratch-delete'))
                await self.press(pilot, '#scratch-recover')
                await self.wait_for_review(pilot, manager)
                self.assertEqual(manager.plan['action'], 'recover')
                status.update(state='stopped', error='')
                await pilot.press('escape')
                await wait_for(pilot, lambda: bool(manager.query('#scratch-resize')))
                await self.press(pilot, '#scratch-resize')
                disk = self.app.screen.query_one('#disk_gib', Input)
                disk.value = str(policy['disk_gib'] - 1)
                await self.press(pilot, '#scratch-done')
                self.assertIs(disk, self.app.focused)
                disk.value = str(policy['disk_gib'] + 1)
                admit.side_effect = ValueError('Insufficient disk space.')
                await self.press(pilot, '#scratch-done')
                await wait_for(pilot, lambda: not manager.checking and manager.query(Feedback))
                self.assertIs(self.app.focused, manager.query_one(Feedback))
                self.assertIn('disk space', str(self.app.focused.render()))
                await self.press(pilot, '#scratch-refresh')
                await wait_for(pilot, lambda: not manager.checking)
                await self.press(pilot, '#scratch-resize')
                self.assertEqual(self.app.screen.query_one('#disk_gib', Input).value, str(policy['disk_gib'] + 1))
                admit.side_effect = None
                await self.press(pilot, '#scratch-done')
                await self.wait_for_review(pilot, manager)
                self.assertEqual(manager.plan['params']['disk_gib'], policy['disk_gib'] + 1)
                await pilot.press('escape')
                await wait_for(pilot, lambda: bool(manager.query('#scratch-connections')))
                await self.press(pilot, '#scratch-connections')
                self.app.screen.query_one('#internet', Select).value = True
                ports = self.app.screen.query_one('#ports', Input)
                ports.value = '4000'
                await self.press(pilot, '#scratch-done')
                self.assertIs(ports, self.app.focused)
                self.check_footer()
                ports.value = '3000'
                await self.press(pilot, '#scratch-done')
                await self.wait_for_review(pilot, manager)
                self.assertEqual(manager.plan['params'], dict(internet=True, ports=[3000]))
                apply.assert_not_called()
                self.assertFalse(screen.model.forms())

    async def test_stop_and_delete_warn_about_the_owned_guest(self):
        with patch.object(scratch, 'present', return_value=True):
            async with self.app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                for action, expected in [('stop', Confirm), ('delete', DeleteSandbox)]:
                    self.app.perform(action, record=self.record)
                    await wait_for(pilot, lambda: isinstance(self.app.screen, expected) and self.app.screen.is_mounted)
                    if action == 'delete':
                        await wait_for(pilot, lambda: not self.app.screen.query_one('#yes').disabled)
                    self.assertIn('scratch VM', ' '.join(str(row.render()) for row in self.app.screen.query(Static)))
                    self.assertEqual(self.app.focused.id, 'cancel')
                    await pilot.press('escape')
                self.assertFalse(self.app.service.calls)

    async def test_parent_delete_sends_the_reviewed_revision_and_blocks_unreadable_state(self):
        reviewed = 'a' * 64
        with patch.object(scratch, 'present', return_value=True), patch.object(manager_scratch, 'parent_revision') as read:
            async with self.app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                read.side_effect = ValueError('Unreadable record.')
                self.app.perform('delete', record=self.record)
                await wait_for(pilot, lambda: isinstance(self.app.screen, DeleteSandbox)
                               and self.app.screen.is_mounted and 'Cannot verify' in str(
                                   self.app.screen.query_one('#delete-vm', Static).render()))
                self.assertIn('Unreadable record.', str(self.app.screen.query_one('#delete-vm', Static).render()))
                self.assertTrue(self.app.screen.query_one('#yes').disabled)
                await pilot.press('escape')
                self.assertFalse(self.app.service.calls)
                read.side_effect = None
                read.return_value = reviewed
                delete_confirmation(self.app, self.name, 'pi', message='Saved chat history.')
                await wait_for(pilot, lambda: isinstance(self.app.screen, DeleteSandbox)
                               and self.app.screen.is_mounted and not self.app.screen.query_one('#yes').disabled)
                self.assertIn('permanently deletes the scratch VM', str(self.app.screen.query_one('#delete-vm', Static).render()))
                read.return_value = 'b' * 64
                await self.press(pilot, '#yes')
                await wait_for(pilot, lambda: bool(self.app.service.calls))
                self.assertEqual(self.app.service.calls, [['delete', self.name, '--scratch-revision', reviewed]])

    async def test_cli_delete_checks_vm_under_lifecycle_lock_and_keeps_bare_delete(self):
        command = ['factory', '--state-dir', str(self.root), 'delete', self.name]
        for reviewed, current, reject in [('absent', 'a', True), ('a', 'b', True), ('a', None, True),
                                           ('a', 'a', False), ('absent', None, False), (None, 'b', False)]:
            def observed(state):
                self.assertEqual(state, self.state)
                self.assertTrue(operation_locks.in_use(self.name))
                return current

            preserve = reviewed == 'a'
            args = command + (['--scratch-revision', reviewed] if reviewed else [])
            if preserve:
                args.append('--preserve-activity')
            with self.subTest(reviewed=reviewed, current=current), patch('sys.argv', args), \
                    patch.object(manager_scratch, 'parent_revision', side_effect=observed) as check, \
                    patch.object(sandbox, 'delete') as delete:
                if reject:
                    with self.assertRaisesRegex(ValueError, 'scratch VM changed'):
                        sandbox.main()
                    delete.assert_not_called()
                else:
                    sandbox.main()
                    delete.assert_called_once_with(self.record['config'], self.state, preserve_activity=preserve)
                self.assertEqual(check.call_count, int(reviewed is not None))

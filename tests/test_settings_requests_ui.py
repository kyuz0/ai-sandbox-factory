"""Request review layout, exact decisions and in-flight screen ownership."""
import asyncio
import copy
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button, Static
from ai_sandbox_factory import settings_requests
from ai_sandbox_factory.operations import sandbox_alerts
from ai_sandbox_factory.sandbox_tui import Cockpit, SandboxAlerts, SettingsMenu
from ai_sandbox_factory.settings_requests_ui import SettingsRequest
from test_sandbox_jobs import wait_for
from test_tui import FakeService

REQUEST_ID = 'a' * 32
REVIEW_ID = 'b' * 64


class Manager:
    def __init__(self):
        self.current = settings_requests.presentation({'id': REQUEST_ID, 'state': 'pending',
            'request': {'intent': {'type': 'add_destinations', 'destinations': [{'host': 'docs.python.org', 'port': 443}]},
                        'reason': 'Read the API documentation needed for this task.'}})
        self.reviewed = {'id': REQUEST_ID, 'review_id': REVIEW_ID, 'ready': True,
            'summary': ['Allow docs.python.org:443'], 'notes': ['Updates the network gateway rules. The main agent sandbox stays running.'],
            'reason': self.current['request']['reason'], 'approve_label': 'Approve changes'}
        self.calls = []

    def show(self, name, request_id=None):
        return copy.deepcopy(self.current)

    def review(self, name, request_id):
        return copy.deepcopy(self.reviewed)

    def approve(self, name, review_id):
        self.calls.append(('approve', name, review_id))
        self.current = settings_requests.presentation({**self.current, 'state': 'applying'})
        return {'id': REQUEST_ID, 'state': 'applying'}

    def reject(self, name, request_id):
        self.calls.append(('reject', name, request_id))
        self.current = settings_requests.presentation({**self.current, 'state': 'rejected'})
        return {'id': REQUEST_ID, 'state': 'rejected'}


def record():
    return {'name': 'example', 'config': {'primary_agent': 'pi', 'engine': 'podman'},
            'settings_request': {'state': 'pending', 'id': REQUEST_ID, 'attention': True,
                                 'label': 'Allowed destinations', 'status_label': 'Awaiting review'}}


class RequestUI(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.root / 'config'),
                                                  'SANDBOX_REGISTRY_DIR': str(self.root / 'registry')}))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))

    async def page(self, app, manager, pilot):
        screen = SettingsRequest(record(), manager=manager)
        await app.push_screen(screen)
        await wait_for(pilot, lambda: screen.review is not None)
        await wait_for(pilot, lambda: screen.region.width > 0 and screen.query_one('#request-back', Button).region.height == 1)
        return screen

    async def test_combined_review_keeps_headings_members_and_one_approval_at_80_columns(self):
        manager = Manager()
        request = {'version': 2, 'changes': [
            {'type': 'add_destinations', 'destinations': [{'host': 'docs.example', 'port': 443}]},
            {'type': 'set_web_search_enabled', 'enabled': True},
            {'type': 'install_system_packages', 'packages': ['jq', 'poppler-utils']}],
            'reason': 'Read documentation and extract report data.'}
        manager.current = settings_requests.presentation({**manager.current, 'request': request})
        manager.reviewed.update(summary=manager.current['summary'], groups=manager.current['groups'])
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test(size=(80, 24)) as pilot:
            screen = await self.page(app, manager, pilot)
            blocks = list(screen.query_one('#request-changes').query('.request-group'))
            self.assertEqual(len(blocks), 3)
            self.assertIn('Allowed destinations', str(blocks[0].children[0].render()))
            self.assertIn('Web Search', str(blocks[1].children[0].render()))
            self.assertIn('Install system packages', str(blocks[2].children[0].render()))
            self.assertIn('poppler-utils', '\n'.join(str(child.render()) for child in blocks[2].query(Static)))
            self.assertTrue(screen.query_one('#request-approve', Button).visible)
            self.assertEqual(str(screen.query_one('#request-approve', Button).label), 'Approve changes')

    async def test_scratch_reset_review_identifies_disk_loss_before_approval(self):
        from ai_sandbox_factory import scratch
        manager = Manager()
        request = {'version': 2, 'changes': [{'type': 'scratch_vm', 'action': 'reset', 'revision': 'a' * 64}],
                   'reason': '[bold]Reset[/bold] the guest after the experiment.'}
        manager.current = settings_requests.presentation({**manager.current, 'request': request})
        self.enterContext(patch('ai_sandbox_factory.host_platform.require_scratch'))
        policy = scratch.normalize({})
        status = dict(state='stopped', revision='a' * 64, policy=policy, size=policy, internet=False, ports=[])
        state = self.root / 'example'
        state.mkdir()
        (state / 'config.json').write_text('{"name": "example", "engine": "podman"}')
        with patch.object(scratch, 'status', return_value=status):
            notes = scratch.plan(state, 'reset')['summary']
        manager.reviewed.update(summary=manager.current['summary'], groups=manager.current['groups'],
                                notes=notes, reason=request['reason'])
        app = Cockpit(self.root, FakeService([]))
        async with app.run_test(size=(80, 24)) as pilot:
            screen = await self.page(app, manager, pilot)
            self.assertEqual(app.focused.id, 'request-back')
            self.assertIn('Reset this sandbox’s scratch VM', ' '.join(
                str(w.render()) for w in screen.query_one('#request-changes').query(Static)))
            self.assertIn('erase', ' '.join(str(w.render()) for w in screen.query_one('#request-effects').query(Static)))
            self.assertIn(request['reason'], str(screen.query_one('#request-reason').render()))
            await pilot.press('escape')
            self.assertFalse(manager.calls)

    async def test_package_review_keeps_names_effects_and_approval_visible_at_small_size(self):
        from ai_sandbox_factory.system_packages import INSTALL_NOTES, REQUEST_NOTES
        manager=Manager()
        manager.current['request']['intent']={'type':'install_system_packages','packages':['jq','poppler-utils']}
        manager.current=settings_requests.presentation(manager.current)
        manager.reviewed.update(summary=manager.current['summary'],notes=list(REQUEST_NOTES),information=list(INSTALL_NOTES),approve_label='Approve installation')
        app=Cockpit(self.root,FakeService([]))
        async with app.run_test(size=(80,24)) as pilot:
            screen=await self.page(app,manager,pilot)
            await pilot.pause()
            self.assertEqual(str(screen.query_one('#request-approve',Button).label),'Approve installation')
            await wait_for(pilot,lambda:screen.query_one('#request-approve',Button).content_region.width>=len('Approve installation'))
            self.assertGreaterEqual(screen.query_one('#request-approve',Button).content_region.width,len('Approve installation'))
            text='\n'.join(str(widget.render()) for widget in screen.query_one('#request-changes').query(Static))
            self.assertIn('jq',text)
            self.assertIn('poppler-utils',text)
            self.assertNotIn('Install ',text)
            effects='\n'.join(str(widget.render()) for widget in screen.query_one('#request-effects').query(Static))
            self.assertIn('root inside this sandbox',effects)
            self.assertIn('failed install',effects)
            information=screen.query_one('#request-information')
            self.assertTrue(information.collapsed)
            information.collapsed=False
            await pilot.pause()
            self.assertIn('Edit the profile','\n'.join(str(widget.render()) for widget in information.query(Static)))
            manager.reviewed['information'] = [*INSTALL_NOTES, 'Current package review.']
            await screen.load().wait()
            self.assertIn('Current package review.', '\n'.join(str(widget.render()) for widget in information.query(Static)))
            self.assertFalse(information.collapsed)
            manager.current['id']='c'*32
            manager.reviewed['id']='c'*32
            await screen.load().wait()
            self.assertEqual(screen.current['id'],'c'*32)
            self.assertTrue(information.collapsed)
            self.assertEqual(screen.review['review_id'],REVIEW_ID)
            approve=screen.query_one('#request-approve',Button)
            # The worker publishes its review before Textual lays out the new label.
            await wait_for(pilot,lambda:approve.content_region.width>=len(str(approve.label)))
            self.assertTrue(approve.visible)
            self.assertGreater(approve.region.width,0)
            self.assertGreaterEqual(approve.content_region.width,len(str(approve.label)))
            self.assertLessEqual(approve.region.bottom,24)
            self.assertEqual(manager.calls,[])
            await pilot.click('#request-approve')
            await wait_for(pilot,lambda:bool(manager.calls))
            self.assertEqual(manager.calls,[('approve','example',REVIEW_ID)])

    async def test_review_has_trusted_effects_plain_reason_visible_actions_and_safe_initial_focus(self):
        for size in ((80,24), (120,40), (220,50)):
            with self.subTest(size=size):
                app = Cockpit(self.root, FakeService([]))
                manager = Manager()
                manager.reviewed['reason'] = '[bold]literal reason[/bold] <script>no()</script>'
                async with app.run_test(size=size) as pilot:
                    screen = await self.page(app, manager, pilot)
                    self.assertIs(screen.loading, False, 'Request bookkeeping must not activate Textual’s loading overlay')
                    self.assertEqual(app.focused.id, 'request-back')
                    text = '\n'.join(str(node.render()) for node in screen.query(Static))
                    self.assertIn('docs.python.org:443', text)
                    self.assertIn('[bold]literal reason[/bold]', text)
                    for identifier in ('request-back', 'request-reject', 'request-approve'):
                        button = screen.query_one('#' + identifier, Button)
                        self.assertEqual(button.region.height, 1, (identifier, button.region, button.parent.region, screen.review))
                        self.assertGreater(button.region.width, 0)
                        self.assertLess(button.region.bottom, size[1])
                    await pilot.press('enter')  # Back has focus, not unsolicited approval.
                    self.assertEqual(manager.calls, [])

    async def test_exact_approve_and_reject_acknowledge_immediately_and_remain_queryable(self):
        for action in ('approve','reject'):
            with self.subTest(action=action):
                app = Cockpit(self.root, FakeService([])); manager = Manager()
                entered, release = Event(), Event()
                self.addCleanup(release.set)
                original = getattr(manager, action)
                def delayed(*args):
                    entered.set(); release.wait(); return original(*args)
                setattr(manager, action, delayed)
                async with app.run_test() as pilot:
                    screen = await self.page(app, manager, pilot)
                    screen.query_one('#request-' + action, Button).press()
                    self.assertTrue(await asyncio.to_thread(entered.wait,10))
                    self.assertTrue(screen.busy)
                    self.assertTrue(screen.query_one('#request-approve', Button).disabled)
                    release.set()
                    await wait_for(pilot, lambda: screen.current['state'] != 'pending')
                    self.assertEqual(manager.calls, [(action, 'example', REVIEW_ID if action == 'approve' else REQUEST_ID)])
                    self.assertFalse(screen.query_one('#request-approve', Button).display)

    async def test_missing_setup_has_existing_settings_action_and_keeps_rejection_available(self):
        app = Cockpit(self.root, FakeService([])); manager = Manager()
        manager.reviewed = {**manager.reviewed, 'ready': False, 'setup_section': 'web-search',
                            'message': 'Web Search has no ready provider. Configure Web Search, then review again.'}
        async with app.run_test() as pilot:
            screen = await self.page(app, manager, pilot)
            self.assertTrue(screen.query_one('#request-approve', Button).disabled)
            self.assertFalse(screen.query_one('#request-reject', Button).disabled)
            self.assertTrue(screen.query_one('#request-setup', Button).display)
            self.assertIn('Configure Web Search', str(screen.query_one('#request-message').render()))

    async def test_stale_success_or_failure_cannot_render_into_dismissed_or_replaced_view(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                app = Cockpit(self.root, FakeService([])); manager = Manager()
                entered, release = Event(), Event()
                self.addCleanup(release.set)
                original = manager.review
                def delayed(*args):
                    entered.set(); release.wait()
                    if failure: raise ValueError('Late synthetic review failure')
                    return original(*args)
                manager.review = delayed
                async with app.run_test() as pilot:
                    screen = SettingsRequest(record(), manager=manager)
                    await app.push_screen(screen)
                    self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                    screen.action_back()
                    newer = Screen(); await app.push_screen(newer)
                    release.set()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertIs(app.screen, newer)
                    self.assertEqual(manager.calls, [])

    async def test_accepted_decision_completes_after_dismissal_without_reopening_a_screen(self):
        app = Cockpit(self.root, FakeService([])); manager = Manager()
        entered, release, finished = Event(), Event(), Event()
        self.addCleanup(release.set)
        original = manager.approve
        def delayed(*args):
            entered.set(); release.wait()
            result = original(*args); finished.set(); return result
        manager.approve = delayed
        async with app.run_test() as pilot:
            screen = await self.page(app, manager, pilot)
            screen.query_one('#request-approve', Button).press()
            self.assertTrue(await asyncio.to_thread(entered.wait,10))
            screen.action_back(); newer = Screen(); await app.push_screen(newer)
            release.set()
            self.assertTrue(await asyncio.to_thread(finished.wait,10))
            await app.workers.wait_for_complete(); await pilot.pause()
            self.assertIs(app.screen, newer)
            self.assertEqual(manager.calls, [('approve','example',REVIEW_ID)])

    async def test_retry_after_review_error_retains_pending_request_and_exact_rejection(self):
        app = Cockpit(self.root, FakeService([])); manager = Manager()
        original = manager.review
        manager.review = lambda *args: (_ for _ in ()).throw(ValueError('Receiver storage is full. Free space and retry.'))
        async with app.run_test() as pilot:
            screen = SettingsRequest(record(), manager=manager)
            await app.push_screen(screen)
            await wait_for(pilot, lambda: 'storage is full' in str(screen.query_one('#request-message').render()))
            self.assertFalse(screen.query_one('#request-reject', Button).disabled)
            self.assertTrue(screen.query_one('#request-approve', Button).disabled)
            manager.review = original
            screen.query_one('#request-refresh', Button).press()
            await wait_for(pilot, lambda: screen.review is not None)
            self.assertFalse(screen.query_one('#request-approve', Button).disabled)


    async def test_review_serializes_decisions_and_uses_shared_recovery_status(self):
        app = Cockpit(self.root, FakeService([])); manager = Manager()
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        original = manager.review
        def blocked(*args):
            entered.set(); release.wait(); return original(*args)
        manager.review = blocked
        async with app.run_test() as pilot:
            screen = SettingsRequest(record(), manager=manager)
            await app.push_screen(screen)
            self.assertTrue(await asyncio.to_thread(entered.wait,10))
            self.assertTrue(screen.query_one('#request-reject', Button).disabled)
            self.assertTrue(screen.query_one('#request-refresh', Button).disabled)
            release.set()
            await wait_for(pilot, lambda: not screen.query_one('#request-approve', Button).disabled)
            screen.query_one('#request-approve', Button).press()
            await wait_for(pilot, lambda: screen.current['state'] == 'applying' and screen._request_reading is None)
            self.assertFalse(screen.query_one('#request-reject', Button).display)
            manager.current = settings_requests.presentation({**manager.current, 'state':'interrupted',
                'message':'The worker stopped without a verified result.'})
            # Shared host status performs recovery; the UI consumes its change
            # without issuing a new authoritative read on every polling tick.
            app.records = [{**record(), 'settings_request':manager.current}]
            content = screen.query_one('#request-information-content')
            original_remove = content.remove_children
            render_entered, render_release = asyncio.Event(), asyncio.Event()
            async def delayed_remove():
                if screen.current['state'] == 'interrupted':
                    render_entered.set()
                    await render_release.wait()
                return await original_remove()
            with patch.object(content, 'remove_children', delayed_remove):
                screen.poll()
                try:
                    await asyncio.wait_for(render_entered.wait(), timeout=10)
                    # The model snapshot precedes the awaited widget updates.
                    # Wait for the visible diagnostic, not that earlier snapshot.
                    self.assertEqual(screen.current['state'], 'interrupted')
                    self.assertNotIn('worker stopped', str(screen.query_one('#request-message').render()))
                finally:
                    render_release.set()
                await wait_for(pilot, lambda: screen._request_reading is None and
                               'worker stopped' in str(screen.query_one('#request-message').render()))
            self.assertIn('worker stopped', str(screen.query_one('#request-message').render()))

    async def test_initial_status_error_has_actionable_unavailable_state_and_retry(self):
        app = Cockpit(self.root, FakeService([])); manager = Manager()
        original = manager.show
        manager.show = lambda *args: (_ for _ in ()).throw(ValueError('Receiver connection reset. Reopen the request.'))
        async with app.run_test() as pilot:
            screen = SettingsRequest(record(), manager=manager)
            await app.push_screen(screen)
            await wait_for(pilot, lambda: screen.current is not None and screen._request_reading is None)
            self.assertEqual(screen.current['state'], 'unavailable')
            self.assertNotIn('Loading', str(screen.query_one('#request-details').render()))
            self.assertIn('connection reset', str(screen.query_one('#request-message').render()))
            manager.show = original
            screen.query_one('#request-refresh', Button).press()
            await wait_for(pilot, lambda: screen.review is not None)

    def test_request_alert_is_conditional_and_uses_shared_labels(self):
        value = record()
        alert, = sandbox_alerts(value)
        self.assertEqual(alert.action, 'settings-request')
        self.assertEqual(alert.description, 'Allowed destinations · Awaiting review')
        self.assertEqual(sandbox_alerts({**value, 'settings_request': {'state':'applied','attention':False}}), [])

    def test_settings_menu_preserves_existing_choices_and_adds_request_only_when_present(self):
        value = record()
        original = list(SettingsMenu('example', value['config'], 'browser').actions)
        menu = SettingsMenu('example', value['config'], 'browser', request_status=value['settings_request'])
        self.assertEqual(menu.actions[0], ('Settings request', 'settings-request'))
        self.assertEqual(menu.actions[1:], original)
        self.assertEqual(list(SettingsMenu('example', value['config'], 'browser').actions), original)

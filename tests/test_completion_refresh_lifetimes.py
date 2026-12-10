"""A hidden job refreshes its open settings without changing a later choice."""
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from textual.screen import Screen
from textual.widgets import Button, Input, Select, TabbedContent

from ai_sandbox_factory import aws_profiles, provider_credentials, skill_library
from ai_sandbox_factory.aws_ui import AWSProfilePicker, AWSProfileTargets
from ai_sandbox_factory.credentials_ui import CredentialDialog, CredentialFields
from ai_sandbox_factory.sandbox_options import write_json
from ai_sandbox_factory.sandbox_tui import Cockpit, Confirm, PackagesScreen
from ai_sandbox_factory.skills_ui import SkillLibrary
from ai_sandbox_factory.tui_widgets import Checkbox
from test_sandbox_jobs import wait_for
from test_tui import FakeService


class CompletionRefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = self.root / 'library'
        self.enterContext(patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(self.registry)))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        self.app = Cockpit(self.root / 'state', FakeService([]))

    async def confirm(self, pilot, owner, selector):
        owner.query_one(selector, Button).press()
        await wait_for(pilot, lambda: isinstance(self.app.screen, Confirm))

    @asynccontextmanager
    async def hidden_job(self, pilot, page, service, method, operation, *, submit='#yes'):
        """Keep the worker in flight while the caller hides it and changes the view."""
        started, release = Event(), Event()
        app = self.app

        def gated(*args, **kwargs):
            started.set()
            if not release.wait(30):
                raise RuntimeError('Synthetic operation was not released')
            return operation(*args, **kwargs)

        with patch.object(service, method, side_effect=gated, create=True):
            try:
                app.screen.query_one(submit, Button).press()
                self.assertTrue(await asyncio.to_thread(started.wait, 10))
                await pilot.pause()
                job = app.jobs[-1]
                self.assertIs(app.screen.job, job)
                app.screen.query_one('#job-hide', Button).press()
                await wait_for(pilot, lambda: app.screen is page)
                await pilot.pause()
                yield job
            finally:
                release.set()
                await app.workers.wait_for_complete()
                await pilot.pause()

    async def followup(self, pilot, job):
        self.app.show_job(job)
        await pilot.pause()
        self.app.screen.query_one('#job-continue', Button).press()
        await wait_for(pilot, lambda: job.followup is None)

    async def test_forget_refreshes_saved_keys_and_preserves_the_current_draft(self):
        keys = {'first': {'label': 'First'}, 'second': {'label': 'Second'}, 'third': {'label': 'Third'}}
        self.enterContext(patch.object(provider_credentials, 'entries', side_effect=lambda binding: dict(keys)))
        page = CredentialDialog('Example', {'provider': 'example'}, choice={'ref': 'first'})
        app = self.app
        async with app.run_test() as pilot:
            await app.push_screen(page)
            await pilot.pause()
            fields = page.query_one(CredentialFields)
            saved = fields.query_one('#saved-key', Select)
            await self.confirm(pilot, fields, '#forget-key')

            def locked(ref):
                raise ValueError('Synthetic credential store is locked')

            async with self.hidden_job(pilot, page, provider_credentials, 'forget', locked) as failed:
                pass
            self.assertEqual(failed.error, 'Synthetic credential store is locked')
            self.assertEqual(saved.value, 'first')
            await self.confirm(pilot, fields, '#forget-key')
            async with self.hidden_job(pilot, page, provider_credentials, 'forget', keys.pop) as job:
                saved.value = 'second'
                cover = Screen()
                await app.push_screen(cover)
            self.assertEqual(job.result, 'Complete')
            self.assertIs(app.screen, cover)
            self.assertNotIn('first', fields.saved)
            self.assertEqual(saved.value, 'second')
            await app.pop_screen()
            saved.value = 'new'
            fields.query_one('#remember-key', Checkbox).value = True
            await pilot.pause()
            fields.query_one('#replace-key', Select).value = 'third'
            fields.query_one('#managed-key', Input).value = 'synthetic-replacement'
            await self.followup(pilot, job)
            self.assertIs(app.screen, page)
            self.assertEqual(fields.collect(), {'key': 'synthetic-replacement', 'label': 'Third', 'replace': 'third'})

    async def test_rollout_refreshes_pending_assignments_after_failure_and_retry(self):
        grant = dict(profile='fixture', role='arn:aws:iam::123456789012:role/Test', region='eu-west-1',
                     grants=[{'Action': 'ec2:DescribeRegions', 'Resource': '*'}])
        before = aws_profiles.save('Example', grant)
        other = aws_profiles.save('Other', grant)
        updated = aws_profiles.save('Example', dict(grant, region='eu-west-2'), original=before)
        app = self.app

        def assign(name, access):
            write_json(app.state_root / name / 'config.json', dict(name=name, aws_access=access))

        for name in ('alpha', 'beta'):
            assign(name, before)

        async def select_targets(pilot, page, names):
            page.query_one('#aws-rollout', Button).press()
            await wait_for(pilot, lambda: isinstance(app.screen, AWSProfileTargets))
            checks = app.screen.query('.aws-target')
            self.assertEqual([box.name for box in checks], names)
            for box in checks:
                box.value = True
            await pilot.pause()

        async with app.run_test() as pilot:
            page = AWSProfilePicker()
            await app.push_screen(page)
            selected = page.query_one('#aws-choice', Select)
            selected.value = updated['profile_id']
            await pilot.pause()
            await select_targets(pilot, page, ['alpha', 'beta'])

            def partial(name, changes, log):
                if name == 'beta':
                    raise ValueError('Synthetic sandbox is busy')
                assign(name, changes['aws_access'])

            async with self.hidden_job(pilot, page, app.service, 'update_settings', partial,
                                       submit='#aws-apply-selected') as failed:
                pass
            self.assertEqual(failed.result, 'Failed')
            self.assertIn('beta', failed.error)
            await select_targets(pilot, page, ['beta'])
            async with self.hidden_job(pilot, page, app.service, 'update_settings',
                                       lambda name, changes, log: assign(name, changes['aws_access']),
                                       submit='#aws-apply-selected') as job:
                cover = Screen()
                await app.push_screen(cover)
            self.assertEqual(job.result, 'Complete')
            self.assertIs(app.screen, cover)
            self.assertFalse(page.query_one('#aws-rollout', Button).display)
            await app.pop_screen()
            selected.value = other['profile_id']
            await self.followup(pilot, job)
            self.assertEqual(selected.value, other['profile_id'])

    async def test_removal_refreshes_skill_rows_and_an_old_followup_preserves_the_view(self):
        index = self.registry / 'skills.json'
        source = self.root / 'source'
        for name in ('first', 'second'):
            folder = source / name
            folder.mkdir(parents=True)
            (folder / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: Synthetic skill\n---\n')
        candidates = skill_library.discover(str(source), self.root / 'fetched')
        skill_library.install(candidates)
        installed = {row['name']: row for row in skill_library.entries().values()}
        first = '#remove-' + installed['first']['id']
        second = '#remove-' + installed['second']['id']
        remove = skill_library.remove
        app = self.app
        async with app.run_test() as pilot:
            page = PackagesScreen(initial='skills')
            await app.push_screen(page)
            library = page.query_one(SkillLibrary)
            await wait_for(pilot, lambda: bool(library.query(first)))
            await pilot.pause()
            await self.confirm(pilot, library, first)
            async with self.hidden_job(pilot, page, skill_library, 'remove', remove) as job:
                cover = Screen()
                await app.push_screen(cover)
            self.assertEqual(job.result, 'Complete', job.error)
            self.assertEqual(skill_library.entries(), {installed['second']['id']: installed['second']})
            self.assertFalse(Path(installed['first']['path']).exists())
            remaining_snapshot = Path(installed['second']['path']) / 'SKILL.md'
            self.assertEqual(remaining_snapshot.read_bytes(), (source / 'second' / 'SKILL.md').read_bytes())
            remaining_index = index.read_bytes()
            self.assertIs(app.screen, cover)
            self.assertFalse(library.query(first))
            retained = library.query_one(second, Button)
            await self.followup(pilot, job)
            self.assertIs(app.screen, cover)
            self.assertIs(library.query_one(second, Button), retained)
            await app.pop_screen()
            await pilot.pause()
            await self.confirm(pilot, library, second)

            def corrupt(key):
                index.write_text('{')
                remove(key)

            async with self.hidden_job(pilot, page, skill_library, 'remove', corrupt) as failed:
                cover = Screen()
                await app.push_screen(cover)
            self.assertEqual(failed.result, 'Failed')
            self.assertIs(app.screen, cover)
            self.assertTrue(library.query(second))
            self.assertTrue(library.query_one('#library-list').disabled)
            feedback = library.query_one('#library-error')
            self.assertIn('Expecting property name', str(feedback.render()))
            self.assertIn(str(index), str(feedback.render()))
            await app.pop_screen()
            await pilot.pause()
            self.assertTrue(page.query_one('#skills .package-pane').content_region.contains_region(feedback.region))
            self.assertTrue(remaining_snapshot.is_file())
            index.write_bytes(remaining_index)
            tabs = page.query_one(TabbedContent)
            tabs.active = 'aws-profiles'
            await pilot.pause()
            tabs.active = 'skills'
            await wait_for(pilot, lambda: not library.query_one('#library-list').disabled)
            await pilot.pause()
            await self.confirm(pilot, library, second)
            async with self.hidden_job(pilot, page, skill_library, 'remove', remove) as retry:
                pass
            self.assertEqual(retry.result, 'Complete', retry.error)
            self.assertFalse(remaining_snapshot.exists())
            self.assertFalse(library.query(second))
            self.assertFalse(library.query_one('#library-list').disabled)
            self.assertFalse(library.query_one('#library-error').display)

"""App-owned callbacks and job values survive UI replacement and close exactly once."""
import asyncio
from pathlib import Path
import tempfile
from threading import Event, Thread
from unittest.mock import patch
import unittest

from ai_sandbox_factory.sandbox_jobs import Job, CreationJob
from ai_sandbox_factory.sandbox_tui import Cockpit, Confirm
from test_sandbox_jobs import records, wait_for
from test_tui import FakeService


class JobCleanup(unittest.TestCase):
    def test_concurrent_cleanup_claims_each_value_and_import_once(self):
        for kind in ('value', 'imported'):
            with self.subTest(kind=kind):
                entered, release, second_done = Event(), Event(), Event()
                calls = []
                class Owned:
                    def close(self):
                        calls.append('closed')
                        entered.set()
                        release.wait()
                job = CreationJob('fixture') if kind == 'imported' else Job('fixture', 'Fixture', 'Working')
                setattr(job, kind, Owned())
                first = Thread(target=job.close)
                def close_again():
                    try:
                        job.close()
                    finally:
                        second_done.set()
                second = Thread(target=close_again)
                first.start()
                try:
                    self.assertTrue(entered.wait(10), 'The first resource close did not begin')
                    second.start()
                    self.assertTrue(second_done.wait(10), 'A second cleanup tried to close the same owned value')
                    self.assertEqual(calls, ['closed'])
                finally:
                    release.set()
                    first.join()
                    if second.ident is not None:
                        second.join()
                self.assertTrue(job._log.closed)
                self.assertIsNone(getattr(job, kind))
                job.write('A delayed message after owner cleanup')
                self.assertEqual(job.read(0), ([], 0))


class CockpitOwnership(unittest.IsolatedAsyncioTestCase):
    async def test_worker_finishing_after_app_exit_closes_its_result(self):
        started, release, closed = Event(), Event(), Event()
        class Owned:
            def close(self):
                closed.set()
        value = Owned()
        def task(log):
            started.set()
            release.wait()
            return value
        with tempfile.TemporaryDirectory() as temporary, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(temporary), FakeService(records()))
            job = Job('alpha', 'Discover fixture', 'Discovering')
            try:
                async with app.run_test(size=(80, 24)) as pilot:
                    await wait_for(pilot, lambda: bool(app.records))
                    app.start_job(job, task)
                    self.assertTrue(await asyncio.to_thread(started.wait, 10))
                    self.assertFalse(closed.is_set())
                release.set()
                self.assertTrue(await asyncio.to_thread(closed.wait, 10), 'The completed job retained its owned result after app exit')
                self.assertTrue(job._log.closed)
                self.assertIsNone(job.value)
            finally:
                release.set()

    async def test_failed_followup_does_not_replace_a_new_screen_and_can_be_retried(self):
        await self.followup_failure(False)

    async def test_failed_followup_retains_retry_after_its_origin_is_dismissed(self):
        await self.followup_failure(True)

    async def followup_failure(self, dismiss_origin):
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []
        async def resume():
            calls.append('run')
            if len(calls) == 1:
                started.set()
                await release.wait()
                raise ValueError('Synthetic service refused the first request')
            finished.set()
        with tempfile.TemporaryDirectory() as temporary, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(temporary), FakeService(records()))
            async with app.run_test(size=(80, 24)) as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                origin = None
                if dismiss_origin:
                    origin = Confirm('Original interaction', 'Continue', confirm_by_default=False)
                    await app.push_screen(origin)
                job = Job('alpha', 'Saved fixture', 'Saving')
                job.result = 'Complete'
                job.followup = followup = ('Review result', resume)
                app.jobs.append(job)
                app.resume_job(job)
                await started.wait()
                try:
                    if origin:
                        origin.dismiss(False)
                    other = Confirm('Another interaction', 'Continue', confirm_by_default=False)
                    await app.push_screen(other)
                finally:
                    release.set()
                await wait_for(pilot, lambda: job.followup is followup)
                self.assertIs(app.screen, other)
                self.assertIn('Synthetic service refused', job.notice)
                self.assertIsNone(job._followup_request)
                other.dismiss(False)
                await pilot.pause()
                app.resume_job(job)
                await finished.wait()
                await pilot.pause()
                self.assertIsNone(job.followup)
                self.assertEqual(calls, ['run', 'run'])

    async def test_queued_actions_do_not_run_after_exit_or_overtake_a_new_dialog(self):
        with tempfile.TemporaryDirectory() as temporary, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(temporary), FakeService(records()))
            calls = []
            async with app.run_test(size=(80, 24)) as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                app.query_one('#jobs').press()
                other = Confirm('Newer interaction', 'Continue', confirm_by_default=False)
                await app.push_screen(other)
                await pilot.pause()
                self.assertIs(app.screen, other)
                other.dismiss(False)
                await pilot.pause()
                job = Job('alpha', 'Saved fixture', 'Saving')
                job.result = 'Complete'
                job.followup = ('Open editor', lambda: calls.append('opened'))
                app.jobs.append(job)
                app.resume_job(job)
                app.exit()
                rejected = Job('beta', 'Rejected fixture', 'Saving')
                self.assertIsNone(app.start_job(rejected, lambda log: calls.append('started')))
                self.assertTrue(rejected._log.closed)
            self.assertEqual(calls, [])

    async def test_old_followup_failure_cannot_overwrite_a_newer_request(self):
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def old():
            started.set()
            await release.wait()
            raise ValueError('Old followup failure')
        async def new():
            finished.set()
        with tempfile.TemporaryDirectory() as temporary, patch('ai_sandbox_factory.updates.available_update', return_value=None):
            app = Cockpit(Path(temporary), FakeService(records()))
            async with app.run_test(size=(80, 24)) as pilot:
                await wait_for(pilot, lambda: bool(app.records))
                job = Job('alpha', 'Saved fixture', 'Saving')
                job.result = 'Complete'
                job.notice = 'Latest result'
                job.followup = ('Old result', old)
                app.jobs.append(job)
                app.resume_job(job)
                await started.wait()
                job.followup = ('New result', new)
                app.resume_job(job)
                release.set()
                await finished.wait()
                await pilot.pause()
                self.assertIsNone(job.followup)
                self.assertEqual(job.notice, 'Latest result')
                self.assertIsNone(job._followup_request)

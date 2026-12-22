"""Exercise Library checks using real Git commits and private disposable registries."""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import library_sources, library_updates as updates, registry, skill_library


class LibraryChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.base = self.root / 'library'
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.url = 'https://example.test/library.git'
        config = self.root / 'gitconfig'
        config.write_text(f'[url "{self.repo.as_uri()}"]\n\tinsteadOf = {self.url}\n')
        self.enterContext(patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(self.base),
                                                 'GIT_CONFIG_GLOBAL': str(config)}))
        examples = Path(__file__).resolve().parents[1] / 'examples'
        for kind in ('profile', 'provider'):
            shutil.copytree(examples / kind, self.repo / kind)
        self.skill = self.repo / 'one' / 'SKILL.md'
        self.skill.parent.mkdir()
        self.skill.write_text('---\nname: one\ndescription: First skill\n---\n')
        self.git('init', '-q', '-b', 'main')
        self.commit()

    def git(self, *args):
        return subprocess.run(['git', '-C', self.repo, *args], capture_output=True,
                              check=True, text=True).stdout.strip()

    def commit(self):
        self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'revision')

    def states(self):
        return {r['name']: [s['state'] for s in r['sources']] for r in updates.report([])['items']}

    def test_reviewed_updates_reject_replaced_registrations(self):
        registry.add('provider', 'models', self.url, subdir='provider')
        skills = skill_library.discover(self.url, self.root / 'preview', 'main')
        skill_library.install([item for item in skills if item['name'] == 'one'])
        self.skill.write_text(self.skill.read_text() + 'Updated instructions')
        (self.repo / 'provider' / 'revision').write_text('updated')
        self.commit()
        updates.refresh(self.base)
        rows = updates.report([], actions=True)['items']
        self.assertEqual({item['kind'] for item in rows}, {'provider', 'skill'})
        for item in rows:
            self.assertTrue(item['available'])
            updates.update_entry(item, self.base)
            with self.assertRaises(registry.RegistryChanged):
                updates.update_entry(item, self.base)
        updates.refresh(self.base)
        self.assertEqual(self.states(), {'one': ['current'], 'models': ['current']})

    def test_shared_remote_subtrees_and_saved_copies(self):
        original = registry.add('profile', 'tools', self.url, 'main', subdir='profile')
        registry.add('provider', 'models', self.url, subdir='provider')
        skills = [item for item in skill_library.discover(self.url, self.root / 'preview', 'main') if item['name'] == 'one']
        skill_library.import_reviewed(self.url, 'main', skills)
        self.skill.write_text(self.skill.read_text() + 'Updated instructions')
        (self.repo / 'profile' / 'revision').write_text('updated')
        self.commit()
        configs = [dict(name=f'sandbox-{i}', profile=dict(registry_name='tools', digest=original['digest']),
                        extra_skills=[dict(library_id=skills[0]['id'], digest=skills[0]['digest'])])
                   for i in range(20)]
        configs[1]['editable_profile'] = True
        configs[2]['profile'].pop('digest')
        configs[3]['profile']['imported_setup'] = True
        with patch.object(library_sources, 'git', wraps=library_sources.git) as calls:
            updates.refresh(self.base)
            updates.refresh(self.base)
            records = [dict(name=c['name'], config=c) for c in configs]
            updates.inventory(records)
            updates.inventory(records)
            self.assertEqual(sum(c.args[0] == 'ls-remote' for c in calls.call_args_list), 1)
            self.assertEqual(sum('fetch' in c.args for c in calls.call_args_list), 1)
        self.assertEqual(self.states(), {'tools': ['available'], 'models': ['current'], 'one': ['available']})
        self.assertEqual(records[0]['library_updates'], 2)
        self.assertEqual(records[1]['library_updates'], 1)
        self.assertEqual(registry.installed('profile')['tools'], original)
        self.assertNotIn(self.url, (self.base / updates.CACHE).read_text())
        registry.update('profile', 'tools')
        updates.refresh(self.base)
        profile = next(r for r in updates.report(configs)['items'] if r['kind'] == 'profile')
        self.assertFalse(profile['available'])
        self.assertEqual(len(profile['different']), 17)
        self.assertEqual(profile['protected'], ['sandbox-1', 'sandbox-2', 'sandbox-3'])
        self.assertEqual(configs[0]['profile']['digest'], original['digest'])

    def test_web_snapshot_paths_survive_fetch_without_guessing_between_aliases(self):
        from ai_sandbox_factory import manager_maintenance
        original = registry.add('profile', 'tools', str(self.repo), subdir='profile')
        profile = dict(name='reporting', digest=original['digest'], registry_name=original['path'])
        config = dict(name='demo', profile=profile)
        self.assertEqual(updates.report([config])['items'][0]['installed'], ['demo'])
        registry.add('profile', 'another', str(self.repo), subdir='profile')
        self.assertEqual(registry.profile_alias(profile), original['path'])
        registry.remove('profile', 'another')
        (self.repo / 'profile' / 'revision').write_text('new')
        self.commit()
        current = registry.update('profile', 'tools')
        self.assertEqual(updates.report([config])['items'][0]['different'], ['demo'])
        binding, _, _ = manager_maintenance.reviewed('rebuild', config, self.root)
        self.assertEqual(binding, {'profile': 'tools', 'digest': current['digest']})

    def test_pins_force_push_deleted_folder_and_legacy(self):
        self.git('tag', 'stable')
        for name, ref in [('tagged', 'stable'), ('fixed', self.git('rev-parse', 'HEAD')),
                          ('rolling', 'main'), ('old', None)]:
            registry.add('profile', name, self.url, ref, subdir='profile')
        data = registry.read_registry(self.base)
        data['profile']['old'].pop('provenance')
        data['profile']['old']['commit'] = 'a' * 40
        registry.write_registry(self.base, data)
        self.git('checkout', '--orphan', 'replacement')
        (self.repo / 'unrelated').write_text('ignore')
        self.commit()
        self.git('branch', '-M', 'main')
        updates.refresh(self.base)
        self.assertEqual(self.states(), {'tagged': ['pinned'], 'fixed': ['pinned'],
                                         'rolling': ['current'], 'old': ['unknown']})
        shutil.rmtree(self.repo / 'profile')
        self.commit()
        updates.refresh(self.base, force=True)
        self.assertEqual(self.states()['rolling'], ['missing'])

    def test_dependency_and_plain_directory(self):
        directory = self.root / 'package'
        shutil.copytree(self.repo / 'profile', directory)
        manifest = directory / 'profile.json'
        manifest.write_text(json.dumps(dict(json.loads(manifest.read_text()), git_source=self.url, git_ref='main')))
        registry.add('profile', 'tools', str(directory))
        updates.refresh(self.base)
        self.assertEqual(self.states()['tools'], ['current', 'current'])
        (directory / '.env').write_text('ignored')
        (self.repo / 'revision').write_text('changed')
        self.commit()
        updates.refresh(self.base, force=True)
        self.assertEqual(self.states()['tools'], ['current', 'available'])
        data = registry.read_registry(self.base)
        del data['profile']['tools']['provenance']['dependency']
        registry.write_registry(self.base, data)
        (directory / 'readme').write_text('changed')
        updates.refresh(self.base, force=True)
        self.assertEqual(self.states()['tools'], ['available', 'unknown'])

    def test_schedule_cli_manual_checks_and_lock(self):
        record = registry.add('profile', 'tools', str(self.repo), subdir='profile')
        state = self.root / 'state'
        path = state / 'demo' / 'config.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(name='demo', profile=dict(registry_name='tools', digest=record['digest']))))

        def cli(*args):
            cmd = [sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state),
                   'library-updates', '--sandbox', 'demo', '--json', *args]
            return json.loads(subprocess.run(cmd, check=True, capture_output=True, text=True).stdout)
        self.assertEqual(cli()['hours'], 8)
        self.assertEqual(cli('--hours', '0')['hours'], 0)
        with patch.object(updates, 'start') as start:
            self.assertFalse(updates.report([], auto=True)['checking'])
            start.assert_not_called()
        manual = cli('--check')
        self.assertEqual(manual['items'][0]['installed'], ['demo'])
        status = manual['items'][0]['sources'][0]
        self.assertEqual(status['state'], 'current')
        self.assertEqual(cli('--hours', '5')['hours'], 5)
        now = status['checked']
        with patch.object(updates, 'probe', wraps=updates.probe) as probe:
            with patch.object(updates.time, 'time', return_value=now + 5*3600 - 1):
                updates.refresh(self.base)
                probe.assert_not_called()
            with patch.object(updates.time, 'time', return_value=now + 5*3600):
                updates.refresh(self.base)
                probe.assert_called_once()
        with (self.base / 'source-checks.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertTrue(cli('--check')['checking'])
        for invalid in (-1, True, 0.1, '3', None):
            with self.assertRaises(ValueError):
                updates.set_interval(invalid)
        self.assertEqual(updates.interval(self.base), 5)

    def test_auth_and_timeout_do_not_leak_or_recheck(self):
        registry.add('profile', 'tools', self.url, subdir='profile')
        self.git('tag', 'release')
        registry.add('provider', 'fixed', self.url, 'release', subdir='provider')
        updates.refresh(self.base)
        helper = self.root / 'git'
        helper.write_text('#!/bin/sh\necho "authentication failed: synthetic-secret" >&2\nexit 1\n')
        helper.chmod(0o700)
        with patch.dict(os.environ, {'PATH': str(self.root) + os.pathsep + os.environ['PATH']}):
            updates.refresh(self.base, force=True)
            self.assertEqual(self.states(), {'tools': ['auth'], 'fixed': ['pinned']})
            self.assertIn('Last known', json.dumps(updates.report([])))
            helper.write_text('#!/bin/sh\nexec sleep 30\n')
            with patch.object(library_sources, 'GIT_TIMEOUT', 0.15):
                updates.refresh(self.base, force=True)
            self.assertEqual(self.states()['tools'], ['timeout'])
            self.assertFalse(updates.report([], auto=True)['checking'])
        self.assertNotIn('synthetic-secret', (self.base / updates.CACHE).read_text())


class LibraryScreen(unittest.IsolatedAsyncioTestCase):
    async def test_schedule_and_manual_refresh(self):
        from textual.widgets import Input, Button, Static
        from ai_sandbox_factory.sandbox_tui import Cockpit, PackagesScreen
        from test_tui import FakeService
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(root / 'library')}))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        updates.set_interval(0)
        source = Path(__file__).resolve().parents[1] / 'examples' / 'profile'
        for i in range(11):
            registry.add('profile', f'package-{i:02}', str(source))
        app = Cockpit(root / 'state', FakeService([]))
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await app.push_screen(PackagesScreen(initial='library-updates'))
            await pilot.pause()
            await app.workers.wait_for_complete()
            screen = app.screen
            hours = screen.query_one('#source-hours', Input)
            self.assertEqual(hours.value, '0')
            hours.value = '6'
            for control in ('source-save', 'source-next', 'package-install'):
                button = screen.query_one('#'+control, Button)
                self.assertGreater(button.region.height, 0)
                self.assertLess(button.region.bottom, 24)
                button.focus()
                await pilot.press('enter')
                await pilot.pause()
                await app.workers.wait_for_complete()
                if control == 'source-save':
                    self.assertEqual(updates.interval(registry.root()), 6)
                elif control == 'source-next':
                    self.assertIn('package-10', ' '.join(str(item.content) for item in screen.query('.source-description')))
            async with asyncio.timeout(10):
                while screen.query_one('#package-install', Button).disabled:
                    await pilot.pause(0.1)
            await pilot.resize_terminal(130, 40)
            screen.query_one('#source-filter', Input).value = 'package-05'
            await pilot.pause()
            self.assertIn('1 result', str(screen.query_one('#source-count', Static).content))
            self.assertIn('Up to date', ' '.join(str(item.content) for item in screen.query('.source-description')))

    async def test_update_actions_from_notice(self):
        from ai_sandbox_factory.sandbox_tui import Cockpit, PackagesScreen, LibraryAction
        from textual.widgets import Button, Input
        from test_tui import FakeService
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(root / 'library')}))
        self.enterContext(patch('ai_sandbox_factory.updates.available_update', return_value=None))
        updates.set_interval(0)
        source = root / 'profile'
        shutil.copytree(Path(__file__).resolve().parents[1] / 'examples' / 'profile', source)
        for name in ('alpha', 'beta', 'gamma'):
            registry.add('profile', name, str(source))
        (source / 'revision').write_text('new')
        updates.refresh(registry.root(), force=True)
        app = Cockpit(root / 'state', FakeService([]))
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await app.push_screen(PackagesScreen(initial='library-updates'))
            screen = app.screen

            async def ready():
                await pilot.pause()
                await app.workers.wait_for_complete()
                await pilot.pause()

            async def finish():
                await pilot.click('#yes')
                await ready()
                self.assertEqual(app.jobs[-1].result, 'Complete', app.jobs[-1].error)
                await pilot.click('#job-hide')
                await ready()
                self.assertIs(app.screen, screen)
                updates.refresh(registry.root(), force=True)
                return {r['name'] for r in updates.report([])['items'] if r['available']}

            await ready()
            button = screen.query_one(LibraryAction)
            self.assertEqual(button.target['name'], 'alpha')
            self.assertTrue(await pilot.click(button))
            await pilot.press('escape')
            self.assertFalse(app.jobs)
            await ready()
            screen.query_one('#source-filter', Input).value = 'beta'
            await ready()
            self.assertTrue(await pilot.click('#source-all'))
            self.assertEqual(await finish(), {'alpha', 'gamma'})
            screen.query_one('#source-filter', Input).value = ''
            await ready()
            self.assertTrue(await pilot.click('#source-all'))
            self.assertEqual(await finish(), set())
            self.assertTrue(screen.query_one('#source-all', Button).disabled)

import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from ai_sandbox_factory import registry, sandbox, model_providers


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {"SANDBOX_REGISTRY_DIR": str(self.root / "registry")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.source = self.root / "package"
        self.source.mkdir()
        (self.source / "profile.json").write_text(
            json.dumps({"version": 1, "name": "sample", "description": "Sample tools"})
        )
        (self.source / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nUSER node\n")
        (self.source / "profile.md").write_text("Use the sample tools.")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.source), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def test_alias_retarget_after_lock_keeps_all_mutations_in_the_chosen_library(self):
        for action in ('add', 'update', 'remove'):
            with self.subTest(action=action):
                first, second, alias = (self.root / (action + suffix) for suffix in ('-first','-second','-alias'))
                first.mkdir()
                second.mkdir()
                alias.symlink_to(first, target_is_directory=True)
                with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(alias)):
                    if action != 'add':
                        registry.add('profile', 'sample', str(self.source))
                    old = registry.read_registry(first)
                    registry.write_registry(second, {'kept': 'Do not change the other Library.'})
                    (self.source / 'profile.md').write_text('New source for ' + action)
                    read = registry.read_registry
                    def retarget(base):
                        value = read(base)
                        if alias.resolve() == first:
                            alias.unlink()
                            alias.symlink_to(second, target_is_directory=True)
                        return value
                    with patch.object(registry, 'read_registry', side_effect=retarget):
                        if action == 'add':
                            registry.add('profile', 'sample', str(self.source))
                        else:
                            getattr(registry, action)('profile', 'sample')
                    current = read(first)
                    self.assertNotEqual(current, old)
                    self.assertEqual(read(second), {'kept':'Do not change the other Library.'})
                    if action != 'remove':
                        self.assertTrue(Path(current['profile']['sample']['path']).is_relative_to(first))

    def test_registration_follows_file_tree_and_directory_syncs(self):
        nested = self.source / 'nested'
        nested.mkdir()
        (nested / 'empty').mkdir()
        (nested / 'file.txt').write_text('Persist nested package content.')
        seen, sync, publish = set(), os.fsync, registry.write_registry
        def observed(fd):
            info = os.fstat(fd)
            seen.add((info.st_dev,info.st_ino))
            return sync(fd)
        def check(base, data):
            path = Path(data['profile']['sample']['path'])
            for member in [*path.rglob('*'), path, path.parent, base]:
                info = member.stat()
                self.assertIn((info.st_dev,info.st_ino), seen, f'Unsynced package member before registration: {member}')
            return publish(base, data)
        with patch.object(os, 'fsync', side_effect=observed), patch.object(registry, 'write_registry', side_effect=check):
            row = registry.add('profile', 'sample', str(self.source))
        self.assertEqual(Path(row['path'], 'nested/file.txt').read_text(), 'Persist nested package content.')

    def test_tree_sync_failure_keeps_previous_registration_and_all_saved_snapshots(self):
        previous = registry.add('profile', 'sample', str(self.source))
        before = registry.read_registry(registry.root())
        (self.source / 'profile.md').write_text('New package content.')
        sync = os.fsync
        def fail_file(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError('Synthetic immutable package file sync failure')
            return sync(fd)
        with patch.object(os, 'fsync', side_effect=fail_file), self.assertRaisesRegex(OSError, 'package file sync failure'):
            registry.update('profile', 'sample')
        self.assertEqual(registry.read_registry(registry.root()), before)
        self.assertEqual(Path(previous['path'], 'profile.md').read_text(), 'Use the sample tools.')
        self.assertFalse(any(registry.root().glob('.install-*')))

    def test_registry_short_write_keeps_previous_json_and_reused_snapshot_is_synced(self):
        previous = registry.add('profile', 'sample', str(self.source))
        before = (registry.root() / 'registry.json').read_bytes()
        with patch.object(registry.json, 'dump', side_effect=OSError('Synthetic registry short write')):
            with self.assertRaisesRegex(OSError, 'registry short write'):
                registry.remove('profile', 'sample')
        self.assertEqual((registry.root() / 'registry.json').read_bytes(), before)
        self.assertFalse(any(registry.root().glob('.registry.json-*')))
        tree = registry._sync_tree
        with patch.object(registry, '_sync_tree', wraps=tree) as synced:
            repeated = registry.update('profile', 'sample')
        self.assertEqual(repeated['path'], previous['path'])
        synced.assert_called_once_with(Path(previous['path']))

    def test_corrupt_existing_snapshot_is_preserved_and_fresh_import_is_verified(self):
        previous = registry.add('profile', 'sample', str(self.source))
        target = Path(previous['path']) / 'profile.md'
        target.write_text('Keep damaged saved bytes for inspection.')
        fresh = registry.add('profile', 'another', str(self.source))
        self.assertEqual(target.read_text(), 'Keep damaged saved bytes for inspection.')
        self.assertNotEqual(fresh['path'], previous['path'])
        self.assertEqual(registry.resolve('profile','another').joinpath('profile.md').read_text(), 'Use the sample tools.')

    def test_executable_modes_and_empty_directories_get_separate_immutable_snapshots(self):
        previous = registry.add('profile', 'sample', str(self.source))
        old_mode = Path(previous['path'], 'Dockerfile').stat().st_mode & 0o777
        (self.source / 'Dockerfile').chmod(old_mode | 0o111)
        updated = registry.update('profile', 'sample')
        self.assertEqual(previous['digest'], updated['digest'])
        self.assertNotEqual(previous['path'], updated['path'])
        self.assertEqual(Path(previous['path'], 'Dockerfile').stat().st_mode & 0o777, old_mode)
        self.assertEqual(Path(updated['path'], 'Dockerfile').stat().st_mode & 0o111, 0o111)
        (self.source / 'empty-new-directory').mkdir()
        layout = registry.update('profile', 'sample')
        self.assertEqual(layout['digest'], updated['digest'])
        self.assertNotEqual(layout['path'], updated['path'])
        self.assertTrue(Path(layout['path'], 'empty-new-directory').is_dir())
        self.assertFalse(Path(updated['path'], 'empty-new-directory').exists())
        self.assertFalse(Path(previous['path'], 'empty-new-directory').exists())
        Path(layout['path'], 'Dockerfile').chmod(old_mode)
        with self.assertRaisesRegex(ValueError, 'modified'):
            registry.resolve('profile', 'sample')

    def test_new_library_ancestors_are_persisted_before_mutation(self):
        base = self.root / 'new-parent/new-child/library'
        synced, sync = set(), os.fsync
        def observed(fd):
            info = os.fstat(fd)
            synced.add((info.st_dev,info.st_ino))
            return sync(fd)
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(base)), patch.object(os, 'fsync', side_effect=observed):
            with registry.locked():
                for path in (base, base.parent, base.parent.parent, self.root):
                    info = path.stat()
                    self.assertIn((info.st_dev,info.st_ino),synced)

    def test_failed_ancestor_sync_is_retried_when_created_directories_still_exist(self):
        base = self.root / 'new-parent/new-child/library'
        sync, failed = registry._sync_directory, []
        def interrupted(path):
            if path == base.parent:
                failed.append(path)
                raise OSError('Synthetic initial ancestor sync failure')
            return sync(path)
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(base)):
            with patch.object(registry, '_sync_directory', side_effect=interrupted):
                with self.assertRaisesRegex(OSError, 'ancestor sync failure'):
                    registry.add('profile','sample',str(self.source))
            self.assertTrue(base.is_dir())
            self.assertFalse((base / 'registry.json').exists())
            with patch.object(registry, '_sync_directory', wraps=sync) as repeated:
                registry.add('profile','sample',str(self.source))
            self.assertIn(base.parent, [call.args[0] for call in repeated.call_args_list])
            self.assertIn('sample',registry.installed('profile'))
            self.assertTrue(failed)

    def test_invalid_existing_variant_is_kept_and_never_replaced(self):
        previous = registry.add('profile','sample',str(self.source))
        file = self.source / 'Dockerfile'
        file.chmod(file.stat().st_mode | 0o100)
        variant = Path(previous['path']).with_name(previous['digest'] + '-' + sandbox.build_context_digest(self.source))
        variant.symlink_to(self.root / 'missing-target', target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'must be a regular directory'):
            registry.update('profile','sample')
        self.assertTrue(variant.is_symlink())
        self.assertEqual(registry.installed('profile')['sample'],previous)
        variant.unlink()
        variant.write_text('Keep this existing file.')
        with self.assertRaisesRegex(ValueError, 'must be a regular directory'):
            registry.update('profile','sample')
        self.assertEqual(variant.read_text(),'Keep this existing file.')
        self.assertEqual(registry.installed('profile')['sample'],previous)

    def test_existing_library_below_searchable_unreadable_ancestor_remains_usable(self):
        ancestor = self.root / 'searchable-only'
        base = ancestor / 'user-home/packages'
        base.mkdir(parents=True)
        ancestor.chmod(0o100)
        try:
            self.assertFalse(os.access(ancestor, os.R_OK | os.W_OK))
            with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(base)):
                row = registry.add('profile','sample',str(self.source))
                self.assertEqual(registry.resolve('profile','sample'),Path(row['path']))
                registry.remove('profile','sample')
                self.assertEqual(registry.installed('profile'),{})
        finally:
            ancestor.chmod(0o700)

    def commit(self):
        self.git("add", ".")
        self.git(
            "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "fixture"
        )
        return self.git("rev-parse", "HEAD")

    def cli(self, *args):
        return subprocess.run([sys.executable, '-c', 'from ai_sandbox_factory.cli import main; main()', *args],
                              text=True, capture_output=True, check=False)

    def test_cli_wrong_kind_and_duplicate_point_to_the_git_profile_update(self):
        profile = self.source / 'tools'
        profile.mkdir()
        for path in ('profile.json', 'profile.md', 'Dockerfile'):
            (self.source / path).rename(profile / path)
        self.git('init', '-q', '-b', 'main')
        first = self.commit()
        add = ('profile', 'add', 'reporting', str(self.source), '--subdir', 'tools')
        installed = self.cli(*add)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertIn(first, installed.stdout)
        snap = sandbox.snapshot_profile(sandbox.load_profile('reporting'), self.root / 'state')
        (profile / 'profile.md').write_text('New committed instructions.')
        second = self.commit()

        for args, reason in ((add, 'already registered'),
                             (('provider', 'update', 'reporting'), 'registered as a profile')):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertIn('ai-sandbox-factory profile update reporting', result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertEqual(registry.installed('profile')['reporting']['commit'], first)

        updated = self.cli('profile', 'update', 'reporting')
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertIn(second, updated.stdout)
        row = registry.installed('profile')['reporting']
        self.assertEqual(row['subdir'], 'tools')
        self.assertEqual((Path(row['path']) / 'profile.md').read_text(), 'New committed instructions.')
        self.assertEqual((Path(snap['path']) / 'profile.md').read_text(), 'Use the sample tools.')

    def test_cli_failed_git_update_keeps_registration_and_reports_git_error(self):
        self.git('init', '-q', '-b', 'main')
        first = self.commit()
        self.git('branch', 'review')
        row = registry.add('profile', 'sample', str(self.source), 'review')
        self.git('branch', '-D', 'review')
        failed = self.cli('profile', 'update', 'sample')
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertIn('fatal:', failed.stderr)
        self.assertIn('Check the saved repository access and revision', failed.stderr)
        self.assertNotIn('Traceback', failed.stderr)
        self.assertEqual(row['commit'], first)
        self.assertEqual(registry.installed('profile')['sample'], row)

    def test_git_install_update_and_existing_snapshot_survives_removal(self):
        self.git("init", "-q", "-b", "main")
        first = self.commit()
        row = registry.add("profile", "sample", str(self.source))
        self.assertEqual(row["commit"], first)
        state = self.root / "state"
        state.mkdir()
        snapshot = sandbox.snapshot_profile(sandbox.load_profile("sample"), state)
        (self.source / "profile.md").write_text("Updated tools.")
        second = self.commit()
        self.assertEqual(
            Path(registry.resolve("profile", "sample"), "profile.md").read_text(),
            "Use the sample tools.",
        )
        registry.update("profile", "sample")
        self.assertEqual(registry.installed("profile")["sample"]["commit"], second)
        registry.remove("profile", "sample")
        self.assertEqual(Path(snapshot["path"], "profile.md").read_text(), "Use the sample tools.")
        self.assertEqual(sandbox.tree_digest(Path(snapshot["path"])), snapshot["digest"])
        self.assertFalse((Path(snapshot["path"]) / ".git").exists())

    def test_profile_system_prompt_follows_installed_and_saved_snapshots(self):
        prompt = self.source / registry.PROFILE_PROMPT_FILE
        prompt.write_text('First profile intent.\n')
        registry.add('profile', 'local-alias', str(self.source))
        config = {
            'profile': sandbox.snapshot_profile(sandbox.load_profile('local-alias'), self.root / 'state'),
            'workspace': str(self.root),
            'common': sandbox.common_profile(),
            'network': 'unrestricted',
        }
        prompt.write_text('Replacement profile intent.\n')
        registry.update('profile', 'local-alias')
        state = self.root / 'state'
        sandbox.prepare_options(config, state)
        runtime = state / 'runtime-config/profile-system-prompt.json'
        text = json.loads(runtime.read_text())['text']
        self.assertIn('"sample" profile', text)
        self.assertIn('First profile intent.', text)
        self.assertNotIn('Replacement', text)
        self.assertIn('Follow the user’s request', text)
        self.assertIn('Replacement', registry.profile_system_prompt(registry.resolve('profile', 'local-alias'), 'sample'))

        prompt.unlink()
        registry.update('profile', 'local-alias')
        config['profile'] = sandbox.snapshot_profile(sandbox.load_profile('local-alias'), state)
        sandbox.prepare_options(config, state)
        self.assertEqual(json.loads(runtime.read_text())['text'], '')

    def test_profile_can_allow_named_tools_without_widening_other_permissions(self):
        manifest = json.loads((self.source / 'profile.json').read_text())
        manifest['unreviewed_tools'] = ['configure_strix_model']
        (self.source / 'profile.json').write_text(json.dumps(manifest))
        registry.manifest('profile', self.source)
        profile = sandbox.load_profile(str(self.source))
        self.assertEqual(profile['unreviewed_tools'], ['configure_strix_model'])

        state = self.root / 'unreviewed-state'
        sandbox.prepare_options({
            'profile': profile,
            'common': sandbox.common_profile(),
            'options': {'approval': 'automatic'},
        }, state)
        permissions = json.loads((state / 'runtime-config/permissions.json').read_text())['permission']
        self.assertEqual(permissions['configure_strix_model'], 'allow')
        self.assertEqual(permissions['*'], 'ask')
        self.assertEqual(permissions['browser_session_export'], 'ask')

        for invalid in (['*'], ['ConfigureStrix'], ['configure_strix_model', 'configure_strix_model'], 'configure_strix_model'):
            with self.subTest(invalid=invalid):
                manifest['unreviewed_tools'] = invalid
                (self.source / 'profile.json').write_text(json.dumps(manifest))
                with self.assertRaisesRegex(ValueError, 'unique list of lowercase tool names'):
                    registry.manifest('profile', self.source)

    def test_profile_guide_comes_from_snapshot_and_leaves_workspace_files_alone(self):
        guide = self.source / 'start-here.md'
        guide.write_text('Ask about this project.\n\nUse the included tools.')
        state = self.root / 'state'
        profile = sandbox.snapshot_profile(sandbox.load_profile(str(self.source)), state)
        guide.write_text('A newer guide.')
        workspace = self.root / 'workspace'
        workspace.mkdir()
        existing = workspace / 'START_HERE.md'
        existing.write_text('User instructions')
        sandbox.prepare_options({'profile': profile, 'workspace': str(workspace), 'common': sandbox.common_profile()}, state)
        runtime = json.loads((state / 'runtime-config/profile-guide.json').read_text())
        self.assertEqual(runtime['title'], 'Sample tools')
        self.assertTrue(runtime['text'].startswith('Ask about this project.'))
        self.assertEqual(list(workspace.iterdir()), [existing])
        self.assertEqual(existing.read_text(), 'User instructions')

    def test_research_profile_defaults_are_optional_and_resolve(self):
        from ai_sandbox_factory.sandbox_tui import DEFAULT_SETTINGS, preset

        self.assertNotIn('defaults', sandbox.load_profile('base'))
        self.assertEqual(registry.choices('profile')['deep-research'], 'Deep Web Research')
        for name, web, delegates in [('deep-research', True, True), ('local-knowledge', False, False)]:
            profile = sandbox.load_profile(name)
            draft = preset(name, DEFAULT_SETTINGS, profile['defaults'])
            self.assertEqual(draft['options']['web_access']['enabled'], web)
            self.assertEqual(draft['subagents'], delegates)
            self.assertEqual(draft['options']['knowledge_embedding'], 'off')
            resources = json.loads((Path(profile['path']) / 'resources.json').read_text())
            self.assertEqual(resources['skills'], ['/opt/research-skills/' + name])
            self.assertTrue(registry.profile_guide(profile['path']).startswith('Ask '))
        self.assertFalse(DEFAULT_SETTINGS['subagents'])
        self.assertFalse(preset('base', DEFAULT_SETTINGS)['options']['web_access']['enabled'])

    def test_rejects_invalid_profile_addendum(self):
        prompt = self.source / registry.PROFILE_PROMPT_FILE
        prompt.write_bytes(b'\xff')
        with self.assertRaisesRegex(ValueError, 'valid UTF-8'):
            registry.manifest('profile', self.source)
        prompt.write_text('<!-- /sandbox-profile -->')
        with self.assertRaisesRegex(ValueError, 'reserved Factory marker'):
            registry.manifest('profile', self.source)

    def test_pinned_commit_does_not_follow_branch(self):
        self.git("init", "-q", "-b", "main")
        first = self.commit()
        registry.add("profile", "sample", str(self.source), first)
        (self.source / "profile.md").write_text("changed")
        self.commit()
        self.assertEqual(registry.update("profile", "sample")["commit"], first)

    def test_named_branch_installs_and_updates_without_following_default(self):
        self.git("init", "-q", "-b", "main")
        self.commit()
        self.git("checkout", "-qb", "tools")
        (self.source / "profile.md").write_text("Branch tools.")
        first = self.commit()
        self.git("checkout", "-q", "main")
        row = registry.add("profile", "sample", str(self.source), "tools")
        self.assertEqual(row["commit"], first)
        self.git("checkout", "-q", "tools")
        (self.source / "profile.md").write_text("New branch tools.")
        second = self.commit()
        self.git("checkout", "-q", "main")
        self.assertEqual(registry.update("profile", "sample")["commit"], second)

    def test_failed_update_keeps_previous_registration(self):
        registry.add("profile", "sample", str(self.source))
        before = registry.installed("profile")
        (self.source / "Dockerfile").unlink()
        with self.assertRaises(ValueError):
            registry.update("profile", "sample")
        self.assertEqual(registry.installed("profile"), before)

    def test_rejects_symlinks_mutated_cache_duplicate_and_reserved_names(self):
        (self.source / "link").symlink_to("/etc/passwd")
        with self.assertRaises(ValueError):
            registry.add("profile", "sample", str(self.source))
        (self.source / "link").unlink()
        row = registry.add("profile", "sample", str(self.source))
        with self.assertRaises(ValueError):
            registry.add("profile", "sample", str(self.source))
        with self.assertRaises(ValueError):
            registry.add("profile", "base", str(self.source))
        (Path(row["path"]) / "profile.md").write_text("tampered")
        with self.assertRaises(ValueError):
            registry.resolve("profile", "sample")

    def test_sources_reject_embedded_passwords_and_git_command_transports(self):
        for source in (
            "ext::sh -c whatever",
            "https://token@example.com/repo.git",
            "ssh://user:password@example.com/repo",
            "-bad",
            "file:///etc",
        ):
            with self.subTest(source=source), self.assertRaises(ValueError):
                registry.source_url(source)
        self.assertEqual(
            registry.source_url("git@git.example.com:team/repo.git"),
            "git@git.example.com:team/repo.git",
        )

    def test_monorepo_plugins_install_and_update_independently(self):
        plugin = self.source / "profiles" / "sample"
        plugin.mkdir(parents=True)
        for filename in ("profile.json", "profile.md", "Dockerfile"):
            (self.source / filename).rename(plugin / filename)
        other = self.source / "other"
        other.mkdir()
        (other / "provider.json").write_text(
            json.dumps({"name": "company", "version": 1, "entry": "adapter.mjs"})
        )
        (other / "adapter.mjs").write_text("export async function run() {}")
        (self.source / "README.md").write_text("Repository overview")
        self.git("init", "-q", "-b", "main")
        first = self.commit()
        row = registry.add("profile", "sample", str(self.source), subdir="profiles/sample")
        provider = registry.add("provider", "company", str(self.source), subdir="other")
        registry.add("profile", "pinned", str(self.source), first, subdir="profiles/sample")
        self.assertEqual(row["commit"], first)
        self.assertEqual(row["subdir"], "profiles/sample")
        self.assertEqual(
            {p.name for p in Path(row["path"]).iterdir()},
            {"profile.json", "profile.md", "Dockerfile"},
        )
        self.assertFalse((Path(provider["path"]) / "profiles").exists())
        (plugin / "profile.md").write_text("Updated sample")
        second = self.commit()
        updated = registry.update("profile", "sample")
        self.assertEqual(updated["commit"], second)
        self.assertEqual(updated["subdir"], "profiles/sample")
        self.assertEqual(Path(updated["path"], "profile.md").read_text(), "Updated sample")
        self.assertEqual(registry.installed("provider")["company"], provider)
        self.assertEqual(registry.update("profile", "pinned")["commit"], first)
        (plugin / "Dockerfile").unlink()
        self.commit()
        with self.assertRaises(ValueError):
            registry.update("profile", "sample")
        self.assertEqual(registry.installed("profile")["sample"], updated)

    def test_local_subdirectory_rejects_escape_and_symlink_components(self):
        for path in ("../package", "/tmp", "missing"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                registry.add("profile", "sample", str(self.source), subdir=path)
        (self.source / "link").symlink_to(self.source, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            registry.add("profile", "sample", str(self.source), subdir="link")
        (self.source / "link").unlink()
        row = registry.add("profile", "sample", str(self.root), subdir="package")
        self.assertEqual(row["subdir"], "package")
        self.assertTrue(Path(row["path"], "Dockerfile").exists())

    def test_git_subdirectory_rejects_symlink_escape(self):
        self.git("init", "-q", "-b", "main")
        (self.source / "link").symlink_to(self.root, target_is_directory=True)
        self.commit()
        with self.assertRaisesRegex(ValueError, "symlinks"):
            registry.add("profile", "sample", str(self.source), subdir="link/package")

    def test_cli_passes_subdirectory_to_registry(self):
        with (
            patch(
                "sys.argv",
                [
                    "pi-sandbox-factory",
                    "profile",
                    "add",
                    "sample",
                    str(self.source),
                    "--subdir",
                    "tools/sample",
                ],
            ),
            patch.object(registry, "add", return_value={"name": "sample", "commit": "abc"}) as add,
        ):
            sandbox.main()
        add.assert_called_once_with(
            "profile", "sample", str(self.source), None, subdir="tools/sample"
        )

    def provider(self):
        (self.source / "adapter.mjs").write_text(
            'export async function run(){return {state:"ready",message:"fixture"}}'
        )
        info = {
            "version": 1,
            "name": "sample",
            "entry": "adapter.mjs",
            "settings": {"endpoint": {"type": "text", "network": True}, "key": {"type": "secret"}},
            "network": [],
        }
        (self.source / "provider.json").write_text(json.dumps(info))
        registry.add("provider", "sample", str(self.source))

    def test_provider_snapshots_network_and_secret_boundaries(self):
        self.provider()
        state = self.root / "state"
        state.mkdir()
        values = {"sample": {"endpoint": "https://models.example.com/v1"}}
        rows = model_providers.prepare(values, state)
        config = {"network": "allowlist", "model_providers": rows}
        with self.assertRaises(ValueError):
            model_providers.validate_network(config, [])
        model_providers.validate_network(config, [("models.example.com", 443)])
        with self.assertRaises(ValueError):
            model_providers.prepare({"sample": {"key": "secret"}}, state)
        with self.assertRaises(ValueError):
            model_providers.prepare({"sample": {"unknown": "x"}}, state)
        registry.remove("provider", "sample")
        self.assertTrue(Path(rows[0]["path"], "adapter.mjs").is_file())

    def test_manifest_rejects_external_entry_and_resources(self):
        self.provider()
        info = json.loads((self.source / "provider.json").read_text())
        for changes in (
            {"entry": "../adapter.mjs"},
            {"extensions": ["/etc/example"]},
            {"version": 2},
        ):
            (self.source / "provider.json").write_text(json.dumps(dict(info, **changes)))
            with self.assertRaises(ValueError):
                registry.manifest("provider", self.source)

    def test_builtin_local_and_generic_profile_always_available(self):
        self.assertIn("base", registry.choices("profile"))
        self.assertIn("local", registry.choices("provider"))
        self.assertTrue((registry.resolve("provider", "local") / "adapter.mjs").is_file())

    def test_builtin_resources_work_through_symlinked_installation_paths(self):
        alias = self.root / "lib64"
        alias.symlink_to(Path(registry.__file__).parent, target_is_directory=True)
        with patch.object(registry, "__file__", str(alias / "registry.py")):
            info = registry.manifest("provider", alias / "providers/local")
        self.assertEqual(info["name"], "local")

    def test_provider_selection_changes_image_identity(self):
        config = {"name": "demo", "uid": 1000, "gid": 1000}
        first = sandbox.image_names(config)[0]
        rows = model_providers.prepare({"local": {}}, self.root / "state")
        self.assertNotEqual(first, sandbox.image_names(dict(config, model_providers=rows))[0])

    def test_long_package_names_fit_image_tags_with_distinct_build_stages(self):
        name = 'profile-' + 'a' * 247
        (self.source / 'profile.json').write_text(json.dumps({'name': name}))
        registry.add('profile', name, str(self.source))
        profile = sandbox.load_profile(name)
        config = {'profile': profile, 'uid': 1000, 'gid': 1000}
        dev, _ = sandbox.image_names(config)
        images = {dev, sandbox.stage_image(dev, '-tools'), sandbox.stage_image(dev, '-local-knowledge')}
        self.assertEqual(profile['name'], name)
        self.assertEqual(len(images), 3)
        for image in images:
            self.assertLessEqual(len(image.rsplit(':', 1)[1]), 128)

    def test_provider_update_is_explicit_and_removal_keeps_saved_settings_editable(self):
        self.provider()
        values = {"sample": {"endpoint": "https://models.example.com/v1"}}
        rows = model_providers.prepare(values, self.root / "state")
        (self.source / "adapter.mjs").write_text(
            'export async function run(){return {state:"ready",message:"new"}}'
        )
        registry.update("provider", "sample")
        same = model_providers.prepare(values, self.root / "state", saved=rows)
        self.assertEqual(same[0]["digest"], rows[0]["digest"])
        updated = model_providers.prepare(values, self.root / "state", saved=rows, refresh=True)
        self.assertNotEqual(updated[0]["digest"], rows[0]["digest"])
        registry.remove("provider", "sample")
        values["sample"]["endpoint"] = "https://another.example.com/v1"
        retained = model_providers.prepare(values, self.root / "state", saved=updated, refresh=True)
        self.assertEqual(retained[0]["digest"], updated[0]["digest"])
        self.assertEqual(retained[0]["settings"], values["sample"])

    def test_profile_alias_survives_snapshot(self):
        registry.add("profile", "my-tools", str(self.source))
        saved = sandbox.snapshot_profile(sandbox.load_profile("my-tools"), self.root / "state")
        self.assertEqual(saved["registry_name"], "my-tools")
        self.assertEqual(saved["name"], "sample")

    def test_provider_network_edit_rejected_before_runtime_mutation(self):
        self.provider()
        rows = model_providers.prepare(
            {"sample": {"endpoint": "https://models.example.com/v1"}}, self.root / "state"
        )
        with patch.object(sandbox, "inspect") as inspect:
            with self.assertRaisesRegex(ValueError, "Allow provider destinations"):
                sandbox.update_network(
                    {"network": "allowlist", "model_providers": rows},
                    self.root / "state",
                    "example.com:443",
                )
            inspect.assert_not_called()

    def test_runtime_error_is_not_reported_as_success(self):
        config = {"name": "test", "engine": "podman", "model_providers": [{"name": "sample", "manifest": {}}]}
        with patch.object(
            sandbox,
            "run",
            return_value=subprocess.CompletedProcess(
                [], 0, json.dumps({"state": "error", "message": "Endpoint missing"})
            ),
        ):
            with self.assertRaisesRegex(ValueError, "Endpoint missing"):
                model_providers.configure(config, self.root / 'state')

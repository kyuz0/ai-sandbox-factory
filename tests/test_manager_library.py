"""Library jobs use native registry CAS without borrowing sandbox authority."""
import copy
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import stat
import tempfile
import time
import unittest
from unittest.mock import patch

from ai_sandbox_factory import host_platform, manager_application, manager_jobs, manager_library, manager_lifecycle, prompt_library, registry, sandbox
from ai_sandbox_factory.sandbox_options import write_json


class Library(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-library-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.enterContext(patch.dict(os.environ, {'SANDBOX_REGISTRY_DIR': str(self.root / 'registry')}))
        self.app = manager_application.Application(self.root / 'state')
        self.addCleanup(self.app.close)
        self.sources = {}
        for kind in registry.KINDS:
            source = self.root / kind
            source.mkdir()
            info = {'name': 'fixture-' + kind, 'description': 'Synthetic ' + kind}
            if kind == 'profile':
                (source / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nUSER node\n')
                (source / 'profile.md').write_text('Retained profile guidance.')
            else:
                info['entry'] = 'adapter.mjs'
                (source / 'adapter.mjs').write_text('export async function run(){return {state:"ready",message:"Synthetic"}}\n')
            write_json(source / registry.KINDS[kind], info)
            self.sources[kind] = source
        self.session = 'synthetic paired browser'

    def values(self, kind='provider', name='demo'):
        return {'kind': kind, 'name': name, 'source': str(self.sources[kind]), 'action': 'add', 'ref': '', 'subdir': '.'}

    def review(self, values):
        draft = self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': values})
        result = self.app.library_review({'draft': draft['id'], 'revision': draft['revision']}, self.session)
        return result, {'review': result['id'], 'invocation': secrets.token_hex(16), 'confirmation': result['confirmation']}

    def inline(self, store, job, fd):
        manager_library.execute(store.root, job['id'], os.dup(fd))

    def run_values(self, values):
        review, body = self.review(values)
        with patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            result = self.app.library_apply(body, self.session)
        return review, body, result

    def test_saved_draft_summaries_identify_the_normalized_library_kind(self):
        expected = {}
        for values in ({'name': 'shared'}, self.values('provider', 'shared'),
                       {'kind': 'prompt', 'name': 'shared', 'text': 'Retain these instructions.'}):
            draft = self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': values})
            expected[draft['id']] = (values.get('kind', 'profile'), draft['revision'])
        rows = self.app.library()['drafts']
        self.assertCountEqual([(row['id'], row['kind'], row['revision']) for row in rows],
                              [(key, kind, revision) for key, (kind, revision) in expected.items()])
        self.assertNotIn('Retain these instructions.', json.dumps(rows))

    def test_native_install_update_unregister_preserve_applied_snapshots_and_drafts(self):
        for kind in registry.KINDS:
            with self.subTest(kind=kind):
                values = self.values(kind)
                review, body, installed = self.run_values(values)
                self.assertEqual(installed['status'], 'succeeded', installed)
                saved = registry.installed(kind)['demo']
                snapshot = sandbox.snapshot_profile(saved, self.root / ('applied-' + kind))
                old = sandbox.tree_digest(Path(snapshot['path']))
                file = self.sources[kind] / ('profile.md' if kind == 'profile' else 'adapter.mjs')
                file.write_text(file.read_text() + '\nNew source contents.')
                current = next(row for row in self.app.library()['packages'] if row['kind'] == kind and row['name'] == 'demo')
                _, _, updated = self.run_values(current['values'])
                self.assertEqual(updated['status'], 'succeeded', updated)
                self.assertNotEqual(registry.installed(kind)['demo']['digest'], saved['digest'])
                _, _, removed = self.run_values(current['remove_values'])
                self.assertEqual(removed['status'], 'succeeded', removed)
                self.assertNotIn('demo', registry.installed(kind))
                self.assertEqual(sandbox.tree_digest(Path(snapshot['path'])), old)
                self.assertTrue(self.sources[kind].exists())
                with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Repeated a consumed install')):
                    self.assertEqual(self.app.library_apply(body, self.session)['id'], installed['id'])
                self.assertIn('source', review['values'])
        self.assertEqual(len(self.app.store.list('drafts')), 6)

    def test_prompt_create_edit_remove_keep_full_drafts_and_existing_sandbox_copy(self):
        values = {'kind': 'prompt', 'action': 'add', 'name': 'Research <sources>', 'text': 'Use primary sources.\n\nInclude dates and links.', 'key': ''}
        review, body, result = self.run_values(values)
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(review['registry_dir'], str(registry.root().resolve()))
        key, saved = next(iter(prompt_library.entries().items()))
        state = self.root / 'saved-sandbox'
        prompt_library.assign(state, saved)
        row = next(row for row in self.app.library()['packages'] if row['kind'] == 'prompt')
        edited = {**row['values'], 'name': 'Revised research', 'text': 'Read the original report.\nPreserve this second line.'}
        review, _, result = self.run_values(edited)
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(review['before'], saved)
        self.assertEqual(prompt_library.entries()[key]['text'], edited['text'])
        self.assertEqual(prompt_library.selection(state), saved)
        row = next(row for row in self.app.library()['packages'] if row['kind'] == 'prompt')
        _, _, result = self.run_values(row['remove_values'])
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(prompt_library.entries(), {})
        self.assertEqual(prompt_library.selection(state), saved)
        self.assertEqual(len(self.app.store.list('drafts')), 3)
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed saved instructions')):
            self.assertEqual(self.app.library_apply(body, self.session)['status'], 'succeeded')

    def test_prompt_partial_draft_stale_review_and_native_compare_before_write(self):
        values = {'kind': 'prompt', 'action': 'add', 'name': '', 'text': 'Unfinished\nprivate instructions', 'key': ''}
        draft = self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': values})
        with self.assertRaisesRegex(ValueError, 'Enter a name'):
            self.app.library_review({'draft': draft['id'], 'revision': 1}, self.session)
        self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values']['text'], values['text'])
        key = prompt_library.save('Original', 'Keep these instructions.')
        row = next(row for row in self.app.library()['packages'] if row['kind'] == 'prompt')
        _, body = self.review({**row['values'], 'text': 'Proposed edit.'})
        prompt_library.save('Newer edit', 'Keep the newer instructions.', key)
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            self.app.library_apply(body, self.session)
        current = prompt_library.entries()[key]
        revision = prompt_library.revision(current)
        prompt_library.save('Latest edit', 'Keep the latest instructions.', key)
        for operation in (lambda: prompt_library.save('Old', 'Stale', key, expected=revision),
                          lambda: prompt_library.remove(key, expected=revision)):
            with self.assertRaises(registry.RegistryChanged):
                operation()
        self.assertEqual(prompt_library.entries()[key]['text'], 'Keep the latest instructions.')
        state = self.root / 'saved-sandbox'
        prompt_library.assign(state, current)
        with self.assertRaises(registry.RegistryChanged):
            prompt_library.assign(state, None, expected={'name': 'Stale', 'text': 'Stale'})
        self.assertEqual(prompt_library.selection(state), current)

    def test_prompt_commit_with_lost_native_reply_is_uncertain_and_not_replayed(self):
        values = {'kind': 'prompt', 'action': 'add', 'name': 'Retained after interruption', 'text': 'Keep all of this text.\nSecond line.', 'key': ''}
        _, body = self.review(values)
        save = prompt_library.save
        def lost_reply(name, text, key=None, *, expected=prompt_library._UNREVIEWED, expected_root=None):
            save(name, text, key, expected=expected, expected_root=expected_root)
            raise OSError('Synthetic lost prompt save reply')
        with patch.object(prompt_library, 'save', side_effect=lost_reply), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            result = self.app.library_apply(body, self.session)
        self.assertEqual(result['status'], 'uncertain', result)
        self.assertIn('Synthetic lost prompt save reply', result['error'])
        with patch.object(prompt_library, 'save', side_effect=AssertionError('Duplicated prompt save')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], result['id'])
        self.assertEqual(next(iter(prompt_library.entries().values()))['text'], values['text'])

    def test_prompt_native_write_rejects_retargeted_library_alias(self):
        first, second, alias = (self.root / name for name in ('first-library', 'second-library', 'library-alias'))
        first.mkdir()
        second.mkdir()
        alias.symlink_to(first, target_is_directory=True)
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(alias)):
            key = prompt_library.save('Original', 'Keep the original instructions.')
            write_json(second / prompt_library.LIBRARY_FILE, prompt_library.entries())
            before = (first / prompt_library.LIBRARY_FILE).read_bytes()
            values = next(row['values'] for row in self.app.library()['packages'] if row['kind'] == 'prompt')
            for action in ('add', 'update', 'remove'):
                with self.subTest(action=action):
                    request = ({'kind': 'prompt', 'action': 'add', 'key': '', 'name': 'New add-on', 'text': 'New instructions.'} if action == 'add'
                               else {**values, 'action': action, **({'text': 'Proposed edit.'} if action == 'update' else {})})
                    _, body = self.review(request)
                    owner = prompt_library.remove if action == 'remove' else prompt_library.save
                    def retarget(*args, **kwargs):
                        self.assertEqual(kwargs['expected_root'], str(first.resolve()))
                        alias.unlink()
                        alias.symlink_to(second, target_is_directory=True)
                        return owner(*args, **kwargs)
                    with patch.object(prompt_library, 'remove' if action == 'remove' else 'save', side_effect=retarget), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
                        result = self.app.library_apply(body, self.session)
                    self.assertEqual(result['status'], 'failed', result)
                    self.assertIn('Library directory changed', result['error'])
                    self.assertEqual((first / prompt_library.LIBRARY_FILE).read_bytes(), before)
                    self.assertEqual((second / prompt_library.LIBRARY_FILE).read_bytes(), before)
                    alias.unlink()
                    alias.symlink_to(first, target_is_directory=True)
            self.assertIn(key, prompt_library.entries())

    def test_package_native_actions_refuse_a_retargeted_reviewed_library(self):
        first, second, alias = (self.root / name for name in ('first-library', 'second-library', 'library-alias'))
        first.mkdir()
        second.mkdir()
        alias.symlink_to(first, target_is_directory=True)
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(alias)):
            registry.add('provider', 'demo', str(self.sources['provider']))
            registry.write_registry(second, registry.read_registry(first))
            before = (first / 'registry.json').read_bytes()
            row = next(row for row in self.app.library()['packages'] if row['kind'] == 'provider' and row['name'] == 'demo')
            for action in ('add', 'update', 'remove'):
                with self.subTest(action=action):
                    values = (self.values(name='another') if action == 'add' else
                              row['values'] if action == 'update' else row['remove_values'])
                    _, body = self.review(values)
                    owner = getattr(registry, action)
                    def retarget(*args, **kwargs):
                        self.assertEqual(kwargs['expected_root'], str(first.resolve()))
                        alias.unlink()
                        alias.symlink_to(second, target_is_directory=True)
                        return owner(*args, **kwargs)
                    with patch.object(registry, action, side_effect=retarget), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
                        result = self.app.library_apply(body, self.session)
                    self.assertEqual(result['status'], 'failed', result)
                    self.assertIn('Library directory changed', result['error'])
                    self.assertEqual((first / 'registry.json').read_bytes(), before)
                    self.assertEqual((second / 'registry.json').read_bytes(), before)
                    alias.unlink()
                    alias.symlink_to(first, target_is_directory=True)

    def test_package_postcommit_sync_failure_is_uncertain_without_replay(self):
        registry.add('provider', 'demo', str(self.sources['provider']))
        for action in ('add', 'update', 'remove'):
            with self.subTest(action=action):
                if action == 'update':
                    (self.sources['provider'] / 'adapter.mjs').write_text('New provider package bytes.')
                row = next(row for row in self.app.library()['packages'] if row['kind'] == 'provider' and row['name'] == 'demo')
                values = self.values(name='another') if action == 'add' else row['values'] if action == 'update' else row['remove_values']
                _, body = self.review(values)
                sync, writes = os.fsync, []
                base = registry.root().resolve()
                registered = registry.read_registry(base)
                inode = base.stat()
                def fail_after_commit(fd):
                    info = os.fstat(fd)
                    if (info.st_dev,info.st_ino) == (inode.st_dev,inode.st_ino) and registry.read_registry(base) != registered:
                        writes.append(True)
                        raise OSError('Synthetic post-registration directory sync failure')
                    return sync(fd)
                with patch.object(os, 'fsync', side_effect=fail_after_commit), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
                    result = self.app.library_apply(body, self.session)
                self.assertTrue(writes)
                self.assertEqual(result['status'], 'uncertain', result)
                self.assertIn('post-registration directory sync failure', result['error'])
                self.assertEqual(result['steps'][0]['status'], 'uncertain')
                with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed an uncertain package mutation')):
                    self.assertEqual(self.app.library_apply(body, self.session)['id'], result['id'])
                current = registry.read_registry(base)['provider']
                if action == 'remove':
                    self.assertNotIn('demo', current)
                else:
                    self.assertTrue(Path(current[values['name']]['path']).is_dir())

    def test_postcommit_uncertainty_does_not_depend_on_rereading_the_same_library(self):
        base = registry.root().resolve()
        base.mkdir()
        second = self.root / 'different-library'
        second.mkdir()
        registry.write_registry(second, {})
        _, body = self.review(self.values())
        inode, sync = base.stat(), os.fsync
        def switch_after_replacement(fd):
            info = os.fstat(fd)
            if (info.st_dev,info.st_ino) == (inode.st_dev,inode.st_ino) and registry.read_registry(base).get('provider',{}).get('demo'):
                os.environ['SANDBOX_REGISTRY_DIR'] = str(second)
                raise OSError('Synthetic post-replacement sync failure with changed Library')
            return sync(fd)
        with patch.object(os, 'fsync', side_effect=switch_after_replacement), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            result = self.app.library_apply(body, self.session)
        self.assertEqual(result['status'], 'uncertain', result)
        self.assertIn('registration was replaced', result['error'])
        self.assertIn('demo', registry.read_registry(base)['provider'])
        self.assertEqual(registry.read_registry(second), {})
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed an uncertain write against a new Library')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], result['id'])

    def test_prompt_directory_sync_failure_keeps_committed_instructions_and_uncertain_job(self):
        with registry.locked() as base:
            inode = base.stat().st_ino
        _, body = self.review({'kind': 'prompt', 'action': 'add', 'name': 'Durable notes', 'text': 'Keep these instructions.', 'key': ''})
        sync = os.fsync
        def fail_directory(fd):
            info = os.fstat(fd)
            if stat.S_ISDIR(info.st_mode) and info.st_ino == inode and (registry.root() / prompt_library.LIBRARY_FILE).is_file():
                raise OSError('Synthetic prompt directory sync failure')
            return sync(fd)
        with patch.object(os, 'fsync', side_effect=fail_directory), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            result = self.app.library_apply(body, self.session)
        self.assertEqual(result['status'], 'uncertain', result)
        self.assertIn('directory sync failure', result['error'])
        self.assertEqual(next(iter(prompt_library.entries().values()))['text'], 'Keep these instructions.')
        with patch.object(prompt_library, 'save', side_effect=AssertionError('Replayed an uncertain write')):
            self.assertEqual(self.app.library_apply(body, self.session)['id'], result['id'])

    def test_prompt_duplicate_names_are_known_refusals_and_legacy_keys_remain_data(self):
        with registry.locked() as base:
            write_json(base / prompt_library.LIBRARY_FILE, {'legacy / literal key': {'name': 'Original', 'text': 'Keep legacy instructions.'}})
        row = next(row for row in self.app.library()['packages'] if row['kind'] == 'prompt')
        self.assertEqual(row['values']['key'], 'legacy / literal key')
        _, _, result = self.run_values({**row['values'], 'text': 'Updated legacy instructions.'})
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(prompt_library.entries()['legacy / literal key']['text'], 'Updated legacy instructions.')
        with self.assertRaisesRegex(prompt_library.InvalidPrompt, 'already exists'):
            self.review({'kind': 'prompt', 'action': 'add', 'name': 'ORIGINAL', 'text': 'Duplicate', 'key': ''})
        _, body = self.review({'kind': 'prompt', 'action': 'add', 'name': 'Concurrent name', 'text': 'My proposed instructions.', 'key': ''})
        save = prompt_library.save
        def competing_save(name, text, key=None, *, expected=prompt_library._UNREVIEWED, expected_root=None):
            save(name, 'Keep the competing instructions.')
            return save(name, text, key, expected=expected, expected_root=expected_root)
        with patch.object(prompt_library, 'save', side_effect=competing_save), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
            result = self.app.library_apply(body, self.session)
        self.assertEqual(result['status'], 'failed', result)
        self.assertIn('already exists', result['error'])
        self.assertIn('Keep the competing instructions.', [row['text'] for row in prompt_library.entries().values()])
        with registry.locked() as base:
            write_json(base / prompt_library.LIBRARY_FILE, {'': {'name': 'Preserve', 'text': 'Keep these instructions.'}})
        raw = (base / prompt_library.LIBRARY_FILE).read_bytes()
        with self.assertRaisesRegex(ValueError, 'empty entry ID'):
            prompt_library.entries()
        self.assertEqual((base / prompt_library.LIBRARY_FILE).read_bytes(), raw)

    def test_url_credentials_are_rejected_in_drafts_reviews_and_legacy_metadata(self):
        for source in ('https://token@host.test/repo', 'HTTPS://name:synthetic-secret@host.test/repo',
                       'hTtPs://token@host.test/repo', 'ssh://git:synthetic-secret@host.test/repo',
                       'https://host.test/repo?token=synthetic-secret', ' HTTPS://name:synthetic-secret@host.test/repo',
                       'git+https://token@host.test/repo', 'user:secret@host.test:org/repo.git',
                       'https://user:synthetic-secret', 'ssh://git:synthetic-secret',
                       ' https:/user:synthetic-secret@host.test/repo',
                       'ssh:/git:synthetic-secret@host.test/repo',
                       'git+https:/user:synthetic-secret@host.test/repo'):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, 'cannot be saved'):
                self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': {**self.values(), 'source': source}})
        self.assertEqual(self.app.store.list('drafts'), [])
        for source in ('git@host.test:org/repo.git', 'ssh://git@host.test/org/repo.git', 'unfinished source',
                       'https://host.test:8443/org', 'ssh://git@host.test:2222/org/repo.git',
                       'https://host.test/org/repo@version', str(self.sources['provider'])):
            manager_library.safe_values({**self.values(), 'source': source})
        row = registry.add('provider', 'legacy', str(self.sources['provider']))
        for source in ('HTTPS://token@host.test/repo', 'https://user:synthetic-secret',
                       ' https:/user:synthetic-secret@host.test/repo'):
            with registry.locked() as base:
                data = registry.read_registry(base)
                data['provider']['legacy']['source'] = source
                registry.write_registry(base, data)
            metadata = self.app.library()
            self.assertNotIn('token@', json.dumps(metadata))
            self.assertNotIn('synthetic-secret', json.dumps(metadata))
            legacy = next(row for row in metadata['packages'] if row['name'] == 'legacy')
            self.assertIn('hidden', legacy['error'])
        _, _, removed = self.run_values(legacy['remove_values'])
        self.assertEqual(removed['status'], 'succeeded')
        self.assertTrue(Path(row['path']).is_dir())

    def test_registry_revision_is_checked_inside_native_mutation_lock(self):
        for kind in registry.KINDS:
            expected = registry.registration_revision(kind, 'demo')
            first = registry.add(kind, 'demo', str(self.sources[kind]), expected=expected)
            for action in ('add', 'update', 'remove'):
                with self.subTest(kind=kind, action=action), patch.object(registry, 'export', side_effect=AssertionError('Fetched before registration guard')):
                    with self.assertRaises(registry.RegistryChanged):
                        if action == 'add':
                            registry.add(kind, 'demo', str(self.sources[kind]), expected=expected)
                        else:
                            getattr(registry, action)(kind, 'demo', expected=expected)
                self.assertEqual(registry.installed(kind)['demo'], first)

    def test_review_uses_one_snapshot_and_refuses_successor_registration(self):
        registry.add('provider', 'demo', str(self.sources['provider']))
        values = next(row['remove_values'] for row in self.app.library()['packages'] if row['name'] == 'demo')
        original = registry.read_registry
        before = original(registry.root())
        expected = registry.registration_revision('provider', 'demo', data=before)
        changed = False
        def replace_after_read(base):
            nonlocal changed
            result = original(base)
            if not changed:
                changed = True
                (self.sources['provider'] / 'adapter.mjs').write_text('Replacement source')
                registry.update('provider', 'demo')
            return result
        draft = self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': values})
        with patch.object(registry, 'read_registry', side_effect=replace_after_read):
            review = self.app.library_review({'draft': draft['id'], 'revision': draft['revision']}, self.session)
        saved = self.app.store.get('reviews', review['id'])
        self.assertEqual(saved['revision'], expected)
        with patch.object(manager_lifecycle, 'launch') as launch, self.assertRaisesRegex(ValueError, 'changed after review'):
            self.app.library_apply({'review': review['id'], 'invocation': secrets.token_hex(16), 'confirmation': 'demo'}, self.session)
        launch.assert_not_called()

    def test_reviewed_local_directory_target_is_checked_again_at_export(self):
        review, body = self.review(self.values())
        source = self.sources['provider']
        original = source.with_name('original-provider')
        source.rename(original)
        replacement = self.root / 'replacement'
        replacement.mkdir()
        source.symlink_to(replacement, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'changed directory targets'):
            self.app.library_apply(body, self.session)
        with self.assertRaisesRegex(ValueError, 'changed directory targets'):
            registry.add('provider', 'demo', str(source), expected=registry.registration_revision('provider', 'demo'), expected_source=str(source))
        with self.assertRaisesRegex(ValueError, 'changed directory targets'):
            registry.export(str(source), self.root / 'exported', expected_source=str(source))
        self.assertEqual(registry.installed('provider'), {})
        self.assertFalse((self.root / 'exported').exists())

    def test_manifest_cannot_import_an_unreviewed_host_folder(self):
        private = self.root / 'private-host-folder'
        private.mkdir()
        (private / 'secret.txt').write_text('synthetic-private-host-file')
        info = json.loads((self.sources['profile'] / 'profile.json').read_text())
        info['git_source'] = str(private)
        write_json(self.sources['profile'] / 'profile.json', info)
        _, _, result = self.run_values(self.values('profile'))
        self.assertEqual(result['status'], 'failed', result)
        self.assertIn('local dependency folder', result['error'])
        self.assertEqual(registry.installed('profile'), {})
        self.assertFalse(any(path.name == 'secret.txt' for path in registry.root().rglob('*')))
        self.assertEqual((private / 'secret.txt').read_text(), 'synthetic-private-host-file')
        info['git_source'] = private.as_uri()
        write_json(self.sources['profile'] / 'profile.json', info)
        _, _, result = self.run_values(self.values('profile'))
        self.assertEqual(result['status'], 'failed')
        self.assertIn('custom Git transports are not supported', result['error'])
        self.assertEqual(registry.installed('profile'), {})
        self.assertFalse(any(path.name == 'secret.txt' for path in registry.root().rglob('*')))

    def test_blank_sources_are_drafts_only_and_canonical_sources_are_visible(self):
        for value in ('', ' '):
            draft = self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': {**self.values(), 'source': value}})
            with self.subTest(value=value), self.assertRaises(ValueError), patch.object(registry, 'export', side_effect=AssertionError('Imported the current working directory')):
                self.app.library_review({'draft': draft['id'], 'revision': draft['revision']}, self.session)
            self.assertEqual(self.app.draft(draft['id'])['sections'][0]['values']['source'], value)
        with self.assertRaisesRegex(ValueError, 'control characters'):
            self.app.library_draft({'id': secrets.token_hex(16), 'revision': 0, 'values': {**self.values(), 'source': '\t'}})
        alias = self.root / 'provider-alias'
        alias.symlink_to(self.sources['provider'], target_is_directory=True)
        review, _ = self.review({**self.values(), 'source': str(alias)})
        self.assertEqual(review['values']['source'], str(self.sources['provider']))
        self.assertEqual(review['resolved_source'], '')
        root_review, _ = self.review({**self.values(), 'subdir': ''})
        self.assertEqual(root_review['values']['subdir'], '.')

    def test_reviewed_local_copy_rejects_links_introduced_after_validation(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'adapter.mjs').write_text('synthetic-outside-bytes')
        write_json(outside / 'provider.json', {'name': 'outside', 'entry': 'adapter.mjs'})
        for target in ('file', 'directory', 'root'):
            with self.subTest(target=target):
                source = self.root / ('selected-' + target)
                shutil.copytree(self.sources['provider'], source)
                if target == 'directory':
                    (source / 'nested').mkdir()
                    (source / 'adapter.mjs').rename(source / 'nested' / 'adapter.mjs')
                    write_json(source / 'provider.json', {'name': 'fixture-provider', 'entry': 'nested/adapter.mjs'})
                _, body = self.review({**self.values(name=target), 'source': str(source)})
                original = registry.safe_tree
                changed = False
                def replace_after_validation(path):
                    nonlocal changed
                    original(path)
                    if changed:
                        return
                    changed = True
                    if target == 'file':
                        (source / 'adapter.mjs').unlink()
                        (source / 'adapter.mjs').symlink_to(outside / 'adapter.mjs')
                    elif target == 'directory':
                        (source / 'nested').rename(source / 'old-nested')
                        (source / 'nested').symlink_to(outside, target_is_directory=True)
                    else:
                        source.rename(source.with_name(source.name + '-original'))
                        source.symlink_to(outside, target_is_directory=True)
                with patch.object(registry, 'safe_tree', side_effect=replace_after_validation), patch.object(manager_lifecycle, 'launch', side_effect=self.inline):
                    result = self.app.library_apply(body, self.session)
                self.assertTrue(changed)
                self.assertEqual(result['status'], 'failed', result)
                self.assertTrue('symbolic link' in result['error'] or 'Too many levels' in result['error'] or 'Not a directory' in result['error'], result)
                self.assertNotIn(target, registry.installed('provider'))
                self.assertFalse(any(path.name == 'adapter.mjs' and path.read_text() == 'synthetic-outside-bytes' for path in registry.root().rglob('*') if path.is_file() and not path.is_symlink()))

    def test_invalid_manifest_failure_keeps_registration_and_allows_fresh_retry(self):
        registry.add('provider', 'demo', str(self.sources['provider']))
        previous = copy.deepcopy(registry.installed('provider')['demo'])
        values = next(row['values'] for row in self.app.library()['packages'] if row['name'] == 'demo')
        manifest = self.sources['provider'] / 'provider.json'
        valid = manifest.read_text()
        manifest.write_text('{not json')
        _, _, result = self.run_values(values)
        self.assertEqual(result['status'], 'failed', result)
        self.assertIn('line 1', result['error'])
        self.assertIn('Correct the provider manifest', result['error'])
        self.assertEqual(registry.installed('provider')['demo'], previous)
        manifest.write_text(valid)
        _, _, retried = self.run_values(values)
        self.assertEqual(retried['status'], 'succeeded', retried)

    def test_builtins_wrong_session_and_missing_remove_confirmation_are_refused(self):
        for name in ('local', 'base'):
            kind = 'provider' if name == 'local' else 'profile'
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'built in'):
                self.review({**self.values(kind), 'name': name})
        _, _, added = self.run_values(self.values())
        self.assertEqual(added['status'], 'succeeded')
        remove = next(row['remove_values'] for row in self.app.library()['packages'] if row['name'] == 'demo')
        _, body = self.review(remove)
        for session, confirmation in (('other browser', 'demo'), (self.session, '')):
            with self.subTest(session=session), self.assertRaises(ValueError):
                self.app.library_apply({**body, 'confirmation': confirmation}, session)
        self.assertIn('demo', registry.installed('provider'))

    def test_custom_sources_cannot_shadow_a_builtin_package(self):
        module = self.root / 'factory-code' / 'registry.py'
        builtin = module.parent / 'profiles' / 'fixed'
        builtin.mkdir(parents=True)
        with patch.object(registry, '__file__', str(module)):
            with self.assertRaisesRegex(ValueError, 'built in'):
                self.review({**self.values('profile'), 'name': 'fixed'})
            with self.assertRaisesRegex(ValueError, 'built-in package'):
                registry.add('profile', 'fixed', str(self.sources['profile']))
        self.assertEqual(registry.installed('profile'), {})

    def test_metadata_and_job_observation_do_not_take_the_native_registry_lock(self):
        _, body = self.review(self.values())
        with patch.object(manager_lifecycle, 'launch'):
            job = self.app.library_apply(body, self.session)
        with manager_lifecycle.claim(self.app.store, job['id']), registry.locked():
            with patch.object(registry, 'locked', side_effect=AssertionError('Read attempted the held native registry lock')):
                self.assertEqual(self.app.job(job['id'])['status'], 'admitted')
                self.assertTrue(self.app.library()['packages'])
        self.assertEqual(self.app.job(job['id'])['status'], 'uncertain')
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed uncertain job')):
            self.assertEqual(self.app.library_apply(body, self.session)['status'], 'uncertain')

    def test_detached_worker_has_no_sandbox_authority_and_death_does_not_replay(self):
        _, body = self.review(self.values())
        children = []
        original = host_platform.reap_background
        def retain(process):
            children.append(process)
            original(process)
        with registry.locked(), patch.object(host_platform, 'reap_background', side_effect=retain), patch.object(manager_lifecycle.operation_locks, 'factory_child', side_effect=AssertionError('Library inherited sandbox authority')):
            job = self.app.library_apply(body, self.session)
            self.assertEqual(len(children), 1)
            process = children[0]
            try:
                deadline = time.monotonic() + 20
                while self.app.job(job['id'])['status'] != 'running':
                    self.assertIsNone(process.poll(), 'Library worker exited before acquiring its native mutation')
                    self.assertLess(time.monotonic(), deadline, self.app.job(job['id']))
                    time.sleep(.02)
            finally:
                if process.poll() is None:
                    os.kill(process.pid, signal.SIGKILL)
                process.wait(20)
        self.assertEqual(self.app.job(job['id'])['status'], 'uncertain')
        self.assertEqual(registry.installed('provider'), {})
        with patch.object(manager_lifecycle, 'launch', side_effect=AssertionError('Replayed killed worker')):
            self.assertEqual(self.app.library_apply(body, self.session)['status'], 'uncertain')


if __name__ == '__main__':
    unittest.main()

"""Portable package bytes, diagnostics and staging ownership without an engine."""
import hashlib
import errno
import io
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

from ai_sandbox_factory import sandbox, settings_archive as archive


class SettingsArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.profile = self.root / 'sender' / 'software'
        self.profile.mkdir(parents=True)
        (self.profile / 'profile.json').write_text(json.dumps({'name': 'portable', 'version': 1}))
        (self.profile / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n')
        (self.profile / 'profile.md').write_text('Synthetic software instructions.\n')
        (self.profile / '.env').write_text('EXAMPLE=synthetic\n')
        (self.profile / 'id_rsa').write_text('Synthetic author-selected fixture, not a credential.\n')
        (self.profile / 'Résumé scripts').mkdir()
        (self.profile / 'Résumé scripts' / 'run.sh').write_text('#!/bin/sh\nprintf fixture\n')
        (self.profile / 'Résumé scripts' / 'run.sh').chmod(0o751)
        (self.profile / 'empty folder').mkdir(mode=0o750)
        (self.profile / '.git').mkdir()
        (self.profile / '.git' / 'selected-source').write_text('Synthetic user-selected content')
        (self.profile / '__pycache__').mkdir()
        (self.profile / '__pycache__' / 'fixture').write_bytes(b'not python bytecode')
        provider = self.root / 'sender' / 'provider'
        provider.mkdir()
        manifest = {'version': 1, 'name': 'example-models', 'entry': 'run.mjs', 'settings': {}}
        (provider / 'provider.json').write_text(json.dumps(manifest))
        (provider / 'run.mjs').write_text('export async function run() {}\n')
        skill = self.root / 'sender' / 'skill'
        skill.mkdir()
        (skill / 'SKILL.md').write_text('---\nname: fixture-skill\ndescription: Synthetic skill\n---\nRead fixture files.\n')
        self.inputs = {
            'profile': {'name': 'portable', 'path': str(self.profile), 'digest': sandbox.tree_digest(self.profile)},
            'model_providers': [{'name': 'local', 'settings': {}},
                                {'name': 'example-models', 'path': str(provider),
                                 'digest': sandbox.tree_digest(provider), 'manifest': manifest, 'settings': {}}],
            'extra_skills': [{'name': 'fixture-skill', 'path': str(skill), 'digest': sandbox.tree_digest(skill),
                              'description': 'Synthetic skill'}],
            'connector_manifests': {}, 'website_groups': {}, 'advisors': {},
        }
        self.settings = {'primary_agent': 'pi', 'network': 'allowlist', 'allowlist': '', 'options': {'browser': False}}
        self.requirements = {'extra_folders': [{'name': 'reports', 'read_only': True}]}
        self.path = self.root / 'settings.zip'

    def write(self, path=None):
        return archive.write_settings(path or self.path, self.settings, self.inputs, self.requirements,
                                      notices=['Synthetic default model is unset.'])

    def rewrite(self, modify=None, extra=(), omit=()):
        with zipfile.ZipFile(self.path) as source:
            rows = [(info, source.read(info)) for info in source.infolist() if info.filename not in omit]
        if modify:
            rows = modify(rows)
        with warnings.catch_warnings(), zipfile.ZipFile(self.path, 'w') as output:
            warnings.simplefilter('ignore', UserWarning)
            for info, data in (*rows, *extra):
                output.writestr(info, data)

    def document_change(self, change):
        def modify(rows):
            result = []
            for info, data in rows:
                if info.filename == archive.DOCUMENT:
                    document = json.loads(data)
                    change(document)
                    data = json.dumps(document).encode()
                result.append((info, data))
            return result
        self.rewrite(modify)

    def reject_without_staging(self, pattern):
        staging = self.root / 'rejected-staging'
        staging.mkdir(exist_ok=True)
        real = tempfile.TemporaryDirectory
        with patch.object(archive.tempfile, 'TemporaryDirectory', side_effect=lambda **kwargs: real(dir=staging, **kwargs)):
            with self.assertRaisesRegex(ValueError, pattern):
                archive.open_settings(self.path)
        self.assertEqual(list(staging.iterdir()), [])

    def test_roundtrip_retains_source_files_modes_empty_folders_and_public_values(self):
        digest = self.write()
        with zipfile.ZipFile(self.path) as saved:
            document_text = saved.read(archive.DOCUMENT).decode()
            self.assertNotIn(str(self.root), document_text)
        with archive.open_settings(self.path, expected_digest=digest) as opened:
            profile = Path(opened.inputs['profile']['path'])
            self.assertEqual(opened.settings, self.settings)
            self.assertEqual(opened.requirements, self.requirements)
            self.assertEqual(opened.notices, ['Synthetic default model is unset.'])
            self.assertEqual(opened.digest, hashlib.sha256(self.path.read_bytes()).hexdigest())
            for file in self.profile.rglob('*'):
                other = profile / file.relative_to(self.profile)
                self.assertEqual(file.is_dir(), other.is_dir())
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), stat.S_IMODE(other.stat().st_mode))
                if file.is_file():
                    self.assertEqual(file.read_bytes(), other.read_bytes())
            self.assertNotIn('path', opened.inputs['model_providers'][0])
            self.assertEqual(Path(opened.inputs['model_providers'][1]['path']).joinpath('run.mjs').read_text(),
                             'export async function run() {}\n')
            self.assertTrue(Path(opened.inputs['extra_skills'][0]['path']).joinpath('SKILL.md').is_file())
        self.assertFalse(profile.exists())

    def test_deterministic_path_and_stream_exports(self):
        first = self.write()
        for file in self.profile.rglob('*'):
            os.utime(file, (1234567890, 1234567890))
        stream = io.BytesIO()
        second = self.write(stream)
        self.assertEqual(first, second)
        self.assertEqual(self.path.read_bytes(), stream.getvalue())

    def test_no_overwrite_including_dangling_symlink(self):
        self.path.write_text('keep existing file')
        with self.assertRaisesRegex(ValueError, 'already exists.*another filename'):
            self.write()
        self.assertEqual(self.path.read_text(), 'keep existing file')
        self.path.unlink()
        self.path.symlink_to(self.root / 'missing')
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.write()
        self.assertTrue(self.path.is_symlink())

    def test_atomic_failure_keeps_destination_absent_and_stream_untouched(self):
        (self.profile / 'bad-link').symlink_to('/etc/passwd')
        for output in (self.path, io.BytesIO(b'unchanged')):
            with self.subTest(output=type(output)), self.assertRaisesRegex(ValueError, 'bad-link.*symbolic links'):
                self.write(output)
            if isinstance(output, io.BytesIO):
                self.assertEqual(output.getvalue(), b'unchanged')
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.root.glob('.settings.zip-*.tmp')), [])

    def test_destination_race_does_not_replace_another_export(self):
        original = os.link
        def create_before_link(source, target):
            Path(target).write_text('another writer')
            return original(source, target)
        with patch.object(archive.os, 'link', side_effect=create_before_link), self.assertRaisesRegex(ValueError, 'already exists'):
            self.write()
        self.assertEqual(self.path.read_text(), 'another writer')
        self.assertEqual(list(self.root.glob('.settings.zip-*.tmp')), [])

    def test_filesystems_without_hard_links_use_exclusive_private_output(self):
        expected = io.BytesIO()
        digest = self.write(expected)
        with patch.object(archive.os, 'link', side_effect=OSError(errno.EOPNOTSUPP, 'Hard links are unsupported')):
            self.assertEqual(self.write(), digest)
        self.assertEqual(self.path.read_bytes(), expected.getvalue())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        with archive.open_settings(self.path) as opened:
            self.assertEqual(opened.settings, self.settings)

    def test_exclusive_fallback_failure_removes_only_its_incomplete_output(self):
        def partial_copy(source, target, length):
            target.write(b'partial export')
            raise OSError(errno.ENOSPC, 'No space left on device')
        with patch.object(archive.os, 'link', side_effect=OSError(errno.EOPNOTSUPP, 'Hard links are unsupported')), \
                patch.object(archive.shutil, 'copyfileobj', side_effect=partial_copy), \
                self.assertRaisesRegex(ValueError, 'Cannot export settings.*No space left on device'):
            self.write()
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.root.glob('.settings.zip-*.tmp')), [])

    def test_failed_fallback_does_not_delete_a_replacement_output(self):
        def replaced_copy(source, target, length):
            target.write(b'incomplete export')
            self.path.unlink()
            self.path.write_text('replacement owned by another writer')
            raise OSError(errno.ENOSPC, 'No space left on device')
        with patch.object(archive.os, 'link', side_effect=OSError(errno.EOPNOTSUPP, 'Hard links are unsupported')), \
                patch.object(archive.shutil, 'copyfileobj', side_effect=replaced_copy), \
                self.assertRaisesRegex(ValueError, 'Cannot export settings.*No space left on device'):
            self.write()
        self.assertEqual(self.path.read_text(), 'replacement owned by another writer')

    def test_exclusive_fallback_respects_concurrent_destination_and_real_permission_errors(self):
        def another_writer(source, target):
            Path(target).write_text('concurrent export')
            raise OSError(errno.EOPNOTSUPP, 'Hard links are unsupported')
        with patch.object(archive.os, 'link', side_effect=another_writer), self.assertRaisesRegex(ValueError, 'already exists'):
            self.write()
        self.assertEqual(self.path.read_text(), 'concurrent export')
        self.path.unlink()
        with patch.object(archive.os, 'link', side_effect=PermissionError(errno.EACCES, 'Permission denied')), \
                self.assertRaisesRegex(ValueError, 'Cannot export settings.*Permission denied'):
            self.write()
        self.assertFalse(self.path.exists())

    def test_file_changing_during_export_does_not_publish_partial_archive(self):
        original = archive._copy
        def change_after_read(source, target):
            digest = original(source, target)
            with (self.profile / '.env').open('a') as changed:
                changed.write('CHANGED=yes\n')
            return digest
        with patch.object(archive, '_copy', side_effect=change_after_read), self.assertRaisesRegex(ValueError, 'changed while being read'):
            self.write()
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.root.glob('.settings.zip-*.tmp')), [])

    def test_stage_is_independent_of_sender_files_archive_and_registry(self):
        digest = self.write()
        opened = archive.open_settings(self.path, digest)
        self.addCleanup(opened.close)
        staged = Path(opened.inputs['profile']['path'])
        expected = (staged / 'Dockerfile').read_bytes()
        shutil.rmtree(self.root / 'sender')
        self.path.write_bytes(b'replaced after review')
        self.assertEqual((staged / 'Dockerfile').read_bytes(), expected)
        opened.close()
        opened.close()
        self.assertFalse(staged.exists())
        with self.assertRaisesRegex(ValueError, 'closed'):
            opened.__enter__()
        with self.assertRaisesRegex(ValueError, 'closed'):
            opened.require_open()

    def test_readonly_and_special_modes_roundtrip_and_cleanup(self):
        readonly = self.profile / 'readonly'
        readonly.mkdir()
        (readonly / 'file').write_text('Readable without write permission')
        (readonly / 'file').chmod(0o444)
        readonly.chmod(0o555)
        script = self.profile / 'Résumé scripts' / 'run.sh'
        script.chmod(0o4751)
        (self.profile / 'empty folder').chmod(0o2750)
        self.inputs['profile']['digest'] = sandbox.tree_digest(self.profile)
        self.write()
        with archive.open_settings(self.path) as opened:
            staged = Path(opened.inputs['profile']['path'])
            for path in (readonly, readonly / 'file', script, self.profile / 'empty folder'):
                restored = staged / path.relative_to(self.profile)
                self.assertEqual(stat.S_IMODE(restored.stat().st_mode), stat.S_IMODE(path.stat().st_mode))
            self.assertEqual((staged / 'readonly/file').read_text(), 'Readable without write permission')
        self.assertFalse(staged.exists())

    def test_filesystem_that_cannot_restore_modes_reports_actual_permissions_and_cleans(self):
        self.write()
        original = Path.chmod
        def changed_mode(path, mode, *args, **kwargs):
            if path.name == 'run.sh':
                mode = 0o644
            return original(path, mode, *args, **kwargs)
        with patch.object(Path, 'chmod', changed_mode):
            self.reject_without_staging('Cannot restore settings package permissions 0o0751.*retained 0o0644')

    def test_expected_digest_rejects_changed_archive(self):
        digest = self.write()
        self.path.write_bytes(self.path.read_bytes() + b'new bytes')
        with self.assertRaisesRegex(ValueError, 'changed since review.*Review the current file'):
            archive.open_settings(self.path, digest)

    def test_cleanup_on_caller_exception_and_on_invalid_input(self):
        self.write()
        with self.assertRaisesRegex(RuntimeError, 'caller failure'):
            with archive.open_settings(self.path) as opened:
                staged = Path(opened.inputs['profile']['path'])
                raise RuntimeError('caller failure')
        self.assertFalse(staged.exists())
        staging = self.root / 'staging'
        staging.mkdir()
        self.path.write_bytes(b'not a zip')
        real = tempfile.TemporaryDirectory
        with patch.object(archive.tempfile, 'TemporaryDirectory', side_effect=lambda **kwargs: real(dir=staging, **kwargs)):
            with self.assertRaisesRegex(ValueError, 'Cannot import settings.*not a zip file'):
                archive.open_settings(self.path)
        self.assertEqual(list(staging.iterdir()), [])

    def test_rejects_unknown_descriptor_metadata_without_exporting_host_paths(self):
        for target, field in ((self.inputs, 'workspace'), (self.inputs['profile'], 'registry_name'),
                              (self.inputs['extra_skills'][0], 'repo'),
                              (self.inputs['model_providers'][1], 'source')):
            target[field] = str(self.root)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'unsupported fields: ' + field):
                self.write()
            target.pop(field)
            self.assertFalse(self.path.exists())

    def test_provenance_is_path_free_and_roundtrips(self):
        for key, value in (('customized_from', {'name': 'base', 'digest': '0123456789abcdef'}),
                           ('import_origin', {'name': 'base', 'factory_version': '1.2.3', 'matched_installed': False})):
            self.inputs['profile'][key] = value
            self.write()
            with archive.open_settings(self.path) as opened:
                self.assertEqual(opened.inputs['profile'][key], value)
            self.inputs['profile'].pop(key)
            self.path.unlink()

    def test_case_distinct_names_supported_on_case_sensitive_filesystem(self):
        (self.profile / 'Case').write_text('upper')
        (self.profile / 'case').write_text('lower')
        if (self.profile / 'Case').read_text() != 'upper':
            self.skipTest('Fixture filesystem does not support case-distinct files')
        self.inputs['profile']['digest'] = sandbox.tree_digest(self.profile)
        self.write()
        with archive.open_settings(self.path) as opened:
            profile = Path(opened.inputs['profile']['path'])
            self.assertEqual((profile / 'Case').read_text(), 'upper')
            self.assertEqual((profile / 'case').read_text(), 'lower')

    def test_multichunk_binary_file_and_nonfinite_json(self):
        content = bytes(range(256)) * 9000
        (self.profile / 'binary').write_bytes(content)
        self.inputs['profile']['digest'] = sandbox.tree_digest(self.profile)
        self.write()
        with archive.open_settings(self.path) as opened:
            self.assertEqual(Path(opened.inputs['profile']['path']).joinpath('binary').read_bytes(), content)
        self.path.unlink()
        self.settings['unsupported'] = float('nan')
        with self.assertRaisesRegex(ValueError, 'Cannot encode settings.*JSON'):
            self.write()
        self.assertFalse(self.path.exists())

    def test_nul_in_encoded_zip_name_cannot_be_hidden_by_zipinfo_truncation(self):
        self.write()
        data = self.path.read_bytes()
        self.path.write_bytes(data.replace(b'packages/profile/id_rsa', b'packages/profile/id\x00rsa'))
        with self.assertRaisesRegex(ValueError, 'Unsafe.*NUL'):
            archive.open_settings(self.path)

    def test_reports_actual_extraction_filesystem_collision(self):
        self.write()
        original = Path.open
        def collision(path, mode='r', *args, **kwargs):
            if mode == 'xb' and path.name == 'Dockerfile':
                raise FileExistsError('synthetic destination collision')
            return original(path, mode, *args, **kwargs)
        with patch.object(Path, 'open', collision), self.assertRaisesRegex(ValueError, "Dockerfile.*collides.*filesystem"):
            archive.open_settings(self.path)

    def test_corrupt_member_and_manifest_mode_are_rejected(self):
        for corrupt in ('payload', 'mode', 'hash'):
            self.write()
            if corrupt == 'payload':
                self.rewrite(lambda rows: [(info, b'changed' if info.filename == 'packages/profile/Dockerfile' else data)
                                            for info, data in rows])
                message = 'Dockerfile.*SHA256'
            else:
                field, value = ('mode', 0o777) if corrupt == 'mode' else ('sha256', 'short')
                self.document_change(lambda doc: doc['entries']['packages/profile/Dockerfile'].update({field: value}))
                message = 'Dockerfile.*' + ('permissions' if corrupt == 'mode' else 'SHA256')
            with self.subTest(corrupt=corrupt), self.assertRaisesRegex(ValueError, message):
                archive.open_settings(self.path)
            self.path.unlink()

    def test_hash_checks_cover_files_omitted_by_legacy_tree_digest(self):
        self.write()
        self.rewrite(lambda rows: [(info, b'changed' if info.filename == 'packages/profile/.git/selected-source' else data)
                                  for info, data in rows])
        with self.assertRaisesRegex(ValueError, 'selected-source.*SHA256'):
            archive.open_settings(self.path)

    def test_unsafe_member_names_duplicates_and_file_directory_conflicts(self):
        names = ['/absolute', '../escape', 'packages/../escape', 'packages//bad', 'packages/./bad',
                 'packages\\bad', 'C:/bad', 'packages/C:bad', 'packages/profile/Dockerfile',
                 'packages/profile/Dockerfile/', 'packages/profile']
        for name in names:
            self.write()
            self.rewrite(extra=[(archive._info(name, 0o755, name.endswith('/')), b'')])
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'Unsafe|repeats or conflicts'):
                archive.open_settings(self.path)
            self.path.unlink()
        self.assertFalse((self.root / 'escape').exists())
        with self.assertRaisesRegex(ValueError, 'NUL'):
            archive._name('packages/nul\x00hidden')

    def test_archive_symlink_special_files_and_missing_parent_are_rejected(self):
        for mode, suffix in ((stat.S_IFLNK | 0o777, ''), (stat.S_IFIFO | 0o600, ''), (stat.S_IFDIR | 0o755, '')):
            self.write()
            info = archive._info('packages/profile/bad' + suffix, 0o777)
            info.external_attr = mode << 16
            self.rewrite(extra=[(info, b'../../outside')])
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'not a regular file/directory'):
                archive.open_settings(self.path)
            self.path.unlink()
        self.write()
        self.rewrite(omit=['packages/'])
        with self.assertRaisesRegex(ValueError, 'requires the explicit directory'):
            archive.open_settings(self.path)

    def test_schema_versions_unknown_keys_and_document_duplicates(self):
        changes = [lambda doc: doc.update(version=2), lambda doc: doc.update(version=True),
                   lambda doc: doc.update(format='other'), lambda doc: doc.update(unrecognized={}),
                   lambda doc: doc['frozen_inputs']['profile'].update(path='/sender/path'),
                   lambda doc: doc.update(settings=[]), lambda doc: doc.update(requirements=[]),
                   lambda doc: doc.update(notices=[{}]), lambda doc: doc['entries'].pop('packages/profile/.env')]
        for change in changes:
            self.write()
            self.document_change(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                archive.open_settings(self.path)
            self.path.unlink()
        self.write()
        self.rewrite(lambda rows: [(info, b'{"version":1,"version":1}' if info.filename == archive.DOCUMENT else data)
                                  for info, data in rows])
        with self.assertRaisesRegex(ValueError, 'repeats the field'):
            archive.open_settings(self.path)

    def test_manifest_missing_and_package_validation_errors_preserve_cause(self):
        self.write()
        self.rewrite(omit=[archive.DOCUMENT])
        with self.assertRaisesRegex(ValueError, 'missing sandbox.json'):
            archive.open_settings(self.path)
        self.path.unlink()
        (self.profile / 'profile.json').write_text('{broken')
        self.inputs['profile']['digest'] = sandbox.tree_digest(self.profile)
        self.write()
        with self.assertRaisesRegex(ValueError, 'profile|JSON|property name'):
            archive.open_settings(self.path)

    def test_compressed_payload_corruption_has_diagnostics_and_cleans_staging(self):
        member = 'packages/profile/Dockerfile'
        for compression in (zipfile.ZIP_DEFLATED, zipfile.ZIP_LZMA):
            self.write()
            if compression == zipfile.ZIP_LZMA:
                def use_lzma(rows):
                    for info, data in rows:
                        if info.filename == member:
                            info.compress_type = zipfile.ZIP_LZMA
                        yield info, data
                self.rewrite(use_lzma)
            with zipfile.ZipFile(self.path) as current:
                start = current.getinfo(member).header_offset
            raw = bytearray(self.path.read_bytes())
            name_size, extra_size = struct.unpack_from('<HH', raw, start + 26)
            payload = start + 30 + name_size + extra_size
            if compression == zipfile.ZIP_DEFLATED:
                # DEFLATE reserves block type 3; force that invalid block header.
                raw[payload] = (raw[payload] & ~7) | 7
            else:
                # The first LZMA filter-property byte cannot describe value 255.
                raw[payload + 4] = 255
            self.path.write_bytes(raw)
            with self.subTest(compression=compression):
                self.reject_without_staging('Cannot import settings.*(invalid block type|Invalid or unsupported options)')
            self.path.unlink()

    def test_unsupported_zip_compression_has_diagnostics_and_cleans_staging(self):
        self.write()
        member = 'packages/profile/Dockerfile'
        with zipfile.ZipFile(self.path) as current:
            start = current.getinfo(member).header_offset
        raw = bytearray(self.path.read_bytes())
        struct.pack_into('<H', raw, start + 8, 99)
        cursor = 0
        while (cursor := raw.find(b'PK\x01\x02', cursor)) != -1:
            length = struct.unpack_from('<H', raw, cursor + 28)[0]
            if raw[cursor + 46:cursor + 46 + length].decode() == member:
                struct.pack_into('<H', raw, cursor + 10, 99)
                break
            cursor += 4
        else:
            self.fail('Fixture ZIP has no target central-directory entry')
        self.path.write_bytes(raw)
        self.reject_without_staging('Cannot import settings.*compression method')

    def test_nonobject_package_manifests_have_diagnostics_and_clean_staging(self):
        for group, filename in (('profile', 'profile.json'), ('model_providers', 'provider.json')):
            row = self.inputs['profile'] if group == 'profile' else self.inputs['model_providers'][1]
            directory = Path(row['path'])
            original = (directory / filename).read_bytes()
            (directory / filename).write_text('[]')
            row['digest'] = sandbox.tree_digest(directory)
            self.write()
            with self.subTest(filename=filename):
                self.reject_without_staging(filename + '.*(object|Object)')
            self.path.unlink()
            (directory / filename).write_bytes(original)
            row['digest'] = sandbox.tree_digest(directory)


if __name__ == '__main__':
    unittest.main()

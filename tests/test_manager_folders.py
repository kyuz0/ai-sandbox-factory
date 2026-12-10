"""Host directory metadata and workspace-scoped selection through native forms."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import host_platform, manager_folders


class FolderMetadata(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-folder-metadata-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'private-state'
        self.state.mkdir()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        for name in ('alpha', 'Beta', '.hidden'):
            (self.workspace / name).mkdir()
        (self.workspace / 'secret.env').write_text('synthetic-private-value')

    def browse(self, **body):
        return manager_folders.listing(self.state, body)

    def test_only_directory_metadata_and_explicit_hidden_choice(self):
        result = self.browse(path=str(self.workspace))
        self.assertEqual([row['name'] for row in result['entries']], ['alpha', 'Beta'])
        self.assertEqual(result['value'], str(self.workspace))
        self.assertEqual(result['parent'], str(self.root))
        self.assertNotIn('secret.env', str(result))
        self.assertNotIn('synthetic-private-value', str(result))
        hidden = self.browse(path=str(self.workspace), show_hidden=True)
        self.assertEqual([row['name'] for row in hidden['entries']], ['.hidden', 'alpha', 'Beta'])

    def test_file_picker_returns_regular_metadata_without_opening_contents(self):
        hidden=self.workspace/'.env'
        hidden.write_text('SYNTHETIC_TOKEN=never return this value\n')
        os.mkfifo(self.workspace/'special-pipe')
        opened,original=[],os.open
        def directory_only(path,flags,*args,**kwargs):
            opened.append(flags)
            self.assertTrue(flags & os.O_DIRECTORY,'File selection opened file contents')
            return original(path,flags,*args,**kwargs)
        with patch.object(manager_folders.os,'open',side_effect=directory_only):
            result=self.browse(path=str(self.workspace),mode='file',show_hidden=True)
            selected=self.browse(path=str(hidden),mode='file')
        self.assertTrue(opened)
        self.assertIn('secret.env',[row['name'] for row in result['entries']])
        self.assertNotIn('special-pipe',[row['name'] for row in result['entries']])
        self.assertNotIn('never return this value',str(result)+str(selected))
        self.assertNotIn('synthetic-private-value',str(result)+str(selected))
        self.assertEqual(selected['file'],str(hidden))
        self.assertEqual(selected['path'],str(self.workspace))

    def test_file_picker_blocks_factory_state_even_through_a_symlink(self):
        file=self.state/'private.env'
        file.write_text('SYNTHETIC_PRIVATE=kept on host\n')
        (self.workspace/'linked.env').symlink_to(file)
        result=self.browse(path=str(self.workspace),mode='file')
        linked=next(row for row in result['entries'] if row['name']=='linked.env')
        self.assertTrue(linked['outside'])
        self.assertEqual(linked['reason'],'Factory private state')
        for path in (file,self.workspace/'linked.env'):
            with self.subTest(path=path),self.assertRaisesRegex(ValueError,'Factory private state'):
                self.browse(path=str(path),mode='file')

    def test_workspace_root_relative_selection_and_symlink_escape(self):
        scope = {'within': str(self.workspace)}
        root = self.browse(**scope)
        self.assertEqual(root['value'], '.')
        self.assertIsNone(root['parent'])
        selected = self.browse(path='alpha', **scope)
        self.assertEqual(selected['value'], 'alpha')
        self.assertEqual(selected['parent'], str(self.workspace))
        (self.workspace / 'internal-link').symlink_to(self.workspace / 'alpha', target_is_directory=True)
        self.assertEqual(self.browse(path='internal-link', **scope)['value'], 'alpha')
        (self.workspace / 'outside-link').symlink_to(self.root, target_is_directory=True)
        blocked = next(row for row in self.browse(**scope)['entries'] if row['name'] == 'outside-link')
        self.assertTrue(blocked['outside'])
        for path in ('..', str(self.root), 'outside-link'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'outside the workspace.*Choose the workspace root'):
                self.browse(path=path, **scope)

    def test_private_state_missing_nondirectory_and_permission_errors_remain_actionable(self):
        for path in (self.state, self.state / 'nested'):
            path.mkdir(exist_ok=True)
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'Factory private state.*Choose a project'):
                self.browse(path=str(path))
        with self.assertRaisesRegex(ValueError, 'Cannot browse.*secret.env.*not a directory.*Enter a folder'):
            self.browse(path=str(self.workspace / 'secret.env'))
        with self.assertRaisesRegex(ValueError, 'Cannot browse folder.*missing.*No such file.*Check that it exists'):
            self.browse(path=str(self.workspace / 'missing'))
        with patch.object(manager_folders, '_open_directory', side_effect=PermissionError(13, 'Permission denied', str(self.workspace))), \
                self.assertRaisesRegex(ValueError, 'Cannot browse folder.*workspace.*Permission denied.*readable'):
            self.browse(path=str(self.workspace))

    def test_replaced_symlink_after_validation_cannot_enumerate_private_state(self):
        (self.state / 'private-child').mkdir()
        checked = self.workspace / 'checked'
        checked.mkdir()
        original = manager_folders._open_directory
        def replace(path):
            checked.rename(self.workspace / 'previous')
            checked.symlink_to(self.state, target_is_directory=True)
            return original(path)
        with patch.object(manager_folders, '_open_directory', side_effect=replace):
            with self.assertRaisesRegex(ValueError, 'Cannot browse folder.*checked.*Check that it exists') as failure:
                self.browse(path=str(checked), within=str(self.workspace))
        self.assertNotIn('private-child', str(failure.exception))

    def test_replacement_after_open_keeps_the_checked_directory_descriptor(self):
        (self.state / 'private-child').mkdir()
        checked = self.workspace / 'checked'
        checked.mkdir()
        (checked / 'permitted-child').mkdir()
        original = manager_folders._open_directory
        def replace_after_open(path):
            descriptor = original(path)
            checked.rename(self.workspace / 'previous')
            checked.symlink_to(self.state, target_is_directory=True)
            return descriptor
        with patch.object(manager_folders, '_open_directory', side_effect=replace_after_open):
            result = self.browse(path=str(checked), within=str(self.workspace))
        self.assertEqual([row['name'] for row in result['entries']], ['permitted-child'])
        self.assertNotIn('private-child', str(result))

    def test_paging_and_home_keep_a_stable_directory_order(self):
        with patch.object(manager_folders, 'PAGE_SIZE', 1):
            first = self.browse(path=str(self.workspace))
            second = self.browse(path=first['path'], page=first['next_page'])
        self.assertEqual([first['entries'][0]['name'], second['entries'][0]['name']], ['alpha', 'Beta'])
        self.assertIsNone(second['next_page'])
        with patch.object(Path, 'home', return_value=self.workspace):
            self.assertEqual(self.browse()['path'], str(self.workspace))

    def test_broken_and_looping_links_keep_healthy_folders_and_diagnostics(self):
        (self.workspace / 'broken').symlink_to(self.workspace / 'missing', target_is_directory=True)
        (self.workspace / 'loop').symlink_to('loop', target_is_directory=True)
        result = self.browse(path=str(self.workspace))
        self.assertEqual([row['name'] for row in result['entries']], ['alpha', 'Beta'])
        self.assertTrue(any('loop' in warning and 'symbolic links' in warning for warning in result['warnings']))
        with self.assertRaisesRegex(ValueError, 'Cannot browse folder.*loop.*Check that it exists'):
            self.browse(path=str(self.workspace / 'loop'))

    def test_unusable_workspace_root_identifies_the_root_and_repair(self):
        for path in (self.root / 'missing-workspace', self.workspace / 'secret.env'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, '(workspace root|Workspace root).*Restore the workspace folder'):
                self.browse(path=str(self.workspace), within=str(path))

    def test_platform_path_conversion_is_used_before_directory_resolution(self):
        original = host_platform.local_path
        supplied = r'C:\Users\example\workspace'
        with patch.object(host_platform, 'local_path', side_effect=lambda path: self.workspace if path == supplied else original(path)) as convert:
            result = self.browse(path=supplied)
        convert.assert_called_once_with(supplied)
        self.assertEqual(result['path'], str(self.workspace))

    def test_unknown_fields_and_invalid_types_are_rejected_before_reading(self):
        for body in ({'content': True}, {'path': 1}, {'within': False}, {'path': 'bad\npath'},
                     {'page': True}, {'page': -1}, {'show_hidden': 'yes'}):
            with self.subTest(body=body), patch.object(manager_folders, '_open_directory') as read:
                with self.assertRaises(ValueError):
                    manager_folders.listing(self.state, body)
                read.assert_not_called()


if __name__ == '__main__':
    unittest.main()

"""Scratch policy and host-only VM operations through the web manager."""
import json
import secrets
import shlex
from unittest import TestCase
from unittest.mock import patch

from ai_sandbox_factory import manager_lifecycle, scratch, settings_controls
import test_manager_creation


class ManagerScratch(TestCase):
    def setUp(self):
        test_manager_creation.Creation.setUp(self)
        self.name = 'manager-vm-' + secrets.token_hex(6)
        self.state = self.state.rename(self.root / self.name)
        self.config['name'] = self.name
        self.config['scratch_vm'] = scratch.normalize({})
        self.enterContext(patch('ai_sandbox_factory.host_platform.require_scratch'))
        self.values['name'] = 'new-vm-' + secrets.token_hex(6)
        (self.state / 'config.json').write_text(json.dumps(self.config))
        self.enterContext(patch.object(manager_lifecycle, 'containers', return_value=[]))
        self.settings = self.app.settings(self.name)
        self.instance = self.settings['instance']
        self.vm = dict(scratch.policy(self.config), allow=['start', 'stop'], internet=False, ports='3000, 5432')

    refresh_baseline = test_manager_creation.Creation.refresh_baseline

    def test_copied_ssh_command_works_outside_manager_path(self):
        private_bin = self.root / 'private install'
        private_bin.mkdir()
        cli = private_bin / 'ai-sandbox-factory'
        cli.touch(mode=0o755)
        with patch.object(scratch, 'inventory', return_value=[{'name': self.name, 'ready': True}]), \
                patch('sys.executable', str(private_bin / 'python')), patch('shutil.which', return_value=str(cli)):
            row, = self.app.scratch_vms()
        self.assertEqual(shlex.split(row['command']),
                         [str(cli), '--state-dir', str(self.app.store.root), 'scratch', 'ssh', self.name])

    def test_create_and_edit_share_one_public_policy(self):
        def fields(controls):
            return [field for row in controls if row['id'] == 'resources'
                    for field in row['fields'] if field['key'] == 'scratch_vm']
        self.assertEqual(fields(settings_controls.describe(self.config, self.state)), [])
        self.assertEqual(fields(self.settings['controls'])[0]['value']['allow'], [])
        saved = test_manager_creation.Creation.choice_draft(self, self.values, {'scratch-vm': {'scratch_vm': self.vm}})
        created = self.app.creation_review({'draft': saved['id'], 'revision': saved['revision']}, 'session')
        policy = self.app.store.get('reviews', created['id'])['plan']['draft']['scratch_vm']
        self.assertEqual(policy, {**self.vm, 'ports': [3000, 5432]})
        self.assertIn('Scratch VM', str(created))
        body = {'instance': self.instance, 'sections': [
            {'section': 'resources', 'values': {'scratch_vm': self.vm, 'memory': '6g'}}]}
        self.app.save_draft(self.name, {**body, 'id': secrets.token_hex(16), 'revision': 0})
        review = self.app.preview(self.name, body, 'session')
        changes = self.app.store.get('reviews', review['id'])['plan']['changes']
        self.assertEqual(changes['scratch_vm'], policy)
        self.assertEqual(changes['memory'], '6g')
        self.assertIn('workspace:5432', str(review))
        self.assertFalse((self.state / 'scratch').exists())

    def test_draft_retains_partial_size_but_rejects_non_policy_keys(self):
        def draft(**edits):
            return {'instance': self.instance, 'sections': [
                {'section': 'resources', 'values': {'scratch_vm': {**self.vm, **edits}}}]}
        partial = draft(cpus='')
        saved = self.app.save_draft(self.name, {**partial, 'id': secrets.token_hex(16), 'revision': 0})
        self.assertEqual(saved['sections'], partial['sections'])
        for body in (partial, draft(allow=['resize']), draft(ports='3000,'),
                     draft(cpus=True), draft(driver='other'), draft(ports='3128')):
            with self.assertRaises(ValueError):
                self.app.preview(self.name, body, 'session')
        self.assertEqual(self.app.draft(saved['id'])['sections'], partial['sections'])

    def test_exact_vm_revision_required_for_review_and_admission(self):
        before = self.app.scratch_status(self.name, {'instance': self.instance})
        self.assertEqual(before['state'], 'absent')
        request = {'action': 'scratch-create', 'instance': self.instance, 'revision': before['revision']}
        for body in ({**request, 'revision': None}, {**request, 'size': {}}, {**request, 'instance': secrets.token_hex(16)}):
            with self.assertRaises(ValueError):
                self.app.lifecycle_review(self.name, body, 'session')
        shown = self.app.lifecycle_review(self.name, request, 'session')
        apply = {'instance': self.instance, 'review': shown['id'], 'invocation': secrets.token_hex(16), 'confirmation': ''}
        with patch.object(manager_lifecycle, 'launch') as launch:
            with patch.object(scratch, 'status', return_value={**before, 'revision': 'changed'}):
                with self.assertRaisesRegex(ValueError, 'VM changed'):
                    self.app.lifecycle_review(self.name, request, 'session')
                with self.assertRaisesRegex(ValueError, 'VM changed'):
                    self.app.lifecycle_apply(self.name, apply, 'session')
            launch.assert_not_called()
            self.assertEqual(self.app.lifecycle_apply(self.name, apply, 'session')['status'], 'admitted')
            self.app.lifecycle_apply(self.name, apply, 'session')
            launch.assert_called_once()

    def test_parent_delete_review_binds_vm_presence(self):
        shown = self.app.lifecycle_review(self.name, {'action': 'delete'}, 'session')
        apply = {'instance': self.instance, 'review': shown['id'], 'invocation': secrets.token_hex(16), 'confirmation': self.name}
        with patch.object(scratch, 'present', return_value=True), patch.object(manager_lifecycle, 'launch') as launch:
            with self.assertRaisesRegex(ValueError, 'scratch VM changed'):
                self.app.lifecycle_apply(self.name, apply, 'session')
            launch.assert_not_called()
            refreshed = self.app.lifecycle_review(self.name, {'action': 'delete'}, 'session')
            self.assertIn('scratch VM and its disk', str(refreshed['summary']))

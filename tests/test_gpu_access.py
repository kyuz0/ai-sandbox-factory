"""Finite GPU grants, host setup failures and settings/request composition."""
import copy
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import gpu_access, host_platform, settings_batch, settings_controls, settings_requests
from ai_sandbox_factory.containers.dev.shared import request_contract as contract

INTEL = 'intel:0000:00:02.0:9a60'
AMD = 'amd:0000:03:00.0:744c'
NVIDIA = 'nvidia:GPU-01234567-89ab-cdef-0123-456789abcdef'
ROWS = [{'id': INTEL, 'label': 'Intel GPU', 'device': '/dev/dri/renderD128'},
        {'id': AMD, 'label': 'AMD GPU', 'device': '/dev/dri/renderD129'},
        {'id': NVIDIA, 'label': 'NVIDIA GPU', 'device': ''}]


class GPUPermissions(unittest.TestCase):
    def setUp(self):
        self.config = {'engine': 'podman', 'gpus': [INTEL]}
        self.info = {'host': {'serviceIsRemote': False, 'ociRuntime': {'name': 'crun'},
                              'cdiSpecDirs': ['/etc/cdi']}}
        self.inventory = patch.object(gpu_access, 'inventory', return_value=(copy.deepcopy(ROWS), [])).start()
        self.engine = patch.object(gpu_access, '_json', side_effect=lambda command: copy.deepcopy(self.info)).start()
        self.addCleanup(patch.stopall)

    def device(self, mode=0o666, group=100):
        return os.stat_result((stat.S_IFCHR | mode, 0, 0, 1, os.getuid() + 1, group, 0, 0, 0, 0))

    def test_off_does_not_discover_or_contact_an_engine(self):
        self.assertEqual(gpu_access.arguments({'gpus': []}), [])
        self.inventory.assert_not_called()
        self.engine.assert_not_called()

    def test_only_selected_render_node_without_extra_privileges(self):
        with patch.object(gpu_access.os, 'stat', return_value=self.device()), patch.object(gpu_access.os, 'access', return_value=True):
            args = gpu_access.arguments(self.config)
        self.assertEqual(args, ['--device', '/dev/dri/renderD128:/dev/dri/renderD128:rw'])
        self.assertNotIn('/dev/dri', args)
        self.assertNotIn('--privileged', args)

    def test_device_group_requires_crun_and_is_kept_only_when_needed(self):
        with patch.object(gpu_access.os, 'stat', return_value=self.device(0o660)), \
                patch.object(gpu_access.os, 'access', return_value=True), patch.object(gpu_access.os, 'getgroups', return_value=[100]):
            self.assertEqual(gpu_access.arguments(self.config)[-2:], ['--group-add', 'keep-groups'])
            self.info['host']['ociRuntime']['name'] = 'runc'
            with self.assertRaisesRegex(ValueError, 'crun'):
                gpu_access.arguments(self.config)
        with patch.object(gpu_access.os, 'stat', return_value=self.device()), patch.object(gpu_access.os, 'access', return_value=True):
            self.assertNotIn('--group-add', gpu_access.arguments(self.config))

    def test_inaccessible_device_is_not_repaired_or_replaced(self):
        with patch.object(gpu_access.os, 'stat', return_value=self.device()), patch.object(gpu_access.os, 'access', return_value=False):
            with self.assertRaisesRegex(ValueError, 'does not change device permissions'):
                gpu_access.arguments(self.config)

    def test_non_device_is_rejected(self):
        regular = os.stat_result((stat.S_IFREG | 0o666, 0, 0, 1, 1000, 1000, 0, 0, 0, 0))
        with patch.object(gpu_access.os, 'stat', return_value=regular):
            with self.assertRaisesRegex(ValueError, 'not readable and writable'):
                gpu_access.arguments(self.config)

    def test_amd_compute_includes_shared_kfd_with_explicit_disclosure(self):
        with patch.object(gpu_access.os, 'stat', return_value=self.device()), patch.object(gpu_access.os, 'access', return_value=True):
            args = gpu_access.arguments({**self.config, 'gpus': [AMD]})
        self.assertEqual(args, ['--device', '/dev/dri/renderD129:/dev/dri/renderD129:rw', '--device', '/dev/kfd:/dev/kfd:rw'])
        self.assertIn('shared kernel compute interface', gpu_access.field(self.config)['help'])

    def test_removed_or_different_hardware_never_substitutes_another_gpu(self):
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            gpu_access.arguments({**self.config, 'gpus': ['intel:0000:00:02.0:1234']})
        spec = gpu_access.field({'gpus': ['intel:0000:00:02.0:1234']})
        self.assertTrue(any('Unavailable saved GPU' in label for label, _ in spec['choices']))
        self.assertEqual(gpu_access.arguments({**self.config, 'gpus': []}), [])

    def test_nvidia_needs_matching_cdi_and_uses_uuid_only(self):
        selected = {**self.config, 'gpus': [NVIDIA]}
        with patch.object(host_platform, 'nvidia_cdi_edits', return_value=None):
            with self.assertRaisesRegex(ValueError, 'CDI specification'):
                gpu_access.arguments(selected)
        with patch.object(host_platform, 'nvidia_cdi_edits', return_value=[{}, {}]) as cdi:
            self.assertEqual(gpu_access.arguments(selected), ['--device', 'nvidia.com/gpu=' + NVIDIA.split(':', 1)[1]])
            cdi.assert_called_once_with(NVIDIA.split(':', 1)[1], ['/etc/cdi'])

    def test_nvidia_cdi_retains_required_host_groups_without_raw_device_grants(self):
        with patch.object(host_platform, 'nvidia_cdi_edits', return_value=[{'deviceNodes': [{'path': '/dev/nvidia0'}]}, {}]), \
                patch.object(gpu_access.os, 'stat', return_value=self.device(0o660)), \
                patch.object(gpu_access.os, 'access', return_value=True), \
                patch.object(gpu_access.os, 'getgroups', return_value=[100]):
            args = gpu_access.arguments({**self.config, 'gpus': [NVIDIA]})
        self.assertEqual(args, ['--device', 'nvidia.com/gpu=' + NVIDIA.split(':', 1)[1], '--group-add', 'keep-groups'])

    def test_remote_engine_rejects_local_gpu_identity(self):
        self.info['host']['serviceIsRemote'] = True
        with self.assertRaisesRegex(ValueError, 'local Podman'):
            gpu_access.arguments(self.config)

    def test_docker_uses_exact_uuid_and_graphics_capability(self):
        def reply(command):
            return [{'Endpoints': {'docker': {'Host': 'unix:///var/run/docker.sock'}}}] if 'context' in command else {'Runtimes': {'nvidia': {}}}
        self.engine.side_effect = reply
        with patch.dict(os.environ, {'DOCKER_HOST': 'unix:///var/run/docker.sock'}):
            args = gpu_access.arguments({'engine': 'docker', 'gpus': [NVIDIA]})
        self.assertEqual(args, ['--gpus', '"device=' + NVIDIA.split(':', 1)[1] + '"', '--env', 'NVIDIA_DRIVER_CAPABILITIES=compute,utility,graphics'])

    def test_remote_docker_context_is_not_hidden_by_an_ignored_host_variable(self):
        self.engine.return_value = [{'Endpoints': {'docker': {'Host': 'ssh://remote.example'}}}]
        self.engine.side_effect = None
        with patch.dict(os.environ, {'DOCKER_CONTEXT': 'remote', 'DOCKER_HOST': 'unix:///var/run/docker.sock'}):
            with self.assertRaisesRegex(ValueError, 'local Linux Docker'):
                gpu_access.arguments({'engine': 'docker', 'gpus': [INTEL]})

    def test_empty_docker_host_and_hook_without_named_runtime(self):
        self.engine.side_effect = lambda command: ([{'Endpoints': {'docker': {'Host': 'unix:///var/run/docker.sock'}}}]
                                                   if 'context' in command else {'Runtimes': None})
        with patch.dict(os.environ, {'DOCKER_CONTEXT': '', 'DOCKER_HOST': ''}), \
                patch.object(gpu_access.shutil, 'which', return_value='/usr/bin/nvidia-container-runtime-hook'):
            self.assertIn('--gpus', gpu_access.arguments({'engine': 'docker', 'gpus': [NVIDIA]}))

    def test_docker_acl_does_not_silently_grant_an_unowned_host_group(self):
        self.engine.side_effect = lambda command: [{'Endpoints': {'docker': {'Host': 'unix:///var/run/docker.sock'}}}]
        with patch.dict(os.environ, {'DOCKER_CONTEXT': '', 'DOCKER_HOST': ''}), \
                patch.object(gpu_access.os, 'stat', return_value=self.device(0o660, 98765)), \
                patch.object(gpu_access.os, 'access', return_value=True), \
                patch.object(gpu_access.os, 'getgroups', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'Host ACL access alone'):
                gpu_access.arguments({'engine': 'docker', 'gpus': [INTEL]})
            # Podman uses keep-id; unlike Docker's new device node, the bind retains the host ACL.
            self.engine.side_effect = lambda command: self.info
            self.assertEqual(gpu_access.arguments(self.config), ['--device', '/dev/dri/renderD128:/dev/dri/renderD128:rw'])

    def test_stopped_container_rejects_changed_binding_but_running_open_is_allowed(self):
        with patch.object(gpu_access.os, 'stat', return_value=self.device()), patch.object(gpu_access.os, 'access', return_value=True):
            _, binding = gpu_access.launch_plan(self.config)
            self.config['gpus'] = [AMD]
            _, changed = gpu_access.launch_plan(self.config)
        self.assertNotEqual(binding, changed)
        current = {'State': {'Running': False}, 'Config': {'Labels': {gpu_access.BINDING_LABEL: binding}}}
        gpu_access.check_existing(current, binding)
        with self.assertRaisesRegex(ValueError, 'mappings changed'):
            gpu_access.check_existing(current, changed)
        current['State']['Running'] = True
        gpu_access.check_existing(current, changed)


class GPUContract(unittest.TestCase):
    def test_receipt_snapshot_keeps_gpu_grants_without_driver_discovery(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(gpu_access, 'inventory', side_effect=AssertionError('Receipt performed hardware discovery')):
            state = Path(temporary)
            (state / 'allowlist.txt').write_text('')
            config = {'name': 'fixture', 'engine': 'podman', 'network': 'unrestricted', 'options': {},
                      'model_providers': [], 'profile': {'name': 'base'}, 'workspace': str(state / 'project'),
                      'gpus': [NVIDIA]}
            controls = settings_controls.describe(config, state, discover_gpus=False)
            resources = next(control for control in controls if control['id'] == 'resources')
            gpu = next(field for field in resources['fields'] if field['key'] == 'gpus')
            self.assertEqual(gpu['value'], [NVIDIA])
            self.assertEqual(gpu['choices'], [(NVIDIA, NVIDIA)])

    def test_unchanged_gpu_does_not_block_saving_other_resource_choices(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(gpu_access, 'inventory', return_value=(copy.deepcopy(ROWS), [])), \
                patch.object(gpu_access, 'validate', side_effect=ValueError('toolkit unavailable')) as validate:
            config = {'engine': 'podman', 'gpus': [INTEL], 'options': {}, 'memory': '8g'}
            result = settings_controls.prepare(config, Path(temporary), 'resources', {'gpus': [INTEL], 'image_source': 'local'})
            self.assertNotIn('gpus', result['changes'])
            validate.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'toolkit unavailable'):
                settings_controls.prepare(config, Path(temporary), 'resources', {'gpus': [AMD]})

    def test_cdi_uses_later_directory_and_rejects_conflicts_and_bad_shapes(self):
        uuid = NVIDIA.split(':', 1)[1]
        with tempfile.TemporaryDirectory() as temporary:
            first, last = Path(temporary, 'first'), Path(temporary, 'last')
            first.mkdir()
            last.mkdir()
            value = {'kind': 'nvidia.com/gpu', 'devices': [{'name': uuid, 'containerEdits': None}],
                     'containerEdits': {'mounts': [{'hostPath': '/missing-driver-library'}]}}
            (first / 'old.json').write_text(json.dumps(value))
            value['containerEdits'] = {'deviceNodes': None, 'mounts': None, 'hooks': None}
            (last / 'current.json').write_text(json.dumps(value))
            self.assertEqual(host_platform.nvidia_cdi_devices(uuid, [first, last]), [])
            (last / 'conflict.json').write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, 'Conflicting'):
                host_platform.nvidia_cdi_devices(uuid, [first, last])
            (last / 'conflict.json').unlink()
            value['containerEdits']['deviceNodes'] = ['invalid']
            (last / 'current.json').write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, 'Invalid NVIDIA CDI'):
                host_platform.nvidia_cdi_devices(uuid, [first, last])

    def test_identical_nvidia_models_have_distinct_visible_identities(self):
        other = 'GPU-ffffffff-ffff-ffff-ffff-ffffffffffff'
        result = subprocess.CompletedProcess([], 0, NVIDIA.split(':', 1)[1] + ', Synthetic GPU\n' + other + ', Synthetic GPU\n', '')
        with patch.object(host_platform.platform, 'system', return_value='Linux'), \
                patch.object(host_platform.shutil, 'which', return_value='/usr/bin/nvidia-smi'), \
                patch.object(host_platform.subprocess, 'run', return_value=result), \
                patch.object(Path, 'glob', return_value=[]):
            rows, _ = host_platform.gpu_inventory()
        self.assertEqual(len({row['label'] for row in rows}), 2)
        for row in rows:
            self.assertIn(row['id'].removeprefix('nvidia:'), row['label'])

    def test_paths_indices_all_and_unknown_request_fields_are_rejected(self):
        for value in (['all'], ['/dev/dri'], ['nvidia:0'], [True], 'all', [INTEL, INTEL]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                contract.validate({'version': 2, 'changes': [{'type': contract.GPU, 'gpus': value}], 'reason': 'Render project'})
        for field in ('devices', 'privileged', 'cdi_dir', 'groups', 'engine_flags'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                contract.validate({'version': 2, 'changes': [{'type': contract.GPU, 'gpus': [INTEL], field: True}], 'reason': 'Render project'})

    def test_additive_request_merges_gpus_and_retains_other_grants(self):
        request = {'version': 2, 'changes': [{'type': contract.GPU, 'gpus': [INTEL]}, {'type': contract.GPU, 'gpus': [AMD, INTEL]}], 'reason': 'Render project'}
        self.assertEqual(contract.validate(request)['changes'], [{'type': contract.GPU, 'gpus': sorted([INTEL, AMD])}])
        with patch.object(gpu_access, 'validate', side_effect=lambda config: config['gpus']):
            changes, lines, notes = settings_requests.translate({'gpus': [NVIDIA]}, '/unused',
                {'version': 1, 'intent': {'type': contract.GPU, 'gpus': [INTEL]}, 'reason': 'Render project'})
        self.assertEqual(changes, {'gpus': sorted([NVIDIA, INTEL])})
        self.assertEqual(lines, ['Allow ' + INTEL])
        self.assertIn('replaces the main sandbox', ' '.join(notes))

    def test_resources_and_unrelated_options_merge_without_overwriting(self):
        from ai_sandbox_factory.sandbox_options import options
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            (state / 'allowlist.txt').write_text('')
            config = {'engine': 'podman', 'options': options(), 'gpus': [INTEL], 'memory': '8g'}
            resource = {'operation': 'update', 'title': 'Resources', 'changes': {'gpus': []}, 'summary': []}
            tools = {'operation': 'update', 'title': 'Tools', 'changes': {'options': {**options(), 'goals': False}}, 'summary': []}
            composed = settings_batch.compose(config, state, [('resources', resource), ('features', tools)])
            self.assertEqual(composed['changes']['gpus'], [])
            self.assertFalse(composed['changes']['options']['goals'])

    def test_cdi_rejects_missing_driver_mount_but_accepts_present_exact_uuid(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = root / 'libcuda.so'
            value = {'kind': 'nvidia.com/gpu', 'devices': [{'name': NVIDIA.split(':', 1)[1]}],
                     'containerEdits': {'mounts': [{'hostPath': str(library)}]}}
            (root / 'nvidia.json').write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, 'Regenerate'):
                host_platform.nvidia_cdi_available(NVIDIA.split(':', 1)[1], [root])
            library.write_bytes(b'synthetic library')
            self.assertTrue(host_platform.nvidia_cdi_available(NVIDIA.split(':', 1)[1], [root]))
            self.assertFalse(host_platform.nvidia_cdi_available('GPU-ffffffff-ffff-ffff-ffff-ffffffffffff', [root]))

    def test_macos_does_not_advertise_nonworking_rendering_passthrough(self):
        with patch.object(host_platform, 'is_mac', return_value=True), patch.object(host_platform.subprocess, 'run') as run:
            rows, notes = host_platform.gpu_inventory()
        self.assertEqual(rows, [])
        self.assertIn('Cycles Metal', ' '.join(notes))
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()

"""Repository grants share lifecycle, credential and publication rules across clients."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import connector_settings, container_updates, operations, profile_replacement, repositories, repository_access, runtime_context, sandbox
from ai_sandbox_factory.connectors import context, runtime
from ai_sandbox_factory.connectors.builtin.ssh import plugin
from ai_sandbox_factory.sandbox_options import options, write_json


class RepositoryLifecycle(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state = Path(self.directory.name) / 'fixture'
        self.state.mkdir()
        self.repo, = repositories.settings([{'url':'https://github.com/example/project'}])
        self.config = {'name':'fixture', 'engine':'podman', 'uid':1000, 'gid':1000,
                       'primary_agent':'pi', 'options':options(), 'network':'allowlist', 'image_refs':{},
                       'workspace':'/home/example/project', 'profile':{}, 'repositories':[self.repo]}
        write_json(self.state/'config.json', self.config)
        (self.state/'allowlist.txt').write_text('')
        self.workspace = {'Id':'workspace-id', 'Image':'workspace-image', 'State':{'Running':True}}
        self.worker = {'Id':'repository-id', 'Config':{'Labels':{runtime.ROLE:repository_access.IDENTIFIER}},
                       'State':{'Running':True}}

    def test_engine_failure_during_helper_check_keeps_its_cause_and_exit_code(self):
        result = subprocess.CompletedProcess([],125,'','fixture engine connection reset')
        with patch.object(sandbox,'inspect',return_value=self.workspace), patch.object(connector_settings,'check_mount'), \
                patch.object(sandbox,'run',return_value=result), self.assertRaises(ValueError) as caught:
            repository_access.apply(self.config,self.state,[{**self.repo,'mode':'read'}])
        self.assertIn('exit 125',str(caught.exception))
        self.assertIn('fixture engine connection reset',str(caught.exception))
        self.assertNotIn('recreate',str(caught.exception))

    def test_ssh_reference_invalid_types_return_an_actionable_validation_error(self):
        from ai_sandbox_factory import sandbox_ssh
        host = {'alias':'repository','hostname':'github.com','user':'git','port':22,'host_keys':['ssh-ed25519 AAAA']}
        for alias in ([],{},None):
            with self.subTest(alias=alias), self.assertRaisesRegex(ValueError,'configured alias and project URL'):
                sandbox_ssh.validate({'hosts':[host],'repositories':[{'alias':alias,'url':'https://github.com/example/project'}]})

    def test_first_connection_cleans_up_a_new_worker_after_socket_failure(self):
        config = {**self.config,'repositories':[]}
        with patch.object(sandbox,'inspect',return_value=self.workspace), \
                patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],0,'')), \
                patch.object(runtime,'_owned',return_value=None), patch('ai_sandbox_factory.image_sources.prepare_helper'), \
                patch.object(repository_access,'up',return_value=['new-worker']), patch.object(repository_access,'down') as down, \
                patch.object(connector_settings,'check_mount'), \
                patch.object(connector_settings,'check_sockets',side_effect=ValueError('fixture socket unavailable')), \
                patch.object(connector_settings,'refresh_agent_context'), patch('ai_sandbox_factory.activity.save_config') as save, \
                self.assertRaisesRegex(ValueError,'fixture socket unavailable'):
            repository_access.apply(config,self.state,[self.repo])
        down.assert_called_once()
        self.assertEqual(save.call_args.args,(self.state,config))

    def test_last_connection_failure_restores_grants_before_stopping_the_worker(self):
        attempts = []
        def save(state,config):
            attempts.append(config)
            if not config['repositories']:
                raise OSError('fixture save failed')
        with patch.object(sandbox,'inspect',return_value=self.workspace), \
                patch.object(runtime,'_owned',return_value=self.worker), \
                patch.object(repository_access,'configure') as configure, patch.object(repository_access,'down') as down, \
                patch.object(connector_settings,'refresh_agent_context'), \
                patch('ai_sandbox_factory.activity.save_config',side_effect=save), self.assertRaisesRegex(OSError,'fixture save failed'):
            repository_access.apply(self.config,self.state,[])
        self.assertEqual(configure.call_args_list[0].args[0]['repositories'],[])
        self.assertEqual(configure.call_args_list[-1].args[0]['repositories'],[self.repo])
        self.assertEqual(attempts[-1],self.config)
        down.assert_not_called()

    def test_valid_grant_change_on_a_stopped_workspace_does_not_start_it(self):
        stopped = {**self.workspace,'State':{'Running':False}}
        with patch.object(sandbox,'inspect',return_value=stopped), \
                patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],0,'')) as run, \
                patch.object(runtime,'_owned',return_value=None), patch('ai_sandbox_factory.image_sources.prepare_helper'), \
                patch.object(repository_access,'up') as up, patch.object(connector_settings,'check_mount'), \
                patch.object(connector_settings,'refresh_agent_context'), patch('ai_sandbox_factory.activity.save_config') as save:
            repository_access.apply(self.config,self.state,[{**self.repo,'mode':'read'}])
        self.assertFalse(any('start' in call.args[0] for call in run.call_args_list))
        up.assert_not_called()
        self.assertEqual(save.call_args.args[1]['repositories'][0]['mode'],'read')

    def test_reserved_identity_and_roles_are_unambiguous(self):
        from ai_sandbox_factory import connectors
        with self.assertRaises(ValueError):
            connectors.validate_ids([repository_access.IDENTIFIER])
        name = repository_access.names(self.config)[0]
        self.assertIn(name, container_updates.runtime_roles(self.config)['connector'])
        self.assertIn(name, profile_replacement.runtime_names(self.config))
        self.assertNotIn('/connectors/', repository_access.client_socket(self.config))

    def test_external_connector_changes_do_not_manage_repository_workers(self):
        with patch.object(repository_access, 'down') as down:
            runtime.down({**self.config, 'connector_ids':[]}, include_repositories=False)
            down.assert_not_called()
        with patch.object(repository_access, 'up') as up:
            self.assertEqual(runtime.up({**self.config, 'connector_ids':[]}, self.state, include_repositories=False), [])
            up.assert_not_called()

    def test_mixed_hosts_and_github_case_resolve_the_saved_binding(self):
        choices = repositories.settings([self.repo, {'url':'https://gitlab.com/team/subgroup/project'}])
        config = {**self.config, 'repositories':choices}
        for url, expected in [('https://gitlab.com/team/subgroup/project.git', choices[1]),
                              ('https://github.com/EXAMPLE/PROJECT.git', choices[0])]:
            with self.subTest(url=url), patch.object(repository_access, 'private_operation') as private:
                repository_access.login(config, self.state, url, token='synthetic-token')
                self.assertEqual(private.call_args.args[2]['repository'], repositories.identifier(expected))
        with self.assertRaisesRegex(ValueError, 'not configured'):
            repositories.find(config, 'https://github.com/example/sibling')

    def test_empty_token_listing_never_builds_or_starts_a_container(self):
        with patch.object(repository_access, 'private_exists', return_value=False), patch.object(repository_access, 'up') as up:
            self.assertEqual(repository_access.private_operation(self.config, self.state, {'operation':'metadata'}), {})
            self.assertEqual(repository_access.private_operation(self.config, self.state,
                             {'operation':'forget-token', 'repository':'unused'}), {'forgotten':False})
            up.assert_not_called()

    def test_unlabelled_credential_volume_is_rejected_with_its_name(self):
        result = subprocess.CompletedProcess([], 0, '[{"Labels":null}]')
        with patch.object(sandbox, 'inspect'), patch.object(sandbox, 'run', return_value=result), self.assertRaises(ValueError) as caught:
            repository_access.check_ownership(self.config)
        self.assertIn(repository_access.names(self.config)[1], str(caught.exception))
        self.assertIn('unrelated', str(caught.exception))

    def test_private_token_setup_never_mounts_runtime_sockets_or_enables_network(self):
        with patch.object(repository_access, 'check_ownership'), patch.object(runtime, '_owned', return_value=None), \
             patch.object(repository_access, 'private_exists', return_value=True), \
             patch('ai_sandbox_factory.image_sources.runtime', return_value='fixture-image'), \
             patch.object(repository_access, 'configure'), patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([],0,'worker-id')) as run:
            repository_access.up(self.config, self.state, private_only=True)
        command = run.call_args.args[0]
        self.assertIn('--network=none', command)
        self.assertIn('--tmpfs', command)
        self.assertFalse((repository_access.runtime_root(self.config, self.state)/'repositories').exists())
        self.assertFalse(any(str(self.state) in arg for arg in command))

    def test_failed_new_volume_initialization_does_not_poison_retry(self):
        volume = repository_access.names(self.config)[1]
        def run(command, **kwargs):
            if 'run' in command:
                raise subprocess.CalledProcessError(1, command, stderr='fixture ownership failure')
            return subprocess.CompletedProcess(command,0,'')
        with patch.object(repository_access, 'check_ownership'), patch.object(runtime, '_owned', return_value=None), \
             patch.object(repository_access, 'private_exists', return_value=False), \
             patch('ai_sandbox_factory.image_sources.runtime', return_value='fixture-image'), \
             patch.object(sandbox, 'run', side_effect=run) as execute, self.assertRaises(subprocess.CalledProcessError):
            repository_access.up(self.config, self.state, private_only=True)
        self.assertEqual(execute.call_args.args[0], ['podman','volume','rm',volume])

    def test_control_failure_redacts_even_a_token_echoed_by_the_engine(self):
        result = subprocess.CompletedProcess([], 1, '', 'engine error: synthetic-pending-token')
        with patch('subprocess.run', return_value=result), self.assertRaises(ValueError) as caught:
            repository_access.deliver(self.config, 'worker', {'operation':'save-token', 'token':'synthetic-pending-token'})
        self.assertNotIn('synthetic-pending-token', str(caught.exception))
        self.assertIn('engine error', str(caught.exception))
        self.assertIn('exit 1', str(caught.exception))

    def test_token_operations_preserve_a_stopped_workspace(self):
        with patch.object(runtime, '_owned', return_value=None), patch.object(repository_access, 'up') as up, \
             patch.object(repository_access, 'down') as down, patch.object(repository_access, 'deliver', return_value={'saved':'id'}):
            result = repository_access.private_operation(self.config, self.state, {'operation':'save-token','repository':'id','token':'synthetic'})
        self.assertEqual(result, {'saved':'id'})
        up.assert_called_once_with(self.config, self.state, private_only=True)
        down.assert_called_once_with(self.config)

    def test_read_only_apply_is_live_and_failed_save_restores_grants(self):
        selected = [{**self.repo, 'mode':'read'}]
        published = []
        def save(state, value):
            if value['repositories'][0]['mode'] == 'read':
                raise OSError('fixture disk full')
        with patch.object(sandbox, 'inspect', return_value=self.workspace), patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([],0,'')), \
             patch.object(runtime, '_owned', return_value=self.worker), patch('ai_sandbox_factory.image_sources.prepare_helper'), \
             patch.object(repository_access, 'up', return_value=[]), patch.object(repository_access, 'configure') as configure, \
             patch.object(connector_settings, 'check_mount'), patch.object(connector_settings, 'check_sockets'), \
             patch.object(connector_settings, 'refresh_agent_context', side_effect=lambda value,state: published.append(value['repositories'])), \
             patch('ai_sandbox_factory.activity.save_config', side_effect=save), self.assertRaisesRegex(OSError,'fixture disk full'):
            repository_access.apply(self.config, self.state, selected)
        configure.assert_called_once_with(self.config, self.worker['Id'])
        self.assertEqual(published, [[self.repo]])
        self.assertEqual(self.config['repositories'], [self.repo])

    def test_old_stopped_workspace_is_checked_without_starting_it(self):
        stopped = {**self.workspace, 'State':{'Running':False}}
        with patch.object(sandbox, 'inspect', return_value=stopped), patch.object(connector_settings, 'check_mount'), \
             patch.object(sandbox, 'run', return_value=subprocess.CompletedProcess([],1,'')) as run, \
             patch.object(repository_access, 'up') as up, self.assertRaisesRegex(ValueError, 'does not have the repository tools'):
            repository_access.apply(self.config, self.state, [{**self.repo, 'mode':'read'}])
        command = run.call_args.args[0]
        self.assertIn('--rm', command)
        self.assertIn('--network=none', command)
        self.assertNotIn('start', command)
        up.assert_not_called()

    def test_context_contains_public_workflow_and_grants_for_each_client(self):
        for agent in ('pi','codex','claude','agy'):
            with self.subTest(agent=agent):
                config = {**self.config, 'primary_agent':agent}
                summary, details = context.render(config,self.state)
                self.assertIn('factory::https://github.com/example/project.git', summary)
                self.assertIn('Topic branch prefix: ai-', summary)
                self.assertIn('unless told otherwise', summary)
                self.assertIn('what changed, why and test results', summary)
                self.assertNotIn('token=',summary+details)
                self.assertNotIn('SSH access has',details)
                context.write(config,self.state)
                manifest = json.loads((repository_access.runtime_root(config,self.state)/'repository-connections.json').read_text())
                self.assertEqual(set(manifest['repositories']),{repositories.identifier(self.repo)})
                state = runtime_context.snapshot(config,self.state)
                self.assertIn('Contribute',state['values']['Git repositories'])
                changed = runtime_context.snapshot({**config,'repositories':[{**self.repo,'mode':'read'}]}, self.state)
                self.assertNotEqual(changed['revision'],state['revision'])

    def test_read_only_guidance_keeps_local_work_and_has_no_remote_write_workflow(self):
        config = {**self.config, 'repositories':[{**self.repo, 'mode':'read'}]}
        hint = plugin.repository_hint(config)
        self.assertIn('local edits/commits', hint.guidance)
        self.assertNotIn('push, open', hint.guidance)
        self.assertIn('Topic branch prefix: ai-',hint.entries[0])

    def test_ssh_references_inform_the_agent_without_claiming_key_restrictions(self):
        config = {**self.config, 'repositories':[], 'ssh':{'hosts':[{'alias':'project','hostname':'git.example.test','user':'git','port':22}],
                  'repositories':[{'alias':'project','url':'https://git.example.test/team/project'}]}}
        hint = plugin.hint(config)
        self.assertIn('https://git.example.test/team/project', '\n'.join(hint.entries))
        self.assertIn('ai- topic branch', hint.guidance)
        self.assertIn('Where the key permits pushing',hint.guidance)
        self.assertIn('what changed, why and test results',hint.guidance)

import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from ai_sandbox_factory import hosted_models as h, sandbox, inference


class HostedModelsTests(unittest.TestCase):
    def test_reviewer_only_update_preserves_runtime_and_chat_settings(self):
        from ai_sandbox_factory.sandbox_options import options, write_json
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            runtime = state / 'runtime-config' / 'auto-review.json'
            config = {'name': 'test', 'options': options(), 'hosted_connections': {'openrouter': {}}}
            other = {'interactionMode': 'automatic', 'retainedContext': True}
            write_json(runtime, {**other, 'model': 'current'})
            write_json(state / 'config.json', config)
            with patch.object(sandbox, 'build') as build, patch.object(sandbox, 'down') as down:
                ref = 'openrouter/openai/gpt-4o-mini'
                sandbox.apply_settings(config, state, {'approval_model': ref})
                self.assertEqual(json.loads(runtime.read_text()), {**other, 'model': ref})
                saved = json.loads((state / 'config.json').read_text())
                self.assertEqual(saved['options'], {**options(), 'approval_model': ref})
                with patch.object(h.activity, 'save_config', side_effect=OSError('disk full')):
                    with self.assertRaisesRegex(OSError, 'disk full'):
                        sandbox.apply_settings(saved, state, {'approval_model': 'current'})
                self.assertEqual(json.loads(runtime.read_text())['model'], ref)
                sandbox.apply_settings(saved, state, {'options': options()})
                self.assertEqual(json.loads(runtime.read_text()), {**other, 'model': 'current'})
                build.assert_not_called()
                down.assert_not_called()

    def test_removing_active_reviewer_provider_preserves_connection(self):
        config = {'options': {'approval_model': 'openrouter/openai/gpt-4o-mini'}}
        with patch.object(inference, 'up') as up, patch.object(inference, 'credentials') as credentials:
            with self.assertRaisesRegex(ValueError, 'Approvals use this provider'):
                h.remove(config, '.', 'openrouter')
            up.assert_not_called()
            credentials.assert_not_called()

    def test_removing_active_embedding_provider_preserves_connection_and_key(self):
        config = {'hosted_connections': {'openrouter': {}}, 'options': {
            'knowledge_embedding': 'endpoint', 'knowledge_embedding_url': 'https://openrouter.ai/api/v1'}}
        for selection in ('openrouter', ''):
            config['options']['knowledge_embedding_provider'] = selection
            with self.subTest(selection=selection), patch.object(inference, 'up') as start, \
                    patch.object(inference, 'credentials') as credentials, \
                    patch.object(h.activity, 'save_config') as save_config:
                with self.assertRaisesRegex(ValueError, 'Settings → Document search'):
                    h.remove(config, '.', 'openrouter')
                start.assert_not_called()
                credentials.assert_not_called()
                save_config.assert_not_called()

    def test_routing_and_secret_separation(self):
        values = [dict(provider='openrouter',key='fixture'),dict(provider='together',key='fixture'),dict(provider='huggingface',key='fixture'),
                  dict(provider='azure',endpoint='https://sample.services.ai.azure.com/openai/v1',key='fixture'),
                  dict(provider='amazon-bedrock',region='eu-west-1',method='iam',access_key='fixture',secret_key='fixture')]
        connections = {v['provider']:h.connection(v) for v in values}
        self.assertNotIn('fixture', json.dumps(connections))
        rules=h.destinations(connections)
        self.assertEqual(rules, [('pi.dev',443)])
        policy=sandbox.network_policy({'hosted_connections':connections},[('docs.example',443)])
        self.assertIn('docs.example',policy)
        for host in ['openrouter.ai','api.together.xyz','router.huggingface.co','sample.services.ai.azure.com','bedrock-runtime.eu-west-1.amazonaws.com']:
            self.assertNotIn(host,policy)
        self.assertEqual(set(inference.routes({'hosted_connections':connections})),set(connections))

    def test_huggingface_route_is_fixed_and_uses_only_chat_and_catalogue(self):
        value = {'provider':'huggingface','key':'fixture-secret'}
        connection = h.connection(value)
        self.assertEqual(connection, {})
        route = inference.routes({'hosted_connections':{'huggingface':connection}})['huggingface']
        self.assertEqual(route['origin'], 'https://router.huggingface.co')
        self.assertEqual(route['auth'], {'type':'bearer'})
        self.assertEqual(route['operations'], [
            {'method':'POST','path':'/v1/chat/completions'}, {'method':'GET','path':'/v1/models'}])
        self.assertEqual(inference.client_url('huggingface', connection),
                         'http://127.0.0.1:19431/r/huggingface/v1')
        self.assertNotIn('fixture-secret', json.dumps(route))
        self.assertEqual(h.PROVIDERS['huggingface'], 'Hugging Face')

    def test_validation(self):
        invalid=[dict(provider='unknown'),dict(provider='openrouter',key='!cat secrets'),dict(provider='together',key='$KEY'),dict(provider='huggingface',key='$HF_TOKEN'),
                 dict(provider='azure',endpoint='https://user:key@azure.example'),dict(provider='azure',endpoint='http://azure.example'),
                 dict(provider='amazon-bedrock',region='eu-west-1',method='iam',access_key='alone'),
                 dict(provider='amazon-bedrock',region='bad host',method='bearer'),
                 dict(provider='amazon-bedrock',region='eu-west-1',method='iam',session_token='alone')]
        for value in invalid:
            with self.subTest(value=value),self.assertRaises(ValueError):h.validate(value)

    def test_rpc_uses_stdin_and_retains_native_diagnostics(self):
        config={'name':'fixture','engine':'podman'}
        with patch.object(sandbox,'inspect',return_value={'State':{'Running':True}}),patch.object(subprocess,'run',return_value=subprocess.CompletedProcess([],0,'{"configured":true}','')) as run:
            h.request(config,'configure',provider='openrouter',key='private-fixture')
        args=run.call_args.args[0]
        self.assertEqual(args[:5], ['podman', 'exec', '-i', 'pi-sandbox-factory-fixture', 'node'])
        self.assertNotIn('--user', args)
        self.assertNotIn('private-fixture',str(args))
        self.assertIn('private-fixture',run.call_args.kwargs['input'])
        with patch.object(sandbox,'inspect',return_value={}),self.assertRaises(ValueError):h.request(config,'status')
        with patch.object(sandbox,'inspect',return_value={'State':{'Running':True}}),patch.object(subprocess,'run',return_value=subprocess.CompletedProcess([],1,'','secret failure')):
            with self.assertRaisesRegex(ValueError, 'status.*pi-sandbox-factory-fixture.*status 1.*secret failure'):
                h.request(config,'status')

    def test_model_reply_errors_distinguish_engine_provider_and_format_failures(self):
        cases = (
            (255, '', 'Error: unable to find user node: no matching entries in passwd file',
             'exited with status 255', 'unable to find user node'),
            (1, '{"error":"Model service HTTP 401: invalid API key"}', '',
             'exited with status 1', 'Model service HTTP 401: invalid API key'),
            (0, 'not-json', '', 'returned invalid JSON', 'not-json'),
            (0, '[]', '', 'returned list JSON', 'must return an object'),
            (0, 'null', '', 'returned NoneType JSON', 'must return an object'),
        )
        for code, stdout, stderr, stage, detail in cases:
            with self.subTest(code=code, stdout=stdout), \
                    patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}), \
                    patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], code, stdout, stderr)):
                with self.assertRaises(ValueError) as caught:
                    h.request({'name':'fixture','engine':'podman'}, 'catalogue')
                message = str(caught.exception)
                self.assertIn('catalogue in pi-sandbox-factory-fixture', message)
                self.assertIn(stage, message)
                self.assertIn(detail, message)
                if code:
                    self.assertNotIn('invalid JSON', message)

    def test_failed_credential_import_restores_previous_routes(self):
        with tempfile.TemporaryDirectory() as temp:
            config={'name':'fixture','engine':'podman','network':'allowlist','hosted_connections':{'openrouter':{}}}
            before=copy.deepcopy(config)
            with patch.object(sandbox,'update_network') as network, patch.object(h,'request',return_value={}), \
                 patch.object(inference,'up') as up, patch.object(inference,'credentials',side_effect=ValueError('missing key')):
                with self.assertRaises(ValueError):h.save(config,temp,{'provider':'together','key':''})
            self.assertEqual(up.call_count,2)
            self.assertEqual(up.call_args.args[0],before)
            network.assert_not_called()
            self.assertEqual(config,before)
            self.assertFalse((Path(temp)/'config.json').exists())

    def test_profile_region_and_deployment_validation(self):
        config={'hosted_connections':{'amazon-bedrock':{'region':'eu-west-1'}}}
        with self.assertRaises(ValueError):h.select(config,'azure','gpt-4o')
        with self.assertRaises(ValueError):h.select(config,'amazon-bedrock','model',profile_id='arn:aws:bedrock:us-east-1:123:inference-profile/x')
        with patch.object(h,'request',return_value={'ok':True}) as request:
            h.select(config,'amazon-bedrock','model',profile_id='arn:aws:bedrock:eu-west-1:123:inference-profile/x',test=True)
            self.assertEqual(request.call_args.args[1],'test')

    def test_service_saves_and_removes_using_saved_configuration(self):
        from ai_sandbox_factory.sandbox_tui import Service
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / 'fixture'
            state.mkdir()
            config = {'name': 'fixture', 'engine': 'podman', 'network': 'unrestricted'}
            (state / 'config.json').write_text(json.dumps(config))
            service = Service(temp)
            with patch.object(h, 'request', return_value={'configured': True}) as request, patch.object(inference,'build'), patch.object(inference,'up'), patch.object(inference,'down'), patch.object(inference,'credentials',return_value={}) as credentials:
                service.hosted_save('fixture', {'provider': 'openrouter', 'key': 'private-fixture'})
                saved = service.config('fixture')
                self.assertEqual(saved['hosted_connections'], {'openrouter': {}})
                checks_file = state / 'runtime-config/provider-connection-checks.json'
                checks_text = checks_file.read_text()
                checks = json.loads(checks_text)
                self.assertEqual(checks['openrouter']['target'], 'https://openrouter.ai/api/v1/key')
                self.assertNotIn('private-fixture', checks_text)
                self.assertNotIn('private-fixture', (state / 'config.json').read_text())
                self.assertNotIn('state_path', saved)
                self.assertEqual(credentials.call_args.args[2]['credentials'],{'key':'private-fixture'})
                self.assertNotIn('private-fixture',str(request.call_args_list))
                self.assertEqual(request.call_args.kwargs['endpoint'],'http://127.0.0.1:19431/r/openrouter/api/v1')
                service.hosted_remove('fixture', 'openrouter')
                self.assertEqual(service.config('fixture')['hosted_connections'], {})
                self.assertEqual(json.loads(checks_file.read_text()), {})
                self.assertEqual(request.call_args.args[1], 'remove')

    def test_version_record_failure_does_not_interrupt_network_or_client_configuration(self):
        from ai_sandbox_factory import container_updates
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / 'allowlist.txt').write_text('')
            config = {'name': 'fixture', 'engine': 'podman', 'network': 'allowlist'}
            events = []
            def request(cfg, action, **kwargs):
                events.append(action)
                return {}
            def record(*args, **kwargs):
                events.append('record')
                raise OSError('cannot write applied versions')
            with patch.object(h, 'request', side_effect=request), patch.object(inference, 'build'), \
                 patch.object(inference, 'up'), patch.object(inference, 'credentials', return_value={}), \
                 patch.object(sandbox, 'update_network', side_effect=lambda *args, **kwargs: events.append('network')), \
                 patch.object(container_updates, 'record_applied', side_effect=record):
                with self.assertRaisesRegex(OSError, 'cannot write applied versions'):
                    h.save(config, state, {'provider': 'openrouter', 'key': 'synthetic-key'})
            self.assertEqual(events, ['status', 'network', 'configure', 'record'])
            self.assertIn('openrouter', json.loads((state / 'config.json').read_text())['hosted_connections'])
            self.assertTrue((state / 'runtime-config/provider-connection-checks.json').is_file())

    def test_stopped_sandbox_has_actionable_error(self):
        with patch.object(sandbox, 'inspect', return_value={'State': {'Running': False}}), patch.object(subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'Start the sandbox'):
                h.request({'name': 'fixture', 'engine': 'podman'}, 'status')
            run.assert_not_called()

    def test_plugin_key_goes_only_to_companion(self):
        from ai_sandbox_factory import model_providers
        config={'name':'test','engine':'podman','model_providers':[
            {'name':'company','manifest':{'inference':{'origin':'https://models.example','auth':{'type':'bearer'}}}}]}
        with patch.object(inference,'credentials') as credentials,patch.object(sandbox,'run',return_value=subprocess.CompletedProcess([],0,'{"state":"ready","message":"configured"}')) as run:
            model_providers.configure(config,Path('/tmp/fixture'),provider='company',secret='private-fixture')
        self.assertEqual(credentials.call_args.args[2]['credentials'],{'key':'private-fixture'})
        self.assertNotIn('private-fixture',str(run.call_args))

    def test_failed_start_restores_previous_routes(self):
        config={'name':'fixture','engine':'podman','hosted_connections':{'openrouter':{}}}
        with tempfile.TemporaryDirectory() as temp,patch.object(h,'request',return_value={}),patch.object(inference,'up',side_effect=[ValueError('startup failed'),None]) as up:
            with self.assertRaisesRegex(ValueError,'startup failed'):h.save(config,temp,{'provider':'together','key':'fixture'})
            self.assertEqual(up.call_args.args[0],config)

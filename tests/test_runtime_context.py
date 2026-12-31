import json
from pathlib import Path
import re
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_sandbox_factory import primary_agents, prompt_library, request_access, runtime_context, sandbox
from ai_sandbox_factory.containers.dev.shared import request_contract as contract
from ai_sandbox_factory.sandbox_options import write_json


class SandboxContextTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.config = {'name': 'settings-test', 'engine': 'podman', 'network': 'allowlist',
                       'workspace': str(self.state)}
        write_json(self.state / 'config.json', self.config)
        (self.state / 'allowlist.txt').write_text('initial.example:443\n')
        (self.state / 'squid.conf').write_text(sandbox.network_policy(self.config, [('initial.example', 443)]))
        self.path = self.state / 'runtime-config/sandbox-state.json'

    def read(self):
        return json.loads(self.path.read_text())

    def test_pi_scratch_and_display_advice_tracks_available_shells(self):
        for inner in (True, False):
            for mode in ('automatic', 'assisted', 'manual', 'off'):
                with self.subTest(inner=inner, approval=mode):
                    config = {**self.config, 'options': {'inner_sandbox': inner, 'approval': mode}}
                    write_json(self.state / 'config.json', config)
                    runtime_context.publish_saved(self.state)
                    guide = self.read()['securityGuidance']
                    for phrase in ('$TMPDIR', 'mktemp -d /tmp/', 'missing source path', 'read-only check'):
                        self.assertEqual(phrase in guide, inner, phrase)
                    self.assertEqual('xvfb-run -a' in guide, inner and mode != 'off')

    def test_hermes_turn_uses_the_saved_profile_and_available_tools(self):
        import runpy
        config = {**self.config, 'primary_agent': 'hermes', 'profile': sandbox.load_profile('base')}
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        module = runpy.run_path(str(sandbox.ROOT / 'containers/hermes/factory/context.py'))
        initial, changes = module['initial'], module['changes']
        initial.__globals__.update(STATE=self.path, _root=lambda: self.state / 'sections')
        for mode, label in [('allowlist', 'Restricted'), ('unrestricted', 'Unrestricted')]:
            write_json(self.state / 'config.json', {**config, 'network': mode})
            runtime_context.publish_saved(self.state)
            text = initial({'session_id': mode})
            self.assertIsNone(changes(session_id=mode))
            self.assertIn('Network: ' + label, text)
            self.assertIn('native terminal and file tools', text)
            for phrase in ('localhost means their device', 'Never offer a loopback link', 'browser_exec',
                           'If desktop_preview is available', 'self-contained HTML file', 'labeled screenshot'):
                self.assertEqual(text.count(phrase), 1, phrase)
            self.assertNotIn('workspace_shell', text)
            self.assertIn((sandbox.ROOT / 'profiles/base/profile.md').read_text().strip(), text)
            self.assertNotIn('bash_escalate', text)
            values = self.read()['values']
            self.assertNotIn('Goal tracking', values)
            self.assertNotIn('Inner command sandbox', values)
            self.assertNotIn('Protect workspace credentials', values)
            self.assertIn('Hermes', values['Tool permissions'])

            if mode == 'allowlist':
                frozen = text
        self.assertEqual(initial({'session_id': 'allowlist'}), frozen)
        notice = changes(session_id='allowlist')['context']
        self.assertIn('Network: Unrestricted', notice)
        self.assertNotIn('native terminal and file tools', notice)
        self.assertNotIn('Never offer a loopback link', notice)
        self.assertLess(len(notice), 1024)
        row = {'role': 'user', 'content': 'Question', 'api_content': 'Question\n\n' + notice}
        self.assertIsNone(changes('allowlist', [row]))
        self.assertEqual(changes('allowlist', [])['context'], notice)  # never sent / undone
        self.assertIn('Website categories: no longer configured', notice)
        meta = {'typed_ask': 'caption'}
        image = {'role': 'user', 'content': 'caption\n[screenshot]\n' + notice, 'display_metadata': meta}
        self.assertIsNone(changes('allowlist', [image]))
        parts = [{'type': 'text', 'text': 'caption'}, {'type': 'text', 'text': notice}, {'type': 'image_url'}]
        image['content'] = parts
        self.assertEqual(changes('allowlist', [image])['context'], notice)
        parts.append({'type': 'text', 'text': notice})
        self.assertIsNone(changes('allowlist', [image]))
        state = self.read()
        write_json(self.path, {**state, 'revision': 'guidance-only'})
        self.assertIn('Sandbox guidance updated.', changes('allowlist', [row])['context'])
        state['values'].update({str(i): 'x' * 110 for i in range(10)})
        write_json(self.path, {**state, 'revision': 'many-changes'})
        self.assertIn('Multiple settings changed.', changes('allowlist', [row])['context'])
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        self.assertIn('Network: Restricted', changes('allowlist', [row])['context'])
        self.assertIsNone(changes('allowlist', []))
        self.assertEqual(initial({'session_id': 'allowlist'}), frozen)

    def test_hermes_camera_projection_preserves_caption_without_touching_history(self):
        module = runpy.run_path(str(sandbox.ROOT / 'containers/hermes/factory/mobile_images.py'))
        root = self.state / 'native-inputs'
        name = str(root / ('1' * 64) / 'Photo sample.jpg')
        hint = f'[Image attached at: {name}]'
        for caption in ('', 'My caption\n[screenshot]\nSandbox update: current Factory settings.'):
            ask = (caption + '\n\n' if caption else '') + hint
            for extra in ('', '\nSandbox update: current Factory settings. [1234567890abcdef]'):
                content = ask + '\n[screenshot]' + extra
                row = {'role': 'user', 'content': content}
                if extra:
                    row['display_metadata'] = {'typed_ask': ask}
                rendered = module['display'](row, root, lambda name: repr(name))
                self.assertEqual(rendered['content'], (caption + '\n' if caption else '') + '@image:' + repr(name))
                self.assertEqual(row['content'], content)
                fallback = module['display'](row, self.state, repr)
                self.assertEqual(fallback['content'], ask + '\n[screenshot]')
        literal = {'role': 'user', 'content': 'Look here\n[screenshot]\nFactory settings'}
        self.assertIs(module['display'](literal, root, repr), literal)

    def test_mobile_voice_only_transcribes_a_failed_local_upload(self):
        module = runpy.run_path(str(sandbox.ROOT / 'containers/hermes/factory/mobile_voice.py'))
        root = self.state / 'attachments'
        root.mkdir()
        clip = root / 'voice-message-01234567-abcd-4567-89ab-0123456789ab.m4a'
        prefix = f'Listen to this voice message and respond to it.\nMEDIA:{clip}\n@file:{clip}\n\n'
        failure = '[voice message could not be transcribed automatically; the audio is attached above]'
        match = module['_FAILED'].fullmatch
        note = match(prefix + failure)
        self.assertIsNotNone(note)
        for text in (prefix + 'Transcript:\nAlready done', 'Other text\n' + prefix + failure,
                     prefix.replace('@file:', '@file:/other') + failure, failure):
            self.assertIsNone(match(text))

        def transcribe(path):
            self.assertEqual(Path(path).read_bytes(), clip.read_bytes())
            return {'success': True, 'transcript': 'A test @file:reference'}

        recover = module['recover']
        clip.write_bytes(b'1234ftypmp42')
        self.assertEqual(recover(note, self.state, transcribe), f'MEDIA:{clip}\n\nTranscript:\nA test @file:reference')
        with self.assertRaises(ValueError):
            recover(note, self.state / 'different', self.fail)
        with self.assertRaises(ValueError):
            recover(note, self.state, lambda _: {'success': False})
        clip.write_bytes(b'bad file')
        with self.assertRaises(ValueError):
            recover(note, self.state, self.fail)
        clip.unlink()
        clip.symlink_to(self.state / 'config.json')
        with self.assertRaises(OSError):
            recover(note, self.state, self.fail)

    def test_all_agents_expect_update_notices_and_can_request_settings_changes(self):
        header = 'Sandbox update: current Factory settings.'
        for agent in ('pi', 'codex', 'claude', 'agy'):
            for network in ('allowlist', 'unrestricted'):
                with self.subTest(agent=agent, network=network):
                    config = {**self.config, 'primary_agent': agent, 'network': network}
                    write_json(self.state / 'config.json', config)
                    runtime_context.publish_saved(self.state)
                    if agent == 'pi':
                        context = self.read()['securityGuidance']
                        directory = 'runtime-config'
                    else:
                        context = primary_agents.guidance(config, self.state)
                        directory = 'primary-runtime'
                    for expected in ('The user can change this sandbox’s settings in Factory',
                                     'ask the user for the smallest change', 'on a subsequent turn',
                                     '"' + header + '"', 'in place of older Factory settings',
                                     'project instructions still apply', runtime_context.REFERENCE):
                        self.assertIn(expected, context)
                    self.assertIn('host.docker.internal:PORT', context)
                    self.assertIn('service’s listening address', context)
                    self.assertEqual('host.docker.internal:4280' in context, network == 'allowlist')
                    self.assertEqual(context.count('"' + header + '"'), 1)
                    reference = (self.state / directory / 'sandbox-context.md').read_text()
                    document = json.loads((self.state / directory / 'sandbox-state.json').read_text())
                    self.assertIn('"Network": "' + document['values']['Network'] + '"', reference)
                    self.assertIn('"' + header + '"', reference)

    def test_publication_uses_applied_network_and_ignores_comments_and_rule_order(self):
        config = {**self.config, 'primary_agent': 'codex'}
        write_json(self.state / 'config.json', config)
        self.path = self.state / 'primary-runtime/sandbox-state.json'
        runtime_context.publish_saved(self.state)
        old_revision = self.read()['revision']
        with patch.object(sandbox, 'inspect', return_value=None):
            saved = sandbox.update_network(config, self.state, 'one.example:80\ntwo.example:443\n')
            doc = self.read()
            self.assertNotEqual(doc['revision'], old_revision)
            self.assertEqual(doc['values']['Additional allowed destinations'], 'one.example:80, two.example:443')
            previous = self.path.stat()
            sandbox.update_network(saved, self.state, 'two.example:443 # comment\none.example:80\n')
            self.assertEqual(self.read(), doc)
            self.assertEqual(self.path.stat().st_ino, previous.st_ino)
        write_json(self.state / 'config.json', {**saved, 'network': 'unrestricted'})
        runtime_context.publish_saved(self.state)
        self.assertEqual(self.read()['network'], 'unrestricted')
        self.assertEqual(self.read()['values']['Network'], 'Unrestricted')
        self.assertNotIn('Additional allowed destinations', self.read()['values'])

    def publish_enrolled(self, config, capabilities):
        runtime = request_access.runtime(self.state, config)
        self.request_token = 'synthetic-request-test'.ljust(43, 'x')
        entry = {'version': contract.VERSION, 'instance': '1' * 32, 'name': config['name'],
                 'root': request_access.identity(config, self.state.parent), 'committed': True,
                 'token': self.request_token, 'capabilities': list(capabilities)}
        request_access._write(runtime / 'settings-request.json', {'version': contract.VERSION, 'token': self.request_token})
        request_access._write(self.state / 'settings-requests/enrollment.json', entry)
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        return runtime

    def test_initial_guidance_and_reference_follow_enrollment_on_all_agents(self):
        gpu = 'intel:0000:00:02.0:9a60'
        self.enterContext(patch('ai_sandbox_factory.gpu_access.inventory',
                                return_value=([{'id': gpu, 'label': 'Intel GPU', 'device': '/dev/dri/renderD128'}], [])))
        for agent in ('pi', 'codex', 'claude', 'agy'):
            config = {**self.config, 'primary_agent': agent}
            for caps in (tuple(contract.INTENTS), (contract.PACKAGES,), (contract.DESTINATIONS,), (contract.SEARCH,), ()):
                with self.subTest(agent=agent, capabilities=caps):
                    runtime = self.publish_enrolled(config, caps)
                    current = json.loads((runtime / 'sandbox-state.json').read_text())
                    reference = (runtime / 'sandbox-context.md').read_text()
                    initial = current['securityGuidance'] if agent == 'pi' else primary_agents.guidance(config, self.state)
                    self.assertIn(initial.strip(), reference)
                    self.assertFalse(self.request_token in reference or self.request_token in json.dumps(current))
                    for text in (initial, reference):
                        self.assertEqual('exact hostname or IP address and port with sandbox_request' in text, contract.DESTINATIONS in caps)
                        self.assertEqual('ask the user to allow the specific hostname' in text, contract.DESTINATIONS not in caps)
                        self.assertEqual('request Web Search with sandbox_request' in text, contract.SEARCH in caps)
                        manual_search = ('Web Search is off. Ask the user' if agent == 'pi' else
                                         'If a search is needed, ask the user to enable it')
                        self.assertEqual(manual_search in text, contract.SEARCH not in caps)
                        self.assertEqual('Actions → Install system packages' in text, contract.PACKAGES not in caps)
                    self.assertNotIn('"action": "submit"', initial)
                    self.assertEqual('cannot supply credentials or configure a new provider' in reference,
                                     agent == 'pi' and contract.SEARCH in caps)
                    self.assertEqual('start a new Pi chat' in initial, agent == 'pi')
                    self.assertEqual('Existing chats keep their saved tool selection' in reference,
                                     agent == 'pi' and contract.SEARCH in caps)
                    if agent == 'pi':
                        self.assertEqual('Use ask_user_question for a settings request' in initial, not caps)
                    self.assertEqual('ask the user to allow its hostname or IP address and port' in reference, contract.DESTINATIONS not in caps)
                    for intent in contract.INTENTS:
                        self.assertEqual(f'"type": "{intent}"' in reference, intent in caps)
                    self.assertEqual(gpu in reference, contract.GPU in caps)

    def test_enrollment_without_a_gpu_keeps_other_request_examples(self):
        with patch('ai_sandbox_factory.gpu_access.inventory', return_value=([], [])):
            for agent in ('pi', 'codex', 'claude', 'agy'):
                with self.subTest(agent=agent):
                    runtime = self.publish_enrolled({**self.config, 'primary_agent': agent}, contract.INTENTS)
                    reference = (runtime / 'sandbox-context.md').read_text()
                    self.assertIn('None detected on this host.', reference)
                    self.assertNotIn(f'"type": "{contract.GPU}"', reference)
                    for intent in (contract.PACKAGES, contract.DESTINATIONS, contract.SEARCH):
                        self.assertIn(f'"type": "{intent}"', reference)

    def test_resumed_hook_does_not_repeat_request_examples_after_enrollment(self):
        hook = runpy.run_path(str(sandbox.ROOT / 'containers/primary-worker/sandbox-update.py'))
        config = {**self.config, 'primary_agent': 'claude'}
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        path = request_access.runtime(self.state, config) / 'sandbox-state.json'
        kwargs = {'snapshot': path, 'receipts': self.state / 'hook-receipts', 'client': 'fixture-client'}
        turn = {'session_id': 'fixture-session', 'prompt_id': 'one'}
        first = hook['handle']('claude', 'before', turn, **kwargs)
        self.assertIn('Network: Restricted', first['hookSpecificOutput']['additionalContext'])
        hook['handle']('claude', 'after', turn, **kwargs)
        runtime = self.publish_enrolled(config, contract.INTENTS)
        resumed = hook['handle']('claude', 'before', {**turn, 'prompt_id': 'two'}, **kwargs)
        notice = resumed['hookSpecificOutput']['additionalContext']
        self.assertIn('Sandbox guidance: updated', notice)
        self.assertIn(runtime_context.REFERENCE, notice)
        self.assertLessEqual(len(notice.encode()), hook['MESSAGE_BYTES'])
        self.assertNotIn('sandbox_request', notice)
        self.assertNotIn('"reason"', notice)
        self.assertNotIn('"action"', notice)
        reasons = re.findall(r'"reason": "([^"]+)"', (runtime / 'sandbox-context.md').read_text())
        self.assertTrue(reasons)
        for reason in reasons:
            self.assertNotIn(reason, notice)
        self.assertFalse(self.request_token in notice)

    def test_unrestricted_reference_skips_only_the_destination_example(self):
        runtime = self.publish_enrolled({**self.config, 'network': 'unrestricted'}, contract.INTENTS)
        reference = (runtime / 'sandbox-context.md').read_text()
        self.assertNotIn(f'"type": "{contract.DESTINATIONS}"', reference)
        self.assertIn(f'"type": "{contract.SEARCH}"', reference)
        self.assertIn(f'"type": "{contract.PACKAGES}"', reference)

    def test_enabled_pi_search_reference_explains_missing_tools_even_without_a_request_helper(self):
        config = {**self.config, 'options': {'web_access': {'enabled': True}}}
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        reference = (self.state / 'runtime-config/sandbox-context.md').read_text()
        for text in (self.read()['securityGuidance'], reference):
            self.assertIn('If web_enable is available, call it', text)
            self.assertIn('start a new Pi chat', text)

    def test_pi_enabled_search_keeps_provider_setup_and_network_requests_separate(self):
        selected = {'web_access': {'enabled': True, 'providers': {'brave': {}}}}
        for caps in ((contract.SEARCH,), (contract.DESTINATIONS, contract.SEARCH)):
            with (self.subTest(capabilities=caps),
                  patch.object(request_access, 'capabilities', autospec=True, return_value=caps) as project):
                text = runtime_context.pi_security(self.config, selected, 'allowlist', self.state)
                project.assert_called_once_with(self.config, self.state)
                self.assertIn('no ready provider', text)
                self.assertIn('configure one in Factory', text)
                self.assertEqual('If a page needed for the task is blocked, request its exact hostname' in text,
                                 contract.DESTINATIONS in caps)
                self.assertEqual('If a page is blocked, report the hostname and ask the user' in text,
                                 contract.DESTINATIONS not in caps)
                self.assertIn('do not bypass the policy', text)

    def test_pi_disabled_search_names_missing_provider_setup_before_applying_request(self):
        for provider, settings, ready in (('brave', {}, False), ('brave', {'has_key': True}, True),
                                          ('exa', {}, True)):
            with self.subTest(provider=provider, ready=ready):
                search = {'enabled': False, 'mode': provider, 'providers': {provider: settings}}
                config = {**self.config, 'options': {'web_access': search}}
                runtime = self.publish_enrolled(config, (contract.SEARCH,))
                text = json.loads((runtime / 'sandbox-state.json').read_text())['securityGuidance']
                self.assertIn('request Web Search with sandbox_request', text)
                self.assertEqual('before the request can be applied' in text, not ready)

    def test_gateway_rollback_keeps_previous_published_revision(self):
        runtime_context.publish_saved(self.state)
        original = self.path.read_bytes()
        with (patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}}),
              patch.object(sandbox, 'restart_existing'),
              patch.object(sandbox, 'ensure_gateway', side_effect=[ValueError('fixture gateway offline'), None])):
            with self.assertRaisesRegex(ValueError, 'fixture gateway offline'):
                sandbox.update_network(self.config, self.state, 'changed.example:80')
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual((self.state / 'allowlist.txt').read_text(), 'initial.example:443\n')

    def test_cancelled_settings_do_not_publish_a_previous_unapplied_candidate(self):
        config = {**self.config, 'primary_agent': 'codex'}
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        public = self.state / 'primary-runtime/sandbox-state.json'
        before = public.read_bytes()
        candidate = {**config, 'network': 'unrestricted'}
        write_json(self.state / 'config.json', candidate)
        gate = self.state / 'cancelled'
        gate.mkdir()
        sandbox.apply_settings(candidate, self.state, {'codex_web_search': True}, apply_gate=gate)
        self.assertEqual(public.read_bytes(), before)

    def test_nested_readiness_and_profile_preparation_do_not_publish_candidate(self):
        runtime_context.publish_saved(self.state)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'editor failed'):
            with runtime_context.applied(self.state):
                write_json(self.state / 'config.json', {**self.config, 'network': 'unrestricted'})
                with runtime_context.applied(self.state):
                    runtime_context.publish_saved(self.state)
                self.assertEqual(self.path.read_bytes(), original)
                raise ValueError('editor failed')
        write_json(self.state / 'profile-preparation/record.json', {})
        runtime_context.publish_saved(self.state)
        self.assertEqual(self.path.read_bytes(), original)

    def test_snapshot_uses_only_workspace_paths_and_public_grants(self):
        config = {**self.config, 'workspace': '/host/private/project', 'working_directory': 'src',
                  'extra_folders': [{'source': '/host/private/data', 'name': 'reports', 'read_only': True}],
                  'env_file': '/host/private/credentials', 'pi_config': '/host/private/pi',
                  'profile': {'name': 'backend', 'digest': 'abc123', 'path': '/host/private/snapshot',
                              'services': {'database': {'description': 'Fixture database',
                                                       'ssh': {'user': 'root', 'port': 22},
                                                       'environment': {'PASSWORD': 'fixture-password'}}}},
                  'ssh': {'hosts': [{'alias': 'server', 'hostname': 'server.example', 'port': 22,
                                     'user': 'developer', 'host_keys': ['fixture-private-material']}]},
                  'connector_ids': ['tasks'], 'connector_operations': {'tasks': ['status']},
                  'aws_access': {'region': 'eu-west-1', 'role': 'arn:aws:iam::000000000000:role/Test',
                                 'profile': '/host/private/aws',
                                 'grants': [{'Action': 's3:GetObject', 'Resource': 'arn:aws:s3:::fixture/*'}]},
                  'model_providers': [{'name': 'local', 'settings': {'token': 'fixture-secret'}}]}
        write_json(self.state / 'runtime-config/sandbox-system-prompt.json',
                   {'name': 'Review', 'text': 'fixture-private-addendum'})
        write_json(self.state / 'connector-manifests/tasks.json', {
            'version': 1, 'id': 'tasks', 'title': 'Task status',
            'description': 'Read a task status.', 'documentation': 'Use the status request.',
            'operations': {'status': 'https://tasks.example.test/status'}})
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        document = self.read()
        self.assertEqual(document['values']['Starting folder for new sessions'], '/workspace/src')
        self.assertIn('/mnt/reports (read-only)', document['values']['Folders'])
        self.assertIn('tasks (status)', document['values']['HTTPS connector grants'])
        self.assertIn('s3:getobject on arn:aws:s3:::fixture/*', document['values']['AWS permissions'])
        self.assertIn('database', document['values']['Profile services'])
        self.assertEqual(document['values']['Network'], 'Restricted')
        for private in ('fixture-password', 'fixture-private', 'fixture-secret', '/host/private'):
            self.assertNotIn(private, self.path.read_text())
        reference = (self.state / 'runtime-config/sandbox-context.md').read_text()
        for private in ('fixture-password', 'fixture-private-material', 'fixture-secret', '/host/private'):
            self.assertNotIn(private, reference)
        self.assertIn('fixture-private-addendum', reference, 'User-supplied instructions remain available')

    def test_large_destination_lists_preserve_every_host_and_detect_changes_after_preview(self):
        rules = [f'host-{number:03d}.example:443' for number in range(100)]
        allowlist = self.state / 'allowlist.txt'
        allowlist.write_text('\n'.join(rules))
        first = runtime_context.snapshot(self.config, self.state)
        label = 'Additional allowed destinations'
        self.assertIn(runtime_context.REFERENCE, first['values'][label])
        self.assertNotIn(rules[-1], first['values'][label])
        self.assertEqual(first['details'][label].split(', '), rules)
        allowlist.write_text('\n'.join(rules[:-1] + ['replaced.example:443']))
        second = runtime_context.snapshot(self.config, self.state)
        self.assertNotEqual(first['revision'], second['revision'])
        self.assertNotEqual(first['values'][label], second['values'][label])

    def test_native_client_preferences_state_when_they_take_effect(self):
        config = {**self.config, 'primary_agent': 'claude'}
        doc = runtime_context.snapshot(config, self.state)
        self.assertNotIn('securityGuidance', doc)
        self.assertNotIn('Inner command sandbox', doc['values'])
        self.assertEqual(doc['values']['Web Search for newly opened clients'], 'Off')
        updated = runtime_context.snapshot({**config, 'options': {'claude_web_search': True}}, self.state)
        changed = {label for label in doc['values'] if doc['values'][label] != updated['values'][label]}
        self.assertEqual(changed, {'Web Search for newly opened clients'})
        self.assertNotEqual(doc['revision'], updated['revision'])

    def test_embedding_endpoint_edits_are_visible_without_a_model_change(self):
        config = {**self.config, 'options': {
            'knowledge_embedding': 'endpoint', 'knowledge_embedding_url': 'https://embed.example.test/v1',
            'knowledge_embedding_model': 'fixture-embedding'}}
        before = runtime_context.snapshot(config, self.state)
        self.assertEqual(before['values']['Document search endpoint'], 'https://embed.example.test/v1')
        after = runtime_context.snapshot({**config, 'options': {
            **config['options'], 'knowledge_embedding_url': 'https://other.example.test/v1'}}, self.state)
        self.assertNotEqual(before['revision'], after['revision'])
        self.assertEqual(before['values']['Document search embeddings'], after['values']['Document search embeddings'])

    def test_reference_keeps_complete_values_guidance_and_relevant_examples(self):
        rules = [f'host-{number:03d}.example:443' for number in range(100)]
        (self.state / 'allowlist.txt').write_text('\n'.join(rules))
        runtime_context.publish_saved(self.state)
        reference = self.state / 'runtime-config/sandbox-context.md'
        text = reference.read_text()
        for host in rules:
            self.assertIn(host, text)
        self.assertIn('Network is Restricted', text)
        self.assertIn('bash_escalate', text)
        self.assertIn('nohup python3 -m http.server', text)
        self.assertNotIn('https://example.com', text)
        config = {**self.config, 'network': 'unrestricted', 'options': {'browser': False}}
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        text = reference.read_text()
        self.assertIn('Network is Unrestricted', text)
        self.assertIn('https://example.com', text)
        self.assertNotIn('http.server', text)
        self.assertNotIn(rules[-1], text)

    def test_snapshot_write_failure_restores_the_previous_reference(self):
        runtime_context.publish_saved(self.state)
        reference = self.state / 'runtime-config/sandbox-context.md'
        original = reference.read_bytes()
        write_json(self.state / 'config.json', {**self.config, 'network': 'unrestricted'})
        write = runtime_context.write_text
        def fail_snapshot(path, text):
            if path == self.path:
                raise OSError('fixture snapshot write failed')
            write(path, text)
        with patch.object(runtime_context, 'write_text', side_effect=fail_snapshot):
            with self.assertRaisesRegex(OSError, 'snapshot write failed'):
                runtime_context.publish_saved(self.state)
        self.assertEqual(reference.read_bytes(), original)

    def test_public_web_keeps_proxy_transport_and_reports_actual_policy(self):
        config = {**self.config, 'profile': sandbox.load_profile('base'), 'network': 'public-web',
                  'common': {'path': str(sandbox.ROOT / 'containers/dev')},
                  'options': {'web_access': {'enabled': True}},
                  'website_groups': {'inactive': {'domains': ['inactive.example']}}}
        sandbox.prepare_options(config, self.state)
        snapshot = runtime_context.snapshot(config, self.state)
        self.assertEqual(snapshot['network'], 'allowlist')
        self.assertEqual(snapshot['values']['Network'], 'All public websites')
        self.assertNotIn('Website categories', snapshot['values'])
        self.assertNotIn('Unrestricted', snapshot['securityGuidance'])
        self.assertIn('public websites', snapshot['securityGuidance'])
        self.assertEqual(sandbox.shell_network_policy(config, self.state)['allowedDomains'], ['initial.example:443'])
        search = json.loads((self.state / 'runtime-config/web-search.json').read_text())
        self.assertEqual(search['proxy'], 'http://127.0.0.1:3128')
        self.assertTrue(search['lockProxy'])

    def test_reference_is_readable_through_pi_tools_without_opening_its_private_directory(self):
        config = {**self.config, 'profile': sandbox.load_profile('base'),
                  'common': {'path': str(sandbox.ROOT / 'containers/dev')}}
        sandbox.prepare_options(config, self.state)
        policy = json.loads((self.state / 'runtime-config/permissions.json').read_text())['permission']
        filesystem = json.loads((self.state / 'runtime-config/sandbox.json').read_text())['filesystem']
        for path in (runtime_context.REFERENCE, '/opt/pi-security/config/sandbox-context.md'):
            self.assertEqual(policy['path'][path], 'allow')
            self.assertEqual(policy['external_directory_write'][path], 'deny')
            self.assertIn(path, filesystem['additionalAllowRead'])
        self.assertEqual(policy['path']['/opt/pi-security/*'], 'deny')

    def test_reference_guidance_changes_notify_existing_chats_without_changing_setting_values(self):
        config = {**self.config, 'primary_agent': 'claude'}
        write_json(self.state / 'config.json', config)
        runtime_context.publish_saved(self.state)
        path = self.state / 'primary-runtime/sandbox-state.json'
        before = json.loads(path.read_text())
        with patch.object(runtime_context, 'reference_text', return_value='Updated sandbox guidance.\n'):
            runtime_context.publish_saved(self.state)
        after = json.loads(path.read_text())
        self.assertEqual(before['values'], after['values'])
        self.assertNotEqual(before['revision'], after['revision'])
        self.assertNotEqual(before['guidanceRevision'], after['guidanceRevision'])

    def test_live_pi_security_instructions_come_from_committed_choices(self):
        config = {**self.config, 'profile': sandbox.load_profile('base'), 'workspace': str(self.state),
                  'common': {'path': str(sandbox.ROOT / 'containers/dev')}}
        write_json(self.state / 'config.json', config)
        sandbox.prepare_options(config, self.state)
        runtime_context.publish_saved(self.state)
        security = self.state / 'runtime-config/security.md'
        self.assertEqual(self.read()['securityGuidance'], security.read_text())
        previous = self.read()
        candidate = {**config, 'network': 'unrestricted'}
        with self.assertRaisesRegex(ValueError, 'fixture rejection'):
            with runtime_context.applied(self.state):
                sandbox.prepare_options(candidate, self.state)
                self.assertIn('Network is Unrestricted', security.read_text())
                self.assertEqual(self.read(), previous)
                raise ValueError('fixture rejection')
        self.assertEqual(self.read(), previous)
        write_json(self.state / 'config.json', candidate)
        runtime_context.publish_saved(self.state)
        self.assertIn('Network is Unrestricted', self.read()['securityGuidance'])
        self.assertNotEqual(self.read()['revision'], previous['revision'])
        with patch.object(runtime_context, 'pi_security', return_value='Revised Factory instructions'):
            self.assertNotEqual(runtime_context.snapshot(candidate, self.state)['revision'], self.read()['revision'])

    def test_provider_mappings_and_prepared_snapshots_publish_only_provider_names(self):
        configured = {'local': {'endpoint': '/host/private/local', 'token': 'fixture-secret'}}
        prepared = [{'name': 'local', 'path': '/host/private/package', 'settings': configured['local']}]
        original = runtime_context.snapshot({**self.config, 'model_providers': prepared}, self.state)
        draft = runtime_context.snapshot({**self.config, 'model_providers': configured}, self.state)
        self.assertEqual(original, draft)
        self.assertEqual(draft['values']['Model providers'], 'local')
        self.assertNotIn('/host/private', json.dumps(draft))
        self.assertNotIn('fixture-secret', json.dumps(draft))

    def test_native_addon_refreshes_reference_before_publishing_changed_revision(self):
        from ai_sandbox_factory import primary_agents, registry
        config = {**self.config, 'primary_agent': 'claude', 'workspace': str(self.state)}
        write_json(self.state / 'config.json', config)
        primary_agents.write_context(config, self.state)
        runtime_context.publish_saved(self.state)
        public_file = self.state / 'primary-runtime/sandbox-state.json'
        context = self.state / 'primary-runtime/context.md'
        with patch.object(registry, 'root', return_value=self.state / 'library'):
            prompt_library.assign(self.state, {'name': 'Review', 'text': 'Read the fixture instructions.'})
            self.assertIn('Read the fixture instructions.', context.read_text())
            self.assertNotIn('Read the fixture instructions.', public_file.read_text())
            published = public_file.read_bytes()
            for module, function in [(primary_agents, 'write_context'), (runtime_context, 'publish_saved')]:
                with (self.subTest(function=function), patch.object(module, function, side_effect=OSError('fixture disk full')),
                      self.assertRaisesRegex(OSError, 'fixture disk full')):
                    prompt_library.assign(self.state, {'name': 'Changed', 'text': 'Pending fixture'})
                self.assertEqual(prompt_library.selection(self.state)['name'], 'Review')
                self.assertIn('Read the fixture instructions.', context.read_text())
                self.assertEqual(public_file.read_bytes(), published)

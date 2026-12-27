"""Hostile settings-request inputs and the shared destination policy."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from ai_sandbox_factory import sandbox
from ai_sandbox_factory.containers.dev.shared import request_contract as contract

ROOT = Path(__file__).parents[1]
TOOLS = ROOT / 'ai_sandbox_factory/containers/dev/cli-tools'


class RequestContract(unittest.TestCase):
    def setUp(self):
        self.request = {'version': 1, 'intent': {'type': 'add_destinations', 'destinations': [
            {'host': 'DOCS.Example.com', 'port': 443}]}, 'reason': 'Read the API documentation.'}

    def test_additive_intent_uses_existing_destination_semantics(self):
        self.request['intent']['destinations'] += [{'host': 'docs.example.com', 'port': 443},
                                                   {'host': 'models.example.com', 'port': 8000}]
        result = contract.validate(self.request)
        self.assertEqual(result['intent']['destinations'], [
            {'host': 'docs.example.com', 'port': 443}, {'host': 'models.example.com', 'port': 8000}])
        for row in result['intent']['destinations']:
            self.assertEqual(sandbox.parse_rules(f'{row["host"]}:{row["port"]}'), [(row['host'], row['port'])])

    def test_exact_ip_rules_round_trip_and_deduplicate(self):
        self.request['intent']['destinations'] = [
            {'host': host, 'port': 4280}
            for host in ('10.89.0.1', '2001:0DB8::5', '[2001:db8::5]')]
        normalized = contract.validate(self.request)
        self.assertEqual(normalized['intent']['destinations'], [
            {'host': '10.89.0.1', 'port': 4280}, {'host': '[2001:db8::5]', 'port': 4280}])
        self.assertEqual(contract.validate(normalized), normalized)

    def test_parser_shortcuts_cannot_smuggle_extra_destinations(self):
        for host in ('docs.example.com\nevil.example.com', 'docs.example.com #',
                     'docs.example.com:80', 'docs.example.com private', '127.0.0.1',
                     '10.89.0.1:4280', '10.89.0.1/24', '10.89.0.256', '010.89.0.1',
                     '::', '::1', '::ffff:127.0.0.1', '0.0.0.0', '[2001:db8::5]:80',
                     'fe80::5%eth0', '[2001:db8::5]/64', '*.example.com', 'https://example.com', 'example.com.', '', 'localhost'):
            with self.subTest(host=host):
                value = copy.deepcopy(self.request)
                value['intent']['destinations'][0]['host'] = host
                with self.assertRaises(ValueError):
                    contract.validate(value)
        for port in (True, False, '443', 0, 65536, 443.0, None, {'command': 'id'}):
            with self.subTest(port=port):
                value = copy.deepcopy(self.request)
                value['intent']['destinations'][0]['port'] = port
                with self.assertRaises(ValueError):
                    contract.validate(value)
        for port in (1, 65535):
            value = copy.deepcopy(self.request)
            value['intent']['destinations'][0]['port'] = port
            self.assertEqual(contract.validate(value)['intent']['destinations'][0]['port'], port)

    def test_type_confusion_and_arbitrary_operations_leave_valid_request_usable(self):
        for discriminator in ([], {}, None, 1, 'run_command', 'set_network_mode'):
            with self.subTest(discriminator=discriminator):
                value = copy.deepcopy(self.request)
                value['intent']['type'] = discriminator
                with self.assertRaises(ValueError):
                    contract.validate(value)
                self.assertEqual(contract.validate(self.request)['version'], 1)
        for key in ('sandbox', 'token', 'endpoint', 'command', 'path', 'settings'):
            value = {**self.request, key: 'caller-supplied'}
            with self.subTest(key=key), self.assertRaises(ValueError):
                contract.validate(value)
        for version in (True, '1', 2):
            with self.subTest(version=version), self.assertRaises(ValueError):
                contract.validate({**self.request, 'version': version})

    def test_search_cannot_supply_provider_keys_or_extra_options(self):
        value = {**self.request, 'intent': {'type': 'set_web_search_enabled', 'enabled': True}}
        self.assertIs(contract.validate(value)['intent']['enabled'], True)
        for extra in ({'enabled': 'yes'}, {'provider': 'new-provider'}, {'key': 'synthetic-secret'}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                contract.validate({**value, 'intent': {**value['intent'], **extra}})

    def test_packages_are_literal_names_and_cannot_add_other_install_options(self):
        value = {**self.request, 'intent': {'type': contract.PACKAGES, 'packages': ['jq', 'g++', 'jq']}}
        self.assertEqual(contract.validate(value)['intent']['packages'], ['g++', 'jq'])
        for packages in ([], 'jq', {'jq':True}, [True], [None], ['j'], ['jq-'], ['--yes'],
                         ['jq=1'], ['jq:amd64'], ['/tmp/pkg.deb'], ['https://example.test/pkg.deb'],
                         ['jq;id'], ['$(id)'], ['jq\nsh'], ['JQ'], ['pkg_name']):
            with self.subTest(packages=packages), self.assertRaises(ValueError):
                contract.validate({**value, 'intent': {'type':contract.PACKAGES,'packages':packages}})
        for field in ('command', 'repositories', 'allow_unauthenticated', 'network', 'root', 'remove'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                contract.validate({**value, 'intent': {**value['intent'],field:True}})

    def test_schema_exposes_only_registered_capabilities(self):
        for capabilities in ([contract.DESTINATIONS,contract.SEARCH], [contract.PACKAGES], []):
            schema = contract.schema(capabilities)
            intent = schema['properties']['changes']['items']
            kinds = [row['properties']['type']['const'] for row in intent['oneOf']] if intent else []
            self.assertEqual(set(kinds),set(capabilities))
            self.assertEqual(contract.tool_schema(capabilities)['properties']['request'],schema)
            self.assertEqual(schema['properties']['version']['const'], 2)

    @unittest.skipUnless(shutil.which('node'), 'The installed synthetic model requires Node.js')
    def test_browser_model_submissions_follow_the_advertised_request_schema(self):
        # Call the actual synthetic HTTP model, not a duplicate request builder.
        # Host compatibility validation alone would also accept obsolete v1 calls
        # that the current client's advertised tool schema correctly rejects.
        driver = '''
          import {once} from 'node:events';
          const {server} = await import(process.argv[1]);
          try {
            if (!server.listening) await once(server, 'listening');
            const chunks = [];
            for await (const chunk of process.stdin) chunks.push(chunk);
            const tools = JSON.parse(Buffer.concat(chunks));
            const calls = [];
            for (const prompt of ['Factory settings request fixture', 'Factory package request fixture']) {
              const response = await fetch(`http://127.0.0.1:${server.address().port}/v1/chat/completions`, {
                method:'POST', body:JSON.stringify({tools, messages:[
                  {role:'system',content:'Use sandbox_request'}, {role:'user',content:prompt}]})});
              const reply = (await response.text()).split('\\n').find(line => line.includes('tool_calls'));
              calls.push(JSON.parse(JSON.parse(reply.slice(6)).choices[0].delta.tool_calls[0].function.arguments));
            }
            console.log(JSON.stringify(calls));
          } finally { server.closeIdleConnections?.(); server.close(); }
        '''
        schema = contract.tool_schema()
        result = subprocess.run(['node', '--input-type=module', '-e', driver,
                                 (ROOT / 'tests/frostpi_model.mjs').as_uri()],
                                input=json.dumps([{'type':'function','function':{
                                    'name':'sandbox_request','parameters':schema}}]),
                                env={**os.environ, 'FACTORY_MODEL_PORT':'0'},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        calls = json.loads(result.stdout.splitlines()[-1])
        expected = [contract.DESTINATIONS, contract.PACKAGES]
        self.assertEqual(len(calls), len(expected))
        def check_fields(value, advertised):
            # Check every emitted object's advertised shape, including nested
            # destination fields; compatibility validation below checks values.
            if 'oneOf' in advertised:
                advertised, = [choice for choice in advertised['oneOf']
                               if choice['properties']['type']['const'] == value['type']]
            if isinstance(value, dict):
                self.assertLessEqual(set(advertised.get('required', ())), set(value))
                self.assertLessEqual(set(value), set(advertised['properties']))
                for key, item in value.items():
                    check_fields(item, advertised['properties'][key])
            elif isinstance(value, list):
                for item in value:
                    check_fields(item, advertised['items'])
            elif 'const' in advertised:
                self.assertEqual(value, advertised['const'])
            elif 'enum' in advertised:
                self.assertIn(value, advertised['enum'])
        for call, kind in zip(calls, expected):
            with self.subTest(kind=kind):
                check_fields(call, schema)
                request = call['request']
                advertised = schema['properties']['request']
                self.assertEqual(request['version'], advertised['properties']['version']['const'])
                self.assertEqual(set(request), set(advertised['required']))
                action, normalized = contract.tool_call(call)
                self.assertEqual(action, 'submit')
                self.assertEqual([item['type'] for item in contract.intents(normalized)], [kind])

    def test_bundle_normalizes_additive_members_and_preserves_the_saved_single_request(self):
        saved = contract.validate(self.request)
        saved_digest = contract.digest(saved)
        changes = [self.request['intent'], {'type': contract.SEARCH, 'enabled': True},
                   {'type': contract.GPU, 'gpus': ['intel:0000:00:02.0:9a60']},
                   {'type': contract.PACKAGES, 'packages': ['jq']},
                   {'type': contract.PACKAGES, 'packages': ['ripgrep', 'jq']},
                   {'type': contract.DESTINATIONS, 'destinations': [{'host': 'models.example.com', 'port': 8000}]}]
        value = {'version': 2, 'changes': changes, 'reason': 'Read documentation and extract the supplied files.'}
        forward = contract.validate(value)
        reverse = contract.validate({**value, 'changes': list(reversed(changes))})
        self.assertEqual(forward, reverse)
        self.assertEqual([row['type'] for row in forward['changes']],
                         [contract.DESTINATIONS, contract.SEARCH, contract.PACKAGES, contract.GPU])
        self.assertEqual(forward['changes'][2]['packages'], ['jq', 'ripgrep'])
        self.assertEqual(len(forward['changes'][0]['destinations']), 2)
        self.assertEqual(contract.digest(contract.validate(saved)), saved_digest)
        self.assertEqual(contract.intents(saved), [saved['intent']])

    def test_scratch_request_names_one_current_operation_without_host_authority(self):
        revision = 'a' * 64
        create = dict(type='scratch_vm', action='create', revision=revision)
        network = dict(type='scratch_network', internet=False, ports=[8080, 3000], revision=revision)
        size = dict(type='scratch_size', cpus=2, memory_gib=4, disk_gib=16, revision=revision)

        def validate(*changes):
            return contract.validate(dict(version=2, changes=list(changes), reason='Build in a disposable guest.'))

        for action in ('create', 'start', 'stop', 'reset', 'delete'):
            change = dict(create, action=action)
            self.assertEqual(validate(change)['changes'], [change])
        self.assertEqual(validate(network)['changes'], [dict(network, ports=[3000, 8080])])
        self.assertEqual(validate(size)['changes'], [size])
        self.assertNotIn('scratch_vm', json.dumps(contract.schema(request_version=1)))
        with self.assertRaises(ValueError):
            contract.validate(dict(self.request, intent=create))
        for extra in (create, size, network, self.request['intent']):
            with self.assertRaisesRegex(ValueError, 'separately'):
                validate(create, extra)
        for key in ('engine', 'backend', 'image', 'mount', 'command', 'id', 'approved', 'allow', 'policy', 'cpus'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate({**create, key: 'caller supplied'})
        invalid = [dict(create, action='configure'), dict(create, revision=''), dict(create, revision='z' * 64),
                   dict(size, cpus=True), dict(size, memory_gib=1), dict(size, disk_gib=11), dict(network, internet='no')]
        invalid.extend(dict(network, ports=ports) for ports in ([True], [1023], [65536], [3128], [3129], [3130],
                       [19431], [19432], [3000, 3000], list(range(3000, 3009))))
        for change in invalid:
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate(change)

    def test_bundle_rejects_contradictions_and_forged_authority_without_weakening_other_members(self):
        valid = {'version': 2, 'changes': [self.request['intent'], {'type': contract.SEARCH, 'enabled': True}],
                 'reason': self.request['reason']}
        bad = [[], [self.request['intent'], {'type': contract.SEARCH, 'enabled': 'yes'}],
               [self.request['intent'], {'type': 'approve', 'decision': True}],
               [{'type': contract.SEARCH, 'enabled': False}, {'type': contract.SEARCH, 'enabled': True}]]
        for changes in bad:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                contract.validate({**valid, 'changes': changes})
        for key in ('approve', 'review_id', 'sandbox', 'command', 'token'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                contract.validate({**valid, key: 'forged'})
        self.assertEqual(len(contract.validate(valid)['changes']), 2)

    def test_strict_json_and_action_specific_arguments(self):
        for data in ('{"version":1,"version":1}', '{"value":NaN}', '{} {}', '[' * 2000 + ']' * 2000, b'\xff'):
            with self.subTest(data=str(data)[:40]), self.assertRaises(ValueError):
                contract.loads(data)
        for action in ('approve', 'reject', 'configure', 'exec'):
            with self.subTest(action=action), self.assertRaises(ValueError):
                contract.tool_call({'action': action})
        for value in ({'action': 'schema', 'id': 'a' * 32}, {'action': 'status', 'token': 'fake'},
                      {'action': 'submit'}, {'action': 'cancel'}, {'action': 'cancel', 'id': '../host'}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                contract.tool_call(value)
        self.assertEqual(contract.tool_call({'action': 'status', 'id': 'a' * 32}), ('status', {'id': 'a' * 32}))

    def test_frame_budget_and_visible_untrusted_reason(self):
        data = contract.frame({'text': 'x' * (contract.FRAME_BYTES - len(b'{"text":""}\n'))})
        self.assertEqual(len(data), contract.FRAME_BYTES)
        with self.assertRaisesRegex(ValueError, '65536-byte JSON frame'):
            contract.frame({'text': 'x' * contract.FRAME_BYTES})
        reason = '\x1b]8;;https://attacker.example\x07OPEN\x1b]8;;\x07\u202eApprove'
        rendered = contract.visible_text(reason)
        self.assertNotIn('\x1b', rendered)
        self.assertNotIn('\x07', rendered)
        self.assertNotIn('\u202e', rendered)
        self.assertIn('\\u202e', rendered)

    def test_isolated_installed_helper_ignores_workspace_modules(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            installed = directory / 'image'
            installed.mkdir()
            for name, source in [('request_client.py', TOOLS / 'request_client.py'),
                                 ('request_contract.py', ROOT / 'ai_sandbox_factory/containers/dev/shared/request_contract.py'),
                                 ('network_rules.py', ROOT / 'ai_sandbox_factory/containers/dev/shared/network_rules.py'),
                                 ('debian_packages.py', ROOT / 'ai_sandbox_factory/containers/dev/shared/debian_packages.py'),
                                 ('gpu_devices.py', ROOT / 'ai_sandbox_factory/containers/dev/shared/gpu_devices.py')]:
                (installed / name).write_bytes(source.read_bytes())
            marker = directory / 'workspace-imported'
            (directory / 'request_contract.py').write_text(f'from pathlib import Path;Path({str(marker)!r}).touch()')
            result = subprocess.run([__import__('sys').executable, '-I', str(installed / 'request_client.py'), 'tool-schema'],
                                    cwd=directory, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout), contract.tool_schema())
            self.assertFalse(marker.exists())


if __name__ == '__main__':
    unittest.main()

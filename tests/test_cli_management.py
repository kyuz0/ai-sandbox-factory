"""Public CLI management commands, run through the real ``sandbox.main`` parser.

Each test uses private state, registry, configuration and lock directories.
Only host boundaries are replaced: the engine inventory subprocess, the browser
editor process and the pipx updater.
"""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from ai_sandbox_factory import (browser_editor, cli, editor_settings, operation_locks, operations,
                                prompt_library, sandbox, skill_library, updates)

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'synthetic-editor-password-42'


class TerminalInput(io.StringIO):
    def isatty(self):
        return True


class CliCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-cli-management-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.locks = self.root / 'locks'
        self.locks.mkdir(mode=0o700)
        self.workspace = self.root / 'project'
        self.workspace.mkdir()
        for patcher in (patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.root / 'config'),
                                                'SANDBOX_REGISTRY_DIR': str(self.root / 'packages')}),
                        patch.object(operation_locks, 'private_runtime_dir', return_value=self.locks)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def cli(self, *argv, stdin=''):
        """Run the installed entry point; return (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        source = stdin if isinstance(stdin, io.StringIO) else io.StringIO(stdin)
        code = 0
        with patch.object(sys, 'argv', ['ai-sandbox-factory', '--state-dir', str(self.state), *argv]), \
                patch('sys.stdin', source), redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main()
            except SystemExit as exit:
                code = exit.code
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv, stdin=''):
        code, out, err = self.cli(*argv, stdin=stdin)
        self.assertEqual(code, 0, err)
        return out, err

    def json_ok(self, *argv, stdin=''):
        out, err = self.ok(*argv, '--json', stdin=stdin)
        return json.loads(out), err  # One JSON value on stdout.

    def fails(self, *argv, stdin='', code=1):
        actual, out, err = self.cli(*argv, stdin=stdin)
        self.assertEqual(actual, code, (out, err))
        self.assertEqual(out, '', 'A failed command must not print a partial result')
        return err

    def file(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value))
        return str(path)

    def sandbox(self, name='demo', agent='pi'):
        state = self.state / name
        state.mkdir()
        profile = sandbox.load_profile('base')
        config = {'name': name, 'engine': 'podman', 'primary_agent': agent, 'workspace': str(self.workspace),
                  'network': 'allowlist', 'memory': '8g',
                  'profile': {'name': 'base', 'path': profile['path'], 'digest': 'rev-1', 'description': 'Base'},
                  'model_providers': [{'name': 'fixture', 'settings': {'model': 'm1'}}]}
        (state / 'config.json').write_text(json.dumps(config))
        (state / 'allowlist.txt').write_text('example.com:443\n')
        return state

    def tree(self, path):
        return {p.relative_to(path).as_posix(): p.read_bytes() if p.is_file() else None for p in path.rglob('*')}

    @contextmanager
    def held_by_another_operation(self, name):
        """Hold the sandbox lock from a separate thread, as another Factory job would."""
        acquired, release = threading.Event(), threading.Event()

        def hold():
            with operation_locks.sandbox(name, 'test'):
                acquired.set()
                release.wait()
        thread = threading.Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(acquired.wait(10), 'The competing operation did not acquire the lock')
            yield
        finally:
            release.set()
            thread.join()


class ImportBoundary(CliCase):
    def test_cli_commands_do_not_import_textual(self):
        self.sandbox()
        code = ('import json, sys\n'
                'from ai_sandbox_factory import cli\n'
                'results = []\n'
                'for argv in json.loads(sys.argv[1]):\n'
                '    sys.argv = ["ai-sandbox-factory", *argv]\n'
                '    try:\n'
                '        cli.main()\n'
                '    except SystemExit as exit:\n'
                '        results.append(exit.code)\n'
                '    else:\n'
                '        results.append(0)\n'
                'loaded = sorted(m for m in sys.modules if m == "textual" or m.startswith("textual."))\n'
                'print("RESULT " + json.dumps({"codes": results, "textual": loaded[:5]}), file=sys.stderr)\n')
        commands = [[*prefix, *argv] for prefix in (['--state-dir', str(self.state)],) for argv in
                    (['defaults', 'show', '--json'], ['editor', 'show', 'demo', '--json'],
                     ['prompt', 'list', '--json'], ['skill', 'list', '--json'], ['prompt', 'show', 'demo'])]
        result = subprocess.run([sys.executable, '-c', code, json.dumps(commands)], cwd=ROOT, text=True,
                                capture_output=True, env={**os.environ, 'PYTHONPATH': str(ROOT)}, timeout=120)
        line = next((row for row in result.stderr.splitlines() if row.startswith('RESULT ')), None)
        self.assertIsNotNone(line, result.stderr)
        report = json.loads(line.removeprefix('RESULT '))
        self.assertEqual(report['codes'], [0] * len(commands), result.stderr)
        self.assertEqual(report['textual'], [], 'CLI management commands imported the Textual UI')


class EditorCommands(CliCase):
    def setUp(self):
        super().setUp()
        self.state_dir = self.sandbox()
        self.running = False
        self.stops = []
        active = patch.object(browser_editor, 'active', side_effect=lambda state: self.running)
        stop = patch.object(browser_editor, 'stop', side_effect=self.stop)
        for patcher in (active, stop):
            patcher.start()
            self.addCleanup(patcher.stop)

    def stop(self, state):
        # Record what was saved when the editor was stopped: it must still be the old settings.
        self.stops.append(editor_settings.load(state))
        self.running = False

    def saved(self):
        return editor_settings.load(self.state_dir)

    def test_show_masks_the_password_hash(self):
        editor_settings.save(self.state_dir, {'mode': 'browser', 'password_hash': editor_settings.password_hash(PASSWORD)})
        digest = self.saved()['password_hash']
        value, _ = self.json_ok('editor', 'show', 'demo')
        self.assertIs(value['password_enabled'], True)
        self.assertNotIn('password_hash', value)
        out, _ = self.ok('editor', 'show', 'demo')
        self.assertNotIn(digest, out)
        self.assertNotIn('$argon2', out)

    def test_set_is_partial_and_keeps_the_saved_password(self):
        out, _ = self.ok('editor', 'set', 'demo', '--password-stdin', '--json', stdin=PASSWORD + '\n')
        self.assertEqual(json.loads(out), {'changed': True, 'editor_stopped': False})
        self.assertNotIn(PASSWORD, out)
        digest = self.saved()['password_hash']
        self.assertTrue(digest.startswith('$argon2id$'))

        value, _ = self.json_ok('editor', 'set', 'demo', '--settings-file', self.file('e.json', {'allow_uploads': True}))
        self.assertEqual(value['changed'], True)
        saved = self.saved()
        self.assertEqual((saved['allow_uploads'], saved['password_hash'], saved['mode']), (True, digest, 'browser'))

        value, _ = self.json_ok('editor', 'set', 'demo', '--clear-password')
        self.assertEqual(self.saved()['password_hash'], '')
        self.assertTrue(self.saved()['allow_uploads'])

    def test_unchanged_save_reports_no_change_and_leaves_the_editor_running(self):
        self.running = True
        path = self.file('e.json', {'mode': 'browser', 'allow_uploads': False})
        before = self.tree(self.state_dir)
        value, err = self.json_ok('editor', 'set', 'demo', '--settings-file', path)
        self.assertEqual(value, {'changed': False, 'editor_stopped': False})
        self.assertEqual(self.stops, [])
        self.assertEqual(err, '')
        self.assertEqual(self.tree(self.state_dir), before, 'A no-op save changed saved state')

    def test_changed_save_stops_the_open_editor_first_and_names_the_reopen_command(self):
        self.running = True
        value, err = self.json_ok('editor', 'set', 'demo', '--settings-file', self.file('e.json', {'allow_uploads': True}))
        self.assertEqual(len(self.stops), 1)
        self.assertFalse(self.stops[0]['allow_uploads'], 'The editor must stop before its new settings are saved')
        self.assertTrue(self.saved()['allow_uploads'])
        self.assertEqual(value['editor_stopped'], True)
        self.assertIn('ai-sandbox-factory open demo', value['next_step'])
        self.assertIn('Saved chats are kept', err)

    def test_native_agent_accepts_the_same_clients_as_its_editor_menu(self):
        self.sandbox('native', agent='codex')
        for mode in editor_settings.modes('codex'):
            with self.subTest(mode=mode):
                self.json_ok('editor', 'set', 'native', '--settings-file', self.file('e.json', {'mode': mode}))
                self.assertEqual(json.loads(self.ok('editor', 'show', 'native', '--json')[0])['mode'], mode)

    def test_credentials_cannot_be_supplied_in_the_settings_file(self):
        digest = editor_settings.password_hash(PASSWORD)
        err = self.fails('editor', 'set', 'demo', '--settings-file', self.file('e.json', {'password_hash': digest}))
        self.assertIn('--password-stdin', err)
        self.assertNotIn(digest, err)
        err = self.fails('editor', 'set', 'demo', '--settings-file', '-', '--password-stdin', stdin='{}')
        self.assertIn('stdin cannot contain both', err)
        err = self.fails('editor', 'set', 'demo', '--password-stdin', stdin='\n')
        self.assertIn('--clear-password', err)
        self.fails('editor', 'set', 'demo', '--password-stdin', '--clear-password', code=2)
        self.assertEqual(self.saved(), editor_settings.validate())

    def test_short_password_is_rejected_without_echoing_it(self):
        err = self.fails('editor', 'set', 'demo', '--password-stdin', stdin='short-pw\n')
        self.assertIn('12 characters', err)
        self.assertNotIn('short-pw', err)

    def test_invalid_settings_name_the_rejected_value_and_the_choices(self):
        # Actionable errors identify the rejected field or value and the accepted choices.
        err = self.fails('editor', 'set', 'demo', '--settings-file', self.file('e.json', {'colour': 'blue'}))
        self.assertIn('colour', err)
        err = self.fails('editor', 'set', 'demo', '--settings-file', self.file('e.json', {'mode': 'desktop-app'}))
        self.assertIn('desktop-app', err)
        self.assertIn('browser', err)
        self.assertIn('pi', err)
        self.assertEqual(self.saved(), editor_settings.validate())

    def test_set_is_refused_while_another_operation_holds_the_sandbox(self):
        with self.held_by_another_operation('demo'):
            err = self.fails('editor', 'set', 'demo', '--settings-file', self.file('e.json', {'allow_uploads': True}))
        self.assertIn('another Factory operation is using this sandbox', err)
        self.assertFalse(self.saved()['allow_uploads'])


class PromptCommands(CliCase):
    def test_save_assign_show_and_clear(self):
        state = self.sandbox()
        saved, _ = self.json_ok('prompt', 'save', '--file', self.file('p.json', {'name': ' Review ', 'text': 'Be careful.\n'}))
        (identifier, entry), = saved.items()
        self.assertEqual(entry, {'name': 'Review', 'text': 'Be careful.'})
        self.assertEqual(self.json_ok('prompt', 'list')[0], saved)

        self.assertEqual(self.json_ok('prompt', 'assign', 'demo', '--id', identifier)[0], {'changed': True})
        self.assertEqual(self.json_ok('prompt', 'show', 'demo')[0], entry)
        self.assertTrue((state / 'activity/edited.json').exists())
        self.assertEqual(self.json_ok('prompt', 'assign', 'demo', '--id', identifier)[0], {'changed': False})

        # Editing the library leaves the sandbox's own copy unchanged.
        self.json_ok('prompt', 'save', '--id', identifier, '--file', self.file('p.json', {'name': 'Review', 'text': 'Changed.'}))
        self.assertEqual(self.json_ok('prompt', 'show', 'demo')[0]['text'], 'Be careful.')

        self.assertEqual(self.json_ok('prompt', 'assign', 'demo', '--file',
                                      self.file('custom.json', {'name': 'Custom', 'text': 'Only here.'}))[0], {'changed': True})
        self.assertEqual(self.json_ok('prompt', 'show', 'demo')[0], {'name': 'Custom', 'text': 'Only here.'})
        self.assertEqual(self.json_ok('prompt', 'assign', 'demo', '--clear')[0], {'changed': True})
        self.assertIsNone(self.json_ok('prompt', 'show', 'demo')[0])
        self.assertEqual(self.json_ok('prompt', 'remove', identifier)[0], {'removed': identifier})
        self.assertEqual(self.json_ok('prompt', 'list')[0], {})

    def test_assign_requires_exactly_one_choice(self):
        self.sandbox()
        self.fails('prompt', 'assign', 'demo', code=2)
        self.fails('prompt', 'assign', 'demo', '--clear', '--id', 'x', code=2)

    def test_unknown_prompt_names_the_id_and_the_list_command(self):
        state = self.sandbox()
        err = self.fails('prompt', 'assign', 'demo', '--id', 'not-installed')
        self.assertIn("'not-installed'", err)
        self.assertIn('prompt list', err)
        self.assertIsNone(prompt_library.selection(state))

    def test_assign_is_refused_while_another_operation_holds_the_sandbox(self):
        state = self.sandbox()
        with self.held_by_another_operation('demo'):
            err = self.fails('prompt', 'assign', 'demo', '--file', self.file('p.json', {'name': 'A', 'text': 'B'}))
        self.assertIn('another Factory operation is using this sandbox', err)
        self.assertIsNone(prompt_library.selection(state))


class SkillCommands(CliCase):
    def source(self):
        source = self.root / 'skills-source'
        for name in ('alpha-skill', 'beta-skill'):
            folder = source / name
            folder.mkdir(parents=True)
            (folder / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: Synthetic {name}\n---\nUse it.\n')
        return str(source)

    def test_discover_install_and_remove_a_local_source(self):
        source = self.source()
        rows, _ = self.json_ok('skill', 'discover', source)
        self.assertEqual([row['folder'] for row in rows], ['alpha-skill', 'beta-skill'])
        self.assertTrue(all('path' not in row for row in rows), 'Discovery exposed a host staging path')

        err = self.fails('skill', 'install', source)
        self.assertIn('alpha-skill, beta-skill', err)
        err = self.fails('skill', 'install', source, '--folder', 'gamma-skill')
        self.assertIn('Missing: gamma-skill', err)
        self.assertEqual(skill_library.entries(), {})

        installed, _ = self.json_ok('skill', 'install', source, '--folder', 'beta-skill')
        self.assertEqual([row['name'] for row in installed], ['beta-skill'])
        self.assertEqual(set(skill_library.entries()), {installed[0]['id']})
        self.assertEqual(self.json_ok('skill', 'remove', installed[0]['id'])[0], {'removed': installed[0]['id']})
        self.assertEqual(skill_library.entries(), {})


class DefaultsCommands(CliCase):
    def test_show_does_not_open_unused_workstation_keys(self):
        operations.save_defaults({'memory': '12g'})
        keys = operations.search_keys_path()
        keys.write_text('malformed synthetic key file')
        keys.chmod(0o644)
        value, _ = self.json_ok('defaults', 'show')
        self.assertEqual(value['memory'], '12g')
        self.assertEqual(keys.read_text(), 'malformed synthetic key file')

    def test_show_returns_built_in_defaults_before_any_save(self):
        value, _ = self.json_ok('defaults', 'show')
        self.assertEqual(value, operations.load_defaults())
        self.assertFalse(operations.defaults_path().exists(), 'defaults show must not write a file')

    def test_set_merges_top_level_fields_and_persists(self):
        self.json_ok('defaults', 'set', '--settings-file', self.file('d.json', {'memory': '12g', 'network': 'unrestricted'}))
        value, _ = self.json_ok('defaults', 'set', '--settings-file', self.file('d.json', {'subagents': True}))
        self.assertEqual((value['memory'], value['network'], value['subagents']), ('12g', 'unrestricted', True))
        self.assertEqual(self.json_ok('defaults', 'show')[0], value)
        self.assertEqual(operations.load_defaults()['memory'], '12g')

    def test_set_keeps_only_reusable_editor_choices(self):
        editor = {'mode': 'pi', 'allow_uploads': True, 'address': '127.0.0.1', 'port': 9999,
                  'password_hash': editor_settings.password_hash(PASSWORD)}
        value, _ = self.json_ok('defaults', 'set', '--settings-file', self.file('d.json', {'editor': editor}))
        self.assertEqual(value['editor'], {**editor_settings.DEFAULTS, 'mode': 'pi', 'allow_uploads': True})
        self.assertNotIn(editor['password_hash'], operations.defaults_path().read_text())

    def test_invalid_values_leave_saved_defaults_unchanged(self):
        self.json_ok('defaults', 'set', '--settings-file', self.file('d.json', {'memory': '12g'}))
        before = operations.defaults_path().read_text()
        for change in ({'memory': 'lots'}, {'local_model_ports': 'not-a-port'}, ['memory']):
            with self.subTest(change=change):
                self.fails('defaults', 'set', '--settings-file', self.file('d.json', change))
                self.assertEqual(operations.defaults_path().read_text(), before)

    def test_invalid_search_keys_leave_both_default_files_usable(self):
        options_file = self.file('search.json', {'options': {'web_access': {'enabled': True,
            'providers': {'brave': {}, 'searxng': {'endpoint': 'https://search.example.org'}}}}})
        updates_file = self.file('updates.json', {})
        def save(path, keys):
            return self.cli('defaults', 'set', '--settings-file', path, '--secrets-stdin', '--json',
                            stdin=json.dumps({'web_keys': keys}))
        def files():
            return operations.defaults_path().read_bytes(), operations.search_keys_path().read_bytes()

        self.assertEqual(save(options_file, {'brave': 'synthetic-original'})[0], 0)
        original = files()
        cases = [
            ({'searxng': 'synthetic-searxng'}, 'SearXNG does not use an API key'),
            ({'brave': 'synthetic\nprivate'}, 'control characters'),
            ({'brave': 'synthetic' + chr(127) + 'private'}, 'control characters'),
            ({'brave': 'x' * 16385}, '16384 characters'),
            ({'tavily': 'synthetic-unconfigured'}, 'no configured provider'),
        ]
        for keys, expected in cases:
            with self.subTest(expected=expected):
                code, output, error = save(updates_file, keys)
                self.assertEqual(code, 1)
                self.assertIn(expected, error)
                self.assertNotIn('synthetic', output + error)
                self.assertNotIn('x' * 50, output + error)
                self.assertEqual(files(), original)
                saved, _ = self.json_ok('defaults', 'show')
                self.assertTrue(saved['options']['web_access']['providers']['brave']['has_key'])
        self.assertEqual(save(updates_file, {'brave': '  synthetic-replacement  '})[0], 0)
        self.assertEqual(json.loads(files()[1])['brave']['key'], 'synthetic-replacement')
        self.assertEqual(save(updates_file, {'brave': '   '})[0], 0)
        saved, _ = self.json_ok('defaults', 'show')
        self.assertFalse(saved['options']['web_access']['providers']['brave']['has_key'])
        self.assertEqual(json.loads(files()[1]), {})

    def test_bad_saved_search_defaults_identify_file_and_recovery(self):
        self.json_ok('defaults', 'set', '--settings-file', self.file('defaults.json', {}))
        path = operations.defaults_path()
        value = json.loads(path.read_text())
        value['options']['web_access']['providers']['searxng'] = {'has_key': True}
        path.write_text(json.dumps(value))
        before = path.read_bytes()
        error = self.fails('defaults', 'show')
        self.assertIn(str(path), error)
        self.assertIn('SearXNG does not use an API key', error)
        self.assertIn('Correct that file or move it aside', error)
        self.assertEqual(path.read_bytes(), before)
        path.rename(path.with_suffix('.invalid'))
        recovered, _ = self.json_ok('defaults', 'show')
        self.assertEqual(list(recovered['options']['web_access']['providers']), ['exa'])

    def test_unknown_field_is_named_in_the_error(self):
        err = self.fails('defaults', 'set', '--settings-file', self.file('d.json', {'memmory': '12g'}))
        self.assertIn('memmory', err)
        self.assertFalse(operations.defaults_path().exists())


class WebKeyCommands(CliCase):
    def setUp(self):
        super().setUp()
        self.sandbox()
        inspect = patch.object(sandbox, 'inspect', return_value={'State': {'Running': True}})
        inspect.start()
        self.addCleanup(inspect.stop)

    def test_old_helpers_and_mismatched_running_endpoints_receive_no_keys(self):
        cases = [({'exa': False}, 'cannot verify reviewed endpoints'),
                 ({'version': 1, 'expected_endpoints': True, 'providers': {'exa': 'https://other.example'}},
                  'running endpoint differs')]
        for value, expected in cases:
            with self.subTest(expected=expected), patch.object(sandbox.subprocess, 'run',
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(value), '')) as helper:
                error = self.fails('web-key', 'demo', '--keys-stdin', '--expected-endpoints', '{"exa":""}',
                                   stdin='{"exa":"synthetic-bound-key"}')
                self.assertIn(expected, error)
                self.assertIn('No keys were sent', error)
                self.assertEqual(helper.call_count, 1)
                self.assertIn('--describe-bindings', helper.call_args.args[0])
                self.assertNotIn('input', helper.call_args.kwargs)
                self.assertNotIn('synthetic-bound-key', error)

    def test_bindings_are_read_without_requesting_or_exporting_keys(self):
        value = {'version': 1, 'expected_endpoints': True, 'providers': {'exa': ''}}
        with patch.object(sandbox.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, json.dumps(value), '')) as helper:
            result, _ = self.ok('web-key', 'demo', '--bindings')
        self.assertEqual(json.loads(result), value)
        self.assertIn('--describe-bindings', helper.call_args.args[0])
        self.assertNotIn('input', helper.call_args.kwargs)
        self.assertEqual(helper.call_args.kwargs['stdin'],subprocess.DEVNULL)

    def test_endpoint_probe_does_not_consume_the_real_credential_pipe(self):
        binary=self.root/'bin'
        binary.mkdir()
        engine=binary/'podman'
        events=self.root/'engine-events.jsonl'
        engine.write_text('''#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
payload=sys.stdin.read()
kind='probe' if '--describe-bindings' in sys.argv else 'save' if '--keys-stdin' in sys.argv else 'refresh'
event={'kind':kind,'bytes':len(payload)}
if kind=='save':
    event['matches']=json.loads(payload)=={'exa':'synthetic-pipe-key'}
with Path(os.environ['FACTORY_WEB_KEY_TEST_EVENTS']).open('a') as log:
    log.write(json.dumps(event)+'\\n')
print(json.dumps({'version':1,'expected_endpoints':True,'providers':{'exa':''}} if kind=='probe' else {'exa':True}))
''')
        engine.chmod(0o700)
        driver='''
import sys
from pathlib import Path
from unittest.mock import patch
from ai_sandbox_factory import cli,operation_locks,sandbox
root=Path(sys.argv[1])
sys.argv=['ai-sandbox-factory','--state-dir',str(root/'state'),'web-key','demo',
          '--keys-stdin','--expected-endpoints','{"exa":""}']
with patch.object(operation_locks,'private_runtime_dir',return_value=root/'locks'), \\
     patch.object(sandbox,'inspect',return_value={'State':{'Running':True}}), \\
     patch.object(sandbox,'update_network'),patch.object(sandbox,'prepare_options'):
    cli.main()
'''
        environment={**os.environ,'PATH':str(binary)+os.pathsep+os.environ['PATH'],
                     'FACTORY_WEB_KEY_TEST_EVENTS':str(events)}
        result=subprocess.run([sys.executable,'-c',driver,str(self.root)],cwd=ROOT,env=environment,
                              input='{"exa":"synthetic-pipe-key"}',text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        observed=[json.loads(line) for line in events.read_text().splitlines()]
        self.assertEqual([row['kind'] for row in observed],['probe','save','refresh'])
        self.assertEqual([row['bytes'] for row in observed if row['kind']!='save'],[0,0])
        self.assertTrue(observed[1]['matches'])

    def test_invalid_bulk_keys_are_rejected_before_running_the_helper(self):
        cases = [
            ('{"exa":"synthetic-private"', 'invalid JSON at line 1, column'),
            ('["synthetic-private"]', 'mapping provider names to API key strings'),
            ('{"exa": ["synthetic-private"]}', 'mapping provider names to API key strings'),
            ('{"exa": 23}', 'mapping provider names to API key strings'),
            ('null', 'mapping provider names to API key strings'),
        ]
        with patch.object(sandbox.subprocess, 'run') as helper:
            for payload, expected in cases:
                with self.subTest(payload_type=expected):
                    error = self.fails('web-key', 'demo', '--keys-stdin', stdin=payload)
                    self.assertIn('Web Search keys', error)
                    self.assertIn(expected, error)
                    self.assertNotIn('synthetic-private', error)
                    helper.assert_not_called()

    def test_helper_failures_keep_the_cause_and_redact_supplied_keys(self):
        key = 'synthetic-private'
        cases = [
            (17, '', 'credential store is read-only: ' + key, 'exited with status 17', 'credential store is read-only'),
            (0, 'unexpected status for ' + key, '', 'returned invalid JSON at line 1', 'unexpected status'),
        ]
        for code, stdout, stderr, expected, cause in cases:
            result = subprocess.CompletedProcess([], code, stdout, stderr)
            with self.subTest(expected=expected), patch.object(sandbox.subprocess, 'run', return_value=result) as helper:
                error = self.fails('web-key', 'demo', '--keys-stdin', stdin=json.dumps({'exa': key}))
                self.assertEqual(json.loads(helper.call_args.kwargs['input']), {'exa': key})
                self.assertIn('pi-sandbox-factory-demo', error)
                self.assertIn(expected, error)
                self.assertIn(cause, error)
                self.assertIn('[redacted]', error)
                self.assertNotIn(key, error)

    def test_export_errors_never_print_partial_credentials_from_stdout(self):
        for code in (0, 17):
            result = subprocess.CompletedProcess([], code, '{"exa":{"key":"synthetic-export', '')
            with self.subTest(code=code), patch.object(sandbox.subprocess, 'run', return_value=result):
                error = self.fails('web-key', 'demo', '--export-keys')
                self.assertIn('returned invalid JSON' if code == 0 else 'exited with status 17', error)
                self.assertNotIn('synthetic-export', error)

    def test_refresh_failure_after_saving_keys_preserves_redacted_diagnostic(self):
        key = 'synthetic-saved'
        replies = [subprocess.CompletedProcess([], 0, '{"exa":true}', ''),
                   subprocess.CompletedProcess([], 19, '', 'Cannot refresh search configuration: ' + key)]
        with patch.object(sandbox.subprocess, 'run', side_effect=replies), \
             patch.object(sandbox, 'update_network'), patch.object(sandbox, 'prepare_options'):
            error = self.fails('web-key', 'demo', '--keys-stdin', stdin=json.dumps({'exa': key}))
        self.assertIn('Web Search key saved', error)
        self.assertIn('exited with status 19: Cannot refresh search configuration: [redacted]', error)
        self.assertNotIn(key, error)


class ShowCommand(CliCase):
    def setUp(self):
        super().setUp()
        self.state_dir = self.sandbox()
        record = [{'name': 'demo', 'containers': {'dev': 'exited'}, 'ssh_key_state': 'missing', 'config': {}}]
        inventory = patch.object(operations.Service, 'inventory', return_value=record)
        self.inventory = inventory.start()
        self.addCleanup(inventory.stop)
        for target, attribute in ((operations.Service, 'start'), (sandbox, 'up'), (sandbox, 'build'),
                                  (sandbox, 'open_selected')):
            guard = patch.object(target, attribute, side_effect=AssertionError(f'show called {attribute}'))
            guard.start()
            self.addCleanup(guard.stop)

    def test_show_is_read_only_and_does_not_start_the_sandbox(self):
        before = self.tree(self.state_dir)
        value, _ = self.json_ok('show', 'demo')
        self.assertEqual(self.tree(self.state_dir), before)
        self.assertEqual((value['name'], value['agent'], value['containers']), ('demo', 'pi', {'dev': 'exited'}))
        self.assertEqual(value['profile']['revision'], 'rev-1')
        self.assertEqual(value['settings']['model_providers'], {'fixture': {'model': 'm1'}})
        self.assertEqual(value['settings']['allowlist'], 'example.com:443\n')
        self.assertEqual([alert['title'] for alert in value['alerts']], ['SSH key missing'])

    def test_sections_return_only_the_requested_part(self):
        settings, _ = self.json_ok('show', 'demo', '--section', 'settings')
        self.assertEqual(settings['memory'], '8g')
        self.inventory.assert_not_called()
        containers, _ = self.json_ok('show', 'demo', '--section', 'containers')
        self.assertEqual(containers, {'dev': 'exited'})

    def test_missing_sandbox_error_names_it_and_the_list_command(self):
        err = self.fails('show', 'absent')
        self.assertIn('absent', err)
        self.assertIn('list', err)
        self.assertNotIn('Errno', err, 'The missing sandbox was reported as a raw file error')

    def test_invalid_names_are_argument_errors_like_other_sandbox_commands(self):
        # The legacy sandbox commands report an invalid name as a usage error (exit 2).
        legacy = self.fails('down', 'Bad Name', code=2)
        for argv in (('show', 'Bad Name'), ('editor', 'show', 'Bad Name'), ('chat', 'list', 'Bad Name')):
            with self.subTest(argv=argv):
                self.assertIn('lowercase letters', self.fails(*argv, code=2))
        self.assertIn('lowercase letters', legacy)


class ChatCopyConfirmation(CliCase):
    def test_copy_without_a_terminal_needs_preview_or_yes(self):
        self.sandbox()
        self.sandbox('other')
        with patch('ai_sandbox_factory.session_transfer.Transfer') as transfer:
            err = self.fails('chat', 'copy', 'demo', '--to', 'other', '--chat', 'c1')
            self.assertIn('--preview', err)
            self.assertIn('--yes', err)
            err = self.fails('chat', 'copy', 'demo', '--to', 'demo', '--chat', 'c1', '--yes')
            self.assertIn('different destination', err)
        transfer.assert_not_called()

    def test_declined_terminal_confirmation_copies_nothing(self):
        self.sandbox()
        self.sandbox('other')
        with patch('ai_sandbox_factory.session_transfer.Transfer') as transfer:
            transfer.return_value.preview.return_value = {'messages': 3}
            stdin = TerminalInput('n\n')
            out, err = self.ok('chat', 'copy', 'demo', '--to', 'other', '--chat', 'c1', '--json', stdin=stdin)
        self.assertEqual(json.loads(out), {'preview': {'messages': 3}, 'copied': False})
        self.assertIn('[y/N]', err)
        transfer.return_value.apply.assert_not_called()
        transfer.return_value.close.assert_called_once()


class LogsAndSelfUpdate(CliCase):
    def test_logs_pass_options_to_the_engine_and_keep_its_exit_status(self):
        self.sandbox()
        dev = sandbox.names({'name': 'demo'})[0]
        with patch.object(sandbox, 'inspect', return_value={'State': {}}), \
                patch('ai_sandbox_factory.cli_management.subprocess.run',
                      return_value=subprocess.CompletedProcess([], 125)) as run:
            err = self.fails('logs', 'demo', '--tail', '5', '--follow')
        run.assert_called_once_with(['podman', 'logs', '--tail', '5', '--follow', dev])
        self.assertIn('exited with status 125', err)
        with patch.object(sandbox, 'inspect', return_value=None):
            err = self.fails('logs', 'demo', '--container', 'nope')
        self.assertIn("'nope'", err)
        self.assertIn('list --json', err)

    def test_self_update_check_and_non_pipx_installation(self):
        with patch.object(updates, 'installed_version', return_value='2026.11.26.1'), \
                patch.object(updates, 'available_update', return_value='2026.12.30.2'):
            text, _ = self.ok('self-update', '--check')
            self.assertTrue(text.startswith('Factory 2026.12.30.2 is available.'))
            self.assertLess(text.index('ai-sandbox-factory web'), text.index('self-update --notes'))
            self.assertNotIn('https://', text)
            with patch.object(updates, 'pipx_install', return_value=True):
                pipx, _ = self.ok('self-update', '--check')
            self.assertLess(pipx.index('pipx upgrade ai-sandbox-factory'), pipx.index('ai-sandbox-factory web'))
            with patch.object(updates, 'upgrade') as install:
                text, _ = self.ok('self-update', '--notes')
                self.assertIn('Upgrade guide', self.json_ok('self-update', '--notes')[0]['links'])
                install.assert_not_called()
            self.assertIn('releases/tag/v2026.12.30.2', text)
            self.assertIn('Upgrade guide', text)
            self.assertTrue(text.startswith('What’s new in 2026.12.30.2'))
            self.assertNotIn('list --updates', text)
            self.assertIn('\n  pipx upgrade ai-sandbox-factory\n', pipx)
            self.assertEqual(self.json_ok('self-update', '--check')[0],
                             {'installed': '2026.11.26.1', 'available': '2026.12.30.2'})
        with patch.object(updates, 'installed_version', return_value='2026.11.26'), \
                patch.object(updates, 'available_update', return_value=None):
            self.assertEqual(self.json_ok('self-update', '--check')[0], {'installed': '2026.11.26', 'available': None})
        with patch.object(updates, 'pipx_install', return_value=False), patch.object(updates, 'upgrade') as upgrade:
            err = self.fails('self-update')
        self.assertIn('not managed by pipx', err)
        upgrade.assert_not_called()


class ContainerUpdateCommands(CliCase):
    def setUp(self):
        super().setUp()
        from ai_sandbox_factory import profile_runtime
        engine_check = patch('ai_sandbox_factory.host_platform.check_engine')
        engine_check.start(); self.addCleanup(engine_check.stop)
        self.saved = self.sandbox()
        config = json.loads((self.saved / 'config.json').read_text())
        config.update(uid=1000, gid=1000, profile=sandbox.load_profile('base'),
                      common=sandbox.common_profile(), network='unrestricted', image_source='local', model_providers=[])
        (self.saved / 'config.json').write_text(json.dumps(config))
        applied = self.saved / 'applied'
        applied.mkdir()
        self.build_record = dict(image_id='workspace-image', common_inputs_digest='older-common', workspace_layers={'common': 'older-common', 'providers': 'older-providers'},
                                 factory_profile='base', factory_profile_digest=config['profile']['factory_profile_digest'],
                                 image_artifacts=[])
        (applied / 'build.json').write_text(json.dumps(self.build_record))
        name = sandbox.names(config)[0]
        self.container = dict(Name=name, Id='main-container', Image='workspace-image',
                              Config={'Labels': {sandbox.LABEL: 'demo'}},
                              State={'Running': True}, Mounts=[dict(Source=str(applied), Destination=profile_runtime.PATH)])
        def engine(command, **kwargs):
            if command[1:3] == ['ps', '--all']:
                return subprocess.CompletedProcess(command, 0, name + '\trunning\tdemo\n', '')
            if command[1:3] == ['container', 'inspect']:
                return subprocess.CompletedProcess(command, 0, json.dumps([self.container]), '')
            if command[1] == 'inspect':
                return subprocess.CompletedProcess(command, 0, json.dumps([self.container]), '')
            raise AssertionError(f'Unexpected engine operation: {command}')
        patcher = patch.object(sandbox, 'run', side_effect=engine)
        patcher.start(); self.addCleanup(patcher.stop)
        self.config = config

    def inventory(self):
        output = io.StringIO()
        with redirect_stdout(output):
            sandbox.list_sandboxes(self.state, structured=True)
        return json.loads(output.getvalue())

    def test_list_inspect_and_preview_share_the_same_applied_plan(self):
        with patch.object(operations.Service, 'inventory', side_effect=self.inventory):
            rows, _ = self.json_ok('list', '--updates')
            inspected, _ = self.json_ok('inspect', 'demo', '--section', 'updates')
            preview, _ = self.json_ok('update-containers', 'demo', '--preview')
        self.assertEqual(rows[0]['updates'], inspected)
        self.assertEqual(inspected, preview)
        self.assertEqual(inspected['status'], 'available')
        self.assertEqual(inspected['roles'], ['workspace'])
        output, _ = self.ok('list', '--updates')
        self.assertIn('UPDATES', output)
        self.assertIn('Available', output)
        self.assertFalse((self.saved / 'container-updates').exists(), 'Reading status must not write applied state')

    def test_custom_and_missing_build_report_the_actual_next_step(self):
        from ai_sandbox_factory import container_update_apply
        gate = str(self.root / 'gate')
        for status, reason in [('custom', 'You maintain this custom profile’s software and services.'),
                               ('unknown', 'Cannot compare the applied build. Start this sandbox to record its versions.')]:
            with self.subTest(status=status), patch('ai_sandbox_factory.container_updates.plan',
                    return_value={'status': status, 'reason': reason}), patch.object(container_update_apply, 'apply') as apply:
                error = self.fails('update-containers', 'demo', '--revision', 'anything', '--apply-gate', gate)
                self.assertIn(reason, error)
                self.assertNotIn('plan changed', error)
                apply.assert_not_called()

    def test_update_requires_review_and_rejects_stale_revision_before_execution(self):
        from ai_sandbox_factory import container_update_apply
        self.assertIn('requires --revision', self.fails('update-containers', 'demo', code=2))
        gate = self.root / 'apply-gate'
        with patch.object(container_update_apply, 'apply') as apply:
            error = self.fails('update-containers', 'demo', '--revision', 'stale', '--apply-gate', str(gate))
        self.assertIn('plan changed', error)
        apply.assert_not_called()


class RequestCommands(CliCase):
    def setUp(self):
        super().setUp()
        import hashlib
        import secrets
        from ai_sandbox_factory import request_access
        from ai_sandbox_factory.connectors.companion.request_broker import Receiver
        from ai_sandbox_factory.connectors.companion.request_store import Store
        from ai_sandbox_factory.containers.dev.shared import request_contract as contract
        self.location = self.sandbox()
        value = json.loads((self.location / 'config.json').read_text())
        value['model_providers'] = []
        (self.location / 'config.json').write_text(json.dumps(value))
        self.instance, self.token = secrets.token_hex(16), secrets.token_urlsafe(32)
        request_access._write(request_access.directory(self.location) / 'enrollment.json', {
            'version': 1, 'name': 'demo', 'root': request_access.identity(value, self.state),
            'instance': self.instance, 'token': self.token})
        self.store = Store(self.root / 'requests.sqlite')
        self.addCleanup(self.store.close)
        self.store.register(self.instance, hashlib.sha256(self.token.encode()).hexdigest(), list(contract.INTENTS))
        receiver = Receiver(self.store)
        self.enterContext(patch.object(request_access, 'control', side_effect=lambda config, root, value, **kw: receiver.control(value)))
        self.pending = self.store.submit(self.instance, {'version': 1, 'intent': {'type': contract.DESTINATIONS,
            'destinations': [{'host': 'docs.example', 'port': 443}]}, 'reason': 'Read the task documentation.'})

    def test_list_show_review_approve_and_replay_through_public_parser(self):
        from ai_sandbox_factory import settings_jobs
        listed, _ = self.json_ok('requests', 'list')
        self.assertEqual(listed[0]['id'], self.pending['id'])
        shown, _ = self.json_ok('requests', 'show', 'demo', self.pending['id'])
        self.assertEqual(shown['state'], 'pending')
        reviewed, _ = self.json_ok('requests', 'review', 'demo', self.pending['id'])
        self.assertEqual(reviewed['summary'], ['Allow docs.example:443'])
        self.assertNotIn(self.token, json.dumps(reviewed))
        with patch.object(settings_jobs, 'start_job', return_value={'id': 'fixture', 'status': 'running'}):
            result, _ = self.json_ok('requests', 'approve', 'demo', '--review', reviewed['review_id'])
        self.assertEqual(result['state'], 'applying')
        self.fails('requests', 'approve', 'demo', '--review', reviewed['review_id'])

    def test_reject_requires_exact_id_and_bad_names_never_escape_state_root(self):
        self.fails('requests', 'reject', 'demo', 'f' * 32)
        self.assertEqual(self.store.get(self.instance)['state'], 'pending')
        result, _ = self.json_ok('requests', 'reject', 'demo', self.pending['id'])
        self.assertEqual(result['state'], 'rejected')
        error = self.fails('requests', 'show', '../demo', code=2)
        self.assertIn('sandbox name', error)
        error = self.fails('requests', 'approve', 'demo', '--review', 'invalid')
        self.assertIn('Review ID', error)


if __name__ == '__main__':
    unittest.main()

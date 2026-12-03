"""Exercise profile resource changes against the executable Pi bootstrap."""
import builtins
import errno
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


BOOTSTRAP = Path(__file__).resolve().parents[1] / 'ai_sandbox_factory/containers/dev/bootstrap.py'


class BootstrapResourcesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.bootstrap = compile(BOOTSTRAP.read_bytes(), str(BOOTSTRAP), 'exec')
        self.agent = self.root / 'home/node/.pi/agent'
        self.agent.mkdir(parents=True)
        (self.root / 'pi-config').mkdir()
        self.profile = self.root / 'opt/sandbox'
        self.profile.mkdir(parents=True)
        self.owned = '/opt/sandbox/retired.md'
        self.container_path(self.owned).write_text('Retired profile prompt')
        self.personal = str(self.agent / 'personal.md')
        Path(self.personal).write_text('Personal prompt')
        self.settings = self.agent / 'settings.json'
        self.settings.write_text(json.dumps({'prompts': [self.personal]}))
        self.declare({'prompts': [self.owned]})
        self.options = self.profile / 'options.json'
        self.options.write_text(json.dumps({'compaction_recall': 'off'}))
        self.launch()
        self.assertEqual(self.prompts(), [self.personal, self.owned])

    def container_path(self, value):
        path = Path(value)
        # NamedTemporaryFile returns a host path already inside the fixture.
        if path.is_absolute() and not path.is_relative_to(self.root):
            return self.root / path.relative_to('/')
        return path

    def launch(self):
        # Redirect the bootstrap's own import without changing pathlib for its
        # dependencies or other tests running in the same interpreter.
        def bootstrap_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == 'pathlib' and fromlist == ('Path',):
                return SimpleNamespace(Path=self.container_path)
            return builtins.__import__(name, globals, locals, fromlist, level)

        namespace = {'__name__': '__main__',
                     '__builtins__': {**vars(builtins), '__import__': bootstrap_import}}
        with patch.dict(os.environ, {}, clear=True):
            previous_umask = os.umask(0o077)
            try:
                exec(self.bootstrap, namespace)
            finally:
                os.umask(previous_umask)

    def declare(self, resources):
        (self.profile / 'resources.json').write_text(json.dumps(resources))

    def prompts(self):
        return json.loads(self.settings.read_text())['prompts']

    def test_file_protection_entry_tracks_bash_isolation_toggles(self):
        full = '/opt/pi-security/packages/pi-sandbox/src/index.ts'
        grep = '/opt/pi-security/packages/pi-sandbox/src/grep.ts'
        for path in (full, grep):
            self.container_path(path).parent.mkdir(parents=True, exist_ok=True)
            self.container_path(path).touch()
        for enabled in (True, False, True, False):
            self.options.write_text(json.dumps({'compaction_recall': 'off', 'inner_sandbox':enabled}))
            self.launch()
            entries = json.loads(self.settings.read_text())['extensions']
            self.assertEqual(full in entries, enabled)
            self.assertEqual(grep in entries, not enabled)

    def test_omitted_prompts_remove_only_profile_registration(self):
        self.declare({'skills': []})
        self.launch()
        self.assertEqual(self.prompts(), [self.personal])
        self.assertTrue(self.container_path(self.owned).is_file())

    def test_failed_registration_keeps_ownership_for_retry(self):
        self.declare({'prompts': []})
        self.options.write_text(json.dumps({'compaction_recall': 'lite'}))
        with self.assertRaisesRegex(ValueError, 'Conversation recall is enabled but absent'):
            self.launch()
        self.assertEqual(self.prompts(), [self.personal, self.owned])
        self.options.write_text(json.dumps({'compaction_recall': 'off'}))
        self.launch()
        self.assertEqual(self.prompts(), [self.personal])

    def check_seed_instructions(self, *, existing_symlink):
        seed = self.root / 'pi-config/AGENTS.md'
        original = b'Use the project glossary.\n'
        seed.write_bytes(original)
        seed.chmod(0o444)
        private = self.agent / 'AGENTS.md'
        if existing_symlink:
            private.symlink_to(seed)
        (self.profile / 'profile.md').write_text('Review the local style guide.')
        self.launch()
        self.assertFalse(private.is_symlink())
        with private.open('a') as stream:
            stream.write('Local private preference.\n')
        self.launch()
        self.assertEqual(seed.read_bytes(), original)
        contents = private.read_text()
        for text in ('Use the project glossary.', 'Local private preference.',
                     '<!-- sandbox-profile -->', 'Review the local style guide.',
                     '<!-- /sandbox-profile -->'):
            self.assertEqual(contents.count(text), 1, text)

    def test_seed_instructions_are_copied_before_adding_profile(self):
        self.check_seed_instructions(existing_symlink=False)

    def test_existing_shared_instructions_link_migrates_to_private_copy(self):
        self.check_seed_instructions(existing_symlink=True)

    def check_short_write(self, *, ownership):
        self.declare({})
        record = self.agent / 'sandbox-resources.json'
        before_settings = self.settings.read_bytes()
        before_record = record.read_bytes()
        before_files = set(self.agent.iterdir())
        # The next settings document is smaller after removing the prompt.
        # The ownership record includes all managed extensions and is larger.
        cutoff = len(before_settings) if ownership else 16
        self.assertGreater(len(before_record), cutoff)
        # The write limit also applies to bytecode produced by lazy stdlib imports.
        cache = self.root / 'fault-bytecode'
        subprocess.run([sys.executable, '-B', '-X', f'pycache_prefix={cache}',
                        '-W', 'error::ResourceWarning', __file__, '--short-write',
                        str(self.root), str(cutoff)], check=True)
        self.assertFalse(cache.exists())
        if ownership:
            self.assertEqual(self.prompts(), [self.personal])
        else:
            self.assertEqual(self.settings.read_bytes(), before_settings)
        self.assertEqual(record.read_bytes(), before_record)
        self.assertEqual(set(self.agent.iterdir()), before_files)
        self.launch()
        self.assertEqual(self.prompts(), [self.personal])
        self.assertEqual(json.loads(record.read_text())['prompts'], [])
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)

    def test_partial_settings_write_preserves_files_for_retry(self):
        self.check_short_write(ownership=False)

    def test_partial_ownership_write_preserves_record_for_retry(self):
        self.check_short_write(ownership=True)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--short-write']:
        case = BootstrapResourcesTest()
        case.root = Path(sys.argv[2])
        case.bootstrap = compile(BOOTSTRAP.read_bytes(), str(BOOTSTRAP), 'exec')
        case.assertTrue(sys.dont_write_bytecode)
        case.assertEqual(sys.pycache_prefix, str(case.root / 'fault-bytecode'))
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        _, hard_limit = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[3]), hard_limit))
        with case.assertRaises(OSError) as raised:
            case.launch()
        case.assertEqual(raised.exception.errno, errno.EFBIG)
    else:
        unittest.main()

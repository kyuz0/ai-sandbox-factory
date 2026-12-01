"""Exercise profile resource changes against the executable Pi bootstrap."""
import json
import os
from pathlib import Path
import tempfile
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
        with patch('pathlib.Path', self.container_path), patch.dict(os.environ, {}, clear=True):
            previous_umask = os.umask(0o077)
            try:
                exec(self.bootstrap, {'__name__': '__main__'})
            finally:
                os.umask(previous_umask)

    def declare(self, resources):
        (self.profile / 'resources.json').write_text(json.dumps(resources))

    def prompts(self):
        return json.loads(self.settings.read_text())['prompts']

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

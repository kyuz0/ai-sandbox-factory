"""Run Hermes terminal and file tools through the existing workspace policy."""
from pathlib import Path
from tempfile import TemporaryDirectory

from agent.terminal_env_provider import ShellBackend, TerminalEnvironmentProvider

RUNNER = '/opt/pi-security/hermes-terminal.mjs'


class Workspace(ShellBackend):
    def __init__(self):
        self.scratch = TemporaryDirectory(prefix='hermes-shell-', dir='/tmp')

    def exec_prefix(self, *, user=None, interactive=True):
        return ('node', RUNNER)

    def close(self):
        self.scratch.cleanup()


class FactoryTerminal(TerminalEnvironmentProvider):
    supports_streams = True
    name = 'factory'
    display_name = 'Factory workspace'

    def is_available(self):
        return Path(RUNNER).is_file()

    def create_environment(self, *, cwd, timeout, **kwargs):
        backend = Workspace()
        return backend.open(cwd=cwd, timeout=timeout, scratch=backend.scratch.name)

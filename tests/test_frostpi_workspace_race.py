"""Workspace race probes preserve supported method arguments and reject ambiguous hooks."""
import unittest

from frostpi_workspace_race import _instrument


class WorkspaceRaceHooks(unittest.TestCase):
    signatures = ('async updateWorkspaceAndInitializeConfiguration(e,t){',
                  'async updateWorkspaceAndInitializeConfiguration(e,t,i=!1,n=!1){')

    def script(self, signatures):
        return ('class WorkspaceService {\n'
                'async createMultiFolderWorkspace(e){return e}\n'
                'initialize(e,t){this.doInitialize(t),this.onDidWorkspaceConfigurationChange(!1,!0)}\n'
                'updated(h){this.onWorkspaceConfigurationChanged(h).then(()=>{})}\n'
                + '\n'.join(signature + 'this.workspace=e}' for signature in signatures) + '\n}')

    def test_supported_signatures_keep_the_original_arguments_and_assignment(self):
        for signature in self.signatures:
            with self.subTest(signature=signature):
                instrumented = _instrument(self.script([signature]))
                self.assertIn(signature, instrumented)
                self.assertIn('cachedFolders: e.folders.length', instrumented)
                self.assertIn('firstAssignment: !this.workspace', instrumented)
                self.assertIn('this.workspace=e}', instrumented)

    def test_missing_or_duplicate_assignment_hooks_stop_the_fixture(self):
        for signatures in ([], [self.signatures[0]] * 2, list(self.signatures)):
            with self.subTest(signatures=signatures), self.assertRaisesRegex(
                    ValueError, f'Expected one workspace assignment test hook, found {len(signatures)}'):
                _instrument(self.script(signatures))

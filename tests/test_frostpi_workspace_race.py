"""Workspace race probes preserve supported method arguments and reject ambiguous hooks."""
import unittest

from frostpi_workspace_race import _instrument


class WorkspaceRaceHooks(unittest.TestCase):
    signatures = ('async updateWorkspaceAndInitializeConfiguration(e,t){',
                  'async updateWorkspaceAndInitializeConfiguration(e,t,i=!1,n=!1){')

    callbacks = ('this.onWorkspaceConfigurationChanged(h).then(()=>{})',
                 'await this.onWorkspaceConfigurationChanged(h),this.workspace&&'
                 '(this.workspace.initialized=this.workspaceConfiguration.initialized,this.checkAndMarkWorkspaceComplete(h))')

    def script(self, signatures, callbacks=None):
        return ('class WorkspaceService {\n'
                'async createMultiFolderWorkspace(e){return e}\n'
                'initialize(e,t){this.doInitialize(t),this.onDidWorkspaceConfigurationChange(!1,!0)}\n'
                + '\n'.join('async updated(h){' + callback + '}' for callback in (self.callbacks[:1] if callbacks is None else callbacks)) + '\n'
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

    def test_legacy_and_queued_await_callbacks_preserve_the_real_update(self):
        for callback in self.callbacks:
            with self.subTest(callback=callback):
                instrumented = _instrument(self.script(self.signatures[:1], [callback]))
                signal = 'globalThis.__factoryWorkspaceOrder?.updateDone.resolve()'
                self.assertEqual(instrumented.count(signal), 1)
                self.assertIn('this.onWorkspaceConfigurationChanged(h)', instrumented)
                if callback.startswith('await '):
                    self.assertIn('await this.onWorkspaceConfigurationChanged(h),' + signal +
                        ',this.workspace&&(this.workspace.initialized=this.workspaceConfiguration.initialized,'
                        'this.checkAndMarkWorkspaceComplete(h))', instrumented)
                else:
                    self.assertIn('this.onWorkspaceConfigurationChanged(h).then(()=>{' + signal + ';})', instrumented)

    def test_missing_duplicate_or_mixed_callback_hooks_stop_the_fixture(self):
        for callbacks in ([], [self.callbacks[0]] * 2, [self.callbacks[1]] * 2, list(self.callbacks)):
            with self.subTest(callbacks=callbacks), self.assertRaisesRegex(
                    ValueError, f'Expected one workspace callback test hook, found {len(callbacks)}'):
                _instrument(self.script(self.signatures[:1], callbacks))

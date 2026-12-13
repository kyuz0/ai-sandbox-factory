"""Shared plugin forms preserve independent edits and reviewed package versions."""
import copy
import json
from pathlib import Path
import secrets
import shutil
import tempfile
import unittest
from unittest.mock import patch

from ai_sandbox_factory import model_providers, provider_controls, registry, sandbox, settings_batch, settings_controls
from ai_sandbox_factory.sandbox_options import write_json
from test_manager import ManagerFixture


class ProviderBuild(unittest.TestCase):
    def test_private_install_is_readable_only_in_the_image_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / 'providers' / 'local'
            package.mkdir(parents=True)
            package.chmod(0o700)
            files = [package / 'adapter.mjs', package / 'provider.json',
                     root / 'providers/provider-lock.mjs', root / 'providers/provider-runner.mjs']
            for file in files:
                file.write_text('fixture')
                file.chmod(0o600)
            helper = package / 'helper'
            helper.write_text('#!/bin/sh')
            helper.chmod(0o700)
            config = {'engine': 'podman', 'model_providers': [{
                'name': 'local', 'settings': {}, 'manifest': {'extensions': ['adapter.mjs']},
                'path': str(package), 'digest': sandbox.tree_digest(package)}]}

            def inspect_context(command):
                context = command[-1]
                for item in context.rglob('*'):
                    executable = item.is_dir() or item.name == 'helper'
                    self.assertEqual(item.stat().st_mode & 0o777, 0o755 if executable else 0o644, item)
                self.assertTrue((context / 'providers/local/loader-0.mjs').exists())

            with (
                patch('ai_sandbox_factory.sandbox_extensions.cache_root', return_value=root),
                patch.object(sandbox, 'ROOT', root),
                patch.object(sandbox, 'run', side_effect=inspect_context),
            ):
                model_providers.build(config, 'base', 'target')
            for file in files:
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(package.stat().st_mode & 0o777, 0o700)


class ProviderFixture(ManagerFixture):
    def setUp(self):
        super().setUp()
        Path(self.config['workspace']).mkdir()
        self.library = self.root / 'library'
        self.enterContext(patch.object(registry, 'root', return_value=self.library))
        self.sources = {}
        for name in ('alpha', 'bravo', 'charlie', 'retained', 'removed'):
            path = self.root / ('source-' + name)
            path.mkdir()
            (path / 'adapter.mjs').write_text('export default () => ({models: []});\n')
            write_json(path / 'provider.json', {'name': name, 'entry': 'adapter.mjs', 'description': name.title() + ' models',
                'settings': {'endpoint': {'type': 'text', 'label': 'API endpoint', 'default': 'https://' + name + '.test/v1', 'network': True},
                             'enabled': {'type': 'text', 'label': 'Adapter mode', 'default': 'standard'},
                             'credential': {'type': 'secret', 'label': 'Synthetic private key'}},
                'network': [name + '-catalogue.test:443']})
            registry.add('provider', name, str(path))
            self.sources[name] = path

    def save(self, names):
        self.config['model_providers'] = model_providers.prepare({name: {} for name in names}, self.state)
        write_json(self.state / 'config.json', self.config)

    def form(self, name, **values):
        descriptor = provider_controls.descriptor(self.config, name)
        return {'section': descriptor['id'], 'values': {'settings_revision': descriptor['settings_revision'], **values}}


class ProviderControls(ProviderFixture, unittest.TestCase):
    def test_public_descriptor_and_durable_draft_keep_secrets_out(self):
        controls = self.app.settings('example')['controls']
        parent = next(row for row in controls if row['id'] == 'provider-plugins')
        self.assertEqual(parent['category'], 'models')
        form = parent['children'][0]
        self.assertEqual([field['key'] for field in form['fields']], ['enabled', 'setting:endpoint', 'setting:enabled'])
        self.assertNotIn('Synthetic private key', json.dumps(parent))
        body = {'id': secrets.token_hex(16), 'instance': self.generation(), 'revision': 0,
                'sections': [self.form('alpha', enabled=True, **{'setting:endpoint': 'unfinished endpoint'})]}
        saved = self.app.save_draft('example', body)
        self.assertIn('unfinished endpoint', json.dumps(saved))
        for key in ('credential', 'setting:credential', 'unexpected'):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'private field'):
                self.app.save_draft('example', {**body, 'id': secrets.token_hex(16),
                    'sections': [self.form('alpha', **{key: 'synthetic-secret'})]})
        self.assertEqual(len(self.app.store.list('drafts')), 1)
        for endpoint in ('https://name:synthetic-secret@alpha.test/v1', 'https://alpha.test/v1?api_key=synthetic-secret', 'https://alpha.test/#synthetic-secret'):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, 'cannot be saved'):
                self.app.save_draft('example', {**body, 'id': secrets.token_hex(16),
                    'sections': [self.form('alpha', **{'setting:endpoint': endpoint})]})
        self.assertNotIn('synthetic-secret', json.dumps(self.app.store.list('drafts')))

    def test_independent_provider_deltas_ports_and_network_removals_share_one_review(self):
        self.save(['removed', 'retained'])
        forms = [self.form('charlie', enabled=True), self.form('bravo', enabled=True), self.form('alpha', enabled=True),
                 self.form('removed', enabled=False), self.form('retained', **{'setting:enabled': 'custom'}),
                 {'section': 'models', 'values': {'local_model_ports': '8081'}},
                 {'section': 'destinations', 'values': {'allowlist': '# Keep my policy note\nkeep.test:443 # Preserve this comment\n'}},
                 {'section': 'resources', 'values': {'memory': '8g'}}]
        for selected in (forms, list(reversed(forms))):
            with self.subTest(order=[form['section'] for form in selected]):
                review = self.app.preview('example', {'instance': self.generation(), 'sections': selected}, 'session')
                plan = self.app.store.get('reviews', review['id'])['plan']
                changes = plan['changes']
                self.assertEqual(list(changes['model_providers']), ['retained', 'alpha', 'bravo', 'charlie', 'local'])
                self.assertEqual(changes['model_providers']['retained'], {'enabled': 'custom'})
                self.assertEqual(set(changes['expected_model_providers']), {'alpha', 'bravo', 'charlie', 'retained'})
                rules = set(sandbox.parse_rules(changes['allowlist']))
                self.assertIn(('keep.test', 443), rules)
                self.assertIn(('local-model.internal', 8081), rules)
                self.assertNotIn(('example.test', 443), rules)
                self.assertNotIn(('removed.test', 443), rules)
                self.assertIn(('bravo.test', 443), rules)
                self.assertEqual(changes['memory'], '8g')
                self.assertTrue(changes['allowlist'].startswith('# Keep my policy note\nkeep.test:443 # Preserve this comment\n'))
                self.assertEqual(review['runtime_effect'], 'replace')
                model_group = next(group for group in review['review_groups'] if group['id'] == 'models')
                self.assertIn('Provider destinations', json.dumps(model_group))
                self.assertNotIn('synthetic-secret', json.dumps(review))

    def test_unchanged_defaults_do_not_materialize_or_clobber_other_providers(self):
        self.save(['alpha', 'retained'])
        untouched = self.form('alpha', **{'setting:enabled': 'standard'})
        prepared = settings_controls.prepare(self.config, self.state, untouched['section'], untouched['values'])
        self.assertEqual(prepared['changes'], {})
        self.assertEqual(prepared['summary'], [])
        changed = self.form('alpha', **{'setting:enabled': 'custom'})
        plan = settings_controls.prepare(self.config, self.state, changed['section'], changed['values'])
        self.assertEqual(plan['changes']['model_providers'], {'alpha': {'enabled': 'custom'}, 'retained': {}})

    def test_package_revision_changes_reject_review_and_native_staging(self):
        form = self.form('alpha', enabled=True)
        review = self.app.preview('example', {'instance': self.generation(), 'sections': [form]}, 'session')
        plan = self.app.store.get('reviews', review['id'])['plan']
        (self.sources['alpha'] / 'adapter.mjs').write_text('export default () => ({models: ["new"]});\n')
        registry.update('provider', 'alpha')
        with self.assertRaisesRegex(ValueError, 'package or settings.*changed'):
            settings_controls.prepare(self.config, self.state, form['section'], form['values'])
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            self.app.apply('example', {'instance': self.generation(), 'review': review['id'], 'invocation': secrets.token_hex(16)}, 'session')
        with patch.object(model_providers, 'prepare', side_effect=AssertionError('Snapshotting started before source guard')):
            with self.assertRaisesRegex(ValueError, 'changed after review'):
                sandbox.prepare_settings(self.config, self.state, plan['changes'])
        self.assertEqual(self.app.store.list('jobs'), [])

    def test_one_resolved_definition_binds_review_and_post_copy_bytes_are_verified(self):
        form = self.form('alpha', enabled=True)
        original = model_providers.source
        reads = []
        def replace_after_read(config, name):
            result = original(config, name)
            reads.append(name)
            (self.sources['alpha'] / 'adapter.mjs').write_text('export default () => ({models: ["replacement"]});\n')
            registry.update('provider', 'alpha')
            return result
        with patch.object(model_providers, 'source', side_effect=replace_after_read):
            value = provider_controls.prepare(self.config, form['section'], form['values'])
        self.assertEqual(reads, ['alpha'])
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            model_providers.check_expected(self.config, value['changes'])
        fresh = self.form('alpha', enabled=True)
        review = self.app.preview('example', {'instance': self.generation(), 'sections': [fresh]}, 'session')
        plan = self.app.store.get('reviews', review['id'])['plan']
        real_prepare = model_providers.prepare
        copied = []
        def corrupt_after_copy(values, state, *, saved=(), refresh=False, expected=None):
            rows = real_prepare(values, state, saved=saved, refresh=refresh, expected=expected)
            copied.append(Path(rows[0]['path']))
            (Path(rows[0]['path']) / 'adapter.mjs').write_text('unexpected copied bytes')
            return rows
        before = (self.state / 'config.json').read_bytes()
        with patch.object(model_providers, 'prepare', side_effect=corrupt_after_copy), patch.object(sandbox, 'build') as build:
            with self.assertRaisesRegex(ValueError, 'changed after review'):
                sandbox.prepare_settings(self.config, self.state, plan['changes'])
        build.assert_not_called()
        self.assertEqual((self.state / 'config.json').read_bytes(), before)
        retried, _ = sandbox.prepare_settings(self.config, self.state, plan['changes'])
        repaired = retried['model_providers'][0]
        self.assertNotEqual(Path(repaired['path']), copied[0])
        self.assertEqual((copied[0] / 'adapter.mjs').read_text(), 'unexpected copied bytes')
        model_providers.check_expected(self.config, plan['changes'], prepared=retried['model_providers'])
        self.assertEqual((self.state / 'config.json').read_bytes(), before)

    def test_legacy_endpoint_credentials_are_withheld_and_preserved_until_explicit_change(self):
        self.save(['alpha'])
        original = 'https://alpha.test/v1?api_key=synthetic-legacy-token'
        self.config['model_providers'][0]['settings']['endpoint'] = original
        write_json(self.state / 'config.json', self.config)
        public = self.app.settings('example')
        self.assertNotIn('synthetic-legacy-token', json.dumps(public))
        descriptor = provider_controls.descriptor(self.config, 'alpha')
        field = next(field for field in descriptor['fields'] if field['key'] == 'setting:endpoint')
        self.assertEqual(field['value'], '')
        self.assertTrue(field['value_withheld'])
        self.assertIn('hidden', field['help'])
        for changes in ({'setting:enabled': 'custom'}, {'setting:endpoint': ''}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'hidden'):
                provider_controls.prepare(self.config, 'model-provider:alpha', self.form('alpha', **changes)['values'])
        for values in ({'enabled': False}, {'setting:endpoint': 'https://replacement.test/v1'}):
            review = self.app.preview('example', {'instance': self.generation(), 'sections': [self.form('alpha', **values)]}, 'session')
            self.assertNotIn('synthetic-legacy-token', json.dumps(self.app.store.get('reviews', review['id'])))
        self.assertEqual(self.app.service.config('example')['model_providers'][0]['settings']['endpoint'], original)
        for mode in ('allowlist', 'unrestricted'):
            self.config['network'] = mode
            write_json(self.state / 'config.json', self.config)
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'alpha: API endpoint cannot be saved'):
                self.app.preview('example', {'instance': self.generation(), 'sections': [self.form('bravo', enabled=True)]}, 'session')
            self.assertNotIn('synthetic-legacy-token', json.dumps(self.app.store.list('reviews')))
            self.assertEqual(self.app.service.config('example')['model_providers'][0]['settings']['endpoint'], original)

    def test_executable_modes_are_reviewed_and_missing_packages_remain_removable(self):
        self.save(['alpha'])
        plan = provider_controls.prepare(self.config, 'model-provider:alpha', self.form('alpha', **{'setting:enabled': 'custom'})['values'])
        script = Path(self.config['model_providers'][0]['path']) / 'adapter.mjs'
        script.chmod(script.stat().st_mode ^ 0o100)
        with self.assertRaisesRegex(ValueError, 'changed after review'):
            model_providers.check_expected(self.config, plan['changes'])
        script.parent.rename(script.parent.with_name(script.parent.name + '-missing'))
        missing = provider_controls.prepare(self.config, 'model-provider:alpha', self.form('alpha', **{'setting:enabled': 'custom'})['values'])
        with self.assertRaisesRegex(ValueError, 'Cannot verify reviewed.*missing'):
            model_providers.check_expected(self.config, missing['changes'])
        remove = provider_controls.prepare(self.config, 'model-provider:alpha', self.form('alpha', enabled=False)['values'])
        self.assertEqual(remove['changes']['model_providers'], {})

    def test_saved_snapshot_survives_library_updates_and_can_be_removed_when_missing(self):
        self.save(['alpha', 'retained'])
        original = copy.deepcopy(self.config['model_providers'][0])
        registry.remove('provider', 'alpha')
        chosen = self.form('alpha', **{'setting:enabled': 'custom'})
        prepared = settings_controls.prepare(self.config, self.state, chosen['section'], chosen['values'])
        model_providers.check_expected(self.config, prepared['changes'])
        rows = model_providers.prepare(prepared['changes']['model_providers'], self.state, saved=self.config['model_providers'])
        model_providers.check_expected(self.config, prepared['changes'], prepared=rows)
        self.assertEqual(rows[0]['digest'], original['digest'])
        shutil.rmtree(original['path'])
        remove = self.form('alpha', enabled=False)
        result = settings_controls.prepare(self.config, self.state, remove['section'], remove['values'])
        self.assertEqual(result['changes']['model_providers'], {'retained': {}})
        self.assertNotIn('expected_model_providers', result['changes'])

    def test_unrestricted_and_removed_provider_do_not_restore_old_destinations(self):
        self.save(['removed'])
        self.config['network'] = 'unrestricted'
        write_json(self.state / 'config.json', self.config)
        (self.state / 'allowlist.txt').write_text('')
        review = self.app.preview('example', {'instance': self.generation(), 'sections': [
            self.form('removed', enabled=False), self.form('alpha', enabled=True),
            {'section': 'network', 'values': {'network': 'allowlist'}}]}, 'session')
        changes = self.app.store.get('reviews', review['id'])['plan']['changes']
        self.assertIn('alpha.test:443', changes['allowlist'])
        self.assertNotIn('removed', changes['allowlist'])
        restricted = {**self.config, 'network': 'allowlist'}
        self.assertEqual(model_providers.network_changes(restricted, self.state, {'allowlist': ''}), {'allowlist': ''})
        plan = settings_batch.compose(restricted, self.state, [('network', settings_controls.prepare(restricted, self.state, 'network', {'network': 'unrestricted'})),
            ('model-provider:alpha', provider_controls.prepare(restricted, 'model-provider:alpha', self.form('alpha', enabled=True)['values']))])
        self.assertEqual(plan['changes']['allowlist'], '')
        self.assertFalse(any(group['id'] == 'provider-destinations' for group in plan['groups']))
        (self.state / 'allowlist.txt').write_text('example.test:443 # original policy\n')
        plan = settings_batch.compose(restricted, self.state, [('network', settings_controls.prepare(restricted, self.state, 'network', {'network': 'unrestricted'})),
            ('model-provider:alpha', provider_controls.prepare(restricted, 'model-provider:alpha', self.form('alpha', enabled=True)['values']))])
        self.assertEqual(plan['changes']['allowlist'], '')
        self.assertFalse(any(group['id'] == 'provider-destinations' for group in plan['groups']))
        plan = settings_batch.compose(restricted, self.state, [('removed', provider_controls.prepare(restricted, 'model-provider:removed', self.form('removed', enabled=False)['values'])),
            ('models', settings_controls.prepare(restricted, self.state, 'models', {'local_model_ports': '8081'}))])
        self.assertFalse(any(group['id'] == 'provider-destinations' for group in plan['groups']))
        plan = settings_batch.compose(self.config, self.state, [('network', settings_controls.prepare(self.config, self.state, 'network', {'network': 'allowlist'}))])
        self.assertTrue(any(group['id'] == 'provider-destinations' for group in plan['groups']))

    def test_invalid_forms_and_guards_have_actionable_errors(self):
        valid = self.form('alpha', enabled=True)['values']
        for values, message in (({**valid, 'enabled': 'yes'}, 'must be on or off'),
                                ({**valid, 'setting:endpoint': []}, 'must be text'),
                                ({**valid, 'setting:credential': 'synthetic'}, 'nonsecret'),
                                ({**valid, 'settings_revision': 'old'}, 'changed')):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, message):
                provider_controls.prepare(self.config, 'model-provider:alpha', values)
        for expected in ({'bravo': 'not-selected'}, [], {'alpha': []}):
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, 'Reviewed provider versions'):
                model_providers.check_expected(self.config, {'model_providers': {'alpha': {}}, 'expected_model_providers': expected})
        with self.assertRaisesRegex(ValueError, 'only to Pi'):
            provider_controls.prepare({**self.config, 'primary_agent': 'codex'}, 'model-provider:alpha', valid)


class ProviderControlsUI(ProviderFixture, unittest.IsolatedAsyncioTestCase):
    async def test_actual_provider_fields_keep_drafts_and_grouped_review_at_80_columns(self):
        from textual.widgets import Button, Input, Static
        from ai_sandbox_factory.settings_workspace_ui import Review, SettingsWorkspace
        from test_sandbox_jobs import wait_for
        from test_settings_workspace_ui import WorkspaceApp
        class ProviderApp(WorkspaceApp):
            def on_mount(self, event):
                event.prevent_default()
                self.push_screen(SettingsWorkspace('example'))
        app = ProviderApp(self.root)
        app.service = self.app.service
        async with app.run_test(size=(80, 24)) as pilot:
            await wait_for(pilot, lambda:isinstance(app.screen, SettingsWorkspace) and app.screen.is_mounted and bool(app.screen.current) and not app.screen._render_owner)
            screen = app.screen
            await screen.show_section('model-provider:alpha')
            await wait_for(pilot, lambda:all(field.is_mounted for field in screen.fields))
            enabled = next(field for field in screen.fields if field.descriptor['key'] == 'enabled')
            enabled.query_one('#field-value').value = True
            endpoint = next(field for field in screen.fields if field.descriptor['key'] == 'setting:endpoint')
            endpoint.query_one(Input).value = 'https://selected.test/v1'
            await pilot.pause()
            await screen.show_section('resources')
            await screen.show_section('model-provider:alpha')
            await wait_for(pilot, lambda:all(field.is_mounted for field in screen.fields))
            endpoint = next(field for field in screen.fields if field.descriptor['key'] == 'setting:endpoint')
            self.assertEqual(endpoint.value(), 'https://selected.test/v1')
            screen.query_one('#settings-review', Button).press()
            await wait_for(pilot, lambda:isinstance(app.screen, Review) and app.screen.is_mounted)
            await pilot.pause()
            rendered = '\n'.join(str(widget.render()) for widget in app.screen.query(Static))
            self.assertIn('Alpha models', rendered)
            self.assertIn('selected.test', rendered)
            button = app.screen.query_one('#review-apply', Button)
            self.assertGreater(button.region.width, 0)
            self.assertLessEqual(button.region.right, 80)
            self.assertLessEqual(button.region.bottom, 24)


if __name__ == '__main__':
    unittest.main()

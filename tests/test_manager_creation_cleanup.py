"""Explicit native cleanup keeps work outside the reviewed creation attempt."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import patch

from ai_sandbox_factory import connectors, creation, creation_defaults, manager_application, manager_creation, manager_creation_choices, manager_creation_cleanup as cleanup, manager_lifecycle, manager_jobs, operation_locks, operations, sandbox, settings_transfer
import test_manager as manager_fixture
import test_manager_creation_import as archive_fixture


class CreationCleanup(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='factory-manager-cleanup-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = manager_application.Application(self.root)
        self.addCleanup(self.app.close)
        self.name = 'partial-' + secrets.token_hex(6)
        self.state = self.root / self.name
        self.state.mkdir(mode=0o700)
        (self.state / creation.MARKER).write_text(secrets.token_hex(24))
        (self.state / 'profiles' / 'source').mkdir(parents=True)
        (self.state / 'profiles' / 'source' / 'profile.md').write_text('Partial source snapshot')
        self.project = self.root / 'project'
        self.project.mkdir()
        self.keep = self.project / 'keep.txt'
        self.keep.write_text('Keep this workspace')
        self.saved = self.app.store.save_draft(secrets.token_hex(16), name='@creation', instance=self.app.store.identity,
            revision=0, sections=[{'section':'creation','values':{'name':'recipient','workspace':str(self.project)}}])

    def review(self):
        return cleanup.preview_incomplete(self.app, self.name,
            {'instance':cleanup.incomplete_instance(self.app.store, self.name)}, 'session')

    def body(self, review):
        return {'review':review['id'], 'instance':review['instance'], 'invocation':secrets.token_hex(16), 'confirmation':self.name}

    def apply(self, body, before=None):
        def launch(store, job, fd):
            if before:
                before()
            cleanup.execute(store.root, job['id'], os.dup(fd))
        with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=launch):
            return cleanup.apply_incomplete(self.app, self.name, body, 'session')

    def test_review_and_native_delete_preserve_workspace_draft_and_retry_receipt(self):
        review = self.review()
        self.assertFalse((self.state / '.manager-instance').exists())
        self.assertEqual({row['name'] for row in review['files']}, {creation.MARKER, 'profiles'})
        self.assertNotIn('reservation', json.dumps(review))
        body = self.body(review)
        job = self.apply(body)
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(job['steps'][0]['status'], 'completed')
        self.assertFalse(self.state.exists())
        self.assertEqual(self.keep.read_text(), 'Keep this workspace')
        self.assertEqual(self.app.store.get('drafts', self.saved['id']), self.saved)
        with patch.object(operations.Service, 'run', autospec=True) as run:
            recovered = cleanup.apply_incomplete(self.app, self.name, body, 'new-browser-session')
        self.assertEqual(recovered['id'], job['id'])
        run.assert_not_called()
        fd = os.open(self.app.store.path / 'jobs' / (job['id'] + '.lock'), os.O_RDONLY)
        self.assertEqual(cleanup.execute(self.root, job['id'], fd)['status'], 'succeeded')

    def test_unknown_or_ready_state_and_incorrect_confirmation_are_not_deleted(self):
        review = self.review()
        with patch.object(operations.Service, 'run', autospec=True) as run:
            with self.assertRaisesRegex(ValueError, 'exact incomplete sandbox name'):
                cleanup.apply_incomplete(self.app, self.name, {**self.body(review), 'confirmation':'other'}, 'session')
            ready = self.state / creation.READY
            ready.write_text((self.state / creation.MARKER).read_text())
            with self.assertRaisesRegex(ValueError, 'container-resource checkpoint'):
                self.apply(self.body(review))
            ready.unlink()
            (self.state / creation.MARKER).unlink()
            (self.state / 'important.txt').write_text('Unknown user work')
            with self.assertRaisesRegex(ValueError, 'no valid Factory creation reservation'):
                cleanup.preview_incomplete(self.app, self.name, {'instance':review['instance']}, 'session')
        run.assert_not_called()
        self.assertEqual((self.state / 'important.txt').read_text(), 'Unknown user work')

    def test_replaced_token_or_directory_and_changed_files_refuse_the_old_review(self):
        original = self.review()
        (self.state / creation.MARKER).write_text(secrets.token_hex(24))
        with self.assertRaisesRegex(ValueError, 'identity changed'):
            self.apply(self.body(original))
        current = self.review()
        (self.state / 'profiles' / 'source' / 'profile.md').write_text('New work after review')
        with self.assertRaisesRegex(ValueError, 'files changed'):
            self.apply(self.body(current))
        current = self.review()
        retained = self.root / 'retained-original'
        self.state.rename(retained)
        self.state.mkdir()
        (self.state / creation.MARKER).write_text(secrets.token_hex(24))
        (self.state / 'important.txt').write_text('Replacement user work')
        with patch.object(operations.Service, 'run', autospec=True) as run:
            with self.assertRaisesRegex(ValueError, 'identity changed'):
                self.apply(self.body(current))
        run.assert_not_called()
        self.assertEqual((retained / 'profiles' / 'source' / 'profile.md').read_text(), 'New work after review')
        self.assertEqual((self.state / 'important.txt').read_text(), 'Replacement user work')

    def test_worker_rechecks_after_admission_before_calling_native_delete(self):
        body = self.body(self.review())
        def replace():
            (self.state / creation.MARKER).write_text(secrets.token_hex(24))
        with patch.object(operations.Service, 'run', autospec=True) as run:
            job = self.apply(body, replace)
        self.assertEqual(job['status'], 'failed', job)
        run.assert_not_called()
        self.assertTrue(self.state.is_dir())
        self.assertEqual(self.keep.read_text(), 'Keep this workspace')

    def test_partial_native_failure_is_uncertain_and_an_exact_retry_never_repeats_it(self):
        body = self.body(self.review())
        def failure(state, token, *, identity=None):
            (self.state / 'profiles' / 'source' / 'profile.md').unlink()
            raise ValueError('Synthetic native cleanup failure')
        with patch.object(creation, 'remove_partial_state', autospec=True, side_effect=failure) as run:
            job = self.apply(body)
            self.assertEqual(job['status'], 'uncertain', job)
            recovered = cleanup.apply_incomplete(self.app, self.name, body, 'session')
            self.assertEqual(recovered['id'], job['id'])
            self.assertEqual(run.call_count, 1)
        self.assertTrue(self.state.is_dir())
        self.assertEqual(self.app.store.get('drafts', self.saved['id']), self.saved)

    def test_post_publication_state_changes_cannot_switch_to_configured_deletion(self):
        publish = manager_jobs.publish
        for mutation in ('checkpoint', 'reservation', 'directory', 'files'):
            with self.subTest(mutation=mutation):
                if not self.state.exists():
                    self.state.mkdir()
                token = secrets.token_hex(24)
                (self.state / creation.MARKER).write_text(token)
                (self.state / 'config.json').write_text(json.dumps({'name': self.name, 'engine': 'podman'}))
                review = self.review()
                body = self.body(review)

                def replace_after_running(store, key, change, **kwargs):
                    result = publish(store, key, change, **kwargs)
                    if change.get('status') == 'running':
                        if mutation == 'checkpoint':
                            (self.state / creation.READY).write_text(token)
                        elif mutation == 'reservation':
                            (self.state / creation.MARKER).unlink()
                        elif mutation == 'directory':
                            self.state.rename(self.root / 'retained-partial')
                            self.state.mkdir()
                            (self.state / creation.MARKER).write_text(token)
                            (self.state / 'config.json').write_text('Replacement work')
                        else:
                            (self.state / 'new-work.txt').write_text('New work after publication')
                    return result

                with patch.object(manager_jobs, 'publish', side_effect=replace_after_running), \
                        patch.object(operations.Service, 'run', autospec=True) as command, \
                        patch.object(sandbox, 'delete', autospec=True) as configured, \
                        patch.object(sandbox, 'remove_state', autospec=True) as remove:
                    job = self.apply(body)
                    self.assertEqual(job['status'], 'failed', job)
                    self.assertEqual(cleanup.apply_incomplete(self.app, self.name, body, 'session')['id'], job['id'])
                command.assert_not_called()
                configured.assert_not_called()
                remove.assert_not_called()
                self.assertTrue((self.state / 'config.json').exists())
                if mutation == 'files':
                    self.assertEqual((self.state / 'new-work.txt').read_text(), 'New work after publication')
                (self.state / creation.READY).unlink(missing_ok=True)
                self.assertEqual(self.keep.read_text(), 'Keep this workspace')

    def test_an_active_creator_remains_the_native_owner(self):
        entered, release = threading.Event(), threading.Event()
        def hold():
            with operation_locks.sandbox(self.name, 'hold fixture creation for'):
                entered.set()
                release.wait()
        with ThreadPoolExecutor(max_workers=1) as executor:
            owner = executor.submit(hold)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(operation_locks.LockBusy):
                    self.review()
            finally:
                release.set()
                owner.result(5)
        self.assertTrue(self.state.is_dir())

    def test_native_conflict_schema_round_trips_without_losing_identity(self):
        native = creation.ResourceConflicts('podman', 'fixture-machine',
            (('one','a'*64), ('two','b'*64), ('three','c'*64)),
            (('private-data',json.dumps({'CreatedAt':'fixture','Mountpoint':'/fixture/volume'})),),
            (('private-network','d'*64),))
        wire = json.loads(json.dumps(cleanup.conflict_data(native)))
        self.assertEqual(cleanup.native_conflicts(wire), native)
        with self.assertRaisesRegex(ValueError, 'native resource list changed'):
            cleanup.native_conflicts({**wire, 'invented':'field'})

    def test_inventory_distinguishes_native_name_placeholder_from_configured_pi(self):
        configured_name = 'configured-' + secrets.token_hex(6)
        configured = self.root / configured_name
        configured.mkdir()
        records = [{'name':self.name,'config':{'name':self.name},'creation':'interrupted'},
                   {'name':configured_name,'config':{'name':configured_name,'engine':'podman'}}]
        with patch.object(self.app.service, 'inventory', autospec=True, return_value=records):
            rows = self.app.inventory()['sandboxes']
        self.assertEqual(rows[0]['agent'], '')
        self.assertEqual(rows[0]['creation_instance'], cleanup.incomplete_instance(self.app.store, self.name))
        self.assertNotIn('instance', rows[0])
        self.assertEqual(rows[1]['agent'], 'pi')
        self.assertTrue(rows[1]['instance'])
        self.assertFalse((self.state / '.manager-instance').exists())

    def test_retry_fingerprint_is_bound_to_cleanup_kind_and_action(self):
        review = self.review()
        body = self.body(review)
        saved = self.app.store.get('reviews', review['id'])
        previous, _ = manager_jobs.admit(self.app.store, review['id'], body['invocation'],
            manager_jobs.digest({'name':self.name, **body}), {**saved, 'kind':'lifecycle'})
        with self.assertRaisesRegex(ValueError, 'already been submitted'):
            self.apply(body)
        self.assertEqual(self.app.store.get('jobs', previous['id'])['kind'], 'lifecycle')
        self.assertTrue(self.state.is_dir())

    def test_readonly_metadata_keeps_original_scope_after_state_is_gone(self):
        original = self.review()
        body = self.body(original)
        self.assertEqual(cleanup.metadata(self.app, original['id']), original)
        self.assertEqual(self.apply(body)['status'], 'succeeded')
        self.assertEqual(cleanup.metadata(self.app, original['id']), original)
        saved = self.app.store.get('reviews', original['id'])
        self.app.store.put('reviews', original['id'], {**saved,'id':secrets.token_hex(16)})
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            cleanup.metadata(self.app, original['id'])

    def test_redirected_review_and_rejected_running_publication_cannot_delete(self):
        review = self.review()
        body = self.body(review)
        saved = self.app.store.get('reviews', review['id'])
        self.app.store.put('reviews', review['id'], {**saved, 'id': secrets.token_hex(16)})
        with self.assertRaisesRegex(ValueError, 'another selected state'):
            self.apply(body)
        self.app.store.put('reviews', review['id'], saved)
        publish = manager_jobs.publish
        def block(store, key, value, **kwargs):
            if value['status'] == 'running':
                return publish(store, key, {'status':'uncertain', 'error':'Synthetic publication refusal'}, expected=('admitted',))
            return publish(store, key, value, **kwargs)
        with patch.object(manager_jobs, 'publish', side_effect=block), patch.object(operations.Service, 'run', autospec=True) as run:
            job = self.apply(body)
        self.assertEqual(job['status'], 'uncertain')
        run.assert_not_called()
        self.assertTrue(self.state.is_dir())


class PublicCreationConflicts(unittest.TestCase):
    def setUp(self):
        manager_fixture.ManagerFixture.setUp(self)
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'host-config')))
        project = tempfile.TemporaryDirectory(prefix='factory-cleanup-project-')
        self.addCleanup(project.cleanup)
        self.workspace = Path(project.name)
        self.keep = self.workspace / 'keep.txt'
        self.keep.write_text('Keep this public project')
        search = {'enabled':False, 'mode':'openai', 'providers':{'openai':{'endpoint':'https://search.fixture.test/v1','has_key':True}}}
        operations.save_defaults_with_search(operations.load_defaults(), search, {'openai':'synthetic-private-workstation-key'})
        self.resources = creation.ResourceConflicts('podman', None,
            (('reviewed-container','a'*64),), (('reviewed-private-volume','native-volume-identity'),), (('reviewed-network','b'*64),))
        self.available = creation.ResourceConflicts('podman', None, (), ())
        self.native = self.enterContext(patch.object(operations.Service, 'check_creation', autospec=True))
        self.native.side_effect = self.check

    def check(self, service, draft, approved=None):
        self.assertTrue(Path(draft['profile']).is_dir())
        if approved is not None:
            self.assertEqual(approved, self.resources)
            return self.available
        return self.resources

    def new_draft(self, copy=False):
        if copy:
            config = {**self.config, 'profile':sandbox.load_profile('base'), 'workspace':str(self.workspace),
                      'options':{'web_access':{'providers':{'openai':{'endpoint':'https://copy.fixture.test/v1','has_key':True}}}}}
            (self.state / 'config.json').write_text(json.dumps(config))
            metadata = self.app.creation_template({'source':'example'})
        else:
            metadata = self.app.creation_metadata()
        values = {**metadata['values'], 'name':'recipient', 'workspace':str(self.workspace)}
        forms = manager_creation_choices.flatten(metadata['controls'])
        sections = ([{'section':'copy-search','values':{'include_source_search_keys':True}}] if copy else [])
        field = forms['search-provider:openai']
        sections.append({'section':'search-provider:openai', 'values':{'included':True,'replace_key':True,
                         'settings_revision':field['settings_revision']}})
        return self.app.creation_draft({'id':secrets.token_hex(16),'revision':0,'values':values,'sections':sections})

    def apply(self, body, before=None):
        def launch(store, job, fd):
            if before:
                before()
            cleanup.execute(store.root, job['id'], os.dup(fd))
        with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=launch):
            return cleanup.apply_conflicts(self.app, body, 'session')

    def body(self, review):
        return {'review':review['id'],'instance':review['instance'],'invocation':secrets.token_hex(16),
                'confirmation':review['name'],'acknowledgements':['networks','containers','volumes']}

    def test_saved_draft_identity_and_revision_types_are_exact(self):
        saved = self.new_draft()
        body = {'draft':saved['id'],'revision':saved['revision']}
        self.assertFalse(cleanup.preview_conflicts(self.app, body, 'session')['available'])
        for changed in ({'id':secrets.token_hex(16)}, {'revision':True}):
            self.app.store.put('drafts', saved['id'], {**saved, **changed})
            with self.assertRaisesRegex(ValueError, 'creation draft changed'):
                cleanup.preview_conflicts(self.app, body, 'session')
        self.app.store.put('drafts', saved['id'], saved)
        with self.assertRaisesRegex(ValueError, 'creation draft changed'):
            cleanup.preview_conflicts(self.app, {**body,'revision':True}, 'session')
        self.assertEqual(self.app.store.get('drafts', saved['id']), saved)

    def test_new_and_copy_cleanup_never_hydrate_keys_or_consume_private_setup(self):
        with patch.object(operations.Service, 'search_keys', autospec=True,
                side_effect=AssertionError('Cleanup must not read source keys')) as source_keys, \
                patch.object(manager_creation, '_private_setup', side_effect=AssertionError('Cleanup must not consume setup inputs')):
            for copy in (False, True):
                with self.subTest(copy=copy):
                    saved = self.new_draft(copy)
                    review = cleanup.preview_conflicts(self.app, {'draft':saved['id'],'revision':saved['revision']}, 'session')
                    self.assertFalse(review['available'])
                    self.assertEqual({group['kind'] for group in review['groups']}, {'containers','volumes','networks'})
                    job = self.apply(self.body(review))
                    self.assertEqual(job['status'], 'succeeded', job)
                    source_keys.assert_not_called()
                    self.assertEqual(self.app.store.get('drafts', saved['id']), saved)
                    self.assertEqual(self.keep.read_text(), 'Keep this public project')
        serialized = json.dumps([self.app.store.list(kind) for kind in ('drafts','reviews','jobs')])
        self.assertNotIn('synthetic-private-workstation-key', serialized)
        # The ordinary creation path still requires the entered replacement.
        saved = self.new_draft()
        with self.assertRaisesRegex(ValueError, 'Reenter'):
            self.app.creation_review({'draft':saved['id'],'revision':saved['revision']}, 'session')

    def test_stale_resources_draft_and_worker_identity_never_authorize_old_deletion(self):
        saved = self.new_draft()
        review = cleanup.preview_conflicts(self.app, {'draft':saved['id'],'revision':saved['revision']}, 'session')
        original = self.resources
        self.resources = creation.ResourceConflicts('podman', None, (('reviewed-container','c'*64),), original.volumes, original.networks)
        with self.assertRaisesRegex(ValueError, 'resource identities changed'):
            self.apply(self.body(review))
        self.assertFalse(any(call.args[2:] and call.args[2] is not None for call in self.native.call_args_list))
        self.resources = original
        saved = self.app.creation_draft({'id':saved['id'],'revision':saved['revision'],
            'values':{**saved['sections'][0]['values'],'memory':'8g'},'sections':saved['sections'][1:]})
        with self.assertRaisesRegex(ValueError, 'creation draft changed'):
            self.apply(self.body(review))
        review = cleanup.preview_conflicts(self.app, {'draft':saved['id'],'revision':saved['revision']}, 'session')
        body = self.body(review)
        with self.assertRaisesRegex(ValueError, 'every listed resource kind'):
            self.apply({**body,'acknowledgements':['containers']})
        def change():
            self.resources = creation.ResourceConflicts('podman', 'other-connection', original.containers, original.volumes, original.networks)
        job = self.apply(body, change)
        self.assertEqual(job['status'], 'failed', job)
        self.assertFalse(any(call.args[2:] and call.args[2] is not None for call in self.native.call_args_list))

    def test_copy_connector_without_token_remains_a_public_cleanup_choice(self):
        manifest = {'id':'status','version':1,'title':'Status','description':'Read status.',
                    'documentation':'Read service status.', 'operations':{'latest':'https://status.fixture.test/latest'}}
        plugin = connectors._parse(manifest, 'status')
        directory = self.state / 'connector-manifests'
        directory.mkdir()
        (directory / 'status.json').write_text(json.dumps(manifest))
        config = {**self.config, 'profile':sandbox.load_profile('base'), 'workspace':str(self.workspace),
                  'connector_ids':['status'],'connector_operations':{'status':['latest']}}
        (self.state / 'config.json').write_text(json.dumps(config))
        metadata = self.app.creation_template({'source':'example'})
        values = {**metadata['values'],'name':'recipient','workspace':str(self.workspace)}
        form = manager_creation_choices.flatten(metadata['controls'])['connector:status']
        saved = self.app.creation_draft({'id':secrets.token_hex(16),'revision':0,'values':values,
            'sections':[{'section':'connector:status','values':{'enabled':True,'operations':['latest'],
                         'settings_revision':form['settings_revision']}}]})
        with patch.object(connectors, 'has_token', autospec=True, return_value=False), \
                patch.object(connectors, 'store_token', autospec=True) as store_token:
            review = cleanup.preview_conflicts(self.app, {'draft':saved['id'],'revision':saved['revision']}, 'session')
            job = self.apply(self.body(review))
            self.assertEqual(job['status'], 'succeeded', job)
            candidate = self.native.call_args.args[1]
            self.assertIn('status', candidate['connector_ids'])
            self.assertEqual(candidate['_connector_routes']['status'], dict(plugin.routes))
            with self.assertRaisesRegex(ValueError, 'connector-login status'):
                self.app.creation_review({'draft':saved['id'],'revision':saved['revision']}, 'session')
        store_token.assert_not_called()


class ImportedCreationConflicts(unittest.TestCase):
    setUp = archive_fixture.ArchiveCreation.setUp
    prepare = archive_fixture.ArchiveCreation.prepare

    def test_two_real_extractions_then_preview_apply_and_worker_keep_one_public_fingerprint(self):
        _, saved = self.prepare()
        with manager_creation.cleanup_draft(self.app, saved['id'], saved['revision']) as (first, one):
            first_path = first['profile']
            self.assertNotIn('factory-settings-', json.dumps(first['_reviewed_inputs']))
        with manager_creation.cleanup_draft(self.app, saved['id'], saved['revision']) as (second, two):
            self.assertNotEqual(first_path, second['profile'])
            self.assertEqual(one, two)
        conflicts = creation.ResourceConflicts('podman', None, (('retained-container','a'*64),), ())
        native = operations.Service.check_creation
        def check(service, draft, approved=None):
            self.assertTrue(Path(draft['profile']).is_dir())
            if approved is not None:
                self.assertEqual(approved, conflicts)
                return creation.ResourceConflicts('podman', None, (), ())
            return conflicts
        native.side_effect = check
        review = cleanup.preview_conflicts(self.app, {'draft':saved['id'],'revision':saved['revision']}, 'session')
        body = {'review':review['id'],'instance':review['instance'],'invocation':secrets.token_hex(16),
                'confirmation':review['name'],'acknowledgements':['containers']}
        def launch(store, job, fd):
            cleanup.execute(store.root, job['id'], os.dup(fd))
        with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=launch):
            job = cleanup.apply_conflicts(self.app, body, 'session')
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(self.app.store.get('drafts', saved['id']), saved)
        self.assertEqual(self.archive.read_bytes(), self.source_bytes)

    def test_import_connector_without_token_can_be_reviewed_for_cleanup_only(self):
        manifest = {'id':'status','version':1,'title':'Status','description':'Read status.',
                    'documentation':'Read service status.', 'operations':{'latest':'https://status.fixture.test/latest'}}
        plugin = connectors._parse(manifest, 'status')
        directory = self.state / 'connector-manifests'
        directory.mkdir()
        (directory / 'status.json').write_text(json.dumps(manifest))
        self.config.update(connector_ids=['status'], connector_operations={'status':['latest']})
        (self.state / 'config.json').write_text(json.dumps(self.config))
        self.archive = self.host / 'connector-settings.zip'
        settings_transfer.export(self.state, self.archive)
        self.source_bytes = self.archive.read_bytes()
        self.select = {**self.select,'source':str(self.archive)}
        metadata, saved = self.prepare()
        form = manager_creation_choices.flatten(metadata['controls'])['connector:status']
        saved = self.app.creation_draft({'id':saved['id'],'revision':saved['revision'],'values':saved['sections'][0]['values'],
            'sections':[*saved['sections'][1:],{'section':'connector:status','values':{'enabled':True,
                'operations':['latest'],'settings_revision':form['settings_revision']}}]})
        native = operations.Service.check_creation
        def check(service, draft, approved=None):
            self.assertIn('status', draft['connector_ids'])
            self.assertEqual(draft['_connector_routes']['status'], dict(plugin.routes))
            return creation.ResourceConflicts('podman', None, (), ())
        native.side_effect = check
        with patch.object(connectors, 'has_token', autospec=True, return_value=False), \
                patch.object(connectors, 'store_token', autospec=True) as store_token:
            with manager_creation.cleanup_draft(self.app, saved['id'], saved['revision']) as (draft, revision):
                self.assertIn('status', draft['connector_ids'])
            review = cleanup.preview_conflicts(self.app, {'draft':saved['id'],'revision':saved['revision']}, 'session')
            self.assertTrue(review['available'])
            with self.assertRaisesRegex(ValueError, 'connector-login status'):
                self.app.creation_review({'draft':saved['id'],'revision':saved['revision']}, 'session')
        store_token.assert_not_called()
        self.assertEqual(self.archive.read_bytes(), self.source_bytes)


class CleanupHTTP(manager_fixture.ManagerFixture, unittest.IsolatedAsyncioTestCase):
    asyncSetUp = manager_fixture.ManagerHTTP.asyncSetUp
    pair_browser = manager_fixture.ManagerHTTP.pair_browser

    async def test_actual_routes_bind_public_review_and_exact_retry_after_state_removal(self):
        name = 'unfinished-http'
        state = self.root / name
        state.mkdir()
        (state / creation.MARKER).write_text(secrets.token_hex(24))
        generation = cleanup.incomplete_instance(self.app.store, name)
        review_path = f'/api/sandboxes/{name}/incomplete-cleanup-review'
        self.assertEqual((await self.client.post(review_path, json={'instance':generation}, headers=self.headers)).status_code, 403)
        _, headers = await self.pair_browser()
        response = await self.client.post(review_path, json={'instance':generation}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        review = response.json()
        metadata = f'/api/creation/cleanup-reviews/{review["id"]}'
        self.assertEqual((await self.client.get(metadata)).status_code, 403)
        self.assertEqual((await self.client.get(metadata, headers=headers)).json(), review)
        body = {'review':review['id'],'instance':review['instance'],'invocation':secrets.token_hex(16),'confirmation':name}
        def launch(store, job, fd):
            cleanup.execute(store.root, job['id'], os.dup(fd))
        apply_path = f'/api/sandboxes/{name}/incomplete-cleanup-apply'
        with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=launch):
            applied = await self.client.post(apply_path, json=body, headers=headers)
        self.assertEqual(applied.status_code, 200, applied.text)
        self.assertEqual(applied.json()['status'], 'succeeded', applied.text)
        self.assertFalse(state.exists())
        self.assertEqual((await self.client.get(metadata, headers=headers)).json(), review)
        retried = await self.client.post(apply_path, json=body, headers=headers)
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()['id'], applied.json()['id'])
        self.assertEqual(len(self.app.store.list('jobs')), 1)


if __name__ == '__main__':
    unittest.main()

"""Public workstation forms, paired native saves, and one-shot manager admission."""
import json
import os
from pathlib import Path
import secrets
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_sandbox_factory import creation_defaults, manager_defaults as defaults, manager_jobs, manager_lifecycle
from ai_sandbox_factory import operation_locks, operations, registry, settings_catalog
from ai_sandbox_factory.manager_store import Store


class WorkstationDefaults(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        locks = self.root / 'locks'
        locks.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root/'config'), XDG_DATA_HOME=str(self.root/'data')))
        self.enterContext(patch.object(operation_locks, 'private_runtime_dir', return_value=locks))
        self.store = Store(self.root/'state')
        self.app = SimpleNamespace(store=self.store, _credential_review_key=secrets.token_bytes(32))
        self.secret = 'synthetic-brave-original'
        self.extra = 'synthetic-openai-original'
        self.web = {'enabled':True,'providers':{'brave':{},'openai':{'endpoint':'https://old.example/search'}}}
        operations.save_web_defaults(self.web, {'brave':self.secret,'openai':self.extra})
        operations.save_defaults({'skill_repo':'retain-legacy', 'model_providers':{'removed-plugin':{'opaque':'synthetic-hidden'}}})
        self.baseline = defaults.metadata(self.app)

    def row(self, section, **values):
        return {'section':section,'values':values}

    def draft(self, rows, providers=(), **changes):
        body = {'id':secrets.token_hex(16), 'revision':0, 'receipt':self.baseline['receipt'],
                'sections':rows, 'search_key_providers':list(providers), **changes}
        return defaults.save_draft(self.app, body)

    def reviewed(self, rows, keys=None):
        keys = keys or {}
        draft = self.draft(rows, keys)
        review = defaults.preview(self.app, {'draft':draft['id'],'revision':draft['revision'],'search_private':keys}, 'session')
        return {'review':review['id'], 'invocation':secrets.token_hex(16), 'search_private':keys}, review

    def complete(self, body, *, tamper=None):
        envelope = []
        def dispatch(store, job, fd, *, private_input):
            data = json.loads(private_input)
            envelope.append(data)
            if tamper:
                tamper(data)
            defaults.execute(store.root, job['id'], os.dup(fd), data)
        with patch.object(manager_lifecycle, 'launch', autospec=True, side_effect=dispatch) as launch:
            result = defaults.apply(self.app, body, 'session')
            self.assertEqual(launch.call_count, 1)
        return result, envelope[0]

    def absent(self, *private):
        files = [p for p in self.store.path.rglob('*.json') if p.is_file()]
        for path in files:
            for value in private:
                self.assertNotIn(value, path.read_text(), path.name)

    def test_receipt_bound_private_rotation_with_combined_draft_and_exact_retry(self):
        key = 'synthetic-new-openai'
        rows = [self.row('search-provider:openai', included=True,endpoint='https://new.example/search'),
                self.row('resources', memory='12g'), self.row('git-identity',enabled=True,name='Fixture',email='fixture@example.com')]
        body, review = self.reviewed(rows, {'openai':key})
        self.assertIn('https://new.example/search', json.dumps(review))
        self.assertNotIn(self.extra, json.dumps(review))
        with self.assertRaises(ValueError):
            defaults.apply(self.app, {**body,'search_private':{'openai':'different'}}, 'session')
        with self.assertRaises(ValueError):
            defaults.apply(self.app, {**body,'search_private':{}}, 'session')
        restarted = SimpleNamespace(store=self.store,_credential_review_key=secrets.token_bytes(32))
        with self.assertRaisesRegex(ValueError, 'restarted'):
            defaults.apply(restarted, body, 'session')
        self.assertFalse(self.store.list('jobs'))
        result, envelope = self.complete(body)
        self.assertEqual(result['status'],'succeeded',result)
        current = operations.load_defaults()
        self.assertEqual(current['memory'],'12g')
        self.assertEqual(current['skill_repo'],'retain-legacy')
        self.assertEqual(current['model_providers']['removed-plugin']['opaque'],'synthetic-hidden')
        self.assertEqual(current['options']['git_identity'],{'name':'Fixture','email':'fixture@example.com'})
        self.assertEqual(operations.default_search_keys(current['options']['web_access']), {'brave':self.secret,'openai':key})
        self.absent(key,self.secret,self.extra,'synthetic-hidden',envelope['verifier'])
        with patch.object(manager_lifecycle,'launch',autospec=True) as launch:
            retry = defaults.apply(restarted, {k:v for k,v in body.items() if k != 'search_private'}, 'new session')
            self.assertEqual(retry['id'], result['id'])
            launch.assert_not_called()

    def test_endpoint_move_drops_old_key_remove_and_mode_precede_native_save(self):
        body, _ = self.reviewed([self.row('search-provider:openai',endpoint='https://moved.example/search'),
                                 self.row('web-search',search_mode='brave')])
        result, _ = self.complete(body)
        self.assertEqual(result['status'],'succeeded',result)
        value = operations.load_defaults()['options']['web_access']
        self.assertEqual(value['mode'],'brave')
        self.assertFalse(value['providers']['openai']['has_key'])
        self.assertEqual(operations.default_search_keys(value),{'brave':self.secret})
        self.baseline = defaults.metadata(self.app)
        body, review = self.reviewed([self.row('web-search',enabled=False),self.row('search-provider:brave',included=False)])
        self.assertTrue(any(row['before'] == 'brave' and row['after'] == 'auto'
                            for group in review['groups'] for row in group['changes']))
        result, _ = self.complete(body)
        self.assertEqual(result['status'],'succeeded',result)
        self.assertEqual(operations.load_defaults()['options']['web_access']['mode'],'auto')
        self.assertEqual(json.loads(operations.search_keys_path().read_bytes()), {})

    def test_missing_and_wrong_endpoint_keys_have_current_status_in_forms_review_and_save(self):
        path = operations.search_keys_path()
        stored = json.loads(path.read_bytes())
        path.unlink()
        missing = defaults._forms(defaults.metadata(self.app)['controls'])['search-provider:brave']
        self.assertNotEqual(missing['status'], 'Key saved')
        self.assertNotIn('remove_key', [field['key'] for field in missing['fields']])
        stored['openai']['endpoint'] = 'https://other.example/search'
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
            json.dump(stored, stream)
        public = creation_defaults.snapshot(search_status=True)
        self.assertNotIn('keys', public)
        self.assertNotIn(self.secret, json.dumps(public))
        self.baseline = defaults.metadata(self.app)
        forms = defaults._forms(self.baseline['controls'])
        self.assertEqual(forms['search-provider:brave']['status'], 'Key saved')
        self.assertNotEqual(forms['search-provider:openai']['status'], 'Key saved')
        with self.assertRaisesRegex(ValueError, 'displayed public fields'):
            self.draft([self.row('search-provider:openai', remove_key=True)])
        replacement = 'synthetic-replacement'
        body, review = self.reviewed([self.row('search-provider:openai',
            settings_revision=forms['search-provider:openai']['settings_revision'])], {'openai':replacement})
        change = next(row for group in review['groups'] for row in group['changes'] if row['label'] == 'API key')
        self.assertEqual((change['before'], change['after']), ('Not saved', 'Save'))
        self.assertEqual(self.complete(body)[0]['status'], 'succeeded')
        self.assertEqual(operations.default_search_keys(operations.load_defaults()['options']['web_access']),
                         {'brave':self.secret, 'openai':replacement})
        self.absent(self.extra, self.secret, replacement)

    def test_review_uses_current_and_new_choice_labels_for_combined_provider_changes(self):
        plugin = self.root / 'embedding-fixture'
        plugin.mkdir()
        (plugin / 'adapter.mjs').write_text('export default () => ({models: []});\n')
        route = {'origin':'https://models.fixture.test', 'basePath':'/api', 'auth':{'type':'bearer'},
                 'operations':[{'method':'GET','path':'/api/v1/models'}],
                 'embeddingCatalogue':{'basePath':'/api/v1','path':'/api/v1/models','label':'Team embeddings'}}
        (plugin / 'provider.json').write_text(json.dumps({'name':'embedding-fixture','description':'Embedding plugin',
            'entry':'adapter.mjs','inference':route}))
        registry.add('provider','embedding-fixture',str(plugin))
        operations.save_web_defaults({'enabled':True,'mode':'brave','providers':{'brave':{}}}, {'brave':self.secret})
        self.baseline = defaults.metadata(self.app)
        body, review = self.reviewed([self.row('web-search', search_mode='openai'),
            self.row('search-provider:openai', included=True), self.row('search-provider:brave', included=False),
            self.row('model-provider:embedding-fixture', enabled=True),
            self.row('document-search', knowledge_embedding='endpoint', knowledge_embedding_provider='embedding-fixture',
                     knowledge_embedding_model='fixture')], {'openai':self.extra})
        changes = {row['label']: row for group in review['groups'] for row in group['changes']}
        labels = lambda row: {value: label for label, value in row['choices']}
        self.assertEqual(labels(changes['Search mode'])['brave'], 'Only Brave Search')
        self.assertEqual(labels(changes['Search mode'])['openai'], 'Only OpenAI')
        self.assertEqual(labels(changes['Embedding service'])['embedding-fixture'], 'Team embeddings')
        result, _ = self.complete(body)
        self.assertEqual(result['status'], 'succeeded', result.get('error'))

    def test_draft_and_key_baselines_reject_stale_review_without_overwriting(self):
        draft = self.draft([self.row('resources',memory='12g')])
        review = defaults.preview(self.app,{'draft':draft['id'],'revision':1},'session')
        self.draft([self.row('resources',memory='16g')], id=draft['id'],revision=1)
        with self.assertRaisesRegex(manager_jobs.ReviewRefused,'draft changed'):
            defaults.apply(self.app,{'review':review['id'],'invocation':secrets.token_hex(16)},'session')
        review = defaults.preview(self.app,{'draft':draft['id'],'revision':2},'session')
        operations.save_web_defaults(self.web, {'brave':'synthetic-external','openai':self.extra})
        with self.assertRaisesRegex(manager_jobs.ReviewRefused,'changed'):
            defaults.apply(self.app,{'review':review['id'],'invocation':secrets.token_hex(16)},'session')
        self.assertFalse(self.store.list('jobs'))
        self.assertEqual(self.store.get('drafts',draft['id'])['revision'],2)
        self.assertEqual(operations.load_defaults()['memory'],'8g')

    def test_host_change_before_first_autosave_keeps_the_original_draft_baseline(self):
        receipt = self.baseline['receipt']
        operations.save_defaults({'memory':'12g'})
        draft = self.draft([self.row('resources',memory='16g')])
        self.assertEqual(draft['sections'][0]['values']['receipt'], receipt)
        with self.assertRaisesRegex(ValueError, 'changed'):
            defaults.preview(self.app, {'draft':draft['id'], 'revision':draft['revision']}, 'session')
        self.assertEqual(operations.load_defaults()['memory'], '12g')
        self.assertEqual(self.store.get('drafts', draft['id']), draft)

    def test_passwords_and_private_routes_cannot_enter_drafts_or_public_metadata(self):
        for row in (self.row('editor',password_hash=self.secret),self.row('search-provider:openai',api_key=self.secret),
                    self.row('search-provider:openai',endpoint='https://name:secret@example.com'),
                    self.row('voice-input',voice_input_url='https://example.com/?token=secret'),
                    self.row('document-search',knowledge_embedding_url='https://name:secret@example.com'),
                    self.row('identity',model_providers={'private':self.secret})):
            with self.assertRaises(ValueError):
                self.draft([row])
        self.assertFalse(self.store.list('drafts'))
        self.assertNotIn('synthetic-hidden',json.dumps(self.baseline))
        self.assertNotIn(self.secret,json.dumps(self.baseline))
        with self.assertRaisesRegex(ValueError,'provider section'):
            self.draft([self.row('resources',memory='16g')], ['brave'])
        self.assertFalse(self.store.list('drafts'))

    def test_lost_worker_is_observed_uncertain_and_never_launched_twice(self):
        body, _ = self.reviewed([self.row('resources',memory='16g')])
        with patch.object(manager_lifecycle,'launch',autospec=True) as launch:
            admitted = defaults.apply(self.app,body,'session')
            self.assertEqual(admitted['status'],'admitted')
            job = self.store.get('jobs',admitted['id'])
            with manager_lifecycle.claim(self.store,job['id']):
                self.assertEqual(defaults.observe(self.store,job)['status'],'admitted')
            self.assertEqual(defaults.observe(self.store,job)['status'],'uncertain')
            self.assertEqual(defaults.apply(self.app,body,'session')['status'],'uncertain')
            self.assertEqual(launch.call_count,1)
        self.assertEqual(operations.load_defaults()['memory'],'8g')

    def test_worker_rechecks_private_input_and_surfaces_native_uncertainty(self):
        body, _ = self.reviewed([self.row('search-provider:brave',included=True)], {'brave':'synthetic-new'})
        job,_ = self.complete(body, tamper=lambda envelope: envelope['keys'].clear())
        self.assertEqual(job['status'],'failed')
        self.assertEqual(operations.default_search_keys(operations.load_defaults()['options']['web_access'])['brave'],self.secret)
        body, _ = self.reviewed([self.row('identity',workspace_parent='/projects')])
        with patch.object(creation_defaults,'save',autospec=True,side_effect=creation_defaults.DefaultsUncertain('fixture','sync failed')):
            job,_ = self.complete(body)
        self.assertEqual(job['status'],'uncertain')

    def test_plugin_edit_preserves_unedited_private_fields_and_public_category_order(self):
        plugin = self.root / 'plugin'
        plugin.mkdir()
        (plugin/'adapter.mjs').write_text('export default () => ({models: []});\n')
        (plugin/'provider.json').write_text(json.dumps({'name':'fixture','entry':'adapter.mjs','description':'Fixture models',
            'settings':{'endpoint':{'type':'text','network':True,'default':'https://old.example/v1'},
                        'legacy':{'type':'text'}, 'key':{'type':'secret'}}}))
        registry.add('provider','fixture',str(plugin))
        operations.save_defaults({'model_providers':{'fixture':{'key':'synthetic-private-plugin',
            'legacy':{'other':'synthetic-private-legacy'}, 'endpoint':'https://old.example/v1'},
            'removed-plugin':{'unknown':'synthetic-hidden'}}})
        self.baseline = defaults.metadata(self.app)
        self.assertNotIn('synthetic-private-plugin',json.dumps(self.baseline))
        self.assertNotIn('synthetic-private-legacy',json.dumps(self.baseline))
        self.assertNotIn('synthetic-hidden',json.dumps(self.baseline))
        ids = [row['id'] for row in self.baseline['categories']]
        self.assertEqual(ids,['identity',*[key for key in settings_catalog.CATEGORIES if key in ids]])
        form = defaults._forms(self.baseline['controls'])['model-provider:fixture']
        self.assertEqual({f['key'] for f in form['fields']},{'enabled','setting:endpoint','setting:legacy'})
        body,_ = self.reviewed([self.row('model-provider:fixture',settings_revision=form['settings_revision'],
            **{'setting:endpoint':'https://new.example/v1'})])
        result,_ = self.complete(body)
        self.assertEqual(result['status'],'succeeded',result)
        self.assertEqual(operations.load_defaults()['model_providers'], {'fixture':{'endpoint':'https://new.example/v1',
            'key':'synthetic-private-plugin','legacy':{'other':'synthetic-private-legacy'}},
            'removed-plugin':{'unknown':'synthetic-hidden'}})
        self.absent('synthetic-private-plugin','synthetic-private-legacy','synthetic-hidden',self.secret,self.extra)
        options = operations.load_defaults()['options']
        operations.save_defaults({'options':{**options, 'knowledge_embedding':'endpoint',
            'knowledge_embedding_provider':'fixture', 'knowledge_embedding_url':'https://embed.example/v1',
            'knowledge_embedding_model':'example'}})
        self.baseline = defaults.metadata(self.app)
        removal = self.row('model-provider:fixture',enabled=False)
        with self.assertRaisesRegex(ValueError,'embedding provider'):
            self.reviewed([removal])
        body,_ = self.reviewed([self.row('document-search',knowledge_embedding='off'), removal])
        result,_ = self.complete(body)
        self.assertEqual(result['status'],'succeeded',result)
        self.assertNotIn('fixture',operations.load_defaults()['model_providers'])

    def test_compiled_editor_options_resources_and_privacy_use_native_fields(self):
        before_keys = operations.search_keys_path().read_bytes()
        rows = [self.row('resources',memory='',image_source='auto'), self.row('editor',mode='pi',open_editor=False),
                self.row('communications',slack=True), self.row('features',subagents=True,goals=True),
                self.row('approvals',approval='manual',inner_sandbox=False), self.row('identity',workspace_parent='/projects'),
                self.row('voice-input',voice_input=True,voice_input_source='local',voice_input_port='8300',voice_input_model='demo'),
                self.row('document-search',knowledge_embedding='endpoint',knowledge_embedding_provider='@custom',
                         knowledge_embedding_model='embeddings',knowledge_embedding_url='https://embed.example/v1')]
        # Take advertised select values directly from the receiving owner.
        resources = defaults._forms(self.baseline['controls'])['resources']['fields']
        rows[0]['values']['image_source'] = next(f for f in resources if f['key']=='image_source')['choices'][0][1]
        body,_ = self.reviewed(rows)
        result,_ = self.complete(body)
        self.assertEqual(result['status'],'succeeded',result)
        saved = operations.load_defaults()
        self.assertIsNone(saved['memory'])
        self.assertFalse(saved['open_editor'])
        self.assertEqual(saved['editor']['mode'],'pi')
        self.assertTrue(saved['subagents'])
        self.assertTrue(saved['options']['goals'])
        self.assertEqual(saved['options']['communications'],{'slack':True})
        self.assertEqual(saved['options']['voice_input_port'],'8300')
        self.assertEqual(saved['options']['knowledge_embedding_model'],'embeddings')
        self.assertEqual(operations.search_keys_path().read_bytes(), before_keys)

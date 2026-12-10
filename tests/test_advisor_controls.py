"""Advisor form contracts use the native settings and provider configuration owners."""
import json
import secrets
import unittest
from unittest.mock import patch

from ai_sandbox_factory import advisor_controls, sandbox, sandbox_advisors, settings_batch, settings_controls
from ai_sandbox_factory.sandbox_options import write_json
import test_manager as fixture


class Advisors(unittest.TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)

    def form(self,values):
        return {'section':'advisors','values':{'settings_revision':advisor_controls.revision(self.app.service.config('example').get('advisors') or {}),**values}}

    def test_actual_host_descriptor_is_pi_only_and_has_one_mapped_category(self):
        settings=self.app.settings('example')
        matches=[row for row in settings['controls'] if row['id']=='advisors']
        self.assertEqual(len(matches),1)
        self.assertEqual(matches[0]['category'],'advisors')
        self.assertNotIn('advisors',[row['id'] for row in settings_controls.describe(self.config,self.state)])
        self.assertIsNone(advisor_controls.describe({**self.config,'primary_agent':'codex'}))
        with self.assertRaisesRegex(ValueError,'only for Pi'):
            advisor_controls.prepare({**self.config,'primary_agent':'codex'},{})

    def test_serialized_combined_candidate_reaches_native_provider_config_without_reordering_default(self):
        before={'providers':['agy','codex'],'agy_model':'gemini-fixture','agy_effort':'high','max_calls':4}
        write_json(self.state/'config.json',{**self.config,'advisors':before})
        forms=[self.form({'max_calls':'7','claude_model':'claude-fixture','claude_effort':'high'}),
               {'section':'resources','values':{'memory':'12g'}}]
        safe=self.app.safe_sections(self.app.service.config('example'),self.state,forms)
        plan=settings_batch.prepare_forms(self.app.service,'example',safe)
        final=json.loads(json.dumps(plan))
        received=[]
        def apply(config,state,changes,*,apply_gate=None):
            result=sandbox_advisors.validate(changes['advisors'])
            received.append(sandbox_advisors.provider_config(result))
            write_json(state/'config.json',{**config,**changes})
        with patch.object(sandbox,'apply_settings',autospec=True,side_effect=apply):
            result=settings_batch.execute(self.state,final,final['revision'],secrets.token_hex(16),0)
        self.assertEqual(result['status'],'succeeded')
        self.assertEqual([(step['id'],step['status']) for step in result['steps']],[('configuration','completed')])
        self.assertEqual(received[0]['provider'],'agy')
        self.assertEqual(received[0]['maxCallsPerSession'],7)
        self.assertEqual(received[0]['providers']['agy']['models']['default']['effort'],'high')
        current=self.app.service.config('example')
        self.assertEqual(current['memory'],'12g')
        self.assertEqual(current['advisors']['providers'],['agy','codex'])
        self.assertEqual(current['advisors']['claude_model'],'claude-fixture')

    def test_membership_changes_keep_prior_default_if_enabled_and_review_disabled_state(self):
        config={**self.config,'advisors':{'providers':['agy','codex'],'agy_effort':'high'}}
        descriptor=advisor_controls.describe(config)
        value={'settings_revision':descriptor['settings_revision'],'providers':['codex','claude','agy']}
        plan=advisor_controls.prepare(config,value)
        self.assertEqual(plan['changes']['advisors']['providers'],['agy','codex','claude'])
        disabled=advisor_controls.prepare(config,{**value,'providers':[]})
        self.assertEqual(disabled['changes']['advisors']['providers'],[])
        self.assertFalse(sandbox_advisors.enabled({'advisors':disabled['changes']['advisors']}))
        self.assertEqual(disabled['summary'][0]['after'],'Off')
        self.assertEqual(disabled['changes']['advisors']['agy_effort'],'high')
        fallback=advisor_controls.prepare(config,{**value,'providers':['claude','codex']})
        self.assertEqual(fallback['changes']['advisors']['providers'],['codex','claude'])
        self.assertEqual(sandbox_advisors.provider_config(fallback['changes']['advisors'])['provider'],'codex')
        limited={**config,'advisors':{**config['advisors'],'max_calls':4}}
        cleared=advisor_controls.prepare(limited,{'settings_revision':advisor_controls.describe(limited)['settings_revision'],'max_calls':''})
        self.assertIsNone(cleared['changes']['advisors']['max_calls'])
        self.assertEqual(cleared['summary'],[{'label':'Advisor calls per chat','type':'text','before':'4','after':'No limit'}])

    def test_stale_or_invalid_preferences_preserve_existing_configuration(self):
        original=(self.state/'config.json').read_bytes()
        values=self.form({})['values']
        for extra in ({'max_calls':'zero'},{'max_calls':'-1'},{'claude_model':'model with spaces'},
                      {'claude_effort':'unknown'},{'providers':['codex','codex']},{'api_key':'synthetic-private'},
                      {'settings_revision':'old'},{'extra_hosts':'not a host rule'}):
            with self.subTest(extra=extra),self.assertRaises(ValueError):
                advisor_controls.prepare(self.config,{**values,**extra})
        self.assertEqual((self.state/'config.json').read_bytes(),original)
        self.assertEqual(self.app.store.list('jobs'),[])
        prepared=advisor_controls.prepare(self.config,{**values,'max_calls':'','claude_model':''})
        self.assertEqual(prepared['changes'],{})
        self.assertEqual(prepared['summary'],[])

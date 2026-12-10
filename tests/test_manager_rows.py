"""Connector rows preserve incomplete public drafts and use native final validation."""
import copy
import json
import secrets
import unittest
from unittest.mock import patch

from ai_sandbox_factory import manager_rows, sandbox_ssh, settings_batch
import test_manager as fixture


class ConnectorRows(unittest.TestCase):
    def setUp(self):
        fixture.ManagerFixture.setUp(self)

    def descriptor(self,key):
        parent=next(row for row in self.app.settings('example')['controls'] if row['id']=='connectors')
        return next(row for row in parent['children'] if row['id']==key)

    def save(self,key,values):
        return self.app.save_draft('example',{'id':secrets.token_hex(16),'instance':self.generation(), 'revision':0,
            'sections':[{'section':key,'values':values}]})

    generation=fixture.ManagerFixture.generation

    def test_all_three_finite_row_forms_keep_incomplete_public_values(self):
        for key,field,rows in [('connector:ssh','hosts',[{'alias':'build','hostname':'','user':'','port':''}]),
                               ('connector:ssh','repositories',[{'url':'https://github.com/org','forge':'github','mode':'read','branch_prefix':'','issues':False}]),
                               ('connector:aws','grants',[{'action':'ec2:','resource':''}])]:
            with self.subTest(key=key,field=field):
                values={field:rows}
                if key == 'connector:aws':
                    values.update(access_profile='custom',profile='research',role='arn:aws:iam::123456789012:role/Sandbox',region='eu-west-1')
                saved=self.save(key,values)
                self.assertEqual(saved['sections'][0]['values'][field],rows)
                with self.assertRaises(ValueError):
                    self.app.preview('example',{'instance':self.generation(),'sections':saved['sections']},'session')
                self.assertEqual(self.app.draft(saved['id']),saved)

    def test_draft_rejects_private_fields_and_url_credentials_without_persisting_them(self):
        for row in ({'url':'https://u:synthetic-password@github.com/org/repo'},
                    {'url':'https://user:synthetic-password'},
                    {'url':'https:/user:synthetic-password@host/project'},
                    {'url':' https:/user:synthetic-password@host/project'},
                    {'url':'htt\nps:/user:synthetic-password@host/project'},
                    {'url':'u:synthetic-password@github.com/org/repo'},
                    {'url':'https://gitlab.com/org/repo?token=synthetic-password'},
                    {'url':'https://github.com/org/repo#synthetic-password'},
                    {'url':'https://[::1/org/repo'},
                    {'url':'https://github.com/org/repo','token':'synthetic-password'}):
            with self.subTest(row=row),self.assertRaises(ValueError):
                self.save('connector:ssh',{'repositories':[row]})
        for port in (True,{},float('nan')):
            with self.subTest(port=port),self.assertRaises(ValueError):
                self.save('connector:ssh',{'hosts':[{'port':port}]})
        for value in ({},['bad']):
            with self.subTest(value=value),self.assertRaises(ValueError):
                self.save('connector:ssh',{'hosts':value})
        with self.assertRaisesRegex(ValueError,'private field'):
            self.save('resources',{'hosts':[]})
        self.assertEqual(self.app.store.list('drafts'),[])
        self.assertNotIn('synthetic-password',json.dumps(self.app.store.list('reviews')))
        field={'key':'grants','label':'Permissions','type':'rows','columns':[{'key':'token','label':'Token','type':'text','secret':True}]}
        with self.assertRaisesRegex(ValueError,'public text'):
            manager_rows.draft('connector:aws',field,[{'token':'synthetic-password'}])
        field['columns'][0].pop('secret')
        field['columns'][0]['private']=True
        with self.assertRaisesRegex(ValueError,'public text'):
            manager_rows.draft('connector:aws',field,[{'token':'synthetic-password'}])
        self.assertFalse(manager_rows.supported('unrelated',field))

    def test_incomplete_project_path_and_numeric_service_port_remain_public_drafts(self):
        for url in ('https://github.com/org','https://git.example.test:8443/org/project','https://git.example.test/org/project@version'):
            saved=self.save('connector:ssh',{'repositories':[{'url':url,'forge':'gitlab'}]})
            self.assertEqual(saved['sections'][0]['values']['repositories'][0]['url'],url)

    def test_saved_rows_use_native_grant_compiler_and_preserve_unchanged_pinned_host_keys(self):
        from ai_sandbox_factory.sandbox_options import write_json
        config=copy.deepcopy(self.config)
        host={'alias':'build','user':'developer','hostname':'build.example.test','port':22,'host_keys':['ssh-ed25519 AAAA']}
        config['ssh']={'hosts':[host]}
        write_json(self.state/'config.json',config)
        ssh=self.descriptor('connector:ssh')
        values={'hosts':[{key:value for key,value in host.items() if key!='host_keys'}],
            'git_enabled':True,'git_name':'Example Author','git_email':'author@example.test',
            'repositories':[{'url':'https://github.com/example/repo','forge':'github','mode':'read','branch_prefix':'ai-','issues':True}],
            'settings_revision':ssh['settings_revision']}
        saved=self.save('connector:ssh',values)
        with patch.object(sandbox_ssh,'trusted_keys',side_effect=AssertionError('Unchanged key was reread')):
            plan=settings_batch.prepare_forms(self.app.service,'example',saved['sections'])
        self.assertNotIn('ssh',plan['changes'])
        self.assertEqual(plan['changes']['options']['git_identity']['name'],'Example Author')
        self.assertFalse(plan['changes']['repositories'][0]['issues'])
        self.assertTrue(self.app.draft(saved['id'])['sections'][0]['values']['repositories'][0]['issues'])

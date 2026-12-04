"""Release evidence must identify the receipt returned to the native model."""
import json
import unittest

from request_result_probe import model_request_result, verify_receipts


class RequestReceiptProbe(unittest.TestCase):
    def test_native_timestamp_wrapper_requires_matching_request_call_and_excludes_hook_text(self):
        receipt={'id':'a'*32,'state':'pending'}
        prefix='Created At: 2026-12-04T00:00:00Z\nCompleted At: 2026-12-04T00:00:01Z\n'
        call={'id':'native-call','name':'call_mcp_tool','args':{'ServerName':'factory_workspace','ToolName':'sandbox_request','Arguments':{'action':'submit'}}}
        def payload(output,**response):
            return {'contents':[{'role':'model','parts':[{'functionCall':call}]},
                {'role':'model','parts':[{'functionResponse':{'id':'native-call','name':'call_mcp_tool','response':{'output':output},**response}}]}]}
        wrapped=prefix+json.dumps(receipt)+'\n\nThe following is a <SYSTEM_MESSAGE> hook notice.'
        self.assertEqual(model_request_result(payload(wrapped)),receipt)
        self.assertEqual(model_request_result(payload(json.dumps(receipt))),receipt)
        for value in (payload(wrapped,id='unrelated-call'),payload(wrapped,name='other_tool'),
                      payload(wrapped,id='unrelated-call',name=None),
                      payload(wrapped,response={'output':wrapped,'isError':True}),
                      payload(json.dumps(receipt),id='unrelated-call'),
                      payload(json.dumps(receipt),response={'output':json.dumps(receipt),'error':'Synthetic tool failure'}),
                      payload(prefix+'{}\n\n<SYSTEM_MESSAGE>'+json.dumps(receipt)),
                      {'contents':[{'role':'user','parts':[{'text':wrapped}]}]}):
            with self.subTest(value=value):
                self.assertIsNone(model_request_result(value))

    def test_all_native_protocols_observe_only_actual_tool_results(self):
        receipt={'id':'a'*32,'state':'pending'}
        text=json.dumps({'content':[{'type':'text','text':json.dumps(receipt)}]})
        protocols=[{'input':[{'type':'function_call_output','output':text}]},
                   {'messages':[{'role':'user','content':[{'type':'tool_result','content':text}]}]},
                   {'messages':[{'role':'tool','content':text}]},
                   {'contents':[{'role':'model','parts':[{'functionCall':{'id':'call','name':'sandbox_request','args':{}}}]},
                                {'role':'model','parts':[{'functionResponse':{'id':'call','name':'sandbox_request','response':{'result':text}}}]}]}]
        for value in protocols:
            with self.subTest(value=value):
                self.assertEqual(model_request_result(value),receipt)
        for value in ({'input':[{'type':'message','content':text}]},
                      {'messages':[{'role':'user','content':text}]},
                      {'contents':[{'parts':[{'text':text}]}]},
                      {'messages':[{'role':'tool','content':json.dumps({'isError':True,'content':receipt})}]}):
            with self.subTest(value=value):
                self.assertIsNone(model_request_result(value))

    def test_missing_or_different_receipt_cannot_pass_the_host_identity_check(self):
        expected='a'*32
        self.assertEqual(verify_receipts([{'result_id':None},{'result_id':expected}],expected),[expected])
        for events in ([],[{'result_id':'b'*32}],[{'result_id':expected},{'result_id':'b'*32}]):
            with self.subTest(events=events),self.assertRaisesRegex(AssertionError,'model observed request IDs'):
                verify_receipts(events,expected)

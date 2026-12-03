"""Release evidence must identify the receipt returned to the native model."""
import json
import unittest

from request_result_probe import model_request_result, verify_receipts


class RequestReceiptProbe(unittest.TestCase):
    def test_all_native_protocols_observe_only_actual_tool_results(self):
        receipt={'id':'a'*32,'state':'pending'}
        text=json.dumps({'content':[{'type':'text','text':json.dumps(receipt)}]})
        protocols=[{'input':[{'type':'function_call_output','output':text}]},
                   {'messages':[{'role':'user','content':[{'type':'tool_result','content':text}]}]},
                   {'messages':[{'role':'tool','content':text}]},
                   {'contents':[{'role':'user','parts':[{'functionResponse':{'response':{'result':text}}}]}]}]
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

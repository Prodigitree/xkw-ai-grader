"""Request-contract tests: DeepSeek flash must explicitly be non-thinking."""
import json
import unittest
from unittest.mock import patch

from grading import grade_text, deepseek_nonthinking_options
from summary_engine import _completion
from vision_ocr import vision_ocr
from vision_grading import grade_image
from PIL import Image
from api_profiles import validate_output_mode, require_role


class FakeReply:
    def __init__(self, content):
        self.content = content
    def raise_for_status(self):
        pass
    def json(self):
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': self.content}}]}


class FastModeTests(unittest.TestCase):
    def test_options_provider_specific(self):
        self.assertEqual(deepseek_nonthinking_options('https://api.deepseek.com', 'deepseek-flash'),
                         {'thinking': {'type': 'disabled'}})
        self.assertEqual(deepseek_nonthinking_options('https://api.openai.com', 'gpt-x'), {})

    def test_main_grading_has_non_thinking_switch_and_short_output(self):
        q = {'prompt': '测试题', 'rubric': '有效回答给分', 'max_score': 6, 'type': '阅读理解'}
        with patch('grading.requests.post', return_value=FakeReply('{"score":3,"reason":"有效","needs_review":false,"review_reason":"none","input_status":"answer","points":[{"criterion":"有效回答","evidence":"回答","awarded":3,"maximum":6}]}')) as post:
            output = grade_text('回答', q, 'fakekey', 'deepseek-flash', 'https://api.deepseek.com')
        payload = post.call_args.kwargs['json']
        self.assertEqual(output['score'], 3)
        self.assertEqual(payload['thinking'], {'type': 'disabled'})
        self.assertEqual(payload['temperature'],0)
        self.assertEqual(payload['model'], 'deepseek-flash')
        self.assertEqual(payload['max_tokens'], 1600)

    def test_summary_calls_are_non_thinking(self):
        with patch('summary_engine.requests.post', return_value=FakeReply('{"themes":[]}')) as post:
            output = _completion('fakekey', 'https://api.deepseek.com', 'deepseek-flash',
                                 [{'role': 'user', 'content': '测试'}], limit=200)
        self.assertEqual(output, {'themes': []})
        self.assertEqual(post.call_args.kwargs['json']['thinking'], {'type': 'disabled'})
        self.assertEqual(post.call_args.kwargs['json']['max_tokens'], 200)

    def test_ocr_and_joint_grading_send_zero_temperature(self):
        image=Image.new('RGB',(100,80))
        with patch('vision_ocr.requests.post',return_value=FakeReply('{"text":"回答","uncertain":false}')) as post:
            vision_ocr(image,'fake','deepseek-flash','https://api.deepseek.com')
        self.assertEqual(post.call_args.kwargs['json']['temperature'],0)
        raw={'ocr_text':'回答','score':2,'reason':'有效','needs_review':False,'review_reason':'none',
             'input_status':'answer','points':[{'criterion':'内容','evidence':'回答','awarded':2,'maximum':6}]}
        q={'prompt':'题干','rubric':'内容给分','max_score':6,'type':'阅读理解'}
        with patch('model_transport.requests.post',return_value=FakeReply(json.dumps(raw))) as post:
            grade_image(image,q,'fake','deepseek-flash','https://api.deepseek.com')
        self.assertEqual(post.call_args.kwargs['json']['temperature'],0)
        self.assertEqual(post.call_args.kwargs['json']['thinking'],{'type':'disabled'})

    def test_repair_keeps_zero_temperature(self):
        valid={'score':2,'reason':'有效','needs_review':False,'review_reason':'none','input_status':'answer',
               'points':[{'criterion':'内容','evidence':'回答','awarded':2,'maximum':6}]}
        with patch('model_transport.requests.post',side_effect=[FakeReply('{}'),FakeReply(json.dumps(valid))]) as post:
            grade_text('回答',{'prompt':'题干','rubric':'内容给分','max_score':6},'fake')
        self.assertEqual(post.call_count,2)
        self.assertTrue(all(call.kwargs['json']['temperature']==0 for call in post.call_args_list))

    def test_official_deepseek_schema_rejected_before_network(self):
        with self.assertRaisesRegex(ValueError,'DeepSeek 官方'):
            validate_output_mode('https://api.deepseek.com/v1','json_schema')
        self.assertEqual(validate_output_mode('https://example.invalid','json_schema'),'json_schema')
        p={'provider':'deepseek','base_url':'https://api.deepseek.com','model':'deepseek-flash','output_mode':'json_schema'}
        with self.assertRaises(ValueError):require_role(p,'grading')
        with patch('model_transport.requests.post') as post:
            with self.assertRaises(ValueError):
                grade_text('回答',{'prompt':'题干','rubric':'标准','max_score':6},'fake',response_mode='json_schema')
        post.assert_not_called()

if __name__ == '__main__':
    unittest.main()

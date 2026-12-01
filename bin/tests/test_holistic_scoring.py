"""Focused regression checks, with no network or production database writes."""
import copy
import json
import unittest
from unittest.mock import patch
from PIL import Image
from grading import validate_grading_result,grade_text,system_for
from vision_grading import grade_image
from holistic_scoring import uses_holistic_contract
from contracts import render_grade,output_format


Q={'type':'阅读理解','max_score':6,'prompt':'分析表达效果',
   'rubric':'先识别有效内容，再综合确定分档，不机械按点相加。\n'
            '未使用序号分点者最高3分；仅罗列手法、没有有效分析者最高2分。\n'
            '有针对本题的文字作答，最低1分；空白或完全无关给0分。'}
TEXT='①动作描写表现母亲劳累。②对话表现母亲对土地的牵挂。'


def raw(band=4,shift=0):
    return {'content_band':band,'overall_shift':shift,'overall_reason':'组织混乱影响理解' if shift else '',
            'valid_content':['动作描写呈现劳动艰辛','对话表现土地牵挂'] if band else [],
            'main_weakness':'第三个角度不足','answer_relevance':'related','only_lists_methods':False,
            'needs_review':False,'review_reason':'none','review_detail':'','input_status':'answer'}


class Reply:
    def __init__(self,data):self.data=data
    def raise_for_status(self):pass
    def json(self):return {'choices':[{'finish_reason':'stop','message':{'content':json.dumps(self.data)}}]}


class HolisticTests(unittest.TestCase):
    def test_new_rubric_selects_whole_answer_protocol(self):
        self.assertTrue(uses_holistic_contract(Q))
        system=system_for(Q)
        self.assertNotIn('score必须等于sum',system)
        self.assertIn('内容参照',system)
        schema=output_format('json_schema',holistic=True)['json_schema']['schema']
        self.assertIn('content_band',schema['properties'])
        self.assertNotIn('points',schema['properties'])

    def test_four_to_three_is_legitimate_adjacent_holistic_adjustment(self):
        result=validate_grading_result(raw(4,-1),Q,TEXT)
        self.assertEqual(result['score'],3)
        self.assertEqual(result['points'],[])
        self.assertIn('内容参照档：4分',render_grade(result))
        self.assertIn('整体判断',result['reason'])
        self.assertNotIn('原始得分合计',render_grade(result))

    def test_related_wrong_answer_gets_one_not_zero(self):
        self.assertEqual(validate_grading_result(raw(0),Q,'作者用了错误手法')['score'],1)
        result=validate_grading_result(raw(4),Q,TEXT)
        self.assertEqual(result['score'],4)
        self.assertFalse(any(a['amount']>0 for a in result['adjustments']))

    def test_unrelated_and_blank_remain_zero(self):
        r=raw(0);r['answer_relevance']='unrelated'
        self.assertEqual(validate_grading_result(r,Q,'完全无关的作答')['score'],0)
        r['input_status']='blank'
        self.assertEqual(validate_grading_result(r,Q,'')['score'],0)

    def test_capture_errors_and_unknown_grade_never_become_courtesy_point(self):
        r=raw(0);r['input_status']='invalid_capture'
        with self.assertRaises(RuntimeError):validate_grading_result(r,Q,'')
        r=raw(None);r.update(needs_review=True,review_reason='key_illegible',review_detail='关键句无法辨认，影响分档')
        self.assertIsNone(validate_grading_result(r,Q,'[不清]')['score'])
        with self.assertRaises(ValueError):validate_grading_result(raw(0),Q,'')
        with self.assertRaises(ValueError):validate_grading_result(raw(0),Q,'8.（6分）')

    def test_numbering_and_method_caps_are_local(self):
        self.assertEqual(validate_grading_result(raw(5),Q,'8.（6分）动作描写表现劳累')['score'],3)
        self.assertEqual(validate_grading_result(raw(5),Q,TEXT)['score'],5)
        r=raw(4);r['only_lists_methods']=True
        self.assertEqual(validate_grading_result(r,Q,'①动作描写②比喻')['score'],2)

    def test_no_arbitrary_cross_band_adjustment_or_unsupported_content(self):
        r=raw(4);r['overall_shift']=-2
        with self.assertRaises(ValueError):validate_grading_result(r,Q,TEXT)
        r=raw(4,-1);r['overall_reason']=''
        with self.assertRaises(ValueError):validate_grading_result(r,Q,TEXT)
        r=raw(5);r['valid_content']=[]
        with self.assertRaises(ValueError):validate_grading_result(r,Q,TEXT)

    def test_full_score_is_possible_without_all_reference_angles(self):
        self.assertEqual(validate_grading_result(raw(6),Q,TEXT)['score'],6)

    def test_text_image_and_repair_share_holistic_contract(self):
        r=raw(4,-1)
        with patch('model_transport.requests.post',return_value=Reply(r)) as post:
            self.assertEqual(grade_text(TEXT,Q,'fake')['score'],3)
        body=post.call_args.kwargs['json']
        self.assertEqual(body['temperature'],0)
        self.assertIn('content_band',body['messages'][0]['content'])
        with patch('model_transport.requests.post',return_value=Reply({**r,'ocr_text':TEXT})):
            result=grade_image(Image.new('RGB',(100,80)),Q,'fake','deepseek-flash','https://api.deepseek.com')
        self.assertEqual(result['score'],3)
        self.assertIn('_holistic_assessment',result)
        bad=copy.deepcopy(r);bad['overall_shift']=-2
        with patch('model_transport.requests.post',side_effect=[Reply(bad),Reply(r)]) as post:
            self.assertEqual(grade_text(TEXT,Q,'fake')['score'],3)
        repair=post.call_args.kwargs['json']['messages'][-1]['content']
        self.assertIn('整体分档协议',repair)
        self.assertNotIn('最终score=',repair)


if __name__=='__main__':unittest.main()

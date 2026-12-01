"""Small regression set for actual rubric failures; all API calls are mocked."""
import copy
import json
import unittest
import tempfile
import threading
import queue
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from PIL import Image

from grading import grade_text, validate_grading_result, EvidenceValidationError
from contracts import PROTOCOL, render_grade, schema_instruction
from reading_scoring import uses_angle_contract
from vision_grading import grade_image
from model_transport import ModelValidationError


RUBRIC = '''每个独立角度最高2分：表达特点正确1分，结合文本准确分析效果1分。
仅罗列手法、没有有效效果分析，总分最高2分。
6分：三个独立完整角度，分析准确。
照顾分最多1分，不额外叠加。不因未使用序号单独扣分。'''
QUESTION = {'type': '阅读理解', 'prompt': '如何表达诚挚动人的效果？', 'max_score': 6, 'rubric': RUBRIC}


def angle(index, feature=1, analysis=1, duplicate=None):
    return {'criterion': f'角度{index}', 'evidence': f'证据{index}', 'feature_score': feature,
            'analysis_score': analysis, 'analysis': f'结合文本说明效果{index}', 'duplicate_of': duplicate}


def assessment(angles, eligible=False):
    return {'reason': '按有效独立角度给分', 'needs_review': False, 'review_reason': 'none',
            'input_status': 'answer', 'angles': angles,
            'full_score_check': {'eligible': eligible, 'reason': '按完整独立角度数量核对',
                                 'rule_quote': '', 'evidence': ''},
            'overall_deduction': {'amount': 0, 'rule_quote': '', 'reason': ''},
            'courtesy_evidence': '', 'courtesy_reason': ''}


TEXT = '①证据1。②证据2。③证据3。④证据4。⑤证据5。⑥证据6。'


def validate(raw, question=QUESTION, text=TEXT):
    return validate_grading_result(raw, question, text)


def reply(raw):
    result = Mock()
    result.json.return_value = {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(raw)}}]}
    return result


class ReadingScoringTests(unittest.TestCase):
    def test_only_explicit_matching_rubric_uses_new_contract(self):
        self.assertTrue(uses_angle_contract(QUESTION))
        self.assertFalse(uses_angle_contract({**QUESTION, 'type': '病句修改'}))
        self.assertFalse(uses_angle_contract({**QUESTION, 'rubric': '按内容给分'}))
        self.assertEqual(PROTOCOL, 'grade-v050-6-holistic')

    def test_three_full_angles_and_extra_partial_cap_at_six(self):
        result = validate(assessment([angle(1), angle(2), angle(3), angle(4, 1, 0)], True))
        self.assertEqual(result['score'], 6)
        self.assertEqual(sum(p['awarded'] for p in result['points']), 7)
        self.assertEqual(sum(a['amount'] for a in result['adjustments']), -1)
        self.assertIn('封顶', result['adjustments'][0]['reason'])

    def test_partial_angles_cannot_accumulate_to_full_marks(self):
        result = validate(assessment([angle(1), angle(2), angle(3, 1, 0), angle(4, 0, 1)]))
        self.assertEqual(result['score'], 5)
        self.assertEqual(result['_reading_assessment']['complete_angles'], 2)
        self.assertIn('完整角度不足三个', result['adjustments'][0]['reason'])

    def test_holistic_deduction_keeps_individual_points_and_needs_basis(self):
        raw=assessment([angle(1), angle(2), angle(3)], False)
        with self.assertRaisesRegex(ValueError, '具体的满分质量要求'):
            validate(raw)
        raw['full_score_check'].update(reason='第三处的效果阐释过于概括，整份分析未达到准确充分要求',
                                       rule_quote='6分：三个独立完整角度，分析准确。', evidence='证据3')
        result=validate(raw)
        self.assertEqual(result['score'],5)
        self.assertEqual([p['awarded'] for p in result['points']],[2,2,2])
        self.assertIn('整体未达满分',result['adjustments'][0]['reason'])
        raw['full_score_check']['evidence']='不存在的原文'
        # An inexact overall-deduction quote no longer discards the grade.
        noted=validate(raw)
        self.assertEqual(noted['score'],5)

    def test_full_score_requires_three_complete_angles(self):
        with self.assertRaisesRegex(ValueError, '满分判断与分项冲突'):
            validate(assessment([angle(1), angle(2)], True))

    def test_repeated_labour_detail_does_not_add_points(self):
        raw = assessment([angle(1), angle(2), angle(3, duplicate=1)])
        result = validate(raw)
        self.assertEqual(result['score'], 4)
        self.assertEqual(result['points'][2]['awarded'], 0)
        self.assertIn('重复第1项', render_grade(result))
        self.assertIn('特点1＋分析1', render_grade(result))

    def test_identical_evidence_and_analysis_cannot_be_counted_twice(self):
        with self.assertRaisesRegex(ValueError, '重复计分'):
            validate(assessment([angle(1), angle(1)]))

    def test_only_terms_capped_at_two_and_blank_stays_zero(self):
        self.assertEqual(validate(assessment([angle(i, 1, 0) for i in range(1, 5)]))['score'], 2)
        raw = assessment([])
        raw['input_status'] = 'blank'
        self.assertEqual(validate(raw, text='')['score'], 0)
        with self.assertRaisesRegex(ValueError, '存在学生作答'):
            validate(raw)

    def test_courtesy_one_only_when_no_normal_points_and_supported(self):
        raw = assessment([])
        raw.update(courtesy_evidence='母亲辛劳', courtesy_reason='少量相关内容，按照顾分给1分')
        self.assertEqual(validate(raw, text='母亲辛劳')['score'], 1)
        raw['angles'] = [angle(1, 1, 0)]
        with self.assertRaisesRegex(ValueError, '不得叠加'):
            validate(raw, text='证据1 母亲辛劳')
        raw['angles'] = []
        with self.assertRaises(ValueError):
            validate(raw, {**QUESTION, 'rubric': RUBRIC.replace('照顾分最多1分', '')}, text='母亲辛劳')

    def test_unsupported_penalty_and_numbered_penalty_rejected(self):
        raw = assessment([angle(1), angle(2)])
        rule = '只有未分点且内容混杂时下调1分，最低1分'
        raw['overall_deduction'] = {'amount': -1, 'rule_quote': rule, 'reason': '未分点且混杂'}
        with self.assertRaisesRegex(ValueError, '不支持'):
            validate(raw)
        old = {**QUESTION, 'rubric': RUBRIC.replace('不因未使用序号单独扣分。', rule)}
        with self.assertRaisesRegex(ValueError, '已经使用序号'):
            validate(raw, old)
        self.assertEqual(validate(raw, old, text='证据1 证据2')['score'], 3)

    def test_inexact_evidence_is_noted_and_invalid_capture_still_blocked(self):
        # An inexact quote is recorded rather than fatal; a broken capture still stops.
        noted = validate(assessment([angle(1)]), text='学生没写这个')
        self.assertEqual(noted['score'], 2)
        self.assertIn('_evidence_notes', noted)
        raw = assessment([])
        raw['input_status'] = 'invalid_capture'
        with self.assertRaises(RuntimeError):
            validate(raw)

    def test_text_and_image_use_same_contract_without_model_total(self):
        raw = assessment([angle(1), angle(2), angle(3, 1, 0)])
        with patch('model_transport.requests.post', return_value=reply(raw)) as post:
            result = grade_text(TEXT, QUESTION, 'fake', 'model', 'https://example.invalid', response_mode='json_schema')
        payload = post.call_args.kwargs['json']
        self.assertNotIn('score', payload['response_format']['json_schema']['schema']['properties'])
        self.assertIn('angles', payload['response_format']['json_schema']['schema']['properties'])
        self.assertEqual(result['score'], 5)
        with patch('model_transport.requests.post', return_value=reply({**raw, 'ocr_text': TEXT})) as post:
            image_result = grade_image(Image.new('RGB', (100, 80)), QUESTION, 'fake', 'model', 'https://example.invalid')
        self.assertEqual(image_result['score'], 5)
        self.assertIn('_reading_assessment', image_result)
        self.assertEqual(post.call_count, 1)

    def test_repair_uses_same_angle_protocol_not_old_arithmetic(self):
        bad = assessment([angle(1), angle(2), angle(3,1,0)], True)
        good = copy.deepcopy(bad)
        good['full_score_check']['eligible'] = False
        with patch('model_transport.requests.post', side_effect=[reply(bad), reply(good)]) as post:
            result = grade_text(TEXT, QUESTION, 'fake', 'model', 'https://example.invalid')
        self.assertEqual(result['score'], 5)
        self.assertEqual(post.call_count, 2)
        repair = post.call_args.kwargs['json']['messages'][-1]['content']
        self.assertIn('不输出score', repair)
        self.assertNotIn('最终score=', repair)

    def test_unused_full_score_summary_does_not_block_valid_points(self):
        raw=assessment([angle(1),angle(2)])
        raw['full_score_check']['evidence']='证据1……证据2'
        result=validate(raw)
        self.assertEqual(result['score'],4)
        self.assertEqual(result['_reading_assessment']['full_score_check']['evidence'],'')
        self.assertEqual(result['_reading_assessment']['full_score_check']['auxiliary_evidence'],'证据1……证据2')

    def test_uncertainty_gap_is_noted_not_fatal(self):
        # A quote that skips a [不清] marker used to discard the grade; now it is noted.
        raw=assessment([angle(1)])
        raw['angles'][0]['evidence']='运用比喻的修辞手法。写出母亲的爱'
        text='运用比喻[不清]的修辞手法。写出母亲的爱'
        noted=validate(raw,text=text)
        self.assertEqual(noted['score'],2)
        self.assertIn('angles[0].evidence',noted['_evidence_notes']['fields'])
        with patch('model_transport.requests.post',return_value=reply(raw)) as post:
            result=grade_text(text,QUESTION,'fake','model','https://example.invalid')
        self.assertEqual(result['score'],2)
        self.assertEqual(post.call_count,1)

    def test_explicit_unnumbered_ceiling_uses_answer_not_printed_header(self):
        q={**QUESTION,'rubric':RUBRIC.replace('不因未使用序号单独扣分。','未使用序号（即不分点）者3分封顶。')}
        raw=assessment([angle(1),angle(2),angle(3,1,0)])
        raw['reason']='模型错误宣称：未分点3分封顶，但建议5分。'
        for text in ('证据1 证据2 证据3','8.（6分）证据1 证据2 证据3'):
            result=validate(raw,q,text)
            self.assertEqual(result['score'],3)
            self.assertIn('最终建议3分',result['reason'])
            self.assertNotIn('建议5分',result['reason'])
            self.assertEqual(result['_reading_assessment']['model_reason'],raw['reason'])
            self.assertEqual(sum(p['awarded'] for p in result['points'])+sum(a['amount'] for a in result['adjustments']),3)
        self.assertEqual(validate(raw,q,'8.（6分）\n①证据1②证据2③证据3')['score'],5)
        self.assertEqual(validate(raw,q,'8.（6分）\n1、证据1\n2、证据2\n3、证据3')['score'],5)

    def test_unnumbered_ceiling_does_not_raise_low_score_or_invent_a_rule(self):
        q={**QUESTION,'rubric':RUBRIC+'\n未使用序号（即不分点）者3分封顶。'}
        raw=assessment([angle(1)])
        self.assertEqual(validate(raw,q,'证据1')['score'],2)
        full=assessment([angle(1),angle(2),angle(3)],True)
        self.assertEqual(validate(full,QUESTION,'证据1证据2证据3')['score'],6)

    def test_failed_joint_grade_preserves_ocr_and_local_diagnostic_not_a_grade(self):
        from app import App
        from storage import Archive
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            archive=Archive(root/'grading.db',root/'backups')
            eid=archive.create_exam('测试')
            qid=archive.save_question(eid,'8',qtype='阅读理解',prompt=QUESTION['prompt'],rubric=RUBRIC,max_score=6)
            aid=archive.add_answer('s','测试','8','hash','image.png',qid)
            ui=App.__new__(App)
            ui.archive=archive;ui.exam_id=eid;ui.current_answer=aid;ui.current_generation=1
            ui.current_img=Image.new('RGB',(100,80));ui.capture_page_state={};ui.page_state={}
            ui.in_flight=set();ui.cloud_var=Mock();ui.cloud_var.get.return_value=True
            ui.cloud_authorized=threading.Event();ui.task_epoch=0;ui.stop_flag=False
            ui.question_var=Mock();ui.question_var.get.return_value='8'
            ui.status_var=Mock();ui._set_phase=Mock();ui.logger=Mock();ui.events=queue.Queue()
            profile={'id':'p','name':'mock','provider':'openai_compatible','model':'vision','base_url':'https://example.invalid'}
            ui.api_store=Mock();ui.api_store.selected={'grading':'p'}
            ui.api_store.credential_ready.return_value=profile;ui.api_store.secret.return_value='fake'
            failure=ModelValidationError('模拟连续校验失败',json.dumps({'ocr_text':TEXT}))
            with patch('app.grade_image',side_effect=failure),patch('app.threading.Thread',side_effect=lambda target,**kw:SimpleNamespace(start=target)):
                ui.process_current()
            self.assertEqual(archive.get_ocr(aid),TEXT)
            self.assertEqual(archive.get_metadata('model-error:'+aid)['protocol'],PROTOCOL)
            events=list(ui.events.queue)
            self.assertTrue(any(e[0]=='ocr_done' for e in events))
            self.assertTrue(any(e[0]=='error_if_current' for e in events))
            self.assertFalse(any(e[0] in ('grade_done','joint_done') for e in events))
            with archive.conn() as db:
                self.assertEqual(db.execute('select count(*) from grades').fetchone()[0],0)


if __name__ == '__main__':
    unittest.main()

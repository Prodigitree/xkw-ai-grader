"""Correction (病句修改) contract: local verification of what the student actually changed.

The regression anchor is record 1839: a paper that copied the original sentence,
deleted the predicate 已达到 without restoring it, and kept 左右. It was scored 2 by
the old generic contract because the model invented a deletion of 显示. It must be 0.
"""
import json
import unittest
from correction_scoring import uses_correction_contract, correction_schema

RUBRIC = '''满分4分，整数评分。按两处语病分别计分，不采用阅读题的整体分档，不设字迹、分点或整体印象扣分。

一、第一处：句式杂糅，2分
“根据……报道显示”混用了两种句式。
以下修改给2分：
- 删除“显示”：根据2024年相关报道，……
- 删除“根据”：2024年相关报道显示，……
- 其他确实消除杂糅、表达通顺且保留原意的修改。
未消除杂糅、未修改或改错，给0分。

二、第二处：表达不当，2分
“已达到155.06亿元左右”需要修改。
以下修改给2分：
- 删除“左右”：总产值已达到155.06亿元。
- 改为“总产值约为155.06亿元”等通顺、保留原意的表达。
未解决问题、未修改或改错，给0分。仅将“达到”改成“达”，不直接认定为修正。

三、总分认定
4分：两处均修正，未引入实质问题。
2分：仅一处修正，另一处未修正或修改无效。
0分：空白、完全无关，或两处均未有效修正。
1分、3分仅用于某处已经完成部分有效修正、但仍有明确残留缺陷的情况，须指出具体缺陷；不得凭修改意图或整体印象给中间分。

修改原有语病的同时，若又引入新的、明确可判断的语义错误，尤其是改变原句事实含义，应酌情扣1分；不得仅因原有病点消除就无条件给满该项分数。
'''

QUESTION = {'number': '20', 'type': '病句修改', 'max_score': 4,
            'prompt': '文中画波浪线的句子有语病，请进行修改。\n【病句原文】\n'
                      '根据2024年相关报道显示，广东东莞潮玩产业集群总产值已达到155.06亿元左右，原创IP增至100多个。',
            'rubric': RUBRIC}

# Real transcript of record 1839 (the paper the teacher scored 2).
OCR = '答：根据2024年相关报道显示，广东东莞潮玩产业集群总产值155.06亿元左右，原创IP增100多个。'


def paper(point1, point2, unrelated=None, ocr=OCR, status='answer'):
    return {'corrections': [point1, point2], 'changes': [], 'unrelated': unrelated or [],
            'reason': '逐处核对', 'needs_review': False, 'review_reason': 'none',
            'input_status': status, 'ocr_text': ocr}


def point(no, observed, removed=None, action='no_change', corrected=False, reason='认定'):
    original = '根据2024年相关报道显示' if no == 1 else '总产值已达到155.06亿元左右'
    expected = '删除“显示”或“根据”' if no == 1 else '删除“左右”或改为“约为155.06亿元”'
    return {'point_no': no, 'original': original, 'expected': expected, 'observed': observed,
            'removed': removed or [], 'added': [], 'action': action,
            'corrected': corrected, 'reason': reason}


class ContractDetectionTests(unittest.TestCase):
    def test_two_point_rubric_uses_correction_contract(self):
        self.assertTrue(uses_correction_contract(QUESTION))

    def test_reading_question_stays_out(self):
        q = dict(QUESTION, type='阅读理解', max_score=6)
        self.assertFalse(uses_correction_contract(q))

    def test_odd_maximum_is_not_a_correction_contract(self):
        self.assertFalse(uses_correction_contract(dict(QUESTION, max_score=3)))

    def test_schema_has_no_score_field(self):
        required = correction_schema()['required']
        self.assertIn('corrections', required)
        self.assertNotIn('score', required)
        self.assertNotIn('adjustments', required)


class RealPaperTests(unittest.TestCase):
    """Record 1839 must score 0, and the invented deletion must be rejected."""

    def test_invented_deletion_is_rejected(self):
        from grading import validate_grading_result
        bad = paper(
            point(1, '根据2024年相关报道显示', ['显示'], 'corrected', True, '删除了显示'),
            point(2, '总产值155.06亿元左右', ['已达到'], 'corrected', True, '删了已达到'))
        with self.assertRaisesRegex(ValueError, '仍在学生作答片段中'):
            validate_grading_result(bad, QUESTION, OCR, vision=True)

    def test_real_paper_scores_zero(self):
        from grading import validate_grading_result
        # 删“已达到”导致谓语缺失、句子不成句，且“左右”仍在 => 两处都未改对。
        honest = paper(
            point(1, '根据2024年相关报道显示', reason='杂糅原样保留'),
            point(2, '总产值155.06亿元左右', ['已达到'], 'introduced', False,
                  '删去谓语“已达到”后名词直接拼接，缺谓语不成句'),
            unrelated=['“增至100多个”改成“增100多个”，改变原意'])
        got = validate_grading_result(honest, QUESTION, OCR, vision=True)
        self.assertEqual(got['score'], 0)
        self.assertEqual([p['awarded'] for p in got['points']], [0, 0])
        self.assertIn('无关改动', got['reason'])

    def test_both_corrected_scores_four(self):
        from grading import validate_grading_result
        text = '根据2024年相关报道，广东东莞潮玩产业集群总产值已达到155.06亿元，原创IP增至100多个。'
        good = paper(
            point(1, '根据2024年相关报道，广东东莞潮玩产业集群', ['显示'], 'corrected', True),
            point(2, '总产值已达到155.06亿元，原创IP增至100多个', ['左右'], 'corrected', True),
            ocr=text)
        self.assertEqual(validate_grading_result(good, QUESTION, text, vision=True)['score'], 4)

    def test_one_corrected_scores_two(self):
        from grading import validate_grading_result
        text = '根据2024年相关报道显示，广东东莞潮玩产业集群总产值已达到155.06亿元，原创IP增至100多个。'
        mixed = paper(
            point(1, '根据2024年相关报道显示'),
            point(2, '总产值已达到155.06亿元', ['左右'], 'corrected', True),
            ocr=text)
        self.assertEqual(validate_grading_result(mixed, QUESTION, text, vision=True)['score'], 2)


class VerificationTests(unittest.TestCase):
    def test_removed_word_is_audit_only(self):
        # 删除词不再要求出自原句；只要不在学生作答片段中即通过。
        from grading import validate_grading_result
        text = '根据2024年相关报道，广东东莞潮玩产业集群总产值已达到155.06亿元。'
        ok = paper(point(1, '根据2024年相关报道', ['增加'], 'corrected', True),
                   point(2, '总产值已达到155.06亿元', ['左右'], 'corrected', True), ocr=text)
        self.assertEqual(validate_grading_result(ok, QUESTION, text, vision=True)['score'], 4)

    def test_observed_fragment_must_appear_in_transcript(self):
        from grading import validate_grading_result
        bad = paper(point(1, '根据2024年的报道', ['显示'], 'corrected', True),
                    point(2, '总产值已达到155.06亿元', ['左右'], 'corrected', True))
        with self.assertRaisesRegex(ValueError, '不在本次OCR原文中'):
            validate_grading_result(bad, QUESTION, OCR, vision=True)

    def test_uncorrected_cannot_claim_fixed(self):
        from grading import validate_grading_result
        bad = paper(point(1, '根据2024年相关报道显示', action='no_change', corrected=True),
                    point(2, '总产值155.06亿元左右'))
        with self.assertRaisesRegex(ValueError, '未改动却认定为已改对'):
            validate_grading_result(bad, QUESTION, OCR, vision=True)

    def test_wrong_number_of_points_rejected(self):
        from grading import validate_grading_result
        bad = paper(point(1, '根据2024年相关报道显示'), point(2, '总产值155.06亿元左右'))
        bad['corrections'] = bad['corrections'][:1]
        with self.assertRaisesRegex(ValueError, '必须正好是 2 项'):
            validate_grading_result(bad, QUESTION, OCR, vision=True)

    def test_blank_paper_scores_zero(self):
        from grading import validate_grading_result
        blank = paper(point(1, '', action='blank'), point(2, '', action='blank'),
                      ocr='', status='blank')
        self.assertEqual(validate_grading_result(blank, QUESTION, '', vision=True)['score'], 0)


class InstructionTests(unittest.TestCase):
    """A written delete-instruction counts as a correction (the rubric says so)."""

    OCR = '20.（4分）\n去掉“左右”\n根据2024年相关报道显示，广东东莞潮玩产业'

    def test_instruction_earns_the_point(self):
        from grading import validate_grading_result
        written = paper(
            point(1, '根据2024年相关报道显示', reason='杂糅原样保留'),
            point(2, '去掉“左右”', ['左右'], 'instruction', True, '写出明确删改指令'),
            ocr=self.OCR)
        got = validate_grading_result(written, QUESTION, self.OCR, vision=True)
        self.assertEqual(got['score'], 2)
        self.assertEqual([p['awarded'] for p in got['points']], [0, 2])

    def test_both_instructions_score_four(self):
        from grading import validate_grading_result
        ocr = '删除“显示”和“左右”'
        written = paper(
            point(1, '删除“显示”', ['显示'], 'instruction', True),
            point(2, '删除“显示”和“左右”', ['左右'], 'instruction', True), ocr=ocr)
        self.assertEqual(validate_grading_result(written, QUESTION, ocr, vision=True)['score'], 4)

    def test_instruction_target_is_audit_only(self):
        # 不核对"指令指向的词是否在原句"，避免正常作答被格式卡死。
        from grading import validate_grading_result
        ocr = '去掉“数量”'
        written = paper(
            point(1, '根据2024年相关报道显示', reason='未改'),
            point(2, '去掉“数量”', ['数量'], 'instruction', True), ocr=ocr)
        got = validate_grading_result(written, QUESTION, ocr, vision=True)
        self.assertEqual(got['score'], 2)
        self.assertEqual([p['awarded'] for p in got['points']], [0, 2])

    def test_made_up_instruction_is_rejected(self):
        from grading import validate_grading_result
        bad = paper(
            point(1, '根据2024年相关报道显示'),
            point(2, '删除“大约”', ['左右'], 'instruction', True), ocr=self.OCR)
        with self.assertRaisesRegex(ValueError, '不在本次OCR原文中'):
            validate_grading_result(bad, QUESTION, self.OCR, vision=True)

    def test_instruction_exemption_does_not_cover_ordinary_claims(self):
        # Still catches "the student deleted 显示" when 显示 is plainly still there.
        from grading import validate_grading_result
        lie = paper(
            point(1, '根据2024年相关报道显示', ['显示'], 'corrected', True),
            point(2, '已达到155.06亿元左右'), ocr=self.OCR)
        with self.assertRaisesRegex(ValueError, '仍在学生作答片段中'):
            validate_grading_result(lie, QUESTION, self.OCR, vision=True)


    def test_any_removed_word_is_accepted_when_absent_from_answer(self):
        # ".06"、"06"、"0.06"、"数量" 都是模型的自述，不再要求与原句逐字一致。
        from grading import validate_grading_result
        ocr = ('答：根据2024年相关报道显示，广东东莞潮玩产业集群'
               '总产值已达到155亿元左右，原创IP增加3100多个。')
        def build(removed):
            return paper(
                point(1, '根据2024年相关报道显示', reason='杂糅原样保留'),
                point(2, '已达到155亿元左右', removed, 'introduced', False,
                      '学生改动数字且未消除矛盾'),
                ocr=ocr)
        for removed in (['.06'], ['06'], ['0.06'], ['数量'], []):
            self.assertEqual(
                validate_grading_result(build(removed), QUESTION, ocr, vision=True)['score'], 0,
                removed)


class CrossedOutTests(unittest.TestCase):
    """学生划掉的内容不算作答；一条指令里的多个词要分别归入各处。

    真实卷子：学生写“将'报道'删掉，将'显示'、'左右'删掉”，并把前半句划掉。
    有效作答只剩“将'显示'、'左右'删掉”，两处都改对，应得 4 分。
    """

    OCR = '将“显示”、“左右”删掉'

    def test_multiple_targets_count_for_both_points(self):
        from grading import validate_grading_result
        paper_ = paper(
            point(1, '将“显示”、“左右”删掉', ['显示'], 'instruction', True,
                  '未划掉的指令删“显示”，消除杂糅'),
            point(2, '将“显示”、“左右”删掉', ['左右'], 'instruction', True,
                  '同一指令删“左右”，消除矛盾'),
            ocr=self.OCR)
        got = validate_grading_result(paper_, QUESTION, self.OCR, vision=True)
        self.assertEqual(got['score'], 4)

    def test_crossed_out_instruction_would_have_been_wrong(self):
        # 若把被划掉的“将报道删掉”当成有效指令，第一处会被判死，只得 2 分。
        from grading import validate_grading_result
        wrong = paper(
            point(1, '将“报道”删掉', [], 'introduced', False, '删“报道”制造病句'),
            point(2, '将“显示”、“左右”删掉', ['左右'], 'instruction', True, '删“左右”'),
            ocr='将“报道”删掉，将“显示”、“左右”删掉')
        got = validate_grading_result(
            wrong, QUESTION, '将“报道”删掉，将“显示”、“左右”删掉', vision=True)
        self.assertEqual(got['score'], 2)


class MarkReportFilterTests(unittest.TestCase):
    """修改痕迹只作人工复核的筛子，绝不能让评分失败。"""

    def mark(self, where='根据', kind='cross_out', confidence='clear', note='两道平行斜笔'):
        return {'where': where, 'kind': kind, 'confidence': confidence, 'note': note}

    def with_marks(self, marks):
        p = paper(point(1, '根据2024年相关报道显示'), point(2, '已达到155.06亿元'))
        if marks is not None:
            p['mark_report'] = marks
        return p

    def test_absent_field_still_grades(self):
        from grading import validate_grading_result
        p = self.with_marks(None)
        p.pop('mark_report', None)
        self.assertNotIn('mark_report', p)
        got = validate_grading_result(p, QUESTION, OCR, vision=True)
        self.assertEqual(got['_correction_assessment']['mark_count'], 0)

    def test_marks_are_counted(self):
        from grading import validate_grading_result
        got = validate_grading_result(self.with_marks([self.mark()]), QUESTION, OCR, vision=True)
        self.assertEqual(got['_correction_assessment']['mark_count'], 1)

    def test_unsure_is_counted_separately(self):
        from grading import validate_grading_result
        got = validate_grading_result(
            self.with_marks([self.mark(confidence='unsure')]), QUESTION, OCR, vision=True)
        self.assertEqual(got['_correction_assessment']['unsure_marks'], 1)

    def test_garbage_marks_do_not_fail_the_grade(self):
        from grading import validate_grading_result
        junk = [{'where': '左右', 'kind': '胡说', 'confidence': 'maybe'}, 'not-a-dict', {'where': ''}]
        got = validate_grading_result(self.with_marks(junk), QUESTION, OCR, vision=True)
        self.assertEqual(got['score'], 0)
        self.assertEqual(got['_correction_assessment']['mark_count'], 1)

    def test_position_like_extra_fields_are_harmless(self):
        from grading import validate_grading_result
        extra = [dict(self.mark(where='左右'), char_start=999, line=7)]
        got = validate_grading_result(self.with_marks(extra), QUESTION, OCR, vision=True)
        self.assertEqual(got['score'], 0)

    def test_summary_for_history_filter(self):
        from history_workbench import HistoryWorkbench
        self.assertEqual(HistoryWorkbench._mark_summary(None), (None, 0))
        self.assertEqual(HistoryWorkbench._mark_summary('{"_correction_assessment":{}}'), (None, 0))
        got = {'_correction_assessment': {'mark_count': 2, 'unsure_marks': 1}}
        self.assertEqual(HistoryWorkbench._mark_summary(json.dumps(got)), (2, 1))

    def test_marks_appear_in_main_workbench_text(self):
        """主工作台只显示 result['reason']，痕迹必须写进这段文本。"""
        from grading import validate_grading_result
        got = validate_grading_result(self.with_marks([self.mark(confidence='unsure')]),
                                      QUESTION, OCR, vision=True)
        self.assertIn('模型报告的修改痕迹：1 处', got['reason'])
        self.assertIn('拿不准', got['reason'])
        self.assertIn('根据', got['reason'])

    def test_no_marks_leaves_no_mark_line(self):
        from grading import validate_grading_result
        got = validate_grading_result(self.with_marks([]), QUESTION, OCR, vision=True)
        self.assertNotIn('模型报告的修改痕迹', got['reason'])

    def test_marks_are_rendered(self):
        from contracts import render_grade
        from grading import validate_grading_result
        got = validate_grading_result(self.with_marks([self.mark()]), QUESTION, OCR, vision=True)
        text = render_grade(got)
        self.assertIn('模型报告的修改痕迹：1 处', text)
        self.assertIn('根据', text)


if __name__ == '__main__':
    unittest.main()

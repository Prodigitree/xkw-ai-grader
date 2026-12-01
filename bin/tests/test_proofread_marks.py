"""Proofreading marks: a paper's crossing-out and insertion must survive transcription."""
import unittest
from proofread_marks import has_marks, strip_marks, NOTATION


class MarkDetectionTests(unittest.TestCase):
    def test_all_mark_kinds_detected(self):
        for text in ('答案[删:坏字]', '相关[插:报道]显示', '[改:甲→乙]', '[调:AB↔CD]'):
            self.assertTrue(has_marks(text), text)

    def test_plain_text_has_no_marks(self):
        self.assertFalse(has_marks('根据2024年相关报道显示'))
        self.assertFalse(has_marks(''))
        self.assertFalse(has_marks(None))

    def test_unclear_is_not_a_mark(self):
        # [不清] only means "unreadable"; it is not a proofreading operation.
        self.assertFalse(has_marks('有关[不清]键字'))


class StripMarksTests(unittest.TestCase):
    def test_deleted_run_disappears(self):
        self.assertEqual(strip_marks('将“报道”删掉[删:，将“报道”删掉]将“显示”'),
                         '将“报道”删掉将“显示”')

    def test_insertion_is_kept(self):
        self.assertEqual(strip_marks('根据2024年相关[插:报道]显示'),
                         '根据2024年相关报道显示')

    def test_replacement_keeps_new_word(self):
        self.assertEqual(strip_marks('[改:显示→报道]'), '报道')

    def test_swap_reorders(self):
        self.assertEqual(strip_marks('[调:甲↔乙]'), '乙甲')

    def test_unclear_is_kept_verbatim(self):
        self.assertEqual(strip_marks('有关[不清]键字'), '有关[不清]键字')

    def test_colon_variants(self):
        self.assertEqual(strip_marks('甲[删：乙]丙'), '甲丙')

    def test_nested_content_does_not_crash(self):
        self.assertEqual(strip_marks('[删:甲[插:乙]丙]丁'), '丁')


class NotationPromptTests(unittest.TestCase):
    def test_notation_documents_every_mark(self):
        for token in ('[删:', '[插:', '[改:', '[调:', '[不清]'):
            self.assertIn(token, NOTATION)

    def test_crossed_out_text_must_be_preserved(self):
        self.assertIn('绝不能因为某个字被划掉就把它从转写中删掉', NOTATION)


class MarkRecognitionTests(unittest.TestCase):
    """划掉最容易漏认：印刷横线与学生笔迹必须区分开。"""

    def test_recognition_guidance_exists(self):
        from proofread_marks import MARK_RECOGNITION
        self.assertIn('答题卡', MARK_RECOGNITION)
        self.assertIn('整行贯通', MARK_RECOGNITION)
        self.assertIn('压在字', MARK_RECOGNITION)

    def test_guidance_reaches_every_prompt(self):
        import vision_grading, vision_ocr
        from proofread_marks import MARK_RECOGNITION
        self.assertIn('答题卡印制线', MARK_RECOGNITION)
        self.assertIn('答题卡', vision_grading.system_with_marks())
        self.assertIn('答题卡', vision_ocr.vision_system())

    def test_correction_prompt_warns_about_sheet_lines(self):
        from correction_scoring import CORRECTION_SYSTEM
        self.assertIn('答题卡本身印有横线', CORRECTION_SYSTEM)
        # 划掉“根据/显示”是得分动作，必须点名提醒。
        self.assertIn('得分动作', CORRECTION_SYSTEM)


class EmbeddedMarkTests(unittest.TestCase):
    """最难的一种划掉：斜笔融在字里，看不出独立的一条线。"""

    def test_guidance_covers_marks_inside_glyphs(self):
        from proofread_marks import MARK_RECOGNITION
        self.assertIn('平行斜笔', MARK_RECOGNITION)
        self.assertIn('局限在被删', MARK_RECOGNITION)
        # 判据是"与正常字形比对"，不是"找一条完整的线"。
        self.assertIn('正常该写成什么形状', MARK_RECOGNITION)
        self.assertIn('多出方向一致', MARK_RECOGNITION)

    def test_names_the_words_most_often_crossed_out(self):
        from proofread_marks import MARK_RECOGNITION
        self.assertIn('根据', MARK_RECOGNITION)
        self.assertIn('显示', MARK_RECOGNITION)

    def test_reaches_correction_prompt(self):
        from correction_scoring import CORRECTION_SYSTEM
        self.assertIn('融在字里', CORRECTION_SYSTEM)
        self.assertIn('平行斜笔', CORRECTION_SYSTEM)


if __name__ == '__main__':
    unittest.main()

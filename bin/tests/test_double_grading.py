"""Double grading: two same-parameter passes, sentinel 3 on disagreement."""
import unittest
from double_grading import (reconcile, pass_key, usable_score, double_reason,
                            SENTINEL, PASSES)


class ReconcileTests(unittest.TestCase):
    def test_agree_keeps_score(self):
        for score in (0, 2, 4):
            out = reconcile(score, score, 4)
            self.assertTrue(out['agree'])
            self.assertEqual(out['final'], score)
            self.assertFalse(out['divergent'])

    def test_disagreement_uses_sentinel(self):
        out = reconcile(0, 4, 4)
        self.assertFalse(out['agree'])
        self.assertTrue(out['divergent'])
        self.assertEqual(out['final'], 3)
        self.assertEqual(out['final'], SENTINEL)

    def test_adjacent_disagreement_also_sentinel(self):
        out = reconcile(2, 4, 4)
        self.assertEqual(out['final'], 3)

    def test_missing_pass_uses_sentinel(self):
        for first, second in ((None, 2), (2, None), (None, None)):
            out = reconcile(first, second, 4)
            self.assertEqual(out['final'], 3)
            self.assertTrue(out['divergent'])

    def test_out_of_range_is_not_usable(self):
        self.assertEqual(reconcile(6, 6, 4)['final'], 3)

    def test_boolean_is_not_a_score(self):
        self.assertFalse(usable_score(True))
        self.assertEqual(reconcile(True, True, 4)['final'], 3)

    def test_two_passes_only(self):
        self.assertEqual(PASSES, 2)


class CacheKeyTests(unittest.TestCase):
    def test_each_pass_has_distinct_identity(self):
        base = 'model:ctx:abc'
        self.assertNotEqual(pass_key(base, 1), pass_key(base, 2))

    def test_pass_key_is_stable(self):
        self.assertEqual(pass_key('m', 2), pass_key('m', 2))


class DoubleReasonTests(unittest.TestCase):
    """The detail pane must show both passes when they disagree."""

    def payload(self, score, reason, points=None):
        return {'score': score, 'reason': reason, 'points': points or []}

    def test_shows_both_scores_and_reasons(self):
        first = self.payload(4, '两处都已改对')
        second = self.payload(0, '第一处未改，第二处句子不成句')
        text = double_reason(first, 4, second, SENTINEL)
        self.assertIn('第1次 4 分', text)
        self.assertIn('第2次 0 分', text)
        self.assertIn('两处都已改对', text)
        self.assertIn('句子不成句', text)
        self.assertIn('3 分', text)

    def test_missing_payload_does_not_crash(self):
        text = double_reason(None, None, None, SENTINEL)
        self.assertIn('无有效分数', text)

    def test_points_are_listed(self):
        points = [{'criterion': '第一处', 'awarded': 2, 'maximum': 2}]
        text = double_reason(self.payload(4, 'a', points), 4,
                             self.payload(0, 'b'), SENTINEL)
        self.assertIn('第一处 2/2', text)


if __name__ == '__main__':
    unittest.main()

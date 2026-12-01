"""Whether batch statistics reach the model is a teacher-facing setting."""
import time
import unittest
from contracts import platform_grading_context, context_fingerprint

Q = {'number': '20', 'max_score': 4}


def state(average=2.0):
    return {'kind': 'marking', 'question': '20', 'average': average,
            'average_kind': 'platform', 'completed': 3, 'checked_at': time.time()}


class DefaultOffTests(unittest.TestCase):
    """Default must send neither the average nor a target."""

    def test_nothing_sent_by_default(self):
        ctx = platform_grading_context(state(), Q, None, {})
        self.assertFalse(ctx['available'])
        self.assertIsNone(ctx['average_score'])
        self.assertNotIn('monitoring_target_average', ctx)

    def test_no_options_at_all_is_also_off(self):
        ctx = platform_grading_context(state(), Q)
        self.assertFalse(ctx['available'])
        self.assertNotIn('monitoring_target_average', ctx)


class AverageSwitchTests(unittest.TestCase):
    def test_average_sent_when_enabled(self):
        ctx = platform_grading_context(state(), Q, None, {'send_average': True})
        self.assertTrue(ctx['available'])
        self.assertEqual(ctx['average_score'], 2.0)

    def test_average_not_sent_when_disabled(self):
        ctx = platform_grading_context(state(), Q, None,
                                       {'send_average': False, 'send_target': True, 'target_average': 2.0})
        self.assertFalse(ctx['available'])
        self.assertIn('monitoring_target_average', ctx)

    def test_unreadable_average_is_never_guessed(self):
        ctx = platform_grading_context(state(average=None), Q, None, {'send_average': True})
        self.assertFalse(ctx['available'])
        self.assertIsNone(ctx['average_score'])


class TargetSwitchTests(unittest.TestCase):
    def test_target_sent_when_enabled(self):
        ctx = platform_grading_context(state(), Q, None,
                                       {'send_target': True, 'target_average': 2.5})
        self.assertEqual(ctx['monitoring_target_average'], 2.5)

    def test_target_not_sent_when_disabled(self):
        ctx = platform_grading_context(state(), Q, None,
                                       {'send_target': False, 'target_average': 2.5})
        self.assertNotIn('monitoring_target_average', ctx)

    def test_target_above_maximum_is_dropped(self):
        # A 3-point target is meaningless for a 4-point question that scores 0/2/4,
        # and an out-of-range value would only mislead the model.
        ctx = platform_grading_context(state(), Q, None,
                                       {'send_target': True, 'target_average': 5.0})
        self.assertNotIn('monitoring_target_average', ctx)

    def test_zero_or_bad_target_is_dropped(self):
        for value in (0, -1, None, 'abc'):
            ctx = platform_grading_context(state(), Q, None,
                                           {'send_target': True, 'target_average': value})
            self.assertNotIn('monitoring_target_average', ctx, value)


class FingerprintTests(unittest.TestCase):
    def test_switch_changes_cache_fingerprint(self):
        off = platform_grading_context(state(), Q, None, {'send_average': False})
        on = platform_grading_context(state(), Q, None, {'send_average': True})
        self.assertNotEqual(context_fingerprint(off), context_fingerprint(on))


if __name__ == '__main__':
    unittest.main()

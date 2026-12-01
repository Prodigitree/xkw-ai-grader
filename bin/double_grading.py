"""Double-grading reconciliation: two independent passes per paper.

Both passes use the same parameters and the same image bytes; only the sampling
round differs. If the two scores agree the result stands. If they disagree the
paper is submitted with the sentinel score 3 (a value no normal rubric uses), so
it is easy to filter and correct later.

This module holds no I/O: it only decides what a pair of passes means.
"""
import math

SENTINEL = 3
PASSES = 2


def usable_score(score):
    """A score that may be submitted: a finite non-negative integer."""
    return (score is not None and not isinstance(score, bool)
            and isinstance(score, (int, float)) and math.isfinite(score)
            and score == int(score) and score >= 0)


def reconcile(first, second, maximum=None):
    """Return the outcome of two passes.

    first/second are the numeric scores of pass 1 and pass 2, or None when that
    pass produced no usable score. Needs-review results arrive already reduced to
    their provisional value by effective_grade, so they are compared like any other.

    Returns a dict:
      agree      True when both passes produced the same submit-table score
      final      the score to submit
      divergent  True when the sentinel was used
      reason     short Chinese explanation for the UI and history
    """
    ok1 = usable_score(first)
    ok2 = usable_score(second)
    if maximum is not None:
        ok1 = ok1 and first <= maximum
        ok2 = ok2 and second <= maximum
    if not (ok1 and ok2):
        return {'agree': False, 'final': SENTINEL, 'divergent': True,
                'reason': f'两次评分未都得到有效分数（{first}／{second}），按待定3分处理'}
    if first == second:
        return {'agree': True, 'final': first, 'divergent': False,
                'reason': f'两次评分一致（{first:g}分）'}
    return {'agree': False, 'final': SENTINEL, 'divergent': True,
            'reason': f'两次评分不一致（{first:g}分／{second:g}分），按待定3分提交'}


def pass_key(base_key, index):
    """Make each sampling round a distinct cache identity so pass 2 really re-runs."""
    return f'{base_key}:double-v1:p{index}'


def double_reason(first_payload, first_score, second_payload, submitted):
    """Explain a disagreement by showing both passes side by side.

    The main window only keeps one detail pane, so on a disagreement it shows this
    instead of just the second pass. Both passes were recorded separately in the
    database; this text is the on-screen summary during the submission hold.
    """
    second_score = second_payload.get('score') if isinstance(second_payload, dict) else None

    def block(label, payload, score):
        lines = [f'{label}：{score if score is not None else "无有效分数"}'
                 + ('' if score is None else ' 分')]
        reason = payload.get('reason', '') if isinstance(payload, dict) else ''
        if reason:
            lines.append(reason.strip()[:600])
        points = payload.get('points', []) if isinstance(payload, dict) else []
        if points:
            lines.append('评分项：' + '；'.join(
                f"{p.get('criterion', '')[:40]} {p.get('awarded')}/{p.get('maximum')}"
                for p in points if isinstance(p, dict)))
        return '\n'.join(lines)

    def show(score):
        return '无有效分数' if score is None else f'{score:g} 分'

    head = (f'两次评分不一致：第1次 {show(first_score)}，第2次 {show(second_score)}。'
            f'本题正常只给 0／2／4 分，不一致时提交 {submitted:g} 分作为待定标记，'
            '请在平台上按此分数筛出并人工修正。')
    return '\n\n'.join([head,
                        block('第1次评分', first_payload, first_score),
                        block('第2次评分', second_payload, second_score)])

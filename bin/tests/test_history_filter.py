"""History workbench: filtering by reported edit marks."""
import json
import tempfile
import unittest
from pathlib import Path
from storage import Archive
from history_workbench import HistoryWorkbench


class FakeTable:
    def __init__(self):
        self.rows = {}
        self.order = []

    def get_children(self):
        return tuple(self.order)

    def delete(self, key):
        self.rows.pop(key, None)
        if key in self.order:
            self.order.remove(key)

    def exists(self, key):
        return key in self.rows

    def item(self, key, values=None):
        if values is not None:
            self.rows[key] = values

    def insert(self, _p, index, iid, values):
        self.rows[iid] = values
        self.order.append(iid)

    def move(self, *_a):
        pass

    def selection(self):
        return ()

    def yview(self):
        return (0.0, 1.0)

    def yview_moveto(self, *_a):
        pass

    def selection_set(self, *_a):
        pass


class FakeVar:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def bench(archive, mode):
    b = HistoryWorkbench.__new__(HistoryWorkbench)
    b.archive = archive
    b.app = type('A', (), {'archive': archive})()
    b.signature = None
    b.items = {}
    b.selection_digest = None
    b.table = FakeTable()
    b.mark_filter = FakeVar(mode)
    b.status = FakeVar('')
    b.apply_sort = lambda: None
    b.select = lambda *a: None
    return b


class MarkFilterTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        self.archive = Archive(root / 'data/grading.db', root / 'backups')
        eid = self.archive.create_exam('试卷')
        self.qid = self.archive.save_question(eid, '20', qtype='病句修改', max_score=4,
                                              prompt='题', rubric='标准')
        self.add('none', [])
        self.add('one', [{'where': '根据', 'kind': 'cross_out', 'confidence': 'clear', 'note': ''}])
        self.add('unsure', [{'where': '根据', 'kind': 'cross_out', 'confidence': 'unsure', 'note': ''},
                            {'where': '显示', 'kind': 'cross_out', 'confidence': 'clear', 'note': ''}])
        # A record that predates mark reporting: no audit field at all.
        aid = self.archive.add_answer('s', '试卷', '20', 'old', 'images/old.png', self.qid)
        self.archive.add_grade(aid, {'score': 0, 'reason': 'r', 'needs_review': False,
                                     'points': [], 'adjustments': []}, 'm', 'd', 4, {})

    def tearDown(self):
        self.dir.cleanup()

    def add(self, name, marks):
        aid = self.archive.add_answer('s', '试卷', '20', 'h' + name, 'images/%s.png' % name, self.qid)
        audit = {'corrections': [], 'changes': [], 'unrelated': [],
                 'mark_count': len(marks),
                 'unsure_marks': sum(1 for m in marks if m['confidence'] == 'unsure'),
                 'mark_report': marks, 'score_source': 'local_rules'}
        self.archive.add_grade(aid, {'score': 0, 'reason': 'r', 'needs_review': False,
                                     'points': [], 'adjustments': [],
                                     '_correction_assessment': audit}, 'm', 'd', 4, {})

    def shown(self, mode):
        b = bench(self.archive, mode)
        b.refresh(True)
        return [b.table.rows[k][3] for k in b.table.order]

    def test_all_lists_everything(self):
        self.assertEqual(len(self.shown('全部')), 4)

    def test_with_marks_excludes_zero_and_legacy(self):
        self.assertEqual(sorted(self.shown('有痕迹')), ['1 处', '2 处（拿不准1）'])

    def test_unsure_only(self):
        self.assertEqual(self.shown('有拿不准'), ['2 处（拿不准1）'])

    def test_without_marks_excludes_legacy(self):
        self.assertEqual(self.shown('无痕迹'), ['0 处'])

    def test_legacy_has_its_own_bucket(self):
        self.assertEqual(self.shown('无记录'), ['无记录'])

    def test_legacy_is_never_counted_as_marks(self):
        self.assertNotIn('无记录', self.shown('有痕迹'))
        self.assertNotIn('无记录', self.shown('无痕迹'))


if __name__ == '__main__':
    unittest.main()

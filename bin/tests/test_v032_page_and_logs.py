import unittest
from unittest.mock import Mock
from browser import Browser

class RealPageSelectorTests(unittest.TestCase):
    def make_browser(self, url='https://yuejuan.xkw.com/exam/marking/task/mark/10010'):
        b=Browser('/tmp/profile',url)
        b.driver=Mock()
        b.driver.current_url=url
        return b

    def test_real_marking_page_control_path_and_selectors(self):
        b=self.make_browser()
        field=Mock(); submit_span=Mock()
        b.driver.execute_script.return_value={
            'inputs':[field], 'buttons':[submit_span], 'inputs_count':1,
            'buttons_count':1, 'review':False}
        self.assertIn('唯一',b.check_auto_submit_controls())
        js=b.driver.execute_script.call_args.args[0]
        self.assertIn('p.ques-score input[type="number"]',js)
        self.assertIn('p.read-submit-scores > span.set-btn',js)
        self.assertNotIn('input#el-id-',js)

    def test_excludes_review_pages(self):
        b=self.make_browser('https://yuejuan.xkw.com/exam/marking/task/review/10010')
        with self.assertRaisesRegex(ValueError,'仅支持'):
            b.check_auto_submit_controls()
        b.driver.execute_script.assert_not_called()

    def test_rejects_ambiguous_controls(self):
        b=self.make_browser()
        b.driver.execute_script.return_value={
            'inputs_count':1,'buttons_count':0,'review':False}
        with self.assertRaisesRegex(ValueError,'不能唯一定位'):
            b.check_auto_submit_controls()

    def test_rejects_review_action(self):
        b=self.make_browser()
        b.driver.execute_script.return_value={'review':True,'inputs_count':0,'buttons_count':0}
        with self.assertRaisesRegex(ValueError,'回评'):
            b.check_auto_submit_controls()

if __name__=='__main__': unittest.main()

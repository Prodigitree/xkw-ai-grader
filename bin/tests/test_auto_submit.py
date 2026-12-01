import unittest
from unittest.mock import Mock
from PIL import Image
from browser import Browser

class SubmissionSafetyTests(unittest.TestCase):
    def make_browser(self):
        b=Browser('/tmp/profile','https://yuejuan.xkw.com/')
        b.driver=Mock()
        b.driver.current_url='https://yuejuan.xkw.com/exam/marking/task/mark/12345'
        b._active_roi=(.1,.1,.8,.8)
        b.cropped=lambda roi: Image.new('RGB',(120,85),'white')
        return b

    def test_unique_controls_only(self):
        b=self.make_browser()
        b.driver.execute_script.return_value={'inputs_count':2,'buttons_count':1,'inputs':[],'buttons':[]}
        with self.assertRaisesRegex(ValueError,'不能唯一定位'):
            b.check_auto_submit_controls()
    def test_refuses_wrong_host(self):
        b=self.make_browser()
        b.driver.current_url='https://example.com/'
        with self.assertRaisesRegex(ValueError,'可信'):
            b.check_auto_submit_controls()
    def test_fails_on_changed_answer(self):
        b=self.make_browser()
        with self.assertRaisesRegex(ValueError,'已经改变'):
            b.submit_score(4,Image.new('RGB',(120,85),'black'),6)
        b.driver.execute_script.assert_not_called()
    def test_refuses_noninteger(self):
        b=self.make_browser()
        with self.assertRaisesRegex(ValueError,'合法范围'):
            b.submit_score(4.5,Image.new('RGB',(120,85),'white'),6)
    def test_single_submit_after_readback(self):
        b=self.make_browser()
        field=Mock();field.get_attribute.return_value='3'
        button=Mock()
        b.driver.execute_script.side_effect=[
            {'inputs_count':1,'buttons_count':1,'inputs':[field],'buttons':[button]},
            None,None,None,
        ]
        msg=b.submit_score(3,Image.new('RGB',(120,85),'white'),6)
        self.assertIn('提交',msg)
        button.click.assert_called_once()

if __name__=='__main__': unittest.main()

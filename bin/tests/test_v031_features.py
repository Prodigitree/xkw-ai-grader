import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch
from PIL import Image
from vision_grading import can_combine, grade_image
from page_diagnostics import capture_page, safe_url


class Reply:
    def __init__(self, value): self.value=value
    def raise_for_status(self): pass
    def json(self): return {'choices':[{'finish_reason':'stop','message':{'content':json.dumps(self.value)}}]}


class OnePassTests(unittest.TestCase):
    def setUp(self):
        self.q={'prompt':'文中描写怎样？','rubric':'手法1分，分析1分','max_score':6,'type':'阅读理解'}
        self.img=Image.new('RGB',(200,90),'white')
    def test_same_visual_profile(self):
        x={'id':'A','provider':'deepseek','model':'deepseek-flash','base_url':'https://api.deepseek.com'}
        self.assertTrue(can_combine(x,x))
        self.assertFalse(can_combine(x,{**x,'id':'B'}))
        self.assertFalse(can_combine({**x,'provider':'baidu'},x))
    def test_single_network_request_ocr_and_grade(self):
        answer={'ocr_text':'①用“跪”表现母亲辛苦','score':2,'reason':'手法及分析成立','needs_review':False,'review_reason':'none','input_status':'answer','points':[{'criterion':'动作描写','evidence':'跪','awarded':2,'maximum':6}]}
        with patch('vision_grading.requests.post',return_value=Reply(answer)) as post:
            got=grade_image(self.img,self.q,'dummy','deepseek-flash','https://api.deepseek.com')
        self.assertEqual(post.call_count,1)
        payload=post.call_args.kwargs['json']
        self.assertEqual(payload['thinking'],{'type':'disabled'})
        self.assertEqual(payload['messages'][1]['content'][1]['type'],'image_url')
        self.assertEqual((got['ocr_text'],got['score']),('①用“跪”表现母亲辛苦',2))
    def test_irrelevant_uncertainty_does_not_force_review(self):
        answer={'ocr_text':'“跪”写出[不清]','score':2,'reason':'试评分','needs_review':False,'review_reason':'none','input_status':'answer','points':[{'criterion':'动作','evidence':'跪','awarded':2,'maximum':6}]}
        with patch('vision_grading.requests.post',return_value=Reply(answer)):
            got=grade_image(self.img,self.q,'dummy','deepseek-flash','https://api.deepseek.com')
        self.assertFalse(got['needs_review'])
    def test_malformed_ocr_rejected(self):
        with patch('vision_grading.requests.post',return_value=Reply({'score':3,'reason':'不完整'})):
            with self.assertRaisesRegex(ValueError,'OCR'):
                grade_image(self.img,self.q,'dummy','deepseek-flash','https://api.deepseek.com')
    def test_blank_nonzero_rejected(self):
        with patch('vision_grading.requests.post',return_value=Reply({'ocr_text':'','score':6,'reason':'不明','needs_review':False,'review_reason':'none','input_status':'answer','points':[{'criterion':'有效回答','evidence':'不存在','awarded':6,'maximum':6}]})):
            with self.assertRaisesRegex(ValueError,'空白'):
                grade_image(self.img,self.q,'dummy','deepseek-flash','https://api.deepseek.com')


class PageSnapshotTests(unittest.TestCase):
    def test_url_query_removed(self):
        self.assertEqual(safe_url('https://yuejuan.xkw.com/grade?session=secret#thing'),
                         'https://yuejuan.xkw.com/grade')
    def test_only_known_host(self):
        driver=Mock();driver.current_url='https://malware.test/page'
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError,'学科网'):
                capture_page(driver,d)
            driver.execute_script.assert_not_called()
    def test_local_zip_no_upload(self):
        driver=Mock();driver.current_url='https://yuejuan.xkw.com/grade?token=secret'
        driver.execute_script.return_value={'controls':[{'selector':'button','label':'提交','visible':True}],
                                            'html':'<html><body><button>文字已屏蔽</button></body></html>',
                                            'url':'https://yuejuan.xkw.com/grade','viewport':{'w':800,'h':600},
                                            'frame_count':0}
        driver.find_elements.return_value=[]
        with tempfile.TemporaryDirectory() as folder:
            path=capture_page(driver,folder)
            self.assertTrue(path.is_file())
            with zipfile.ZipFile(path) as z:
                self.assertIn('frame_00_structure.html',z.namelist())
                manifest=json.loads(z.read('manifest.json'))
                self.assertEqual(manifest['frames'],1)
                self.assertNotIn('secret',str(manifest))

if __name__=='__main__':unittest.main()

# App mode tests are intentionally isolated: no Chrome, credentials or network.
class UnlimitedAutoBatchTests(unittest.TestCase):
    def make_app(self, limited):
        from app import App
        app=App.__new__(App)
        app.cloud_var=Mock();app.cloud_var.get.return_value=True
        app.current_img=None;app.cfg={'roi':(0.1,0.2,0.8,0.8)}
        app.api_store=Mock()
        app.archive=Mock();app.archive.get_question_by_number.return_value={
            'prompt':'完整题干','rubric':'评分标准','max_score':6}
        app.exam_id='test'
        app.question_var=Mock();app.question_var.get.return_value='8'
        app.limit_auto_three=Mock();app.limit_auto_three.get.return_value=limited
        app.root=Mock();app.logger=Mock();app.worker=Mock()
        app.mode_var=Mock();app.status_var=Mock();app.command=Mock();app.mode_changed=Mock()
        return app

    @patch('app.messagebox.askyesno',return_value=True)
    def test_unlimited_needs_second_confirmation_and_none_remaining(self, confirm):
        app=self.make_app(False)
        app.arm_auto_submit()
        self.assertEqual(confirm.call_count,2)
        self.assertIsNone(app.auto_remaining)
        self.assertTrue(app.auto_submit_armed)
        app.worker.auto_authorized.set.assert_called_once()
        app.command.assert_called_once_with('check_submit','8')

    @patch('app.messagebox.askyesno',return_value=True)
    def test_limited_three_needs_single_confirmation(self, confirm):
        app=self.make_app(True)
        app.arm_auto_submit()
        self.assertEqual(confirm.call_count,1)
        self.assertEqual(app.auto_remaining,3)

    @patch('app.messagebox.askyesno',side_effect=[True,False])
    def test_unlimited_cancellation_does_not_arm(self, confirm):
        app=self.make_app(False)
        app.arm_auto_submit()
        self.assertFalse(getattr(app,'auto_submit_armed',False))
        app.command.assert_not_called()


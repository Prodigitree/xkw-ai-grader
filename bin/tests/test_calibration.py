import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from storage import Archive
from review_capture import is_review_url,review_task_key,visible_review_question,collect_review
from calibration_ui import compare_report


class FakeDriver:
    current_url='https://yuejuan.xkw.com/exam/marking/task/review/2113162744651698176?num=13'
    def execute_script(self,script,*args):
        if 'const options' in script and 'currentPage' in script:return 1
        if 'const options' in script and 'btn.click()' in script:return False
        return True


class FakeBrowser:
    def __init__(self):self.driver=FakeDriver()
    def cropped(self,roi):return Image.new('RGB',(500,220),'white')


class CalibrationTests(unittest.TestCase):
    def test_url_scope(self):
        self.assertTrue(is_review_url(FakeDriver.current_url))
        self.assertFalse(is_review_url('https://yuejuan.xkw.com/exam/marking/task/mark/123'))
        self.assertFalse(is_review_url('https://fake-xkw.com/exam/marking/task/review/123'))
        self.assertEqual(review_task_key(FakeDriver.current_url),'2113162744651698176')
        self.assertEqual(visible_review_question('二.8'),'8')
        self.assertEqual(visible_review_question('二.20'),'20')

    def test_existing_database_upgrades_and_preserves_records(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);db=root/'data'/'grading.db'
            a=Archive(db,root/'backups');e=a.create_exam('语文期中');q=a.save_question(e,'8',max_score=6)
            ans=a.add_answer('session','语文期中','8','hash','img.png',q)
            a.save_ocr(ans,'旧OCR原文')
            with a.conn() as con:
                con.execute('PRAGMA user_version=3')
            b=Archive(db,root/'backups')
            self.assertEqual(b.get_ocr(ans),'旧OCR原文')
            self.assertTrue(list((root/'backups').glob('pre_v05_*.db')))
            with b.conn() as con:
                self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0],5)

    def test_calibration_persistence_and_version_isolation(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);a=Archive(root/'data'/'grading.db')
            e=a.create_exam('试卷');q8=a.save_question(e,'8',max_score=6);q20=a.save_question(e,'20',max_score=4)
            ident,created=a.upsert_calibration(q8,'task123',50,3,'sha1','images/one.png')
            self.assertTrue(created)
            ident2,created=a.upsert_calibration(q8,'task123',50,4,'sha1','images/one.png')
            self.assertEqual(ident,ident2)
            self.assertFalse(created)
            self.assertEqual(a.calibration_rows(q8)[0]['teacher_score'],4)
            with self.assertRaises(ValueError):a.upsert_calibration(q8,'task123',50,4,'other-sha','images/two.png')
            a.save_calibration_ocr(ident,'答卷文字')
            a.add_calibration_grade(ident,'model','rubric-v1',{'score':5,'reason':'旧模型'})
            a.add_calibration_grade(ident,'model','rubric-v2',{'score':4,'reason':'新模型'})
            self.assertEqual(a.calibration_comparison(q8,'model','rubric-v1')[0]['ai'],5)
            self.assertEqual(a.calibration_comparison(q8,'model','rubric-v2')[0]['ai'],4)
            self.assertEqual(a.calibration_comparison(q20,'model','rubric-v2'),[])
            self.assertEqual(a.calibration_stats(q8,'model','rubric-v2')['exact_rate'],1.0)

    def test_conservative_collection_skips_unconfirmed_switch(self):
        browser=FakeBrowser()
        rows=[{'serial':50,'question':'二.8','score':'3','row':object()}]
        events=[]
        with patch('review_capture.parse_review_rows',return_value=rows),\
             patch('review_capture.stable_capture',return_value=None):
            result=collect_review(browser,[0,0,1,1],'8',lambda *args:events.append(args),max_pages=1)
        self.assertEqual(result['captured'],0)
        self.assertEqual(result['skipped'],1)
        self.assertNotIn('review_sample',[e[0] for e in events])

    def test_verified_row_links_score_to_its_image(self):
        browser=FakeBrowser()
        rows=[{'serial':50,'question':'二.8','score':'3','row':object()}]
        events=[]
        with patch('review_capture.parse_review_rows',return_value=rows),\
             patch('review_capture.stable_capture',return_value=Image.new('RGB',(500,220),'white')):
            result=collect_review(browser,[0,0,1,1],'8',lambda *args:events.append(args),max_pages=1)
        self.assertEqual(result['captured'],1)
        records=[e for e in events if e[0]=='review_sample']
        self.assertEqual(len(records),1)
        self.assertEqual(records[0][2],50)
        self.assertEqual(records[0][3],'8')
        self.assertEqual(records[0][4],3.0)

    def test_metrics(self):
        report=compare_report([{'teacher':3,'ai':5},{'teacher':4,'ai':4}])
        self.assertIn('平均偏差（AI−教师）+1.00',report)
        self.assertIn('50.0%',report)

if __name__=='__main__':unittest.main()

class OCRCacheTests(unittest.TestCase):
    def test_repeated_ocr_reuses_one_oauth_token(self):
        from unittest.mock import patch
        import recognition
        from PIL import Image
        recognition._token_cache.clear()
        calls=[]
        class Resp:
            def __init__(self,payload):self.payload=payload
            def raise_for_status(self):pass
            def json(self):return self.payload
        def fake_post(url,**kwargs):
            calls.append(url)
            if url==recognition.TOKEN_URL:return Resp({'access_token':'fake','expires_in':3600})
            return Resp({'words_result':[{'words':'参考文本'}]})
        with patch('recognition.requests.post',side_effect=fake_post):
            im=Image.new('RGB',(500,200),'white')
            self.assertEqual(recognition.baidu_handwriting(im,'key','secret'),'参考文本')
            self.assertEqual(recognition.baidu_handwriting(im,'key','secret'),'参考文本')
        self.assertEqual(calls.count(recognition.TOKEN_URL),1)
        self.assertEqual(calls.count(recognition.HANDWRITING_URL),2)

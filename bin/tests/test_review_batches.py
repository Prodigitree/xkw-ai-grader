import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from PIL import Image
from storage import Archive
from review_batches import new_batch,save_batch,load_batch,list_batches
from website_review import run_website_review


class BatchTests(unittest.TestCase):
    def test_same_batch_replaces_file_and_new_batch_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);a=Archive(root/'data'/'grading.db')
            b=new_batch('0—1分','q','task')
            first=save_batch(a,root,b,[{'serial':1},{'serial':2}])
            second=save_batch(a,root,b,[{'serial':3}])
            self.assertEqual(first['file'],second['file'])
            self.assertEqual(load_batch(root,second)['records'],[{'serial':3}])
            other=save_batch(a,root,new_batch('6分复查','q','task'),[{'serial':4}])
            self.assertNotEqual(second['file'],other['file'])
            self.assertEqual(len(list_batches(a)),2)
            self.assertTrue((root/first['file']).is_file())

    def test_empty_rerun_does_not_erase_previous_batch(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);a=Archive(root/'data'/'grading.db');e=a.create_exam('测试');qid=a.save_question(e,'8',prompt='题干',rubric='标准',max_score=6)
            b=new_batch('低分复查',qid,'task123');save_batch(a,root,b,[{'serial':1,'decision':'maintain'}])
            browser=Mock();browser.driver.current_url='https://yuejuan.xkw.com/exam/marking/task/review/task123'
            args={'archive':a,'question':a.question(qid),'profile':{},'root':str(root),'total':1700,'roi':[0,0,1,1],'batch':b}
            with patch('website_review.collect_review',return_value={'captured':0,'skipped':1,'pages':1}):
                summary=run_website_review(browser,args,lambda *a:None,lambda:False)
            self.assertTrue(summary['kept_previous'])
            self.assertEqual(len(load_batch(root,list_batches(a)[0])['records']),1)

    def test_wrong_task_is_rejected_before_overwriting(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);a=Archive(root/'data'/'grading.db')
            b=new_batch('旧批','q','old');saved=save_batch(a,root,b,[{'serial':1}])
            browser=Mock();browser.driver.current_url='https://yuejuan.xkw.com/exam/marking/task/review/new'
            args={'archive':a,'question':{'question_id':'q'},'profile':{},'root':str(root),'total':1700,'batch':b}
            with self.assertRaisesRegex(ValueError,'任务与所选批次不同'):run_website_review(browser,args,lambda *a:None,lambda:False)
            self.assertEqual(load_batch(root,saved)['records'],[{'serial':1}])


if __name__=='__main__':unittest.main()

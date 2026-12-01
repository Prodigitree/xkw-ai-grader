import copy
import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from PIL import Image
from browser import Browser
from review_capture import collect_review
from website_review import validate_review,run_website_review,judge_review
from storage import Archive


def result(decision='maintain',proposed=None,issue='none'):
    return {'decision':decision,'proposed_score':proposed,'issue':issue,'reason':'有明确卷面依据；未发现需要改动的重大错误','ocr_text':'学生作答'}


class WebsiteReviewTests(unittest.TestCase):
    def test_default_maintain_and_material_change_threshold(self):
        self.assertEqual(validate_review(result(),4,6)['decision'],'maintain')
        with self.assertRaisesRegex(ValueError,'相邻一分'):
            validate_review(result('change',3,'missed_content'),4,6)
        self.assertEqual(validate_review(result('change',2,'missed_content'),4,6)['proposed_score'],2)
        self.assertEqual(validate_review(result('change',1,'mandatory_floor'),0,6)['proposed_score'],1)
        with self.assertRaises(ValueError):validate_review(result('uncertain',None,'missed_content'),3,6)

    def test_already_selected_first_row_is_accepted_on_each_page(self):
        class Driver:
            current_url='https://yuejuan.xkw.com/exam/marking/task/review/123'
            page=1
            def execute_script(self,script,*args):
                if 'currentPage' in script:return self.page
                if 'btn.click()' in script:
                    if self.page==1:self.page=2;return True
                    return False
                return True
        browser=Mock();browser.driver=Driver();image=Image.new('RGB',(100,80));browser.cropped.return_value=image
        def rows(_driver):return [{'serial':browser.driver.page,'question':'二.8','score':'3','row':object()}]
        def capture(_browser,_roi,before,**kw):return image if before is None else None
        events=[]
        with patch('review_capture.parse_review_rows',side_effect=rows),patch('review_capture.stable_capture',side_effect=capture),patch('review_capture.time.sleep'):
            summary=collect_review(browser,[0,0,1,1],'8',lambda *a:events.append(a))
        self.assertEqual(summary['captured'],2)
        self.assertEqual(summary['skipped'],0)
        self.assertEqual([e[2] for e in events if e[0]=='review_sample'],[1,2])

    def test_records_are_persistent_cached_and_never_write_grades(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);archive=Archive(root/'data'/'grading.db')
            eid=archive.create_exam('测试');qid=archive.save_question(eid,'8',prompt='题干',rubric='标准',max_score=6)
            q=archive.question(qid);browser=Mock();browser.driver.execute_script.return_value=1
            args={'archive':archive,'question':q,'profile':{'id':'p','model':'deepseek-flash','base_url':'https://api.deepseek.com'},
                  'api_key':'fake','root':str(root),'roi':[0,0,1,1],'total':1700}
            def collect(_browser,_roi,_number,emit,**kw):
                emit('review_sample','task123',1,'8',4,Image.new('RGB',(100,80)))
                return {'captured':1,'skipped':0,'pages':1}
            with patch('website_review.collect_review',side_effect=collect),patch('website_review.judge_review',return_value=result()) as judge:
                summary=run_website_review(browser,args,lambda *a:None,lambda:False)
                run_website_review(browser,args,lambda *a:None,lambda:False)
            self.assertEqual(judge.call_count,1)
            self.assertEqual(summary['budget'],33)
            with archive.conn() as db:
                self.assertEqual(db.execute('select count(*) from grades').fetchone()[0],0)
                self.assertEqual(db.execute("select count(*) from app_metadata where key like 'website-review-record:%'").fetchone()[0],2)
            browser.submit_score.assert_not_called()

    def test_review_repair_uses_preserve_framework(self):
        def response(raw):
            r=Mock();r.json.return_value={'choices':[{'message':{'content':json.dumps(raw)},'finish_reason':'stop'}]};return r
        profile={'model':'deepseek-flash','base_url':'https://api.deepseek.com'}
        with patch('model_transport.requests.post',side_effect=[response(result('change',3,'missed_content')),response(result())]) as post:
            out=judge_review(Image.new('RGB',(100,80)),4,{'prompt':'题干','rubric':'标准','max_score':6},profile,'fake',lambda:True)
        self.assertEqual(out['decision'],'maintain')
        body=post.call_args.kwargs['json']
        self.assertEqual(body['temperature'],0)
        self.assertIn('网站回评协议',body['messages'][-1]['content'])
        self.assertNotIn('最终score=',body['messages'][-1]['content'])

    def test_personal_average_is_read_from_question_header(self):
        browser=Browser('unused','https://yuejuan.xkw.com')
        browser.driver=Mock();browser.driver.current_url='https://yuejuan.xkw.com/exam/marking/task/mark/123'
        browser.driver.execute_script.return_value={'question_text':'题号：二.8\n个人平均分：3.46分',
                'question_labels':[{'text':'题号：二.8'}],'average_texts':[],'counters':['已批阅量：293 剩余：1450']}
        state=browser.page_state()
        self.assertEqual(state['average'],3.46)
        self.assertEqual(state['average_kind'],'personal')


if __name__=='__main__':unittest.main()

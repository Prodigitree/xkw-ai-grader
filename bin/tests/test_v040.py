import copy
import json
import logging
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from PIL import Image
from grading import validate_score, grade_text, rubric_fingerprint, validate_evidence
from contracts import effective_grade, profile_fingerprint, output_format, validate_ocr
from browser import Browser
from app import App, BrowserWorker
from app_logging import configure_logging, close_logging, current_log_file
from storage import Archive
from model_transport import request_json
from summary_engine import condense,make_report
import requests


def grade(score=3, review=False):
    return {'score':score,'needs_review':review,'review_reason':'key_illegible' if review else 'none','input_status':'answer','reason':'依据充分' if not review else '关键字无法辨认，影响得分',
            'points':[{'criterion':'内容','evidence':'回答','awarded':score,'maximum':6}] if score is not None else []}


class ContractTests(unittest.TestCase):
    def test_strict_types_missing_fields_and_item_arithmetic(self):
        valid=grade()
        # Normalisation adds the adjustments default; arithmetic is recomputed when needed.
        self.assertEqual(validate_score(valid,6),{**valid,'adjustments':[]})
        variants=[]
        for key in valid:
            bad=copy.deepcopy(valid);del bad[key];variants.append(bad)
        for value in ('false',0,1,None):
            variants.append({**valid,'needs_review':value})
        for value in (True,float('nan'),float('inf'),7,-1,1.5):
            variants.append({**valid,'score':value})
        variants.extend([{**valid,'points':[]},{**valid,'points':['依据']},
                         {**valid,'extra':'unexpected'},{**valid,'reason':''}])
        for value in variants:
            with self.subTest(value=value), self.assertRaises(ValueError):validate_score(value,6)

    def test_review_zero_does_not_destroy_original(self):
        result=validate_score(grade(3,True),6)
        self.assertEqual(effective_grade(result),0)
        self.assertEqual(result['score'],3)
        self.assertEqual(effective_grade(validate_score(grade(None,True),6)),0)
        with self.assertRaises(ValueError):validate_score(grade(None,False),6)

    def test_evidence_mismatch_is_recorded_not_fatal(self):
        # The model tidies quotes; that must not discard an otherwise valid grade.
        self.assertEqual(validate_evidence(grade(),'回 答')['score'],3)
        noted=validate_evidence(grade(),'完全不同')
        self.assertEqual(noted['score'],3)
        self.assertIn('points[0].evidence',noted['_evidence_notes']['fields'])

    def test_cache_versions_model_url_and_mode(self):
        profile={'id':'one','provider':'openai_compatible','model':'m','base_url':'https://one.test','enabled':True}
        for key,value in [('model','m2'),('base_url','https://two.test'),('output_mode','json_schema')]:
            self.assertNotEqual(profile_fingerprint(profile),profile_fingerprint({**profile,key:value}))
        q={'prompt':'题目','rubric':'标准','max_score':6,'type':'阅读','notes':'旧','manual_completed':1}
        self.assertEqual(rubric_fingerprint(q),rubric_fingerprint({**q,'notes':'新','manual_completed':99}))
        self.assertNotEqual(rubric_fingerprint(q),rubric_fingerprint({**q,'rubric':'新标准'}))

    def test_optional_strict_schema_and_ocr_boolean(self):
        schema=output_format('json_schema',True)['json_schema']
        self.assertTrue(schema['strict'])
        self.assertIn('ocr_text',schema['schema']['required'])
        self.assertEqual(output_format(),{'type':'json_object'})
        self.assertTrue(validate_ocr({'text':'回答','uncertain':True})['uncertain'])
        with self.assertRaises(ValueError):validate_ocr({'text':'回答','uncertain':'false'})

    def test_bad_capture_is_never_a_provisional_zero(self):
        with self.assertRaises(RuntimeError):validate_score({**grade(None,True),'input_status':'invalid_capture'},6)
        self.assertEqual(effective_grade(validate_score({**grade(0),'points':[],'input_status':'blank'},6)),0)
        with self.assertRaises(ValueError):validate_score({**grade(0,True),'input_status':'blank'},6)

    def test_contract_repair_has_hard_limit_and_does_not_retry_http_errors(self):
        reply=Mock();reply.json.return_value={'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]}
        with patch('model_transport.requests.post',return_value=reply) as post:
            with self.assertRaises(ValueError):
                request_json('https://test.invalid',{'messages':[]},'fake',1,lambda raw:validate_score(raw,6))
            self.assertEqual(post.call_count,2)
        reply.raise_for_status.side_effect=requests.HTTPError('401')
        with patch('model_transport.requests.post',return_value=reply) as post:
            with self.assertRaises(requests.HTTPError):request_json('https://test.invalid',{'messages':[]},'fake',1,lambda raw:raw)
            self.assertEqual(post.call_count,1)

    def test_summary_cannot_invent_case_ids(self):
        valid='a'*32;invented='b'*32
        with patch('summary_engine._completion',return_value={'digest':'摘要','cases':[{'id':invented,'why':'例证'}]}):
            with self.assertRaises(ValueError):condense({'number':'8'},[{'cases':[{'id':valid,'why':'真实'}]}],'fake','model','https://test.invalid')
        with patch('summary_engine._completion',return_value={'report':'例证 '+invented}):
            with self.assertRaises(ValueError):make_report({'number':'8'},[{'cases':[{'id':valid,'why':'真实'}]}],
                {'total':1,'analyzed':1},'fake','model','https://test.invalid')


class BrowserStateTests(unittest.TestCase):
    def browser(self):
        b=Browser('/tmp/profile','https://yuejuan.xkw.com/')
        b.driver=Mock();b.driver.current_url='https://yuejuan.xkw.com/exam/marking/task/mark/123'
        b.driver.execute_script.return_value={'ready':True,'question_text':'第8题（6分）','counters':['已批阅：66 份'],
            'dialogs':[],'messages':[],'loading':False,'navigation':0,'document_token':'doc','answer_regions':1}
        return b

    def test_readonly_state_does_not_use_count_as_id(self):
        b=self.browser();state=b.page_state()
        self.assertEqual(state['completed'],66)
        self.assertEqual(state['question'],'8')
        self.assertNotIn('answer_id',state)
        self.assertEqual(state['kind'],'marking')

    def test_history_navigation_and_document_reload_stop_bound_session(self):
        for key,value in [('navigation',1),('document_token','new-doc'),('question_text','第20题')]:
            b=self.browser();b.bind_current_page('8')
            b.driver.execute_script.return_value={**b.driver.execute_script.return_value,key:value}
            with self.subTest(key=key),self.assertRaises(ValueError):b.check_bound_page()

    def test_loading_is_expected_while_waiting_but_blocks_new_submission(self):
        b=self.browser();b.bind_current_page('8')
        b.driver.execute_script.return_value={**b.driver.execute_script.return_value,'loading':True}
        with self.assertRaises(ValueError):b.check_bound_page()
        self.assertTrue(b.check_bound_page(allow_loading=True)['loading'])

    def test_review_and_wrong_question_cannot_bind(self):
        b=self.browser()
        with self.assertRaises(ValueError):b.bind_current_page('20')
        b.driver.current_url='https://yuejuan.xkw.com/exam/marking/task/review/123'
        with self.assertRaises(ValueError):b.bind_current_page('8')

    def test_cancel_before_click_and_obstruction(self):
        b=self.browser();img=Image.new('RGB',(120,85),'white')
        b._active_roi=(0,0,1,1);b.cropped=lambda _:img
        field=Mock();field.get_attribute.return_value='3';button=Mock()
        b._grading_controls=Mock(return_value=(field,button))
        with self.assertRaisesRegex(ValueError,'停止'):b.submit_score(3,img,6,cancel_check=lambda:False)
        button.click.assert_not_called()


class PersistenceTests(unittest.TestCase):
    def test_review_resolution_and_unresolved_submission_survive_reopen(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);a=Archive(root/'data/grading.db',root/'backups')
            e=a.create_exam('试卷');q=a.save_question(e,'8',max_score=6)
            aid=a.add_answer('s','试卷','8','hash','images/one.png',q)
            result=grade(3,True);result['_page_context']={'completed':66}
            a.add_grade(aid,result,'m','digest',6)
            a.observe_score(aid,0,'submission_prepared')
            self.assertEqual(len(a.unresolved_submissions()),1)
            a.observe_score(aid,0,'auto_submit_clicked_unverified')
            self.assertEqual(a.progress(q)['unconfirmed_submit'],1)
            b=Archive(a.db,root/'backups');record=b.review_queue()[0]
            self.assertEqual(record['model_score'],3)
            self.assertEqual(json.loads(record['result'])['_page_context']['completed'],66)
            b.put_metadata('review:'+str(record['grade_id']),{'final_score':4,'platform_confirmed':False})
            self.assertEqual(b.review_queue()[0]['resolution']['final_score'],4)
            b.observe_score(aid,0,'next_ready_with_platform_evidence')
            self.assertEqual(b.unresolved_submissions(),[])
            with b.conn() as db:self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],5)
            self.assertEqual(list((root/'backups').glob('*')),[])

    def test_log_redacts_sensitive_url_and_releases_handle(self):
        with tempfile.TemporaryDirectory() as td:
            logger=configure_logging(td)
            logger.error('Request https://example.test/auth?client_secret=topsecret&access_token=tokenvalue')
            path=current_log_file();close_logging()
            value=path.read_text(encoding='utf-8')
            self.assertNotIn('topsecret',value);self.assertNotIn('tokenvalue',value)
            path.unlink()

    def test_broken_settings_are_not_overwritten(self):
        import preferences
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'settings.json';path.write_text('{broken',encoding='utf-8')
            with patch.object(preferences,'SETTINGS',path),self.assertRaises(ValueError):preferences.load_config()
            self.assertEqual(path.read_text(encoding='utf-8'),'{broken')


class MainPipelineTests(unittest.TestCase):
    def test_forced_rerun_bypasses_cache_and_preserves_review_original(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);archive=Archive(root/'data/grading.db',root/'backups')
            eid=archive.create_exam('试卷');qid=archive.save_question(eid,'8',max_score=6,prompt='题目',rubric='内容给分')
            aid=archive.add_answer('s','试卷','8','hash','images/one.png',qid)
            ui=App.__new__(App);ui.archive=archive;ui.exam_id=eid;ui.current_answer=aid
            ui.current_img=Image.new('RGB',(120,80),'white');ui.current_generation=1;ui.capture_page_state={'completed':66}
            ui.in_flight=set();ui.cloud_var=Mock();ui.cloud_var.get.return_value=True
            ui.cloud_authorized=threading.Event();ui.task_epoch=0;ui.stop_flag=False
            ui.question_var=Mock();ui.question_var.get.return_value='8';ui.status_var=Mock();ui._set_phase=Mock();ui.logger=Mock();ui.events=queue.Queue()
            profile={'id':'p','name':'测试API','provider':'openai_compatible','model':'vision','base_url':'https://test.invalid','enabled':True}
            ui.api_store=Mock();ui.api_store.credential_ready.return_value=profile;ui.api_store.secret.return_value='fake';ui.api_store.selected={'grading':'p'}
            result={**grade(3,True),'ocr_text':'回答'}
            with patch('app.grade_image',side_effect=lambda *a,**k:copy.deepcopy(result)) as network,\
                 patch('app.threading.Thread',side_effect=lambda target,**kw:SimpleNamespace(start=target)):
                ui.process_current();ui.in_flight.clear()
                ui.process_current();ui.in_flight.clear()
                self.assertEqual(network.call_count,1)
                ui.process_current(force=True)
                self.assertEqual(network.call_count,2)
            self.assertEqual(archive.review_queue()[0]['model_score'],3)
            self.assertEqual(archive.review_queue()[0]['submission'],None)

    def test_late_result_cannot_update_current_paper(self):
        ui=App.__new__(App);ui.events=queue.Queue();ui.current_generation=2;ui.current_answer='new';ui.stop_flag=True
        ui.events.put(('grade_done','old',1,grade(),1))
        ui.score_var=Mock();ui.archive=Mock();ui.in_flight=set()
        ui.drain_events()
        ui.score_var.set.assert_not_called();ui.archive.observe_score.assert_not_called()

    def test_legacy_counter_does_not_limit_continuous_capture(self):
        ui=App.__new__(App);ui.events=queue.Queue();ui.events.put(('capture','image','session',{}));ui.stop_flag=True
        ui.auto_submit_armed=True;ui.auto_remaining=0
        ui.disarm_auto_submit=Mock();ui.command=Mock();ui.on_capture=Mock();ui.status_var=Mock();ui._set_phase=Mock()
        ui.drain_events()
        ui.on_capture.assert_called_once_with('image','session',{})
        ui.command.assert_not_called()


class SequentialSubmissionTests(unittest.TestCase):
    def worker(self,root):
        worker=BrowserWorker(queue.Queue(),queue.Queue(),{'roi':[0,0,1,1]})
        worker.browser=Mock();worker.auto_authorized.set();worker.monitoring=True
        return worker

    def test_only_submit_current_then_capture_next_with_platform_evidence(self):
        with tempfile.TemporaryDirectory() as td,patch('app.DATA_DIR',Path(td)),patch('app.time.sleep'):
            worker=self.worker(td)
            before={'kind':'marking','completed':66,'messages':[],'dialogs':[]}
            after={**before,'completed':67}
            worker.browser.check_bound_page.side_effect=[before,after,after]
            worker.browser.answer_image.return_value=Image.new('RGB',(120,80),'black')
            worker.handle('submit_ai',(3,Image.new('RGB',(120,80),'white'),6,'a',1))
            events=[]
            while not worker.events.empty():events.append(worker.events.get_nowait())
            names=[e[0] for e in events]
            self.assertLess(names.index('submit_clicked'),names.index('submit_next_displayed'))
            self.assertLess(names.index('submit_next_displayed'),names.index('capture'))
            worker.browser.submit_score.assert_called_once()
            self.assertFalse(worker.browser.driver.find_element.called)
            self.assertTrue(list((Path(td)/'diagnostics').glob('browser_trace_*.json')))

    def test_no_skip_and_no_automatic_retry_when_feedback_unknown(self):
        with tempfile.TemporaryDirectory() as td,patch('app.DATA_DIR',Path(td)),patch('app.time.sleep'),\
             patch('app.time.monotonic',side_effect=[0,1,20]):
            worker=self.worker(td)
            state={'kind':'marking','completed':66,'messages':[],'dialogs':[]}
            worker.browser.check_bound_page.return_value=state
            worker.browser.answer_image.return_value=Image.new('RGB',(120,80),'black')
            worker.handle('submit_ai',(3,Image.new('RGB',(120,80),'white'),6,'a',1))
            names=[]
            while not worker.events.empty():names.append(worker.events.get_nowait()[0])
            self.assertIn('submission_warning',names);self.assertNotIn('capture',names)
            worker.browser.submit_score.assert_called_once()
            self.assertFalse(worker.monitoring)

    def test_stopped_queue_cannot_submit(self):
        worker=self.worker(None);worker.auto_authorized.clear()
        worker.handle('submit_ai',(0,None,6,'a',1))
        worker.browser.submit_score.assert_not_called()

    def test_stop_during_three_second_preview_cancels_submission(self):
        worker=self.worker(None)
        with patch('app.time.sleep',side_effect=lambda _:worker.auto_authorized.clear()) as pause:
            worker.handle('submit_ai',(3,None,6,'a',1))
        pause.assert_called_once_with(.2)
        worker.browser.submit_score.assert_not_called()
        worker.browser.check_bound_page.assert_not_called()


if __name__=='__main__':unittest.main()

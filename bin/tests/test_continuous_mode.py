import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from PIL import Image
from app import App
from grading import rubric_fingerprint


class Value:
    def __init__(self,value):self.value=value
    def get(self):return self.value
    def set(self,value):self.value=value


class ContinuousTests(unittest.TestCase):
    def test_cloud_confirmation_once_and_cancel_sends_nothing(self):
        ui=App.__new__(App);ui.root=Mock();ui.cloud_var=Value(False);ui.cloud_authorized=threading.Event()
        with patch('app.messagebox.askyesno',return_value=True) as ask:
            self.assertTrue(ui.confirm_cloud_processing());self.assertTrue(ui.confirm_cloud_processing())
        self.assertEqual(ask.call_count,1)
        self.assertTrue(ui.cloud_authorized.is_set())
        ui.cloud_var.set(False);ui.cloud_authorized.clear()
        with patch('app.messagebox.askyesno',return_value=False):self.assertFalse(ui.confirm_cloud_processing())
        self.assertFalse(ui.cloud_authorized.is_set())

    def test_auto_start_has_one_confirmation_and_no_limit(self):
        ui=App.__new__(App);ui.root=Mock();ui.archive=Mock();ui.archive.unresolved_submissions.return_value=[]
        ui.archive.get_question_by_number.return_value={'prompt':'题目','rubric':'标准','max_score':6}
        ui.current_img=Image.new('RGB',(100,80));ui.cfg={'roi':[0,0,1,1]};ui.api_store=Mock()
        ui.exam_id=1;ui.question_var=Value('8');ui.cloud_var=Value(False);ui.cloud_authorized=threading.Event()
        ui.worker=SimpleNamespace(auto_authorized=threading.Event())
        for field in ('logger','submission_var','mode_var','mode_changed','command','status_var'):setattr(ui,field,Mock())
        with patch('app.messagebox.askyesno',return_value=True) as ask:ui.arm_auto_submit()
        self.assertEqual(ask.call_count,1);self.assertTrue(ui.auto_submit_armed)
        self.assertIsNone(ui.auto_remaining);self.assertTrue(ui.cloud_var.get())

    def test_six_results_continue_to_submit(self):
        ui=App.__new__(App);ui.events=queue.Queue();ui.stop_flag=True;ui.archive=Mock();ui.exam_id=1
        q={'prompt':'题干','rubric':'标准','max_score':6};ui.archive.get_question_by_number.return_value=q
        ui.question_var=Value('8');ui.auto_submit_armed=True;ui.auto_remaining=None;ui.auto_submit_pending=set()
        ui.current_img=Image.new('RGB',(100,80));ui.ocr=Mock();ui.ocr.get.return_value='学生作答'
        # This test covers six already-completed single passes; double grading is
        # exercised separately in test_double_grading and its integration checks.
        ui.double_pass=False
        for field in ('logger','score_var','replace_text','reason','status_var','_set_phase','update_progress','command','process_current'):setattr(ui,field,Mock())
        for i in range(6):
            ui.current_answer=str(i);ui.current_generation=i
            result={'score':3,'needs_review':False,'reason':'有效','points':[],'adjustments':[],'_rubric':rubric_fingerprint(q)}
            ui.events.put(('grade_done',str(i),i,result,1));ui.drain_events()
        self.assertEqual(sum(c.args[0]=='submit_ai' for c in ui.command.call_args_list),6)
        self.assertTrue(ui.auto_submit_armed)


if __name__=='__main__':unittest.main()

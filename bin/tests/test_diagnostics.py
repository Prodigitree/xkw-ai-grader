import logging
import tempfile
import unittest
import queue
from pathlib import Path
from unittest.mock import Mock

from app import BrowserWorker
from app_logging import configure_logging,get_logger,current_log_file,close_logging


class DiagnosticTests(unittest.TestCase):
    def test_read_only_diagnostic_does_not_arm_or_monitor(self):
        c=queue.Queue();e=queue.Queue()
        worker=BrowserWorker(c,e,{'website':'https://yuejuan.xkw.com','roi':[0,0,1,1]})
        stub=Mock()
        stub.check_auto_submit_controls.return_value='唯一定位成功'
        worker.browser=stub
        self.assertFalse(worker.auto_authorized.is_set())
        self.assertFalse(worker.monitoring)
        worker.handle('diagnose_submit',None)
        self.assertEqual(e.get_nowait()[0],'submit_diagnostic')
        self.assertFalse(worker.monitoring)
        self.assertFalse(worker.auto_authorized.is_set())
        stub.submit_score.assert_not_called()
        stub.check_auto_submit_controls.assert_called_once()

    def test_failing_diagnostic_does_not_start_monitor(self):
        worker=BrowserWorker(queue.Queue(),queue.Queue(),{'website':'https://yuejuan.xkw.com'})
        stub=Mock();stub.check_auto_submit_controls.side_effect=ValueError('未找到按钮')
        worker.browser=stub
        worker.handle('diagnose_submit',None)
        name,message=worker.events.get_nowait()
        self.assertEqual(name,'submit_diagnostic')
        self.assertIn('未找到按钮',message)
        self.assertFalse(worker.monitoring)

    def test_log_file_persists_under_data(self):
        with tempfile.TemporaryDirectory() as td:
            logger=configure_logging(td)
            logger.info('OCR耗时2.0s')
            for handler in logger.handlers:
                handler.flush()
            expected=current_log_file()
            self.assertEqual(expected.parent,Path(td)/'data'/'logs')
            self.assertRegex(expected.name,r'^app_\d{8}_\d{6}_\d+\.log$')
            self.assertTrue(expected.is_file())
            self.assertIn('OCR耗时2.0s',expected.read_text(encoding='utf8'))
            close_logging()

    def test_new_session_does_not_append_to_old_log(self):
        with tempfile.TemporaryDirectory() as td:
            logger=configure_logging(td)
            first=current_log_file()
            logger.info('first run marker')
            logger=configure_logging(td)
            second=current_log_file()
            logger.info('second run marker')
            self.assertNotEqual(first,second)
            self.assertIn('first run marker',first.read_text(encoding='utf8'))
            self.assertNotIn('second run marker',first.read_text(encoding='utf8'))
            self.assertIn('second run marker',second.read_text(encoding='utf8'))
            close_logging()

if __name__=='__main__':unittest.main()

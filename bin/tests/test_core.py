"""Run: python -m unittest discover -s tests -v  (from bin directory)."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from PIL import Image,ImageDraw
from browser import FrameTracker,is_allowed_url
from grading import validate_score
from storage import Archive
from summary_engine import chunk_answers, estimate_batches


class CoreTests(unittest.TestCase):
    def test_allowed_sites(self):
        self.assertTrue(is_allowed_url('https://yuejuan.xkw.com/'))
        self.assertFalse(is_allowed_url('https://evil.xkw.com.notreally.net/'))

    def test_score_validation(self):
        self.assertEqual(validate_score({'score':4,'reason':'合理','needs_review':False,'review_reason':'none','input_status':'answer','points':[{'criterion':'有效回答','evidence':'回答','awarded':4,'maximum':6}]},6)['score'],4)
        for value in (7,-1,True,float('nan')):
            with self.assertRaises(ValueError):validate_score({'score':value},6)

    def test_frame_tracker(self):
        a=Image.new('RGB',(800,400),'white');b=a.copy()
        ImageDraw.Draw(b).rectangle((0,0,420,180),fill='black')
        tracker=FrameTracker()
        self.assertIsNone(tracker.put(a));self.assertIsNotNone(tracker.put(a))
        self.assertIsNone(tracker.put(b));self.assertIsNotNone(tracker.put(b))

    def test_exam_question_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);a=Archive(root/'data'/'grading.db',root/'backups')
            eid=a.create_exam('期中语文','一年级')
            q1=a.save_question(eid,'8','阅读理解','赏析','题干','宽松但有依据',6,'注意等效表达')
            q2=a.save_question(eid,'20','病句修改','病句','题干20','保留原意',3)
            self.assertEqual(len(a.questions(eid)),2)
            ident=a.add_answer('session','期中语文','8','hash',root/'a.png',q1)
            a.save_ocr(ident,'学生答案原文')
            a.add_grade(ident,{'score':4,'reason':'语义有效','needs_review':False},'test','abc',6)
            a.observe_score(ident,'5','unconfirmed_submit_click')
            a.set_answer_notes(ident,'值得复核')
            self.assertEqual(a.analysis_answers(q1)[0][1],'学生答案原文')
            self.assertEqual(a.analysis_answers(q2),[])
            a.edit_exam(eid,'语文期中考试','新备注')
            self.assertEqual(a.detail(ident)[0],'语文期中考试')
            self.assertEqual(a.question(q1)['notes'],'注意等效表达')
            self.assertEqual(a.answer_counts(q1),(1,1,1))
            sid=a.create_summary(q1,1,'test')
            a.add_summary_batch(sid,1,[ident],{'themes':['示例']})
            a.finish_summary(sid,'测试报告')
            self.assertEqual(a.summaries(q1)[0][5],'测试报告')
            a.update_summary_notes(sid,'教师复核意见')
            self.assertEqual(a.summaries(q1)[0][6],'教师复核意见')
            dest=root/'out.csv'
            self.assertEqual(a.export_csv(dest),1)
            self.assertIn('学生答案原文',dest.read_text(encoding='utf-8-sig'))
            a.archive_exam(eid)
            self.assertEqual(a.exams(),[])
            self.assertEqual(len(a.exams(True)),1)
            a.backup(root/'backups'/'manual.db')
            self.assertTrue((root/'backups'/'manual.db').exists())

    def test_legacy_migration_creates_backup_and_retains_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);data=root/'data';data.mkdir();target=data/'grading.db'
            con=sqlite3.connect(target)
            con.executescript('''
            CREATE TABLE answers(answer_id TEXT PRIMARY KEY,session_id TEXT NOT NULL,exam TEXT NOT NULL,
                question TEXT NOT NULL,image_sha256 TEXT NOT NULL,image_path TEXT NOT NULL,
                ocr_text TEXT DEFAULT '',ocr_status TEXT DEFAULT 'pending',created_at TEXT NOT NULL);
            CREATE TABLE grades(grade_id INTEGER PRIMARY KEY AUTOINCREMENT,
                answer_id TEXT NOT NULL,score REAL,max_score REAL,rationale TEXT,details_json TEXT,
                model TEXT,rubric_digest TEXT,needs_review INTEGER DEFAULT 1,created_at TEXT NOT NULL);
            CREATE TABLE observed_scores(observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                answer_id TEXT NOT NULL,value TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL);
            INSERT INTO answers VALUES('A01','S01','老考试','8','sha','old.png','旧OCR原文','ok','2026-10-22');
            INSERT INTO grades(answer_id,score,max_score,rationale,details_json,model,rubric_digest,created_at)
              VALUES('A01',4,6,'旧原因','{"score":4}', 'model','hash','2026-10-22');
            ''')
            con.commit();con.close()
            a=Archive(target,root/'backups')
            self.assertEqual(a.get_ocr('A01'),'旧OCR原文')
            self.assertTrue(list((root/'backups').glob('pre_v05_*.db')))
            eid=a.exams()[0][0];q=a.questions(eid)[0][0]
            self.assertEqual(a.analysis_answers(q)[0][0],'A01')
            self.assertEqual(a.get_grade('A01','model','hash')['score'],4)
            with a.conn() as con:
                self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0],5)
            self.assertEqual(len(list((root/'backups').glob('pre_v05_*.db'))),1)
            Archive(target,root/'backups')
            self.assertEqual(len(list((root/'backups').glob('pre_v05_*.db'))),1)

    def test_question_scoped_summary_with_stub_model(self):
        from unittest.mock import patch
        from summary_engine import run_summary
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);archive=Archive(root/'data'/'grading.db',root/'backups')
            exam=archive.create_exam('本次考试')
            q8=archive.save_question(exam,'8','阅读理解','分析','语文题','参照评分标准',6)
            q20=archive.save_question(exam,'20','病句修改','修病句','题目','原则',3)
            for idx in range(48):
                aid=archive.add_answer('s','本次考试','8','hash',root/'img.png',q8)
                archive.save_ocr(aid,f'第八题学生答案-{idx}')
            other=archive.add_answer('s','本次考试','20','hash',root/'img2.png',q20)
            archive.save_ocr(other,'第20题敏感测试文本')
            seen=[]
            def fake_batch(q,batch,*args):
                seen.extend(x['text'] for x in batch)
                return {'themes':['测试'], 'errors':[], 'valid_variants':[], 'cases':[], 'caveats':[]}
            with patch('summary_engine.analyze_batch',side_effect=fake_batch) as ab, \
                 patch('summary_engine.make_report',return_value='# 纯模拟报告') as report:
                sid=run_summary(archive,archive.question(q8),'FAKE','fake-model','https://example.org')
            self.assertEqual(len(seen),48)
            self.assertTrue(all('第八题' in v for v in seen))
            self.assertFalse(any('第20题' in v for v in seen))
            self.assertGreaterEqual(ab.call_count,2)
            self.assertIn('纯模拟报告',archive.summaries(q8)[0][5])
            self.assertEqual(archive.summaries(q20),[])

    def test_rename_survives_stale_config_and_app_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/'data'/'grading.db'
            a=Archive(db,root/'backups')
            cfg={'exam':'旧试卷名称','questions':{'8':{'type':'阅读理解','max_score':6,'prompt':'原题','rubric':'原细则'}}}
            original=a.import_legacy_config(cfg)
            self.assertEqual(len(a.exams()),1)
            question=a.get_question_by_number(original,'8')
            aid=a.add_answer('s','旧试卷名称','8','sha','test.png',question['question_id'])
            a.save_ocr(aid,'保留的OCR原文')
            a.edit_exam(original,'新试卷名称','新版备注')
            b=Archive(db,root/'backups')
            b.import_legacy_config(cfg)
            b.import_legacy_config(cfg)
            self.assertEqual([(e[0],e[1]) for e in b.exams()],[(original,'新试卷名称')])
            self.assertEqual(b.get_ocr(aid),'保留的OCR原文')
            self.assertEqual(b.question(question['question_id'])['exam'],'新试卷名称')

    def test_progress_targets_are_separate_from_unconfirmed_clicks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); a=Archive(root/'grading.db')
            eid=a.create_exam('测验')
            qid=a.save_question(eid,'8',max_score=6,target_count=1742)
            p=a.progress(qid)
            self.assertEqual(p['target'],1742)
            self.assertIsNone(p['manual_completed'])
            aid=a.add_answer('s','测验','8','sha','img.png',qid)
            a.save_ocr(aid,'一段原文')
            a.observe_score(aid,'5','unconfirmed_submit_click')
            self.assertEqual(a.progress(qid)['unconfirmed_submit'],1)
            self.assertIsNone(a.progress(qid)['manual_completed'])
            a.save_question(eid,'8',max_score=6,qid=qid,target_count=1742,manual_completed=320)
            self.assertEqual(a.progress(qid)['manual_completed'],320)
            self.assertEqual(a.question(qid)['target_count'],1742)
            for bad in (-1,-4):
                with self.assertRaises(ValueError):
                    a.save_question(eid,'8',max_score=6,qid=qid,target_count=bad)

    def test_existing_v02_db_backed_up_and_updated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); path=root/'data'/'grading.db'
            a=Archive(path,root/'backups')
            eid=a.create_exam('旧版已有试卷')
            qid=a.save_question(eid,'8',max_score=6)
            aid=a.add_answer('s','旧版已有试卷','8','sha','img.png',qid)
            a.save_ocr(aid,'一条旧答案')
            with a.conn() as db:
                db.execute('PRAGMA user_version=2')
            b=Archive(path,root/'backups')
            self.assertTrue(list((root/'backups').glob('pre_v05_*.db')))
            self.assertEqual(b.get_ocr(aid),'一条旧答案')
            self.assertEqual(b.question(qid)['target_count'],0)
            with b.conn() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],5)
            n=len(list((root/'backups').glob('pre_v05_*.db')))
            Archive(path,root/'backups')
            self.assertEqual(len(list((root/'backups').glob('pre_v05_*.db'))),n)

    def test_batching_only_provided_q(self):
        rows=[(f'id{x}', '一二三四五六七八九十'*30) for x in range(130)]
        batches=chunk_answers(rows,max_items=35,max_chars=2000)
        self.assertEqual(sum(map(len,batches)),130)
        self.assertGreater(len(batches),4)
        self.assertEqual(estimate_batches(rows),len(chunk_answers(rows)))
        self.assertEqual({x['id'] for b in batches for x in b},{x[0] for x in rows})


if __name__=='__main__':unittest.main()

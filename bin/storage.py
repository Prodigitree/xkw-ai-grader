"""Local SQLite persistence. Existing v0.1 grading.db is preserved and migrated.

All SQL inputs are parameterized. No student answer is transmitted by this module.
"""
import csv
from contextlib import contextmanager, closing
import json
import shutil
import sqlite3
import uuid
import math
from datetime import datetime, timezone
from pathlib import Path


def stamp():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def new_id():
    return uuid.uuid4().hex


class Archive:
    def __init__(self, db_path, backup_dir=None):
        path = Path(db_path)
        self.db = path if path.suffix.lower() in ('.db', '.sqlite', '.sqlite3') else path / 'grading.db'
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self.backup_dir = Path(backup_dir) if backup_dir else self.db.parent.parent / 'backups'
        self.init()

    @contextmanager
    def conn(self):
        conn = sqlite3.connect(self.db, timeout=20)
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=20000')
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _columns(conn, table):
        return {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}

    def init(self):
        existing = self.db.exists() and self.db.stat().st_size > 0
        with self.conn() as db:
            ver = db.execute('PRAGMA user_version').fetchone()[0]
        if ver > 5:
            raise RuntimeError(f'数据库版本 {ver} 高于当前程序支持的 v5，请升级程序，不能用旧版覆盖。')
        # Back up pre-existing databases once, BEFORE any schema changes.
        if existing and ver < 5:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            target = self.backup_dir / f'pre_v05_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:4]}.db'
            self.backup(target)
        with self.conn() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS answers (
                    answer_id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                    exam TEXT NOT NULL, question TEXT NOT NULL,
                    image_sha256 TEXT NOT NULL, image_path TEXT NOT NULL,
                    ocr_text TEXT DEFAULT '', ocr_status TEXT DEFAULT 'pending',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS grades (
                    grade_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    answer_id TEXT NOT NULL REFERENCES answers(answer_id),
                    score REAL, max_score REAL, rationale TEXT, details_json TEXT,
                    model TEXT, rubric_digest TEXT, rubric_snapshot TEXT,
                    needs_review INTEGER DEFAULT 1, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observed_scores (
                    observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    answer_id TEXT NOT NULL REFERENCES answers(answer_id),
                    value TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS exams (
                    exam_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
                    notes TEXT NOT NULL DEFAULT '', archived INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS questions (
                    question_id TEXT PRIMARY KEY, exam_id TEXT NOT NULL REFERENCES exams(exam_id),
                    number TEXT NOT NULL, qtype TEXT NOT NULL DEFAULT '主观题',
                    title TEXT NOT NULL DEFAULT '', prompt TEXT NOT NULL DEFAULT '',
                    rubric TEXT NOT NULL DEFAULT '', max_score REAL NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    UNIQUE(exam_id, number)
                );
                CREATE TABLE IF NOT EXISTS app_metadata (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS summaries (
                    summary_id TEXT PRIMARY KEY, question_id TEXT NOT NULL REFERENCES questions(question_id),
                    status TEXT NOT NULL, answer_count INTEGER NOT NULL, model TEXT NOT NULL,
                    report TEXT DEFAULT '', notes TEXT DEFAULT '', error TEXT DEFAULT '',
                    created_at TEXT NOT NULL, completed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS summary_batches (
                    batch_id TEXT PRIMARY KEY, summary_id TEXT NOT NULL REFERENCES summaries(summary_id),
                    batch_index INTEGER NOT NULL, answer_ids_json TEXT NOT NULL,
                    analysis_json TEXT NOT NULL, created_at TEXT NOT NULL,
                    UNIQUE(summary_id, batch_index)
                );
            ''')
            db.executescript("""
                CREATE TABLE IF NOT EXISTS calibration_samples (
                    sample_id TEXT PRIMARY KEY,
                    question_id TEXT NOT NULL REFERENCES questions(question_id),
                    task_key TEXT NOT NULL, review_serial INTEGER NOT NULL,
                    teacher_score REAL NOT NULL, image_sha256 TEXT NOT NULL,
                    image_path TEXT NOT NULL, ocr_text TEXT DEFAULT '',
                    ocr_status TEXT NOT NULL DEFAULT 'pending',
                    collected_at TEXT NOT NULL,
                    UNIQUE(question_id,task_key,review_serial)
                );
                CREATE TABLE IF NOT EXISTS calibration_grades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sample_id TEXT NOT NULL REFERENCES calibration_samples(sample_id),
                    model TEXT NOT NULL, rubric_digest TEXT NOT NULL,
                    ai_score REAL, reason TEXT NOT NULL DEFAULT '',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    ocr_seconds REAL, ai_seconds REAL, created_at TEXT NOT NULL,
                    UNIQUE(sample_id,model,rubric_digest)
                );
            """)
            db.execute('''CREATE TABLE IF NOT EXISTS ocr_history (
                answer_id TEXT NOT NULL REFERENCES answers(answer_id),
                profile_id TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(answer_id,profile_id))''')
            if ver < 5:
                db.execute('''INSERT OR IGNORE INTO ocr_history(answer_id,profile_id,text,created_at)
                    SELECT answer_id,'legacy',ocr_text,created_at FROM answers
                    WHERE ocr_status='ok' AND TRIM(ocr_text) != '' ''')
            if 'rubric_snapshot' not in self._columns(db, 'grades'):
                db.execute('ALTER TABLE grades ADD COLUMN rubric_snapshot TEXT')
            if 'question_id' not in self._columns(db, 'answers'):
                db.execute('ALTER TABLE answers ADD COLUMN question_id TEXT')
            if 'target_count' not in self._columns(db, 'questions'):
                db.execute('ALTER TABLE questions ADD COLUMN target_count INTEGER NOT NULL DEFAULT 0')
            if 'manual_completed' not in self._columns(db, 'questions'):
                db.execute('ALTER TABLE questions ADD COLUMN manual_completed INTEGER DEFAULT NULL')
            if 'notes' not in self._columns(db, 'answers'):
                db.execute("ALTER TABLE answers ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
            # Associate pre-existing answer records without deleting or rewriting text.
            for exam, number in db.execute('SELECT DISTINCT exam,question FROM answers').fetchall():
                eid = self._ensure_exam(db, exam)
                qid = self._ensure_question(db, eid, number)
                db.execute('''UPDATE answers SET question_id=?
                              WHERE exam=? AND question=? AND (question_id IS NULL OR question_id='')''',
                           (qid, exam, number))
            db.execute('CREATE INDEX IF NOT EXISTS idx_answers_question ON answers(question_id,created_at)')
            db.execute('CREATE INDEX IF NOT EXISTS idx_grades_answer ON grades(answer_id)')
            db.execute('CREATE INDEX IF NOT EXISTS idx_batches_summary ON summary_batches(summary_id,batch_index)')
            db.execute('CREATE INDEX IF NOT EXISTS idx_cal_samples_question ON calibration_samples(question_id,review_serial)')
            db.execute('PRAGMA user_version=5')

    def _ensure_exam(self, db, name):
        row = db.execute('SELECT exam_id FROM exams WHERE name=?', (name,)).fetchone()
        if row: return row[0]
        eid = new_id()
        db.execute('INSERT INTO exams(exam_id,name,created_at,updated_at) VALUES(?,?,?,?)',
                   (eid,name,stamp(),stamp()))
        return eid

    def _ensure_question(self, db, exam_id, number):
        row = db.execute('SELECT question_id FROM questions WHERE exam_id=? AND number=?', (exam_id,number)).fetchone()
        if row: return row[0]
        qid = new_id()
        db.execute('INSERT INTO questions(question_id,exam_id,number,created_at,updated_at) VALUES(?,?,?,?,?)',
                   (qid,exam_id,number,stamp(),stamp()))
        return qid

    def import_legacy_config(self, cfg):
        """One-time import; only enrich matching exam, never recreate renamed exams."""
        with self.conn() as db:
            done=db.execute("SELECT 1 FROM app_metadata WHERE key='legacy_config_imported'").fetchone()
            if done:
                return None
            count=db.execute('SELECT COUNT(*) FROM exams').fetchone()[0]
            eid=None
            exam=str(cfg.get('exam') or '当前语文考试').strip()
            if count == 0:
                eid=self._ensure_exam(db,exam)
            else:
                # Legacy v0.1 answer migration may have created this exam.
                # Match by name for importing missing rubric; NEVER create a
                # different exam from stale settings after an in-UI rename.
                row=db.execute('SELECT exam_id FROM exams WHERE name=?',(exam,)).fetchone()
                eid=row[0] if row else None
            if eid is not None:
                for number,item in cfg.get('questions',{}).items():
                    row=db.execute('SELECT question_id,prompt,rubric,max_score FROM questions WHERE exam_id=? AND number=?',
                                   (eid,str(number))).fetchone()
                    if row is None and count==0:
                        qid=self._ensure_question(db,eid,str(number))
                        row=(qid,'','',0)
                    if row and not row[1] and not row[2] and not row[3]:
                        db.execute('''UPDATE questions SET qtype=?,max_score=?,prompt=?,rubric=?,updated_at=?
                                      WHERE question_id=?''',(
                            item.get('type','主观题'),item.get('max_score',0),
                            item.get('prompt',''),item.get('rubric',''),stamp(),row[0]))
            db.execute("INSERT INTO app_metadata(key,value) VALUES('legacy_config_imported','1')")
            return eid

    def exams(self, include_archived=False):
        with self.conn() as db:
            return db.execute('''SELECT exam_id,name,notes,archived FROM exams
                   WHERE (? OR archived=0) ORDER BY archived,name''',(int(include_archived),)).fetchall()

    def create_exam(self, name, notes=''):
        name = name.strip()
        if not name: raise ValueError('试卷名称不能为空')
        eid=new_id()
        with self.conn() as db:
            db.execute('INSERT INTO exams VALUES(?,?,?,?,?,?)',(eid,name,notes,0,stamp(),stamp()))
        return eid

    def edit_exam(self, eid, name, notes):
        name=name.strip()
        if not name: raise ValueError('试卷名称不能为空')
        with self.conn() as db:
            old=db.execute('SELECT name FROM exams WHERE exam_id=?',(eid,)).fetchone()
            if not old: raise ValueError('试卷不存在')
            db.execute('UPDATE exams SET name=?,notes=?,updated_at=? WHERE exam_id=?', (name,notes,stamp(),eid))
            # Original answer records retain a human-readable exam name for v0.1 compatibility.
            db.execute('UPDATE answers SET exam=? WHERE exam=?', (name,old[0]))

    def archive_exam(self, eid, archived=True):
        with self.conn() as db:
            db.execute('UPDATE exams SET archived=?,updated_at=? WHERE exam_id=?',(int(archived),stamp(),eid))

    def questions(self, eid):
        with self.conn() as db:
            return db.execute('''SELECT question_id,number,qtype,title,max_score,notes,target_count,manual_completed
                                 FROM questions WHERE exam_id=?
                                 ORDER BY CASE WHEN number GLOB '[0-9]*' THEN CAST(number AS INTEGER) ELSE 99999 END,number''',
                              (eid,)).fetchall()

    def question(self, qid):
        with self.conn() as db:
            row=db.execute('''SELECT q.question_id,q.exam_id,q.number,q.qtype,q.title,q.prompt,q.rubric,
                q.max_score,q.notes,e.name,q.target_count,q.manual_completed FROM questions q JOIN exams e ON q.exam_id=e.exam_id
                WHERE q.question_id=?''', (qid,)).fetchone()
        if not row: return None
        keys=('question_id','exam_id','number','type','title','prompt','rubric','max_score','notes','exam','target_count','manual_completed')
        return dict(zip(keys,row))

    def get_question_by_number(self, eid, number):
        with self.conn() as db:
            row=db.execute('SELECT question_id FROM questions WHERE exam_id=? AND number=?',(eid,str(number))).fetchone()
        return self.question(row[0]) if row else None

    def save_question(self, eid, number, qtype='主观题', title='', prompt='', rubric='', max_score=0, notes='', qid=None, target_count=0, manual_completed=None):
        number=str(number).strip()
        if not number: raise ValueError('题号不能为空')
        if max_score is None or not math.isfinite(float(max_score)) or float(max_score)<0 or float(max_score)>100: raise ValueError('满分需在 0~100 之间')
        if str(target_count).strip() == '': target_count=0
        target_count=int(target_count)
        if target_count < 0: raise ValueError('目标份数不能小于0')
        if manual_completed is not None and str(manual_completed).strip() != '':
            manual_completed=int(manual_completed)
            if manual_completed < 0: raise ValueError('人工已批阅份数不能小于0')
        else: manual_completed=None
        with self.conn() as db:
            if qid:
                old=db.execute('SELECT number,exam_id FROM questions WHERE question_id=?',(qid,)).fetchone()
                if not old or old[1]!=eid: raise ValueError('无法编辑所属试卷不同的题目')
                db.execute('''UPDATE questions SET number=?,qtype=?,title=?,prompt=?,rubric=?,max_score=?,notes=?,target_count=?,manual_completed=?,updated_at=?
                              WHERE question_id=?''',(number,qtype,title,prompt,rubric,float(max_score),notes,target_count,manual_completed,stamp(),qid))
                db.execute('UPDATE answers SET question=? WHERE question_id=?',(number,qid))
            else:
                qid=self._ensure_question(db,eid,number)
                db.execute('''UPDATE questions SET qtype=?,title=?,prompt=?,rubric=?,max_score=?,notes=?,target_count=?,manual_completed=?,updated_at=?
                              WHERE question_id=?''',(qtype,title,prompt,rubric,float(max_score),notes,target_count,manual_completed,stamp(),qid))
        return qid

    def add_answer(self, session_id, exam, question, image_sha256, image_path, question_id=None):
        aid=new_id()
        with self.conn() as db:
            if not question_id:
                eid=self._ensure_exam(db,exam)
                question_id=self._ensure_question(db,eid,question)
            db.execute('''INSERT INTO answers(answer_id,session_id,exam,question,image_sha256,image_path,created_at,question_id)
                       VALUES(?,?,?,?,?,?,?,?)''',(aid,session_id,exam,str(question),image_sha256,str(image_path),stamp(),question_id))
        return aid

    def save_ocr(self, aid, text, status='ok', profile_id=None):
        with self.conn() as db:
            db.execute('UPDATE answers SET ocr_text=?,ocr_status=? WHERE answer_id=?',(text,status,aid))
            if profile_id is not None and status=='ok':
                db.execute('''INSERT INTO ocr_history(answer_id,profile_id,text,created_at)
                    VALUES(?,?,?,?) ON CONFLICT(answer_id,profile_id)
                    DO UPDATE SET text=excluded.text,created_at=excluded.created_at''',
                    (aid,str(profile_id),text,stamp()))

    def get_ocr(self, aid, profile_id=None):
        with self.conn() as db:
            if profile_id is not None:
                row=db.execute('SELECT text FROM ocr_history WHERE answer_id=? AND profile_id=?',
                               (aid,str(profile_id))).fetchone()
            else:
                row=db.execute("SELECT ocr_text FROM answers WHERE answer_id=? AND ocr_status='ok'",(aid,)).fetchone()
        return row[0] if row and row[0] else None

    def activate_ocr_profile(self, aid, profile_id):
        """Synchronize the answer's displayed/exported text with the selected cached OCR profile."""
        with self.conn() as db:
            row=db.execute('SELECT text FROM ocr_history WHERE answer_id=? AND profile_id=?',
                           (aid,str(profile_id))).fetchone()
            if row is None:
                raise ValueError('该答卷没有所选 API 的 OCR 缓存')
            db.execute('UPDATE answers SET ocr_text=?,ocr_status=? WHERE answer_id=?',
                       (row[0],'ok',aid))
            return row[0]

    def get_grade(self, aid, model, rubric_digest):
        with self.conn() as db:
            row=db.execute('''SELECT details_json FROM grades WHERE answer_id=? AND model=? AND rubric_digest=?
                              ORDER BY grade_id DESC LIMIT 1''',(aid,model,rubric_digest)).fetchone()
        return json.loads(row[0]) if row else None

    def add_grade(self, aid, result, model, rubric_digest, max_score, question_snapshot=None):
        with self.conn() as db:
            db.execute('''INSERT INTO grades(answer_id,score,max_score,rationale,details_json,model,
                          rubric_digest,rubric_snapshot,needs_review,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)''',
                       (aid,result.get('score'),max_score,result.get('reason',''),json.dumps(result,ensure_ascii=False),
                        model,rubric_digest,json.dumps(question_snapshot or {},ensure_ascii=False),
                        int(bool(result.get('needs_review',True))),stamp()))

    def observe_score(self, aid, value, status='unconfirmed_before_switch'):
        if value is None or value=='':return
        with self.conn() as db:
            db.execute('INSERT INTO observed_scores(answer_id,value,status,created_at) VALUES(?,?,?,?)',(aid,str(value),status,stamp()))

    def put_metadata(self, key, value):
        with self.conn() as db:
            db.execute('INSERT INTO app_metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                       (key,json.dumps(value,ensure_ascii=False)))

    def get_metadata(self, key, default=None):
        with self.conn() as db:
            row=db.execute('SELECT value FROM app_metadata WHERE key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else default

    def review_queue(self):
        with self.conn() as db:
            rows=db.execute('''SELECT a.answer_id,a.exam,a.question,a.created_at,a.image_path,a.ocr_text,
                g.score,g.details_json,g.grade_id,
                (SELECT status FROM observed_scores o WHERE o.answer_id=a.answer_id ORDER BY observation_id DESC LIMIT 1),m.value
                FROM answers a JOIN grades g ON g.grade_id=(SELECT MAX(grade_id) FROM grades WHERE answer_id=a.answer_id)
                LEFT JOIN app_metadata m ON m.key='review:'||g.grade_id
                WHERE g.needs_review=1 ORDER BY a.created_at DESC,a.rowid DESC''').fetchall()
        return [dict(zip(('id','exam','question','created','image','ocr','model_score','result','grade_id','submission'),r),
                     resolution=json.loads(r[10]) if r[10] else {}) for r in rows]

    def unresolved_submissions(self):
        with self.conn() as db:
            return db.execute('''SELECT a.answer_id,a.exam,a.question,o.status FROM answers a
                JOIN observed_scores o ON o.observation_id=(SELECT MAX(observation_id) FROM observed_scores WHERE answer_id=a.answer_id)
                WHERE o.status IN ('submission_prepared','auto_submit_clicked_unverified')''').fetchall()

    def answer_counts(self, qid):
        with self.conn() as db:
            total=db.execute('SELECT COUNT(*) FROM answers WHERE question_id=?',(qid,)).fetchone()[0]
            valid=db.execute("SELECT COUNT(*) FROM answers WHERE question_id=? AND ocr_status='ok' AND TRIM(ocr_text)!=''",(qid,)).fetchone()[0]
            scored=db.execute('''SELECT COUNT(*) FROM answers a WHERE a.question_id=? AND EXISTS
                              (SELECT 1 FROM grades g WHERE g.answer_id=a.answer_id)''',(qid,)).fetchone()[0]
        return total,valid,scored

    def progress(self, qid):
        """Only manually verified count can be called confirmed completed."""
        with self.conn() as db:
            row=db.execute('SELECT target_count,manual_completed FROM questions WHERE question_id=?',(qid,)).fetchone()
            if not row: return None
            total,ocr,scored=self.answer_counts(qid)
            observed=db.execute('''SELECT COUNT(DISTINCT a.answer_id) FROM answers a
                JOIN observed_scores o ON a.answer_id=o.answer_id
                WHERE a.question_id=? AND o.status IN ('unconfirmed_submit_click','auto_submit_clicked_unverified',
                'next_ready_with_platform_evidence','platform_task_finished_observed') ''',(qid,)).fetchone()[0]
        return dict(target=row[0],manual_completed=row[1],captured=total,ocr=ocr,scored=scored,unconfirmed_submit=observed)

    def analysis_answers(self, qid):
        with self.conn() as db:
            return db.execute('''SELECT answer_id,ocr_text FROM answers
                WHERE question_id=? AND ocr_status='ok' AND TRIM(ocr_text)!=''
                ORDER BY created_at,answer_id''',(qid,)).fetchall()

    def create_summary(self, qid, count, model):
        sid=new_id()
        with self.conn() as db:
            db.execute('''INSERT INTO summaries(summary_id,question_id,status,answer_count,model,created_at)
                       VALUES(?,?,?,?,?,?)''',(sid,qid,'running',count,model,stamp()))
        return sid

    def add_summary_batch(self, sid, idx, answer_ids, analysis):
        with self.conn() as db:
            db.execute('''INSERT INTO summary_batches VALUES(?,?,?,?,?,?)''',
                       (new_id(),sid,idx,json.dumps(answer_ids,ensure_ascii=False),json.dumps(analysis,ensure_ascii=False),stamp()))

    def finish_summary(self, sid, report, status='completed', error=''):
        with self.conn() as db:
            db.execute('''UPDATE summaries SET report=?,status=?,error=?,completed_at=? WHERE summary_id=?''',
                       (report,status,error,stamp(),sid))

    def summaries(self, qid):
        with self.conn() as db:
            return db.execute('''SELECT summary_id,created_at,status,answer_count,model,report,notes,error
                                 FROM summaries WHERE question_id=? ORDER BY created_at DESC, rowid DESC''',(qid,)).fetchall()

    def update_summary_notes(self, sid, notes):
        with self.conn() as db:db.execute('UPDATE summaries SET notes=? WHERE summary_id=?',(notes,sid))

    def recent(self, limit=500):
        with self.conn() as db:
            return db.execute('''SELECT a.answer_id,a.exam,a.question,a.created_at,a.ocr_status,
                (SELECT score FROM grades g WHERE g.answer_id=a.answer_id ORDER BY grade_id DESC LIMIT 1)
                FROM answers a ORDER BY a.created_at DESC,a.rowid DESC LIMIT ?''',(limit,)).fetchall()

    def detail(self, aid):
        with self.conn() as db:
            return db.execute('''SELECT a.exam,a.question,a.ocr_text,a.image_path,g.rationale,g.score,a.notes
                 FROM answers a LEFT JOIN grades g ON g.grade_id=(
                 SELECT MAX(grade_id) FROM grades WHERE answer_id=a.answer_id)
                 WHERE a.answer_id=?''',(aid,)).fetchone()

    def set_answer_notes(self, aid, notes):
        with self.conn() as db: db.execute('UPDATE answers SET notes=? WHERE answer_id=?',(notes,aid))

    def backup(self,dest):
        dest=Path(dest)
        dest.parent.mkdir(parents=True,exist_ok=True)
        with self.conn() as src, closing(sqlite3.connect(dest)) as dst:
            src.backup(dst)
            dst.commit()

    def export_csv(self,dest):
        dest=Path(dest)
        with self.conn() as db:
            rows=db.execute('''SELECT a.exam,a.question,a.answer_id,a.created_at,a.ocr_status,a.ocr_text,
                    a.image_path,a.notes,g.score,g.max_score,g.rationale,g.model,g.needs_review,
                    (SELECT value FROM observed_scores o WHERE o.answer_id=a.answer_id ORDER BY observation_id DESC LIMIT 1),
                    (SELECT status FROM observed_scores o WHERE o.answer_id=a.answer_id ORDER BY observation_id DESC LIMIT 1)
                 FROM answers a LEFT JOIN grades g ON g.grade_id=(
                     SELECT MAX(grade_id) FROM grades WHERE answer_id=a.answer_id)
                 ORDER BY a.created_at,a.answer_id''').fetchall()
        with dest.open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.writer(f)
            writer.writerow(['考试','题号','答卷ID','捕获时间','OCR状态','OCR原文','图片路径','答卷备注',
                             'AI建议分','满分','评分理由','模型','需复核','网页分数观测值(未确认)','观测状态'])
            for row in rows:
                safe=["'"+str(v) if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v for v in row]
                writer.writerow(safe)
        return len(rows)

    def upsert_calibration(self, question_id, task_key, serial, teacher_score, image_sha, image_path):
        """Idempotent per review row; never replace previously saved OCR or grades."""
        with self.conn() as db:
            existing=db.execute('SELECT sample_id,image_sha256 FROM calibration_samples WHERE question_id=? AND task_key=? AND review_serial=?',
                                (question_id,task_key,int(serial))).fetchone()
            if existing:
                if existing[1] != image_sha:
                    raise ValueError(f'序号{serial}已有不同图像，未覆盖旧记录，请人工核对')
                db.execute('UPDATE calibration_samples SET teacher_score=? WHERE sample_id=?',
                           (float(teacher_score),existing[0]))
                return existing[0],False
            sid=new_id()
            db.execute('''INSERT INTO calibration_samples
                (sample_id,question_id,task_key,review_serial,teacher_score,image_sha256,image_path,collected_at)
                VALUES(?,?,?,?,?,?,?,?)''',(sid,question_id,str(task_key),int(serial),float(teacher_score),
                image_sha,str(image_path),stamp()))
            return sid,True

    def calibration_rows(self, question_id):
        with self.conn() as db:
            rows=db.execute('''SELECT sample_id,review_serial,teacher_score,image_path,ocr_text,ocr_status,task_key
                FROM calibration_samples WHERE question_id=? ORDER BY task_key,review_serial''',(question_id,)).fetchall()
        return [dict(zip(('sample_id','serial','teacher_score','image_path','ocr_text','ocr_status','task_key'),r)) for r in rows]

    def save_calibration_ocr(self, sample_id, text, status='ok'):
        with self.conn() as db:
            db.execute('UPDATE calibration_samples SET ocr_text=?,ocr_status=? WHERE sample_id=?',
                       (str(text),status,sample_id))

    def add_calibration_grade(self,sample_id,model,rubric_digest,result,ocr_seconds=None,ai_seconds=None):
        with self.conn() as db:
            db.execute('''INSERT INTO calibration_grades
                (sample_id,model,rubric_digest,ai_score,reason,result_json,ocr_seconds,ai_seconds,created_at)
                VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(sample_id,model,rubric_digest) DO UPDATE SET
                ai_score=excluded.ai_score,reason=excluded.reason,result_json=excluded.result_json,
                ocr_seconds=excluded.ocr_seconds,ai_seconds=excluded.ai_seconds,created_at=excluded.created_at''',
                (sample_id,model,rubric_digest,result.get('score'),result.get('reason',''),
                 json.dumps(result,ensure_ascii=False),ocr_seconds,ai_seconds,stamp()))

    def calibration_comparison(self,question_id,model,rubric_digest):
        with self.conn() as db:
            rows=db.execute('''SELECT s.sample_id,s.review_serial,s.teacher_score,g.ai_score,
                  g.reason,s.ocr_text,g.ocr_seconds,g.ai_seconds
                FROM calibration_samples s JOIN calibration_grades g ON g.sample_id=s.sample_id
                WHERE s.question_id=? AND g.model=? AND g.rubric_digest=?
                ORDER BY s.review_serial''',(question_id,model,rubric_digest)).fetchall()
        return [dict(zip(('sample_id','serial','teacher','ai','reason','ocr','ocr_seconds','ai_seconds'),r)) for r in rows]

    def calibration_stats(self,question_id,model,rubric_digest):
        rows=[r for r in self.calibration_comparison(question_id,model,rubric_digest) if r['ai'] is not None]
        if not rows:return {'count':0,'exact_rate':None,'mean_delta':None,'mae':None,'over_by_2':0}
        delta=[r['ai']-r['teacher'] for r in rows]
        return {'count':len(rows),'exact_rate':sum(d==0 for d in delta)/len(delta),
                'mean_delta':sum(delta)/len(delta),'mae':sum(abs(d) for d in delta)/len(delta),
                'over_by_2':sum(d>=2 for d in delta)}

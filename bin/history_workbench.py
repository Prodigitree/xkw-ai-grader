"""Live local history viewer, separate from review actions on the website."""
import json
import tkinter as tk
from tkinter import ttk,simpledialog
from contracts import render_grade,is_provisional_result
from evidence_view import EvidenceView
from ui_layout import splitter,add_panel,sortable_columns


class HistoryWorkbench(tk.Toplevel):
    def __init__(self,app):
        super().__init__(app.root);self.app=app;self.archive=app.archive;self.signature=None;self.items={};self.selection_digest=None
        self.title('阅卷历史工作台 · 自动刷新 · 原图 / OCR / 评分');self.geometry('1220x850')
        bar=ttk.Frame(self,padding=8);bar.pack(fill='x')
        self.status=tk.StringVar(value='读取记录中…');ttk.Label(bar,textvariable=self.status).pack(side='left')
        self.mark_filter=tk.StringVar(value='全部')
        ttk.Label(bar,text='修改痕迹').pack(side='left',padx=(12,4))
        picker=ttk.Combobox(bar,textvariable=self.mark_filter,width=12,state='readonly',
                            values=['全部','有痕迹','有拿不准','无痕迹','无记录'])
        picker.pack(side='left')
        picker.bind('<<ComboboxSelected>>',lambda _e:self.refresh(True))
        ttk.Button(bar,text='刷新',command=lambda:self.refresh(True)).pack(side='right')
        ttk.Button(bar,text='答卷备注',command=self.edit_note).pack(side='right',padx=5)
        panes=splitter(self);panes.pack(fill='both',expand=True,padx=8,pady=5)
        table_area=ttk.Frame(panes);add_panel(panes,table_area,160)
        cols=('exam','q','time','marks','score','state')
        self.table=ttk.Treeview(table_area,columns=cols,show='headings',height=1)
        for key,title in [('exam','考试'),('q','题号'),('time','捕获时间'),('marks','修改痕迹'),
                          ('score','最新建议分'),('state','处理状态')]:self.table.heading(key,text=title)
        self.apply_sort=sortable_columns(self.table,numeric=('q','score'))
        self.table.pack(side='left',fill='both',expand=True)
        scroll=ttk.Scrollbar(table_area,command=self.table.yview);scroll.pack(side='right',fill='y');self.table.configure(yscrollcommand=scroll.set)
        self.preview=EvidenceView(panes,app_root(app));add_panel(panes,self.preview,620)
        self.table.bind('<<TreeviewSelect>>',self.select)
        self.poll_id=None;self.protocol('WM_DELETE_WINDOW',self.close);self.refresh();self.poll()

    def refresh(self,force=False):
        if self.archive is not self.app.archive:self.status.set('数据库已切换，本窗口保留原库；重新打开可查看新库');return
        with self.archive.conn() as db:
            sig=db.execute('SELECT (SELECT COUNT(*) FROM answers),(SELECT MAX(grade_id) FROM grades),(SELECT COUNT(*) FROM ocr_history),(SELECT MAX(created_at) FROM ocr_history)').fetchone()
            if not force and sig==self.signature:return
            total=db.execute('SELECT COUNT(*) FROM answers').fetchone()[0]
            rows=db.execute('''SELECT a.answer_id,a.exam,a.question,a.created_at,a.ocr_text,a.image_path,a.notes,
                g.grade_id,g.score,g.details_json FROM answers a LEFT JOIN grades g ON g.grade_id=(
                SELECT MAX(grade_id) FROM grades WHERE answer_id=a.answer_id)
                ORDER BY a.created_at DESC,a.rowid DESC''').fetchall()
        self.signature=sig;selection=self.table.selection();scroll=self.table.yview()[0]
        self.items={r[0]:r for r in rows}
        mode=self.mark_filter.get() if hasattr(self,'mark_filter') else '全部'
        visible=[]
        for row in rows:
            marks=self._mark_summary(row[9])
            count=marks[0]
            # count is None for records that predate mark reporting: they belong to
            # neither "有痕迹" nor "无痕迹", so both filters must exclude them.
            if mode=='有痕迹' and (count is None or count==0):continue
            if mode=='有拿不准' and (count is None or marks[1]==0):continue
            if mode=='无痕迹' and count!=0:continue
            if mode=='无记录' and count is not None:continue
            visible.append((row,marks))
        wanted={row[0] for row,_ in visible}
        for key in self.table.get_children():
            if key not in wanted:self.table.delete(key)
        for index,(row,marks) in enumerate(visible):
            aid,exam,q,created,ocr,path,notes,gid,score,details=row
            result=json.loads(details) if details else None
            state=('暂记0，待复核' if result and result.get('needs_review') else '评分完成' if result else '已识别，未生成评分' if ocr else '已捕获')
            label=('无记录' if marks[0] is None else
                   f'{marks[0]} 处' + (f'（拿不准{marks[1]}）' if marks[1] else ''))
            values=(exam,q,created,label,'' if score is None else score,state)
            if self.table.exists(aid):self.table.item(aid,values=values);self.table.move(aid,'',index)
            else:self.table.insert('','end',iid=aid,values=values)
        if selection and selection[0] in wanted:self.table.selection_set(selection[0]);self.table.yview_moveto(scroll);self.select()
        self.apply_sort()
        filtered='' if mode=='全部' else f'（筛选：{mode} {len(visible)}条）'
        self.status.set(f'数据库共{total}条捕获记录 · 显示{len(visible)}条{filtered} · 自动刷新，保留选中答卷')

    @staticmethod
    def _mark_summary(details):
        """(mark count, unsure count) from the stored correction audit; (None,0) if absent."""
        if not details:
            return (None,0)
        try:
            audit=(json.loads(details) or {}).get('_correction_assessment') or {}
        except (TypeError,ValueError):
            return (None,0)
        if 'mark_count' not in audit and 'mark_report' not in audit:
            return (None,0)
        return (int(audit.get('mark_count', len(audit.get('mark_report') or []))),
                int(audit.get('unsure_marks', 0)))

    def select(self,_event=None):
        selected=self.table.selection()
        if not selected or selected[0] not in self.items:return
        row=self.items[selected[0]];aid,exam,q,created,ocr,path,notes,gid,score,details=row
        digest=(aid,gid,ocr,notes)
        if digest==self.selection_digest:return
        same=self.selection_digest and self.selection_digest[0]==aid
        scroll_ocr=self.preview.ocr.yview()[0];scroll_result=self.preview.result.yview()[0]
        self.selection_digest=digest
        with self.archive.conn() as db:
            versions=db.execute('SELECT grade_id,score,created_at FROM grades WHERE answer_id=? ORDER BY grade_id DESC',(aid,)).fetchall()
        result=json.loads(details) if details else None
        if result:
            ocr=result.get('ocr_text') or result.get('_input_snapshot',{}).get('ocr_text') or ocr
        body=f'{exam} · 第{q}题\n捕获时间：{created}\n本地答卷：{aid}\n'
        if result:
            body+='\n'+render_grade(result)
            if result.get('needs_review') and is_provisional_result(result):body+='\n业务暂记分：0；需人工核对，不等同于正常判0。'
            body+='\n\n评分协议：'+str(result.get('_protocol','历史版本'))
        else:body+='\n尚未生成可用评分。'
        body+='\n\n教师备注：'+(notes or '（无）')
        body+='\n\n历次评分：\n'+'\n'.join(f'{when}：{value}分（记录{ident}）' for ident,value,when in versions)
        self.preview.show(path,ocr,body)
        if same:self.preview.ocr.yview_moveto(scroll_ocr);self.preview.result.yview_moveto(scroll_result)

    def edit_note(self):
        selected=self.table.selection()
        if not selected:return
        aid=selected[0]
        value=simpledialog.askstring('答卷备注','教师备注：',initialvalue=self.items[aid][6] or '',parent=self)
        if value is not None:self.archive.set_answer_notes(aid,value);self.refresh(True)

    def poll(self):
        if not self.winfo_exists():return
        try:self.refresh()
        except Exception as exc:self.status.set('刷新暂未成功：'+type(exc).__name__)
        self.poll_id=self.after(1500,self.poll)

    def close(self):
        if self.poll_id:self.after_cancel(self.poll_id)
        self.destroy()


def app_root(app):
    from preferences import ROOT
    return ROOT

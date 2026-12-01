"""Tkinter exam/question/notes/summary manager. Never manipulates the browser."""
import queue
import threading
import tkinter as tk
from tkinter import ttk, simpledialog, messagebox, scrolledtext, filedialog
from summary_engine import run_summary, estimate_batches
from ui_layout import splitter,add_panel


class Manager(tk.Toplevel):
    def __init__(self, master, archive, activate, api_provider, consent_provider, on_rule_change=None):
        super().__init__(master)
        self.title('试卷与试题管理 · AI题目总结')
        self.geometry('1080x760')
        self.minsize(900,620)
        self.archive=archive;self.activate=activate
        self.api_provider=api_provider;self.consent_provider=consent_provider
        self.on_rule_change=on_rule_change or (lambda:None)
        self.exam_id=None;self.qid=None
        self.events=queue.Queue();self.cancel=threading.Event()
        self.running=False
        self._building=False
        self._build()
        self.reload_exams()
        self.after(140,self.poll_events)

    def _build(self):
        container=splitter(self,horizontal=True);container.pack(fill='both',expand=True,padx=10,pady=10)
        left=ttk.Frame(container);add_panel(container,left,300)
        navigation=splitter(left);navigation.pack(fill='both',expand=True)
        exam_area=ttk.Frame(navigation);add_panel(navigation,exam_area,260)
        question_area=ttk.Frame(navigation);add_panel(navigation,question_area,340)
        ttk.Label(exam_area,text='试卷（考试）',font=('Microsoft YaHei UI',12,'bold')).pack(anchor='w')
        self.exam_list=tk.Listbox(exam_area,width=27,height=12,exportselection=False)
        self.exam_list.pack(fill='both',expand=True,pady=5);self.exam_list.bind('<<ListboxSelect>>',self.on_exam)
        row=ttk.Frame(exam_area);row.pack(fill='x')
        ttk.Button(row,text='新增',command=self.new_exam).pack(side='left')
        ttk.Button(row,text='重命名 / 编辑',command=lambda:self.tabs.select(self.exam_page)).pack(side='left',padx=4)
        ttk.Button(row,text='归档',command=self.archive_exam).pack(side='left',padx=4)
        ttk.Button(row,text='查看归档',command=self.toggle_archived).pack(side='left')
        self.include_archived=False
        ttk.Label(question_area,text='本卷试题',font=('Microsoft YaHei UI',12,'bold')).pack(anchor='w')
        self.q_list=tk.Listbox(question_area,width=27,height=17,exportselection=False)
        self.q_list.pack(fill='both',expand=True,pady=5);self.q_list.bind('<<ListboxSelect>>',self.on_question)
        ttk.Button(question_area,text='新增试题',command=self.new_question).pack(fill='x')
        ttk.Button(question_area,text='设为当前阅卷题目',command=self.choose_active).pack(fill='x',pady=5)
        right=ttk.Frame(container);add_panel(container,right,720)
        self.tabs=ttk.Notebook(right);self.tabs.pack(fill='both',expand=True)
        self.exam_page=ttk.Frame(self.tabs,padding=10)
        self.q_page=ttk.Frame(self.tabs,padding=10)
        self.sum_page=ttk.Frame(self.tabs,padding=10)
        self.tabs.add(self.exam_page,text='试卷信息与备注')
        self.tabs.add(self.q_page,text='试题内容与评分标准')
        self.tabs.add(self.sum_page,text='AI 题目总结')
        self.exam_name=tk.StringVar()
        ttk.Label(self.exam_page,text='试卷名称').pack(anchor='w')
        ttk.Entry(self.exam_page,textvariable=self.exam_name).pack(fill='x',pady=(3,12))
        ttk.Label(self.exam_page,text='试卷备注（不会自动作为AI评分标准）').pack(anchor='w')
        self.exam_notes=scrolledtext.ScrolledText(self.exam_page,wrap='word',height=20)
        self.exam_notes.pack(fill='both',expand=True,pady=5)
        ttk.Button(self.exam_page,text='保存试卷与备注',command=self.save_exam).pack(anchor='e',pady=7)
        top=ttk.Frame(self.q_page);top.pack(fill='x')
        self.num=tk.StringVar();self.qtype=tk.StringVar();self.title_var=tk.StringVar();self.max_var=tk.StringVar()
        self.target_var=tk.StringVar(value='0');self.completed_var=tk.StringVar()
        for label,var,w in [('题号',self.num,9),('题型',self.qtype,16),('满分',self.max_var,9)]:
            ttk.Label(top,text=label).pack(side='left',padx=(3,4))
            ttk.Entry(top,textvariable=var,width=w).pack(side='left',fill='x',expand=True,padx=(0,10))
        ttk.Label(top,text='目标份数').pack(side='left',padx=(3,4))
        ttk.Entry(top,textvariable=self.target_var,width=9).pack(side='left',fill='x',expand=True,padx=(0,6))
        ttk.Label(self.q_page,text='平台已批阅数量（可选，手动同步；留空则只显示处理进度）').pack(anchor='w',pady=(10,0))
        ttk.Entry(self.q_page,textvariable=self.completed_var,width=15).pack(fill='x')
        ttk.Label(self.q_page,text='题目名称（可选）').pack(anchor='w',pady=(10,0))
        ttk.Entry(self.q_page,textvariable=self.title_var).pack(fill='x')
        self.question_panes=splitter(self.q_page);self.question_panes.pack(fill='both',expand=True,pady=7)
        prompt_area=ttk.LabelFrame(self.question_panes,text='完整题干');add_panel(self.question_panes,prompt_area,160)
        self.prompt=scrolledtext.ScrolledText(prompt_area,height=1,wrap='word')
        self.prompt.pack(fill='both',expand=True)
        rubric_area=ttk.LabelFrame(self.question_panes,text='正式评分标准（提供给AI）');add_panel(self.question_panes,rubric_area,230)
        self.rubric=scrolledtext.ScrolledText(rubric_area,height=1,wrap='word',undo=True)
        self.rubric.pack(fill='both',expand=True)
        notes_area=ttk.LabelFrame(self.question_panes,text='试题备注（不自动进入评分提示）');add_panel(self.question_panes,notes_area,90)
        self.qnotes=scrolledtext.ScrolledText(notes_area,height=1,wrap='word')
        self.qnotes.pack(fill='both',expand=True)
        editrow=ttk.Frame(self.q_page);editrow.pack(fill='x',pady=7)
        ttk.Button(editrow,text='清空评分标准',command=self.clear_rubric).pack(side='left')
        ttk.Button(editrow,text='独立编辑 / 整段替换',command=self.replace_rubric).pack(side='left',padx=9)
        ttk.Button(editrow,text='保存试题',command=self.save_question).pack(side='right')
        self.sum_info=tk.StringVar(value='先选中一道题')
        ttk.Label(self.sum_page,textvariable=self.sum_info,wraplength=650).pack(anchor='w',pady=5)
        row=ttk.Frame(self.sum_page);row.pack(fill='x',pady=7)
        self.generate_button=ttk.Button(row,text='生成本题当前总结',command=self.generate_summary)
        self.generate_button.pack(side='left')
        ttk.Button(row,text='取消本次分析',command=self.cancel_summary).pack(side='left',padx=8)
        ttk.Button(row,text='刷新总结历史',command=self.reload_summaries).pack(side='left')
        ttk.Button(row,text='导出选中报告',command=self.export_summary).pack(side='left',padx=8)
        self.sum_status=tk.StringVar(value='按需生成总结，不会自动产生模型调用费用')
        ttk.Label(self.sum_page,textvariable=self.sum_status,wraplength=650).pack(anchor='w',pady=6)
        self.summary_panes=splitter(self.sum_page);self.summary_panes.pack(fill='both',expand=True,pady=5)
        self.history=tk.Listbox(self.summary_panes,height=1,exportselection=False)
        add_panel(self.summary_panes,self.history,100);self.history.bind('<<ListboxSelect>>',self.display_summary)
        report_area=ttk.LabelFrame(self.summary_panes,text='报告内容（只读）');add_panel(self.summary_panes,report_area,270)
        self.report=scrolledtext.ScrolledText(report_area,wrap='word',height=1)
        self.report.pack(fill='both',expand=True,pady=3)
        self.report.configure(state='disabled')
        summary_notes_area=ttk.LabelFrame(self.summary_panes,text='该次总结的人工备注');add_panel(self.summary_panes,summary_notes_area,90)
        self.sum_notes=scrolledtext.ScrolledText(summary_notes_area,wrap='word',height=1)
        self.sum_notes.pack(fill='both',expand=True,pady=3)
        ttk.Button(self.sum_page,text='保存总结备注',command=self.save_summary_notes).pack(anchor='e')
        self.summary_ids=[];self.summary_records={};self.exam_ids=[];self.q_ids=[]

    @staticmethod
    def put(box,value):
        box.delete('1.0','end');box.insert('1.0',value or '')

    @staticmethod
    def get(box):return box.get('1.0','end').strip()

    def reload_exams(self,select=None):
        self.exam_list.delete(0,'end')
        records=self.archive.exams(include_archived=self.include_archived)
        self.exam_ids=[r[0] for r in records]
        for _id,name,_notes,archived in records:
            self.exam_list.insert('end',name+(' [已归档]' if archived else ''))
        if self.exam_ids:
            ix=self.exam_ids.index(select) if select in self.exam_ids else 0
            self.exam_list.selection_set(ix);self.on_exam()
        else:
            self.exam_id=None;self.qid=None;self.q_list.delete(0,'end')

    def on_exam(self,_ev=None):
        choice=self.exam_list.curselection()
        if not choice:return
        self.exam_id=self.exam_ids[choice[0]]
        row=next(r for r in self.archive.exams(True) if r[0]==self.exam_id)
        self.exam_name.set(row[1]);self.put(self.exam_notes,row[2])
        self.reload_questions()

    def reload_questions(self,select=None):
        self.q_list.delete(0,'end')
        records=self.archive.questions(self.exam_id) if self.exam_id else []
        self.q_ids=[r[0] for r in records]
        for qid,number,qtype,title,maxscore,notes,*extra in records:
            self.q_list.insert('end',f'第{number}题 · {title or qtype}')
        if self.q_ids:
            ix=self.q_ids.index(select) if select in self.q_ids else 0
            self.q_list.selection_set(ix);self.on_question()
        else:
            self.qid=None;self.sum_info.set('该卷还没有题目，请新增试题。')
            for box in (self.prompt,self.rubric,self.qnotes):self.put(box,'')

    def on_question(self,_ev=None):
        selection=self.q_list.curselection()
        if not selection:return
        self.qid=self.q_ids[selection[0]]
        q=self.archive.question(self.qid)
        self.num.set(q['number']);self.qtype.set(q['type']);self.title_var.set(q['title'])
        self.max_var.set(f"{q['max_score']:g}")
        self.target_var.set(str(q.get('target_count',0)))
        completed=q.get('manual_completed')
        self.completed_var.set('' if completed is None else str(completed))
        self.put(self.prompt,q['prompt']);self.put(self.rubric,q['rubric']);self.put(self.qnotes,q['notes'])
        self.reload_summaries()

    def new_exam(self):
        name=simpledialog.askstring('新增试卷','输入试卷名称：',parent=self)
        if not name:return
        try:
            eid=self.archive.create_exam(name)
            self.reload_exams(eid)
        except Exception as exc:messagebox.showerror('新增失败',str(exc),parent=self)

    def save_exam(self):
        if not self.exam_id:return
        try:
            self.archive.edit_exam(self.exam_id,self.exam_name.get(),self.get(self.exam_notes))
            self.reload_exams(self.exam_id)
            messagebox.showinfo('已保存','试卷名称与备注已保存。',parent=self)
        except Exception as exc:messagebox.showerror('保存失败',str(exc),parent=self)

    def archive_exam(self):
        if not self.exam_id:return
        if not messagebox.askyesno('归档试卷','归档后不会删除已有试题和答卷。确定归档？',parent=self):return
        self.archive.archive_exam(self.exam_id,True)
        self.reload_exams()

    def toggle_archived(self):
        self.include_archived=not self.include_archived
        self.reload_exams()

    def new_question(self):
        if not self.exam_id:
            messagebox.showwarning('请先选择试卷','请先新增或选择一张试卷。',parent=self);return
        num=simpledialog.askstring('新增试题','输入题号：',parent=self)
        if not num:return
        try:
            qid=self.archive.save_question(self.exam_id,num)
            self.reload_questions(qid);self.tabs.select(self.q_page)
        except Exception as exc:messagebox.showerror('新增失败',str(exc),parent=self)

    def clear_rubric(self):
        if not self.qid:return
        if messagebox.askyesno('清空评分标准',
            '仅清空当前编辑框中的评分标准；点击「保存试题」才会写入数据库。\n历史评分仍然保留。继续？', parent=self):
            self.rubric.delete('1.0','end')
            self.rubric.focus_set()
            self.sum_status.set('编辑区已清空；请点击「保存试题」应用。')

    def replace_rubric(self):
        if not self.qid:return
        win=tk.Toplevel(self)
        win.title('独立编辑 / 整段替换评分标准')
        win.geometry('760x540')
        ttk.Label(win,text='可以直接编辑旧标准，或 Ctrl+A 全选后粘贴新标准。点击「应用到编辑区」后，再保存试题。').pack(anchor='w',padx=10,pady=8)
        text=scrolledtext.ScrolledText(win,wrap='word',undo=True)
        text.insert('1.0',self.get(self.rubric))
        text.pack(fill='both',expand=True,padx=10,pady=6)
        def replace():
            self.put(self.rubric,self.get(text))
            self.rubric.see('1.0')
            self.sum_status.set('新评分标准已放入编辑区；请点击「保存试题」保存。')
            win.destroy()
        ttk.Button(win,text='应用到编辑区',command=replace).pack(anchor='e',padx=10,pady=8)

    def save_question(self):
        if not self.exam_id or not self.qid:return
        try:
            qid=self.archive.save_question(self.exam_id,self.num.get(),self.qtype.get().strip() or '主观题',
                self.title_var.get(),self.get(self.prompt),self.get(self.rubric),float(self.max_var.get()),
                self.get(self.qnotes),self.qid,
                self.target_var.get(),self.completed_var.get())
            self.reload_questions(qid)
            self.on_rule_change()
            self.sum_status.set('题目及评分规则已保存。已生成的历史评分不会被覆盖。')
        except Exception as exc:messagebox.showerror('保存失败',str(exc),parent=self)

    def choose_active(self):
        if not self.qid:return
        self.activate(self.archive.question(self.qid))
        self.sum_status.set('该题已设为当前阅卷题目。')

    def reload_summaries(self):
        if not self.qid:return
        total,ocr,scored=self.archive.answer_counts(self.qid)
        prog=self.archive.progress(self.qid) or {}
        batches=estimate_batches(self.archive.analysis_answers(self.qid))
        self.sum_info.set(f"目标 {prog.get('target',0) or '未设置'} 份；已捕获 {total} 份；可总结 OCR 文本 {ocr} 份；AI评分记录覆盖 {scored} 份；预计分批 {batches} 次。")
        records=self.archive.summaries(self.qid)
        self.summary_ids=[r[0] for r in records]
        self.summary_records={r[0]:r for r in records}
        self.history.delete(0,'end')
        for r in records:
            self.history.insert('end',f'{r[1]} · {r[2]} · {r[3]}份 · {r[4]}')
        if records:
            self.history.selection_set(0);self.display_summary()
        else:
            self.report.configure(state='normal');self.put(self.report,'');self.report.configure(state='disabled')
            self.put(self.sum_notes,'')

    def display_summary(self,_ev=None):
        select=self.history.curselection()
        if not select:return
        row=self.summary_records[self.summary_ids[select[0]]]
        self.report.configure(state='normal')
        self.put(self.report,row[5] or (f'状态：{row[2]}\n{row[7] or "正在执行或已取消"}'))
        self.report.configure(state='disabled');self.put(self.sum_notes,row[6])

    def export_summary(self):
        chosen=self.history.curselection()
        if not chosen:return
        record=self.summary_records[self.summary_ids[chosen[0]]]
        if not record[5]:
            messagebox.showinfo('尚无报告','该次任务尚未生成可导出的总结。',parent=self);return
        target=filedialog.asksaveasfilename(parent=self,title='导出本题总结',
                    initialfile='第'+(self.archive.question(self.qid) or {}).get('number','')+'题_总结.md',
                    defaultextension='.md',filetypes=[('Markdown 报告','*.md'),('文本文件','*.txt')])
        if target:
            from pathlib import Path
            Path(target).write_text(record[5]+'\n\n---\n教师备注：\n'+(record[6] or ''),encoding='utf-8')
            self.sum_status.set('报告已导出：'+target)

    def save_summary_notes(self):
        select=self.history.curselection()
        if not select:return
        self.archive.update_summary_notes(self.summary_ids[select[0]],self.get(self.sum_notes))
        self.sum_status.set('本次题目总结备注已保存。')

    def generate_summary(self):
        if self.running:return
        if not self.qid:return
        if not self.consent_provider():
            messagebox.showwarning('未授权云端处理','请先在主窗口勾选云端数据处理授权。',parent=self);return
        question=self.archive.question(self.qid)
        rows=self.archive.analysis_answers(self.qid)
        if not rows:
            messagebox.showinfo('没有OCR文本','请先批阅并识别至少一份答案。',parent=self);return
        batches=estimate_batches(rows)
        if not messagebox.askyesno('确认生成本题总结',
            f'仅分析第 {question["number"]} 题。\nOCR有效答案：{len(rows)}份\n预计批次请求：{batches}次'
            f'（另需汇总模型调用）\n本次可能产生模型API费用。继续？',parent=self):return
        try:cfg=self.api_provider()
        except Exception as exc:
            messagebox.showwarning('总结 API 未配置',str(exc),parent=self);return
        if not cfg[0]:
            messagebox.showwarning('缺少 API Key','请先在主界面的 API 设置中填写模型密钥。',parent=self);return
        self.running=True;self.cancel.clear();self.generate_button.configure(state='disabled')
        self.sum_status.set('开始执行分批分析…')
        def work():
            try:
                sid=run_summary(self.archive,question,cfg[0],cfg[1],cfg[2],
                    notify=lambda msg:self.events.put(('progress',msg)),cancel=self.cancel)
                self.events.put(('done',sid))
            except Exception as exc:self.events.put(('error',str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def cancel_summary(self):
        if self.running:
            self.cancel.set();self.sum_status.set('收到停止请求；正在等待当前API请求结束…')

    def poll_events(self):
        if not self.winfo_exists():return
        try:
            for _ in range(25):
                evt,*args=self.events.get_nowait()
                if evt=='progress':self.sum_status.set(args[0])
                elif evt in ('done','error'):
                    self.running=False;self.generate_button.configure(state='normal')
                    self.reload_summaries()
                    self.sum_status.set(('总结处理结束，记录已保存。' if evt=='done' else '总结失败：'+args[0]))
        except queue.Empty:pass
        self.after(140,self.poll_events)

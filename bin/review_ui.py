"""Persistent local review queue. No browser writes or automatic grade changes."""
import csv
import json
import math
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox, scrolledtext
from PIL import Image, ImageTk
from contracts import render_points, render_adjustments, is_provisional_result
from preferences import ROOT
from ui_layout import splitter,add_panel


def open_review_queue(app):
    archive=app.archive
    win=tk.Toplevel(app.root)
    win.title('待复核 · 暂记零分与人工处理')
    win.geometry('1000x760')
    bar=ttk.Frame(win,padding=8);bar.pack(fill='x')
    mode=tk.StringVar(value='未完成')
    picker=ttk.Combobox(bar,textvariable=mode,values=['未完成','全部'],state='readonly',width=12)
    picker.pack(side='left')
    all_rows=archive.review_queue()
    exam=tk.StringVar(value='全部试卷');number=tk.StringVar();reason=tk.StringVar(value='全部原因')
    exam_picker=ttk.Combobox(bar,textvariable=exam,values=['全部试卷']+sorted({r['exam'] for r in all_rows}),state='readonly',width=16)
    exam_picker.pack(side='left',padx=6)
    ttk.Label(bar,text='题号').pack(side='left')
    number_entry=ttk.Entry(bar,textvariable=number,width=5);number_entry.pack(side='left',padx=6)
    reason_picker=ttk.Combobox(bar,textvariable=reason,values=['全部原因','关键字不清','评分标准冲突','历史/其他'],state='readonly',width=14)
    reason_picker.pack(side='left')
    panes=splitter(win);panes.pack(fill='both',expand=True,padx=8,pady=5)
    table=ttk.Treeview(panes,columns=('exam','q','time','original','submission','resolution'),show='headings',height=1)
    for k,label,w in [('exam','试卷',140),('q','题号',50),('time','捕获时间',170),('original','模型原分',85),
                       ('submission','提交观测',230),('resolution','人工处理',170)]:
        table.heading(k,text=label);table.column(k,width=w)
    add_panel(panes,table,200)
    detail_frame=ttk.Frame(panes);add_panel(panes,detail_frame,300)
    details=scrolledtext.ScrolledText(detail_frame,wrap='word',height=1,state='disabled')
    details.pack(fill='both',expand=True,padx=8,pady=6)
    form=ttk.Frame(win,padding=8);form.pack(fill='x')
    form.columnconfigure(1,weight=1);form.columnconfigure(3,weight=1)
    final=tk.StringVar();notes=tk.StringVar();platform=tk.BooleanVar(value=False)
    ttk.Label(form,text='人工最终分').grid(row=0,column=0)
    ttk.Entry(form,textvariable=final,width=8).grid(row=0,column=1,padx=8)
    ttk.Checkbutton(form,text='我已在平台人工改分并核验',variable=platform).grid(row=0,column=2,sticky='w')
    ttk.Label(form,text='备注').grid(row=1,column=0,pady=6)
    ttk.Entry(form,textvariable=notes,width=70).grid(row=1,column=1,columnspan=3,sticky='ew')
    records={}
    def refresh(*_):
        table.delete(*table.get_children());records.clear()
        for r in archive.review_queue():
            result=json.loads(r['result'])
            category={'key_illegible':'关键字不清','rubric_conflict':'评分标准冲突'}.get(result.get('review_reason'),'历史/其他')
            if exam.get()!='全部试卷' and r['exam']!=exam.get():continue
            if number.get().strip() and r['question']!=number.get().strip():continue
            if reason.get()!='全部原因' and category!=reason.get():continue
            resolution=r['resolution']
            if mode.get()=='未完成' and resolution.get('platform_confirmed'):continue
            records[r['id']]=r
            label=('平台已人工核验' if resolution.get('platform_confirmed') else
                   '本地已复核，待平台处理' if 'final_score' in resolution else '待复核')
            table.insert('', 'end',iid=r['id'],values=(r['exam'],r['question'],r['created'],r['model_score'],
                r['submission'] or '未记录提交',label))
    def selected():
        ids=table.selection()
        return records.get(ids[0]) if ids else None
    def view(*_):
        r=selected()
        if not r:return
        result=json.loads(r['result']);resolution=r['resolution']
        provisional='0' if is_provisional_result(result) else '历史记录，未按本版暂记零分'
        value=(f"{r['exam']} · 第{r['question']}题 · 本地答卷 {r['id']}\n"
               f"模型原分：{r['model_score']}；业务暂记分：{provisional}；提交状态：{r['submission'] or '未记录'}\n"
               f"平台定位信息：{json.dumps(result.get('_page_context',{}),ensure_ascii=False)}\n"
               '注意：平台没有提供答卷唯一ID时，需要结合原图在历史卷中人工定位；已批数量不是答卷编号。\n\n'
               f"复核原因：{result.get('reason','')}\n{render_points(result.get('points',[]))}\n{render_adjustments(result)}\n\nOCR：\n{r['ocr']}")
        details.configure(state='normal');details.delete('1.0','end');details.insert('1.0',value);details.configure(state='disabled')
        final.set(str(resolution.get('final_score','')));notes.set(resolution.get('notes',''))
        platform.set(resolution.get('platform_confirmed',False))
    def save():
        r=selected()
        if not r:return
        try:
            value=float(final.get())
            with archive.conn() as db:
                maximum=db.execute('SELECT max_score FROM grades WHERE grade_id=?',(r['grade_id'],)).fetchone()[0]
            if not math.isfinite(value) or not 0<=value<=maximum:raise ValueError('人工分数超出允许范围')
            from storage import stamp
            archive.put_metadata('review:'+str(r['grade_id']),{'final_score':value,'notes':notes.get(),
                'platform_confirmed':platform.get(),'updated_at':stamp()})
            refresh()
        except Exception as exc:messagebox.showerror('保存失败',str(exc),parent=win)
    def image():
        r=selected()
        if not r:return
        try:
            path=(ROOT/r['image']).resolve();path.relative_to(ROOT.resolve())
            with Image.open(path) as im:
                copy=im.convert('RGB');copy.thumbnail((1100,760))
            popup=tk.Toplevel(win);popup.title('原始答卷 · '+r['id'])
            photo=ImageTk.PhotoImage(copy);label=ttk.Label(popup,image=photo);label.image=photo;label.pack()
        except Exception as exc:messagebox.showerror('无法查看原图',str(exc),parent=win)
    def export():
        target=filedialog.asksaveasfilename(parent=win,defaultextension='.csv',initialfile='待复核清单.csv',filetypes=[('CSV','*.csv')])
        if not target:return
        def safe(v):
            text=str(v if v is not None else '')
            return "'"+text if text.lstrip().startswith(('=','+','-','@')) else text
        with open(target,'w',encoding='utf-8-sig',newline='') as f:
            writer=csv.writer(f);writer.writerow(['答卷ID','试卷','题号','时间','模型原分','暂记分','提交状态','原图','复核原因','定位信息','人工处理'])
            for r in records.values():
                result=json.loads(r['result'])
                provisional=0 if is_provisional_result(result) else ''
                writer.writerow([safe(v) for v in (r['id'],r['exam'],r['question'],r['created'],r['model_score'],provisional,r['submission'],r['image'],
                    result.get('reason'),json.dumps(result.get('_page_context',{}),ensure_ascii=False),json.dumps(r['resolution'],ensure_ascii=False))])
    ttk.Button(form,text='保存人工复核记录',command=save).grid(row=0,column=3,padx=8)
    bottom=ttk.Frame(win,padding=8);bottom.pack(fill='x')
    ttk.Button(bottom,text='查看原图',command=image).pack(side='left')
    ttk.Button(bottom,text='刷新',command=refresh).pack(side='left',padx=8)
    ttk.Button(bottom,text='导出当前清单',command=export).pack(side='right')
    for control in (picker,exam_picker,reason_picker):control.bind('<<ComboboxSelected>>',refresh)
    number_entry.bind('<Return>',refresh);table.bind('<<TreeviewSelect>>',view)
    refresh()

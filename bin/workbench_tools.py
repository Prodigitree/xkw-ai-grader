"""Explicit workbench actions; no hidden change to the answer or API credentials."""
import json
import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox
from PIL import ImageTk
from ui_layout import splitter,add_panel


class WorkbenchTools:
    def stop_work(self):
        self.invalidate_context()
        self.worker.review_cancel.set()
        self.command('monitor',False)
        self._set_phase('已停止',0)
        self.status_var.set('已停止检测、自动提交及后续请求；已发出的请求可能仍在返回。')

    def capture_mode_changed(self,_event=None):
        self.stop_work()
        mode='auto' if self.capture_mode_var.get()=='自动定位' else 'roi'
        self.cfg['capture_mode']=mode
        from preferences import save_config
        save_config(self.cfg)
        self.command('set_capture_mode',mode)
        self.current_answer=None;self.current_img=None
        self.reset_panels()
        self.capture_source_var.set('截图来源：等待重新捕获')

    def correct_ocr(self):
        if not self.current_answer or self.current_img is None:
            self.status_var.set('请先捕获当前答卷');return
        if self.current_answer in self.in_flight:
            self.status_var.set('当前请求尚未结束，请等待后再修正OCR');return
        self.command('monitor',False)
        self.disarm_auto_submit('人工修正 OCR，自动批已停止')
        aid=self.current_answer;generation=self.current_generation
        original=self.ocr.get('1.0','end-1c')
        win=tk.Toplevel(self.root);win.title('修正 OCR 后重评 · 保留原文')
        win.geometry('720x530')
        ttk.Label(win,text='已暂停监听和自动提交。只修正识别错误；保存后使用修正文稿进行文本评分。',wraplength=680).pack(fill='x',padx=10,pady=8)
        editor=scrolledtext.ScrolledText(win,wrap='word',undo=True)
        editor.insert('1.0',original);editor.pack(fill='both',expand=True,padx=10,pady=6)
        def apply():
            if aid!=self.current_answer or generation!=self.current_generation:
                messagebox.showerror('答卷已变化','当前答卷已变化，未应用这份修正。',parent=win);return
            if not self.confirm_cloud_processing():return
            corrected=editor.get('1.0','end-1c')
            win.destroy()
            self.process_current(force=True,corrected_text=corrected)
        ttk.Button(win,text='保存修正并重评（调用评分 API）',command=apply).pack(anchor='e',padx=10,pady=10)

    def show_current_input(self):
        if self.current_img is None:
            self.status_var.set('尚未捕获答卷');return
        win=tk.Toplevel(self.root);win.title('当前实际截图与本份评分输入')
        win.geometry('900x740')
        panes=splitter(win);panes.pack(fill='both',expand=True,padx=8,pady=8)
        image_area=ttk.Frame(panes);add_panel(panes,image_area,350)
        input_area=ttk.Frame(panes);add_panel(panes,input_area,300)
        original=self.current_img.copy()
        img=original.copy();img.thumbnail((840,350))
        photo=ImageTk.PhotoImage(img)
        label=ttk.Label(image_area,image=photo);label.image=photo;label.pack(fill='both',expand=True)
        def fit_image(event):
            preview=original.copy();preview.thumbnail((max(1,event.width-8),max(1,event.height-8)))
            label.image=ImageTk.PhotoImage(preview);label.configure(image=label.image)
        image_area.bind('<Configure>',fit_image)
        body=scrolledtext.ScrolledText(input_area,wrap='word',height=1)
        body.pack(fill='both',expand=True,padx=8,pady=8)
        request=getattr(self,'current_request',None)
        if not request or request.get('answer_id')!=self.current_answer:
            request={'answer_id':self.current_answer,'capture_mode':self.current_img.info.get('xkw_capture_mode','unknown'),
                     'status':'本份尚未发起评分请求'}
        failure=self.archive.get_metadata('model-error:'+self.current_answer)
        if failure:
            request={**request,'last_validation_failure':failure}
        body.insert('1.0',json.dumps(request,ensure_ascii=False,indent=2));body.configure(state='disabled')

    def refresh_action_buttons(self):
        busy=bool(self.current_answer and self.current_answer in self.in_flight)
        present=bool(self.current_answer and self.current_img is not None)
        for name in ('grade','rerun','correct'):
            button=getattr(self,'action_buttons',{}).get(name)
            if button:button.configure(state='normal' if present and not busy else 'disabled')
        button=getattr(self,'action_buttons',{}).get('auto')
        if button:button.configure(state='disabled' if self.auto_submit_armed else 'normal')
        button=getattr(self,'action_buttons',{}).get('monitor')
        if button:button.configure(state='disabled' if self.worker.monitoring else 'normal')

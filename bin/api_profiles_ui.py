"""Tkinter API profile center: reusable profiles and independent stage selections."""
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from api_profiles import ROLES, PROVIDERS
from ui_layout import splitter, add_panel

ROLE_LABELS = {'ocr':'截图识别', 'grading':'AI评分', 'summary':'题目总结/校准建议'}
PROVIDER_LABELS = {'baidu':'百度手写 OCR', 'deepseek':'DeepSeek（文本/视觉）',
                   'openai_compatible':'OpenAI 兼容 API（依所选模型能力）'}
BASE_DEFAULTS = {'deepseek':'https://api.deepseek.com',
                 'openai_compatible':'https://api.openai.com/v1'}
MODEL_DEFAULTS = {'deepseek':'deepseek-flash','openai_compatible':'gpt-4.1-mini'}


class APIProfilesWindow(tk.Toplevel):
    def __init__(self, master, store, on_change=None):
        super().__init__(master)
        self.store = store
        self.on_change = on_change or (lambda: None)
        self.title('API 配置中心 · 多套凭据与分环节选择')
        self.geometry('950x760')
        self.minsize(750, 650)
        self.active_id = None
        self.name = tk.StringVar()
        self.provider = tk.StringVar(value='deepseek')
        self.model = tk.StringVar(value='deepseek-flash')
        self.base = tk.StringVar(value='https://api.deepseek.com')
        self.enabled = tk.BooleanVar(value=True)
        self.output_mode=tk.StringVar(value='json_object')
        self.feedback = tk.StringVar(value='密钥只保存于操作系统凭据管理器；不会保存在配置 JSON 中。')
        self.role_ids = {role: tk.StringVar() for role in ROLES}
        self._build()
        self.refresh()

    def _build(self):
        outer = ttk.Frame(self, padding=12); outer.pack(fill='both', expand=True)
        title = ttk.Frame(outer); title.pack(fill='x')
        ttk.Label(title,text='多套 API 配置',font=('Microsoft YaHei UI', 14,'bold')).pack(side='left')
        ttk.Label(title,text='分别选择识别 / 评分 / 总结所用的 API',foreground='#4b5563').pack(side='right')
        pane = splitter(outer,horizontal=True); pane.pack(fill='both',expand=True,pady=(12,4))
        left = ttk.Frame(pane); add_panel(pane,left,240)
        ttk.Label(left,text='已保存配置').pack(anchor='w')
        self.listbox = tk.Listbox(left,width=27,exportselection=False)
        self.listbox.pack(fill='both',expand=True,pady=(5,8))
        self.listbox.bind('<<ListboxSelect>>',self.select_profile)
        rr=ttk.Frame(left);rr.pack(fill='x')
        ttk.Button(rr,text='新建',command=self.new_profile).pack(side='left')
        ttk.Button(rr,text='复制',command=self.copy_profile).pack(side='left',padx=4)
        ttk.Button(rr,text='删除',command=self.delete_profile).pack(side='right')
        right = ttk.Frame(pane);add_panel(pane,right,620)
        frm=ttk.LabelFrame(right,text='编辑所选配置',padding=12);frm.pack(fill='x')
        frm.columnconfigure(1,weight=1)
        fields=[('名称',self.name),('服务商',self.provider),('模型名',self.model),('API Base URL',self.base)]
        for idx,(label,var) in enumerate(fields):
            ttk.Label(frm,text=label).grid(row=idx,column=0,sticky='w',pady=5)
            if idx==1:
                widget=ttk.Combobox(frm,textvariable=var,values=PROVIDERS,state='readonly')
                widget.bind('<<ComboboxSelected>>',lambda _e:self.provider_changed())
            else:
                widget=ttk.Entry(frm,textvariable=var,width=45)
            widget.grid(row=idx,column=1,sticky='ew',padx=(12,0),pady=4)
        ttk.Checkbutton(frm,text='启用配置',variable=self.enabled).grid(row=4,column=1,sticky='w',pady=2)
        ttk.Label(frm,text='API Key（留空则保留已有密钥）').grid(row=5,column=0,sticky='w',pady=5)
        self.key_entry=ttk.Entry(frm,show='*');self.key_entry.grid(row=5,column=1,sticky='ew',padx=(12,0),pady=4)
        ttk.Label(frm,text='百度 Secret Key（仅百度使用）').grid(row=6,column=0,sticky='w',pady=5)
        self.secret_entry=ttk.Entry(frm,show='*');self.secret_entry.grid(row=6,column=1,sticky='ew',padx=(12,0),pady=4)
        ttk.Label(frm,text='评分输出模式\nDeepSeek官方用json_object').grid(row=7,column=0,sticky='w')
        ttk.Combobox(frm,textvariable=self.output_mode,values=['json_object','json_schema'],state='readonly').grid(row=7,column=1,sticky='ew',padx=(12,0))
        btns=ttk.Frame(frm);btns.grid(row=8,column=0,columnspan=2,sticky='e',pady=10)
        ttk.Button(btns,text='保存当前配置',command=self.save_profile).pack(side='left',padx=4)
        ttk.Button(btns,text='测试连接（可能计费）',command=self.test_connection).pack(side='left',padx=4)
        ttk.Label(right,text='视觉识别需使用支持图片的模型。json_schema仅在接口支持时选择；两种模式都会严格本地校验。',
                  foreground='#535c67',wraplength=560).pack(anchor='w',pady=6)
        assignments=ttk.LabelFrame(outer,text='当前实际使用的 API · 各环节单独选择',padding=12)
        assignments.pack(fill='x',pady=(8,4))
        assignments.columnconfigure(1,weight=1)
        self.choices={}
        for i,role in enumerate(ROLES):
            ttk.Label(assignments,text=ROLE_LABELS[role],width=16).grid(row=i,column=0,sticky='w',pady=5)
            c=ttk.Combobox(assignments,textvariable=self.role_ids[role],state='readonly')
            c.grid(row=i,column=1,sticky='ew',padx=10,pady=5)
            self.choices[role]=c
        ttk.Button(assignments,text='保存当前使用方案',command=self.save_choices).grid(row=0,column=2,rowspan=3,sticky='ns',padx=(7,0))
        ttk.Label(outer,textvariable=self.feedback,foreground='#2f597c',wraplength=830).pack(anchor='w',pady=(5,0))

    def provider_changed(self):
        provider=self.provider.get()
        if provider in BASE_DEFAULTS and (not self.base.get() or self.base.get() in BASE_DEFAULTS.values()):
            self.base.set(BASE_DEFAULTS[provider])
        if provider in MODEL_DEFAULTS and (not self.model.get() or self.model.get() in MODEL_DEFAULTS.values()):
            self.model.set(MODEL_DEFAULTS[provider])
        if provider == 'baidu':
            self.model.set('');self.base.set('')

    def refresh(self, selected=None):
        items=self.store.list_profiles()
        self._ids=[p['id'] for p in items]
        self.listbox.delete(0,'end')
        for p in items:
            self.listbox.insert('end', ('✓ ' if p.get('enabled',True) else '× ')+p['name'])
        if selected in self._ids:
            self.listbox.selection_set(self._ids.index(selected))
        for role in ROLES:
            allowed=[p for p in items if p.get('enabled',True) and not(role!='ocr' and p['provider']=='baidu')]
            names=[p['name'] for p in allowed]
            self.choices[role]['values']=['（未选择）']+names
            pid=self.store.selected.get(role,'')
            found=next((p['name'] for p in items if p['id']==pid), '（未选择）')
            self.role_ids[role].set(found)

    def select_profile(self,_event=None):
        if not self.listbox.curselection():return
        self.active_id=self._ids[self.listbox.curselection()[0]]
        p=self.store.get(self.active_id)
        self.name.set(p['name']);self.provider.set(p['provider'])
        self.model.set(p.get('model',''));self.base.set(p.get('base_url',''))
        self.enabled.set(p.get('enabled',True))
        self.output_mode.set(p.get('output_mode','json_object'))
        self.key_entry.delete(0,'end');self.secret_entry.delete(0,'end')
        self.feedback.set('配置已载入。现有密钥不会显示；留空表示保持不变。')

    def new_profile(self):
        self.active_id=None
        self.listbox.selection_clear(0,'end')
        self.name.set('');self.provider.set('deepseek');self.model.set('deepseek-flash')
        self.base.set('https://api.deepseek.com');self.enabled.set(True)
        self.output_mode.set('json_object')
        self.key_entry.delete(0,'end');self.secret_entry.delete(0,'end')
        self.feedback.set('填写新配置后点击「保存当前配置」。')

    def save_profile(self):
        try:
            pid=self.store.save_profile(self.name.get(), self.provider.get(),
                self.model.get(),self.base.get(), self.key_entry.get(),self.secret_entry.get(),
                self.enabled.get(),self.active_id,output_mode=self.output_mode.get())
            self.active_id=pid
            self.refresh(pid)
            self.key_entry.delete(0,'end');self.secret_entry.delete(0,'end')
            self.feedback.set('已保存。请在下方为识别、评分、总结分别选择 API，然后保存使用方案。')
            self.on_change()
        except Exception as exc:
            messagebox.showerror('API 配置保存失败',str(exc),parent=self)

    def copy_profile(self):
        if not self.active_id:return
        p=self.store.get(self.active_id)
        self.active_id=None
        self.name.set(p['name']+' 副本')
        self.listbox.selection_clear(0,'end')
        self.key_entry.delete(0,'end');self.secret_entry.delete(0,'end')
        self.output_mode.set(p.get('output_mode','json_object'))
        self.feedback.set('已复制公开参数。请填写副本的 API Key 后保存。密钥不会从原配置复制。')

    def delete_profile(self):
        if not self.active_id:return
        if not messagebox.askyesno('删除配置','确认删除此 API 配置及其本地凭据？\n使用该配置的环节会变为未选择。',parent=self):return
        try:
            self.store.delete(self.active_id)
            self.new_profile();self.refresh()
            self.feedback.set('已删除所选配置。')
            self.on_change()
        except Exception as exc:messagebox.showerror('删除失败',str(exc),parent=self)

    def save_choices(self):
        try:
            profiles=self.store.list_profiles()
            proposed={}
            from api_profiles import require_role
            for role in ROLES:
                name=self.role_ids[role].get()
                if name=='（未选择）' or not name:
                    proposed[role]=''
                    continue
                p=next((p for p in profiles if p['name']==name),None)
                if not p:raise ValueError(f'找不到配置：{name}')
                require_role(p,role)
                proposed[role]=p['id']
            self.store.selected=proposed
            self.store.save()
            self.feedback.set('已保存当前使用方案：截图识别、评分、总结分别选择成功。')
            self.on_change()
        except Exception as exc:
            messagebox.showerror('保存使用方案失败',str(exc),parent=self)

    def test_connection(self):
        if not self.active_id:
            messagebox.showinfo('尚未保存','请先保存当前 API 配置。',parent=self);return
        p=self.store.get(self.active_id)
        if not self.store.secret(p['id']) or (p['provider']=='baidu' and not self.store.secret(p['id'],'secret_key')):
            messagebox.showwarning('没有密钥','请先填写并保存有效的 API 密钥。',parent=self);return
        if not messagebox.askyesno('确认测试','模型测试会发送极短的测试文本，可能产生少量 API 费用；不会发送学生答卷。继续吗？',parent=self):return
        self.feedback.set('连接测试进行中…')
        def go():
            try:
                if p['provider']=='baidu':
                    from recognition import _oauth_token
                    _oauth_token(self.store.secret(p['id']),self.store.secret(p['id'],'secret_key'))
                else:
                    import requests
                    from grading import deepseek_nonthinking_options
                    body={'model':p['model'],'messages':[{'role':'user','content':'只回答OK'}],
                          'max_tokens':16, 'stream':False,
                          **deepseek_nonthinking_options(p['base_url'],p['model'])}
                    r=requests.post(p['base_url'].rstrip('/')+'/chat/completions',
                        json=body,headers={'Authorization':'Bearer '+self.store.secret(p['id'])},timeout=25)
                    r.raise_for_status()
                msg='测试成功：服务端已正常响应（不代表视觉、结构化输出能力和正式评分已验证）。'
            except Exception as exc:
                # Do not show raw provider response, which may contain sensitive metadata.
                msg=f'连接失败（{type(exc).__name__}），请核对密钥、模型名、余额及网络。'
            try:self.after(0,lambda m=msg:self.feedback.set(m))
            except RuntimeError:pass
        threading.Thread(target=go,daemon=True,name='api-check').start()

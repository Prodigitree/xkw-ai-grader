"""A resizable, read-only original/OCR/grade view shared by history and review."""
from pathlib import Path
from tkinter import ttk,scrolledtext
from PIL import Image,ImageTk
from ui_layout import splitter,add_panel


class EvidenceView(ttk.Frame):
    def __init__(self,parent,root_path):
        super().__init__(parent)
        self.root_path=Path(root_path);self.original=None;self.photo=None
        outer=splitter(self,horizontal=True);outer.pack(fill='both',expand=True)
        self.image_area=ttk.LabelFrame(outer,text='原始截图');add_panel(outer,self.image_area,550)
        self.image_label=ttk.Label(self.image_area,anchor='center');self.image_label.pack(fill='both',expand=True)
        self.image_area.bind('<Configure>',self.resize_image)
        right=splitter(outer);add_panel(outer,right,450)
        self.ocr=self.text_panel(right,'OCR 原文',220)
        self.result=self.text_panel(right,'评分结果 / 回评建议',320)

    def text_panel(self,panes,title,size):
        area=ttk.LabelFrame(panes,text=title);add_panel(panes,area,size)
        box=scrolledtext.ScrolledText(area,height=1,wrap='word',state='disabled')
        box.pack(fill='both',expand=True);return box

    @staticmethod
    def put(box,value):
        box.configure(state='normal');box.delete('1.0','end');box.insert('1.0',value or '（无）');box.configure(state='disabled')

    def show(self,path,ocr,result):
        self.put(self.ocr,ocr);self.put(self.result,result)
        self.original=None;self.photo=None;self.image_label.configure(image='',text='截图不可用')
        if path:
            target=Path(path);target=target if target.is_absolute() else self.root_path/target
            try:
                with Image.open(target) as source:self.original=source.convert('RGB')
            except (OSError,ValueError):pass
        self.resize_image()

    def resize_image(self,_event=None):
        if self.original is None:return
        image=self.original.copy();image.thumbnail((max(1,self.image_area.winfo_width()-12),max(1,self.image_area.winfo_height()-30)))
        self.photo=ImageTk.PhotoImage(image);self.image_label.configure(image=self.photo,text='')

"""学科网 AI 辅助阅卷助手 v0.7.0 - PyCharm: run this file.

Auto-submit is an explicit opt-in mode; it clicks only a validated grading form.
Network OCR/LLM requests need an explicit checkbox each run.
"""
import copy
import hashlib
import io
import json
import math
import queue
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk, scrolledtext, simpledialog
from PIL import Image, ImageTk

from browser import Browser, FrameTracker, mean_distance, question_diagnostic
from contracts import PROTOCOL, profile_fingerprint, effective_grade, render_points, render_grade, VERSION, platform_grading_context, context_fingerprint
from double_grading import reconcile, pass_key, double_reason, SENTINEL, PASSES
from reading_scoring import uses_angle_contract
from holistic_scoring import uses_holistic_contract
from grading import grading_request_options
from review_ui import open_review_queue
from workbench_tools import WorkbenchTools
from review_capture import collect_review
from grading import grade_text, rubric_fingerprint
from recognition import baidu_handwriting
from vision_ocr import vision_ocr
from vision_grading import can_combine, grade_image
from page_diagnostics import capture_page
from api_profiles import ProfileStore
from api_profiles_ui import APIProfilesWindow
from app_logging import configure_logging, get_logger, current_log_file, close_logging
from storage import Archive

from preferences import ROOT, DATA as DATA_DIR, BACKUPS, load_config, save_config, db_path, relative_db_path
from management import Manager

SECRETS_SERVICE = 'xkw-ai-grader-local'


def get_secret(key):
    import keyring
    return keyring.get_password(SECRETS_SERVICE, key) or ''


def set_secret(key, secret):
    import keyring
    keyring.set_password(SECRETS_SERVICE, key, secret)


class BrowserWorker(threading.Thread):
    """Owns ALL Selenium access; communicates only via queues."""
    def __init__(self, commands, events, cfg):
        super().__init__(daemon=True)
        self.commands = commands
        self.logger = get_logger()
        self.events = events
        self.cfg = copy.deepcopy(cfg)
        self.browser = None
        self.tracker = FrameTracker()
        self.monitoring = False
        self.running = True
        self.last_tick = 0.0
        self.last_state_tick = 0.0
        self.page_snapshot = {}
        self.trace=[]
        self.session_id = uuid.uuid4().hex
        self.review_cancel = threading.Event()
        self.auto_authorized = threading.Event()

    def emit(self, name, *args):
        self.events.put((name, *args))

    def trace_page(self, stage, state=None):
        state=state or self.page_snapshot
        allowed=('kind','question','completed','remaining','average','loading','answer_regions','navigation','checked_at','blocked',
                 'submission_success_seen','image_changed','stable_frames')
        item={'stage':stage,'at':datetime.now().isoformat(timespec='milliseconds'),
              'state':{k:state.get(k) for k in allowed},
              'has_message':bool(state.get('messages')),'has_dialog':bool(state.get('dialogs'))}
        self.trace.append(item);self.trace=self.trace[-250:]
        folder=DATA_DIR/'diagnostics';folder.mkdir(parents=True,exist_ok=True)
        target=folder/('browser_trace_'+self.session_id[:12]+'.json')
        temp=target.with_suffix('.tmp')
        temp.write_text(json.dumps({'version':VERSION,'events':self.trace},ensure_ascii=False,indent=2),encoding='utf-8')
        temp.replace(target)

    def capture(self, force=False):
        self.page_snapshot=self.browser.page_state()
        self.emit('page_state',dict(self.page_snapshot))
        if self.page_snapshot.get('kind')!='marking' or self.page_snapshot.get('blocked'):
            return
        expected=str(self.cfg.get('question') or '')
        if expected and self.page_snapshot.get('question') and self.page_snapshot['question']!=expected:
            raise ValueError('网页题号与软件选择不一致，已暂停捕获。'+question_diagnostic(self.page_snapshot,expected))
        self.browser.capture_mode=self.cfg.get('capture_mode','roi')
        frame = self.browser.answer_image(self.cfg.get('roi'))
        before_pending = self.tracker.candidate_count
        accepted = self.tracker.force(frame) if force else self.tracker.put(frame)
        if (not force and accepted is None and before_pending == 0
                and self.tracker.candidate_count == 1
                and self.tracker.last_accepted is not None):
            # Hide previous answer's score as soon as an image change is suspected.
            self.emit('switch_pending')
        if accepted is not None:
            self.logger.info('检测到稳定答卷图像；触发捕获（不记录图像内容）')
            self.emit('capture', accepted, self.session_id, dict(self.page_snapshot))

    def handle(self, action, arg):
        self.logger.info('浏览器命令：%s', action)
        if action == 'connect':
            if self.browser:
                try:
                    self.browser.driver.current_url
                except Exception:
                    self.monitoring=False;self.auto_authorized.clear()
                    try:self.browser.quit()
                    except Exception:pass
                    self.browser=None
                    self.emit('auto_stopped','旧浏览器连接已失效，正在重新打开；请确认当前待批卷')
                else:
                    self.emit('status', '浏览器已经连接')
                    return
            self.emit('status', '正在启动专用 Chrome…')
            self.browser = Browser(DATA_DIR/'chrome-profile', self.cfg['website'])
            self.browser.capture_mode=self.cfg.get('capture_mode','roi')
            self.browser.start()
            self.emit('status', 'Chrome 已打开：请登录并进入阅卷题目，然后校准答卷区域')
        elif action == 'screenshot':
            if not self.browser:
                raise ValueError('请先点击「打开浏览器」')
            self.emit('calibrate', self.browser.screenshot())
        elif action == 'page_check':
            if not self.browser: raise ValueError('请先打开浏览器')
            state=self.browser.page_state()
            self.logger.info('页面只读检查：%s',question_diagnostic(state,self.cfg.get('question','')))
            self.logger.info('平台统计：已批=%s；剩余=%s；平台平均分=%s；均分标签=%s',
                             state.get('completed'),state.get('remaining'),state.get('average'),state.get('average_texts',[]))
            self.emit('page_state',state)
            self.emit('page_inspection',state)
        elif action == 'set_capture_mode':
            self.cfg['capture_mode']=arg
            if self.browser:self.browser.capture_mode=arg
            self.tracker.reset()
        elif action == 'set_roi':
            self.cfg['roi'] = arg
            self.tracker.reset()
            self.emit('status', '答卷区域已更新，请启动监听')
        elif action == 'monitor':
            if not self.browser:
                raise ValueError('请先打开浏览器')
            if not self.cfg.get('roi'):
                raise ValueError('请先点击「校准答卷区域」')
            self.monitoring = bool(arg)
            self.tracker.reset()
            self.last_tick = 0
            self.emit('status', '监听中：等待新答卷' if arg else '已暂停监听')
        elif action == 'capture_page_structure':
            if not self.browser:
                raise ValueError('请先在程序创建的 Chrome 中打开学科网阅卷页')
            result = capture_page(self.browser.driver, DATA_DIR/'diagnostics')
            self.logger.info('网页结构诊断导出成功：%s（不包含网页正文、密钥和输入内容）', result.name)
            self.emit('page_structure_saved', str(result))
        elif action == 'diagnose_submit':
            if not self.browser:
                self.emit('submit_diagnostic', '请先打开浏览器进入普通阅卷页面')
            else:
                try:
                    result=self.browser.check_auto_submit_controls()
                    self.emit('submit_diagnostic', '只读检查通过：'+result+'；未开启自动提交或监听')
                except Exception as exc:
                    self.logger.warning('只读自动批控件诊断失败：%s',str(exc))
                    self.emit('submit_diagnostic', '只读检查失败：'+str(exc))
        elif action == 'check_submit':
            if not self.auto_authorized.is_set():
                raise ValueError('自动批未授权，不能启动连续提交')
            if not self.browser: raise ValueError('请先打开浏览器进入普通阅卷页面')
            self.page_snapshot=self.browser.bind_current_page(arg)
            self.emit('page_state',self.page_snapshot)
            self.emit('submit_controls_ok', self.browser.check_auto_submit_controls())
        elif action == 'submit_ai':
            if not self.auto_authorized.is_set():
                self.emit('status', '自动批已经停止，取消排队中的提交。')
                return
            if not self.browser or not self.monitoring: raise ValueError('未在自动监听中，禁止自动提交')
            score, expected, maximum, answer_id, generation = arg
            hold = float((getattr(self, 'cfg', {}) or {}).get('submit_hold_seconds', 3.0))
            if hold <= 0.5:
                self.emit('submission_state',answer_id,generation,'评分完成，随后自动提交。点停止可取消。')
            else:
                self.emit('submission_state',answer_id,generation,
                          f'评分完成，停留{hold:g}秒供查看；随后自动提交。点停止可取消。')
            # Keep this answer and its grade together on screen before the
            # platform switches papers. Short waits let the UI stop immediately.
            for _ in range(max(1, round(hold / .2))):
                if not self.running or not self.monitoring or not self.auto_authorized.is_set():
                    self.emit('status','已停止，取消停留期间的提交。')
                    return
                time.sleep(.2)
            if not self.running or not self.monitoring or not self.auto_authorized.is_set():
                self.emit('status','已停止，取消停留期间的提交。')
                return
            before=self.browser.check_bound_page()
            self.trace_page('before_submit',before)
            self.emit('submission_state', answer_id, generation, '正在校验评分框与当前答卷…')
            text=self.browser.submit_score(score, expected, maximum, cancel_check=self.auto_authorized.is_set)
            self.emit('submission_state', answer_id, generation, text)
            self.logger.warning('自动批：已点击提交；待验证换卷。generation=%s', generation)
            self.emit('submit_clicked', answer_id, generation, score)
            self.trace_page('clicked',before)
            # Sequential platform: only a submitted current paper can release the next.
            deadline=time.monotonic()+15.0
            candidate=None
            stable=0
            advanced=False
            saw_success=False
            while self.running and self.monitoring and self.auto_authorized.is_set() and time.monotonic()<deadline:
                time.sleep(.3)
                state=self.browser.check_bound_page(allow_loading=True)
                self.page_snapshot=state
                self.trace_page('waiting_next',state)
                self.emit('page_state',state)
                messages=' '.join(state.get('messages',[])+state.get('dialogs',[]))
                if any(x in messages for x in ('提交失败','保存失败','网络错误','请重试')):
                    raise ValueError('平台提示提交失败；请人工核验，禁止自动重试')
                fresh_messages=[m for m in state.get('messages',[]) if m not in before.get('messages',[])]
                successful=any(x in ' '.join(fresh_messages) for x in ('提交成功','保存成功','评分成功'))
                saw_success=saw_success or successful
                ended=any(x in messages for x in ('批阅完成','阅卷完成','没有待批','暂无待批','全部完成'))
                if ended:
                    self.trace_page('task_finished',state)
                    self.emit('submission_finished',answer_id,generation,score)
                    self.monitoring=False
                    return
                if state.get('dialogs') or state.get('dialog_count'):
                    raise ValueError('提交后出现需要人工处理的弹窗，请核验平台')
                if state.get('loading'):
                    continue
                current=self.browser.answer_image(self.cfg.get('roi'))
                changed=mean_distance(current,expected)>1.3
                counted=(state.get('completed') is not None and before.get('completed') is not None
                         and state['completed']>before['completed'])
                if changed and not state.get('loading'):
                    stable=stable+1 if candidate is not None and mean_distance(candidate,current)<.45 else 1
                    candidate=current
                    state.update(submission_success_seen=saw_success,image_changed=changed,stable_frames=stable)
                    self.trace_page('image_check',state)
                    if stable>=2 and (saw_success or counted):
                        self.trace_page('next_ready',state)
                        advanced=True
                        self.emit('submit_next_displayed',answer_id,generation,score)
                        self.tracker.force(current)
                        self.emit('capture',current,self.session_id,dict(state))
                        break
                else:
                    stable=0
                    candidate=None
            if not advanced:
                self.trace_page('unknown_submission')
                self.monitoring=False
                self.emit('submission_warning','已点击提交，但未获得足够的下一卷就绪证据。已停止；请核验平台，勿重复提交。')
        elif action == 'force':
            if not self.browser:
                raise ValueError('请先打开浏览器')
            self.capture(force=True)
        elif action == 'review_screenshot':
            if not self.browser: raise ValueError('请先打开浏览器')
            self.emit('calibrate_review', self.browser.screenshot())
        elif action == 'collect_review':
            if not self.browser: raise ValueError('请先打开浏览器并进入试卷回评')
            self.monitoring=False
            self.auto_authorized.clear()
            self.emit('auto_stopped','进入回评采集，自动批已停用')
            self.review_cancel.clear()
            self.emit('review_status','开始采集回评；只点击序号切换，不操作改分控件。')
            result=collect_review(self.browser,arg['roi'],arg['number'],self.emit,
                                  cancel=self.review_cancel.is_set)
            self.emit('review_complete',result)
        elif action == 'website_review':
            from website_review import run_website_review
            self.monitoring=False;self.auto_authorized.clear()
            try:
                if not self.browser:raise ValueError('请先打开浏览器进入网站回评')
                result=run_website_review(self.browser,arg,
                    lambda kind,*values:self.emit('website_review_event',kind,*values),
                    lambda:self.review_cancel.is_set() or not self.running)
                self.emit('website_review_event','done',result)
            except Exception as exc:
                self.logger.exception('网站回评停止')
                self.emit('website_review_event','done','回评停止：'+str(exc))
        elif action == 'new_question':
            self.cfg['question']=str(arg or '')
            self.tracker.reset()
            self.emit('status', '题目已切换，请在网页中同步切题；如有需要重新校准答卷区域')
        elif action == 'quit':
            self.running = False
            self.monitoring = False
        else:
            raise ValueError('未知命令：' + action)

    def run(self):
        while self.running:
            try:
                cmd = self.commands.get(timeout=0.12)
                self.handle(*cmd)
            except queue.Empty:
                pass
            except Exception as exc:
                self.logger.exception('浏览器操作失败；action=%s', locals().get('cmd', ('unknown',))[0])
                self.emit('error', '浏览器：' + str(exc))
                self.auto_authorized.clear()
                # Stop on errors to avoid repeated screenshot errors and unnecessary requests.
                self.monitoring = False
            if self.browser and time.monotonic()-self.last_state_tick>=2.0:
                self.last_state_tick=time.monotonic()
                try:
                    self.page_snapshot=self.browser.page_state()
                    self.emit('page_state',dict(self.page_snapshot))
                    if self.auto_authorized.is_set():
                        self.browser.check_bound_page()
                except Exception as exc:
                    self.emit('page_state',{'kind':'unavailable','checked_at':time.time()})
                    if self.auto_authorized.is_set():
                        self.auto_authorized.clear();self.monitoring=False
                        self.emit('auto_stopped',str(exc))
            if self.monitoring and self.browser and time.monotonic() - self.last_tick >= float(self.cfg.get('poll_seconds', 1.6)):
                self.last_tick = time.monotonic()
                try:
                    self.capture()
                except Exception as exc:
                    self.monitoring = False
                    self.logger.exception('浏览器监听暂停')
                    self.emit('error', '自动监听暂停：' + str(exc))
        if self.browser:
            try: self.browser.quit()
            except Exception: pass


class ROISelector(tk.Toplevel):
    """Select an answer region on a Selenium viewport screenshot."""
    def __init__(self, master, image, done):
        super().__init__(master)
        self.title('框选答卷区域 — 拖动鼠标，完成后松开')
        self.image = image
        self.done = done
        self.scale = min(1.0, 1050/image.width, 690/image.height)
        resized = image.resize((int(image.width*self.scale), int(image.height*self.scale)))
        self.photo = ImageTk.PhotoImage(resized)
        self.canvas = tk.Canvas(self, width=resized.width, height=resized.height, cursor='crosshair')
        self.canvas.pack(padx=8, pady=8)
        self.canvas.create_image(0, 0, anchor='nw', image=self.photo)
        ttk.Label(self, text='只框选学生作答的图片区域；不包含评分框。按 Esc 取消。').pack(pady=(0,10))
        self.origin = None
        self.rect = None
        self.canvas.bind('<ButtonPress-1>', self.on_press)
        self.canvas.bind('<B1-Motion>', self.on_drag)
        self.canvas.bind('<ButtonRelease-1>', self.on_release)
        self.bind('<Escape>', lambda e:self.destroy())
        self.grab_set()

    def on_press(self, ev):
        self.origin = (ev.x, ev.y)
        if self.rect:
            self.canvas.delete(self.rect)
        self.rect = self.canvas.create_rectangle(ev.x, ev.y, ev.x, ev.y, outline='#ff6600', width=3)

    def on_drag(self, ev):
        if self.origin:
            x, y = self.origin
            self.canvas.coords(self.rect, x, y, ev.x, ev.y)

    def on_release(self, ev):
        if not self.origin:
            return
        x1, y1 = self.origin
        x2, y2 = ev.x, ev.y
        w, h = self.photo.width(), self.photo.height()
        bounds = [max(0, min(1, x/w)) for x in (min(x1,x2), max(x1,x2))]
        vert = [max(0, min(1, y/h)) for y in (min(y1,y2), max(y1,y2))]
        if (bounds[1]-bounds[0])*w < 40 or (vert[1]-vert[0])*h < 30:
            messagebox.showwarning('选区太小', '请重新框选完整答卷区域', parent=self)
            return
        self.done([bounds[0],vert[0],bounds[1],vert[1]])
        self.destroy()


class App(WorkbenchTools):
    def __init__(self, root):
        self.root = root
        root.title(f'学科网 AI 辅助阅卷助手 — {VERSION}')
        root.minsize(400, 260)
        root.geometry('690x805')
        self.cfg = load_config()
        self.logger = configure_logging(ROOT)
        self.api_store = ProfileStore(path=ROOT/'config'/'api_profiles.json')
        try:
            if self.api_store.import_legacy_once(self.cfg, get_secret):
                self.logger.info('已迁移旧版 API 资料到多配置中心，原有密钥未删除')
        except Exception as exc:
            self.logger.exception('旧 API 配置迁移失败')
            # Do not prevent the GUI starting; let the user configure manually.

        self.layout_sections = ('header', 'score', 'ocr', 'reason')
        self.section_labels = {
            'header': '题目与试卷标题', 'score': 'AI 建议分数',
            'ocr': 'OCR 原始识别文本', 'reason': 'AI 判断依据',
            'actions': '操作按钮', 'status': '状态提示',
        }
        saved_visible = self.cfg.get('workbench_visible', {})
        self.workbench_visible = {name: (saved_visible.get(name, True) is not False)
                                  for name in self.layout_sections}
        self.section_heights = {
            'ocr': self._valid_section_height(self.cfg.get('ocr_height', 275), 275),
            'reason': self._valid_section_height(self.cfg.get('reason_height', 260), 260),
        }
        self._dragging_section = None
        saved_geometry = str(self.cfg.get('window_geometry', '690x805'))
        if self._valid_window_geometry(saved_geometry):
            self.root.geometry(saved_geometry)
        self.archive = Archive(db_path(self.cfg), BACKUPS)
        self.get_secret = get_secret
        self.archive.import_legacy_config(self.cfg)
        self.exam_id = None
        self.manager = None
        self.select_valid_exam_question()
        self.commands = queue.Queue()
        self.events = queue.Queue()
        self.worker = BrowserWorker(self.commands, self.events, self.cfg)
        self.worker.start()
        self.current_answer = None
        self.current_img = None
        self.current_generation = 0
        self.in_flight = set()
        self.calibration_window = None
        self.review_question_id = None
        self.phase_var = tk.StringVar(value='空闲')
        self.elapsed_var = tk.StringVar(value='')
        self._phase_start = None
        self._latest_timings = {}
        self.stop_flag = False
        self.background_tasks=0
        self.question_var = tk.StringVar(value=self.cfg.get('question','8'))
        self.exam_var = tk.StringVar(value=self.cfg.get('exam','当前语文考试'))
        self.mode_var = tk.StringVar(value=self.cfg.get('mode','按需'))
        self.cloud_var = tk.BooleanVar(value=False)  # Always opt-in per launch.
        self.cloud_authorized=threading.Event()
        self.auto_submit_armed = False
        self.auto_remaining = None
        self.auto_submit_pending = set()
        self.double_pass = self.cfg.get('double_pass', True)
        self.pass_results = {}
        self.page_state = {}
        self.capture_page_state = {}
        self.task_epoch = 0
        self.platform_var = tk.StringVar(value='平台：尚未连接')
        self.submission_var=tk.StringVar(value='提交：未开启自动批')
        self.capture_source_var=tk.StringVar(value='截图来源：尚未捕获')
        self.capture_mode_var=tk.StringVar(value='自动定位' if self.cfg.get('capture_mode')=='auto' else '框选区域')
        self.current_request=None
        self.status_var = tk.StringVar(value='先打开浏览器并校准答卷区域；试卷与试题在管理窗口中维护')
        self.score_var = tk.StringVar(value='—')
        self.active_question_label = tk.StringVar(value='请先在设置中选择试卷及试题')
        self.build_ui()
        self.update_progress()
        self.root.after(100, self.drain_events)
        self.root.after(300, self._phase_tick)
        root.protocol('WM_DELETE_WINDOW', self.close)

    def build_ui(self):
        outer=ttk.Frame(self.root,padding=8)
        outer.pack(fill='both',expand=True)
        self.tabs=ttk.Notebook(outer)
        self.tabs.pack(fill='both',expand=True)
        self.grading_tab=ttk.Frame(self.tabs,padding=11)
        self.settings_tab=ttk.Frame(self.tabs,padding=12)
        self.tabs.add(self.grading_tab,text='阅卷工作台')
        self.tabs.add(self.settings_tab,text='设置 / 试卷管理')
        self._build_grading_ui()
        self._build_settings_ui()

    @staticmethod
    def _valid_section_height(value, default):
        try:
            result = int(value)
            return max(55, result)
        except (ValueError, TypeError, OverflowError):
            return default

    @staticmethod
    def _valid_window_geometry(value):
        import re
        match = re.fullmatch(r'(\d+)x(\d+)(?:[+-]\d+[+-]\d+)?', str(value))
        return bool(match and int(match.group(1)) >= 400 and int(match.group(2)) >= 260)

    def _make_scroll_area(self, parent, fill_viewport=False):
        """Content retains natural height; an outer scrollbar reveals sections on small windows."""
        shell = ttk.Frame(parent)
        shell.pack(fill='both', expand=True)
        canvas = tk.Canvas(shell, highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(shell, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        content = ttk.Frame(canvas, padding=(7, 4, 7, 10))
        window = canvas.create_window((0, 0), window=content, anchor='nw')
        content.bind('<Configure>', lambda _e: canvas.configure(scrollregion=canvas.bbox('all')))
        def fit(event):
            options={'width':event.width}
            if fill_viewport:options['height']=max(event.height,content.winfo_reqheight())
            canvas.itemconfigure(window,**options)
        canvas.bind('<Configure>',fit)
        canvas.content_window=window
        def wheel(event):
            if event.delta:
                canvas.yview_scroll(-int(event.delta / 120) if abs(event.delta)>=120
                                    else (-1 if event.delta>0 else 1), 'units')
            return 'break'
        canvas.bind('<MouseWheel>', wheel)
        content.bind('<MouseWheel>', wheel)
        canvas.bind('<Button-4>', lambda _e: (canvas.yview_scroll(-1, 'units'), 'break')[-1])
        canvas.bind('<Button-5>', lambda _e: (canvas.yview_scroll(1, 'units'), 'break')[-1])
        return content, canvas, wheel

    def _build_grading_ui(self):
        area = self.grading_tab
        toolbar = ttk.Frame(area)
        toolbar.pack(fill='x', padx=5, pady=(3, 3))
        ttk.Label(toolbar, text='阅卷').pack(side='left')
        ttk.Label(toolbar,textvariable=self.phase_var,foreground='#245a7a').pack(side='left',padx=(12,4))
        ttk.Label(toolbar,textvariable=self.elapsed_var,foreground='#666666').pack(side='left')
        ttk.Button(toolbar, text='显示设置', command=self.open_layout_settings).pack(side='right')
        ttk.Button(toolbar,text='网站回评',command=self.open_website_review).pack(side='right',padx=5)
        ttk.Button(toolbar,text='历史工作台',command=self.show_history).pack(side='right',padx=5)
        self.grade_content, self.grade_canvas, self.grade_wheel = self._make_scroll_area(area,fill_viewport=True)
        body = self.grade_content
        self.grade_frames = {}

        header = ttk.Frame(body)
        ttk.Label(header, textvariable=self.active_question_label,
                  font=('Microsoft YaHei UI', 10, 'bold')).pack(anchor='w')
        self.grade_frames['header'] = header

        self.platform_label=ttk.Label(area,textvariable=self.platform_var,wraplength=620,foreground='#245a7a')
        self.platform_label.pack(fill='x',before=self.grade_canvas.master,padx=5,pady=2)
        modebar=ttk.Frame(area);modebar.pack(fill='x',before=self.grade_canvas.master,padx=5,pady=2)
        ttk.Label(modebar,text='截图：').pack(side='left')
        picker=ttk.Combobox(modebar,textvariable=self.capture_mode_var,values=['框选区域','自动定位'],state='readonly',width=9)
        picker.pack(side='left');picker.bind('<<ComboboxSelected>>',self.capture_mode_changed)
        ttk.Label(modebar,textvariable=self.capture_source_var,foreground='#555555').pack(side='left',padx=6)
        score = ttk.Frame(body)
        ttk.Label(score, text='建议分', font=('Microsoft YaHei UI', 10)).pack(side='left',padx=(0,8))
        ttk.Label(score, textvariable=self.score_var,
                  font=('Microsoft YaHei UI', 16, 'bold')).pack(side='left')
        self.grade_frames['score'] = score

        self.detail_panes=tk.PanedWindow(body,orient=tk.VERTICAL,sashwidth=8,
                                        sashrelief='raised',showhandle=True,borderwidth=0)
        self.detail_panes.bind('<ButtonRelease-1>',self._save_detail_split)
        self.ocr_frame = ttk.LabelFrame(self.detail_panes,text='OCR 原始识别文本',padding=4)
        self.reason_frame = ttk.LabelFrame(self.detail_panes,text='AI 评分依据',padding=4)
        self.grade_frames['ocr'] = self.ocr_frame
        self.grade_frames['reason'] = self.reason_frame
        for key, frame in (('ocr', self.ocr_frame), ('reason', self.reason_frame)):
            frame.configure(height=self.section_heights[key])
            text = scrolledtext.ScrolledText(frame, wrap='word', height=1,
                                            font=('Microsoft YaHei UI', 11))
            text.pack(side='top', fill='both', expand=True)
            text.configure(state='disabled')
            # Wheel over a text box scrolls its text; Shift+wheel scrolls the entire workspace.
            text.bind('<Shift-MouseWheel>', self.grade_wheel)
            if key == 'ocr':
                self.ocr = text
            else:
                self.reason = text

        actions = ttk.Frame(area)
        actions.pack(fill='x',pady=6)
        self.action_buttons={}
        controls=[('开始监听',self._start_monitor,'monitor'),('识别评分',self.process_current,'grade'),
                  ('自动批',self.arm_auto_submit,'auto'),('停止',self.stop_work,'stop'),
                  ('修正OCR',self.correct_ocr,'correct'),('原图/输入',self.show_current_input,'input'),
                  ('重跑API',lambda:self.process_current(force=True),'rerun'),('待复核',self.show_review_queue,'review')]
        for i,(label,callback,key) in enumerate(controls):
            button=ttk.Button(actions,text=label,command=callback)
            button.grid(row=i//4,column=i%4,sticky='ew',padx=2,pady=2)
            self.action_buttons[key]=button
        for i in range(4):actions.columnconfigure(i,weight=1)
        ttk.Label(area,textvariable=self.submission_var,foreground='#245a7a',wraplength=620).pack(fill='x',padx=5)

        status = ttk.Frame(area)
        status.pack(fill='x',pady=5)
        self.status_label = ttk.Label(status, textvariable=self.status_var, wraplength=580,
                                       foreground='#555555')
        self.status_label.pack(fill='x')

        self.grade_canvas.bind('<Configure>', self._resize_workbench_width, add='+')
        self._apply_workbench_layout()

    def _resize_workbench_width(self, event=None):
        width=event.width if event is not None else self.grade_canvas.winfo_width()
        height=event.height if event is not None else self.grade_canvas.winfo_height()
        if height<5:return
        length = max(200, width - 26)
        self.status_label.configure(wraplength=length)
        self.platform_label.configure(wraplength=length)
        if hasattr(self,'detail_panes'):
            used=sum(self.grade_frames[k].winfo_reqheight()+8 for k in ('header','score') if self.workbench_visible[k])
            detail_height=max(180,height-used-16)
            self.detail_panes.configure(height=detail_height)
            self.grade_canvas.itemconfigure(self.grade_canvas.content_window,height=max(height,detail_height+used+14))
            self.root.after_idle(self._position_detail_split)


    def _apply_workbench_layout(self):
        for key in ('header','score'):
            frame=self.grade_frames[key];frame.pack_forget()
            if self.workbench_visible[key]:frame.pack(fill='x',pady=(0,8))
        self.detail_panes.pack_forget()
        for pane in self.detail_panes.panes():
            self.detail_panes.forget(pane)
        for key in ('ocr','reason'):
            frame=self.grade_frames[key]
            if self.workbench_visible[key]:
                self.detail_panes.add(frame,minsize=55,stretch='always',height=self.section_heights[key])
        if any(self.workbench_visible[k] for k in ('ocr','reason')):
            self.detail_panes.configure(height=max(180,sum(self.section_heights.values())))
            self.detail_panes.pack(fill='both',expand=True,pady=(0,8))
            self.root.after_idle(self._position_detail_split)
        self.grade_content.update_idletasks()
        self.grade_canvas.configure(scrollregion=self.grade_canvas.bbox('all'))
        self.root.after_idle(self._resize_workbench_width)

    def _position_detail_split(self):
        if len(self.detail_panes.panes())!=2:return
        try:ratio=float(self.cfg.get('split_ratio',0.54))
        except (ValueError,TypeError):ratio=0.54
        if not 0.01<=ratio<=0.99:ratio=0.54
        height=self.detail_panes.winfo_height()
        if height>220:self.detail_panes.sash_place(0,0,int(height*ratio))

    def _save_detail_split(self,_event=None):
        if len(self.detail_panes.panes())!=2:return
        height=self.detail_panes.winfo_height()
        if height<=0:return
        self.cfg['split_ratio']=max(.01,min(.99,self.detail_panes.sash_coord(0)[1]/height))
        for key in ('ocr','reason'):
            self.section_heights[key]=self._valid_section_height(self.grade_frames[key].winfo_height(),150)
        self._save_workbench_layout()

    def _begin_section_resize(self, key, event):
        self._dragging_section = (key, event.y_root, self.section_heights[key])

    def _move_section_resize(self, key, event):
        if self._dragging_section is None or self._dragging_section[0] != key:
            return
        _, y, initial = self._dragging_section
        height = self._valid_section_height(initial + event.y_root - y, initial)
        self.section_heights[key] = height
        self.grade_frames[key].configure(height=height)
        self.detail_panes.paneconfigure(self.grade_frames[key],height=height)

    def _end_section_resize(self, key, event):
        self._move_section_resize(key, event)
        self._dragging_section = None
        self._save_workbench_layout()

    def _save_workbench_layout(self):
        self.cfg['workbench_visible'] = dict(self.workbench_visible)
        self.cfg['ocr_height'] = self.section_heights['ocr']
        self.cfg['reason_height'] = self.section_heights['reason']
        self.root.update_idletasks()
        self.cfg['window_geometry'] = self.root.geometry()
        save_config(self.cfg)

    def open_layout_settings(self):
        win = tk.Toplevel(self.root)
        win.title('自定义阅卷工作台')
        win.geometry('450x545')
        win.transient(self.root)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill='both', expand=True)
        ttk.Label(frm, text='选择在阅卷页中显示哪些模块：',
                  font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w', pady=(0, 6))
        toggles = {key: tk.BooleanVar(value=self.workbench_visible[key])
                   for key in self.layout_sections}
        for key in self.layout_sections:
            ttk.Checkbutton(frm, text=self.section_labels[key], variable=toggles[key]).pack(anchor='w', pady=1)
        ttk.Separator(frm).pack(fill='x', pady=12)
        ttk.Label(frm, text='内容区高度（像素，与整个窗口高度无关）：').pack(anchor='w')
        lengths = {}
        for key in ('ocr', 'reason'):
            row = ttk.Frame(frm)
            row.pack(fill='x', pady=5)
            ttk.Label(row, text=self.section_labels[key], width=17).pack(side='left')
            var = tk.StringVar(value=str(self.section_heights[key]))
            ttk.Spinbox(row, from_=110, to=1400, increment=20, textvariable=var,
                        width=9).pack(side='left', padx=6)
            ttk.Label(row, text='px（也可拖动区域底部）').pack(side='left')
            lengths[key] = var
        ttk.Separator(frm).pack(fill='x', pady=9)
        ttk.Label(frm, text='窗口高度可直接拖拽边框调整；也可快速设为：').pack(anchor='w')
        sizes = ttk.Frame(frm)
        sizes.pack(fill='x', pady=5)
        def resize_window(height):
            self.root.geometry(f'{max(400, self.root.winfo_width())}x{height}')
        ttk.Button(sizes, text='400 px', command=lambda: resize_window(400)).pack(side='left', padx=(0, 7))
        ttk.Button(sizes, text='600 px', command=lambda: resize_window(600)).pack(side='left', padx=(0, 7))
        ttk.Button(sizes, text='800 px', command=lambda: resize_window(800)).pack(side='left')

        presets = ttk.Frame(frm)
        presets.pack(fill='x', pady=8)
        def compact():
            for key in toggles:
                toggles[key].set(key in ('score', 'ocr', 'reason'))
        def show_all():
            for var in toggles.values():
                var.set(True)
        ttk.Button(presets, text='精简：仅分数 / OCR / 依据', command=compact).pack(side='left')
        ttk.Button(presets, text='全部显示', command=show_all).pack(side='right')

        def apply():
            if not any(var.get() for var in toggles.values()):
                messagebox.showwarning('未选择模块', '请至少保留一个显示模块。', parent=win)
                return
            try:
                values = {key: int(var.get()) for key, var in lengths.items()}
                if any(not 110 <= value <= 1400 for value in values.values()):
                    raise ValueError()
            except (ValueError, OverflowError):
                messagebox.showwarning('高度无效', '模块高度请填写 110～1400 之间的整数。', parent=win)
                return
            for key, var in toggles.items():
                self.workbench_visible[key] = var.get()
            self.section_heights.update(values)
            self._apply_workbench_layout()
            self._save_workbench_layout()
            win.destroy()
        ttk.Button(frm, text='应用并保存', command=apply).pack(side='bottom', anchor='e', pady=5)

    def _build_settings_ui(self):
        # Settings also scroll when the window is reduced to 400 px high.
        area, self.settings_canvas, _ = self._make_scroll_area(self.settings_tab)
        ttk.Label(area,text='阅卷任务和题目',font=('Microsoft YaHei UI',13,'bold')).pack(anchor='w',pady=(0,7))
        exam_row=ttk.Frame(area);exam_row.pack(fill='x',pady=4)
        ttk.Label(exam_row,text='试卷').pack(side='left')
        self.exambox=ttk.Combobox(exam_row,textvariable=self.exam_var,state='readonly',
                                  values=[e[1] for e in self.archive.exams()])
        self.exambox.pack(side='left',padx=8,fill='x',expand=True)
        self.exambox.bind('<<ComboboxSelected>>',self.update_exam)
        ttk.Button(exam_row,text='管理试卷和试题',command=self.open_manager).pack(side='right')
        ttk.Button(exam_row,text='教师评分校准',command=self.open_calibration).pack(side='right',padx=7)
        row=ttk.Frame(area);row.pack(fill='x',pady=5)
        ttk.Label(row,text='题号').pack(side='left')
        self.qbox=ttk.Combobox(row,textvariable=self.question_var,width=9,
            values=[r[1] for r in self.archive.questions(self.exam_id)] if self.exam_id else [],
            state='readonly')
        self.qbox.pack(side='left',padx=(8,17));self.qbox.bind('<<ComboboxSelected>>',self.question_changed)
        ttk.Label(row,text='调用模式').pack(side='left')
        mode=ttk.Combobox(row,textvariable=self.mode_var,width=10,
                          values=['按需','自动'],state='readonly')
        mode.pack(side='left',padx=8);mode.bind('<<ComboboxSelected>>',self.mode_changed)
        ttk.Separator(area).pack(fill='x',pady=12)
        ttk.Label(area,text='浏览器与评分控制',font=('Microsoft YaHei UI',12,'bold')).pack(anchor='w')
        row2=ttk.Frame(area);row2.pack(fill='x',pady=9)
        ttk.Button(row2,text='打开浏览器',command=lambda:self.command('connect')).pack(side='left',padx=(0,6))
        ttk.Button(row2,text='校准答卷区域',command=lambda:self.command('screenshot')).pack(side='left',padx=(0,6))
        ttk.Button(row2,text='检查页面',command=lambda:self.command('page_check')).pack(side='left',padx=4)
        ttk.Button(row2,text='API 配置中心',command=self.edit_api).pack(side='right')
        ttk.Label(area,text='首次云端处理弹窗确认一次；自动批不限份数，可随时停止。',foreground='#666666').pack(anchor='w',pady=5)
        # 平台统计是否随评分请求发送给模型。默认都不发送：单卷评分只依据卷面和细则。
        stats_box=ttk.LabelFrame(area,text='随评分请求发送平台统计（默认都不发送）',padding=6)
        stats_box.pack(fill='x',pady=(4,8))
        self.send_average_var=tk.BooleanVar(value=bool(self.cfg.get('send_average',False)))
        self.send_target_var=tk.BooleanVar(value=bool(self.cfg.get('send_target',False)))
        self.target_average_var=tk.StringVar(value=str(self.cfg.get('target_average',3.0)))
        ttk.Checkbutton(stats_box,text='把平台平均分传给模型（仅供模型自查尺度，不得据此压分或加分）',
                        variable=self.send_average_var,
                        command=self.save_stats_options).pack(anchor='w')
        ttk.Checkbutton(stats_box,text='把目标平均分传给模型（批次监测目标，不是单卷目标分）',
                        variable=self.send_target_var,
                        command=self.save_stats_options).pack(anchor='w',pady=(4,0))
        target_row=ttk.Frame(stats_box);target_row.pack(fill='x',pady=(4,0))
        ttk.Label(target_row,text='目标平均分').pack(side='left')
        target_entry=ttk.Entry(target_row,textvariable=self.target_average_var,width=8)
        target_entry.pack(side='left',padx=8)
        target_entry.bind('<Return>',lambda _e:self.save_stats_options())
        target_entry.bind('<FocusOut>',lambda _e:self.save_stats_options())
        ttk.Label(target_row,text='（须在0与题目满分之间；不勾选上面两项时此值不会被发送）',
                  foreground='#666666').pack(side='left')
        # 提交前在屏幕上停留的时间。取消勾选即不停留，只保留0.5秒让界面刷新。
        hold_row=ttk.Frame(area);hold_row.pack(fill='x',pady=(0,8))
        self.show_hold_var=tk.BooleanVar(value=float(self.cfg.get('submit_hold_seconds',3.0))>0.5)
        self.hold_seconds_var=tk.StringVar(value=f"{float(self.cfg.get('submit_hold_seconds',3.0)):g}")
        ttk.Checkbutton(hold_row,text='提交前停留以便查看成绩',variable=self.show_hold_var,
                        command=self.save_hold_option).pack(side='left')
        hold_entry=ttk.Entry(hold_row,textvariable=self.hold_seconds_var,width=5)
        hold_entry.pack(side='left',padx=6)
        hold_entry.bind('<Return>',lambda _e:self.save_hold_option())
        hold_entry.bind('<FocusOut>',lambda _e:self.save_hold_option())
        ttk.Label(hold_row,text='秒（取消勾选只停0.5秒，批得更快）',
                  foreground='#666666').pack(side='left')
        row3=ttk.Frame(area);row3.pack(fill='x',pady=12)
        ttk.Button(row3,text='▶ 开始自动检测',command=lambda:self._start_monitor()).pack(side='left',padx=(0,6))
        ttk.Button(row3,text='Ⅱ 暂停',command=lambda:self.command('monitor',False)).pack(side='left',padx=(0,6))
        ttk.Button(row3,text='重新捕获当前卷',command=lambda:self.command('force')).pack(side='left')
        ttk.Button(row3,text='识别并评分',command=self.process_current).pack(side='right')
        subrow=ttk.Frame(area);subrow.pack(fill='x',pady=(1,8))
        ttk.Button(subrow,text='▶ 自动批（自动提交）',command=self.arm_auto_submit).pack(side='left',padx=(0,9))
        ttk.Button(subrow,text='■ 停止自动批',command=self.disarm_auto_submit).pack(side='left')
        ttk.Button(subrow,text='诊断自动批',command=lambda:self.command('diagnose_submit')).pack(side='left',padx=4)
        ttk.Separator(area).pack(fill='x',pady=10)
        ttk.Label(area,text='数据管理',font=('Microsoft YaHei UI',12,'bold')).pack(anchor='w')
        dbrow=ttk.Frame(area);dbrow.pack(fill='x',pady=(7,4))
        ttk.Label(dbrow,text='数据库：').pack(side='left')
        self.db_var=tk.StringVar(value=str(self.archive.db))
        ttk.Label(dbrow,textvariable=self.db_var,foreground='#555555',
                  wraplength=430).pack(side='left',fill='x',expand=True)
        ttk.Button(dbrow,text='选择 / 新建',command=self.choose_database).pack(side='right')
        row4=ttk.Frame(area);row4.pack(fill='x',pady=9)
        ttk.Button(row4,text='查看历史',command=self.show_history).pack(side='left')
        ttk.Button(row4,text='导出 CSV',command=self.export).pack(side='left',padx=8)
        ttk.Button(row4,text='备份数据库',command=self.backup_db).pack(side='left')
        ttk.Button(area,text='核验未决提交',command=self.resolve_submissions).pack(anchor='w',pady=4)
        ttk.Button(row4,text='查看运行日志',command=self.view_logs).pack(side='left',padx=8)
        ttk.Button(row4,text='采集网页结构',command=self.export_page_structure).pack(side='left',padx=5)
        ttk.Button(row4,text='打开数据文件夹',command=self.open_folder).pack(side='right')
        ttk.Label(area,text='识别和评分选择同一视觉 API 时自动采用一次请求；自动批须手动开启。',
                  foreground='#555555').pack(anchor='w',pady=(13,0))

    def export_page_structure(self):
        if not messagebox.askyesno('采集网页结构（只读）',
            '将提取当前 Chrome 页面的 DOM、可交互控件和 iframe 结构，保存为本地 ZIP。\n\n'
            '会屏蔽学生答案、正文、输入值、图片、Cookie、密钥和网址参数。\n'
            '不会自动上传。导出后请自行检查文件，再决定是否分享。\n\n继续吗？',
            parent=self.root):
            return
        self.status_var.set('正在提取网页结构和控件信息…')
        self.command('capture_page_structure')

    def arm_auto_submit(self):
        pending=self.archive.unresolved_submissions() if hasattr(self.archive,'unresolved_submissions') else []
        if isinstance(pending,list) and pending:
            messagebox.showwarning('有未决提交','请先点击「核验未决提交」，在平台检查此前的成绩后记录核验结果。',parent=self.root)
            return
        if not self.current_img and not self.cfg.get('roi'):
            messagebox.showwarning('不能开启', '请先打开 Chrome 并校准答卷区域。')
            return
        try:
            self.api_store.credential_ready('ocr')
            self.api_store.credential_ready('grading')
        except Exception as exc:
            messagebox.showwarning('不能开启', '请先在 API 配置中心选择并保存 OCR 与评分 API：'+str(exc))
            return
        question=self.archive.get_question_by_number(self.exam_id,self.question_var.get())
        if not question or not (question.get('prompt') and question.get('rubric') and question.get('max_score')):
            messagebox.showwarning('不能开启', '当前试题缺少完整题干、评分标准或满分，不能自动提交。')
            return
        if not messagebox.askyesno('开始连续自动批阅',
            '将向所选API发送答卷，自动识别、评分，并在网站提交成绩。可能产生API费用。\n\n'
            '不限份数，持续运行到你点击停止、平台完成或出现无法安全继续的问题。\n'
            '每份评分后停留约3秒再提交。需复核结果仍按现有规则暂记0分，并保留记录。\n\n'
            '请确认网页当前是待批卷、软件题号和评分标准正确。开始吗？',parent=self.root):return
        self.cloud_var.set(True);self.cloud_authorized.set()
        self.logger.warning('用户开启连续自动批；不限制份数；已确认本次云端处理和网站提交')
        self.submission_var.set('提交：自动批已开启，等待有效评分')
        self.auto_submit_armed=True
        self.worker.auto_authorized.set()
        self.auto_remaining=None
        self.mode_var.set('自动')
        self.mode_changed()
        self.command('check_submit',self.question_var.get())
        self.status_var.set('正在校验提交控件；通过后持续自动批，直到停止或任务结束。')

    def disarm_auto_submit(self, reason=None):
        self.logger.info('自动批停用')
        self.auto_submit_armed=False
        self.worker.auto_authorized.clear()
        self.auto_remaining=None
        self.status_var.set(reason or '自动批已关闭；后续只显示建议分数。')
        self.submission_var.set('提交：自动批已停用')

    def _start_monitor(self):
        if not self.confirm_cloud_processing():return
        self.command('monitor',True)
        self.tabs.select(self.grading_tab)

    def update_progress(self):
        q=self.archive.get_question_by_number(self.exam_id,self.cfg.get('question','')) if self.exam_id else None
        self.active_question_label.set(f"{q['exam']} · 第{q['number']}题 · 满分{q['max_score']:g}分" if q else '尚未选择试题')

    def display_page_state(self,state):
        previous_kind=getattr(self,'page_state',{}).get('kind')
        self.page_state=state
        names={'disconnected':'未连接','outside':'已离开学科网','review':'回评页','marking':'正常阅卷页',
               'unrecognized':'未识别页面（请确认登录和阅卷任务）','unavailable':'同步失效'}
        summary=names.get(state.get('kind'),'未知')
        if state.get('question'): summary+=' · 网页第'+state['question']+'题'
        if state.get('completed') is not None: summary+=f" · 平台已批 {state['completed']} 份"
        if state.get('remaining') is not None: summary+=f" · 剩余 {state['remaining']} 份"
        if state.get('average') is not None:
            target = self.cfg.get('target_average') if self.cfg.get('send_target') else None
            note = f'（监测目标约{float(target):g}，仅监测）' if target else '（仅监测）'
            summary+=f" · {'个人' if state.get('average_kind')=='personal' else '平台'}均分 {state['average']:.2f}{note}"
        elif state.get('kind')=='marking':summary+=' · 平台均分未读取'
        if state.get('loading'): summary+=' · 加载中'
        if state.get('dialogs') or state.get('dialog_count'): summary+=' · 有弹窗阻挡'
        if state.get('kind')=='marking' and state.get('completed') is None:summary+=' · 平台数量未读取'
        checked=state.get('checked_at')
        self.platform_var.set('平台：'+summary+(' · '+time.strftime('%H:%M:%S',time.localtime(checked)) if checked else ''))
        if state.get('kind')=='review' and previous_kind!='review':
            self.worker.auto_authorized.clear()
            self.command('monitor',False)
            self.root.after_idle(self.open_website_review)

    def open_website_review(self):
        from website_review import WebsiteReviewWindow
        win=getattr(self,'website_review_window',None)
        if win is not None and win.winfo_exists():win.lift();return
        self.website_review_window=WebsiteReviewWindow(self)

    def command(self, action, arg=None):
        if action=='monitor' and arg is False:
            self.disarm_auto_submit()
        self.commands.put((action, arg))

    def select_valid_exam_question(self):
        exams=self.archive.exams()
        if not exams:
            self.exam_id=None
            self.cfg.update(exam='',active_exam_id='',question='',active_question_id='')
            return
        id_map={r[0]:r for r in exams}
        name_map={r[1]:r for r in exams}
        requested=self.cfg.get('active_exam_id')
        row=id_map.get(requested) or name_map.get(self.cfg.get('exam')) or exams[0]
        self.exam_id=row[0]
        self.cfg['active_exam_id']=row[0]
        self.cfg['exam']=row[1]
        qs=self.archive.questions(self.exam_id)
        chosen=next((r for r in qs if r[0]==self.cfg.get('active_question_id')),None)
        if chosen is None:
            chosen=next((r for r in qs if r[1]==self.cfg.get('question')),None)
        chosen=chosen or (qs[0] if qs else None)
        self.cfg['question']=chosen[1] if chosen else ''
        self.cfg['active_question_id']=chosen[0] if chosen else ''

    def refresh_selections(self, prefer_q=None):
        self.select_valid_exam_question()
        self.exambox['values']=[r[1] for r in self.archive.exams()]
        self.exam_var.set(self.cfg['exam'])
        rows=self.archive.questions(self.exam_id) if self.exam_id else []
        nums=[r[1] for r in rows]
        chosen=prefer_q if prefer_q in nums else self.cfg['question']
        self.qbox['values']=nums
        self.question_var.set(chosen)
        self.update_progress()

    def update_exam(self, _event=None):
        wanted=self.exam_var.get().strip()
        found=next((r for r in self.archive.exams() if r[1]==wanted),None)
        if not found:return
        self.exam_id=found[0]
        self.cfg['exam']=wanted
        self.cfg['active_exam_id']=self.exam_id
        questions=self.archive.questions(self.exam_id)
        self.cfg['question']=questions[0][1] if questions else ''
        self.cfg['active_question_id']=questions[0][0] if questions else ''
        save_config(self.cfg)
        self.refresh_selections()
        self.reset_current_question()
        self.status_var.set('已切换试卷：'+wanted)

    def reset_current_question(self):
        # Never silently re-label an on-screen answer as a different question.
        self.command('monitor', False)
        self.disarm_auto_submit()
        self.current_answer=None;self.current_img=None
        self.current_generation+=1
        self.reset_panels()
        self.command('new_question',self.cfg.get('question'))
        self.status_var.set('已暂停监听：请确认网页切换到正确题号后再点「开始自动检测」。')

    def question_changed(self, _event=None):
        self.cfg['question']=self.question_var.get()
        q=self.archive.get_question_by_number(self.exam_id,self.cfg['question'])
        self.cfg['active_question_id']=q['question_id'] if q else ''
        save_config(self.cfg)
        self.reset_current_question()

    def mode_changed(self, _event=None):
        self.cfg['mode']=self.mode_var.get()
        save_config(self.cfg)

    def activate_managed_question(self,q):
        self.cfg['exam']=q['exam'];self.cfg['question']=q['number']
        self.cfg['active_exam_id']=q['exam_id'];self.cfg['active_question_id']=q['question_id']
        save_config(self.cfg)
        self.refresh_selections(q['number'])
        self.reset_current_question()
        self.status_var.set(f'已选择 {q["exam"]} 第{q["number"]}题。请确保学科网页也显示这一题。')

    def open_manager(self):
        if self.manager and self.manager.winfo_exists():
            self.manager.lift();return
        self.manager=Manager(self.root,self.archive,self.activate_managed_question,
            lambda:self.api_model('summary'),
            lambda:self.confirm_cloud_processing(),on_rule_change=self.invalidate_context)
        def closing():
            if self.manager.running:
                self.manager.cancel_summary()
                return
            self.manager.destroy();self.manager=None
            self.refresh_selections()
            save_config(self.cfg)
        self.manager.protocol('WM_DELETE_WINDOW',closing)

    def choose_database(self):
        if self.in_flight or self.background_tasks or self.worker.monitoring or (self.manager and self.manager.winfo_exists()):
            messagebox.showwarning('请先暂停','请先暂停自动检测、关闭试卷管理窗口，并完成正在执行的任务，再切换数据库。')
            return
        create=messagebox.askyesno('数据库选择','选择「是」新建数据库；选择「否」定位已有数据库。')
        if create:
            target=filedialog.asksaveasfilename(title='新建数据库',
                defaultextension='.db',filetypes=[('SQLite 数据库','*.db')],
                initialdir=str(DATA_DIR),initialfile='grading-new.db')
        else:
            target=filedialog.askopenfilename(title='定位已有数据库',
                filetypes=[('SQLite 数据库','*.db *.sqlite *.sqlite3')],initialdir=str(DATA_DIR))
        if not target:return
        target=Path(target).resolve()
        # Restrict database location to project root for portable one-folder upgrades.
        try:target.relative_to(ROOT.resolve())
        except ValueError:
            messagebox.showwarning('路径不在项目内',
                '根据当前项目约定，数据库需要放在 xkw-ai-grader 项目根目录内（推荐 data/）。')
            return
        if target.suffix.lower() not in ('.db','.sqlite','.sqlite3'):
            messagebox.showwarning('文件类型','请选择 .db / .sqlite / .sqlite3 数据库。');return
        try:
            other=Archive(target,BACKUPS)
            other.import_legacy_config(self.cfg)
            self.archive=other;self.cfg['db_path']=relative_db_path(target)
            save_config(self.cfg)
            self.select_valid_exam_question()
            self.refresh_selections()
            self.reset_current_question()
            self.db_var.set(str(self.archive.db))
            self.update_progress()
            self.status_var.set('已连接数据库：'+str(target))
        except Exception as exc:messagebox.showerror('切换数据库失败',str(exc))

    def _set_phase(self, label, duration=None):
        self.phase_var.set(label)
        self._phase_start = time.monotonic() if duration is None else None
        self.elapsed_var.set('' if duration is None else f'{duration:.1f}s')

    def _phase_tick(self):
        if self.stop_flag:return
        self.refresh_action_buttons()
        if self._phase_start is not None:
            self.elapsed_var.set(f'{time.monotonic()-self._phase_start:.1f}s')
        self.root.after(300,self._phase_tick)

    def open_calibration(self):
        from calibration_ui import CalibrationWindow
        if self.calibration_window and self.calibration_window.winfo_exists():
            self.calibration_window.lift();return
        q=self.archive.get_question_by_number(self.exam_id,self.question_var.get())
        if not q:
            messagebox.showwarning('未选试题','请先选择已有试题。');return
        self.calibration_window=CalibrationWindow(self.root,self,q)

    def calibrate_review(self):
        self.command('review_screenshot')

    def on_review_roi(self,roi):
        self.cfg['review_roi']=roi
        save_config(self.cfg)
        if self.calibration_window and self.calibration_window.winfo_exists():
            self.calibration_window.status.set('已保存回评专用截取区域。准备采集。')

    def start_review_collection(self):
        if not self.cfg.get('review_roi'):
            messagebox.showwarning('先校准','请在试卷回评页点击「校准回评截图区域」，框选左侧答案。');return
        if not self.calibration_window or not self.calibration_window.winfo_exists():return
        q=self.calibration_window.question
        self.review_question_id=q['question_id']
        self.command('collect_review',{'roi':self.cfg['review_roi'],'number':q['number']})
        self.calibration_window.status.set('正在采集；只读获取老师分数。')
        self._set_phase('回评样本采集中')

    def stop_review_collection(self):
        self.worker.review_cancel.set()

    def on_review_sample(self,task_key,serial,number,teacher_score,img):
        qid=self.review_question_id
        if not qid:return
        q=self.archive.question(qid)
        if not q or str(q['number'])!=str(number):return
        buffer=io.BytesIO();img.save(buffer,format='PNG')
        content=buffer.getvalue()
        digest=hashlib.sha256(content).hexdigest()
        image_dir=DATA_DIR/'images'/'calibration'/task_key
        image_dir.mkdir(parents=True,exist_ok=True)
        path=image_dir/f'q{number}_row{int(serial)}_{digest[:12]}.png'
        # Pre-check existing binding before writing anything.
        self.archive.upsert_calibration(qid,task_key,serial,teacher_score,digest,path.relative_to(ROOT))
        if not path.is_file():path.write_bytes(content)
        if self.calibration_window and self.calibration_window.winfo_exists():
            self.calibration_window.refresh()

    def reset_panels(self):
        self.score_var.set('—')
        self.replace_text(self.reason, '')
        self.replace_text(self.ocr, '')

    @staticmethod
    def replace_text(widget, value):
        previous=widget.cget('state')
        widget.configure(state='normal')
        widget.delete('1.0', 'end')
        widget.insert('1.0', value or '')
        widget.configure(state=previous)

    def invalidate_context(self):
        self.task_epoch+=1
        self.worker.review_cancel.set()
        self.current_generation+=1
        self.disarm_auto_submit('任务上下文已变更，自动批已停用；请重新处理当前卷')
        self.reset_panels()

    def on_roi(self, roi):
        self.invalidate_context()
        self.current_answer=None
        self.current_img=None
        self.cfg['roi'] = roi
        self.cfg['capture_mode']='roi'
        self.capture_mode_var.set('框选区域')
        self.command('set_capture_mode','roi')
        save_config(self.cfg)
        self.command('set_roi', roi)

    def save_stats_options(self, _event=None):
        """Persist whether platform statistics are sent with a grading request."""
        raw = self.target_average_var.get().strip()
        try:
            value = float(raw)
            if not math.isfinite(value) or not 0 < value:
                raise ValueError
        except (TypeError, ValueError):
            # Keep the previous valid value and tell the user, rather than saving junk.
            self.target_average_var.set(str(self.cfg.get('target_average', 3.0)))
            self.status_var.set('目标平均分必须是大于 0 的数字，已保留原值。')
            return
        self.cfg['target_average'] = value
        self.cfg['send_average'] = bool(self.send_average_var.get())
        self.cfg['send_target'] = bool(self.send_target_var.get())
        save_config(self.cfg)
        parts = []
        if self.cfg['send_average']:
            parts.append('发送平台平均分')
        if self.cfg['send_target']:
            parts.append(f'发送目标平均分 {value:g}')
        self.status_var.set('平台统计设置已保存：' + ('、'.join(parts) if parts else '两项都不发送，模型只看卷面和细则'))

    # A grading failure on one paper is recoverable: mark 3 and continue. Anything
    # that means "I cannot trust the page or the screenshot" is not, because the
    # wrong paper could then be graded or submitted.
    HARD_STOP_MARKERS = ('截图异常', '不是完整当前单份作答', '网页', '浏览器', '题号',
                         '图像已经改变', '已放弃等待', '未在自动监听')

    def _can_mark_pending(self, message, identity):
        """True when a failed paper can be submitted as a pending 3 instead of stopping."""
        if not getattr(self, 'double_pass', True):
            return False
        if self.current_img is None or identity in self.auto_submit_pending:
            return False
        text = str(message or '')
        if any(marker in text for marker in self.HARD_STOP_MARKERS):
            return False
        return True

    def _submit_pending_marker(self, identity, generation, message):
        """Record and submit the pending sentinel for a paper that failed to grade."""
        q = self.archive.get_question_by_number(self.exam_id, self.question_var.get())
        if not q:
            self.disarm_auto_submit('当前试题不存在，无法标记待定分')
            return
        maximum = float(q['max_score'] or 0)
        if SENTINEL > maximum:
            # A question that cannot score 3 (e.g. a 2-point question) must not get a value
            # outside its range; leave it for manual handling instead of submitting junk.
            self.disarm_auto_submit(f'本题满分{maximum:g}，无法用{SENTINEL}分标记待定，请人工处理本份')
            return
        self.logger.warning('评分失败改记待定%s分并继续：%s', SENTINEL, str(message)[:150])
        self.archive.put_metadata('pending:' + identity,
            {'created_at': datetime.now().isoformat(), 'protocol': PROTOCOL,
             'score': SENTINEL, 'reason': str(message)[:500]})
        self.auto_submit_pending.add(identity)
        self.archive.observe_score(identity, SENTINEL, 'submission_prepared')
        self.command('submit_ai', (SENTINEL, self.current_img.copy(), maximum, identity, generation))

    def save_hold_option(self, _event=None):
        """Persist how long a finished paper stays on screen before submission."""
        if not self.show_hold_var.get():
            self.cfg['submit_hold_seconds'] = 0.5
            save_config(self.cfg)
            self.status_var.set('已关闭提交前停留；每份只停0.5秒。')
            return
        try:
            value = float(self.hold_seconds_var.get().strip())
            if not math.isfinite(value) or value <= 0.5 or value > 60:
                raise ValueError
        except (TypeError, ValueError):
            self.hold_seconds_var.set(f"{float(self.cfg.get('submit_hold_seconds',3.0)):g}")
            self.status_var.set('停留秒数需在0.5与60之间，已保留原值。')
            return
        self.cfg['submit_hold_seconds'] = value
        save_config(self.cfg)
        self.status_var.set(f'提交前停留已设为 {value:g} 秒。')

    def on_capture(self, img, session_id, page_state=None, auto_process=True):
        self.capture_page_state=page_state or {}
        # Distinct local capture identity, not just a hash (blank answers may look identical).
        self.current_generation += 1
        generation = self.current_generation
        self.reset_panels()
        self.current_img = img
        source=img.info.get('xkw_capture_mode','unknown')
        self.capture_source_var.set('本份：'+{'roi':'框选区域','element':'自动定位'}.get(source,'未知来源'))
        img_buffer = io.BytesIO()
        img.save(img_buffer, 'PNG')
        digest = hashlib.sha256(img_buffer.getvalue()).hexdigest()
        image_dir = DATA_DIR / 'images' / datetime.now().strftime('%Y%m')
        image_dir.mkdir(parents=True, exist_ok=True)
        filename = f'{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:9]}.png'
        path = image_dir / filename
        path.write_bytes(img_buffer.getvalue())
        q=self.archive.get_question_by_number(self.exam_id,self.question_var.get())
        if q is None:
            self.status_var.set('当前试题不存在，请在管理界面选择题目。')
            return
        self.current_answer = self.archive.add_answer(session_id, q['exam'], q['number'], digest, path.relative_to(ROOT), q['question_id'])
        self.update_progress()
        self._set_phase('已获取新答卷')
        self.status_var.set('已捕获一份答卷并在本地保存。' + ('正在自动评分…' if self.mode_var.get()=='自动' else '按需模式：查看后点击「识别并评分」。'))
        if auto_process and self.mode_var.get() == '自动':
            self.process_current(quiet=True)

    def api_model(self, role):
        profile = self.api_store.credential_ready(role)
        return (self.api_store.secret(profile['id']),profile['model'],profile['base_url'])

    def api_model_identity(self, role):
        profile = self.api_store.credential_ready(role)
        return profile_fingerprint(profile)+':'+PROTOCOL

    def api_ocr(self, image, profile=None, structured=False, cancel_check=None):
        profile = profile or self.api_store.credential_ready('ocr')
        api_key = self.api_store.secret(profile['id'])
        if profile['provider'] == 'baidu':
            text = baidu_handwriting(image, api_key,
                                    self.api_store.secret(profile['id'], 'secret_key'),cancel_check=cancel_check)
            info={'text':text,'uncertain':False,'uncertainty_available':False}
        else:
            if cancel_check is not None and not cancel_check():raise RuntimeError('任务已停止，不再发送OCR请求')
            info = vision_ocr(image, api_key, profile['model'], profile['base_url'],structured=True)
            text=info['text']
        return (info if structured else text), profile['name']

    def process_current(self, quiet=False, force=False, corrected_text=None, pass_index=1, carry=None):
        if not self.current_answer or self.current_img is None:
            self.status_var.set('尚未发现答卷；先登录、校准区域，再开始检测')
            return
        if not self.cloud_var.get() and (quiet or not self.confirm_cloud_processing()):
            self.status_var.set('尚未确认本次云端处理，未发送请求。')
            return
        identity = self.current_answer
        if identity in self.in_flight:
            self.status_var.set('当前答卷识别进行中，请勿重复请求')
            return
        try:
            ocr_profile = self.api_store.credential_ready('ocr') if corrected_text is None else None
            grading_profile = (self.api_store.credential_ready('grading')
                               if self.api_store.selected.get('grading') else None)
        except Exception as exc:
            self.status_var.set('API 未配置：' + str(exc))
            if not quiet:messagebox.showwarning('请配置 API', str(exc), parent=self.root)
            return
        if corrected_text is not None and not grading_profile:
            self.status_var.set("请先选择评分模型，再修正 OCR 重评")
            return
        self.in_flight.add(identity)
        self.cloud_authorized.set()
        generation = self.current_generation
        question = self.archive.get_question_by_number(self.exam_id,self.question_var.get())
        if question is None:
            self.in_flight.discard(identity)
            self.status_var.set('当前试题不存在，请打开试题管理')
            return
        cfg = getattr(self, 'cfg', {}) or {}
        question['platform_grading_context']=platform_grading_context(
            self.page_state,question,self.capture_page_state,{
                'send_average':bool(cfg.get('send_average',False)),
                'send_target':bool(cfg.get('send_target',False)),
                'target_average':cfg.get('target_average',3.0)})
        archive=self.archive
        epoch=self.task_epoch
        context_page=dict(self.capture_page_state)
        img = self.current_img.copy()
        combined = corrected_text is None and can_combine(ocr_profile, grading_profile) and bool(
            question.get('prompt') and question.get('rubric') and question.get('max_score'))
        model_key = (self.api_model_identity('grading')+':platform-context-v1:'+context_fingerprint(question['platform_grading_context'])) if grading_profile else ''
        # Each sampling round gets its own cache identity, so pass 2 is a real new
        # request against the same image bytes and the same parameters.
        model_key = pass_key(model_key, pass_index)
        ocr_cache_key=(profile_fingerprint(ocr_profile) if ocr_profile else 'manual')+':'+PROTOCOL
        api_key = self.api_store.secret(grading_profile['id']) if grading_profile else ''
        model = grading_profile['model'] if grading_profile else ''
        url = grading_profile['base_url'] if grading_profile else ''
        self.status_var.set('正在一体化 OCR + 评分…' if combined else '正在进行文字识别…')
        self._set_phase('一体化识别评分中' if combined else 'OCR / 视觉识别中')
        self.logger.info('任务开始：题号=%s; 识别配置=%s; 评分配置=%s; gen=%s',
                         question.get('number'),ocr_profile['name'] if ocr_profile else '人工修正',grading_profile['name'] if grading_profile else '关闭评分',generation)
        self.logger.info('本份评分候选平台统计（缓存命中时不发送）：%s',question['platform_grading_context'])
        self.current_request={'answer_id':identity,'question':{k:question.get(k) for k in ('number','type','prompt','rubric','max_score','platform_grading_context')},
                              'capture_mode':img.info.get('xkw_capture_mode','unknown'),'model':model,
                              'grading_request_parameters':({**grading_request_options(url,model),
                                  'response_format':grading_profile.get('output_mode','json_object')} if grading_profile else None),
                              'ocr_request_parameters':({**grading_request_options(ocr_profile['base_url'],ocr_profile['model']),
                                  'response_format':'json_object'} if ocr_profile and ocr_profile.get('provider')!='baidu' else None),
                              'grading_protocol':PROTOCOL,
                              'score_calculation':'内容参照＋整体分档＋程序执行封顶保底' if uses_holistic_contract(question) else '独立角度判断＋程序算分' if uses_angle_contract(question) else '通用分项校验',
                              'processing_mode':'一体化' if combined else '人工修正后文本评分' if corrected_text is not None else '分离式',
                              'manual_ocr':corrected_text}
        request_snapshot=dict(self.current_request)
        original_ocr=self.ocr.get('1.0','end-1c') if corrected_text is not None else None
        def task_active():return (not self.stop_flag and epoch==self.task_epoch and generation==self.current_generation
                                 and identity==self.current_answer and self.cloud_authorized.is_set())
        def go():
            try:
                if not task_active():return
                if combined:
                    # One image+rubric request, keyed separately from text-only grade caches.
                    fingerprint = rubric_fingerprint(question)+':vision-v1:'+hashlib.sha256(img.tobytes()).hexdigest()[:16]
                    joint_model_key = model_key + ':one-pass-v1'
                    cached = None if force else archive.get_grade(identity, joint_model_key, fingerprint)
                    if cached is None:
                        t0 = time.monotonic()
                        cached = grade_image(img, question, api_key, model, url,response_mode=grading_profile.get('output_mode','json_object'),cancel_check=task_active)
                        joint_elapsed = time.monotonic() - t0
                        ocr_text = cached['ocr_text']
                        archive.save_ocr(identity, ocr_text, profile_id=ocr_cache_key)
                        cached['_page_context']=context_page
                        cached['_protocol']=PROTOCOL
                        cached['_rubric']=rubric_fingerprint(question)
                        cached['_processing_mode']='一体化'
                        cached['_platform_context']=question['platform_grading_context']
                        cached['_input_snapshot']=dict(request_snapshot)
                        archive.add_grade(identity, cached, joint_model_key, fingerprint,
                                               float(question['max_score']), question)
                        self.logger.info('一体化识别评分成功：配置=%s；耗时=%.2fs；OCR长度=%s；复核=%s',
                                         grading_profile['name'],joint_elapsed,len(ocr_text),cached['needs_review'])
                    else:
                        cached['_cache_hit']=True
                        joint_elapsed = 0.0
                        ocr_text = cached.get('ocr_text','')
                        archive.save_ocr(identity, ocr_text, profile_id=ocr_cache_key)
                        self.logger.info('一体化评分缓存命中；无云端请求')
                    self.events.put(('joint_done', identity, generation, ocr_text, cached, joint_elapsed, pass_index))
                    return
                if corrected_text is not None:
                    ocr_text=corrected_text;ocr_elapsed=0.0
                    ocr_info={'text':ocr_text,'uncertain':False,'source':'manual_correction'}
                    revision='manual-ocr:'+identity+':'+uuid.uuid4().hex
                    archive.put_metadata(revision,{'original':original_ocr,'corrected':ocr_text,'created_at':datetime.now().isoformat()})
                    archive.save_ocr(identity,ocr_text,profile_id=revision)
                else:
                    # A manual force-run re-reads the image. An automatic second sampling
                    # pass reuses the recognised text: the point is to re-sample the
                    # judgement, not to change the input between the two passes.
                    reread = force and pass_index == 1
                    ocr_text = None if reread else archive.get_ocr(identity, ocr_cache_key)
                    if not ocr_text:
                        t0=time.monotonic()
                        ocr_info, source_name = self.api_ocr(img, ocr_profile,structured=True,cancel_check=task_active)
                        ocr_text=ocr_info['text']
                        ocr_elapsed=time.monotonic()-t0
                        archive.save_ocr(identity, ocr_text, profile_id=ocr_cache_key)
                        archive.put_metadata('ocr:'+identity+':'+ocr_cache_key,ocr_info)
                        self.logger.info('文字识别成功：配置=%s；%.2fs；长度=%s（内容不记录）',
                                         source_name,ocr_elapsed,len(ocr_text))
                    else:
                        ocr_elapsed=0.0
                        archive.activate_ocr_profile(identity,ocr_cache_key)
                        self.logger.info('文字识别缓存命中；已切换至当前配置，无云端 OCR 请求')
                    ocr_info=archive.get_metadata('ocr:'+identity+':'+ocr_cache_key,{'uncertain':False})
                self.events.put(('ocr_done', identity, generation, ocr_text, ocr_elapsed))
                if not grading_profile:
                    self.events.put(('info_if_current', identity, generation, 'OCR 已保存。当前未选择评分模型，不调用 AI 评分。'))
                    return
                if not question.get('prompt') or not question.get('rubric') or not question.get('max_score'):
                    self.events.put(('info_if_current', identity, generation, 'OCR 已保存。当前题未配置完整评分标准，未调用 AI 模型。'))
                    return
                fingerprint = rubric_fingerprint(question)+':'+hashlib.sha256(ocr_text.encode('utf-8')).hexdigest()[:16]
                result = None if force else archive.get_grade(identity, model_key, fingerprint)
                if result is None:
                    t0=time.monotonic()
                    if not task_active():return
                    result = grade_text(ocr_text, question, api_key, model, url,response_mode=grading_profile.get('output_mode','json_object'),ocr_uncertain=ocr_info.get('uncertain',False),cancel_check=task_active)
                    ai_elapsed=time.monotonic()-t0
                    result['_page_context']=context_page
                    result['_protocol']=PROTOCOL
                    result['_rubric']=rubric_fingerprint(question)
                    result['_processing_mode']='人工修正后文本评分' if corrected_text is not None else '分离式'
                    result['_platform_context']=question['platform_grading_context']
                    result['_manual_ocr']=corrected_text is not None
                    result['_input_snapshot']={**request_snapshot,'ocr_text':ocr_text}
                    archive.add_grade(identity, result, model_key, fingerprint,
                                           float(question['max_score']), question)
                    self.logger.info('AI 评分成功：模型配置=%s；耗时=%.2fs；是否复核=%s',
                                     grading_profile['name'],ai_elapsed,result.get('needs_review'))
                else:
                    result['_cache_hit']=True
                    ai_elapsed=0.0
                    self.logger.info('评分缓存命中；无云端评分请求')
                self.events.put(('grade_done', identity, generation, result, ai_elapsed, pass_index))
            except Exception as exc:
                # Keep the failed output locally so a grading failure does not erase
                # readable OCR or leave only a short arithmetic error to investigate.
                failed_output=getattr(exc,'last_output',None)
                if failed_output:
                    try:
                        archive.put_metadata('model-error:'+identity,{'created_at':datetime.now().isoformat(),
                            'protocol':PROTOCOL,'error':str(exc),'model_output':failed_output})
                        failed_raw=json.loads(failed_output)
                        failed_text=failed_raw.get('ocr_text') if isinstance(failed_raw,dict) else None
                        if combined and isinstance(failed_text,str) and 0<len(failed_text.strip())<=15000:
                            archive.save_ocr(identity,failed_text.strip(),profile_id=ocr_cache_key)
                            archive.put_metadata('ocr:'+identity+':'+ocr_cache_key,
                                {'uncertain':'[不清]' in failed_text,'source':'failed_visual_response'})
                            self.events.put(('ocr_done',identity,generation,failed_text.strip(),0.0))
                    except Exception:
                        self.logger.warning('未能保存本次失败结果的本地诊断；gen=%s',generation)
                self.logger.exception('任务执行失败；gen=%s；错误类型=%s',generation,type(exc).__name__)
                self.events.put(('error_if_current', identity, generation, '识别/评分：' + str(exc)))
            finally:
                self.events.put(('worker_complete', identity))
        threading.Thread(target=go, daemon=True, name='grade-worker').start()

    def drain_events(self):
        try:
            for _ in range(40):
                event, *args = self.events.get_nowait()
                if event == 'page_state':
                    self.display_page_state(args[0])
                elif event == 'website_review_event':
                    kind,*values=args
                    if kind=='done':self.background_tasks=max(0,self.background_tasks-1)
                    win=getattr(self,'website_review_window',None)
                    if win is not None and win.winfo_exists():win.event(kind,*values)
                elif event == 'page_inspection':
                    win=tk.Toplevel(self.root);win.title('页面只读检查 · 仅显示网页状态')
                    box=scrolledtext.ScrolledText(win,wrap='word',width=90,height=26)
                    box.pack(fill='both',expand=True)
                    box.insert('1.0','不会填写、提交或跳过答卷。\n答卷唯一ID尚未适配；已批数量不能作为卷号。\n\n'+json.dumps(args[0],ensure_ascii=False,indent=2))
                    box.configure(state='disabled')
                elif event == 'auto_stopped':
                    self.disarm_auto_submit(args[0])
                elif event == 'submission_finished':
                    identity,generation,value=args
                    self.archive.observe_score(identity,value,'platform_task_finished_observed')
                    self.disarm_auto_submit('平台提示任务结束；请核对最后一份成绩')
                elif event == 'page_structure_saved':
                    self.status_var.set('网页结构已保存：'+args[0]+'；可自行检查后上传诊断ZIP。')
                    messagebox.showinfo('诊断文件已导出',
                        '已保存脱敏网页结构诊断包：\n'+args[0]+'\n\n不会自动上传，请核查后再分享。', parent=self.root)
                elif event == 'status':
                    self.status_var.set(args[0]); self.logger.info('状态：%s',args[0])
                elif event == 'error':
                    self.logger.error('浏览器异常：%s',args[0])
                    self.disarm_auto_submit()
                    self.status_var.set('错误：' + args[0])
                    self._set_phase('操作失败',0)
                    if self.calibration_window and self.calibration_window.winfo_exists():
                        self.calibration_window.status.set('操作失败：'+args[0])
                elif event == 'calibrate': ROISelector(self.root, args[0], self.on_roi)
                elif event == 'calibrate_review': ROISelector(self.root,args[0],self.on_review_roi)
                elif event == 'review_sample':
                    try:self.on_review_sample(*args)
                    except Exception as exc:
                        if self.calibration_window and self.calibration_window.winfo_exists():
                            self.calibration_window.status.set('保存校准记录失败：'+str(exc))
                elif event == 'review_status':
                    if self.calibration_window and self.calibration_window.winfo_exists():
                        self.calibration_window.status.set(args[0])
                elif event == 'review_progress':
                    if self.calibration_window and self.calibration_window.winfo_exists():
                        self.calibration_window.status.set(f'已读取 {args[0]} 份 · 跳过 {args[1]} 份 · 第 {args[2] or "?"} 页')
                elif event == 'review_complete':
                    self._set_phase('采集完成',0)
                    if self.calibration_window and self.calibration_window.winfo_exists():
                        self.calibration_window.refresh()
                        self.calibration_window.status.set(f'采集结束：{args[0]["captured"]} 份，跳过 {args[0]["skipped"]} 份；可以开始 OCR/AI 对照。')
                elif event == 'capture':
                    self.on_capture(*args)
                elif event == 'switch_pending':
                    self.current_answer = None
                    self.current_img = None
                    self.current_generation += 1  # invalidate delayed old model responses
                    self.reset_panels()
                    self.status_var.set('疑似换卷：旧分数已隐藏，等待新答卷图像稳定…')
                    self._set_phase('换卷加载中')
                elif event == 'joint_done':
                    identity, generation, text, score, elapsed = args[:5]
                    pass_index = args[5] if len(args) > 5 else 1
                    if generation == self.current_generation and identity == self.current_answer:
                        self._latest_timings['OCR'] = 0.0
                        self.replace_text(self.ocr, text)
                        self.status_var.set(f'一体化 OCR + AI 评分完成，共 {elapsed:.1f}s。')
                        self.logger.info('UI 一体化完成：%.2fs；OCR长度=%d（内容不记录）',elapsed,len(text))
                        # Reuse the single grade-handling route so auto-batch checks remain identical.
                        self.events.put(('grade_done', identity, generation, score, elapsed, pass_index))
                elif event == 'ocr_done':
                    identity, generation, text, ocr_elapsed = args
                    if generation == self.current_generation and identity == self.current_answer:
                        self.logger.info('UI OCR 完成: %.2fs',ocr_elapsed)
                        self.replace_text(self.ocr, text)
                        self.status_var.set(f'OCR 原文已保存（{ocr_elapsed:.1f}s）。正在生成评分建议…')
                        self._latest_timings['OCR']=ocr_elapsed
                        self._set_phase('AI 评分中')
                        self.update_progress()
                elif event == 'grade_done':
                    identity, generation, score, ai_elapsed = args[:4]
                    # Older emitters and tests omit the pass index; treat that as pass 1.
                    pass_index = args[4] if len(args) > 4 else 1
                    if generation == self.current_generation and identity == self.current_answer:
                        q_now=self.archive.get_question_by_number(self.exam_id,self.question_var.get())
                        if not q_now or score.get('_rubric')!=rubric_fingerprint(q_now):
                            self.disarm_auto_submit('评分标准已改变，旧评分仅保存历史；请重新评分')
                            continue
                        self.logger.info('UI 评分完成: %.2fs；自动批=%s；第%s轮',ai_elapsed,self.auto_submit_armed,pass_index)
                        self.current_request=score.get('_input_snapshot') or {'answer_id':identity,'status':'历史缓存缺少原始输入快照，请重跑 API 查看本次输入'}
                        self.current_request={**self.current_request,'cache_hit':bool(score.get('_cache_hit'))}
                        value=effective_grade(score)
                        self.replace_text(self.reason,render_grade(score))
                        self.update_progress()
                        # Double grading: the first pass records its score and starts the
                        # second pass on the same image bytes with the same parameters.
                        # Only the reconciled outcome may be submitted.
                        if getattr(self, 'double_pass', True) and self.auto_submit_armed and pass_index < PASSES:
                            if not hasattr(self, 'pass_results'):
                                self.pass_results = {}
                            # Keep the full result of each pass so a disagreement can be
                            # explained on screen without digging through history.
                            self.pass_results[identity] = {pass_index: value, f'payload{pass_index}': score}
                            self.score_var.set(f'{value:g} 分 · 第{pass_index}次评分完成，正在第{pass_index+1}次核对')
                            self.status_var.set(f'第{pass_index}次评分 {value:g} 分；正在用同一张答卷做第{pass_index+1}次评分…')
                            self._set_phase(f'第{pass_index+1}次评分中')
                            self.process_current(quiet=True, force=True, pass_index=pass_index+1)
                            continue
                        if getattr(self, 'double_pass', True) and self.auto_submit_armed and pass_index == PASSES:
                            seen = getattr(self, 'pass_results', {}).get(identity, {})
                            verdict = reconcile(seen.get(1), value, float(q_now['max_score']))
                            self.pass_results.pop(identity, None)
                            value = verdict['final']
                            self.logger.warning('双批结论：%s；提交分=%s', verdict['reason'], value)
                            self.score_var.set(f'{value:g} 分' + (' · 两次不一致，待定3分' if verdict['divergent'] else ' · 两次一致'))
                            self.status_var.set(verdict['reason'])
                            if verdict['divergent']:
                                # Show both passes side by side so the difference is visible
                                # during the 3-second hold, without opening history.
                                first = seen.get('payload1')
                                self.replace_text(self.reason,
                                    double_reason(first, seen.get(1), score, value))
                        else:
                            self.score_var.set(f'{value:g} 分'+(' · 暂记，待复核' if score['needs_review'] else ''))
                            self.status_var.set(f"{score.get('_processing_mode','评分')}完成 · {ai_elapsed:.1f}秒 · 已保存")
                        self._set_phase('评分完成',ai_elapsed)
                        if self.auto_submit_armed:
                            val=value
                            if (val is None or
                                not isinstance(val,(float,int)) or isinstance(val,bool) or
                                self.current_img is None or identity in self.auto_submit_pending or
                                '确认改分' in self.ocr.get('1.0','end') or
                                '试卷回评' in self.ocr.get('1.0','end') or
                                '提交分数' in self.ocr.get('1.0','end')):
                                self.disarm_auto_submit('本份尚不满足提交条件，未提交；请核对当前结果和截图。')
                            else:
                                q=self.archive.get_question_by_number(self.exam_id,self.question_var.get())
                                if q:
                                    self.auto_submit_pending.add(identity)
                                    self.archive.observe_score(identity,val,'submission_prepared')
                                    self.command('submit_ai',(val,self.current_img.copy(),q['max_score'],identity,generation))
                elif event in ('info_if_current','error_if_current'):
                    if event=='error_if_current': self.logger.error('任务失败（详情见任务日志）：%s',args[2][:180])
                    identity, generation, msg = args
                    if generation == self.current_generation and identity == self.current_answer:
                        self.status_var.set(('错误：' if event=='error_if_current' else '') + msg)
                        if event=='error_if_current':
                            self.score_var.set('评分失败')
                            self.replace_text(self.reason,'本次未生成可用评分。\n'+msg)
                        self._set_phase('请求失败' if event=='error_if_current' else '等待',0)
                        if self.auto_submit_armed:
                            # One paper's failure must not stop a batch. Mark it with the
                            # pending sentinel so it can be found and corrected later, then
                            # keep going. A hard failure (browser, page, capture) still stops.
                            if event == 'error_if_current' and self._can_mark_pending(msg, identity):
                                self._submit_pending_marker(identity, generation, msg)
                                self.score_var.set('3 分 · 评分异常，已按待定3分提交')
                                self.status_var.set('本份评分异常，已按待定3分提交，继续批下一份。')
                                self._set_phase('待定3分')
                            else:
                                self.disarm_auto_submit(msg)
                elif event == 'worker_complete': self.in_flight.discard(args[0])
                elif event == 'submit_diagnostic':
                    self.logger.info('自动批诊断：%s',args[0][:250])
                    self.status_var.set(args[0])
                    self.tabs.select(self.settings_tab)
                elif event == 'submit_controls_ok':
                    self.status_var.set(args[0]+'。按「开始自动检测」即可执行；已开启自动评分。')
                    self.command('monitor',True)
                    self.tabs.select(self.grading_tab)
                elif event == 'submission_state':
                    identity,generation,message=args
                    if identity==self.current_answer and generation==self.current_generation:
                        self.status_var.set(message)
                    self.submission_var.set('提交：'+message)
                elif event == 'submit_clicked':
                    identity,generation,value=args
                    self.archive.observe_score(identity,value,'auto_submit_clicked_unverified')
                    self.submission_var.set('提交：已点击，等待平台换卷')
                elif event == 'submit_next_displayed':
                    identity,generation,value=args
                    self.archive.observe_score(identity,value,'next_ready_with_platform_evidence')
                    self.submission_var.set('提交：已观察到下一卷就绪')
                    self.update_progress()
                elif event == 'submission_warning':
                    self.logger.warning('自动提交警告：%s',args[0])
                    self.disarm_auto_submit()
                    self.status_var.set(args[0])
                    messagebox.showwarning('自动提交已暂停',args[0],parent=self.root)
        except queue.Empty:
            pass
        if not self.stop_flag:
            self.root.after(110, self.drain_events)

    def edit_api(self):
        win=APIProfilesWindow(self.root, self.api_store,
            on_change=self.invalidate_context)
        win.focus_set()

    def show_review_queue(self):
        open_review_queue(self)

    def resolve_submissions(self):
        rows=self.archive.unresolved_submissions()
        if not rows:
            messagebox.showinfo('未决提交','没有未决提交记录。',parent=self.root);return
        for aid,exam,number,status in rows:
            if not messagebox.askyesno('人工核验未决提交',f'{exam} 第{number}题\n本地答卷ID：{aid}\n状态：{status}\n\n请先在历史记录中查看原图，并在平台核验该份成绩。\n是否已完成核验？本操作只记核验，不会重新提交。',parent=self.root):break
            self.archive.observe_score(aid,'checked','manually_checked')

    def confirm_cloud_processing(self,parent=None):
        if self.cloud_var.get():return True
        if not messagebox.askyesno('本次云端处理确认',
                '识别和评分会将答卷发送给你选择的API，可能产生费用。\n本次启动确认一次，后续不再重复询问。\n\n是否继续？',parent=parent or self.root):return False
        self.cloud_var.set(True);self.cloud_authorized.set()
        return True

    def cloud_changed(self):
        if self.cloud_var.get():
            self.cloud_authorized.set()
        else:
            self.cloud_authorized.clear()
            if self.manager and self.manager.winfo_exists():self.manager.cancel.set()
            self.invalidate_context()
            self.status_var.set('云端授权已撤回：不再发出新请求或提交；已发出的请求可能仍需等待返回')

    def view_logs(self):
        """Browse the current run's log by default, or inspect previous run logs."""
        import os
        directory=DATA_DIR / 'logs'
        directory.mkdir(parents=True,exist_ok=True)
        all_logs=sorted(directory.glob('app_*.log'), key=lambda x:x.stat().st_mtime, reverse=True)
        legacy=directory/'app.log'
        if legacy.is_file(): all_logs.append(legacy)
        if not all_logs:
            messagebox.showinfo('日志','尚未生成运行日志',parent=self.root)
            return
        win=tk.Toplevel(self.root)
        win.title('运行日志 · 按启动时间分文件（不记录学生答案与密钥）')
        win.geometry('880x560')
        row=ttk.Frame(win);row.pack(fill='x',padx=10,pady=(10,5))
        ttk.Label(row,text='选择运行日志：').pack(side='left')
        active=current_log_file()
        names=[p.name for p in all_logs]
        chosen=tk.StringVar(value=active.name if active and active.name in names else names[0])
        picker=ttk.Combobox(row,textvariable=chosen,values=names,state='readonly',width=42)
        picker.pack(side='left',padx=(5,8))
        body=scrolledtext.ScrolledText(win,wrap='none')
        body.pack(fill='both',expand=True,padx=10,pady=10)
        def refresh(event=None):
            try:
                logpath=next(p for p in all_logs if p.name==chosen.get())
                with open(logpath,'rb') as fh:
                    fh.seek(0,os.SEEK_END)
                    size=fh.tell();fh.seek(max(0,size-150000))
                    raw=fh.read()
                body.configure(state='normal')
                body.delete('1.0','end');body.insert('1.0',raw.decode('utf-8',errors='replace'))
                body.see('end');body.configure(state='disabled')
            except Exception as exc:
                messagebox.showerror('日志打开失败',str(exc),parent=win)
        picker.bind('<<ComboboxSelected>>',refresh)
        def open_folder():
            if os.name=='nt': os.startfile(str(directory))
            else:
                import subprocess,sys
                subprocess.Popen(['open' if sys.platform=='darwin' else 'xdg-open',str(directory)])
        ttk.Button(row,text='打开日志目录',command=open_folder).pack(side='right',padx=(5,0))
        ttk.Button(row,text='刷新',command=refresh).pack(side='right')
        refresh()

    def add_question(self):
        self.open_manager()

    def edit_question(self):
        self.open_manager()

    def export(self):
        (DATA_DIR/'exports').mkdir(parents=True,exist_ok=True)
        dest=filedialog.asksaveasfilename(title='导出为 Excel 可打开的 CSV 文件',
             defaultextension='.csv',filetypes=[('CSV 表格','*.csv')],initialfile='阅卷记录.csv',
             initialdir=str(DATA_DIR/'exports'))
        if dest:
            try:
                count=self.archive.export_csv(dest)
                self.status_var.set(f'已导出 {count} 份记录：{dest}')
            except Exception as exc:messagebox.showerror('导出失败',str(exc))

    def show_history(self):
        from history_workbench import HistoryWorkbench
        win=getattr(self,'history_workbench',None)
        if win is not None and win.winfo_exists():win.lift();win.refresh(True);return
        self.history_workbench=HistoryWorkbench(self)
    def backup_db(self):
        BACKUPS.mkdir(parents=True,exist_ok=True)
        dest = filedialog.asksaveasfilename(title='备份 SQLite 阅卷数据库', defaultextension='.db',
               filetypes=[('SQLite 数据库','*.db')], initialfile='grading_backup.db',
               initialdir=str(BACKUPS))
        if dest:
            try:
                self.archive.backup(dest)
                self.status_var.set('数据库已完整备份：' + dest)
            except Exception as exc:
                messagebox.showerror('备份失败', str(exc))

    def open_folder(self):
        import os, sys, subprocess
        folder=self.archive.db.parent
        folder.mkdir(parents=True,exist_ok=True)
        if sys.platform=='win32':os.startfile(str(folder))
        elif sys.platform=='darwin':subprocess.Popen(['open',str(folder)])
        else:subprocess.Popen(['xdg-open',str(folder)])

    def close(self):
        self._save_workbench_layout()
        self.auto_submit_armed=False
        self.worker.auto_authorized.clear()
        self.worker.review_cancel.set()
        self.worker.running=False
        self.cloud_authorized.clear()
        if self.manager and self.manager.winfo_exists():self.manager.cancel.set()
        self.stop_flag=True
        self.commands.put(('quit',None))
        self.worker.join(timeout=1.5)
        self.root.destroy()
        close_logging()


if __name__ == '__main__':
    ROOT.mkdir(parents=True,exist_ok=True)
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError,OSError):pass
    master=tk.Tk()
    ttk.Style().theme_use('clam')
    try:
        App(master)
    except Exception as exc:
        messagebox.showerror('启动失败','启动未完成，请核对配置与运行日志。\n'+str(exc),parent=master)
        close_logging();master.destroy()
    else:
        master.mainloop()

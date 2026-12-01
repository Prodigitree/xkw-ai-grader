"""Selenium screenshot acquisition, plus explicit opt-in score submission."""
import io
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image, ImageChops, ImageStat


ALLOWED_HOSTS = ('xkw.com',)


def parse_question_label(text):
    """Parse a dedicated question label, never an arbitrary number in a title."""
    text=unicodedata.normalize('NFKC',str(text or '')).strip()
    text=re.sub(r'\([^()]*分[^()]*\)','',text).strip()
    text=re.sub(r'^题号\s*[:：]?\s*','',text)
    text=re.sub(r'^[一二三四五六七八九十百]+\s*[.、]\s*','',text)
    match=re.fullmatch(r'(?:第\s*)?(\d{1,3})\s*(?:题)?\s*[.、:：]?\s*',text)
    return str(int(match.group(1))) if match else None


def question_diagnostic(state, expected):
    labels=state.get('question_labels',[])
    return (f"软件题号={expected}；网页题号={state.get('question') or '未能可靠识别'}；"
            f"题号节点={labels!r}")


def parse_platform_counts(counters):
    completed=set();remaining=set()
    for raw in counters:
        text=str(raw).replace('\\n',' ').replace('\\r',' ')
        for match in re.finditer(r'(?:已批阅|已阅|已批|已完成)(?:数量|份数|量|数)?\s*[:：]?\s*([0-9]+(?:[,，][0-9]{3})*)',text):
            completed.add(int(re.sub('[,，]','',match.group(1))))
        for match in re.finditer(r'(?:剩余|待批阅|待阅)(?:数量|份数|量|数)?\s*[:：]?\s*([0-9]+(?:[,，][0-9]{3})*)',text):
            remaining.add(int(re.sub('[,，]','',match.group(1))))
    return (next(iter(completed)) if len(completed)==1 else None,
            next(iter(remaining)) if len(remaining)==1 else None)


def parse_platform_average(texts):
    values=set()
    for raw in texts:
        text=unicodedata.normalize('NFKC',str(raw)).replace('\\n',' ')
        for match in re.finditer(r'(?:平均得分|平均分|均分)\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)',text):
            value=float(match.group(1))
            if 0<=value<=100:values.add(value)
    return next(iter(values)) if len(values)==1 else None


def is_allowed_url(url):
    host = (urlparse(url).hostname or '').lower()
    return host == 'xkw.com' or host.endswith('.xkw.com')


def mean_distance(a, b):
    """Mean absolute pixel error on small grayscale thumbnails, 0..255."""
    if a is None or b is None:
        return float('inf')
    a = a.convert('L').resize((320, 180))
    b = b.convert('L').resize((320, 180))
    return ImageStat.Stat(ImageChops.difference(a, b)).mean[0]


class FrameTracker:
    """Emit only stable, meaningfully changed images.

    Identical blank answer images can't be distinguished without a platform ID;
    caller must expose a manual 'force current answer' action.
    """
    def __init__(self, change_threshold=1.3, stable_threshold=0.45, stable_frames=2):
        self.change_threshold = change_threshold
        self.stable_threshold = stable_threshold
        self.stable_frames = stable_frames
        self.last_accepted = None
        self.candidate = None
        self.candidate_count = 0

    def reset(self):
        self.last_accepted = self.candidate = None
        self.candidate_count = 0

    def put(self, image):
        if self.last_accepted is not None and mean_distance(image, self.last_accepted) < self.change_threshold:
            self.candidate = None
            self.candidate_count = 0
            return None
        if self.candidate is not None and mean_distance(image, self.candidate) < self.stable_threshold:
            self.candidate_count += 1
        else:
            self.candidate_count = 1
        self.candidate = image.copy()
        if self.candidate_count >= self.stable_frames:
            self.last_accepted = image.copy()
            self.candidate = None
            self.candidate_count = 0
            return image.copy()
        return None

    def force(self, image):
        self.last_accepted = image.copy()
        self.candidate = None
        self.candidate_count = 0
        return image.copy()


class Browser:
    def __init__(self, profile_dir, url):
        self.profile_dir = Path(profile_dir)
        self.url = url
        self.driver = None
        self._active_roi = None
        self.expected_question = ''
        self.navigation_baseline = None
        self.capture_mode='roi'

    def page_state(self):
        """Read rendered page only. Never infer an answer ID from a batch count."""
        if self.driver is None:
            return {'kind':'disconnected', 'checked_at':time.time()}
        url = self.driver.current_url
        if not is_allowed_url(url):
            return {'kind':'outside', 'checked_at':time.time()}
        state = self.driver.execute_script(r'''
          const shown=e=>{if(!e)return false;const r=e.getBoundingClientRect(),s=getComputedStyle(e);
            return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
          const texts=sel=>[...document.querySelectorAll(sel)].filter(shown).map(e=>(e.innerText||'').trim()).filter(Boolean);
          if(!window.__xkwGraderWatch040){
            window.__xkwGraderWatch040={navigation:0,document_token:Date.now().toString(36)+Math.random().toString(36)};
            document.addEventListener('click',e=>{if(e.target.closest('.page-next,.close-read,.read-set-left') ||
              (e.target.closest('.read-submit-scores')&&!window.__xkwGraderWatch040.programmaticSubmission))
              window.__xkwGraderWatch040.navigation++;},true);
            document.addEventListener('keydown',e=>{if(e.isTrusted&&['ArrowLeft','ArrowRight','PageUp','PageDown','Home','End'].includes(e.key))window.__xkwGraderWatch040.navigation++;},true);
            document.addEventListener('input',e=>{if(e.isTrusted&&e.target.closest('.ques-score'))window.__xkwGraderWatch040.navigation++;},true);
          }
          const panel=document.querySelector('.read-ques-infos');
          const title=panel?.querySelector('.ques-no');
          const labels=[];
          if(title){
            const first=[...title.children].find(e=>e.tagName==='SPAN'&&!e.classList.contains('span-round-btn'));
            if(first)labels.push({source:'header_label',text:(first.innerText||'').trim().slice(0,120)});
            const copy=title.cloneNode(true);
            copy.querySelectorAll('.span-round-btn,b,button').forEach(e=>e.remove());
            labels.push({source:'header_without_badge',text:(copy.textContent||'').trim().slice(0,120)});
          }
          [...document.querySelectorAll('.drag-set-score .el-table__body .ques-no')].filter(shown).forEach(e=>
            labels.push({source:'score_table_label',text:(e.innerText||'').trim().slice(0,120)}));
          return {question_text:(panel?.querySelector('.ques-no')?.innerText||'').trim().slice(0,120),
            question_labels:labels,
            counters:texts('.read-set-right > .round-part:not(.page-next):not(.pic-scale):not(.other-set):not(.close-read)').map(t=>t.slice(0,300)),
            average_texts:texts('.yj-read-set,.el-popper').flatMap(t=>t.match(/(?:平均得分|平均分|均分)\s*[:：]?\s*[0-9]+(?:\.[0-9]+)?/g)||[]),
            dialogs:texts('[role="dialog"]').map(t=>t.slice(0,400)),
            dialog_count:[...document.querySelectorAll('[role="dialog"]')].filter(shown).length,
            messages:texts('.el-message,.el-notification,.el-message-box').map(t=>t.slice(0,400)),
            loading:[...document.querySelectorAll('.el-loading-mask')].some(shown),
            answer_regions:[...document.querySelectorAll('.mark-image.select .canvas-container')].filter(shown).length,
            navigation:window.__xkwGraderWatch040.navigation,
            document_token:window.__xkwGraderWatch040.document_token,
            ready:!!document.querySelector('.marking-read-page'),
            review_action:[...document.querySelectorAll('button,span.set-btn')].filter(shown).some(e=>/确认改分/.test(e.innerText||''))};
        ''')
        if not isinstance(state, dict):
            raise ValueError('页面状态读取格式异常')
        path=urlparse(url).path
        state['kind'] = ('review' if '/task/review/' in path or state.get('review_action') else
                         'marking' if '/task/mark/' in path and state.get('ready') else 'unrecognized')
        state['task_path'] = path
        state['checked_at'] = time.time()
        labels=state.get('question_labels')
        if labels is None:labels=[{'source':'legacy_label','text':state.get('question_text','')}]
        parsed={parse_question_label(item.get('text','')) for item in labels if isinstance(item,dict)}-{None}
        state['question_labels']=labels
        state['question']=next(iter(parsed)) if len(parsed)==1 else None
        state['question_status']='identified' if len(parsed)==1 else 'conflicting' if parsed else 'unreadable'
        state['completed'],state['remaining']=parse_platform_counts(state.get('counters',[]))
        personal=re.findall(r'个人平均分\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)',state.get('question_text',''))
        state['personal_average']=float(personal[0]) if len(set(personal))==1 else None
        state['average']=state['personal_average'] if state['personal_average'] is not None else parse_platform_average(state.get('average_texts',[])+state.get('counters',[]))
        state['average_kind']='personal' if state['personal_average'] is not None else 'platform'
        state['blocked'] = bool(state.get('dialogs') or state.get('dialog_count') or state.get('loading'))
        return state

    def bind_current_page(self, question):
        state=self.page_state()
        if state['kind']!='marking' or state.get('blocked'):
            raise ValueError('当前不是可操作的正常阅卷页，或页面有加载/弹窗')
        if not state.get('question'):
            raise ValueError('网页题号读取不明确，自动批未启动。'+question_diagnostic(state,question))
        if state['question']!=str(question):
            raise ValueError('网页题号与软件选择不一致。'+question_diagnostic(state,question))
        self.expected_question=str(question)
        self.navigation_baseline=state.get('navigation')
        self.bound_task=state.get('task_path')
        self.bound_document=state.get('document_token')
        return state

    def check_bound_page(self, allow_loading=False):
        state=self.page_state()
        if state['kind']!='marking' or (state.get('blocked') and not allow_loading):
            raise ValueError('网页不是就绪的正常阅卷页，或有弹窗/加载遮挡')
        if getattr(self,'bound_task',state.get('task_path'))!=state.get('task_path'):
            raise ValueError('平台阅卷任务已改变，请重新绑定当前卷')
        if getattr(self,'bound_document',state.get('document_token'))!=state.get('document_token'):
            raise ValueError('网页已刷新或重新加载，请确认当前待批卷并重新启动')
        if self.navigation_baseline is not None and state.get('navigation')!=self.navigation_baseline:
            raise ValueError('检测到历史导航或离开当前卷，已暂停；请回到当前待批卷后重新启动')
        if self.expected_question and state.get('question')!=self.expected_question and not (allow_loading and state.get('loading')):
            raise ValueError('网页题号变化或读取不明确，已阻止提交。'+question_diagnostic(state,self.expected_question))
        return state

    def start(self):
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        from browser_driver import cached_chromedriver
        from app_logging import get_logger
        import os
        if not is_allowed_url(self.url):
            raise ValueError('为了防止截取其他网站，目标地址必须属于 xkw.com')
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        opts = Options()
        opts.add_argument('--user-data-dir=' + str(self.profile_dir.resolve()))
        opts.add_argument('--window-size=1440,950')
        local=cached_chromedriver()
        if local:
            get_logger().info('使用兼容的本地ChromeDriver：%s；无需联网查询驱动',local.parent.name)
            self.driver=webdriver.Chrome(service=Service(executable_path=str(local)),options=opts)
        else:
            os.environ.setdefault('SE_TIMEOUT','30')
            get_logger().info('本地无匹配驱动，交由Selenium查找；网络超时上限%s秒',os.environ['SE_TIMEOUT'])
            self.driver=webdriver.Chrome(options=opts)
        self.driver.set_page_load_timeout(40)
        self.driver.get(self.url)

    def screenshot(self):
        if self.driver is None or not is_allowed_url(self.driver.current_url):
            raise ValueError('请先在学科网网页中登录、进入阅卷页面')
        return Image.open(io.BytesIO(self.driver.get_screenshot_as_png())).convert('RGB')

    def cropped(self, roi):
        img = self.screenshot()
        self._active_roi = roi
        if not roi or len(roi) != 4:
            raise ValueError('尚未框选答题区域，请先点击「校准区域」')
        w, h = img.size
        x1, y1, x2, y2 = [max(0, min(1, float(x))) for x in roi]
        bounds = (int(x1*w), int(y1*h), int(x2*w), int(y2*h))
        if bounds[2]-bounds[0] < 40 or bounds[3]-bounds[1] < 30:
            raise ValueError('截图区域过小，请重新框选答卷')
        return img.crop(bounds)

    def answer_image(self, roi):
        """Crop a viewport screenshot using DOM coordinates; never scroll an element."""
        self._active_roi=roi
        if self.driver is not None and self.capture_mode=='auto':
            target=self.driver.execute_script(r'''
                const es=[...document.querySelectorAll('.mark-image.select .canvas-container')].filter(e=>{
                  const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                  return r.width>=40&&r.height>=30&&r.left>=0&&r.top>=0&&r.right<=innerWidth&&r.bottom<=innerHeight&&s.visibility!=='hidden'&&s.display!=='none';});
                if(es.length!==1)return null;
                const r=es[0].getBoundingClientRect();
                return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,vw:innerWidth,vh:innerHeight};
            ''')
            if target is not None:
                self._element_capture=True
                viewport=self.screenshot()
                sx=viewport.width/target['vw'];sy=viewport.height/target['vh']
                bounds=(round(target['left']*sx),round(target['top']*sy),
                        round(target['right']*sx),round(target['bottom']*sy))
                img=viewport.crop(bounds)
                img.info['xkw_capture_mode']='element'
                return img
        self._element_capture=False
        img=self.cropped(roi)
        img.info['xkw_capture_mode']='roi'
        return img


    def _grading_controls(self):
        """Locate the actual XKW score panel; never guess between page-wide controls.

        Calibrated using two sanitized structures supplied by the user (2026-10-24).
        The site uses an Element-Plus numeric field but a clickable <span>, NOT
        a standard <button>. Generated el-id identifiers change on navigation.
        """
        if self.driver is None or not is_allowed_url(self.driver.current_url):
            raise ValueError('当前不是可信的学科网页面')
        parsed = urlparse(self.driver.current_url)
        if parsed.hostname != 'yuejuan.xkw.com' or not parsed.path.startswith('/exam/marking/task/mark/'):
            raise ValueError('自动提交仅支持学科网正式阅卷页 /exam/marking/task/mark/')
        result = self.driver.execute_script(r"""
          function visible(el) {
            const r=el.getBoundingClientRect(), s=getComputedStyle(el);
            return r.width>=14 && r.height>=12 && s.visibility!=='hidden' &&
                   s.display!=='none' && s.pointerEvents!=='none' &&
                   !el.disabled && el.getAttribute('aria-disabled')!=='true';
          }
          function actionable(el) {
            if(!visible(el))return false;
            const r=el.getBoundingClientRect();
            if(r.left<0||r.top<0||r.right>innerWidth||r.bottom>innerHeight)return false;
            const top=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
            return !!top&&(top===el||el.contains(top));
          }
          const blockers=[...document.querySelectorAll('[role="dialog"],.el-loading-mask')].filter(visible);
          if(blockers.length)return {inputs:[],buttons:[],inputs_count:0,buttons_count:0,blocked:true};
          // The normal marking page can contain a review navigation label.
          // Only an *active review action* should prohibit automatic marking.
          const reviewPath = /review|recheck|regrade/i.test(location.pathname);
          const reviewActions = [...document.querySelectorAll('button,a,[role="button"],span.set-btn')]
            .filter(visible).filter(e=>/确认改分/.test((e.innerText||'').trim()));
          if (reviewPath || reviewActions.length) {
            return {inputs:[],buttons:[],inputs_count:0,buttons_count:0,review:true};
          }
          // Based on real sanitized page markup; ignore unrelated hidden/auxiliary inputs.
          const inputs=[...document.querySelectorAll('p.ques-score input[type="number"]')]
            .filter(e=>actionable(e)&&!e.readOnly && !e.closest('[role="dialog"]'));
          // Site implements its score-submission control as a styled span.
          const buttons=[...document.querySelectorAll('p.read-submit-scores > span.set-btn')]
            .filter(actionable).filter(e=>!e.closest('[role="dialog"]'));
          return {inputs, buttons, inputs_count:inputs.length, buttons_count:buttons.length,
            review:false};
        """)
        if result.get('review'):
            raise ValueError('检测到试卷回评或确认改分操作，禁止自动提交')
        if result.get('blocked'):
            raise ValueError('网页存在可见弹窗或加载层，已阻止提交')
        if result['inputs_count'] != 1 or result['buttons_count'] != 1:
            from app_logging import get_logger
            get_logger().warning('自动批控件定位失败：打分表输入=%s 提交区域按钮=%s；未执行提交',
                                 result['inputs_count'], result['buttons_count'])
            raise ValueError(f'不能唯一定位学科网打分表/提交控件（评分框 {result["inputs_count"]} 个，提交控件 {result["buttons_count"]} 个）。自动提交已阻止。')
        from app_logging import get_logger
        get_logger().info('自动批控件定位成功：p.ques-score 数值框 1 个，p.read-submit-scores 提交控件 1 个（未执行操作）')
        return result['inputs'][0], result['buttons'][0]

    def check_auto_submit_controls(self):
        self._grading_controls()
        return '已确认唯一评分框和提交按钮（尚未填写或提交成绩）'

    def submit_score(self, value, expected_image, max_score, cancel_check=None):
        """One explicit submission; must be called only after GUI opts in and verifies AI score."""
        import math
        score=float(value)
        if not math.isfinite(score) or score != int(score) or score < 0 or score > float(max_score):
            raise ValueError('分数不在本题合法范围')
        if not isinstance(expected_image, Image.Image):
            raise ValueError('缺少当前答卷图像身份验证')
        capture = self.answer_image if getattr(self,'_element_capture',False) else self.cropped
        if mean_distance(capture(self._active_roi), expected_image) > 0.9:
            raise ValueError('当前答卷图像已经改变，禁止将旧分数提交到新卷')
        inp,button=self._grading_controls()
        formatted=('%g' % score)
        self.driver.execute_script(r"""
            const el=arguments[0], value=arguments[1];
            const prototype=el.tagName==='TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
            const setter=Object.getOwnPropertyDescriptor(prototype, 'value').set;
            setter.call(el, value);
            el.dispatchEvent(new Event('input',{bubbles:true}));
            el.dispatchEvent(new Event('change',{bubbles:true}));
        """,inp,formatted)
        if str(inp.get_attribute('value')).strip()!=formatted:
            raise ValueError('评分框写入后未通过回读校验，取消提交')
        if mean_distance(capture(self._active_roi), expected_image) > 0.9:
            raise ValueError('提交前答卷发生变化，已阻止提交')
        if cancel_check is not None and not cancel_check():
            raise ValueError('已停止自动批，已取消点击提交（评分框可能已有待提交数值）')
        if self.expected_question:
            self.check_bound_page()
        self.driver.execute_script('if(window.__xkwGraderWatch040)window.__xkwGraderWatch040.programmaticSubmission=true;')
        try:
            button.click()
        finally:
            try:self.driver.execute_script('if(window.__xkwGraderWatch040)window.__xkwGraderWatch040.programmaticSubmission=false;')
            except Exception:pass
        return '已触发网站提交按钮；正在等待页面换卷（不代表服务器已接受）'

    def quit(self):
        if self.driver:
            try: self.driver.quit()
            finally: self.driver = None

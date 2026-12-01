"""User-requested, on-demand *sanitized* DOM snapshot of a Selenium-controlled tab.

No cookies, session storage, script bodies, input values, image bytes or student answers.
Never performs a network upload. All file names are local and timestamps only.
"""
import json
import os
import re
import zipfile
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from browser import is_allowed_url

MAX_FRAMES = 24
MAX_HTML = 2_500_000

# Run inside the page.  Important: filter BEFORE returning values to Python.
DOM_JS = r"""
const MAX_HTML = 2500000;
const forbidden = /(password|secret|token|cookie|authorization|session|credential|csrf|jwt|api[_-]?key|identity|student|user[_-]?id|手机号|学号)/i;
const sensitiveValue = v => forbidden.test(v) || /\d{6,}/.test(v) || /[a-f0-9]{28,}/i.test(v);
const actionLabel = /(分数|得分|评分|打分|提交|批阅|确认|保存|下一|上一|跳过|返回|取消|确定|完成|选择|查看|继续|结束|修改|阅卷|退出|开始|进入|题目|选项|重置|清空|展开|收起|确认改分)/;
function visible(e) {
  try { const r=e.getBoundingClientRect(), s=getComputedStyle(e);
    return r.width>3 && r.height>3 && s.display!=='none' && s.visibility!=='hidden';
  } catch(err) {return false;}
}
function path(e) {
  const a=[];
  for(let p=e, n=0; p && p.nodeType===1 && n<8; p=p.parentElement,n++) {
    let tag=p.tagName.toLowerCase();
    if(p.id && !sensitiveValue(p.id)) tag+='#'+CSS.escape(p.id.slice(0,90));
    else if(p.parentElement) tag+=`:nth-of-type(${[...p.parentElement.children].filter(x=>x.tagName===p.tagName).indexOf(p)+1})`;
    a.unshift(tag);
  }
  return a.join(' > ');
}
function safeAttrs(e) {
  const allow=new Set(['id','class','role','type','name','placeholder','aria-label','aria-labelledby',
      'title','for','tabindex','data-testid','data-test','data-role','data-action','disabled','readonly']);
  const out={};
  for(const a of e.attributes||[]) {
    if(allow.has(a.name) && !forbidden.test(a.name) && !sensitiveValue(a.value) && (!['placeholder','aria-label','title'].includes(a.name) || actionLabel.test(a.value)))
       out[a.name]=a.value.slice(0,160);
  }
  return out;
}
function label(e) {
  let t='';
  // Exclude field values: only visible control labels, not free-form answer text.
  if(e.matches('button,a,[role="button"],label,option,select,input[type="button"],input[type="submit"]'))
     t=e.innerText || e.getAttribute('aria-label') || e.getAttribute('value') || '';
  else if(e.matches('input,textarea')) t=e.getAttribute('placeholder') || e.getAttribute('aria-label') || '';
  t=(t||'').replace(/\s+/g,' ').trim().slice(0,100);
  if(sensitiveValue(t) || !actionLabel.test(t)) return '[已屏蔽]';
  return t;
}
const controls=[];
const selectors='input,textarea,select,button,a,[role="button"],[role="textbox"],[contenteditable="true"],label,iframe,span.set-btn,.page-back,.page-up,.page-down';
function walk(root,prefix,depth) {
  if(depth>3) return;
  for(const e of root.querySelectorAll(selectors)) {
    const b=e.getBoundingClientRect();
    controls.push({selector:prefix+path(e),tag:e.tagName.toLowerCase(),attrs:safeAttrs(e),
      label:label(e),visible:visible(e),disabled:!!e.disabled,
      rect:{x:Math.round(b.x),y:Math.round(b.y),w:Math.round(b.width),h:Math.round(b.height)}});
    if(controls.length>3500) return;
  }
  for(const host of root.querySelectorAll('*')) if(host.shadowRoot) walk(host.shadowRoot,prefix+path(host)+' ::shadow ',depth+1);
}
walk(document,'',0);
const clone=document.documentElement.cloneNode(true);
// Rendered DOM structure is retained, but text/values/script/data are stripped.
for(const e of [...clone.querySelectorAll('script,style,noscript,template,svg,canvas,video,audio,source,picture')]) e.remove();
for(const e of [clone,...clone.querySelectorAll('*')]) {
  for(const a of [...e.attributes]) {
    if(forbidden.test(a.name) || /^on/i.test(a.name) || !['id','class','role','type','name','placeholder','aria-label',
     'aria-labelledby','title','for','tabindex','data-testid','data-test','data-role','data-action',
     'disabled','readonly','contenteditable','hidden'].includes(a.name) || sensitiveValue(a.value) || (['placeholder','aria-label','title'].includes(a.name) && !actionLabel.test(a.value))) e.removeAttribute(a.name);
  }
  // Never preserve form values, even if they're HTML attributes.
  if(e.tagName==='INPUT' || e.tagName==='TEXTAREA' || e.tagName==='SELECT') e.textContent='';
}
const comments=document.createTreeWalker(clone,NodeFilter.SHOW_COMMENT);
const commentNodes=[];while(comments.nextNode())commentNodes.push(comments.currentNode);
for(const n of commentNodes)n.remove();
const walker=document.createTreeWalker(clone,NodeFilter.SHOW_TEXT);
const nodes=[];
while(walker.nextNode()) nodes.push(walker.currentNode);
for(const n of nodes) n.nodeValue='[文字已屏蔽]';
const html=clone.outerHTML.slice(0,MAX_HTML);
const questionLabels=[...document.querySelectorAll('.read-ques-infos .ques-no > span:not(.span-round-btn),.drag-set-score .el-table__body .ques-no')]
  .map(e=>(e.innerText||'').trim().slice(0,120))
  .filter(t=>t&&/^[第题号一二三四五六七八九十百\d\s.．、:：（）()分满]+$/.test(t));
const averageLabels=[...document.querySelectorAll('.yj-read-set,.el-popper')].filter(visible)
  .flatMap(e=>(e.innerText||'').match(/(?:平均得分|平均分|均分)\s*[:：]?\s*[0-9]+(?:\.[0-9]+)?/g)||[]);
return {html:html, truncated:clone.outerHTML.length>MAX_HTML, controls:controls,
  grading_state:{question_labels:questionLabels,average_labels:averageLabels},
  title:'[已屏蔽]', url:location.origin+location.pathname,
  viewport:{w:innerWidth,h:innerHeight}, frame_count:document.querySelectorAll('iframe,frame').length};
"""


def safe_url(url):
    parts = urlsplit(url)
    path = re.sub(r'(?<!\d)\d{6,}(?!\d)', '[id]', parts.path)
    path = re.sub(r'(?i)[a-f0-9]{28,}', '[id]', path)
    return f'{parts.scheme}://{parts.netloc}{path}'


def capture_page(driver, directory):
    """Returns an exported ZIP path; does not navigate, click or transmit the page."""
    if driver is None or not is_allowed_url(driver.current_url):
        raise ValueError('仅允许在已连接的学科网页面采集结构')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    target = directory / f'web_structure_{stamp}_{uuid.uuid4().hex[:6]}.zip'
    frames, errors = [], []
    def collect(frame_path=(), depth=0):
        if len(frames) >= MAX_FRAMES or depth>5:
            return
        try:
            result = driver.execute_script(DOM_JS)
            if not isinstance(result, dict) or 'controls' not in result:
                raise ValueError('网页未返回有效的结构信息')
            frames.append((frame_path, result))
            # Selenium switches into frames even if the frame's JS is cross-origin.
            fr_list = driver.find_elements('css selector','iframe,frame')
            for i in range(min(len(fr_list), MAX_FRAMES-len(frames))):
                if len(frames)>=MAX_FRAMES:break
                try:
                    child = driver.find_elements('css selector','iframe,frame')[i]
                    driver.switch_to.frame(child)
                    collect(frame_path+(i,), depth+1)
                except Exception as exc:
                    errors.append({'frame':frame_path+(i,), 'error':type(exc).__name__})
                finally:
                    driver.switch_to.default_content()
                    for parent_idx in frame_path:
                        try:driver.switch_to.frame(driver.find_elements('css selector','iframe,frame')[parent_idx])
                        except Exception:break
        except Exception as exc:
            errors.append({'frame':frame_path, 'error':type(exc).__name__})
    try:
        driver.switch_to.default_content()
        collect()
    finally:
        driver.switch_to.default_content()
    if not frames:
        raise ValueError('无法提取网页 DOM；请确保浏览器已进入正常阅卷页面')
    manifest = {
        'format':'xkw-sanitized-dom-v1', 'created_at':datetime.now().isoformat(timespec='seconds'),
        'origin_path':safe_url(driver.current_url), 'frames':len(frames),
        'privacy':'已删除正文、学生答案、字段值、图片、脚本、登录参数和Cookie；不会自动上传',
        'errors':errors,
    }
    # A local export, explicitly activated by the user; never saved to app.log.
    with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
        for index,(path,result) in enumerate(frames):
            tag=f'frame_{index:02d}'
            meta={'path':list(path),'url':safe_url(result.get('url','')),
                  'grading_state':result.get('grading_state',{}),
                  'viewport':result.get('viewport',{}),'frame_count':result.get('frame_count',0),
                  'truncated':result.get('truncated',False),'controls':result['controls']}
            z.writestr(f'{tag}_controls.json',json.dumps(meta,ensure_ascii=False,indent=2))
            z.writestr(f'{tag}_structure.html',result.get('html',''))
    return target

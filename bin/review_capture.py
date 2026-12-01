"""Conservative collector for xkw.com read-only review pages.

Only navigates review rows / pagination. Never sends keys to score inputs,
submits forms, or clicks grade-confirmation controls. Rows are taken from DOM;
ambiguous or unverifiable screenshots are skipped, not assigned a guessed score.
"""
import hashlib
import io
import re
import time
from urllib.parse import urlparse

from PIL import Image, ImageChops
from browser import is_allowed_url, mean_distance
from app_logging import get_logger

REVIEW_ROWS_JS = r"""
const rows = [...document.querySelectorAll('tr,[role="row"],.el-table__row,.ant-table-row')];
let seen = new Set();
return rows.filter(el => !rows.some(parent => parent!==el && el.contains(parent) &&
    (parent.matches('tr,[role="row"],.el-table__row,.ant-table-row')))).map((r) => {
    const cols = [...r.querySelectorAll(':scope > td, :scope > [role="cell"], :scope > .cell')];
    const cells = cols.length ? cols : [...r.children].filter(x => x.offsetWidth > 0);
    const serial = (cells[0]?.innerText || '').trim();
    const question = (cells[1]?.innerText || '').trim();
    const scoreBox = cells[2]?.querySelector('input');
    const score = (scoreBox?.value || cells[2]?.innerText || '').trim();
    const key = `${serial}:${question}:${score}`;
    if (!/^\d{1,6}$/.test(serial) || !/\d/.test(question) || !/^\d+(?:\.\d+)?$/.test(score) || seen.has(key))return null;
    seen.add(key);
    return {serial: Number(serial), question, score, row: r};
}).filter(Boolean);
"""

PAGE_STATE_JS = r"""
const options = [...document.querySelectorAll('.el-pagination,.ant-pagination,[class*="pagination"],[role="navigation"]')];
for (const p of options) {
    if (!(p.offsetWidth || p.offsetHeight)) continue;
    const current = p.querySelector('.active,.is-active,.ant-pagination-item-active,[aria-current="page"]');
    if (!current) continue;
    const currentPage = Number((current.innerText||current.getAttribute('aria-label')||'').match(/\d+/)?.[0]);
    if (currentPage > 0) return currentPage;
}
return null;
"""

NEXT_PAGE_JS = r"""
const options = [...document.querySelectorAll('.el-pagination,.ant-pagination,[class*="pagination"],[role="navigation"]')];
for (const p of options) {
    if (!(p.offsetWidth || p.offsetHeight)) continue;
    const btn = p.querySelector('.btn-next,.ant-pagination-next,button[aria-label*="next" i],button[aria-label*="下一页"],a[aria-label*="下一页"]');
    if (btn && !btn.disabled && !btn.classList.contains('disabled') && !btn.closest('.disabled')) {
        btn.click(); return true;
    }
}
return false;
"""


def is_review_url(url):
    return is_allowed_url(url) and '/exam/marking/task/review/' in urlparse(url).path


def review_task_key(url):
    match = re.search(r'/exam/marking/task/review/([\w-]+)', urlparse(url).path)
    return match.group(1) if match else None


def parse_review_rows(driver):
    """Keep element references inside Python; JS checks DOM only."""
    rows = driver.execute_script(REVIEW_ROWS_JS) or []
    return [r for r in rows if 0 <= float(r['score']) <= 100]


def visible_review_question(raw):
    m = re.search(r'(?:^|[^0-9])(\d{1,3})(?:$|[^0-9])', str(raw))
    return m.group(1) if m else None


def wait_review_render(cancel,seconds=.5):
    for _ in range(round(seconds/.05)):
        if cancel():return False
        time.sleep(.05)
    return not cancel()


def review_row_state(driver,serial,target):
    rows=[r for r in parse_review_rows(driver) if r['serial']==serial and visible_review_question(r['question'])==target]
    if len(rows)!=1:return {'live':False,'selected':False,'loading':False,'other_selected':False}
    state=driver.execute_script('''const r=arguments[0];const visible=e=>!!(e.offsetWidth||e.offsetHeight);
        const selected=e=>e.matches('.table-active,.current-row,.selected,.is-selected,.active-row,.ant-table-row-selected,[aria-selected="true"]') ||
            !!e.querySelector('[aria-selected="true"],.is-selected');
        const other=[...document.querySelectorAll('tr,[role="row"]')].filter(e=>visible(e)&&selected(e)&&e!==r&&!e.contains(r)&&!r.contains(e));
        return {live:document.contains(r),selected:selected(r),
          loading:[...document.querySelectorAll('.el-loading-mask,[aria-busy="true"],.ant-spin-spinning')].some(visible),
          other_selected:other.length>0};''',rows[0]['row'])
    return state if isinstance(state,dict) else {'live':True,'selected':bool(state),'loading':False,'other_selected':False}


def stable_capture(browser, roi, before, timeout=3.5, ready=lambda:True, cancel=lambda:False):
    """Require confirmed visual switch; never bind a score to a stale screenshot."""
    start=time.monotonic()
    previous = None
    stable_since = None
    while time.monotonic() - start < timeout:
        if cancel():return None
        if not ready():
            previous=None;stable_since=None;time.sleep(.15);continue
        current = browser.cropped(roi)
        if before is not None and mean_distance(before,current) < 1.2:
            previous=None;stable_since=None
            time.sleep(0.16); continue
        if previous is not None and mean_distance(previous,current)<0.45:
            if stable_since is None:stable_since=time.monotonic()
            if time.monotonic()-stable_since>=.5 and ready():return current
        else:
            stable_since=None
        previous=current
        time.sleep(0.15)
    return None


def collect_review(browser, roi, question_number, emit, max_pages=250, cancel=lambda: False):
    """Attempt read-only multi-page collection; skip uncertain states and report counts.

    The score belongs to the row parsed before clicking. The associated image
    is accepted only after a measurable, stable change from the preceding image.
    The first row can be collected if its selected status is explicitly visible.
    """
    driver = browser.driver
    original_emit=emit
    def emit(kind,*values):
        if kind=='review_status':get_logger().info('回评采集：%s',str(values[0])[:700])
        original_emit(kind,*values)
    if not driver or not is_review_url(driver.current_url):
        raise ValueError('请在软件控制的 Chrome 中打开「试卷回评」页面。')
    if not roi: raise ValueError('请先对回评页面校准左侧答卷区域')
    task_key = review_task_key(driver.current_url)
    if not task_key: raise ValueError('无法确认回评任务标识')
    target = str(question_number)
    captured, skipped, visited_pages = 0, 0, set()
    stop_reason='current_collection_finished'
    previous_image = None
    for _ in range(max_pages):
        if cancel(): break
        if not is_review_url(driver.current_url) or review_task_key(driver.current_url)!=task_key:
            raise ValueError('离开或切换回评任务，已停止采集')
        rows=parse_review_rows(driver)
        page=driver.execute_script(PAGE_STATE_JS)
        key=(page, tuple(r['serial'] for r in rows))
        if key in visited_pages: break
        visited_pages.add(key)
        # Every page can auto-select its first row. A visual difference from
        # that same already-loaded answer is not a valid requirement.
        previous_image=None
        matching=[r for r in rows if visible_review_question(r['question']) == target]
        emit('review_status', f'第 {page or "?"} 页：发现 {len(matching)} 份第 {target} 题记录')
        for listed in matching:
            if cancel(): break
            # Re-query: some frontends replace all table rows when selection changes.
            fresh=[r for r in parse_review_rows(driver)
                   if r['serial']==listed['serial'] and visible_review_question(r['question'])==target]
            if len(fresh)!=1:
                skipped += 1
                emit('review_status',f'跳过序号 {listed["serial"]}：无法再次定位唯一记录')
                continue
            r=fresh[0]
            if not 0 <= float(r['score']) <= 100: skipped += 1; continue
            try:
                prior=browser.cropped(roi)
                changed=None
                def current_state():
                    if review_task_key(driver.current_url)!=task_key:
                        raise ValueError('回评任务已变化')
                    return review_row_state(driver,r['serial'],target)
                def ready(require_selected=False):
                    state=current_state()
                    return bool(state.get('live') and not state.get('loading') and not state.get('other_selected')
                                and (not require_selected or state.get('selected')))
                for attempt in range(2):
                    if cancel():break
                    current_rows=[x for x in parse_review_rows(driver) if x['serial']==r['serial'] and visible_review_question(x['question'])==target]
                    if len(current_rows)!=1:raise ValueError('当前记录不再唯一')
                    clicked=driver.execute_script('''const r=arguments[0];const cell=r.querySelector('td,[role="cell"]')||r.firstElementChild;
                        if(!cell || cell.querySelector('button,input,a,[role="button"]'))return false;
                        cell.click();return true;''',current_rows[0]['row'])
                    if not clicked:raise ValueError('不能安全地选中该答卷')
                    emit('review_status',f'第{page or "?"}页序号{r["serial"]}：等待0.5秒渲染（第{attempt+1}次）')
                    if not wait_review_render(cancel):break
                    state=current_state()
                    get_logger().info('回评截图就绪检查：page=%s serial=%s attempt=%s selected=%s loading=%s live=%s other_selected=%s',
                        page,r['serial'],attempt+1,state.get('selected'),state.get('loading'),state.get('live'),state.get('other_selected'))
                    changed=stable_capture(browser,roi,prior,ready=ready,cancel=cancel)
                    if changed is None and previous_image is None and ready(True):
                        emit('review_status',f'第{page or "?"}页序号{r["serial"]}：已确认首份选中，改用稳定截图验证')
                        changed=stable_capture(browser,roi,None,timeout=2.5,ready=lambda:ready(True),cancel=cancel)
                    if changed is not None and ready():break
                    changed=None
                    if attempt==0 and not cancel():emit('review_status',f'序号{r["serial"]}尚未确认就绪，重试当前份，不跳到下一份')
                if cancel():break
                if changed is None:
                    skipped += 1
                    emit('review_status',f'跳过序号 {r["serial"]}：无法证明答卷图像已更新')
                    continue
                get_logger().info("回评截图通过：page=%s serial=%s stable_seconds>=0.5",page,r["serial"])
                previous_image=changed
                emit('review_sample',task_key,r['serial'],target,float(r['score']),changed)
                captured += 1
                emit('review_progress',captured,skipped,page)
            except Exception as exc:
                skipped += 1
                emit('review_status',f'跳过序号 {r["serial"]}：{exc}')
        if cancel(): break
        if page is None:
            stop_reason='pagination_unidentified'
            emit('review_status','无法可靠识别页码，已完成当前页；可手动翻页后再次采集。')
            break
        before_ids=[r['serial'] for r in rows]
        if not driver.execute_script(NEXT_PAGE_JS):
            break
        for _tick in range(35):
            if cancel(): break
            time.sleep(.15)
            new_rows=parse_review_rows(driver)
            new_page=driver.execute_script(PAGE_STATE_JS)
            if new_rows and new_page!=page and [r['serial'] for r in new_rows] != before_ids:
                break
        else:
            stop_reason='pagination_timeout'
            emit('review_status','下一页加载超时，已停止自动翻页。')
            break
    if cancel():stop_reason='cancelled'
    return {'captured':captured,'skipped':skipped,'pages':len(visited_pages),'stop_reason':stop_reason}

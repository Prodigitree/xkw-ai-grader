"""Portable project layout: bin is replaceable, data/config/backups are durable."""
import copy
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'data'
CONFIG = ROOT / 'config'
BACKUPS = ROOT / 'backups'
SETTINGS = CONFIG / 'settings.json'
DEFAULT = {
    'website':'https://yuejuan.xkw.com/',
    'exam':'当前语文考试', 'question':'8', 'active_exam_id':'', 'active_question_id':'', 'mode':'按需',
    'roi':None, 'review_roi':None, 'model':'deepseek-flash', 'base_url':'https://api.deepseek.com',
    'poll_seconds':1.6, 'db_path':'data/grading.db', 'split_ratio':0.54, 'capture_mode':'roi',
    'window_geometry':'690x805', 'ocr_height':275, 'reason_height':260,
    'workbench_visible':{'header':True,'score':True,'ocr':True,'reason':True},
    # Platform statistics sent with a grading request. Off by default: scoring must
    # stand on the paper and the rubric alone unless the teacher opts in.
    'send_average':False, 'send_target':False, 'target_average':3.0,
    # Seconds to keep a finished paper on screen before submitting. Set to 0.5 to
    # stop showing it; any value <=0.5 means "no viewing hold".
    'submit_hold_seconds':3.0,
    'questions': {
        '8': {'type':'阅读理解','max_score':6,'prompt':'','rubric':''},
        '20':{'type':'病句修改','max_score':4,'prompt':'','rubric':''}
    }
}


def load_config():
    cfg=copy.deepcopy(DEFAULT)
    if SETTINGS.exists():
        try:
            raw=json.loads(SETTINGS.read_text(encoding='utf-8'))
            if not isinstance(raw,dict):raise ValueError('顶层必须是JSON对象')
            if not isinstance(raw.get('questions',{}),dict) or not isinstance(raw.get('workbench_visible',{}),dict):
                raise ValueError('questions / workbench_visible 格式错误')
            cfg.update({k:v for k,v in raw.items() if k!='questions'})
            cfg['questions'].update(raw.get('questions',{}))
            poll=float(cfg.get('poll_seconds',1.6))
            if not math.isfinite(poll) or not .3<=poll<=60:raise ValueError('检测间隔需在0.3至60秒之间')
        except (ValueError,TypeError,OSError) as exc:
            raise ValueError(f'设置文件无法读取：{SETTINGS}。原文件未覆盖，请修复或从备份恢复。原因：{type(exc).__name__}') from exc
    # Old v0.1 default API name was retired by DeepSeek in July 2026.
    if cfg.get('model') in ('deepseek-chat','deepseek-reasoner'):
        cfg['model']='deepseek-flash'
    return cfg


def save_config(cfg):
    CONFIG.mkdir(parents=True, exist_ok=True)
    # Keep original v0.1 question definitions intact for rollback, but new UI writes to SQLite.
    temp=SETTINGS.with_suffix('.tmp')
    temp.write_text(json.dumps(cfg,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    temp.replace(SETTINGS)


def db_path(cfg):
    raw=str(cfg.get('db_path') or 'data/grading.db').strip()
    path=Path(raw)
    return (path if path.is_absolute() else ROOT / path).resolve()


def relative_db_path(path):
    path=Path(path).resolve()
    try:return path.relative_to(ROOT.resolve()).as_posix()
    except ValueError:return str(path)

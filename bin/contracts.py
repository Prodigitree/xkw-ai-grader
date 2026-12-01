"""Versioned local contracts. Transport JSON mode never replaces validation."""

# 版本号规则（每次改动前先升版本，再改代码）：
#   VERSION       程序版本，显示在窗口标题、启动日志和诊断文件里。
#                 小改动（修 bug、调文案、改细则）升末位：0.7.0 -> 0.7.1
#                 大改动（新协议、新流程、动数据结构或交互）升中位：0.7.1 -> 0.8.0
#   PROTOCOL      评分协议标识，写进每条评分记录。只有评分语义变化时才升，
#                 升它会隔离旧的 OCR/评分缓存，所以不要跟程序版本一起动。
import hashlib
import json
import math
import time

VERSION = '0.12.2'
PROTOCOL = 'grade-v050-6-holistic'


def platform_grading_context(state, question, capture_state=None, options=None):
    """Build the platform statistics sent with a grading request.

    Every field here is optional and controlled from the settings page: a teacher
    may not want the model to see the batch average at all, and the monitoring
    target is off by default because no single paper should be scored against it.
    """
    options = options or {}
    send_average = bool(options.get('send_average', False))
    send_target = bool(options.get('send_target', False))
    try:
        target = float(options.get('target_average', 0) or 0)
    except (TypeError, ValueError):
        target = 0.0

    average=state.get('average')
    maximum=float(question.get('max_score') or 0)
    timestamp=state.get('checked_at')
    task_matches=(capture_state is None or bool(capture_state.get('task_path')) and capture_state.get('task_path')==state.get('task_path'))
    valid=(task_matches and state.get('kind')=='marking' and state.get('question')==str(question.get('number'))
           and not state.get('blocked') and type(average) in (int,float) and math.isfinite(average)
           and 0<=average<=maximum and type(timestamp) in (int,float) and 0<=time.time()-timestamp<=10)

    context={'source':'platform_page'}
    if send_average and valid:
        context.update(available=True, average_score=average,
                       completed_count=state.get('completed'), observed_at=timestamp,
                       average_kind=state.get('average_kind','platform'))
    else:
        # Either the teacher disabled it, or the page statistic is stale/unreadable.
        context.update(available=False, average_score=None)

    if send_target and math.isfinite(target) and 0 < target <= maximum:
        context['monitoring_target_average']=target
        context['target_usage']='仅作批次尺度监测，不按目标调整单卷分数'
    return context


def context_fingerprint(context):
    # Observation timestamp alone must not invalidate an otherwise identical cache.
    values={k:v for k,v in context.items() if k!='observed_at'}
    return hashlib.sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()[:16]


def profile_fingerprint(profile):
    fields = {k: profile.get(k) for k in ('id', 'provider', 'model', 'base_url', 'enabled', 'output_mode')}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:24]


def effective_grade(result):
    """A valid review result gets a provisional zero; failures never enter here."""
    return 0 if result['needs_review'] else result['score']


def validate_ocr(value):
    if not isinstance(value, dict) or set(value) != {'text', 'uncertain'}:
        raise ValueError('OCR 协议错误：必须包含且仅包含 text、uncertain')
    if not isinstance(value['text'], str) or type(value['uncertain']) is not bool:
        raise ValueError('OCR 协议错误：text 必须是字符串，uncertain 必须是布尔值')
    text = value['text'].strip()
    if len(text) > 15000:
        raise ValueError('OCR 文本过长，请检查答卷区域')
    return {'text': text, 'uncertain': value['uncertain']}


def output_format(mode='json_object', vision=False, reading=False, holistic=False, correction=False):
    if mode == 'json_object':
        return {'type':'json_object'}
    if mode != 'json_schema':
        raise ValueError('未知结构化输出模式')
    if holistic:
        from holistic_scoring import holistic_schema
        return {'type':'json_schema','json_schema':{'name':'holistic_v050_6','strict':True,'schema':holistic_schema(vision)}}
    if correction:
        from correction_scoring import correction_schema
        return {'type':'json_schema','json_schema':{'name':'correction_v070_1','strict':True,
                                                   'schema':correction_schema(vision)}}
    if reading:
        from reading_scoring import reading_schema
        return {'type':'json_schema','json_schema':{'name':'reading_v050_4','strict':True,
                                                   'schema':reading_schema(vision)}}
    fields = {
        'score': {'type':['number','null']},
        'reason': {'type':'string'},
        'needs_review': {'type':'boolean'},
        'review_reason': {'type':'string','enum':['none','key_illegible','rubric_conflict']},
        'input_status': {'type':'string','enum':['answer','blank','invalid_capture']},
        'adjustments':{'type':'array','items':{'type':'object','additionalProperties':False,
            'properties':{'reason':{'type':'string'},'amount':{'type':'number'}},'required':['reason','amount']}},
        'points': {'type':'array','items':{
            'type':'object','additionalProperties':False,
            'properties':{'criterion':{'type':'string'},'evidence':{'type':'string'},
                          'awarded':{'type':'number'},'maximum':{'type':'number'}},
            'required':['criterion','evidence','awarded','maximum']}}
    }
    if vision: fields['ocr_text']={'type':'string'}
    return {'type':'json_schema','json_schema':{'name':'grade_v050','strict':True,
        'schema':{'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}}}


def render_points(points):
    return '\n\n'.join(f"[{p['awarded']:g}/{p['maximum']:g}分] {p['criterion']}\n原文：{p['evidence'] or '（无）'}"
                     if isinstance(p,dict) else str(p) for p in points)


def render_adjustments(result):
    items=result.get('adjustments',[])
    holistic=result.get('_holistic_assessment')
    if holistic:
        band=holistic['content_band']
        lines=['内容参照档：'+(f'{band}分' if band is not None else '待确认')]
    else:
        lines=[f"原始得分合计：{sum(p['awarded'] for p in result.get('points',[]) if isinstance(p,dict)):g}"]
    lines += [f"整体调整：{p['amount']:+g}（{p['reason']}）" for p in items]
    score=result.get('score')
    lines.append('最终建议分：'+(f'{score:g}' if score is not None else '待复核'))
    return '\n'.join(lines)


def render_grade(result):
    if result.get('_holistic_assessment'):
        return result['reason']+'\n\n'+render_adjustments(result)
    correction=result.get('_correction_assessment')
    if correction:
        lines=[result.get('reason','')]
        points=result.get('points',[])
        marks=correction.get('mark_report') or []
        if marks:
            unsure=sum(1 for m in marks if m.get('confidence')=='unsure')
            lines.append(f'模型报告的修改痕迹：{len(marks)} 处'+(f'（其中 {unsure} 处拿不准）' if unsure else ''))
            for mark in marks:
                lines.append(f"  · [{mark.get('kind','')}／{'确定' if mark.get('confidence')=='clear' else '拿不准'}] "
                             f"{mark.get('where','')}"+(f"：{mark['note']}" if mark.get('note') else ''))
        labels={'no_change':'原样保留，未改动','instruction':'写出删改指令（按细则认可）',
                'partial':'有改动，未达标','corrected':'已改对',
                'introduced':'改坏或引入新问题','blank':'本处未作答'}
        for item, point in zip(correction.get('corrections',[]), points):
            lines.append(f"[{point['awarded']:g}/{point['maximum']:g}分] 第{item['point_no']}处：{labels.get(item['action'],item['action'])}"
                         f"\n原句：{item['original']}"
                         + (f"\n学生：{item['observed']}" if item['observed'] else '')
                         + (f"\n删除：{('、'.join(item['removed']))}" if item.get('removed') else '')
                         + (f"\n新增：{('、'.join(item['added']))}" if item.get('added') else '')
                         + f"\n认定：{item['reason']}")
        for note in correction.get('unrelated',[]):
            lines.append('无关改动：'+note)
        lines.append(render_adjustments(result))
        return '\n\n'.join(lines)
    audit=result.get('_reading_assessment',{})
    if not audit:
        return result.get('reason','')+'\n\n'+render_points(result.get('points',[]))+'\n\n'+render_adjustments(result)
    lines=[result.get('reason','')]
    points=result.get('points',[])
    for index, angle in enumerate(audit.get('angles',[]),1):
        duplicate=angle.get('duplicate_of')
        lines.append(render_points(points[index-1:index])+f"\n特点{angle['feature_score']}＋分析{angle['analysis_score']}"
                     +(f'；与第{duplicate}项重复，不另计分' if duplicate is not None else '')
                     +'\n'+angle['analysis'])
    if len(points)>len(audit.get('angles',[])):
        lines.append(render_points(points[len(audit['angles']):]))
    check=audit.get('full_score_check')
    if check:
        lines.append(f"满分条件：{'满足' if check['eligible'] else '未满足'}；{check['reason']}")
        if check.get('evidence'):
            lines.append('整体判断对应原文：'+check['evidence'])
    lines.append(render_adjustments(result))
    return '\n\n'.join(lines)


def is_provisional_result(result):
    return str(result.get('_protocol','')).startswith(('grade-v040-','grade-v050-','grade-v070-'))


def schema_instruction(vision=False, reading=False, holistic=False, correction=False):
    schema=output_format('json_schema',vision,reading,holistic,correction)['json_schema']['schema']
    return ('输出协议以本段为准：只返回一个平铺JSON对象，所有required字段必须位于顶层，'
            '不要使用result、grading、ocr等外层包装，不得省略枚举字段，不得增加字段。'
            '严格满足以下JSON Schema：\n'+json.dumps(schema,ensure_ascii=False))

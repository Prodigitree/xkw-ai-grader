"""Explicit two-point reading rubric: model judges evidence, local code totals it.

Only applies when the supplied rubric explicitly defines the 1+1 angle scale.
No saved question, teacher rubric, or database is rewritten.
"""
import copy
import re
import unicodedata


def compact(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(text)))


def uses_angle_contract(question):
    rubric = compact(question.get('rubric', ''))
    return (question.get('type') == '阅读理解'
            and float(question.get('max_score') or 0) == 6
            and '每个独立角度最高2分' in rubric
            and bool(re.search(r'(表达特点正确|手法或表达特点正确)1分', rubric))
            and '分析效果1分' in rubric)


def unnumbered_ceiling(question):
    """Recognize only an explicit numbering ceiling, never infer it from a band."""
    rubric=unicodedata.normalize('NFKC',question.get('rubric',''))
    matches=re.findall(r'(?:未使用序号|未分点|不分点)[^。；\n]{0,35}?([0-6])分封顶',rubric)
    ceilings=set(int(n) for n in matches)
    if len(ceilings)>1:
        raise ValueError('未分点封顶规则存在多个不同分值，请核对评分标准')
    return next(iter(ceilings)) if ceilings else None


def has_answer_numbering(text):
    # A printed question header such as "8.（6分）" is not a student bullet.
    body=re.sub(r'^\s*(?:第\s*)?\d+\s*(?:题|[.、．])?\s*[（(]\s*\d+(?:\.\d+)?\s*分\s*[)）]\s*','',text)
    return bool(re.search(r'[①-⑳]',body) or re.search(
        r'(?:^|\n|[。；;])\s*(?:[（(]?\d{1,2}[.、．)）]|[一二三四五六七八九十]+[、.．)）])',body))


READING_SYSTEM = '''本题采用独立角度协议，以下字段替代通用points/score/adjustments输出。只输出末尾Schema中的字段。
先忠实识别学生实际写出的内容，再逐个判断表达特点及效果，不输出思维过程。angles中保留学生的有效、部分有效、重复或无效角度，每项analysis用一句话说明认定依据。
feature_score只能是0或1：准确指出或描述表达特点得1分，不强求术语。analysis_score只能是0或1：结合具体文本，准确说明该表达如何产生相应效果得1分；只说真实、生动、感人等空泛套话不得分析分。不得替学生补充未写出的效果。
criterion写具体分析角度；evidence逐字复制学生转写中的一小段连续原文，不拼接、不概括；有任一分值时必须有原文。analysis是简短评语，不是学生原文。
evidence优先选择8至30字的短片段，不要复制整段分析。遇[不清]可选择其他可辨认的连续片段，不得把[不清]直接删掉后跨越拼接。用于整体质量调整时full_score_check.evidence也必须是短连续原文；未做整体质量调整时该字段留空，不要拼写带省略号的摘要。
效果分析按学生已表达的实际含义认定，不机械要求每项都出现“引发共情”“使人感动”等词。比如明确指出A与B对比并说明突出B的渺小，已经包含具体效果，不能一会儿认定有分析、一会儿当作纯术语；是否准确仍须结合原文。学生误加“论证”二字，但实际已准确描述对比或比喻关系，不因术语尾缀单独扣分。笼统说使用一系列动词而未指出任何具体动作，不能自行补写动作证据；仅说人物辛苦、勤劳也不能自动补成完整的表达分析。
duplicate_of为null或之前某项的1起始序号。相同内容和分析换词重复时指向前项，程序不重复计分。不能按动作数量拆点：多个动作都只说明劳动艰辛时合并或标重复；母亲劳动的动作与子女跳、扶等表现急切心疼的动作，内容及分析独立时可分别计分。不同手法即使表达相近情感，只要学生具体解释了各自不同的表达作用，也不能机械判重复。
full_score_check包含eligible、reason、rule_quote、evidence。先看分项，再依据当前细则的满分质量要求整体判断，不强迫把整体问题改写为某个分项少1分。若细则要求三个独立完整角度，至少三项非重复且各得2分才可能eligible=true；多个部分有效角度累加到6分不等于三个完整角度。
即使分项累计够6分，整份答案的分析深度、准确性或展开程度未达到细则的满分要求，也可eligible=false，程序会单列整体调整，最高给5分。此时reason必须说明具体不足及其影响，rule_quote逐字引用当前细则的满分质量要求，evidence复制学生原文中体现该不足的连续片段。不能只说整体一般、感觉不够好，不能自行增设细则没有的高标准；已在分项扣分的同一问题不得再次整体扣分。若不足完整角度数量，自然未达满分即可，无须伪造整体问题。符合细则的答案必须正常给满分。未触发整体质量调整时rule_quote、evidence可为空。
overall_deduction包含amount、rule_quote、reason。默认amount=0、其余为空；只有当前细则明确规定“未分点且内容混杂下调1分”且作答实际满足时，才amount=-1，并逐字引用该规则、说明具体触发事实。有序号不能据此扣分；细则写不因未使用序号扣分时必须为0。不得因为不是满分、字迹一般、均分、重复计分等另加扣分；重复项用duplicate_of处理。
courtesy_evidence、courtesy_reason默认空字符串。只有当前细则明确允许照顾分、普通计分为0且有少量相关内容时，复制相关原文并说明，程序最多给1分；不能叠加已有正常得分。完全无关或空白不能照顾。
reason简述命中和主要不足，不展开推理，不宣称总分或封顶后的分数；程序负责统一生成分数结论。若细则另规定未分点者3分封顶，按有效内容判断分项即可，程序检查学生序号后执行封顶，不得把印刷题号当作分点，也不得再自行扣一次分。needs_review只用于关键得分字迹无法辨认或正式细则实质冲突；普通答案不完整、措辞含糊、重复或分析较弱直接计分，不申请复核。review_reason只能是none、key_illegible、rubric_conflict，与复核标记一致。input_status只能是answer、blank、invalid_capture；错题、混入多份或截断用invalid_capture，不能暂记零分继续。普通空白用blank，正常0分。
不输出score、points、adjustments；程序根据分项、细则中的封顶规则和明确扣分计算最终整数分。'''


def object_schema(properties):
    return {'type': 'object', 'additionalProperties': False,
            'properties': properties, 'required': list(properties)}


def reading_schema(vision=False):
    fields = {
        'reason': {'type': 'string'},
        'needs_review': {'type': 'boolean'},
        'review_reason': {'type': 'string', 'enum': ['none', 'key_illegible', 'rubric_conflict']},
        'input_status': {'type': 'string', 'enum': ['answer', 'blank', 'invalid_capture']},
        'angles': {'type': 'array', 'items': object_schema({
            'criterion': {'type': 'string'}, 'evidence': {'type': 'string'},
            'feature_score': {'type': 'integer', 'enum': [0, 1]},
            'analysis_score': {'type': 'integer', 'enum': [0, 1]},
            'analysis': {'type': 'string'},
            'duplicate_of': {'type': ['integer', 'null']}})},
        'full_score_check': object_schema({'eligible': {'type': 'boolean'}, 'reason': {'type': 'string'},
                                            'rule_quote': {'type': 'string'}, 'evidence': {'type': 'string'}}),
        'overall_deduction': object_schema({'amount': {'type': 'integer', 'enum': [0, -1]},
                                             'rule_quote': {'type': 'string'}, 'reason': {'type': 'string'}}),
        'courtesy_evidence': {'type': 'string'}, 'courtesy_reason': {'type': 'string'},
    }
    if vision:
        fields['ocr_text'] = {'type': 'string'}
    return object_schema(fields)


def exact_object(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(label + '字段不完整或包含多余字段，请遵循独立角度协议')


def nonempty_text(value, label, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(label + '必须是简短非空文本')


def normalize_reading(raw, question, vision=False, text=''):
    """Return the stable storage/UI grade contract with a local calculation trail."""
    exact_object(raw, reading_schema(vision)['required'], '阅读评分')
    if raw['input_status'] == 'invalid_capture':
        raise RuntimeError('截图异常：不是完整的当前单份作答，已停止，不会暂记零分')
    nonempty_text(raw['reason'], '评分说明')
    angles = raw['angles']
    if not isinstance(angles, list) or len(angles) > 20:
        raise ValueError('angles必须是至多20项的数组')
    points, analyses, counted = [], [], []
    for index, angle in enumerate(angles, 1):
        exact_object(angle, ('criterion', 'evidence', 'feature_score', 'analysis_score', 'analysis', 'duplicate_of'), '角度')
        for key in ('criterion', 'analysis'):
            nonempty_text(angle[key], key, 500)
        if not isinstance(angle['evidence'], str) or len(angle['evidence']) > 2000:
            raise ValueError('角度证据必须是简短学生原文')
        for key in ('feature_score', 'analysis_score'):
            if type(angle[key]) is not int or angle[key] not in (0, 1):
                raise ValueError('特点分和分析分必须分别是整数0或1')
        duplicate = angle['duplicate_of']
        if duplicate is not None and (type(duplicate) is not int or not 1 <= duplicate < index):
            raise ValueError('duplicate_of只能指向之前角度的1起始序号')
        if duplicate is not None and angles[duplicate - 1]['duplicate_of'] is not None:
            raise ValueError('重复角度应直接指向原始独立角度，不得形成重复链')
        awarded = 0 if duplicate is not None else angle['feature_score'] + angle['analysis_score']
        if awarded and not angle['evidence'].strip():
            raise ValueError('有效角度缺少学生原文证据')
        if awarded:
            signature = (compact(angle['evidence']), compact(angle['analysis']))
            if signature in analyses:
                raise ValueError('相同证据和分析被重复计分，请合并或标记duplicate_of')
            analyses.append(signature)
            counted.append(angle)
        points.append({'criterion': angle['criterion'] + (f'（重复第{duplicate}项）' if duplicate is not None else ''),
                       'evidence': angle['evidence'], 'awarded': awarded, 'maximum': 2})
    check = raw['full_score_check']
    exact_object(check, ('eligible', 'reason', 'rule_quote', 'evidence'), '满分检查')
    if type(check['eligible']) is not bool:
        raise ValueError('满分检查eligible必须是布尔值')
    nonempty_text(check['reason'], '满分认定依据', 500)
    if any(not isinstance(check[k],str) or len(check[k])>1000 for k in ('rule_quote','evidence')):
        raise ValueError('满分检查的规则及证据必须是简短文本')
    rubric = compact(question['rubric'])
    full_rule = '三个独立完整角度' in rubric
    complete = sum(a['feature_score'] == a['analysis_score'] == 1 for a in counted)
    if full_rule and check['eligible'] and complete < 3:
        raise ValueError('满分判断与分项冲突：细则要求三个独立完整角度，不能把多个部分有效角度凑成满分')
    total = sum(p['awarded'] for p in points)
    score = total
    adjustments = []

    def cap(ceiling, reason):
        nonlocal score
        if score > ceiling:
            adjustments.append({'reason': reason, 'amount': ceiling - score})
            score = ceiling

    cap(6, '题目满分6分封顶')
    if ('总分最高2分' in rubric or '总分最多2分' in rubric) and counted and not any(a['analysis_score'] for a in counted):
        cap(2, '细则规定：仅罗列手法、没有有效效果分析，总分最高2分')
    if not check['eligible'] and score >= 6:
        if full_rule and complete < 3:
            cap(5, '细则要求三个独立完整角度得6分；当前完整角度不足三个')
        else:
            quote=compact(check['rule_quote'])
            if not quote or quote not in rubric or len(quote)<10 or not re.search(r'分析|准确|充分|完整|独立|全面|深入|透彻',quote):
                raise ValueError('整体未达满分的调整必须引用当前细则中具体的满分质量要求，不能只引用题目满分')
            nonempty_text(check['evidence'],'整体不足对应的学生原文',1000)
            cap(5, '整体未达满分：'+check['reason']+'；依据：'+check['rule_quote'])
    numbering_ceiling=unnumbered_ceiling(question)
    numbered=has_answer_numbering(text)
    if numbering_ceiling is not None and not numbered:
        cap(numbering_ceiling,f'当前细则规定：未使用序号分点者{numbering_ceiling}分封顶')
    deduction = raw['overall_deduction']
    exact_object(deduction, ('amount', 'rule_quote', 'reason'), '整体扣分')
    if type(deduction['amount']) is not int or deduction['amount'] not in (0, -1):
        raise ValueError('整体扣分只能是0或-1，不能主观调分')
    if not isinstance(deduction['rule_quote'], str) or not isinstance(deduction['reason'], str):
        raise ValueError('扣分规则和原因必须是文本')
    if deduction['amount']:
        if numbering_ceiling is not None:
            raise ValueError('当前细则已规定未分点封顶，不得对同一未分点问题再额外扣1分')
        quote = compact(deduction['rule_quote'])
        permitted = ('不因未使用序号单独扣分' not in rubric and quote and quote in rubric
                     and '未分点' in quote and '混杂' in quote and bool(re.search(r'(下调|扣)1分', quote)))
        if not permitted:
            raise ValueError('当前细则不支持该整体扣分，不能套用旧版未分点扣分规则')
        nonempty_text(deduction['reason'], '扣分事实', 500)
        # The explicit rule has a minimum of 1; never turn a blank into a point.
        if score > 1:
            adjustments.append({'reason': deduction['rule_quote'] + '；' + deduction['reason'], 'amount': -1})
            score -= 1
    for key in ('courtesy_evidence', 'courtesy_reason'):
        if not isinstance(raw[key], str) or len(raw[key]) > 1000:
            raise ValueError('照顾分证据和说明必须是简短文本')
    courtesy = bool(raw['courtesy_evidence'].strip() or raw['courtesy_reason'].strip())
    if courtesy:
        if '照顾分最多1分' not in rubric or score != 0 or raw['input_status'] != 'answer':
            raise ValueError('照顾分仅限细则明确允许且正常计分为0的相关作答，不得叠加或用于空白')
        nonempty_text(raw['courtesy_evidence'], '照顾分原文')
        nonempty_text(raw['courtesy_reason'], '照顾分依据')
        points.append({'criterion': '照顾分：' + raw['courtesy_reason'], 'evidence': raw['courtesy_evidence'],
                       'awarded': 1, 'maximum': 1})
        score = 1
    if raw['input_status'] == 'blank' and (angles or courtesy or deduction['amount']):
        raise ValueError('空白作答不应输出角度、照顾分或扣分')
    if score == 0 and raw['needs_review']:
        score = None
    result = {key: raw[key] for key in ('reason', 'needs_review', 'review_reason', 'input_status')}
    result.update(score=score, points=points, adjustments=adjustments)
    if vision:
        result['ocr_text'] = raw['ocr_text']
    # Metadata is appended after generic validation, never accepted as model fields.
    audit = {'angles': copy.deepcopy(angles), 'full_score_check': copy.deepcopy(check),
             'overall_deduction': copy.deepcopy(deduction), 'courtesy_evidence': raw['courtesy_evidence'],
             'courtesy_reason': raw['courtesy_reason'], 'complete_angles': complete, 'score_source': 'local_rules',
             'model_reason':raw['reason'],'numbering_check':{'numbered':numbered,'ceiling':numbering_ceiling}}
    # Use the same computed facts for history and the current workbench. A model's
    # free-text "3分封顶" must never sit beside a locally calculated 5分.
    reasons=[f"第{i}角度{p['awarded']:g}/{p['maximum']:g}分：{angles[i-1]['analysis'][:70]}"
             for i,p in enumerate(points[:len(angles)],1)][:6]
    if courtesy:reasons.append('照顾分1分，不叠加正常得分。')
    if raw['needs_review']:reasons.append(raw['reason'][:500])
    reasons.extend(a['reason'][:180] for a in adjustments)
    reasons.append(f'最终建议{score:g}分。' if score is not None else '关键得分无法确认，待复核。')
    result['reason']='\n'.join(reasons)[:2000]
    return result, audit

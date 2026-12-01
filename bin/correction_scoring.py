"""Correction rubric (病句修改): model identifies what the student actually changed,
local code verifies each correction against the original sentence and totals it.

Only applies when the supplied rubric explicitly defines per-point correction scoring.
No saved question, teacher rubric, or database is rewritten.
"""
from proofread_marks import strip_marks, has_marks
import copy
import re
import unicodedata


def compact(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(text)))


def uses_correction_contract(question):
    """A correction question must declare numbered points worth a fixed 2 each.

    NFKC normalization turns the rubric's full-width punctuation into ASCII, so the
    heading match must tolerate both. Titles such as “一、第一处：句式杂糅，2分” put the
    description before the value; do not require the 2分 to follow the colon.
    """
    rubric = compact(question.get('rubric', ''))
    maximum = float(question.get('max_score') or 0)
    if maximum != int(maximum) or maximum < 2 or maximum % 2:
        return False
    if '句式杂糅' not in rubric and '修改' not in str(question.get('type', '')):
        return False
    points = re.findall(r'[一二三四五六七八九十]、[^。；;\n]{1,40}?2分', rubric)
    if len(points) != maximum // 2:
        return False
    return bool(re.search(r'未消除|未修改|未解决问题', rubric))


CORRECTION_SYSTEM = '''
本题采用修改病句协议，替代通用 points/score 输出。只输出末尾 Schema 中的字段。
判分前先扫一遍原图，把看到的修改痕迹记进 mark_report（只作人工复核的线索，不影响分数）：每项写 where（被划掉或改动的字）、kind（cross_out 划掉／insertion 插入／overwrite 涂改／swap 调换／underline 下划线／other）、confidence（clear 确定／unsure 拿不准）、note（具体样子）。没有痕迹就留空数组。**只记图上真实看得见的痕迹：不要因为“这道题应该删某个词”就把它写成痕迹。**
判断痕迹时不要去找“一道横跨的独立线”：学生常把一两道平行斜笔直接盖在字上，与字迹同色同粗、完全局限在被删的一两个字以内，看起来像字形的一部分。先认这两个字正常该写成什么形状，再看是否多出方向一致、本不属于该字的斜笔，多了就是删除。勾圈、涂黑、划叉、波浪线同样算痕迹。答题卡印制线不是痕迹。
本题最常被划掉的是“根据”“显示”（划掉任一个都能消除杂糅），其次是“左右”。
转写中的修改痕迹用方括号标记：[删:内容] 是被划掉的内容，[插:内容] 是插入的字，[改:A→B] 是改写，[调:A↔B] 是调换。被划掉的内容一律作废，不得作为有效作答、不得写进 observed 或 removed、不得据此判定任何一处已改或未改；引用时只引用未划掉的部分。
划掉是最容易漏认的一种记号：答题卡本身印有横线，不要把它当成划掉；只有压在字上的独立线迹才算划掉。学生常把原句中的某个词划掉来消除语病（例如把“根据”或“显示”划掉），这正是得分动作，漏认会直接判错。
尤其注意“融在字里”的划掉：学生用一两道平行斜笔直接盖在字上，颜色粗细与字迹相同、完全局限在被删的一两个字以内，看起来像字形的一部分。不要去找一条横跨的独立线，而是先认出这两个字正常应写成什么形状，再看是否多出方向一致、本不属于该字的斜笔——多了就是删掉了。本题最常被划掉的是“根据”和“显示”，读到它们必须逐字确认有没有多出斜笔，有就写进 removed 并按删除处理。
每处病点单独认定，互不牵连：先逐字比对原句与该处相关的学生转写，再判断学生到底改了什么，不凭整体印象、不看答案长短推测。
changes 必须如实记录学生相对原句的每一处真实改动，unrelated 记录学生把原本正确的地方改坏的情况（没有就留空数组）。
每处 correction 依次给出：
1. original 复制原句中的该处片段；expected 说明该处怎样改才算消除（不要求与参考答字字相同）。
2. observed 逐字复制学生实际写出的对应片段，必须能在本次转写中找到连续原文；学生未涉及该处时用 empty。
3. removed 列出学生确实删去的原句词语，added 列出学生确实新增的词语。只写真实发生的变化：原句本来就有、学生也照抄保留的词，绝不能列进 removed。
4. action：no_change（原样保留）、instruction（学生没有改写句子，只写出“删除／去掉／改为某某”这类明确删改指令）、partial（动了但未达标）、corrected（确实消除且保留原意）、introduced（改坏或引入新问题）、blank（未作答本处）。
5. corrected 只有在补齐后整句结构完整、通顺、未改变原意时才可为 true。
6. reason 一句话说明认定依据。
写指令与真的改写同等计分：学生写“去掉‘左右’”“删除‘显示’”等明确指令，视为该处已改对，action 用 instruction、corrected=true，并把指令指向的词写进 removed（不要写进 added）。指令必须明确指向该处的病点词语才算有效；写成“改为：……”，则按改写后的句子判断是否成立。
划掉的内容一律作废，必须先看原图判断哪些字被划掉：学生把自己写的某个指令或某段答案划掉，说明他已放弃那段内容，被划掉的部分不得作为有效作答、不得写进 observed 或 removed、不得据此判定任何一处已改或未改。若要引用的片段中含有被划掉的文字，只引用未划掉的部分。
同一条指令里列出多个词时，要逐词归到各自对应的病点：例如“将‘显示’、‘左右’删掉”同时解决了第一处（删“显示”）和第二处（删“左右”），两处都应判为已改对，不能只把“左右”算进第二处而漏掉“显示”。同一处若既写了正确指令、又写了被划掉或多余的错误指令，以未划掉的正确指令为准。
硬性要求：非指令情形下，声称删除了某词，则该词不得仍出现在 observed 中；指令情形下 removed 中的词本来就写在指令文字里，不受该限制。声称已改对，则删除该词语后句子必须仍然成句，不得缺少谓语或必要成分（指令情形除外）；删掉谓语却不补、或删了成分导致句子不成句，一律按 not corrected 处理，不得因学生动了笔就给分。
题目中若引用“酌情扣1分”等与两处各2分骨架冲突的旧扣分句，一律忽略，本题只按每处2分判定。
字迹只有在关键改动无法辨认、影响判定时才 needs_review；把原文抄一遍、写得很短、答错、漏答都不构成复核理由。
input_status 只能是 answer、blank、invalid_capture；错题、混入多份或截断用 invalid_capture，不得暂记零分继续。普通空白用 blank，正常 0 分。
不输出总分，不输出 adjustments；程序按每处 2 分自动合计。'''

_CORRECTION_ITEM = {'type': 'object', 'additionalProperties': False,
                     'properties': {
                         'point_no': {'type': 'integer', 'minimum': 1, 'maximum': 10},
                         'original': {'type': 'string'},
                         'expected': {'type': 'string'},
                         'observed': {'type': 'string'},
                         'removed': {'type': 'array', 'items': {'type': 'string'}},
                         'added': {'type': 'array', 'items': {'type': 'string'}},
                         'action': {'type': 'string',
                                    'enum': ['no_change', 'instruction', 'partial', 'corrected',
                                             'introduced', 'blank']},
                         'corrected': {'type': 'boolean'},
                         'reason': {'type': 'string'}},
                     'required': ['point_no', 'original', 'expected', 'observed',
                                  'removed', 'added', 'action', 'corrected', 'reason']}


def correction_schema(vision=False):
    fields = {
        'corrections': {'type': 'array', 'items': _CORRECTION_ITEM},
        'changes': {'type': 'array', 'items': _CORRECTION_ITEM},
        'unrelated': {'type': 'array', 'items': {'type': 'string'}},
        # Optional audit trail: what edit marks the model believes it saw. Used as a
        # filter in the history workbench so marked papers can be reviewed by hand.
        # Deliberately NOT validated against the text: a wrong entry must never cost
        # the grade, only flag the paper for a human.
        'mark_report': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
            'properties': {
                'where': {'type': 'string'},
                'kind': {'type': 'string',
                         'enum': ['cross_out', 'insertion', 'overwrite', 'swap', 'underline', 'other']},
                'confidence': {'type': 'string', 'enum': ['clear', 'unsure']},
                'note': {'type': 'string'}},
            'required': ['where', 'kind', 'confidence', 'note']}},
        'reason': {'type': 'string'},
        'needs_review': {'type': 'boolean'},
        'review_reason': {'type': 'string', 'enum': ['none', 'key_illegible', 'rubric_conflict']},
        'input_status': {'type': 'string', 'enum': ['answer', 'blank', 'invalid_capture']},
    }
    if vision:
        fields['ocr_text'] = {'type': 'string'}
    return object_schema(fields)


def object_schema(properties):
    return {'type': 'object', 'additionalProperties': False,
            'properties': properties, 'required': list(properties)}


def exact_object(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(label + '字段不完整或包含多余字段，请遵循修改病句协议')


def nonempty_text(value, label, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(label + '必须是简短非空文本')


def _as_list(value, label):
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError(label + '必须是数组')
    for item in value:
        if not isinstance(item, str) or len(item) > 200:
            raise ValueError(label + '每项必须是不超过200字的文本')
    return [v for v in value if v.strip()]


def _lenient_marks(value):
    """Keep whatever the model reported as marks; never fail the grade over it.

    This field is a review filter, not evidence. A malformed entry is dropped, an
    unexpected value is coerced, and the score is unaffected either way.
    """
    if not isinstance(value, list):
        return []
    keep = []
    for item in value[:20]:
        if not isinstance(item, dict):
            continue
        where = str(item.get('where') or '').strip()[:200]
        if not where:
            continue
        kind = item.get('kind')
        if kind not in {'cross_out', 'insertion', 'overwrite', 'swap', 'underline', 'other'}:
            kind = 'other'
        confidence = item.get('confidence')
        if confidence not in {'clear', 'unsure'}:
            confidence = 'unsure'
        keep.append({'where': where, 'kind': kind, 'confidence': confidence,
                     'note': str(item.get('note') or '')[:300]})
    return keep


def normalize_correction(raw, question, text, vision=False):
    """Return the stable storage/UI grade contract plus an audit trail."""
    # mark_report is optional and lenient: a missing or malformed entry must not fail,
    # so it is taken out before the strict field check and re-attached afterwards.
    marks = _lenient_marks(raw.get('mark_report'))
    raw = {k: v for k, v in raw.items() if k != 'mark_report'}
    required = [k for k in correction_schema(vision)['required'] if k != 'mark_report']
    if set(raw) != set(required):
        raise ValueError('修改病句评分字段不完整或包含多余字段，请遵循修改病句协议')
    if raw['input_status'] == 'invalid_capture':
        raise RuntimeError('截图异常：不是完整的当前单份作答，已停止，不会暂记零分')
    nonempty_text(raw['reason'], '评分说明')
    if type(raw['needs_review']) is not bool:
        raise ValueError('needs_review 必须是布尔值')
    if raw['needs_review'] != (raw['review_reason'] != 'none'):
        raise ValueError('复核标记与复核原因不一致')

    maximum = float(question.get('max_score') or 0)
    per_point = 2
    expect_count = int(maximum // per_point)
    student = compact(strip_marks(text))
    raw_student = compact(text)
    corrections = raw['corrections']
    if not isinstance(corrections, list) or len(corrections) != expect_count:
        raise ValueError(f'本题按每处2分计{expect_count}处，corrections 必须正好是 {expect_count} 项')

    seen = set()
    points = []
    for item in corrections:
        exact_object(item, ('point_no', 'original', 'expected', 'observed', 'removed',
                            'added', 'action', 'corrected', 'reason'), '病点')
        no = item['point_no']
        if type(no) is not int or no in seen:
            raise ValueError('point_no 必须是唯一的整数序号')
        seen.add(no)
        for key in ('original', 'expected', 'reason'):
            nonempty_text(item[key], key, 500)
        if not isinstance(item['observed'], str) or len(item['observed']) > 1000:
            raise ValueError('observed 必须是简短文本')
        if type(item['corrected']) is not bool:
            raise ValueError('corrected 必须是布尔值')
        removed = _as_list(item['removed'], 'removed')
        added = _as_list(item['added'], 'added')
        # Compare against the words the student actually stands behind: content inside
        # [删:...] is abandoned, so it must not count as present.
        observed = compact(strip_marks(item['observed']))
        # A written delete-or-replace instruction names the word it removes, so the
        # word is expected to appear in that fragment. The rubric accepts explicit
        # instructions in place of an edited sentence.
        instruction = item['action'] == 'instruction'

        # Only the one check that has real value: a word cannot be "deleted" while it
        # is still in what the student wrote. Deleted/added words are otherwise audit
        # information — models describe them in their own words ("0.06" for a sentence
        # containing "155.06"), and rejecting that only lost whole papers.
        if not instruction:
            for word in removed:
                word_key = compact(word)
                if word_key and word_key in observed:
                    raise ValueError(f'第{no}处认定学生删除了“{word}”，但该词仍在学生作答片段中；请重新逐字核对')

        # A claimed correction needs the observed fragment to exist in the transcript.
        # Compare without markup: a quote may legitimately skip the [删:...] runs.
        if item['action'] in ('instruction', 'partial', 'corrected', 'introduced') and item['corrected']:
            if not observed:
                raise ValueError(f'第{no}处认定已改对却未给出学生实际写出的片段')
            if observed not in student and compact(item['observed']) not in raw_student:
                raise ValueError(f'第{no}处的 observed 片段不在本次OCR原文中；请逐字复制学生实际写出的内容')

        if item['action'] in ('no_change', 'blank') and item['corrected']:
            raise ValueError(f'第{no}处声明未改动却认定为已改对，请重新核对')
        if item['action'] == 'blank' and raw['input_status'] == 'answer':
            raise ValueError(f'第{no}处标记为空白，但整份判定为有作答；请统一')
        if item['action'] == 'introduced' and item['corrected']:
            raise ValueError(f'第{no}处标记为改坏却又认定改对，请重新核对')

        awarded = per_point if item['corrected'] else 0
        points.append({'criterion': f'第{no}处：{item["expected"]}',
                       'evidence': item['observed'] or item['original'],
                       'awarded': awarded, 'maximum': per_point})

    changes = raw['changes']
    if not isinstance(changes, list) or len(changes) > 20:
        raise ValueError('changes 必须是数组')
    unrelated = _as_list(raw['unrelated'], 'unrelated')

    total = sum(p['awarded'] for p in points)
    score = total
    if raw['input_status'] == 'blank':
        if any(p['awarded'] for p in points):
            raise ValueError('普通空白应正常判零分，不能有得分病点')
        score = 0
    if score == 0 and raw['needs_review']:
        score = None

    result = {key: raw[key] for key in ('reason', 'needs_review', 'review_reason', 'input_status')}
    result.update(score=score, points=points, adjustments=[])
    if vision:
        result['ocr_text'] = raw['ocr_text']
    audit = {'corrections': copy.deepcopy(corrections), 'changes': copy.deepcopy(changes),
             'unrelated': unrelated, 'per_point': per_point, 'mark_report': marks,
             'mark_count': len(marks),
             'unsure_marks': sum(1 for m in marks if m['confidence'] == 'unsure'),
             'score_source': 'local_rules', 'model_reason': raw['reason']}
    reasons = []
    # Lead with the marks: the main workbench shows only this text, and a paper whose
    # crossing-out was missed is exactly what a teacher needs to spot here.
    if marks:
        unsure = sum(1 for m in marks if m['confidence'] == 'unsure')
        reasons.append(f"模型报告的修改痕迹：{len(marks)} 处" + (f"（其中 {unsure} 处拿不准）" if unsure else ''))
        for m in marks[:8]:
            reasons.append(f"  · [{'确定' if m['confidence']=='clear' else '拿不准'}] {m['kind']}：{m['where']}"
                           + (f"（{m['note'][:60]}）" if m['note'] else ''))
    for item in sorted(corrections, key=lambda c: c['point_no']):
        mark = '改对' if item['corrected'] else '未改对'
        reasons.append(f"第{item['point_no']}处{mark}：{item['reason'][:70]}")
    for note in unrelated[:3]:
        reasons.append('无关改动：' + note[:80])
    if raw['needs_review']:
        reasons.append(raw['reason'][:400])
    reasons.append(f'最终建议{score:g}分。' if score is not None else '关键内容无法确认，待复核。')
    result['reason'] = '\n'.join(reasons)[:2000]
    return result, audit

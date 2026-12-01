"""Content-referenced holistic bands. Formal rules remain local and deterministic."""
import re
from reading_scoring import compact, object_schema, exact_object, nonempty_text, has_answer_numbering


def uses_holistic_contract(question):
    rubric=compact(question.get('rubric',''))
    return (question.get('type')=='阅读理解' and float(question.get('max_score') or 0)==6
            and '综合确定分档' in rubric and '不机械按点相加' in rubric)


HOLISTIC_SYSTEM='''本题采用内容参照、整体分档协议，替代旧版逐点1+1加总。不要输出points、angles、adjustments或score。
先根据学生实际写出的有效内容确定content_band（0至6整数；关键内容无法确认可为null），它是内容参照档，不是角度分数的机械合计。valid_content用至多6条短句概括真实命中内容，无须逐字抄整段证据，不得补写。main_weakness简述决定分档的不足；满分可说明无实质不足。
再综合判断overall_shift（-1、0或1）。默认0；相邻档确有依据时才调整，overall_reason说明具体影响。不是为了调分而凑理由。已在内容参照档处理的同一不足不得再降档；不为匹配均分调整。符合6分标准正常给满分，不要求覆盖所有参考角度。
视觉输入时直接观察原图，转写仅辅助阅读。字迹只有妨碍辨认、理解或得分依据确认时才影响评价，不因字体难看压分。纯文本输入无法评价卷面，不得臆测字迹。不要为了给某个分数改写OCR。
answer_relevance只能是related、unrelated、unclear：针对本题作答，即使答错也为related；空白或完全无关为unrelated；只有关键内容不可辨认到无法判断相关性才unclear。写了字不等于相关，不要把印刷题号当作学生作答。
only_lists_methods只在实际没有有效作用分析、仅列手法时为true；不是因为分析不够好就判成仅列手法。学生有具体作用分析，即使分析有误也不直接混同为纯罗列。
未分点最高3分、仅列手法最高2分、相关作答最低1分均由程序按当前细则执行，不要自行重复扣分或先将content_band强改为封顶后分数。印刷题号不是分点。照顾分仅作保底，不叠加。空白或完全无关给0分。
needs_review只用于关键字迹不清且影响分档，或正式标准实质冲突。review_reason为none、key_illegible或rubric_conflict，与标记一致；review_detail说明具体影响，无复核时为空。普通低质量、理解错误、重复、表述含糊直接评分。
input_status为answer、blank或invalid_capture；错题、截断、多份混入用invalid_capture停止，不能改成1分或暂记0分继续。输出简短，不展开思维过程，所有字段位于顶层。'''


def holistic_schema(vision=False):
    fields={
        'content_band':{'type':['integer','null'],'minimum':0,'maximum':6},
        'overall_shift':{'type':'integer','enum':[-1,0,1]},
        'overall_reason':{'type':'string'},
        'valid_content':{'type':'array','items':{'type':'string'}},
        'main_weakness':{'type':'string'},
        'answer_relevance':{'type':'string','enum':['related','unrelated','unclear']},
        'only_lists_methods':{'type':'boolean'},
        'needs_review':{'type':'boolean'},
        'review_reason':{'type':'string','enum':['none','key_illegible','rubric_conflict']},
        'review_detail':{'type':'string'},
        'input_status':{'type':'string','enum':['answer','blank','invalid_capture']}}
    if vision:fields['ocr_text']={'type':'string'}
    return object_schema(fields)


def normalize_holistic(raw,question,text,vision=False):
    exact_object(raw,holistic_schema(vision)['required'],'整体分档')
    if raw['input_status']=='invalid_capture':
        raise RuntimeError('截图异常：不是完整当前单份作答，不生成成绩')
    if raw['input_status'] not in ('answer','blank'):
        raise ValueError('input_status无效')
    for k in ('only_lists_methods','needs_review'):
        if type(raw[k]) is not bool:raise ValueError(k+'必须是布尔值')
    if raw['review_reason'] not in ('none','key_illegible','rubric_conflict'):
        raise ValueError('复核原因无效')
    if raw['needs_review']!=(raw['review_reason']!='none'):
        raise ValueError('复核标记和原因不一致')
    for k in ('overall_reason','main_weakness','review_detail'):
        if not isinstance(raw[k],str) or len(raw[k])>500:raise ValueError(k+'必须是简短文本')
    nonempty_text(raw['main_weakness'],'主要不足或满分说明',500)
    if raw['needs_review']:nonempty_text(raw['review_detail'],'具体复核影响',500)
    contents=raw['valid_content']
    if not isinstance(contents,list) or len(contents)>6:raise ValueError('有效内容至多6条')
    for item in contents:nonempty_text(item,'有效内容',200)
    band=raw['content_band'];shift=raw['overall_shift']
    if band is not None and (type(band) is not int or not 0<=band<=6):raise ValueError('内容参照档必须是0至6整数或null')
    if type(shift) is not int or shift not in (-1,0,1):raise ValueError('整体只能调整相邻一档')
    if shift:nonempty_text(raw['overall_reason'],'整体调整依据',500)
    if band is None and (not raw['needs_review'] or shift):raise ValueError('无法确定内容档时须说明复核影响，不能另加调整')
    if band is not None and not 0<=band+shift<=6:raise ValueError('整体调整后超出0至6分，请核对档位和调整')
    relevance=raw['answer_relevance']
    if relevance not in ('related','unrelated','unclear'):raise ValueError('作答相关性无效')
    if relevance=='unclear' and not raw['needs_review']:raise ValueError('无法判断相关性时须说明关键字迹不清的影响')
    if raw['input_status']=='blank' and (text.strip() or relevance!='unrelated'):
        raise ValueError('空白标记与转写或相关性不一致')
    student_text=re.sub(r'^\s*(?:第\s*)?\d+\s*(?:题|[.、．])?\s*[（(]\s*\d+(?:\.\d+)?\s*分\s*[)）]\s*','',text).strip()
    if relevance=='related' and not student_text:raise ValueError('没有学生作答文本，不能把印刷题号判为相关作答并给照顾分')
    if relevance=='unrelated' and (band!=0 or shift or raw['needs_review'] or contents):
        raise ValueError('空白或完全无关应为0分，不能生成有效内容或调整')
    if band is not None and band>1 and not contents:
        raise ValueError('内容档高于1分须说明实际有效内容，不能只有整体印象')
    rubric=compact(question.get('rubric',''))
    score=None if band is None else band+shift
    adjustments=[]
    if shift:adjustments.append({'reason':'整体判断：'+raw['overall_reason'],'amount':shift})

    def cap(value,reason):
        nonlocal score
        if score is not None and score>value:
            adjustments.append({'reason':reason,'amount':value-score});score=value

    # Recognize the user's explicit forms, not arbitrary numbers in score bands.
    caps=re.findall(r'(?:未使用序号|未分点|不分点)[^。；\n]{0,35}?(?:最高([0-6])分|([0-6])分封顶)',rubric)
    numbers={int(a or b) for a,b in caps}
    if len(numbers)>1:raise ValueError('未分点封顶分值冲突，请核对标准')
    if numbers and not has_answer_numbering(text):cap(next(iter(numbers)),'未使用序号分点，按细则封顶')
    if raw['only_lists_methods'] and re.search(r'仅罗列手法[^。；]{0,30}(?:最高|最多)2分',rubric):
        cap(2,'仅罗列手法、没有有效分析，按细则最高2分')
    floor=('最低1分' in rubric or '就给1分照顾分' in rubric)
    if floor and relevance=='related' and not raw['needs_review'] and score is not None and score<1:
        adjustments.append({'reason':'针对本题作答，按细则最低1分保底','amount':1-score});score=1
    audit={'content_band':band,'overall_shift':shift,'overall_reason':raw['overall_reason'],
           'valid_content':list(contents),'main_weakness':raw['main_weakness'],
           'answer_relevance':relevance,'only_lists_methods':raw['only_lists_methods'],
           'review_detail':raw['review_detail'],'score_source':'holistic_band_with_local_rules'}
    lines=['有效内容：'+('；'.join(contents) if contents else '未形成有效分析'), '主要不足：'+raw['main_weakness']]
    lines.extend(a['reason'] for a in adjustments)
    if raw['needs_review']:lines.append('待复核：'+raw['review_detail'])
    lines.append('最终建议：'+(f'{score}分' if score is not None else '待复核'))
    result={'score':score,'reason':'\n'.join(lines),'needs_review':raw['needs_review'],
            'review_reason':raw['review_reason'],'input_status':raw['input_status'],
            'points':[],'adjustments':adjustments,'_holistic_assessment':audit}
    if vision:result['ocr_text']=raw['ocr_text']
    return result

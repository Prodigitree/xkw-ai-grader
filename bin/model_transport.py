"""Bounded contract repair. Never silently downgrades provider output mode."""
import copy
import json
import requests
from app_logging import get_logger


class ModelValidationError(ValueError):
    """Keep the bounded model output for local inspection, never in the log."""
    def __init__(self, message, last_output=None):
        super().__init__(message)
        self.last_output = last_output if isinstance(last_output,str) and len(last_output)<=24000 else None


def request_json(endpoint, payload, api_key, timeout, validator, cancel_check=None):
    body=copy.deepcopy(payload)
    system_text=str(body['messages'][0].get('content','')) if body.get('messages') else ''
    holistic='"content_band"' in system_text and '"overall_shift"' in system_text
    website_review='"decision"' in system_text and '"proposed_score"' in system_text
    attempts=3 if holistic or website_review else 2
    for attempt in range(attempts):
        if cancel_check is not None and not cancel_check():
            raise RuntimeError('任务已停止，不再发出新的模型请求')
        response=requests.post(endpoint,headers={'Authorization':'Bearer '+api_key,'Content-Type':'application/json'},
                               json=body,timeout=timeout)
        # Authentication, timeout and unknown request outcomes are not blindly retried.
        response.raise_for_status()
        message={}
        try:
            data=response.json()
            choice=data['choices'][0]
            message=choice['message']
            if message.get('refusal'):
                raise RuntimeError('模型拒绝处理本次输入；未产生可提交评分')
            if choice.get('finish_reason') not in (None,'stop'):
                raise ValueError('模型输出未完整结束')
            raw=json.loads(message['content'])
            return validator(raw)
        except (ValueError,KeyError,IndexError,TypeError) as exc:
            if attempt==attempts-1:
                previous=message.get('content') if isinstance(message,dict) else None
                raise ModelValidationError('模型评分结果连续校验失败，已停止；'+str(exc),previous) from exc
            get_logger().warning('模型协议校验失败，进入第%s/%s轮局部修复；原因=%s',attempt+1,attempts-1,str(exc)[:700])
            previous=message.get('content') if isinstance(message,dict) else None
            if isinstance(previous,str) and len(previous)<=24000:
                body['messages'].append({'role':'assistant','content':previous})
            system_text=str(body['messages'][0].get('content','')) if body.get('messages') else ''
            reading='"angles"' in system_text and '"full_score_check"' in system_text
            holistic='"content_band"' in system_text and '"overall_shift"' in system_text
            repair_rule=('按独立角度协议修正feature_score/analysis_score、重复关系及满分检查。整体未达满分可以单列，但必须提供当前细则的规则原文及学生证据，不为满足加减法强改分项；不输出score、points或adjustments，程序负责算分。不得为凑目标分修改学生原文。'
                         if reading else '最终score=原始points得分合计+adjustments调整合计；整体扣分或封顶必须单列依据，不凭空增减分。')
            if holistic:
                repair_rule='按整体分档协议修正明确出错字段，保留已确认作答。内容档不是分项加总；整体仅调整相邻一档并说明具体影响。封顶和相关作答1分保底由程序执行，不输出points、angles、score，不为满足算术强拆得分点。'
            if website_review:
                repair_rule='按网站回评协议检查原分。没有明确重大错误返回maintain，proposed_score=null；相邻一分的主观差异不建议改分。只修正decision、proposed_score、issue、reason、ocr_text，不生成score、points或adjustments。'
            body['messages'].append({'role':'user','content':
                '上次输出未通过校验。具体错误：'+str(exc)[:700]+
                '。根据完整JSON Schema修正，保留原始答案，不补写。'+repair_rule+'证据复制连续原文。'
                +getattr(exc,'repair_hint','')[:9000]+'只返回修正后的完整JSON对象。'})
            body['max_tokens']=min(4800,max(body.get('max_tokens',1600)*2,2400))

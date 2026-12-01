"""Image-to-text transcription using vision-capable OpenAI-compatible APIs.
Never uploads unless the caller has explicitly obtained user consent.
"""
import base64
import io
import json
import requests
from PIL import Image
from grading import grading_request_options
from api_profiles import validate_endpoint
from contracts import validate_ocr

VISION_SYSTEM = ('你是中文手写答卷转写员。严格按原图转写考生实际作答，保持原有顺序、错别字、断句。'
                 '不要润色、补全、推测、作答、评分，无法读清时标注[不清]。'
                 '忽略图像中明显属于阅卷软件界面而非考生笔迹的文字。'
                 '只返回JSON对象，字段text为转写正文，uncertain为有无法辨认文字的布尔值。')


def vision_system():
    """Transcription rules, including the proofreading marks students actually draw."""
    from proofread_marks import NOTATION, MARK_RECOGNITION
    return VISION_SYSTEM + '\n' + NOTATION + '\n' + MARK_RECOGNITION


def vision_ocr(image, api_key, model, base_url, timeout=70, structured=False):
    if not api_key or not model:
        raise ValueError('视觉识别 API 尚未填写密钥或模型名')
    base = validate_endpoint(base_url)
    buf = io.BytesIO()
    img = image.copy().convert('RGB')
    img.thumbnail((2500, 2500), Image.Resampling.LANCZOS)
    img.save(buf, format='JPEG', quality=90)
    uri = 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')
    body = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': vision_system()},
            {'role': 'user', 'content': [
                {'type': 'text', 'text': '只转写学生手写文字。未能确认的字不能猜测。返回JSON。'},
                {'type': 'image_url', 'image_url': {'url': uri}},
            ]},
        ],
        'response_format': {'type': 'json_object'},
        'stream': False,
        'max_tokens': 2200,
        **grading_request_options(base, model),
    }
    resp = requests.post(base + '/chat/completions', json=body, timeout=timeout,
                         headers={'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'})
    resp.raise_for_status()
    choice = resp.json()['choices'][0]
    if choice.get('finish_reason') not in (None, 'stop'):
        raise ValueError('视觉识别被截断，请缩小答卷区域或更换更大输出上限的模型')
    content = json.loads(choice['message']['content'])
    result = validate_ocr(content)
    return result if structured else result['text']

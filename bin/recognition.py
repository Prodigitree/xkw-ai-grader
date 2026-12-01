"""Baidu handwriting OCR; cloud calls only after explicit opt-in.

OAuth token is cached in memory across answers (the old implementation fetched
it on EVERY answer). Never persists API credentials or token into data files.
"""
import base64
import io
import threading
import time
import requests
from PIL import Image

TOKEN_URL = 'https://aip.baidubce.com/oauth/2.0/token'
HANDWRITING_URL = 'https://aip.baidubce.com/rest/2.0/ocr/v1/handwriting'


class OCRException(RuntimeError):
    pass


_token_lock = threading.Lock()
_token_cache = {}


def _oauth_token(api_key, secret_key, refresh=False):
    key=(api_key,secret_key)
    with _token_lock:
        cached=_token_cache.get(key)
        if cached and not refresh and cached[1] > time.monotonic()+60:
            return cached[0]
        r=requests.post(TOKEN_URL,params={'grant_type':'client_credentials',
                       'client_id':api_key,'client_secret':secret_key},timeout=18)
        r.raise_for_status()
        payload=r.json()
        token=payload.get('access_token')
        if not token:
            raise OCRException('百度获取令牌失败：'+str(payload.get('error_description') or payload.get('error') or '请检查密钥'))
        lifetime=max(120,int(payload.get('expires_in',3600)))
        _token_cache[key]=(token,time.monotonic()+lifetime-60)
        return token


def baidu_handwriting(image, api_key, secret_key, cancel_check=None):
    if not (api_key and secret_key):
        raise OCRException('请在「API 设置」中填入百度 API Key 和 Secret Key')
    data=io.BytesIO()
    image=image.copy().convert('RGB')
    image.thumbnail((2500,2500),Image.Resampling.LANCZOS)
    image.save(data,'JPEG',quality=91)
    form={'image':base64.b64encode(data.getvalue()).decode('ascii'),'detect_direction':'false'}
    for attempt in (0,1):
        if cancel_check is not None and not cancel_check():raise OCRException('任务已停止，不再发送OCR请求')
        token=_oauth_token(api_key,secret_key,refresh=bool(attempt))
        if cancel_check is not None and not cancel_check():raise OCRException('任务已停止，不再发送OCR请求')
        req=requests.post(HANDWRITING_URL,params={'access_token':token},data=form,timeout=35)
        req.raise_for_status()
        payload=req.json()
        if payload.get('error_code') in (110,111) and attempt==0:
            continue   # Invalid/expired OAuth token: retry once after refreshing.
        if 'error_code' in payload:
            raise OCRException('百度 OCR 返回错误：'+str(payload.get('error_msg') or payload['error_code']))
        results=payload.get('words_result')
        if not isinstance(results,list):
            raise OCRException('百度 OCR 返回格式不符合预期')
        text='\n'.join(row.get('words','') for row in results if isinstance(row,dict)).strip()
        if not text:
            raise OCRException('未识别到文字；建议人工复核原图')
        return text
    raise OCRException('百度 OCR 身份认证失败')

"""Multiple reusable API profiles. Metadata only in JSON; credentials in OS keyring.

All workflows resolve an explicit profile ID per stage; no hidden provider defaults.
"""
import json
import os
import uuid
from pathlib import Path
from urllib.parse import urlparse

from preferences import CONFIG

FILE = CONFIG / 'api_profiles.json'
SERVICE = 'xkw-ai-grader-profile-v1'
ROLES = ('ocr', 'grading', 'summary')
PROVIDERS = ('baidu', 'deepseek', 'openai_compatible')


def validate_output_mode(base_url, mode):
    if mode not in ('json_object','json_schema'):
        raise ValueError('不支持的输出模式')
    if (urlparse(base_url).hostname or '').lower()=='api.deepseek.com' and mode!='json_object':
        raise ValueError('DeepSeek 官方 Chat Completions 接口请使用 json_object；不支持直接传 response_format=json_schema。字段和评分规则仍由程序校验。')
    return mode


def validate_endpoint(url):
    parsed = urlparse((url or '').strip())
    if parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password:
        return url.rstrip('/')
    if (parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', 'localhost', '::1')
            and not parsed.username and not parsed.password):
        return url.rstrip('/')
    raise ValueError('模型 API 地址必须使用 HTTPS；仅本机 127.0.0.1 / localhost 允许 HTTP')


def require_role(profile, role):
    provider = profile['provider']
    if role == 'ocr' and provider not in PROVIDERS:
        raise ValueError('所选识别服务商不受支持')
    if role != 'ocr' and provider == 'baidu':
        raise ValueError('百度 OCR 不能用于 AI 评分或题目总结')
    if role == 'ocr' and provider != 'baidu' and not profile.get('model'):
        raise ValueError('视觉识别服务需要填写支持图像的模型名')
    if provider!='baidu':
        validate_output_mode(profile.get('base_url',''),profile.get('output_mode','json_object'))
    if not profile.get('enabled', True):
        raise ValueError('当前 API 配置已被禁用')
    return profile


class ProfileStore:
    def __init__(self, path=FILE, credential_get=None, credential_set=None, credential_delete=None):
        self.path = Path(path)
        if credential_get is None or credential_set is None or credential_delete is None:
            import keyring
            credential_get = credential_get or (lambda k: keyring.get_password(SERVICE, k) or '')
            credential_set = credential_set or (lambda k, v: keyring.set_password(SERVICE, k, v))
            credential_delete = credential_delete or (lambda k: keyring.delete_password(SERVICE, k))
        self.credential_get = credential_get
        self.credential_set = credential_set
        self.credential_delete = credential_delete
        self.profiles = []
        self.selected = {role: '' for role in ROLES}
        self.load()

    def load(self):
        if not self.path.is_file():
            return
        obj = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(obj,dict):raise ValueError('API配置文件顶层必须是JSON对象，原文件未覆盖')
        profiles = obj.get('profiles', [])
        if not isinstance(profiles, list):
            raise ValueError('API 配置文件中的 profiles 格式错误')
        self.profiles = [p for p in profiles if isinstance(p, dict) and p.get('id') and p.get('provider') in PROVIDERS]
        roles = obj.get('selected', {})
        if not isinstance(roles,dict):raise ValueError('API selected格式错误，原文件未覆盖')
        self.selected = {k: roles.get(k, '') for k in ROLES}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps({'version': 1, 'profiles': self.profiles, 'selected': self.selected},
                                  ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, self.path)

    def list_profiles(self):
        return [dict(p) for p in self.profiles]

    def get(self, profile_id):
        for p in self.profiles:
            if p['id'] == profile_id:
                return dict(p)
        raise ValueError('指定 API 配置不存在或已删除，请重新选择')

    def resolve(self, role):
        if role not in ROLES:
            raise ValueError('未知 API 使用环节')
        pid = self.selected.get(role, '')
        if not pid:
            raise ValueError({'ocr':'尚未选择截图识别 API', 'grading':'尚未选择评分 API',
                              'summary':'尚未选择总结 API'}[role])
        return require_role(self.get(pid), role)

    def secret(self, profile_id, field='api_key'):
        return self.credential_get(profile_id + ':' + field) or ''

    def save_profile(self, name, provider, model='', base_url='', api_key='', secret_key='',
                     enabled=True, profile_id=None, output_mode='json_object'):
        name = str(name).strip()
        if not name:
            raise ValueError('API 配置名称不能为空')
        if provider not in PROVIDERS:
            raise ValueError('不支持的服务商')
        if output_mode not in ('json_object','json_schema'):
            raise ValueError('不支持的输出模式')
        if provider == 'baidu':
            base_url = ''
            model = ''
        else:
            base_url = validate_endpoint(base_url)
            validate_output_mode(base_url,output_mode)
            if not str(model).strip():
                raise ValueError('必须填写模型名称')
        if any(p['name'] == name and p['id'] != profile_id for p in self.profiles):
            raise ValueError('已有同名 API 配置，请换个名称')
        if profile_id:
            old = self.get(profile_id)
            if old['provider'] != provider:
                raise ValueError('不能在原配置中改变服务商；请新建一套配置')
        else:
            profile_id = uuid.uuid4().hex
        record = dict(id=profile_id, name=name, provider=provider, model=str(model).strip(),
                      base_url=base_url, enabled=bool(enabled),output_mode=output_mode)
        # Save secrets before public metadata, avoiding an enabled incomplete profile.
        if api_key:
            self.credential_set(profile_id + ':api_key', api_key.strip())
        if secret_key:
            if provider != 'baidu':
                raise ValueError('只有百度 OCR 使用 Secret Key')
            self.credential_set(profile_id + ':secret_key', secret_key.strip())
        self.profiles = [record if p['id'] == profile_id else p for p in self.profiles]
        if not any(p['id'] == profile_id for p in self.profiles):
            self.profiles.append(record)
        self.save()
        return profile_id

    def delete(self, profile_id):
        self.get(profile_id)
        self.profiles = [p for p in self.profiles if p['id'] != profile_id]
        for role in ROLES:
            if self.selected[role] == profile_id:
                self.selected[role] = ''
        for field in ('api_key', 'secret_key'):
            try:
                self.credential_delete(profile_id + ':' + field)
            except Exception:
                pass
        self.save()

    def choose(self, role, profile_id):
        require_role(self.get(profile_id), role)
        self.selected[role] = profile_id
        self.save()

    def credential_ready(self, role):
        profile = self.resolve(role)
        if not self.secret(profile['id']):
            raise ValueError(f'API「{profile["name"]}」未保存 API Key')
        if profile['provider'] == 'baidu' and not self.secret(profile['id'], 'secret_key'):
            raise ValueError(f'百度配置「{profile["name"]}」缺少 Secret Key')
        return profile

    def import_legacy_once(self, cfg, old_secret_get):
        # Only when no profiles exist. Old credentials were stored in the OS keyring.
        if self.profiles or self.path.exists():
            return False
        moved = False
        try:
            b = old_secret_get('baidu_api')
            bs = old_secret_get('baidu_secret')
            if b and bs:
                pid = self.save_profile('百度 OCR（旧版导入）', 'baidu', api_key=b, secret_key=bs)
                self.selected['ocr'] = pid
                moved = True
            a = old_secret_get('model_api')
            if a:
                model = str(cfg.get('model') or 'deepseek-flash')
                base = str(cfg.get('base_url') or 'https://api.deepseek.com')
                provider = 'deepseek' if urlparse(base).hostname == 'api.deepseek.com' else 'openai_compatible'
                pid = self.save_profile('评分模型（旧版导入）', provider,
                    model=model, base_url=base, api_key=a)
                self.selected['grading'] = pid
                self.selected['summary'] = pid
                moved = True
            if moved:
                self.save()
        except Exception:
            # No destructive migration; the original system credentials remain intact.
            raise
        return moved

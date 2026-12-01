import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from PIL import Image

from api_profiles import ProfileStore,validate_endpoint
from vision_ocr import vision_ocr
from storage import Archive


class ProfileTests(unittest.TestCase):
    def store(self, root, box):
        return ProfileStore(root/'config'/'api_profiles.json',
            credential_get=lambda k:box.get(k,''),
            credential_set=lambda k,v:box.__setitem__(k,v),
            credential_delete=lambda k:box.pop(k,None))

    def test_multiple_api_and_role_specific_selection(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); vault={}
            p=self.store(root,vault)
            baidu=p.save_profile('百度-主号','baidu',api_key='baidu-pass',secret_key='other-key')
            ds=p.save_profile('DeepSeek-A','deepseek','deepseek-flash','https://api.deepseek.com',api_key='DS-PASS')
            ds2=p.save_profile('DeepSeek-B','deepseek','deepseek-flash','https://api.deepseek.com',api_key='DS2-PASS')
            p.choose('ocr',baidu);p.choose('grading',ds);p.choose('summary',ds2)
            self.assertEqual(p.resolve('ocr')['provider'],'baidu')
            self.assertEqual(p.resolve('grading')['id'],ds)
            self.assertEqual(p.resolve('summary')['id'],ds2)
            raw=(root/'config'/'api_profiles.json').read_text()
            self.assertNotIn('DS-PASS',raw)
            self.assertNotIn('baidu-pass',raw)
            other=self.store(root,vault)
            self.assertEqual(other.resolve('summary')['name'],'DeepSeek-B')
            with self.assertRaises(ValueError):other.choose('grading',baidu)
            other.delete(ds)
            self.assertEqual(other.selected['grading'],'')
            self.assertEqual(other.selected['summary'],ds2)

    def test_legacy_credentials_migrate_once(self):
        with tempfile.TemporaryDirectory() as td:
            box={};p=self.store(Path(td),box)
            def old(k):return {'baidu_api':'old-baidu','baidu_secret':'old-secret','model_api':'old-model'}.get(k,'')
            self.assertTrue(p.import_legacy_once({'model':'deepseek-flash','base_url':'https://api.deepseek.com'},old))
            self.assertEqual(p.resolve('ocr')['provider'],'baidu')
            self.assertEqual(p.resolve('grading')['model'],'deepseek-flash')
            self.assertEqual(p.resolve('summary')['id'],p.resolve('grading')['id'])
            self.assertFalse(p.import_legacy_once({},old))

    def test_endpoint_and_credentials_validation(self):
        self.assertEqual(validate_endpoint('http://127.0.0.1:8765/v1'),'http://127.0.0.1:8765/v1')
        for value in ('ftp://example.com','http://example.com','https://name:pw@example.com',''):
            with self.assertRaises(ValueError):validate_endpoint(value)

    @patch('vision_ocr.requests.post')
    def test_deepseek_vision_uses_image_and_non_thinking(self, post):
        reply=Mock();reply.json.return_value={'choices':[{'message':{'content':'{"text":"先写动作描写，随后分析母亲辛劳","uncertain":false}'},'finish_reason':'stop'}]}
        reply.raise_for_status.return_value=None
        post.return_value=reply
        img=Image.new('RGB',(260,160),'white')
        got=vision_ocr(img,'not-a-real-key','deepseek-flash','https://api.deepseek.com')
        self.assertTrue(got.startswith('先写动作'))
        body=post.call_args.kwargs['json']
        self.assertEqual(body['thinking'],{'type':'disabled'})
        self.assertEqual(body['messages'][1]['content'][1]['type'],'image_url')
        self.assertTrue(body['messages'][1]['content'][1]['image_url']['url'].startswith('data:image/jpeg;base64,'))
        self.assertFalse('not-a-real-key' in str(body))

    def test_ocr_history_remains_isolated_when_switching_provider(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);a=Archive(root/'data'/'grading.db',root/'backups')
            eid=a.create_exam('测试考试');qid=a.save_question(eid,'8',max_score=6)
            answer=a.add_answer('session','测试考试','8','abc','img.png',qid)
            a.save_ocr(answer,'百度原文',profile_id='baidu-a')
            self.assertEqual(a.get_ocr(answer,'baidu-a'),'百度原文')
            self.assertIsNone(a.get_ocr(answer,'deepseek-a'))
            a.save_ocr(answer,'视觉校正版',profile_id='deepseek-a')
            self.assertEqual(a.get_ocr(answer,'baidu-a'),'百度原文')
            self.assertEqual(a.get_ocr(answer,'deepseek-a'),'视觉校正版')
            self.assertEqual(a.get_ocr(answer),'视觉校正版')
            a.activate_ocr_profile(answer,'baidu-a')
            self.assertEqual(a.get_ocr(answer),'百度原文')
            self.assertEqual(a.get_ocr(answer,'deepseek-a'),'视觉校正版')
            self.assertEqual(len(list((root/'backups').glob('pre_v05*'))),0)

    def test_migration_of_previous_ocr_text_and_backup(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);a=Archive(root/'data'/'grading.db',root/'backups')
            eid=a.create_exam('测试考试');qid=a.save_question(eid,'8',max_score=6)
            ident=a.add_answer('sess','测试考试','8','hash','img.png',qid)
            a.save_ocr(ident,'旧OCR')
            with a.conn() as con:
                con.execute('DROP TABLE ocr_history')
                con.execute('PRAGMA user_version=4')
            newer=Archive(a.db,root/'backups')
            self.assertEqual(newer.get_ocr(ident,'legacy'),'旧OCR')
            self.assertTrue(list((root/'backups').glob('pre_v05*')))


if __name__=='__main__':unittest.main()

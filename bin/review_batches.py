"""Named review batches with atomically replaced current-result files."""
import json
import uuid
from datetime import datetime
from pathlib import Path


def new_batch(name,question_id,task=None):
    return {'batch_id':uuid.uuid4().hex,'name':name.strip(),'question_id':question_id,'task':task,
            'created_at':datetime.now().isoformat()}


def list_batches(archive):
    with archive.conn() as db:
        rows=db.execute("SELECT value FROM app_metadata WHERE key LIKE 'website-review-batch:%' ORDER BY rowid DESC").fetchall()
    return sorted((json.loads(row[0]) for row in rows),key=lambda item:item.get('updated_at',''),reverse=True)


def save_batch(archive,root,batch,records,summary=None,status='running'):
    ident=batch['batch_id']
    if len(ident)!=32 or any(c not in '0123456789abcdef' for c in ident):raise ValueError('回评批次标识无效')
    root=Path(root);folder=root/'data'/'review_batches';folder.mkdir(parents=True,exist_ok=True)
    target=folder/(ident+'.json')
    descriptor={**batch,'updated_at':datetime.now().isoformat(),'count':len(records),'status':status,
                'file':str(target.relative_to(root)),'summary':summary or {}}
    payload={'batch':descriptor,'records':list(records)}
    temporary=target.with_suffix('.tmp');temporary.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    temporary.replace(target)
    archive.put_metadata('website-review-batch:'+ident,descriptor)
    return descriptor


def load_batch(root,descriptor):
    root=Path(root).resolve();path=(root/descriptor['file']).resolve()
    if not path.is_relative_to(root/'data'/'review_batches'):raise ValueError('回评批次路径不在数据目录内')
    return json.loads(path.read_text(encoding='utf-8'))

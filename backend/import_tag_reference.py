"""Explicit, idempotent DOCX reference import; tag identities are never modified."""
import argparse
from contextlib import closing
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS tag_reference (
        tag_id INTEGER PRIMARY KEY REFERENCES tags(id), data_json TEXT NOT NULL,
        source_sha256 TEXT NOT NULL, imported_at TEXT NOT NULL)''')


def read_document(path):
    from docx import Document
    document=Document(path);entries=[];seen=set()
    for table in document.tables:
        if len(table.columns)!=3:continue
        heading=table.rows[0].cells[2].text
        primary=re.search(r'[（(]([^）)]+)[）)]',heading)
        if not primary:raise ValueError('知识点表缺少一级类标题')
        for row in table.rows[1:]:
            cells=[c.text.strip() for c in row.cells]
            if not cells[0].isdigit():continue
            tag_id=int(cells[0])
            if tag_id in seen:raise ValueError('文档标签ID重复')
            seen.add(tag_id)
            parts=re.split(r'相似标签区别：|典型例题：',cells[2],maxsplit=2)
            definition=parts[0].removeprefix('识别说明：').strip()
            if not definition or len(parts)!=3:raise ValueError('标签说明结构不完整')
            examples=[s.strip() for s in re.split(r'(?:^|\n)\s*[①②③④⑤]\s*',parts[2]) if s.strip()]
            entry={'id':tag_id,'name':cells[1],'primary':primary[1],'definition':definition,
                   'boundary':parts[1].strip(),'examples':examples,'originalText':cells[2],'caution':''}
            # Keep source text for audit; avoid propagating known unsafe generalizations.
            if tag_id==10 and cells[1]=='面积比':
                entry['definition']=definition.replace('面积比等于边长比的平方','相似图形的面积比等于对应边长比的平方')
                entry['caution']='面积比取边比平方须有相似等适用前提；不能套用于任意两个图形。'
            if tag_id==18 and cells[1]=='多次相遇':
                entry['caution']='奇数倍全程结论只在相应同时相向、匀速及折返计次条件下使用；同地出发或同向追及须另分析。'
            if tag_id==1876 and cells[1]=='风筝模型':
                entry['caution']='源定义限定梯形，例题含任意四边形，范围存在争议；应先核对结构，不机械排除其他几何标签。'
                entry['examples']=examples[:2]
            if tag_id==1954 and cells[1]=='排队问题':
                entry['caution']='源第三例题干5人与解析15人冲突，该例不作为分类参考。'
                entry['examples']=examples[:2]
            entries.append(entry)
    if not entries:raise ValueError('文档没有标签说明')
    return entries


def import_document(db_path,path,dry_run=False):
    entries=read_document(path);digest=hashlib.sha256(path.read_bytes()).hexdigest()
    with closing(sqlite3.connect(db_path)) as db:
        db.execute('PRAGMA foreign_keys=ON');db.execute('BEGIN IMMEDIATE' if not dry_run else 'BEGIN')
        try:
            for e in entries:
                row=db.execute('SELECT c.name,p.name FROM tags c JOIN tags p ON p.id=c.parent_id WHERE c.id=?',(e['id'],)).fetchone()
                if row!=(e['name'],e['primary']):raise ValueError(f"标签ID {e['id']}的名称或归属与数据库不符，未导入")
            if not dry_run:
                initialize(db);stamp=datetime.now(timezone.utc).isoformat()
                for e in entries:
                    db.execute('''INSERT INTO tag_reference VALUES (?,?,?,?) ON CONFLICT(tag_id) DO UPDATE SET
                        data_json=excluded.data_json,source_sha256=excluded.source_sha256,imported_at=excluded.imported_at
                        WHERE tag_reference.data_json!=excluded.data_json OR tag_reference.source_sha256!=excluded.source_sha256''',
                        (e['id'],json.dumps(e,ensure_ascii=False),digest,stamp))
                db.commit()
            else:db.rollback()
        except Exception:
            db.rollback();raise
    return {'references':len(entries),'sourceSha256':digest,'dryRun':dry_run}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('document',type=Path);parser.add_argument('--db',type=Path,required=True);parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args();print(json.dumps(import_document(args.db,args.document,args.dry_run),ensure_ascii=False))

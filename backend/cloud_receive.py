"""Apply a signed-in SSH publisher's batch snapshot. No HTTP upload endpoint."""
import base64
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import zlib

import cloud_server
import server

LIMIT = 64 * 1024 * 1024


def encode(snapshot):
    raw = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    if len(raw) > LIMIT:
        raise ValueError('单批同步内容超过 64 MiB，请拆分批次')
    return zlib.compress(raw, 3), hashlib.sha256(raw).hexdigest()


def media(root, batch, files):
    folder = root / 'data/uploads' / batch
    if folder.resolve() != folder:
        raise ValueError('题图目录异常')
    for filename, value in files.items():
        if not re.fullmatch(r'[0-9a-f]{64}\.(png|webp|jpeg|jpg)', filename):
            raise ValueError('题图文件名无效')
        data = base64.b64decode(value, validate=True)
        if len(data) > 15 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != filename.split('.')[0]:
            raise ValueError('题图校验失败')
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / filename
        if dest.is_symlink():
            raise ValueError('题图文件异常')
        if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == filename.split('.')[0]:
            continue
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
            temp = Path(f.name)
            f.write(data)
        try:
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)


def apply(root, packet):
    root = root.resolve()
    path = cloud_server.database_path(root)
    cloud_server.require_cloud(path)
    unpack = zlib.decompressobj()
    raw = unpack.decompress(packet, LIMIT + 1)
    if len(raw) > LIMIT or not unpack.eof or unpack.unused_data:
        raise ValueError('同步包超限或不完整')
    digest = hashlib.sha256(raw).hexdigest()
    payload = json.loads(raw)
    batch, revision = payload['batch'], payload['revision']
    uid = batch['id']
    if (payload['format'] != 1 or not re.fullmatch('[0-9a-f]{32}', uid)
            or type(revision) is not int or revision < 1):
        raise ValueError('同步批次格式不匹配')
    questions = payload['questions']
    receipt = dict(batch=uid, revision=revision, count=len(questions), digest=digest)
    with server.database(path) as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS publisher (id TEXT PRIMARY KEY)')
        db.execute('''CREATE TABLE IF NOT EXISTS sync_receipts(
            batch TEXT PRIMARY KEY, revision INTEGER NOT NULL, digest TEXT NOT NULL)''')
        source = db.execute('SELECT id FROM publisher').fetchone()
        if source is None:
            db.execute('INSERT INTO publisher VALUES (?)', (payload['source'],))
        elif source[0] != payload['source']:
            raise ValueError('此云端已绑定其他本地题库')
        previous = db.execute('SELECT revision,digest FROM sync_receipts WHERE batch=?', (uid,)).fetchone()
        if previous and previous[0] >= revision:
            if previous[0] == revision and previous[1] == digest:
                return receipt
            raise ValueError('云端版本较新或版本冲突，已阻止覆盖')
        db.execute("""INSERT INTO batches(id,title,source,created_at,is_exam) VALUES
            (:id,:title,:source,:created_at,:is_exam) ON CONFLICT(id) DO UPDATE SET
            title=excluded.title,source=excluded.source,is_exam=excluded.is_exam""", batch)
        if payload['deleted']:
            db.execute('INSERT OR REPLACE INTO upload_deletions VALUES (?,?)', (uid, server.now()))
        else:
            db.execute('DELETE FROM upload_deletions WHERE upload_id=?', (uid,))
            replace_questions(db, root, uid, payload)
        db.execute('INSERT OR REPLACE INTO sync_receipts VALUES (?,?,?)', (uid, revision, digest))
    return receipt


def replace_questions(db, root, uid, payload):
    questions = payload['questions']
    keep = {q['id'] for q in questions}
    if len(keep) != len(questions):
        raise ValueError('批次内题目 ID 重复')
    old = {r[0] for r in db.execute('SELECT id FROM questions WHERE batch_id=?', (uid,))}
    db.executemany('DELETE FROM questions WHERE id=?', [(qid,) for qid in old-keep])
    media(root, uid, payload['files'])
    for tag in payload['tags']:
        db.execute("""INSERT INTO tags(id,parent_id,name,active) VALUES (?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name,active=excluded.active,parent_id=excluded.parent_id""", tag)
    for q in questions:
        qid = q['id']
        if q['status'] != '已入库' or q['batch_id'] != uid:
            raise ValueError('拒绝未入库或跨批次的题目')
        if not db.execute("""INSERT INTO questions
            (id,batch_id,number,source,topic,difficulty,stem_html,figure_html,answer_html,analysis_html,status,version)
            VALUES (:id,:batch_id,:number,:source,:topic,:difficulty,:stem_html,:figure_html,:answer_html,:analysis_html,:status,:version)
            ON CONFLICT(id) DO UPDATE SET number=excluded.number,source=excluded.source,
            topic=excluded.topic,difficulty=excluded.difficulty,stem_html=excluded.stem_html,
            figure_html=excluded.figure_html,answer_html=excluded.answer_html,analysis_html=excluded.analysis_html,
            version=excluded.version WHERE questions.batch_id=excluded.batch_id""", q).rowcount:
            raise ValueError('题目 ID 已用于其他批次')
        db.execute('INSERT OR REPLACE INTO question_numbering VALUES (?,?)',
                   (qid, json.dumps(q['numbering'], ensure_ascii=False)))
        db.execute('DELETE FROM question_tags WHERE question_id=?', (qid,))
        db.executemany('INSERT INTO question_tags VALUES (?,?,?)', [(qid, *t) for t in q['tags']])
        db.execute('DELETE FROM question_assets WHERE question_id=?', (qid,))
        for filename in q['assets']:
            if filename not in payload['files']:
                raise ValueError('配图缺失')
            db.execute('INSERT INTO question_assets VALUES (?,?)', (qid, filename))


if __name__ == '__main__':
    print(json.dumps(apply(Path(sys.argv[1]), sys.stdin.buffer.read(LIMIT+65536))))

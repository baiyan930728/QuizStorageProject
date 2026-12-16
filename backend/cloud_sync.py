"""Local publication outbox. Never waits for SSH inside a question write transaction."""
import base64
import hashlib
import json
import logging
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from urllib.parse import unquote

from paper_structure import NUMBERING_FIELDS

# Trigger changes commit or roll back together with the approved question.
def enable(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cloud_settings (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), source TEXT NOT NULL, enabled INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS cloud_outbox (
            batch TEXT PRIMARY KEY REFERENCES batches(id), revision INTEGER NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
            due INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', synced_at INTEGER,
            count INTEGER NOT NULL DEFAULT 0, digest TEXT NOT NULL DEFAULT '');
    """)
    db.execute('BEGIN IMMEDIATE')
    db.execute("""INSERT INTO cloud_settings VALUES (1,?,1)
                  ON CONFLICT(singleton) DO UPDATE SET enabled=1""", (secrets.token_hex(16),))
    for name, event, ref, condition in [
        ('insert','INSERT ON questions','NEW.batch_id',"NEW.status='已入库'"),
        ('edit','UPDATE ON questions','NEW.batch_id',"OLD.status='已入库' OR NEW.status='已入库'"),
        ('withdraw','DELETE ON questions','OLD.batch_id',"OLD.status='已入库'"),
        ('rename','UPDATE OF title,source,is_exam ON batches','NEW.id',
         'OLD.title!=NEW.title OR OLD.source!=NEW.source OR OLD.is_exam!=NEW.is_exam'),
        ('hide','INSERT ON upload_deletions','NEW.upload_id','1'),
        ('restore','DELETE ON upload_deletions','OLD.upload_id','1'),
    ]:
        if name in ('rename','hide','restore'):
            condition = f'({condition}) AND EXISTS(SELECT 1 FROM cloud_outbox WHERE batch={ref})'
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS publish_cloud_{name} AFTER {event}
            WHEN ({condition}) BEGIN
            INSERT INTO cloud_outbox(batch,revision) VALUES ({ref},1)
            ON CONFLICT(batch) DO UPDATE SET revision=revision+1,attempts=0,due=0,error='';
            END""")
    db.execute("""INSERT OR IGNORE INTO cloud_outbox(batch,revision)
        SELECT DISTINCT q.batch_id,1 FROM questions q WHERE q.status='已入库'
        AND NOT EXISTS(SELECT 1 FROM upload_deletions d WHERE d.upload_id=q.batch_id)""")


def enabled(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_settings'").fetchone()
                and db.execute('SELECT 1 FROM cloud_settings WHERE enabled=1').fetchone())


def status(db):
    if not enabled(db):
        return {'enabled': False}
    counts = db.execute("""SELECT COUNT(*) AS total,COALESCE(SUM(revision=sent),0) AS completed,
        COALESCE(SUM(error!=''),0) AS failed, COALESCE(SUM(count),0) AS questions,
        MAX(synced_at) AS latest FROM cloud_outbox""").fetchone()
    failures = db.execute("""SELECT b.title,o.error FROM cloud_outbox o JOIN batches b ON b.id=o.batch
        WHERE error!='' ORDER BY due LIMIT 5""")
    return dict(enabled=True, **dict(counts), failures=[dict(r) for r in failures])


def batch_id(value):
    if re.fullmatch('[a-f0-9]{32}', value):
        return value
    return hashlib.sha256(('legacy:' + value).encode()).hexdigest()[:32]


def render(item, root, original, files):
    from worksheet import clean, local_image
    assets = set()

    def image(src, folder, batch):
        decoded = unquote(src)
        if not (re.fullmatch(r'/api/uploads/[a-f0-9]{32}/files/(?:figure|crop)-[\w.-]+\.(?:png|jpe?g|webp)', decoded)
                or re.fullmatch(r'/?[\w-]+题目图/[\w.-]+\.(?:png|jpe?g|webp)', decoded)
                or decoded == 'YW2图形答案.svg'):
            raise ValueError('仅可同步同批次的题图裁剪，禁止原卷及外部图片')
        encoded = local_image(src, folder, batch)
        if encoded.startswith('data:image/svg+xml;'):
            return encoded
        prefix, content = encoded.split(',', 1)
        filename = hashlib.sha256(base64.b64decode(content)).hexdigest()+'.'+prefix.split('/')[1].split(';')[0]
        files[filename] = content
        assets.add(filename)
        return f"/api/uploads/{item['batch_id']}/files/{filename}"

    for key in ('stem_html', 'figure_html', 'answer_html', 'analysis_html'):
        # Restore only the SVG validated by the existing worksheet sanitizer.
        value = clean(item[key], root, original, image_loader=image)
        item[key] = re.sub(r'<img src="data:image/svg\+xml;base64,([a-zA-Z0-9+/=]+)" class="figure">',
                           lambda m: base64.b64decode(m[1]).decode(), value)
    item['assets'] = sorted(assets)


def snapshot(db, uid):
    batch = dict(db.execute('SELECT id,title,source,created_at,is_exam FROM batches WHERE id=?',(uid,)).fetchone())
    batch['id'] = batch_id(uid)
    deleted = bool(db.execute('SELECT 1 FROM upload_deletions WHERE upload_id=?',(uid,)).fetchone())
    revision = db.execute('SELECT revision FROM cloud_outbox WHERE batch=?',(uid,)).fetchone()[0]
    source = db.execute('SELECT source FROM cloud_settings').fetchone()[0]
    data = dict(format=1, source=source, batch=batch, deleted=deleted, revision=revision,
                questions=[], tags=[], files={})
    if not deleted:
        data['tags'] = [list(r) for r in db.execute("""SELECT id,parent_id,name,active FROM tags
            WHERE parent_id IS NULL OR id IN (SELECT t.tag_id FROM question_tags t
              JOIN questions q ON q.id=t.question_id WHERE q.batch_id=? AND q.status='已入库')
            ORDER BY parent_id IS NOT NULL,id""",(uid,))]
        for row in db.execute("""SELECT q.id,q.number,q.source,q.topic,q.difficulty,q.stem_html,q.figure_html,
            q.answer_html,q.analysis_html,q.status,q.version,n.data_json FROM questions q
            LEFT JOIN question_numbering n ON n.question_id=q.id
            WHERE q.batch_id=? AND q.status='已入库' ORDER BY q.number""",(uid,)):
            q = dict(row)
            q['batch_id'] = batch['id']
            metadata = json.loads(q.pop('data_json') or '{}')
            q['numbering'] = {k:metadata[k] for k in NUMBERING_FIELDS if k in metadata}
            q['tags'] = [list(r) for r in db.execute(
                'SELECT tag_id,is_primary FROM question_tags WHERE question_id=? ORDER BY tag_id',(q['id'],))]
            data['questions'].append(q)
    return data


def packet(data, uid, root):
    from cloud_receive import encode
    for item in data['questions']:
        render(item, root, uid, data['files'])
    return encode(data)


def process_one(path, send, *, root=None, batch=None):
    from server import database
    with database(path) as db:
        db.execute('BEGIN')
        if not enabled(db):
            return False
        if batch is None:
            job = db.execute("""SELECT batch,revision FROM cloud_outbox
                 WHERE revision>sent AND due<=? ORDER BY due,batch LIMIT 1""",(int(time.time()),)).fetchone()
        else:
            # Manual retry skips the delay but never replays an acknowledged revision.
            job = db.execute("""SELECT batch,revision FROM cloud_outbox
                 WHERE revision>sent AND batch=?""", (batch,)).fetchone()
        if not job:
            return False
        uid, revision = job
    try:
        with database(path) as db:
            db.execute('BEGIN')
            data = snapshot(db, uid)
            if data['revision'] != revision:
                return True
        payload, digest = packet(data, uid, root or path.parent.parent)
        ack = send(payload)
        if ack != dict(batch=data['batch']['id'], revision=revision, count=len(data['questions']), digest=digest):
            raise ValueError('云端回执与本地批次不一致')
    except Exception as exc:
        logging.warning('云端同步失败 %s: %s', uid, type(exc).__name__)
        error = str(exc)[:180] if isinstance(exc, ValueError) else '连接或云端写入失败，请在运维工具中检查连接'
        with database(path) as db:
            db.execute("""UPDATE cloud_outbox SET error=?,attempts=attempts+1,
                due=?+MIN(1800,30*(1<<MIN(attempts,6)))
                WHERE batch=? AND revision=? AND sent<revision""", (error,int(time.time()),uid,revision))
    else:
        with database(path) as db:
            db.execute("""UPDATE cloud_outbox SET sent=?,digest=?,count=?,synced_at=?,error='',attempts=0,due=0
                WHERE batch=? AND revision=?""", (revision,digest,ack['count'],int(time.time()),uid,revision))
    return True


def start(path):
    from server import database
    with database(path) as db:
        if not enabled(db):
            return None
    project = str(Path(__file__).resolve().parent.parent)
    if project not in sys.path:
        sys.path.insert(0, project)
    from deployment.publish import send
    stop = threading.Event()

    def worker():
        while not stop.is_set():
            try:
                if process_one(path, send):
                    continue
            except Exception:
                logging.exception('题库同步异常，稍后再试')
            stop.wait(5)

    threading.Thread(target=worker, name='teacher-sync', daemon=True).start()
    return stop

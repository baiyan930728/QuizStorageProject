"""One ordered worksheet per account. Store references, never copies of question bodies."""
import html
import re
import threading

render_slots = threading.BoundedSemaphore(2)
FIELDS = ('studentLines', 'teacherLines')


class Conflict(ValueError):
    pass


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS question_baskets(
            owner TEXT PRIMARY KEY REFERENCES users(username) ON DELETE CASCADE,
            title TEXT NOT NULL DEFAULT '数学专项练习',
            teacher INTEGER NOT NULL DEFAULT 0, show_source INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS question_basket_items(
            owner TEXT NOT NULL REFERENCES question_baskets(owner) ON DELETE CASCADE,
            question_id TEXT NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL, student_lines INTEGER NOT NULL, teacher_lines INTEGER NOT NULL,
            PRIMARY KEY(owner,question_id), UNIQUE(owner,ordinal));
    """)


def read(db, owner, *, full=False):
    settings = db.execute('SELECT * FROM question_baskets WHERE owner=?', (owner,)).fetchone()
    state = dict(title='数学专项练习', teacher=False, showSource=False, revision=0, items=[])
    if not settings:
        return state
    state.update(title=settings['title'], teacher=bool(settings['teacher']),
                 showSource=bool(settings['show_source']), revision=settings['revision'])
    columns = 'q.id,q.source,q.stem_html,i.student_lines,i.teacher_lines'
    if full:
        columns += ',q.batch_id,q.figure_html'
        if state['teacher']:
            columns += ',q.answer_html,q.analysis_html'
    for row in db.execute(f"""SELECT {columns} FROM question_basket_items i
            JOIN questions q ON q.id=i.question_id
            WHERE i.owner=? AND q.status='已入库'
            AND NOT EXISTS (SELECT 1 FROM upload_deletions d WHERE d.upload_id=q.batch_id)
            ORDER BY i.ordinal""", (owner,)):
        item = dict(id=row['id'], source=row['source'], studentLines=row['student_lines'],
                    teacherLines=row['teacher_lines'])
        if full:
            item.update(dict(row))
        else:
            item['excerpt'] = ' '.join(html.unescape(re.sub('<[^>]*>', '', row['stem_html'])).split())[:90]
        state['items'].append(item)
    return state


def check_revision(state, body):
    if not isinstance(body, dict) or type(body.get('revision')) is not int:
        raise ValueError('缺少题目篮版本')
    if state['revision'] != body['revision']:
        raise Conflict('题目篮已在其他窗口更新，请刷新后再试')


def save(db, owner, body):
    db.execute('BEGIN IMMEDIATE')
    prior = db.execute('SELECT revision FROM question_baskets WHERE owner=?', (owner,)).fetchone()
    check_revision({'revision': prior[0] if prior else 0}, body)
    title, items = body.get('title'), body.get('items')
    if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 100 or
            re.search(r'[<>:"/\\|?*\x00-\x1f]', title) or title.strip().endswith('.') or
            re.match(r'^(?:CON|PRN|AUX|NUL|COM\d|LPT\d)(?:\.|$)', title.strip(), re.I)):
        raise ValueError('请输入可用作文件名的资料名称，限 1 至 100 字')
    if any(type(body.get(k)) is not bool for k in ('teacher', 'showSource')):
        raise ValueError('版本或题目来源选项无效')
    if not isinstance(items, list) or len(items) > 200:
        raise ValueError('每份资料最多 200 题')
    rows, seen = [], set()
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or item['id'] in seen:
            raise ValueError('题目无效或重复')
        if any(type(item.get(k)) is not int or not 0 <= item[k] <= 30 for k in FIELDS):
            raise ValueError('题后留白须为 0 至 30 的整数')
        if not db.execute("""SELECT 1 FROM questions q WHERE q.id=? AND q.status='已入库'
                AND NOT EXISTS (SELECT 1 FROM upload_deletions d WHERE d.upload_id=q.batch_id)""",
                          (item['id'],)).fetchone():
            raise Conflict(f'第 {index} 题已删除或未入库，请刷新题库')
        seen.add(item['id'])
        rows.append((owner, item['id'], index, item['studentLines'], item['teacherLines']))
    db.execute('INSERT OR IGNORE INTO question_baskets(owner) VALUES (?)', (owner,))
    db.execute("""UPDATE question_baskets SET title=?,teacher=?,show_source=?,revision=revision+1
                  WHERE owner=?""", (title.strip(), body['teacher'], body['showSource'], owner))
    db.execute('DELETE FROM question_basket_items WHERE owner=?', (owner,))
    db.executemany('INSERT INTO question_basket_items VALUES (?,?,?,?,?)', rows)
    return read(db, owner)


def export(state, root, fmt):
    if not state['items']:
        raise ValueError('请先加入已入库的题目')
    if not render_slots.acquire(blocking=False):
        raise ValueError('正在排版其他资料，请稍后重试')
    try:
        from worksheet import prepare, preview
        questions = prepare(state, root)
        if fmt == 'preview':
            return preview(state['title'], questions)
        from worksheet_word import document
        return document(state['title'], questions)
    finally:
        render_slots.release()

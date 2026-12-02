"""Idempotent rename preserving tag IDs, assignments and administrator labels."""
import json


def migrate_combination(db):
    db.execute('CREATE TABLE IF NOT EXISTS app_migrations (name TEXT PRIMARY KEY)')
    if db.execute("SELECT 1 FROM app_migrations WHERE name='combination-category-v1'").fetchone():
        return
    old = db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name='杂题'").fetchone()
    target = db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name='组合'").fetchone()
    if old and not target:
        db.execute("UPDATE tags SET name='组合' WHERE id=?", (old[0],))
    elif old and target:
        for child in db.execute('SELECT id,name FROM tags WHERE parent_id=?', (old[0],)).fetchall():
            existing = db.execute('SELECT id FROM tags WHERE parent_id=? AND name=?', (target[0], child[1])).fetchone()
            if existing:
                db.execute('INSERT OR IGNORE INTO question_tags SELECT question_id,?,is_primary FROM question_tags WHERE tag_id=?', (existing[0], child[0]))
                db.execute('DELETE FROM question_tags WHERE tag_id=?', (child[0],))
                db.execute('DELETE FROM tags WHERE id=?', (child[0],))
            else:
                db.execute('UPDATE tags SET parent_id=? WHERE id=?', (target[0], child[0]))
        for row in db.execute('SELECT question_id,is_primary FROM question_tags WHERE tag_id=?', (old[0],)).fetchall():
            db.execute('DELETE FROM question_tags WHERE question_id=? AND tag_id=?', (row[0], old[0]))
            db.execute('INSERT OR IGNORE INTO question_tags VALUES (?,?,?)', (row[0], target[0], row[1]))
        db.execute('DELETE FROM tags WHERE id=?', (old[0],))
    db.execute("UPDATE questions SET topic='组合'||substr(topic,3) WHERE topic='杂题' OR topic LIKE '杂题 ·%'")
    def rename(data):
        if not isinstance(data, dict):
            return
        if isinstance(data.get('topic'), str) and data['topic'].split('·')[0].strip() == '杂题':
            data['topic'] = '组合' + data['topic'][2:]
        for key in ('aiSuggestion', 'codexSuggestion'):
            rename(data.get(key))
    for row in db.execute("SELECT id,data_json FROM drafts WHERE data_json LIKE '%杂题%'").fetchall():
        data = json.loads(row[1])
        rename(data)
        db.execute('UPDATE drafts SET data_json=? WHERE id=?', (json.dumps(data, ensure_ascii=False), row[0]))
    db.execute("INSERT INTO app_migrations VALUES ('combination-category-v1')")

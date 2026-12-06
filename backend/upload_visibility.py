"""Upload tombstones retain original records, questions, history and files."""
from urllib.parse import unquote


def deleted(db, upload_id):
    return db.execute('SELECT 1 FROM upload_deletions WHERE upload_id=?', (upload_id,)).fetchone() is not None


def hidden_resource(db, path):
    parts = path.split('/')
    if len(parts) < 4 or parts[1] != 'api':
        return False
    kind, value = parts[2], unquote(parts[3])
    if kind == 'uploads':
        return deleted(db, value)
    if kind in ('drafts', 'questions'):
        table, column = ('drafts', 'upload_id') if kind == 'drafts' else ('questions', 'batch_id')
        row = db.execute(f'SELECT {column} FROM {table} WHERE id=?', (value,)).fetchone()
        return bool(row and deleted(db, row[0]))
    return False

"""Persist processing intervals, excluding queue time and manual retry gaps."""
from datetime import datetime, timezone


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS codex_job_timing (
        upload_id TEXT PRIMARY KEY REFERENCES uploads(id), started_at TEXT,
        finished_at TEXT, elapsed_seconds REAL NOT NULL DEFAULT 0,
        segment_started_at TEXT, estimated INTEGER NOT NULL DEFAULT 0)''')


def difference(end, start):
    try:
        a, b = datetime.fromisoformat(end), datetime.fromisoformat(start)
        return max(0, (a-b).total_seconds())
    except (TypeError, ValueError):
        return 0


def reset(db, uid):
    db.execute('''INSERT INTO codex_job_timing(upload_id) VALUES (?)
        ON CONFLICT(upload_id) DO UPDATE SET started_at=NULL,finished_at=NULL,
        elapsed_seconds=0,segment_started_at=NULL,estimated=0''', (uid,))


def begin(db, uid, stamp):
    db.execute('INSERT OR IGNORE INTO codex_job_timing(upload_id) VALUES (?)', (uid,))
    db.execute('''UPDATE codex_job_timing SET started_at=COALESCE(started_at,?),
        finished_at=NULL,segment_started_at=? WHERE upload_id=?''', (stamp,stamp,uid))


def end(db, uid, stamp, finished=True):
    row=db.execute('SELECT segment_started_at FROM codex_job_timing WHERE upload_id=?',(uid,)).fetchone()
    if not row or not row[0]:
        return
    db.execute('''UPDATE codex_job_timing SET elapsed_seconds=elapsed_seconds+?,
        segment_started_at=NULL,finished_at=? WHERE upload_id=?''',
        (difference(stamp,row[0]),stamp if finished else None,uid))


def recover(db, stamp):
    # A hard crash has no exact stop timestamp. Use the last durable progress and
    # explicitly label that estimate, rather than billing the offline interval.
    for row in db.execute('''SELECT t.upload_id,j.updated_at FROM codex_job_timing t
            JOIN codex_jobs j ON j.upload_id=t.upload_id WHERE t.segment_started_at IS NOT NULL''').fetchall():
        end(db,row[0],min(row[1],stamp),finished=False)
        db.execute('UPDATE codex_job_timing SET estimated=1 WHERE upload_id=?',(row[0],))


def record(row, stamp=None):
    if row is None:
        return None
    stamp=stamp or datetime.now(timezone.utc).isoformat()
    d=dict(row)
    elapsed=d['elapsed_seconds']+difference(stamp,d['segment_started_at']) if d['segment_started_at'] else d['elapsed_seconds']
    return {'startedAt':d['started_at'],'finishedAt':d['finished_at'],
            'elapsedSeconds':round(elapsed,3),'running':bool(d['segment_started_at']),
            'estimated':bool(d['estimated'])}


def get(db, uid):
    return record(db.execute('SELECT * FROM codex_job_timing WHERE upload_id=?',(uid,)).fetchone())


def all_records(db):
    stamp=datetime.now(timezone.utc).isoformat()
    return {row['upload_id']:record(row,stamp) for row in db.execute('SELECT * FROM codex_job_timing')}

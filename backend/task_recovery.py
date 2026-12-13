"""A service restart never authorizes new model calls for old queue entries."""
import json

STAGE = '服务中断，等待手动继续'


def pause_interrupted(db, stamp):
    from job_timing import recover
    recover(db, stamp)
    jobs = db.execute("SELECT upload_id FROM codex_jobs WHERE status IN ('running','queued')").fetchall()
    for job in jobs:
        for row in db.execute("SELECT id,data_json FROM drafts WHERE upload_id=? AND status!='已入库'", (job[0],)).fetchall():
            try:
                data = json.loads(row['data_json'])
                if data.get('reviewed') or (data.get('answerHtml') and data.get('analysisHtml')):
                    continue
                data['codexStatus'] = STAGE
            except (ValueError, TypeError, AttributeError):
                continue  # A malformed draft must not prevent queue recovery.
            db.execute('UPDATE drafts SET data_json=? WHERE id=?', (json.dumps(data, ensure_ascii=False), row['id']))
    db.execute("""UPDATE codex_jobs SET status='partial',stage=?,
        error=CASE WHEN error='' THEN '服务已重启；已保存结果和缓存保留，请手动点击继续处理。'
        ELSE error || '；服务已重启，等待手动继续' END,updated_at=?
        WHERE status IN ('running','queued')""", (STAGE,stamp))
    return len(jobs)

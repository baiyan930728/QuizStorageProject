"""One-time, idempotent correction of known imported question tags."""
from __future__ import annotations

import json
from pathlib import Path

from server import DEFAULT_DB, assign_tags, database, now, row_record


CORRECTIONS = {
    "3bc9381af9d1c89c154bdd3b3ddeb64f-003": ("几何", ("三角形边长",), None),
    "3bc9381af9d1c89c154bdd3b3ddeb64f-006": ("数论", ("数字性质",), None),
    "3bc9381af9d1c89c154bdd3b3ddeb64f-008": ("应用题", ("量率对应",), None),
    "YW-2-8": ("应用题", ("工程问题", "工作量"), "应用题 · 工程问题"),
}


def backfill(db_path: Path = DEFAULT_DB) -> int:
    changed = 0
    with database(db_path) as db:
        for qid, (primary_name, secondary_names, corrected_topic) in CORRECTIONS.items():
            question = db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            if not question:
                continue
            parent = db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name=?", (primary_name,)).fetchone()
            if not parent:
                raise ValueError(f"缺少一级标签：{primary_name}")
            stamp = now()
            ids = []
            for name in secondary_names:
                db.execute("INSERT OR IGNORE INTO tags(parent_id,name,created_at) VALUES (?,?,?)", (parent[0], name, stamp))
                ids.append(db.execute("SELECT id FROM tags WHERE parent_id=? AND name=?", (parent[0], name)).fetchone()[0])
            current = {(row["tag_id"], row["is_primary"]) for row in db.execute(
                "SELECT tag_id,is_primary FROM question_tags WHERE question_id=?", (qid,))}
            wanted = {(parent[0], 1)} | {(tag_id, 0) for tag_id in ids}
            if current == wanted and (not corrected_topic or question["topic"] == corrected_topic):
                continue
            assign_tags(db, qid, parent[0], ids)
            db.execute("UPDATE questions SET topic=?,version=version+1,updated_at=? WHERE id=?",
                       (corrected_topic or question["topic"], stamp, qid))
            updated = row_record(db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
            updated["tags"] = [dict(row) for row in db.execute(
                "SELECT tag_id,is_primary FROM question_tags WHERE question_id=?", (qid,))]
            db.execute("INSERT INTO revisions(question_id,version,actor,action,snapshot_json,created_at) VALUES (?,?,?,?,?,?)",
                       (qid, updated["version"], "migration", "tags", json.dumps(updated, ensure_ascii=False), stamp))
            changed += 1
    return changed


if __name__ == "__main__":
    print(f"已校正 {backfill()} 道题的标签")

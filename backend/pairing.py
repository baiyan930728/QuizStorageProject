"""Conservative question/answer draft pairing by unique printed question number."""
from __future__ import annotations

import shutil
from pathlib import Path


def prepare_drafts(question_drafts: list[dict], answer_drafts: list[dict],
                   folder: Path, upload_id: str, mode: str) -> list[dict]:
    answers_by_number: dict[int, list[dict]] = {}
    for answer in answer_drafts:
        answers_by_number.setdefault(answer["number"], []).append(answer)
    drafts = question_drafts if question_drafts else answer_drafts
    for draft in drafts:
        draft["mode"] = mode
        draft["answerReference"] = ""
        draft["answerPageImage"] = ""
        draft["answerMatchStatus"] = "无答案卷" if mode == "question_only" else "未配对"
        draft["handwrittenMethod"] = ""
        if mode == "answer_only":
            # Answer-sheet OCR must not silently become an authoritative stem.
            draft["stemHtml"] = ""
            draft["warnings"].append("仅有答案卷：请对照原件补全题干后再入库")
            matches = [draft]
        else:
            matches = answers_by_number.get(draft["number"], [])
        if mode != "question_only":
            if mode == "answer_only" or (len(matches) == 1 and sum(q["number"] == draft["number"] for q in drafts) == 1):
                answer = matches[0]
                draft["answerReference"] = answer.get("rawText", "")
                draft["answerMatchStatus"] = "按题号配对" if mode == "paired" else "仅答案卷"
                image_name = answer.get("image", "")
                if image_name:
                    source = folder / "answer" / image_name
                    target_name = "answer-" + image_name
                    if source.is_file():
                        if not (folder / target_name).exists():
                            shutil.copyfile(source, folder / target_name)
                        draft["answerPageImage"] = f"/api/uploads/{upload_id}/files/{target_name}"
            else:
                draft["warnings"].append("答案题号缺失或重复，请人工配对；未自动融合")
    if mode == "paired":
        question_numbers = {draft["number"] for draft in drafts}
        unmatched = [answer["number"] for answer in answer_drafts if answer["number"] not in question_numbers]
        if unmatched:
            for draft in drafts:
                draft["warnings"].append("答案卷有未匹配题号：" + "、".join(map(str, unmatched[:20])))
    return drafts

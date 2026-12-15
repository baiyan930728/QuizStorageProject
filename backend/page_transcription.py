"""Image-first, page-level question segmentation for mathematical PDFs."""
from __future__ import annotations

import html
from contextlib import nullcontext
import json
import re
import shutil
import subprocess
import time

import number_bars
import page_cache
import inline_handwriting
from model_queue import QuotaExhausted, PAUSED, quota_error, mark
import codex_cli
from task_pool import completed_tasks, worker_count, terminate_process
from datetime import datetime, timezone
from pathlib import Path

from codex_assist import safe_markup
from paper_structure import PaperLayout, paper_key, identity_fields, finalize, section_key, unnumbered_fields
from watermarks import clean_text, RULE as WATERMARK_RULE

SCHEMA = Path(__file__).with_name("page_transcription_schema.json")


def _box(values, required: bool) -> list[float]:
    if not isinstance(values, list) or len(values) not in ((4,) if required else (0, 4)):
        raise ValueError("题目位置不是四个比例坐标")
    if not values:
        return []
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or v > 1 for v in values):
        raise ValueError("题目位置超出页面")
    if values[2] <= values[0] or values[3] <= values[1]:
        raise ValueError("题目位置范围无效")
    return [float(v) for v in values]


def prompt(page: int, ocr: str) -> str:
    return (
        "你正在逐页录入小学奥数试卷。附件只有一张题目卷页面；以图像为准，OCR 只是辅助，私有公式字形可能全错。"
        "请找出该页每一道独立题目，按试卷印刷的主问题号分别输出，不得合并相邻两题，不得把页眉、页码、章节标题、满分说明当题目。"
        "若页首在第一个新题号之前承接上一页的未完题，把这段内容录入 continuationHtml，并给 continuationBox；不把它误作新题。没有续题时两项分别给空字符串与空数组。"
        "续题还必须检查配图：continuationBox 包含本页续题文字及完整配图，continuationFigureBox 仅框续题配图（含全部顶点编号、点名、箭头、单位和图注），没有配图给空数组。"
        "即使本页续题只有图片没有文字，也必须返回 continuationBox 和 continuationFigureBox，continuationHtml 可为空。不得把续题图丢弃或归给下一题。"
        "计算题每个独立阿拉伯数字编号是一题；括号小题（1）（2）若属于同一个主问题号，则保留在该题内。"
        "必须区分章节、主问题和独立计算小题：section填写最近可见的章节标题（不含分值说明），承接未见标题时留空。"
        "例如一、填空题1至15后，二、计算题（1）至（8）是八道独立计算题：number取原括号数字，subNumber同该数字，parentNumber=0。"
        "独立计算（5）即使位于下一页页首也必须输出为新题，不能并入计算（4）；不要为了编号连续自行改号。"
        "普通主问题parentNumber=0、subNumber=0；同一主问题下相关的（1）（2）保留在主问题内，不拆开。"
        "只有同一道题的未完文字或图形才作为continuation；continuationSection与continuationNumber填写可确认的原题章节及题号，无法确认填空字符串和0。"
        "数位题照录原有的方框和上横线。若原卷有横线，用 <mover><mrow>全部数位</mrow><mo>‾</mo></mover>，未知数位用 <mtext>□</mtext>。"
        "每题完整重录题干与公式；方程、分数、比例、代数式、几何符号使用 MathML，文字使用简单 HTML。"
        "题干不能出现方框乱码。若看不清，按原图可辨部分录入并把疑点写在 notes，confidence=low，绝不补造。"
        "给每题一个对应原页图像的比例坐标 box=[左,上,右,下]，0 到 1，包含题号与完整题干但不包含邻题。"
        "若题目包含几何或表格图，另外给 figureBox=[左,上,右,下]，只框题图、不框题干；否则 figureBox=[]。"
        "所有题号必须与图片可见的编号一致，按从上到下、同一行从左到右排列。页面页码为 " + str(page) + "。"
        + WATERMARK_RULE +
        "下面是 OCR 原始文本，仅供定位，不能照抄乱码：\n" + clean_text(ocr)[:18000]
    )


def transcribe(page_image: Path, ocr: str, page: int, work_folder: Path, process_callback=None, *, content_mode=False, handwritten=False) -> list[dict]:
    work_folder = work_folder.resolve()
    result_file = work_folder / f"page-transcription-{page:03}.json"
    started = time.monotonic()
    from content_intake import prompt as content_prompt, parse as content_parse
    parser = content_parse if content_mode else parse_page
    request_prompt = content_prompt(page, ocr) if content_mode else prompt(page, ocr)
    schema = SCHEMA
    if handwritten:
        schema = inline_handwriting.SCHEMA
        parser = inline_handwriting.parse
        request_prompt = inline_handwriting.PAGE_RULE + request_prompt
    cache_file = work_folder / f"page-transcription-{page:03}.cache.json"
    key = page_cache.fingerprint(page_image, request_prompt, schema)
    data = page_cache.load(cache_file, key)
    cache_hit = data is not None
    if cache_hit:
        try:
            parser(data)
        except (ValueError, TypeError, AttributeError):
            data, cache_hit = None, False
    if not cache_hit:
        codex = codex_cli.require()
        result_file.unlink(missing_ok=True)
        command = [codex, "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                   "-c", 'model_reasoning_effort="high"', "--sandbox", "read-only", "--skip-git-repo-check",
                   "-C", str(work_folder), "--output-schema", str(schema), "--output-last-message", str(result_file),
                   "--image", str(page_image.resolve()), "-"]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        mark("launch")
        process = codex_cli.popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace", cwd=work_folder, creationflags=flags)
        if process_callback:
            process_callback(process)
        try:
            mark("cli")
            log, _ = process.communicate(request_prompt, timeout=900)
            mark("validate")
        except subprocess.TimeoutExpired:
            terminate_process(process)
            process.communicate()
            raise RuntimeError("逐页识别超时（15 分钟）")
        finally:
            if process_callback:
                process_callback(None)
        if process.returncode or not result_file.is_file():
            if quota_error(log):
                raise QuotaExhausted(PAUSED)
            raise RuntimeError("逐页切题失败：" + re.sub(r"\s+", " ", log[-600:])[:300])
        data = json.loads(result_file.read_text(encoding="utf-8"))
    if cache_hit:
        mark("cache")
    output = parser(data)
    page_cache.save(cache_file, key, data)
    if cache_hit:
        result_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (work_folder / f"page-transcription-{page:03}.metrics.json").write_text(
        json.dumps({"durationSeconds": round(time.monotonic() - started, 3), "cacheHit": cache_hit,
                    "reasoningEffort": "high", "questionCount": len(output)}), encoding="utf-8")
    return output


def parse_page(data) -> list[dict]:
    if not isinstance(data, dict):
        raise ValueError("逐页结果不是对象")
    questions = data.get("questions")
    continuation = clean_text(safe_markup(data.get("continuationHtml", "")))
    continuation_box = _box(data.get("continuationBox", []), False)
    continuation_figure = _box(data.get("continuationFigureBox", []), False)
    if not isinstance(questions, list) or not questions and not (continuation or continuation_figure):
        raise ValueError("这一页未识别出题目")
    output, seen = [], set()
    if continuation or continuation_figure:
        if not continuation_box:
            raise ValueError("跨页续题缺少原页位置")
        if (not isinstance(data.get('continuationSection',''),str)
                or len(data.get('continuationSection',''))>100
                or type(data.get('continuationNumber',0)) is not int
                or not 0<=data.get('continuationNumber',0)<=999):
            raise ValueError('跨页续题编号无效')
        output.append({"number": 0, "stemHtml": continuation, "box": continuation_box,
                       "figureBox": continuation_figure, "notes": "承接上一页", "confidence": "medium",
                       "section": str(data.get('continuationSection',''))[:100],
                       "continuationNumber": data.get('continuationNumber',0)})
    for question in questions:
        number = question.get("number")
        if type(number) is not int or number < 0 or number > 999:
            raise ValueError("逐页题号重复或无效")
        for field in ('parentNumber','subNumber'):
            value=question.get(field,0)
            if type(value) is not int or not 0<=value<=999:
                raise ValueError('题目编号层级无效')
        if not isinstance(question.get('section',''),str) or len(question.get('section',''))>100:
            raise ValueError('章节标题无效')
        if question.get("confidence") not in ("high", "medium", "low"):
            raise ValueError("逐页置信标记无效")
        stem = clean_text(safe_markup(question.get("stemHtml", "")))
        if number:
            stem = re.sub(r"^<p>\s*(?:第\s*)?" + str(number) + r"\s*[、.．)）]\s*", "<p>", stem)
        if len(stem) < 6:
            raise ValueError("题干过短，需人工核对")
        box = _box(question.get('box'), True)
        if number == 0:
            if question.get('parentNumber', 0) or question.get('subNumber', 0):
                raise ValueError('无印刷题号的独立题目不能带有未确认的子题编号')
            question = {**question, **unnumbered_fields({'stemHtml': stem, 'box': box})}
        key = paper_key(question)
        if key in seen:
            raise ValueError('逐页题号重复或无效')
        seen.add(key)
        output.append({"number": number, "stemHtml": stem, "box": box,
                       "figureBox": _box(question.get("figureBox"), False),
                       "notes": str(question.get("notes", ""))[:500], "confidence": question["confidence"],
                       **identity_fields(question)})
    return output


def join_continuation_html(first: str, continuation: str) -> str:
    """Avoid inserting a paragraph break into a sentence split by a page."""
    if first.rstrip().endswith('</p>') and continuation.lstrip().startswith('<p>') and not re.search(r'[。！？；：]\s*</p>\s*$', first):
        return first.rstrip()[:-4] + continuation.lstrip()[3:]
    return first + continuation


def attach_continuation_figure(previous: dict, item: dict, folder: Path, image: Path,
                               page_number: int, page_count: int, upload_id: str, ordinal: int):
    if not item.get('figureBox'):
        return
    name = f'figure-{ordinal:03}-continuation-{page_number:03}.png'
    target = folder / name
    if not _render_pdf_crop(folder / 'original.pdf', page_number, page_count, item['figureBox'], target):
        _crop(image, item['figureBox'], target, padding=5)
    clean_top_fragment(target)
    previous.setdefault('figureSources', []).append({'page': page_number, 'box': item['figureBox']})
    existing = previous.get('figureCropImage')
    if existing:
        _append_crop(folder / Path(existing).name, target)
    else:
        url = f'/api/uploads/{upload_id}/files/{name}'
        previous['figureCropImage'] = url
        previous['figureHtml'] = f'<img src="{url}" alt="第{previous["number"]}题原卷题图，含续页图形标注">'
    previous['warnings'] = [warning for warning in previous.get('warnings', []) if '本页未见本题所指' not in warning]
    if '本页未见本题所指' in previous.get('transcriptionNotes', ''):
        previous['transcriptionNotes'] = f'跨页题已拼接，并从第 {page_number} 页补全题图。'


def _crop(page_image: Path, box: list[float], target: Path, padding: int = 8) -> None:
    from PIL import Image

    with Image.open(page_image) as image:
        left = max(0, round(box[0] * image.width) - padding)
        top = max(0, round(box[1] * image.height) - padding)
        right = min(image.width, round(box[2] * image.width) + padding)
        bottom = min(image.height, round(box[3] * image.height) + padding)
        image.crop((left, top, right, bottom)).save(target)


def _append_crop(first: Path, continuation: Path) -> None:
    """Keep both pages visible to the answer model when a question crosses pages."""
    from PIL import Image

    with Image.open(first) as top_image, Image.open(continuation) as bottom_image:
        top = top_image.convert("RGB")
        bottom = bottom_image.convert("RGB")
        width = max(top.width, bottom.width)
        joined = Image.new("RGB", (width, top.height + bottom.height + 24), "white")
        joined.paste(top, (0, 0))
        joined.paste(bottom, (0, top.height + 24))
        joined.save(first)


def clean_top_fragment(path: Path) -> bool:
    """Trim a clipped line of text above a clear whitespace gap, preserving labels."""
    from PIL import Image

    with Image.open(path) as original:
        image = original.convert("RGB")
    gray = image.convert("L")
    width, height = image.size
    scan = min(40, height // 4)
    if scan < 12:
        return False
    dark = [sum(value < 175 for value in gray.crop((0, y, width, y + 1)).getdata())
            for y in range(scan)]
    if max(dark[:3]) < max(3, width // 100):
        return False
    top_ink = [x for y in range(min(4, scan)) for x in range(width) if gray.getpixel((x, y)) < 175]
    if not top_ink or max(top_ink) - min(top_ink) > width * .45:
        return False
    for start in range(2, scan - 4):
        if all(count <= 1 for count in dark[start:start + 5]):
            end = start + 5
            while end < scan and dark[end] <= 1:
                end += 1
            if end - start >= 8 and end < scan and max(dark[end:]) > 1:
                image.crop((0, max(1, end - 6), width, height)).save(path)
                return True
    return False


def _render_pdf_crop(pdf: Path, page_number: int, page_count: int,
                     box: list[float], target: Path, scale: float = 3) -> bool:
    """Keep vector text and handwritten strokes sharp when the PDF page aligns."""
    if not pdf.is_file():
        return False
    import pymupdf

    with pymupdf.open(pdf) as document:
        if not 1 <= page_number <= page_count:
            return False
        if document.page_count == page_count:
            page = document[page_number - 1]
            rect = page.rect
        elif document.page_count * 2 == page_count:
            page = document[(page_number - 1) // 2]
            full = page.rect
            if full.width <= full.height * 1.2:
                return False
            left = full.x0 + ((page_number - 1) % 2) * full.width / 2
            rect = pymupdf.Rect(left, full.y0, left + full.width / 2, full.y1)
        else:
            return False
        pad = 4
        clip = pymupdf.Rect(max(rect.x0, rect.x0 + box[0] * rect.width - pad),
                            max(rect.y0, rect.y0 + box[1] * rect.height - pad),
                            min(rect.x1, rect.x0 + box[2] * rect.width + pad),
                            min(rect.y1, rect.y0 + box[3] * rect.height + pad))
        page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False).save(target)
    return True


def rebuild_upload(db_path: Path, upload_id: str, progress=None, process_callback=None, stop_event=None, on_ready=None, call_gate=None, reference_index=None) -> int:
    """Replace untouched heuristic drafts with page transcriptions, keeping a backup."""
    from server import ROOT, database, now, source_from_filename

    folder = ROOT / "data" / "uploads" / upload_id
    pages = sorted(folder.glob("page-*.png"))
    answer_pages = sorted((folder / "answer").glob("page-*.png"))
    aligned_answers = len(answer_pages) == len(pages) and bool(pages)
    if aligned_answers:
        for answer_page in answer_pages:
            target = folder / ("answer-" + answer_page.name)
            if not target.is_file():
                shutil.copyfile(answer_page, target)
    if not pages:
        return 0  # DOCX can have no rendered page; retain existing text drafts.
    with database(db_path) as db:
        upload = db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
        old_rows = db.execute("SELECT * FROM drafts WHERE upload_id=? ORDER BY ordinal", (upload_id,)).fetchall()
    content_mode = upload["mode"] == "content_only"
    handwritten = upload["mode"] == inline_handwriting.MODE
    if upload["file_ext"] == ".docx":
        return 0  # An extracted embedded picture is not the whole Word page.
    if any(r["status"] == "已入库" or json.loads(r["data_json"]).get("reviewed") for r in old_rows):
        raise ValueError("已有题目确认或入库，不能自动重切本批；请先人工处理")
    old_data = [json.loads(r["data_json"]) for r in old_rows]
    if old_data and all(d.get("transcriptionVersion") == 1 for d in old_data):
        from labelled_figures import repair_upload
        if not content_mode:
            repair_upload(db_path, upload_id)
        return len(old_data)
    references = {d["number"]: d for d in old_data if d.get("answerMatchStatus") == "按题号配对"
                  and sum(x['number']==d['number'] for x in old_data)==1}
    new_data, seen = [], set()
    try:
        layout = PaperLayout(folder/'original.pdf',len(pages))
    except (OSError, RuntimeError, ValueError):
        layout = PaperLayout(folder/'no-layout.pdf',len(pages))
    current_section = ''
    work = folder / "codex-work"
    work.mkdir(exist_ok=True)
    def recognize(item):
        page_number, image = item
        ocr = "\n".join(d.get("rawText", "") for d in old_data if d.get("page") == page_number)
        with call_gate.call("page", work, page_number) if call_gate is not None else nullcontext():
            if handwritten:
                return transcribe(image, ocr, page_number, work, process_callback, handwritten=True)
            if content_mode:
                return transcribe(image, ocr, page_number, work, process_callback, content_mode=True)
            return transcribe(image, ocr, page_number, work, process_callback)

    def assemble_page(page_number, image, questions):
        nonlocal current_section
        expanded = []
        for item in questions:
            if handwritten and item.get("handwritingOnly"):
                if not new_data:
                    raise ValueError("首页只有手写续解，无法确认所属试题")
                previous = new_data[-1]
                target = item.get("continuationNumber")
                if ((target and target != previous.get("printedNumber", previous["number"]))
                        or (item.get("section") and section_key(item["section"]) != section_key(previous.get("section", "")))):
                    previous["warnings"].append(f"第{page_number}页手写续解归属不明，未拼接，请核对原卷")
                else:
                    previous["warnings"].append(f"第{page_number}页有手写续解，请核对归属")
                    inline_handwriting.attach(previous, item, folder, image, page_number, len(pages), upload_id, len(new_data))
                continue
            if content_mode:
                expanded.append(item)
                continue
            independent = (item['number']==0 and not item.get('unnumbered') and new_data and new_data[-1].get('subNumber')
                           and not new_data[-1].get('parentNumber') and not item.get('continuationNumber'))
            expanded.extend(layout.split_calculation_continuation(item,page_number) if independent else [layout.tag(item,page_number)])
        for item in expanded:
            item = layout.tag(item,page_number)
            current_section = item.get('section') or current_section
            item['section'] = current_section
            number = item["number"]
            if item.get('unnumbered'):
                number = len(new_data) + 1
                item = {**item, **unnumbered_fields(item, page_number), 'number': number}
            if number == 0:
                if not new_data:
                    number = 1
                    item = {**item, **unnumbered_fields(item, page_number), "number": number, "box": [0.0, 0.0, 1.0, 1.0],
                            "notes": "首页无印刷题号，暂按第1题录入；请核对原页题干与题号",
                            "confidence": "low"}
                else:
                    previous = new_data[-1]
                    target=item.get('continuationNumber',0)
                    if target and target!=previous.get('printedNumber',previous['number']):
                        raise ValueError('跨页续题目标题号与上一题不一致，未自动拼接')
                    if item.get('section') and section_key(item['section'])!=section_key(previous.get('section','')):
                        raise ValueError('跨页续题属于不同章节，未自动拼接')
                    previous["stemHtml"] = join_continuation_html(previous["stemHtml"], item["stemHtml"])
                    previous["rawText"] += "\n" + re.sub(r"<[^>]+>", "", html.unescape(item["stemHtml"]))
                    previous["warnings"].append(f"第 {page_number} 页有续题，请核对跨页拼接")
                    previous["continuationPageImage"] = f"/api/uploads/{upload_id}/files/{image.name}"
                    continuation_crop = folder / f"question-{len(new_data):03}-continuation.png"
                    if not _render_pdf_crop(folder / "original.pdf", page_number, len(pages), item["box"], continuation_crop):
                        _crop(image, item["box"], continuation_crop)
                    _append_crop(folder / Path(previous["questionCropImage"]).name, continuation_crop)
                    if handwritten:
                        inline_handwriting.attach(previous, item, folder, image, page_number, len(pages), upload_id, len(new_data))
                    attach_continuation_figure(previous, item, folder, image, page_number, len(pages), upload_id, len(new_data))
                    continue
            fields=identity_fields({**item,'printedNumber':0 if item.get('unnumbered') else number})
            if fields['paperKey'] in seen:
                raise ValueError(fields['printedLabel']+'在不同页重复，需人工确认')
            seen.add(fields['paperKey'])
            draft_id = f"{upload_id}-{len(new_data) + 1:03}"
            crop_name = f"question-{len(new_data) + 1:03}.png"
            if not _render_pdf_crop(folder / "original.pdf", page_number, len(pages), item["box"], folder / crop_name):
                _crop(image, item["box"], folder / crop_name)
            figure_html = ""
            figure_url = ""
            if item["figureBox"]:
                figure_name = f"figure-{len(new_data) + 1:03}.png"
                if not _render_pdf_crop(folder / "original.pdf", page_number, len(pages), item["figureBox"], folder / figure_name):
                    _crop(image, item["figureBox"], folder / figure_name, padding=5)
                clean_top_fragment(folder / figure_name)
                figure_url = f"/api/uploads/{upload_id}/files/{figure_name}"
                figure_html = (f'<img src="{figure_url}" '
                               f'alt="第{number}题原卷题图，待核对">')
            reference = references.get(number, {}) if not fields['subNumber'] else {}
            answer_crop_url = ""
            warnings = []
            if item.get('unnumbered') and not item.get('originalQuestionLabel'):
                warnings.append('原卷无印刷题号，按阅读顺序分配内部序号；请核对题目边界')
            if item["confidence"] != "high":
                warnings.append("逐页识别需对照原卷核对：" + item["notes"][:120])
            if figure_html:
                warnings.append("题图为原卷裁剪；请核对点名、符号和图形关系")
            if number_bars.unreadable(item["stemHtml"]):
                warnings.append(number_bars.WARNING)
            new_data.append({"number": number, "page": page_number, "mode": upload["mode"],
                             "rawText": re.sub(r"<[^>]+>", "", html.unescape(item["stemHtml"])),
                             "stemHtml": item["stemHtml"], "figureHtml": figure_html,
                             "answerHtml": "", "analysisHtml": "", "source": upload["source_label"] or source_from_filename(upload["filename"]),
                             "topic": "组合", "difficulty": "中档", "secondaryTags": [],
                             "pageImage": f"/api/uploads/{upload_id}/files/{image.name}",
                             "questionCropImage": f"/api/uploads/{upload_id}/files/{crop_name}",
                             "figureCropImage": figure_url,
                             "answerCropImage": answer_crop_url,
                             "answerReference": reference.get("answerReference", ""),
                             "answerPageImage": reference.get("answerPageImage", ""),
                             "answerMatchStatus": reference.get("answerMatchStatus", "待模型核对"),
                             "handwrittenMethod": "", "warnings": warnings,
                             "reviewed": False, "codexStatus": "待生成答案", "transcriptionNotes": item["notes"]})
            new_data[-1]["transcriptionVersion"] = 1
            new_data[-1].update(fields)
            new_data[-1]["transcriptionConfidence"] = item["confidence"]
            if handwritten:
                inline_handwriting.attach(new_data[-1], item, folder, image, page_number, len(pages), upload_id, len(new_data))
            if reference_index:
                from answer_index import attach_reference
                try:
                    attach_reference(new_data[-1], reference_index, folder, upload_id)
                except (OSError, ValueError, RuntimeError) as error:
                    new_data[-1]["warnings"].append("答案精确裁剪失败，使用整页核对：" + str(error)[:100])

    results, failures = {}, []
    next_page, emitted = 1, 0
    concurrency = worker_count("PAGE")
    if progress:
        progress(f"逐页识别题目 0/{len(pages)}（最多 {concurrency} 页并行）")
    for (page_number, image), questions, error in completed_tasks(enumerate(pages, 1), recognize, concurrency, stop_event, getattr(call_gate, "paused", None)):
        if error:
            failures.append((page_number, str(error)))
        else:
            results[page_number] = questions
        while next_page in results:
            assemble_page(next_page, pages[next_page-1], results[next_page])
            # Last question waits for the next page, including image-only continuations.
            safe_count = len(new_data) - (1 if next_page < len(pages) else 0)
            if on_ready and safe_count > emitted and next_page < len(pages) and not failures:
                try:
                    on_ready(new_data[emitted:safe_count])
                except Exception:
                    pass  # The normal second-stage path remains the fallback.
            emitted = max(emitted, safe_count)
            next_page += 1
        if progress:
            progress(f"逐页识别题目 {len(results)+len(failures)}/{len(pages)}（成功 {len(results)} 页，失败 {len(failures)} 页；完整题提前解析）")
    if stop_event is not None and stop_event.is_set():
        raise InterruptedError("逐页识别已暂停；合格页面已缓存")
    if call_gate is not None and call_gate.paused.is_set():
        raise QuotaExhausted(PAUSED)
    if failures:
        details = "；".join(f"第 {page} 页：{error}" for page, error in sorted(failures))
        raise ValueError(f"{len(failures)} 页识别失败，{len(results)} 页成功结果已保留；重试仅补失败或已失效页。" + details)
    if not new_data:
        raise ValueError("逐页识别没有得到可录入题目")
    from labelled_figures import attach_figures
    if not content_mode:
        attach_figures(new_data, folder, upload_id)
    for draft in new_data:
        if '如图' in draft['stemHtml'] and not draft['figureHtml'] and '<img' not in draft['stemHtml'] and '<table' not in draft['stemHtml']:
            draft['warnings'].append('题干引用图形，但尚未提取题图；请展开原卷核对是否跨页漏图，暂勿直接入库')
    finalize(new_data)
    backup_name = "draft-backup-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".json"
    (work / backup_name).write_text(json.dumps(old_data, ensure_ascii=False, indent=2), encoding="utf-8")
    with database(db_path) as db:
        current = db.execute("SELECT * FROM drafts WHERE upload_id=? ORDER BY ordinal", (upload_id,)).fetchall()
        if [(r["id"], r["version"], r["status"]) for r in current] != [(r["id"], r["version"], r["status"]) for r in old_rows]:
            raise ValueError("逐页识别期间草稿被编辑，未覆盖")
        db.execute("DELETE FROM drafts WHERE upload_id=?", (upload_id,))
        stamp = now()
        for ordinal, data in enumerate(new_data, 1):
            db.execute("INSERT INTO drafts VALUES (?,?,?,?,?,?,?)",
                       (f"{upload_id}-{ordinal:03}", upload_id, ordinal, 1, "待审核", json.dumps(data, ensure_ascii=False), stamp))
        db.execute("UPDATE uploads SET question_count=? WHERE id=?", (len(new_data), upload_id))
        db.execute("UPDATE codex_jobs SET total_count=?,done_count=0,updated_at=? WHERE upload_id=?", (len(new_data), stamp, upload_id))
        db.commit()
    return len(new_data)


def enrich_earlier_transcription(db_path: Path, upload_id: str) -> int:
    """Add aligned answer crops to a batch transcribed before crop support."""
    from server import ROOT, database, now, source_from_filename

    folder = ROOT / "data" / "uploads" / upload_id
    pages = sorted(folder.glob("page-*.png"))
    answer_pages = sorted((folder / "answer").glob("page-*.png"))
    if not pages or len(pages) != len(answer_pages):
        return 0
    for page in answer_pages:
        target = folder / ("answer-" + page.name)
        if not target.is_file():
            shutil.copyfile(page, target)
    records = {}
    for index in range(1, len(pages) + 1):
        path = folder / "codex-work" / f"page-transcription-{index:03}.json"
        if not path.is_file():
            return 0
        for item in json.loads(path.read_text(encoding="utf-8")).get("questions", []):
            records[(index, item["number"])] = item
    updated = 0
    with database(db_path) as db:
        upload = db.execute("SELECT filename FROM uploads WHERE id=?", (upload_id,)).fetchone()
        for row in db.execute("SELECT * FROM drafts WHERE upload_id=?", (upload_id,)).fetchall():
            if row["status"] == "已入库":
                continue
            data = json.loads(row["data_json"])
            item = records.get((data.get("page"), data.get("number")))
            if not item:
                continue
            box = _box(item.get("box"), True)
            expanded = [max(0, box[0] - .09), max(0, box[1] - .025),
                        min(1, box[2] + .09), min(1, box[3] + .13)]
            crop_name = f"answer-question-{row['ordinal']:03}.png"
            if not _render_pdf_crop(folder / "answer" / "original.pdf", data["page"], len(answer_pages), expanded, folder / crop_name):
                _crop(answer_pages[data["page"] - 1], expanded, folder / crop_name)
            question_name = f"question-{row['ordinal']:03}.png"
            _render_pdf_crop(folder / "original.pdf", data["page"], len(pages), box, folder / question_name)
            figure_box = _box(item.get("figureBox"), False)
            if figure_box:
                figure_name = f"figure-{row['ordinal']:03}.png"
                _render_pdf_crop(folder / "original.pdf", data["page"], len(pages), figure_box, folder / figure_name)
                clean_top_fragment(folder / figure_name)
            data["answerCropImage"] = f"/api/uploads/{upload_id}/files/{crop_name}"
            data["answerPageImage"] = f"/api/uploads/{upload_id}/files/answer-page-{data['page']:03}.png"
            if data.get("figureHtml"):
                match = re.search(r'src="([^"]+)"', data["figureHtml"])
                if match:
                    data["figureCropImage"] = match.group(1)
            data["source"] = source_from_filename(upload["filename"])
            data["transcriptionVersion"] = 1
            db.execute("UPDATE drafts SET data_json=?,updated_at=? WHERE id=?",
                       (json.dumps(data, ensure_ascii=False), now(), row["id"]))
            updated += 1
        db.commit()
    return updated

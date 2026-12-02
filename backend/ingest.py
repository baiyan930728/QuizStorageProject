"""Extract reviewable question drafts from PDFs, DOCX files and photographs.

Extraction is deliberately conservative: uncertain formulas and diagrams remain
attached to their original page and require a human to approve the draft.
"""
from __future__ import annotations

import html
import io
import re
import subprocess
from pathlib import Path

MAX_UPLOAD = 30 * 1024 * 1024
EXTENSIONS = {".pdf", ".docx", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
QUESTION_START = re.compile(r"^\s*(?:第\s*)?([1-9]\d{0,2})\s*(?:题\s*[.．、:：]?|[.．、)）])\s*(\S.*)$")
PAGE_NOISE = re.compile(r"^\s*(?:第\s*\d+\s*页(?:\s*共\s*\d+\s*页)?|\d+\s*/\s*\d+|[-—]\s*\d+\s*[-—])\s*$")
GEOMETRY = re.compile(r"如图|三角形|长方形|正方形|梯形|平行四边形|圆形|扇形|垂直|平行|阴影|面积|周长")
TOPICS = {
    "几何": ("三角形", "长方形", "正方形", "梯形", "圆", "面积", "周长", "阴影", "角度"),
    "行程": ("相遇", "追及", "速度", "路程", "行驶", "千米/时", "流水", "船速"),
    "数论": ("整除", "余数", "质数", "约数", "倍数", "最大公因数", "最小公倍数"),
    "计数": ("多少种", "方案数", "排列组合", "排列", "枚举", "计数"),
    "组合": ("逻辑推理", "一笔画", "统筹", "最不利", "必胜", "不变量", "染色", "操作策略"),
    "应用题": ("浓度", "工程", "利润", "平均", "甲乙", "分配", "价格", "人数"),
    "材料题": ("阅读材料", "根据表格", "统计图", "下表"),
    "计算": ("计算", "化简", "求值", "算式", "分数"),
}
SECONDARY_HINTS = {
    "多次相遇": ("多次相遇", "第二次相遇", "再次相遇"),
    "比例行程": ("速度之比", "路程之比", "比例行程"),
    "浓度问题": ("浓度", "溶液", "溶质"),
    "分数裂项": ("裂项",),
    "三角形面积": ("三角形面积",),
    "圆与扇形": ("扇形", "圆弧"),
    "工程问题": ("工程", "工作效率"),
    "排列组合": ("排列", "组合"),
}


def run(*args: str, timeout: int = 120) -> str:
    proc = subprocess.run(args, capture_output=True, timeout=timeout)
    if proc.returncode:
        raise ValueError(proc.stderr.decode("utf-8", "replace")[-300:] or "识别工具运行失败")
    return proc.stdout.decode("utf-8", "replace")


def ocr_image(path: Path) -> str:
    return run("tesseract", str(path), "stdout", "-l", "chi_sim+eng", "--psm", "3", timeout=90)


def readable(text: str) -> bool:
    letters = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", text)
    return len(letters) >= 25 and text.count("�") < 3


def pdf_pages(path: Path, folder: Path) -> list[tuple[str, str, list[str]]]:
    import pymupdf

    result = []
    with pymupdf.open(path) as doc:
        if len(doc) > 100:
            raise ValueError("单份试卷最多 100 页")
        ocr_doc = None
        if all(not readable(page.get_text("text")) for page in doc):
            ocr_path = folder / "ocr.pdf"
            try:
                run("ocrmypdf", "--skip-text", "-l", "chi_sim+eng", str(path), str(ocr_path), timeout=600)
                ocr_doc = pymupdf.open(ocr_path)
            except (ValueError, FileNotFoundError, TimeoutError):
                ocr_doc = None
        for index, page in enumerate(doc):
            spread = page.rect.width > page.rect.height * 1.2
            clips = ([pymupdf.Rect(0, 0, page.rect.width / 2, page.rect.height),
                      pymupdf.Rect(page.rect.width / 2, 0, page.rect.width, page.rect.height)]
                     if spread else [page.rect])
            for side, clip in enumerate(clips, 1):
                image_name = f"page-{len(result) + 1:03}.png"
                page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), clip=clip, alpha=False).save(folder / image_name)
                text_page = ocr_doc[index] if ocr_doc else page
                if spread:
                    text = text_page.get_text("text", clip=clip, sort=True)
                else:
                    try:
                        text = run("pdftotext", "-f", str(index + 1), "-l", str(index + 1), "-layout", "-enc", "UTF-8", str(ocr_path if ocr_doc else path), "-", timeout=30)
                    except (ValueError, FileNotFoundError):
                        text = text_page.get_text("text", sort=True)
                warnings = []
                if not readable(text):
                    text = ocr_image(folder / image_name)
                    warnings.append("本页使用 OCR，公式与图形需核对")
                if re.search(r"[\uf000-\uf8ff]", text):
                    warnings.append("原卷含特殊公式字形，请按原页重录公式")
                result.append((text, image_name, warnings))
        if ocr_doc:
            ocr_doc.close()
    return result


def docx_pages(path: Path, folder: Path) -> list[tuple[str, str, list[str]]]:
    from docx import Document

    doc = Document(path)
    lines = []
    for child in doc.element.body.iterchildren():
        if child.tag.endswith("}p"):
            text = "".join(node.text or "" for node in child.iter() if node.tag.endswith("}t"))
            if text.strip():
                lines.append(text)
        elif child.tag.endswith("}tbl"):
            for row in child.iter():
                if row.tag.endswith("}tr"):
                    cells = []
                    for cell in row:
                        if cell.tag.endswith("}tc"):
                            cells.append("".join(n.text or "" for n in cell.iter() if n.tag.endswith("}t")))
                    if cells:
                        lines.append(" | ".join(cells))
    image_names = []
    for part in doc.part.related_parts.values():
        if getattr(part, "content_type", "").startswith("image/"):
            from PIL import Image
            try:
                image = Image.open(io.BytesIO(part.blob))
                name = f"embedded-{len(image_names) + 1:03}.png"
                image.save(folder / name)
                image_names.append(name)
            except Exception:
                continue
    warning = "Word 含图片，请核对图形和公式" if image_names else "Word 公式请与原文件核对"
    return [("\n".join(lines), image_names[0] if image_names else "", [warning])]


def photo_pages(path: Path, folder: Path) -> list[tuple[str, str, list[str]]]:
    from PIL import Image, ImageOps

    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        if image.width * image.height > 40_000_000:
            raise ValueError("照片像素过大")
        image.save(folder / "page-001.png")
    return [(ocr_image(folder / "page-001.png"), "page-001.png", ["照片使用 OCR，逐题核对公式、图形和题号"])]


def split_questions(pages: list[tuple[str, str, list[str]]]) -> list[dict]:
    drafts = []
    current = None
    for page_number, (text, image, page_warnings) in enumerate(pages, 1):
        for line in text.splitlines():
            line = line.strip()
            if not line or PAGE_NOISE.fullmatch(line):
                continue
            match = QUESTION_START.match(line)
            if re.match(r"^[一二三四五六]、\s*(?:计算题|口算题)", line):
                if current:
                    drafts.append(current)
                current = {"number": max([d["number"] for d in drafts], default=0) + 1,
                           "lines": [line], "page": page_number, "image": image,
                           "warnings": list(page_warnings) + ["计算题组：请核对各小题和公式"]}
            elif match and len(line) > len(match.group(1)) + 2:
                if current:
                    drafts.append(current)
                current = {"number": int(match.group(1)), "lines": [match.group(2)], "page": page_number,
                           "image": image, "warnings": list(page_warnings)}
            elif current:
                current["lines"].append(line)
        # Never merge an OCR page with the next one without a visible question marker.
        if current and page_warnings:
            drafts.append(current)
            current = None
    if current:
        drafts.append(current)
    if not drafts:
        raw = "\n".join(text for text, _, _ in pages).strip()
        if raw:
            drafts = [{"number": 1, "lines": [raw], "page": 1, "image": pages[0][1],
                       "warnings": ["未找到可靠题号，整份内容暂作为一条草稿，请人工拆分"]}]
    output = []
    used = set()
    for draft in drafts:
        raw = "\n".join(draft["lines"]).strip()
        if len(raw) < 4:
            continue
        warnings = draft["warnings"][:]
        if draft["number"] in used:
            warnings.append("题号重复，请核对或拆分")
        used.add(draft["number"])
        if GEOMETRY.search(raw):
            warnings.append("几何或图形题：按题干核对，必要时截取原图")
        if re.search(r"[□�\uf000-\uf8ff]", raw):
            warnings.append("含可能丢失的公式或字形")
        scores = {name: sum(raw.count(word) for word in words) for name, words in TOPICS.items()}
        topic = max(scores, key=scores.get) if max(scores.values(), default=0) else "组合"
        difficulty = "中档" if len(raw) < 200 else "较难"
        output.append({"number": draft["number"], "rawText": raw,
                       "stemHtml": "<p>" + "<br>".join(html.escape(x) for x in draft["lines"]) + "</p>",
                       "figureHtml": "", "answerHtml": "", "analysisHtml": "", "topic": topic,
                       "difficulty": difficulty, "secondaryTags": [name for name, words in SECONDARY_HINTS.items() if any(word in raw for word in words)][:5],
                       "source": "", "page": draft["page"],
                       "image": draft["image"], "warnings": list(dict.fromkeys(warnings))})
    return output


def extract(path: Path, folder: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix not in EXTENSIONS:
        raise ValueError("支持 PDF、DOCX、PNG、JPG、WEBP、TIFF")
    if suffix == ".pdf":
        pages = pdf_pages(path, folder)
    elif suffix == ".docx":
        pages = docx_pages(path, folder)
    else:
        pages = photo_pages(path, folder)
    return split_questions(pages)

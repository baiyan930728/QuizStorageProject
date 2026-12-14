"""Render reviewed question, answer and analysis HTML as a downloadable PDF."""
from __future__ import annotations

import base64
import html
import mimetypes
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pymupdf

from codex_assist import safe_markup
from answer_pdf_layout import css as template_css, typography, impose, source_sections


def browser_executables() -> list[str]:
    candidates = [shutil.which(name) for name in ("msedge", "chrome", "chromium")]
    candidates += [str(path) for path in (
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    ) if path.is_file()]
    if not any(candidates):
        raise RuntimeError("未找到 Edge 或 Chrome，无法将 MathML 排版为 PDF")
    unique = {}
    for path in candidates:
        if path:
            unique.setdefault(str(Path(path).resolve()).casefold(), path)
    return list(unique.values())


def browser_executable() -> str:
    return browser_executables()[0]


def _figure(draft: dict, folder: Path) -> str:
    markup = draft.get("figureHtml", "")
    match = re.search(r'/files/([^"\'<>/]+\.(?:png|jpe?g|webp))', markup, re.I)
    if not match:
        return ""
    name = match.group(1)
    path = folder / name
    if not path.is_file() or path.stat().st_size > 15 * 1024 * 1024:
        return ""
    media = mimetypes.guess_type(name)[0] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f'<img class="figure" src="data:{media};base64,{encoded}" alt="题图">'


def build_html(title: str, source: str, drafts: list[dict], folder: Path, *, heading: str | None = None, numbering="original", start=1) -> str:
    articles = []
    previous_section = ''
    sections = source_sections(folder) if any(not d.get('section') for d in drafts) else {}
    for index, draft in enumerate(sorted(drafts, key=lambda item: item["number"]), 1):
        if not all(isinstance(draft.get(key), str) and draft[key].strip()
                   for key in ("stemHtml", "answerHtml", "analysisHtml")):
            raise ValueError(f"第 {draft['number']} 题缺少题干、答案或解析，请先补全")
        number = int(draft["number"])
        section = (draft.get('section') or sections.get(draft.get('printedNumber') or number,'')).strip()
        if draft.get('mode') == 'content_only':
            section = re.sub(r'[\s·/｜-]*[【\[]?(?:例题|练习题?|习题|例)\s*[0-9０-９一二三四五六七八九十百]+[】\]]?[：:]?$', '', section)
        if section and section != previous_section:
            articles.append('<h2 class="section">'+html.escape(section)+'</h2>')
            previous_section = section
        if draft.get('unnumbered'):
            saved = str(draft.get('originalQuestionLabel') or '')
            label = saved+'、' if saved else ''
        elif draft.get('subNumber'):
            label = (str(draft['parentNumber']) if draft.get('parentNumber') else '')+'（'+str(draft['subNumber'])+'）'
        else:
            label = str(draft.get('printedNumber') or number)+'、'
        stem = safe_markup(draft['stemHtml'])
        if label:
            stem = re.sub(r'^(\s*<p>)\s*'+re.escape(label),r'\1',stem,count=1)
        if numbering == 'none':
            label = ''
        elif numbering == 'sequence':
            label = f'{index + start - 1}. '
        articles.append(
            f'<article><div class="stem"><span class="question-number">{html.escape(label)}</span>{typography(stem)}'
            f'{_figure(draft, folder)}</div><div class="answer"><span class="label">答案：</span>{typography(safe_markup(draft["answerHtml"]))}</div>'
            f'<div class="analysis"><span class="label">解析：</span>{typography(safe_markup(draft["analysisHtml"], allow_diagrams=True))}</div></article>'
        )
    if not articles:
        raise ValueError("本批没有可导出的题目")
    heading = heading if heading is not None else title if title.endswith('答案与解析') else title+'答案与解析'
    return ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><style>"+template_css()
            +"</style></head><body><h1>"+html.escape(heading)+"</h1>"+''.join(articles)
            +"<script>function keepShortQuestions(){for(const a of document.querySelectorAll('article')){"
             "a.classList.toggle('keep-together',a.getBoundingClientRect().height<=195)}}"
             "window.addEventListener('beforeprint',keepShortQuestions);"
             "document.fonts.ready.then(keepShortQuestions);</script></body></html>")


def generate(title: str, source: str, drafts: list[dict], folder: Path, *, heading: str | None = None, numbering="original", start=1) -> Path:
    html_text = build_html(title, source, drafts, folder, heading=heading, numbering=numbering, start=start)
    output = folder / "answer-and-analysis.pdf"
    with tempfile.TemporaryDirectory(dir=folder, ignore_cleanup_errors=True) as temp:
        work = Path(temp)
        target_pdf = print_html(html_text, work)
        imposed_pdf = work / 'two-up.pdf'
        impose(target_pdf, imposed_pdf, heading if heading is not None else title, exact_title=heading is not None)
        imposed_pdf.replace(output)
        return output


def print_html(html_text: str, work: Path, *, require_text=True) -> Path:
    """Render logical pages in a caller-owned, isolated temporary directory."""
    browsers = browser_executables()[:2]
    source_html = work / "answer.html"
    target_pdf = work / "answer.pdf"
    source_html.write_text(html_text, encoding="utf-8")
    deadline = time.monotonic() + 120
    error = '浏览器没有输出 PDF'
    for index, browser in enumerate(browsers):
        target_pdf.unlink(missing_ok=True)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        command = [browser, "--headless=new", "--disable-gpu", "--no-first-run",
                   "--disable-extensions", f"--user-data-dir={work / ('browser-profile-' + str(index))}",
                   f"--print-to-pdf={target_pdf}", "--no-pdf-header-footer", source_html.as_uri()]
        try:
            result = subprocess.run(command, capture_output=True, timeout=remaining,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode != 0 or not target_pdf.is_file():
                error = result.stderr.decode('utf-8','replace')[-250:] or '浏览器没有输出 PDF'
                continue
            with pymupdf.open(target_pdf) as document:
                if not document.page_count or (require_text and not document[0].get_text().strip()):
                    error = '生成的 PDF 为空'
                    continue
            return target_pdf
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError('本地 PDF 排版超过120秒，请稍后重试') from exc
        except (OSError, RuntimeError) as exc:
            error = str(exc)[-250:]
    raise RuntimeError('浏览器生成 PDF 失败：' + error)

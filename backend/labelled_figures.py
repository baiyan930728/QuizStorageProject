"""Associate explicitly numbered PDF figures across pages without model calls."""
from collections import Counter
from pathlib import Path
import re


def _components(rects, fitz):
    groups = []
    for rect in rects:
        merged = fitz.Rect(rect)
        # Absorb whole connected paths, including curves and their radial lines.
        changed = True
        while changed:
            changed = False
            for other in groups[:]:
                if (merged + (-3, -3, 3, 3)).intersects(other):
                    merged |= other
                    groups.remove(other)
                    changed = True
        groups.append(merged)
    return groups


def find_figures(pdf, wanted, rendered_pages=None):
    """Return only unambiguous caption+graphic bounds; ambiguous cases stay manual."""
    try:
        import pymupdf as fitz
    except ImportError:
        return {}
    found = {}
    try:
        with fitz.open(pdf) as doc:
            if rendered_pages is not None and len(doc) != rendered_pages:
                return {}  # Spread/split render coordinates need manual confirmation.
            for index, page in enumerate(doc):
                if page.rotation:
                    continue
                text = page.get_text()
                captions = []
                for match in re.finditer(r'第\s*(\d{1,3})\s*题\s*图', text):
                    for rect in page.search_for(match[0]):
                        key = (int(match[1]), tuple(rect))
                        if key not in [(n, tuple(r)) for n, r in captions]:
                            captions.append((key[0], rect))
                if not any(number in wanted for number, _ in captions):
                    continue
                bounds = page.rect
                rects = []
                for drawing in page.get_drawings()[:2000]:
                    rect = drawing['rect']
                    if rect.width < bounds.width * .7 and rect.height < bounds.height * .4:
                        rects.append(rect)
                for info in page.get_image_info()[:300]:
                    rect = fitz.Rect(info['bbox'])
                    if rect.width < bounds.width * .7 and rect.height < bounds.height * .4:
                        rects.append(rect)
                groups = _components(rects, fitz)
                for number, caption in captions:
                    if number not in wanted:
                        continue
                    center = (caption.x0 + caption.x1) / 2
                    neighbors = [r for _, r in captions if abs(r.y0 - caption.y0) < 12]
                    lefts = [(r.x0+r.x1)/2 for r in neighbors if r.x1 < caption.x0]
                    rights = [(r.x0+r.x1)/2 for r in neighbors if r.x0 > caption.x1]
                    left = (max(lefts)+center)/2 if lefts else bounds.x0
                    right = (min(rights)+center)/2 if rights else bounds.x1
                    candidates = [r for r in groups if r.width > 12 and r.height > 12
                                  and r.x0 >= left-4 and r.x1 <= right+4
                                  and r.x0-8 <= center <= r.x1+8
                                  and 0 <= caption.y0-r.y1 <= 45
                                  and caption.y0-r.y0 <= bounds.height*.28]
                    if len(candidates) != 1:
                        continue
                    graphic = candidates[0]
                    clip = (graphic | caption) + (-5, -6, 5, 3)
                    clip &= bounds
                    box = [(clip.x0-bounds.x0)/bounds.width, (clip.y0-bounds.y0)/bounds.height,
                           (clip.x1-bounds.x0)/bounds.width, (clip.y1-bounds.y0)/bounds.height]
                    found.setdefault(number, []).append({'page': index+1, 'box': box,
                                                         'caption': '第' + str(number) + '题图'})
    except (OSError, RuntimeError, ValueError):
        return {}
    return {number: values[0] for number, values in found.items() if len(values) == 1}


def attach_figures(drafts, folder, upload_id):
    """Fill only absent figures with a unique original caption; keep original stems."""
    numbers = Counter(d.get('printedNumber', d.get('number')) for d in drafts)
    missing = [d for d in drafts if not d.get('figureHtml') and not d.get('figureCropImage')
               and '如图' in d.get('stemHtml', '') and '<table' not in d.get('stemHtml', '')
               and numbers[d.get('printedNumber', d.get('number'))] == 1]
    if not missing or not (folder / 'original.pdf').is_file():
        return []
    page_count = len(list(folder.glob('page-*.png')))
    matches = find_figures(folder / 'original.pdf',
                           {d.get('printedNumber', d.get('number')) for d in missing}, page_count)
    from page_transcription import _render_pdf_crop
    changed = []
    for draft in missing:
        number = draft.get('printedNumber', draft.get('number'))
        match = matches.get(number)
        if not match or abs(match['page'] - draft.get('page', match['page'])) > 2:
            continue
        ordinal = drafts.index(draft) + 1
        name = f'figure-{ordinal:03}-labelled-{match["page"]:03}.png'
        target = folder / name
        # The caption and entire connected graphic remain in one original crop.
        if not _render_pdf_crop(folder / 'original.pdf', match['page'],
                                page_count, match['box'], target):
            continue
        url = f'/api/uploads/{upload_id}/files/{name}'
        draft['figureCropImage'] = url
        draft['figureHtml'] = f'<img src="{url}" alt="第{number}题原卷题图，按明确图注关联，待核对">'
        draft['figureSources'] = [match]
        draft['figurePageImage'] = f'/api/uploads/{upload_id}/files/page-{match["page"]:03}.png'
        warnings = [w for w in draft.get('warnings', []) if '尚未提取题图' not in w
                    and not ('本页未见' in w and ('图' in w or '贴画' in w))]
        warnings.append(f'题图按原卷明确图注关联自第{match["page"]}页，请核对')
        draft['warnings'] = warnings
        changed.append(draft)
    return changed


def repair_upload(db_path, upload_id):
    """Repair untouched old drafts too; an intervening human edit always wins."""
    import json
    from server import ROOT, database, now
    folder = ROOT / 'data/uploads' / upload_id
    with database(db_path) as db:
        rows = db.execute('SELECT * FROM drafts WHERE upload_id=? ORDER BY ordinal', (upload_id,)).fetchall()
    drafts = [json.loads(row['data_json']) for row in rows]
    eligible = {id(data): row for data, row in zip(drafts, rows)
                if row['status'] != '已入库' and not data.get('reviewed')}
    # Exclude protected rows from eligibility without losing duplicate-number checks.
    protected = [d for d in drafts if id(d) not in eligible and not d.get('figureHtml')]
    for data in protected:
        data['figureHtml'] = '<!-- protected -->'
    changed = attach_figures(drafts, folder, upload_id)
    saved = 0
    with database(db_path) as db:
        for data in changed:
            row = eligible.get(id(data))
            if row is None:
                continue
            if not data.get('answerHtml'):
                data['codexNeedsRegeneration'] = True
            result = db.execute('UPDATE drafts SET data_json=?,version=version+1,updated_at=? '
                                'WHERE id=? AND version=? AND status=? AND data_json=?',
                                (json.dumps(data, ensure_ascii=False), now(), row['id'], row['version'],
                                 row['status'], row['data_json']))
            saved += result.rowcount
        db.commit()
    return saved

"""Collect local assets and render a single-column A4 worksheet, without model calls."""
import base64
import html
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote

import pymupdf
from lxml import etree, html as markup

from answer_pdf import print_html
from answer_pdf_layout import css, profile, typography
from codex_assist import ALLOWED


def encoded(data):
    return base64.b64encode(data).decode('ascii')


def local_image(src, root, batch):
    src = unquote(src)
    match = re.fullmatch(r'/api/uploads/([a-f0-9]{32})/files/([^/\\:]+)', src)
    if match and match[1] == batch:
        folder, name = root / 'data/uploads' / batch, match[2]
    elif re.fullmatch(r'/?[\w .()/（）-]+', src):
        folder, name = root / 'prototype', src.lstrip('/')
    else:
        raise ValueError('不支持外部或跨批次图片')
    path = (folder / name).resolve()
    kind = path.suffix.lower().lstrip('.')
    if not path.is_relative_to(folder.resolve()) or kind not in ('png', 'jpg', 'jpeg', 'webp', 'svg'):
        raise ValueError('图片路径或格式无效')
    if not path.is_file() or path.stat().st_size > 15 * 1024 * 1024:
        raise ValueError('图片缺失或超过 15 MB')
    if kind == 'svg':
        node = markup.fragment_fromstring(path.read_text(encoding='utf-8-sig'))
        if node.tag != 'svg':
            raise ValueError('无效的 SVG 图片')
        return vector(node)
    return 'data:image/' + ('jpeg' if kind == 'jpg' else kind) + ';base64,' + encoded(path.read_bytes())


def vector(node):
    # Package SVG as an isolated image, including older hand-drawn examples.
    for child in node.iter():
        if child.tag not in ('svg','g','path','circle','polygon','polyline','rect','line','ellipse','text','tspan','title','desc'):
            raise ValueError('题图含不支持的 SVG 元素')
        for key, value in list(child.attrib.items()):
            if key not in ('viewbox','width','height','x','y','x1','x2','y1','y2','cx','cy','r','rx','ry',
                           'd','points','stroke','stroke-width','fill','font-size','font-family','font-weight',
                           'font-style','stroke-dasharray','text-anchor','transform','opacity','paint-order',
                           'stroke-linecap','stroke-linejoin','fill-opacity','stroke-opacity','dx','dy'):
                del child.attrib[key]
            elif 'url(' in value.lower():
                raise ValueError('题图不能引用外部资源')
    node.set('xmlns', 'http://www.w3.org/2000/svg')
    if 'viewbox' in node.attrib:
        node.set('viewBox', node.attrib.pop('viewbox'))
    return 'data:image/svg+xml;base64,' + encoded(etree.tostring(node, with_tail=False, encoding='utf-8'))


def clean(fragment, root, batch, *, image_loader=local_image):
    if not fragment.strip():
        return ''
    wrapper = markup.fragment_fromstring(fragment, create_parent='div')
    for node in wrapper.xpath('.//*[not(ancestor::svg)] | .//comment()[not(ancestor::svg)]'):
        if not isinstance(node.tag, str):
            node.getparent().remove(node)
        elif node.tag in ('img','svg'):
            src = vector(node) if node.tag == 'svg' else image_loader(node.get('src',''), root, batch)
            tail = node.tail
            node.clear()
            node.tail, node.tag = tail, 'img'
            node.set('src', src)
            node.set('class', 'figure')
        elif node.tag not in ALLOWED:
            raise ValueError('含不支持的排版元素 ' + node.tag)
        else:
            for key in list(node.attrib):
                if key in ('rowspan','colspan') and node.tag in ('th','td') and re.fullmatch('[1-9][0-9]?', node.get(key)):
                    continue
                if key not in ('display','mathvariant','width','open','close','separators','notation') or not node.tag.startswith('m'):
                    del node.attrib[key]
    return markup.tostring(wrapper, encoding='unicode')[5:-6]


def prepare(state, root):
    result = []
    total = 0
    for index, row in enumerate(state['items'], 1):
        def part(key):
            try:
                return clean(row[key], root, row['batch_id'])
            except (ValueError, etree.Error) as exc:
                raise ValueError(f'第 {index} 题排版失败，{exc}') from exc
        q = dict(index=index, source=row['source'] if state['showSource'] else '',
                 stem=part('stem_html'), figure=part('figure_html'),
                 lines=row['teacherLines' if state['teacher'] else 'studentLines'])
        if not q['stem'] and not q['figure']:
            raise ValueError(f'第 {index} 题缺少题干')
        if state['teacher']:
            q.update(answer=part('answer_html'), analysis=part('analysis_html'))
            if not q['answer'] or not q['analysis']:
                raise ValueError(f'第 {index} 题缺少答案或解析，请补全后导出教师版')
        total += sum(len(v) for v in q.values() if isinstance(v, str))
        if total > 64 * 1024 * 1024:
            raise ValueError('题图或内容过大，请拆分成两份资料')
        result.append(q)
    return result


def build_html(title, questions):
    style = css() + '''
    @page:left{margin:48pt 42pt 54pt}@page:right{margin:48pt 42pt 54pt}
    body {max-width:none;overflow-wrap:anywhere}
    article {margin:0} a {color:inherit;text-decoration:none}
    .stem,.stem>p:last-of-type {break-after:auto}
    .stem,.answer,.analysis p {break-inside:avoid}
    .figure {max-width:96mm;max-height:60mm}
    .blank {height:1lh}
    math mfrac{math-style:normal} math mfrac>*{font-size:11.05pt;math-depth:0}
    '''
    parts = ['<!doctype html><meta charset="utf-8"><style>', style, '</style><h1>', html.escape(title), '</h1>']
    for q in questions:
        number = q['index']
        source = '（'+html.escape(q['source'])+'）' if q['source'] else ''
        parts.append(f'<article><div class="stem"><a href="https://worksheet.invalid/{number}">{number}. </a>'
                     + source + typography(q['stem']) + typography(q['figure']) + '</div>')
        for key, label in (('answer','答案'), ('analysis','解析')):
            if key in q:
                parts.append(f'<div class="{key}">{label}：'+typography(q[key])+'</div>')
        parts.append('</article>' + '<div class="blank"></div>' * q['lines'])
    parts.append("""<script>
        function measure(){
          for(const el of document.querySelectorAll('article')){
            el.classList.toggle('keep-together',el.offsetHeight<935);
            for(const m of el.querySelectorAll('math')){
              if(m.scrollWidth>el.clientWidth)m.style.fontSize=(el.clientWidth/m.scrollWidth*0.96)+'em';
            }
          }
        }
        window.addEventListener('beforeprint',measure);document.fonts.ready.then(measure)
    </script>""")
    return ''.join(parts)


def preview(title, questions):
    """Return the very PDF used to produce preview pages. Remove internal position markers."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        path = print_html(build_html(title, questions), Path(tmp))
        with pymupdf.open(path) as doc:
            pages, positions, offsets = [], {}, {}
            footer_size = profile()['footer_pt']
            for page in doc:
                for link in page.get_links():
                    match = re.fullmatch(r'https://worksheet\.invalid/(\d+)', link.get('uri',''))
                    if match:
                        positions.setdefault(match[1], page.number + 1)
                        offsets.setdefault(match[1], round(link['from'].y0 / page.rect.height, 5))
                        page.delete_link(link)
                page.insert_textbox((0, page.rect.height-36, page.rect.width, page.rect.height-12),
                                    str(page.number+1), fontname='tiro', fontsize=footer_size,
                                    align=1, color=(.35,.35,.35))
                pix = page.get_pixmap(dpi=108 if len(doc) <= 35 else 76)
                pages.append(encoded(pix.tobytes('jpeg', jpg_quality=86)))
            doc.set_metadata({'title':title})
            return dict(pdf=encoded(doc.tobytes(garbage=4, deflate=True)), pages=pages, positions=positions, offsets=offsets)

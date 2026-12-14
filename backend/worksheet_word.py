"""A4 DOCX export. Keep text, tables and ordinary equations editable."""
import base64
from io import BytesIO
from pathlib import Path
import tempfile

import pymupdf
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.text import WD_LINE_SPACING
from docx.shared import Mm, Pt, RGBColor
from lxml import html
from PIL import Image, ImageChops

from answer_pdf import print_html
from answer_pdf_layout import css, profile, typography
from mathml_to_omml import equation


def rasterize(nodes):
    """Render all SVG images and unsupported math in a single local browser pass."""
    if not nodes:
        return {}
    content = ['<!doctype html><meta charset="utf-8"><style>', css(), '''
      @page:left{margin:0}@page:right{margin:0}
      section{break-before:page;padding:8pt}
      section:first-child{break-before:auto}
      img.figure{width:350pt;height:auto;max-width:100%;max-height:540pt;margin:0}
      </style>''']
    for node in nodes:
        content.append('<section>'+html.tostring(node, encoding='unicode', with_tail=False)+'</section>')
    result = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        path = print_html(''.join(content), Path(tmp), require_text=False)
        with pymupdf.open(path) as doc:
            if len(doc) != len(nodes):
                raise ValueError('题图分页异常，请检查图片尺寸')
            for page, node in zip(doc, nodes):
                pix = page.get_pixmap(matrix=pymupdf.Matrix(3,3))
                image = Image.frombytes('RGB', (pix.width,pix.height), pix.samples)
                bounds = ImageChops.difference(image, Image.new('RGB', image.size, 'white')).getbbox()
                if not bounds:
                    raise ValueError('无法呈现题图或公式')
                data = BytesIO()
                image.crop(bounds).save(data, 'PNG')
                result[node] = data.getvalue()
    return result


def document(title, questions):
    doc = Document()
    doc.core_properties.title = title
    layout = profile()
    section = doc.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Pt(42)
    section.top_margin, section.bottom_margin = Pt(48), Pt(54)
    normal = doc.styles['Normal']
    normal.font.name = layout['latin_font']
    normal.element.rPr.rFonts.set(qn('w:eastAsia'), layout['chinese_font'])
    normal.font.size = Pt(layout['body_pt'])
    normal.paragraph_format.space_after = normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.line_spacing = Pt(layout['line_pt'])
    # At least, never clip a native fraction, tall formula or embedded picture.
    normal.paragraph_format.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
    footer = section.footer.paragraphs[0]
    footer.alignment = 1
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), 'PAGE')
    footer._p.append(field)
    heading = doc.add_paragraph()
    heading.alignment = 1
    heading.paragraph_format.keep_with_next = True
    heading.paragraph_format.space_after = Pt(10)
    heading.paragraph_format.line_spacing = 1.2
    head = heading.add_run(title)
    head.font.name = layout['latin_font']
    head._r.rPr.rFonts.set(qn('w:eastAsia'), layout['chinese_font'])
    head.font.size, head.font.color.rgb = Pt(layout['title_pt']), RGBColor(0,0,0)
    parts, fallback = [], []
    for q in questions:
        source = '（'+q['source']+'）' if q['source'] else ''
        for key, prefix in [('stem', f"{q['index']}. "+source), ('figure',''), ('answer','答案：'), ('analysis','解析：')]:
            if not q.get(key):
                continue
            tree = html.fragment_fromstring(typography(q[key]), create_parent='div')
            for node in tree.xpath('.//math|.//img'):
                if node.tag == 'math':
                    try:
                        equation(node,'000000')
                    except ValueError:
                        fallback.append(node)
                elif node.get('src').startswith('data:image/svg+xml;'):
                    fallback.append(node)
            parts.append((key, prefix, tree))
        parts.append(('space', q['lines'], None))
    pictures = rasterize(fallback)
    paragraphs = []
    for key, prefix, tree in parts:
        if key == 'space':
            # Word may split long explanations, but should keep the first paragraph
            # with the answer and avoid stranding a figure or a short final question.
            for paragraph in paragraphs[:-1]:
                paragraph.paragraph_format.keep_with_next = True
            paragraphs.clear()
            for _ in range(prefix):
                blank = doc.add_paragraph()
                blank.paragraph_format.line_spacing = Pt(layout['line_pt'])
            continue
        color = layout.get(key+'_color','#000000')[1:]
        flow = Flow(doc, color, pictures)
        flow.text(prefix)
        flow.contents(tree)
        if key == 'analysis':
            paragraphs.extend(flow.paragraphs[:1])
            for before, after in zip(flow.paragraphs, flow.paragraphs[1:]):
                if before._p.xpath('.//w:drawing') and len(after.text) <= 90:
                    before.paragraph_format.keep_with_next = True
        else:
            paragraphs.extend(flow.paragraphs)
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


class Flow:
    def __init__(self, owner, color, pictures):
        self.owner, self.color, self.pictures = owner, color, pictures
        self.current = None
        self.paragraphs = []

    def paragraph(self):
        if self.current is None:
            self.current = self.owner.add_paragraph()
            self.current.paragraph_format.keep_together = True
            self.paragraphs.append(self.current)
        return self.current

    def text(self, value, italic=False, bold=False):
        if value and (value.strip() or value == ' '):
            r = self.paragraph().add_run(value)
            r.italic, r.bold = italic, bold
            r.font.color.rgb = RGBColor.from_string(self.color)

    def contents(self, node, italic=False, bold=False):
        self.text(node.text, italic, bold)
        for child in node:
            tag = child.tag
            if tag == 'img' or child in self.pictures:
                self.image(child)
            elif tag == 'math':
                self.paragraph()._p.append(equation(child, self.color))
            elif tag == 'br':
                self.paragraph().add_run().add_break()
            elif tag == 'table':
                self.table(child)
            else:
                self.contents(child, italic or tag in ('em','i') or child.get('class')=='latin-variable',
                              bold or tag in ('b','strong'))
                if tag in ('p','div','li'):
                    self.current = None
            self.text(child.tail, italic, bold)

    def image(self, node):
        formula = node.tag == 'math'
        data = self.pictures.get(node)
        if data is None:
            data = base64.b64decode(node.get('src').split(',',1)[1])
        stream = BytesIO()
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            image.save(stream, 'PNG')
        if formula:
            size = min(width/3, 480)
        else:
            self.current = None
            size = min(265, 185*width/height, width*.75)
        self.paragraph().add_run().add_picture(stream, width=Pt(size))
        if not formula:
            self.current = None

    def table(self, node):
        rows = node.xpath('./tr|./thead/tr|./tbody/tr')
        if not rows:
            return
        count = max(sum(int(c.get('colspan',1)) for c in row.xpath('./td|./th')) for row in rows)
        if not 1 <= count <= 63:
            raise ValueError('表格列数超出 Word 支持范围')
        table = self.owner.add_table(rows=len(rows), cols=count)
        table.style = 'Table Grid'
        used = set()
        for i, row in enumerate(rows):
            j = 0
            for cell in row.xpath('./td|./th'):
                while (i,j) in used:
                    j += 1
                h,w = int(cell.get('rowspan',1)),int(cell.get('colspan',1))
                if i+h > len(rows) or j+w > count:
                    raise ValueError('请检查表格合并单元格范围')
                target = table.cell(i,j)
                if h*w > 1:
                    target = target.merge(table.cell(i+h-1,j+w-1))
                used.update((a,b) for a in range(i,i+h) for b in range(j,j+w))
                flow = Flow(target, self.color, self.pictures)
                flow.current = target.paragraphs[0]
                flow.contents(cell, bold=cell.tag=='th')
                self.paragraphs.extend(target.paragraphs)
                j += w
        self.current = None

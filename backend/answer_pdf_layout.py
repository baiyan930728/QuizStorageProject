"""Reusable print template, local typography and vector two-up imposition."""
import html
from functools import lru_cache
from html.parser import HTMLParser
import json
from pathlib import Path
import re

import pymupdf

PROFILE = Path(__file__).with_name('answer_pdf_template.json')


def profile():
    return json.loads(PROFILE.read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def footer_fonts():
    faces=[]
    for file,name,fallback in [('simsun.ttc','quiz-footer-cn','china-ss'),('times.ttf','quiz-footer-en','tiro')]:
        try:
            path=Path('C:/Windows/Fonts')/file
            face=pymupdf.Font(fontfile=str(path))
            faces.append((name,face.buffer,face))
        except (OSError,ValueError,RuntimeError):
            faces.append((fallback,None,pymupdf.Font(fontname=fallback)))
    return faces


class Typography(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.excluded = [], 0

    def handle_starttag(self, tag, attrs):
        self.parts.append(self.get_starttag_text())
        if tag in ('math', 'svg'):
            self.excluded += 1

    def handle_startendtag(self, tag, attrs):
        self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        self.parts.append('</'+tag+'>')
        if tag in ('math', 'svg'):
            self.excluded = max(0,self.excluded-1)

    def handle_data(self, text):
        if self.excluded:
            self.parts.append(html.escape(text)); return
        previous = 0
        for match in re.finditer('[A-Za-z]+',text):
            self.parts.append(html.escape(text[previous:match.start()]))
            before, after = text[:match.start()], text[match.end():]
            option = (re.fullmatch('[A-D]',match[0]) and re.match('[、.．:：)）]',after)
                      and (not before.strip() or before[-1:] in ' （(\n\t'))
            unit = match[0] in ('mm','cm','dm','km','kg','g','m','s','h','L','ml') and re.search(r'\d\s*$',before)
            cls = 'upright' if option or unit else 'latin-variable'
            self.parts.append('<span class="'+cls+'">'+html.escape(match[0])+'</span>')
            previous=match.end()
        self.parts.append(html.escape(text[previous:]))


def typography(markup):
    parser=Typography(); parser.feed(markup); parser.close()
    return ''.join(parser.parts)


def source_sections(folder):
    """Recover explicit chapter headers for older drafts without section data."""
    mapping, ambiguous, current = {}, set(), ''
    path=folder/'original.pdf'
    if not path.is_file():
        return mapping
    try:
        with pymupdf.open(path) as document:
            for page in document:
                r=page.rect
                clips=([pymupdf.Rect(0,0,r.width/2,r.height),pymupdf.Rect(r.width/2,0,r.width,r.height)]
                       if r.width>r.height*1.2 else [r])
                for clip in clips:
                    lines=[]
                    for block in page.get_text('dict',clip=clip)['blocks']:
                        for line in block.get('lines',[]):
                            lines.append((line['bbox'][1],line['bbox'][0],''.join(s['text'] for s in line['spans'])))
                    for _,__,text in sorted(lines):
                        if re.match(r'^\s*[一二三四五六七八九十]+[、.．]\s*(?:填空题|计算题|应用题|解决问题|解答题|选择题|判断题|综合题|综合性问题|材料题)',text):
                            current=text.strip()[:180]
                        match=re.match(r'^\s*(\d{1,3})[、.．](?!\d)',text)
                        if match and current:
                            number=int(match[1])
                            if number in mapping and mapping[number]!=current:
                                ambiguous.add(number)
                            mapping[number]=current
    except (OSError,ValueError,RuntimeError):
        return {}
    return {k:v for k,v in mapping.items() if k not in ambiguous}


def css():
    p=profile()
    return f'''
@page{{size:A4;margin:{p['top_pt']}pt {p['inner_margin_pt']}pt {p['bottom_pt']}pt {p['outer_margin_pt']}pt}}
@page:left{{margin-left:{p['inner_margin_pt']}pt;margin-right:{p['outer_margin_pt']}pt}}
@page:right{{margin-left:{p['outer_margin_pt']}pt;margin-right:{p['inner_margin_pt']}pt}}
*{{box-sizing:border-box}}html,body{{margin:0;padding:0}}
body{{font-family:"{p['latin_font']}","{p['chinese_font']}",sans-serif;font-size:{p['body_pt']}pt;line-height:{p['line_pt']}pt;color:#000;max-width:525.276pt}}
h1{{text-align:center;font-family:"{p['latin_font']}","{p['chinese_font']}",sans-serif;font-size:{p['title_pt']}pt;font-weight:400;line-height:1.2;margin:0 0 10pt;break-after:avoid}}
h2.section{{font-size:{p['section_pt']}pt;font-weight:400;line-height:1.35;margin:6pt 0 7pt;break-after:avoid}}
article{{border:0;padding:0;margin:0 0 {p['question_gap_pt']}pt;break-inside:auto}}article.keep-together{{break-inside:avoid}}
p{{margin:0;orphans:2;widows:2}}.stem{{break-inside:avoid;break-after:avoid}}.stem>p:first-of-type,.answer>p:first-of-type,.analysis>p:first-of-type{{display:inline}}
.stem>p:last-of-type{{break-after:avoid}}.answer{{color:{p['answer_color']};break-inside:avoid;break-after:avoid}}
.analysis{{color:{p['analysis_color']}}}.analysis p{{break-inside:avoid}}.label{{font-weight:400}}
.latin-variable{{font-family:"{p['latin_font']}",serif;font-style:italic}}.upright,.question-number{{font-family:"{p['latin_font']}",serif;font-style:normal}}
math{{font-family:"{p['latin_font']}","Cambria Math",serif;font-size:1em;line-height:1.4;math-style:normal}}
math mn,math mi{{font-family:"{p['latin_font']}",serif}}math mn,math mo,math mtext{{font-style:normal}}math mi{{font-style:italic;text-transform:none}}
math mfrac{{math-style:normal}}math mfrac>*{{math-depth:0;font-size:1em}}
math[display="block"]{{text-align:left;margin:2pt 0 2pt 22pt;break-inside:avoid}}
.figure,svg[data-quiz-diagram]{{display:block;width:auto;max-width:70mm;max-height:55mm;height:auto;object-fit:contain;margin:5pt 0 5pt 18pt;break-inside:avoid}}
table{{border-collapse:collapse;max-width:100%;break-inside:avoid}}td,th{{border:0.5pt solid #888;padding:3pt 5pt}}
'''


def impose(source, target, title, *, exact_title=False):
    """Keep selectable text, MathML glyphs and vectors; no screenshot pages."""
    p=profile()
    with pymupdf.open(source) as logical, pymupdf.open() as result:
        total=len(logical)
        if not total:
            raise ValueError('没有可排版的PDF页面')
        for index,page in enumerate(logical):
            # Footer uses Song-style CJK and Times numerals, separately centered.
            cn,en=footer_fonts()
            for name,data,_ in (cn,en):
                if data:page.insert_font(fontname=name,fontbuffer=data)
            pieces=[('第',cn),(str(index+1),en),('页共',cn),(str(total),en),('页',cn)]
            width=sum(f[2].text_length(t,fontsize=p['footer_pt']) for t,f in pieces)
            offset=(p['outer_margin_pt']-p['inner_margin_pt'])/2
            x=(page.rect.width-width)/2+(offset if index%2==0 else -offset)
            color=tuple(int(p['footer_color'][i:i+2],16)/255 for i in (1,3,5))
            for text,font in pieces:
                page.insert_text((x,page.rect.height-38),text,fontname=font[0],fontsize=p['footer_pt'],color=color)
                x+=font[2].text_length(text,fontsize=p['footer_pt'])
        logical.subset_fonts()
        # Use precise ISO dimensions rather than integer-rounded paper_size.
        width,height=210/25.4*72,297/25.4*72
        for index in range(0,total,2):
            spread=result.new_page(width=2*width,height=height)
            spread.show_pdf_page(pymupdf.Rect(0,0,width,height),logical,index)
            if index+1<total:
                spread.show_pdf_page(pymupdf.Rect(width,0,2*width,height),logical,index+1)
            spread.draw_line((width,57),(width,height-65),color=(.65,.65,.65),width=.4)
        result.set_metadata({'title':title if exact_title or title.endswith('答案与解析') else title+'答案与解析','subject':f'对开排版；逻辑页数：{total}',
                             'producer':'QuizStorageProject / '+p['version']})
        result.save(target,garbage=4,deflate=True)

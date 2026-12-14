"""Printed question identities are independent from database sequence numbers."""
import hashlib
import re

NUMBERING_FIELDS = ('section', 'printedNumber', 'parentNumber', 'subNumber', 'printedLabel', 'paperKey',
                    'unnumbered', 'unnumberedKey', 'originalQuestionLabel')
SECTION = re.compile(r'^\s*([一二三四五六七八九十百\d]+)[、.．]\s*([^（(\n]{1,30})')


def section_key(value):
    value = re.sub(r'\s+', '', value or '')
    match = SECTION.match(value)
    if match:
        token = match[1]
        chinese = {'一':1,'二':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10}
        return 's' + str(chinese.get(token, token))
    return value.split('(')[0].split('（')[0].rstrip('：:')


def paper_key(item):
    if item.get('unnumbered'):
        return 'unnumbered:' + item['unnumberedKey']
    n = item.get('printedNumber', item.get('number'))
    section = section_key(item.get('section', ''))
    parent = item.get('parentNumber', 0)
    sub = item.get('subNumber', 0)
    return f'{section}:p{parent}:sub{sub or n}' if sub else f'{section}:q{n}'


def printed_label(item):
    n = item.get('printedNumber', item.get('number'))
    section = item.get('section', '')
    parent, sub = item.get('parentNumber', 0), item.get('subNumber', 0)
    if item.get('unnumbered') and item.get('originalQuestionLabel'):
        raw = str(item['originalQuestionLabel'])
        if section.endswith(raw):
            return section
        return (section+' · ' if section else '') + (f'第{raw}题' if raw.isdecimal() else raw)
    label = ('无印刷题号' if item.get('unnumbered') else
             f'第{parent}题（{sub}）' if parent and sub else f'（{sub}）' if sub else f'第{n}题')
    return (section + ' · ' if section else '') + label


def identity_fields(item):
    out = {k:item[k] for k in NUMBERING_FIELDS if k in item}
    out.setdefault('printedNumber', item.get('number'))
    out.setdefault('section', '')
    out.setdefault('parentNumber', 0)
    out.setdefault('subNumber', 0)
    out['paperKey'] = paper_key(out)
    out['printedLabel'] = printed_label(out)
    return out


def early_id(item):
    return 'early-' + hashlib.sha256(paper_key(item).encode()).hexdigest()[:20]


def unnumbered_fields(item, page=0):
    """Stable positional identity, separate from printed IDs and continuations."""
    content = re.sub(r'\s+', '', item.get('stemHtml', ''))
    content += ':' + ','.join(f'{value:.6f}' for value in item['box'])
    return {'unnumbered': True, 'printedNumber': 0,
            'unnumberedKey': f'page{page}:' + hashlib.sha256(content.encode()).hexdigest()[:20]}


def finalize(items):
    seen, groups = set(), {}
    for item in items:
        item.update(identity_fields(item))
        key = item['paperKey']
        if key in seen:
            raise ValueError(item['printedLabel'] + '重复，需人工确认')
        seen.add(key)
        if item.get('unnumbered'):
            continue  # Synthetic IDs must never create/fill gaps in printed IDs.
        group = (section_key(item['section']), item['parentNumber'], bool(item['subNumber']))
        groups.setdefault(group, set()).add(item['subNumber'] or item['printedNumber'])
    for group, numbers in groups.items():
        missing = sorted(set(range(min(numbers), max(numbers)+1))-numbers)
        if missing:
            raise ValueError('逐页识别缺少题号：' + '、'.join(map(str,missing[:20])) + '；未覆盖原草稿')
    main = [d['printedNumber'] for d in items if not d['subNumber'] and not d.get('unnumbered')]
    if main and len(set(main))==len(main) and main==sorted(main):
        missing=sorted(set(range(min(main),max(main)+1))-set(main))
        if missing:
            raise ValueError('逐页识别缺少题号：'+'、'.join(map(str,missing[:20]))+'；未覆盖原草稿')
    # Keep existing normal-paper numbers; mixed main/sub numbers use reading order.
    renumber = (len({d['number'] for d in items}) != len(items)
                or any(d['subNumber'] or d.get('unnumbered') for d in items))
    if renumber:
        for ordinal, item in enumerate(items,1):
            item['number'] = ordinal


class PaperLayout:
    """Local PDF text anchors help associate sections; formulas still come from AI."""
    def __init__(self, pdf, count):
        self.headings, self.lines, self.anchors = {}, {}, {}
        if not pdf.is_file():
            return
        import pymupdf
        with pymupdf.open(pdf) as doc:
            clips=[]
            for page in doc:
                r=page.rect
                clips.extend([(page,pymupdf.Rect(0,0,r.width/2,r.height)),(page,pymupdf.Rect(r.width/2,0,r.width,r.height))] if r.width>r.height*1.2 else [(page,r)])
            if len(clips)!=count:
                return
            for n,(page,r) in enumerate(clips,1):
                lines=[]
                for block in page.get_text('dict',clip=r)['blocks']:
                    for line in block.get('lines',[]):
                        text=''.join(s['text'] for s in line['spans'])
                        b=line['bbox'];box=[(b[0]-r.x0)/r.width,(b[1]-r.y0)/r.height,(b[2]-r.x0)/r.width,(b[3]-r.y0)/r.height]
                        lines.append((text,box))
                        m=SECTION.match(text)
                        if m and re.search('题|计算|应用|几何|填空|选择|解答|证明',m[2]) and not m[1].isdigit():
                            self.headings.setdefault(n,[]).append((box[1],m[1]+'、'+m[2].strip()))
                self.lines[n]=lines
                anchors=[]
                for text,box in lines:
                    m=re.match(r'^\s*[（(]\s*(\d{1,3})\s*[）)]',text)
                    if m:
                        anchors.append((int(m[1]),box))
                    elif re.fullmatch(r'\s*\d{1,3}\s*',text):
                        # Word Equation Editor's parenthesis glyph on both sides.
                        left=any('\uf0ee' in t and abs(b[0]-box[0])<.025 and b[2]<=box[0] and abs(b[1]-box[1])<.008 for t,b in lines)
                        right=any('\uf0ee' in t and abs(b[0]-box[2])<.015 and b[0]>=box[2] and abs(b[1]-box[1])<.008 for t,b in lines)
                        if left and right:
                            anchors.append((int(text),box))
                self.anchors[n]=anchors

    def section_at(self,page,y):
        section=''
        for n in sorted(self.headings):
            for top,name in sorted(self.headings[n]):
                if n<page or n==page and top<=y+.005:
                    section=name
        return section

    def tag(self,item,page):
        item=dict(item)
        local=self.section_at(page,item['box'][1])
        section=item.get('section') or local
        item['section']=section
        if not item.get('subNumber') and '计算' in section:
            for n,b in self.anchors.get(page,[]):
                if n==item['number'] and item['box'][0]-.025<=b[0]<=item['box'][2] and item['box'][1]-.025<=b[1]<=item['box'][3]:
                    item['subNumber']=n
                    break
        return item

    def split_calculation_continuation(self,item,page):
        if item['number']!=0 or item.get('figureBox') or '计算' not in self.section_at(page,item['box'][1]):
            return [self.tag(item,page)]
        parts=re.findall(r'<p>\s*[（(](\d{1,3})[）)]\s*(.*?)</p>',item['stemHtml'],re.S)
        if not parts or re.sub(r'<p>\s*[（(]\d{1,3}[）)]\s*.*?</p>','',item['stemHtml'],flags=re.S).strip():
            return [self.tag(item,page)]
        output=[]
        for label,body in parts:
            anchors=[b for n,b in self.anchors.get(page,[]) if n==int(label)]
            if len(anchors)!=1:
                return [self.tag(item,page)]  # Never guess positions or split nested subquestions.
            b=anchors[0]
            same_row=[a for _,a in self.anchors[page] if abs(a[1]-b[1])<.025 and a[0]>b[0]+.02]
            below=[a[1] for _,a in self.anchors[page] if a[1]>b[1]+.025]
            right=min((a[0]-.012 for a in same_row),default=.97)
            bottom=min(below,default=item['box'][3])
            content=[a for _,a in self.lines.get(page,[]) if b[0]-.025<=a[0]<right and b[1]-.03<=a[1]<bottom-.008]
            if not content:
                return [self.tag(item,page)]
            box=[max(0,min(a[0] for a in content)-.005),max(0,min(a[1] for a in content)-.005),min(1,max(a[2] for a in content)+.005),min(1,max(a[3] for a in content)+.005)]
            output.append({**item,'number':int(label),'subNumber':int(label),'parentNumber':0,
                           'section':self.section_at(page,b[1]),'stemHtml':'<p>'+body+'</p>','box':box,
                           'notes':'按原卷括号编号及文字层位置拆分跨页独立计算小题','confidence':'medium'})
        return output

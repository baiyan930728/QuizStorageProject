"""Bounded vector drawings from model data; no scripts, URLs, or model calls."""
import html
import math
import re
import secrets
import xml.etree.ElementTree as ET

SVG_NS = 'http://www.w3.org/2000/svg'
ET.register_namespace('', SVG_NS)
INK = '#26483f'


def number(value, maximum=1000):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= maximum:
        raise ValueError('坐标或长度超出范围')
    return float(value)


def label(value, maximum=80):
    if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise ValueError('图形标注无效或过长')
    return value


def _element(parent, tag, **attrs):
    return ET.SubElement(parent, '{' + SVG_NS + '}' + tag,
                         {k.replace('_', '-'): str(v) for k, v in attrs.items()})


def _text(parent, x, y, text, anchor='middle', halo=False):
    node = _element(parent, 'text', x=round(x, 2), y=round(y, 2), fill=INK,
                    font_size=18, font_family='Times New Roman, SimSun, serif', text_anchor=anchor)
    if halo:
        node.set('stroke', '#ffffff')
        node.set('stroke-width', '3')
        node.set('paint-order', 'stroke fill')
    for part in re.findall(r'[A-Za-z]+|[^A-Za-z]+', text):
        italic = part.isascii() and part.isalpha() and part not in ('cm', 'mm', 'dm', 'km', 'kg', 'min', 'ml')
        _element(node, 'tspan', font_style='italic' if italic else 'normal').text = part


def render_diagram(data):
    if not isinstance(data, dict):
        raise ValueError('辅助图必须为结构化对象')
    caption = label(data.get('caption', ''), 120)
    if not label(data.get('basis', ''), 400).strip():
        raise ValueError('辅助图缺少题设或推导依据')
    bounds = {'points': 24, 'lines': 40, 'polygons': 12, 'circles': 8, 'constraints': 20}
    for key, limit in bounds.items():
        if not isinstance(data.get(key), list) or len(data[key]) > limit:
            raise ValueError('辅助图过于复杂或结构不完整')
    points = {}
    for point in data['points']:
        name = point.get('id', '')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,11}', name) or name in points:
            raise ValueError('辅助点名称重复或无效')
        x, y = number(point.get('x'), 580), number(point.get('y'), 330)
        if min(x, y) < 20:
            raise ValueError('点太靠近画布边缘')
        text = label(point.get('label', ''), 30)
        # Geometry point names cannot silently disappear from the drawing.
        if re.fullmatch(r'[A-Z]', name):
            if text and text != name:
                raise ValueError('几何点名称与标注矛盾')
            text = name
        points[name] = (x, y, text)
    if len(points) < 2:
        raise ValueError('辅助图至少需要两个点')

    def xy(name):
        if name not in points:
            raise ValueError('线段引用了不存在的点')
        return points[name][:2]

    def vector(a, b):
        ax, ay = xy(a); bx, by = xy(b)
        return bx - ax, by - ay

    def length(v):
        return math.hypot(*v)

    for constraint in data['constraints']:
        kind, names = constraint.get('type'), constraint.get('points')
        size = {'collinear': 3, 'midpoint': 3, 'parallel': 4, 'perpendicular': 4, 'equalLength': 4}.get(kind)
        if not size or not isinstance(names, list) or len(names) != size:
            raise ValueError('辅助图约束格式无效')
        for name in names:
            xy(name)
        if kind in ('collinear', 'midpoint'):
            a, b = vector(names[0], names[1]), vector(names[0], names[2])
            if length(a) < 2 or length(b) < 2:
                raise ValueError('约束使用退化线段')
            ok = abs(a[0] * b[1] - a[1] * b[0]) <= 1.5 * length(a)
            if kind == 'midpoint':  # names[2] is the midpoint of names[0:2].
                ok = length((b[0] - a[0] / 2, b[1] - a[1] / 2)) <= 1.5
        else:
            a, b = vector(*names[:2]), vector(*names[2:])
            scale = length(a) * length(b)
            if min(length(a), length(b)) < 2:
                raise ValueError('约束使用退化线段')
            if kind == 'parallel':
                ok = abs(a[0] * b[1] - a[1] * b[0]) <= .015 * scale
            elif kind == 'perpendicular':
                ok = abs(a[0] * b[0] + a[1] * b[1]) <= .015 * scale
            else:
                ok = abs(length(a) - length(b)) <= max(1.5, .015 * max(length(a), length(b)))
        if not ok:
            raise ValueError('图中坐标不满足声明的' + kind + '约束')

    root = ET.Element('{' + SVG_NS + '}svg', {'viewBox': '0 0 600 360', 'width': '600', 'height': '360',
                      'role': 'img', 'aria-label': caption or '解析辅助示意图', 'data-quiz-diagram': '1'})
    if not (data['lines'] or data['polygons'] or data['circles']):
        raise ValueError('辅助图没有图形')
    for polygon in data['polygons']:
        names = polygon.get('points')
        if not isinstance(names, list) or not 3 <= len(names) <= 16 or len(set(names)) != len(names):
            raise ValueError('多边形顶点无效')
        vertices = [xy(name) for name in names]
        area = abs(sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(vertices, vertices[1:] + vertices[:1]))) / 2
        if area < 3:
            raise ValueError('多边形退化')
        def cross(a, b, c):
            return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])
        edges = list(zip(vertices, vertices[1:] + vertices[:1]))
        for i, (a, b) in enumerate(edges):
            for j, (c, d) in enumerate(edges[i+1:], i+1):
                if j == i+1 or (i == 0 and j == len(edges)-1):
                    continue
                if cross(a,b,c)*cross(a,b,d) <= 0 and cross(c,d,a)*cross(c,d,b) <= 0:
                    if max(min(a[0],b[0]),min(c[0],d[0])) <= min(max(a[0],b[0]),max(c[0],d[0])) and max(min(a[1],b[1]),min(c[1],d[1])) <= min(max(a[1],b[1]),max(c[1],d[1])):
                        raise ValueError('多边形边界相交')
        _element(root, 'polygon', points=' '.join(f'{x:g},{y:g}' for x, y in vertices),
                 fill='#e2eadf' if polygon.get('shade') is True else 'none', stroke=INK, stroke_width=1.6)
    for circle in data['circles']:
        x, y = xy(circle.get('center')); r = length(vector(circle.get('center'), circle.get('through')))
        if r < 2 or x-r < 2 or x+r > 598 or y-r < 2 or y+r > 358:
            raise ValueError('圆退化或超出画布')
        _element(root, 'circle', cx=x, cy=y, r=round(r, 3), fill='none', stroke=INK, stroke_width=1.6)
    used_boxes = []
    for line in data['lines']:
        a, b = xy(line.get('from')), xy(line.get('to'))
        dx, dy = b[0]-a[0], b[1]-a[1]
        distance = length((dx, dy))
        if distance < 2:
            raise ValueError('辅助线段退化')
        attrs = dict(x1=a[0], y1=a[1], x2=b[0], y2=b[1], stroke=INK, stroke_width=1.6)
        if line.get('dashed') is True:
            attrs['stroke_dasharray'] = '5 4'
        _element(root, 'line', **attrs)
        if line.get('arrow') is True:
            ux, uy = dx/distance, dy/distance
            vertices = [b, (b[0]-9*ux+4*uy, b[1]-9*uy-4*ux), (b[0]-9*ux-4*uy, b[1]-9*uy+4*ux)]
            _element(root, 'polygon', points=' '.join(f'{x:g},{y:g}' for x, y in vertices), fill=INK)
        text = label(line.get('label', ''), 40)
        if text:
            tx, ty = (a[0]+b[0])/2 + (10 if abs(dy)>abs(dx) else 0), (a[1]+b[1])/2-9
            width = sum(10 if ord(c)<128 else 18 for c in text)
            if width > 540:
                raise ValueError('图内标注过长，请在解析中说明')
            tx = max(width/2+3, min(597-width/2, tx))
            used_boxes.append((tx-width/2,ty-18,tx+width/2,ty+3))
            _text(root, tx, ty, text)
    occupied_edges = [(xy(line['from']), xy(line['to'])) for line in data['lines']]
    for polygon in data['polygons']:
        vertices = [xy(name) for name in polygon['points']]
        occupied_edges += list(zip(vertices, vertices[1:]+vertices[:1]))

    def crosses_label(box, a, b):
        left,top,right,bottom = box[0]-2,box[1]-2,box[2]+2,box[3]+2
        if max(a[0],b[0])<left or min(a[0],b[0])>right or max(a[1],b[1])<top or min(a[1],b[1])>bottom:
            return False
        if any(left<=p[0]<=right and top<=p[1]<=bottom for p in (a,b)):
            return True
        def cross(p,q,r):
            return (q[0]-p[0])*(r[1]-p[1])-(q[1]-p[1])*(r[0]-p[0])
        corners=[(left,top),(right,top),(right,bottom),(left,bottom)]
        return any(cross(a,b,c)*cross(a,b,d)<=0 and cross(c,d,a)*cross(c,d,b)<=0
                   for c,d in zip(corners,corners[1:]+corners[:1]))

    for x, y, text in points.values():
        if not text:
            continue
        width = sum(12 if ord(c)<128 else 18 for c in text)
        if width > 540:
            raise ValueError('点标注过长，请在解析中说明')
        offsets = [(8,-9),(8,24),(-width-8,-9),(-width-8,24),(-width/2,-20),(-width/2,34)]
        # Bounded local label search: keep every mathematical point unchanged.
        offsets += [(radius*math.cos(angle)-width/2, radius*math.sin(angle)+6)
                    for radius in (28,40,52) for angle in
                    (0,math.pi/4,math.pi/2,3*math.pi/4,math.pi,5*math.pi/4,3*math.pi/2,7*math.pi/4)]
        choices = []
        for ox, oy in offsets:
            left, baseline = max(3, min(597-width, x+ox)), max(20, min(355, y+oy))
            box = (left, baseline-18, left+width, baseline+3)
            collision = any(box[0]<b[2]+6 and box[2]>b[0]-6 and box[1]<b[3]+6 and box[3]>b[1]-6 for b in used_boxes)
            covers_point = any(left-2<=px<=left+width+2 and baseline-20<=py<=baseline+5
                               for px,py,_ in points.values())
            if collision or covers_point:
                continue
            crossings = sum(crosses_label(box,a,b) for a,b in occupied_edges)
            choices.append((crossings, math.hypot(left+width/2-x,baseline-6-y),left,baseline,box))
            if not crossings:
                break
        if not choices:
            raise ValueError('图形标注过密或与线条重叠，需人工调整')
        crossings, distance, left, baseline, box = min(choices, key=lambda c:(c[0],c[1]))
        if crossings > 2:
            raise ValueError('图形标注无法清晰放置，需人工调整')
        if distance > 32:
            # A short leader associates a displaced label with its original point.
            tx=max(left,min(left+width,x));ty=max(baseline-18,min(baseline,y))
            _element(root,'line',x1=x,y1=y,x2=round(tx,2),y2=round(ty,2),stroke=INK,stroke_width=.7)
        used_boxes.append(box)
        _text(root, left, baseline, text, 'start',halo=bool(crossings))
    # Crop unused canvas space locally, retaining the original text size.
    boxes = [(x,y,x,y) for x,y,_ in points.values()] + used_boxes
    for circle in data['circles']:
        x,y=xy(circle['center']);r=length(vector(circle['center'],circle['through']))
        boxes.append((x-r,y-r,x+r,y+r))
    left=max(0,math.floor(min(b[0] for b in boxes)-12));top=max(0,math.floor(min(b[1] for b in boxes)-12))
    width=min(600,math.ceil(max(b[2] for b in boxes)+12))-left
    height=min(360,math.ceil(max(b[3] for b in boxes)+12))-top
    root.set('viewBox',f'{left} {top} {width} {height}')
    root.set('width',str(width));root.set('height',str(height))
    svg = sanitize_svg(ET.tostring(root, encoding='unicode'))
    if not svg:
        raise ValueError('辅助图未通过安全检查')
    return '<div>' + svg + '<p>辅助示意图：' + html.escape(caption or '按题设及解析关系绘制') + '</p></div>'


def sanitize_svg(source):
    """Accept only our small, inert SVG vocabulary, including on later PDF export."""
    if len(source) > 30000 or '<!' in source or '<?' in source:
        return ''
    try:
        root = ET.fromstring(source)
        nodes = list(root.iter())
        if len(nodes) > 300 or root.tag.split('}')[-1] != 'svg':
            return ''
        attrs = {
            'svg': {'viewBox','width','height','role','aria-label','data-quiz-diagram'},
            'line': {'x1','y1','x2','y2','stroke','stroke-width','stroke-dasharray'},
            'polygon': {'points','fill','stroke','stroke-width'},
            'circle': {'cx','cy','r','fill','stroke','stroke-width'},
            'text': {'x','y','fill','font-size','font-family','text-anchor','stroke','stroke-width','paint-order'},
            'tspan': {'font-style'},
        }
        numeric = {'x','y','x1','y1','x2','y2','cx','cy','r','width','height','stroke-width','font-size'}
        for node in nodes:
            if node.tag.startswith('{') and not node.tag.startswith('{' + SVG_NS + '}'):
                return ''
            tag = node.tag.split('}')[-1]
            if tag not in attrs or (node is not root and tag == 'svg') or set(node.attrib)-attrs[tag]:
                return ''
            if node.text and (tag not in ('text','tspan') and node.text.strip() or len(node.text)>80):
                return ''
            if node.tail and node.tail.strip():
                return ''
            for key, value in node.attrib.items():
                if key in numeric:
                    n = number(float(value))
                    if key == 'font-size' and not 10 <= n <= 24 or key == 'stroke-width' and not 0 < n <= 3:
                        return ''
                elif key in ('fill','stroke') and value not in (INK,'#e2eadf','none') and not (tag=='text' and key=='stroke' and value=='#ffffff'):
                    return ''
                elif key == 'points':
                    values = re.split(r'[ ,]+', value.strip())
                    if not 6 <= len(values) <= 32 or len(values)%2:
                        return ''
                    for coordinate in values:
                        number(float(coordinate))
                elif key == 'viewBox':
                    view=[number(float(v)) for v in value.split()]
                    if len(view)!=4 or not 1<=view[2]<=600 or not 1<=view[3]<=360 or view[0]+view[2]>600 or view[1]+view[3]>360:
                        return ''
                elif key == 'role' and value != 'img':
                    return ''
                elif key == 'aria-label':
                    label(value, 160)
                elif key == 'data-quiz-diagram' and value != '1':
                    return ''
                elif key == 'font-family' and value != 'Times New Roman, SimSun, serif':
                    return ''
                elif key == 'font-style' and value not in ('normal','italic'):
                    return ''
                elif key == 'text-anchor' and value not in ('start','middle','end'):
                    return ''
                elif key == 'paint-order' and value != 'stroke fill':
                    return ''
                elif key == 'stroke-dasharray' and value != '5 4':
                    return ''
            node.tag = '{' + SVG_NS + '}' + tag
        if not root.get('viewBox') or root.get('data-quiz-diagram') != '1':
            return ''
        view=root.get('viewBox').split()
        root.set('width',view[2]);root.set('height',view[3])
        return ET.tostring(root, encoding='unicode')
    except (ValueError, TypeError, ET.ParseError, OverflowError):
        return ''


def extract_safe_svgs(value):
    replacements = []
    prefix = 'QUIZVECTOR' + secrets.token_hex(12)
    def replace(match):
        if '<!DOCTYPE' in value.upper() or '<!ENTITY' in value.upper():
            return ''
        svg = sanitize_svg(match.group())
        if not svg:
            return ''
        token = prefix + str(len(replacements))
        replacements.append((token, svg))
        return token
    return re.sub(r'<svg\b[^>]*>.*?</svg\s*>', replace, value, flags=re.I|re.S), replacements

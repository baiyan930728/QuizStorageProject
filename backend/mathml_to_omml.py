"""Portable native Word equations for the question bank's MathML subset."""
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


def element(name, value=None):
    obj = OxmlElement('m:' + name)
    if value is not None:
        obj.set(qn('m:val'), value)
    return obj


def run(text, italic, color):
    r = element('r')
    props = element('rPr')
    props.append(element('sty', 'i' if italic else 'p'))
    r.append(props)
    style = OxmlElement('w:rPr')
    ink = OxmlElement('w:color')
    ink.set(qn('w:val'), color)
    style.append(ink)
    r.append(style)
    t = element('t')
    t.set(qn('xml:space'), 'preserve')
    t.text = text
    r.append(t)
    return r


PARTS = {
    'mfrac': ('f', 'num', 'den'),
    'msup': ('sSup', 'e', 'sup'),
    'msub': ('sSub', 'e', 'sub'),
    'msubsup': ('sSubSup', 'e', 'sub', 'sup'),
    'mover': ('limUpp', 'e', 'lim'),
    'munder': ('limLow', 'e', 'lim'),
}


def append(parent, node, color):
    tag = node.tag
    if tag in ('math', 'mrow', 'mstyle','mtd'):
        if (node.text or '').strip():
            parent.append(run(node.text, False, color))
        for child in node:
            append(parent, child, color)
            if (child.tail or '').strip():
                parent.append(run(child.tail, False, color))
    elif tag in ('mi', 'mn', 'mo', 'mtext', 'mspace'):
        text = ' ' if tag == 'mspace' else node.text_content()
        parent.append(run(text, tag == 'mi' and node.get('mathvariant') != 'normal', color))
    elif tag in ('mover', 'munder') and len(node) == 2 and node[1].text_content() in ('¯','‾','_','̅'):
        # A digit string with an overbar denotes one number. A stacked limit
        # would put a single short glyph over its centre instead of spanning it.
        obj, props, expr = element('bar'), element('barPr'), element('e')
        props.append(element('pos', 'top' if tag == 'mover' else 'bot'))
        append(expr, node[0], color)
        obj.extend([props,expr])
        parent.append(obj)
    elif tag in PARTS and len(node) == len(PARTS[tag])-1:
        kind, *fields = PARTS[tag]
        obj = element(kind)
        for name, child in zip(fields, node):
            part = element(name)
            append(part, child, color)
            obj.append(part)
        parent.append(obj)
    elif tag == 'msqrt' or (tag == 'mroot' and len(node) == 2):
        obj, degree, expr = element('rad'), element('deg'), element('e')
        if tag == 'msqrt':
            props = element('radPr')
            props.append(element('degHide', '1'))
            obj.append(props)
            for child in node:
                append(expr, child, color)
        else:
            append(degree, node[1], color)
            append(expr, node[0], color)
        obj.extend([degree, expr])
        parent.append(obj)
    elif tag == 'mfenced':
        props = element('dPr')
        for key, value in [('begChr', node.get('open','(')), ('endChr', node.get('close',')')),
                           ('sepChr', node.get('separators', ',')[:1])]:
            props.append(element(key, value))
        obj = element('d')
        obj.append(props)
        for child in node:
            expr = element('e')
            append(expr, child, color)
            obj.append(expr)
        parent.append(obj)
    elif tag == 'mtable':
        obj = element('m')
        for row in node:
            mr = element('mr')
            for cell in row:
                expr = element('e')
                append(expr, cell, color)
                mr.append(expr)
            obj.append(mr)
        parent.append(obj)
    else:
        raise ValueError('公式需要使用图片排版')


def equation(node, color):
    obj = element('oMath')
    append(obj, node, color)
    return obj

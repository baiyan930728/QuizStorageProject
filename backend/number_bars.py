"""Render numeral overlines independently of the installed MathML font."""
import re

# Only add fixed styles after the markup allowlist has removed all input attributes.
_BAR = re.compile(
    r'<mover>\s*(?P<base>(?:<mrow>\s*)?(?:<m(?:n|i|o|text)>[0-9A-Za-z□\s]+</m(?:n|i|o|text)>\s*)+(?:</mrow>\s*)?)'
    r'<mo>\s*([¯‾̅])\s*</mo>\s*</mover>')
_TOP = '<mover style="border-top:0.055em solid currentColor;padding-top:0.07em">'
_MARK = '<mo style="display:none">'
WARNING = '公式仍有无法辨认字形，暂勿入库'


def render(markup):
    def replace(m):
        base = re.sub(r'<mo>□</mo>', '<mtext>□</mtext>', m['base'])
        return _TOP + base + _MARK + m[2] + '</mo></mover>'
    return _BAR.sub(replace, markup)


def unreadable(markup):
    if '�' in markup:
        return True
    if '□' not in markup:
        return False
    # A square counts as a digit slot only inside a marked numeral matching
    # the explicit digit count. Other squares still need manual review.
    source = markup.replace(_TOP, '<mover>').replace(_MARK, '<mo>')
    def mask(m):
        digits = re.sub(r'<[^>]+>|\s+', '', m['base'])
        if not re.fullmatch(r'[0-9□]{2,9}', digits) or digits.count('□') == len(digits):
            return m[0]
        before = re.sub(r'<[^>]+>|\s+', '', source[max(0,m.start()-120):m.start()])
        length = len(digits)
        numeral = '零一二三四五六七八九'[length]
        if re.search(rf'(?<![十百零一二三四五六七八九\d])[{length}{numeral}]位(?:自然数|正整数|整数|数)[：:]?$', before):
            return ''
        return m[0]
    return '□' in _BAR.sub(mask, source)

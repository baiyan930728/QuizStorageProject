"""Conservative, local recognition of common elementary calculation patterns."""
import re
import unicodedata
from travel_structure import TRAVEL, detect_travel

STRUCTURES = {
    'squares': '连续自然数平方和',
    'odd_squares': '连续奇数平方和',
    'cubes': '连续自然数立方和',
    'telescope': '分数裂项',
    'arithmetic': '等差数列求和',
    'difference': '平方差公式',
    'distribute': '乘法分配律',
    **TRAVEL,
}


def normalize(text):
    # Preserve superscripts before NFKC turns 1² into 12.
    text = re.sub(r'\\[()\[\]]','',text)
    text = text.replace('²','^2').replace('³','^3')
    text = unicodedata.normalize('NFKC', text).lower()
    text = re.sub(r'\\(?:cdots|ldots|dots)|\.{2,}|⋯+', '…', text)
    text = re.sub(r'\\(?:times|cdot)|[×·]', '*', text)
    text = re.sub(r'\\(?:left|right|,|;)|\s+', '', text).replace('−','-')
    text = re.sub(r'\\d?frac\{(\d+)\}\{([^{}]+)\}', r'\1/(\2)', text)
    text = text.replace('{','(').replace('}',')')
    text = re.sub(r'\((\d+|[a-z])\)',r'\1',text)
    return re.sub(r'(?<=\d)\((?=\d+\*)', '*(', text)


def progression(values, gap):
    """Require equal differences except for a single omission of whole terms."""
    step = values[1]-values[0]
    if not step:
        return 0
    for i,(a,b) in enumerate(zip(values,values[1:]),1):
        delta=b-a
        if i==gap:
            if delta*step<=0 or delta%step:
                return 0
        elif delta!=step:
            return 0
    return step


def series(expr):
    terms = expr.split('+')
    if len(terms)<3:
        return
    gap = None
    if '…' in terms:
        gap=terms.index('…')
        if gap<2 or gap==len(terms)-1:
            return
        terms.pop(gap)
    for suffix,key in [('^2','squares'),('^3','cubes'),('','arithmetic')]:
        numeric = terms[:-1] if gap and terms[-1]=='n'+suffix else terms
        pattern = r'\d{1,15}'+re.escape(suffix)
        if all(re.fullmatch(pattern,t) for t in numeric):
            step=progression([int(t.split('^')[0]) for t in numeric],gap)
            if key=='squares' and abs(step)==2 and int(terms[0].split('^')[0])%2:
                yield 'odd_squares'
            elif step and (not suffix or abs(step)==1):
                yield key
            return

    # c/(a*b) = c/(b-a) * (1/a - 1/b). Check both sides of the gap.
    pairs = []
    for term in terms:
        m = re.fullmatch(r'(\d{1,15})/\((\d{1,15})\*(\d{1,15})\)',term)
        if not m:
            return
        c,a,b=map(int,m.groups())
        if not min(c,a,b):
            return
        pairs.append((c,min(a,b),max(a,b)))
    step=progression([a for c,a,b in pairs],gap)
    if step and all(c==pairs[0][0] and b-a==abs(step) for c,a,b in pairs):
        yield 'telescope'


def detect(text):
    s = normalize(text[:24000])
    found = set(detect_travel(text))
    if re.search(r'(?:连续的?|前(?:\d{1,15}|n)个|(?:从)?\d{1,15}(?:到|至|~)\d{1,15}(?:之间)?的?(?:所有|各个)?)(?:正)?奇数的?平方(?:的?和|求和)',s) and '非连续' not in s:
        found.add('odd_squares')
    for name,key in [('平方','squares'),('立方','cubes')]:
        if re.search(r'(?:连续(?:的)?(?:自然数|正整数|整数)|(?:从)?\d{1,15}(?:到|至|~)(?:\d{1,15}|n)(?:的)?(?:所有|各个)?(?:自然数|正整数|整数|数)?)(?:的)?'+name+r'(?:的?和|求和)',s):
            found.add(key)
    if '等差数列' in s and re.search('求和|项[的]?和|和是多少',s):
        found.add('arithmetic')
    if '乘法分配律' in s:
        found.add('distribute')
    if '平方差公式' in s:
        found.add('difference')
    if '裂项' in s and ('分数' in s or '/' in s):
        found.add('telescope')
    s = re.sub(r'(?<=\d)(?:的)?平方', '^2', s)
    s = re.sub(r'(?<=\d)(?:的)?立方', '^3', s)
    s = re.sub(r'(?<=\^2)(?:一直|依次)?加到(?=\d+\^2)', '+…+', s)
    s = re.sub(r'(?<=\d)…', '+…', s)
    s = re.sub(r'…(?=\d)', '…+', s)
    for expr in re.findall(r'[a-z0-9.+*/^()…-]+',s):
        if expr.startswith('(') and expr.endswith(')') and expr.count('(')==1:
            expr = expr[1:-1]
        found.update(series(expr))
        for group in re.findall(r'\(([^()]+)\)',expr):
            found.update(series(group))
        if re.fullmatch(r'(\d+|[a-z])\^2-(\d+|[a-z])\^2',expr):
            found.add('difference')
        if re.fullmatch(r'\((\w+)\+(\w+)\)\*?\(\1-\2\)',expr):
            found.add('difference')
        m = re.fullmatch(r'(\w+)\*(\w+)[+-](\w+)\*(\w+)',expr)
        if m and set(m.groups()[:2]).intersection(m.groups()[2:]):
            found.add('distribute')
        if re.fullmatch(r'\w+\*\(\w+[+-]\w+\)|\(\w+[+-]\w+\)\*\w+',expr):
            found.add('distribute')
    return [k for k in STRUCTURES if k in found]

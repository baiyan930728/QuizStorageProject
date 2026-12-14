"""Content-first intake policy, isolated from the default exam transcription."""
from copy import deepcopy
import html
import re

MODE = 'content_only'

# Only explicit textbook labels at the beginning, never ordinary question numbers.
_LABEL = re.compile(
    r'^\s*[【\[（(]?\s*(?:课后练习|随堂练习|变式训练|例题|练习题|练习|习题|例)\s*'
    r'[（(]?\s*(?:[0-9０-９]{1,3}|[一二三四五六七八九十百]{1,5})\s*[）)]?'
    r'(?:\s*[】\]]|(?=[\s：:、.．。\n]|$))\s*[：:、.．。]?\s*')
_TOKENS = re.compile(r'<[^>]*>|&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);|[^<&]+|[<&]')
_EMPTY = re.compile(r'<(p|div|span|strong|b|em|i|math|mrow|mi|mn|mtext)\b[^>]*>\s*</\1>', re.I)


def clean_question(item):
    """Remove an external material label without rewriting HTML or math content.

    Keep the original label as source metadata, and leave all positional IDs intact.
    This also works for previously cached pages and model-corrected draft stems.
    """
    if item.get('mode') != MODE:
        return dict(item)
    stem = item.get('stemHtml', '')
    if not isinstance(stem, str):
        return dict(item)
    visible, positions = [], []
    for token in _TOKENS.finditer(stem):
        raw = token[0]
        if raw.startswith('<'):
            if re.match(r'</(?:p|div)\s*>|<br\b', raw, re.I):
                visible.append('\n'); positions.append(None)
        else:
            for index, char in enumerate(html.unescape(raw)):
                visible.append(char)
                # Entity characters map to the whole entity, literal text one by one.
                positions.append((token.start(), token.end()) if raw.startswith('&')
                                 else (token.start()+index, token.start()+index+1))
        if len(visible) >= 160:
            break
    text = ''.join(visible)
    match = _LABEL.match(text)
    if not match or not text[match.end():].strip():
        return dict(item)  # Never turn a label-only extraction into an empty question.
    ranges = sorted(set(p for p in positions[:match.end()] if p))
    result, start = [], 0
    for left, right in ranges:
        if left < start:
            continue
        result.append(stem[start:left]); start = right
    result.append(stem[start:])
    cleaned = ''.join(result)
    # Remove only the empty wrappers left by deleting the prefix, preserving the body.
    first_body = next(p[0] for char, p in zip(visible[match.end():], positions[match.end():])
                      if p and not char.isspace())
    prefix_end = first_body - sum(right-left for left, right in ranges if right <= first_body)
    prefix, body = cleaned[:prefix_end], cleaned[prefix_end:]
    for _ in range(16):
        fresh = _EMPTY.sub('', prefix)
        if fresh == prefix:
            break
        prefix = fresh
    cleaned = prefix + body
    out = dict(item)
    out['stemHtml'] = cleaned
    out['originalQuestionLabel'] = match[0].strip().strip('：:、.．。').strip()
    return out


def prompt(page, ocr):
    from watermarks import RULE, clean_text
    return (
        '你正在从小学数学教材、讲义或题目资料逐页录题，不是在整理一张连续编号试卷。'
        '以附件页面为准，OCR仅辅助。按完整题意和阅读顺序分别提取每一道独立例题、练习题或无编号题。'
        '每讲、每节及例题/练习的编号可重复或不连续，不要求题号。仅将清晰可见的独立题印刷数字题号（如3、至20、）照录到number，题干不重复写该题号；无编号、模糊或例题/练习栏目编号填0，禁止自行按顺序补号。parentNumber、subNumber均填0；'
        '“例题1”“练习1”等外层栏目编号只记录在section中，不写入stemHtml；'
        '题内（1）（2）等相关小问编号必须保留。section保留可见的完整讲次、节标题与例题/练习环节，未见标题留空，不猜造。'
        '同一道题的相关小问保留在一起，互不依赖的题各自提取；题目跨页不能因没有题号而拆成新题。'
        '只提取题目与必要材料、选项、图表，不把目录、知识讲解、页眉页脚、示范解答、答案或解析当题干。'
        '如果本页全是讲解、答案、封面或空白，questions返回空数组，所有continuation字段为空字符串、空数组或0。'
        '只有页首确实承接上一页未结束题干或其题图时才填写continuationHtml/Box/FigureBox；'
        '没有明确续题依据时不要把开头的讲解并入上一题；无法确定边界时在notes说明并标低置信度。'
        'continuationNumber始终填0；可确认的续题讲次写continuationSection，否则留空。'
        '每题完整文字用简单HTML；公式、分数、方程、比例和几何符号用MathML，不允许方框乱码或补造条件。'
        'box=[左,上,右,下]为0到1的比例坐标，完整包含题干、选项、公共材料及必要题图，不含相邻题和解答。'
        'figureBox只框题图或表格，保留全部点名、单位、箭头、图注；没有则空数组。续题图同样完整框出。'
        '置信度用high/medium/low。不求解题目，不生成答案。页码为'+str(page)+'。'
        + RULE + '\nOCR辅助文本：\n' + clean_text(ocr)[:18000]
    )


def parse(data):
    from page_transcription import parse_page
    if not isinstance(data, dict) or not isinstance(data.get('questions'), list):
        raise ValueError('资料录题结果格式无效')
    normalized = deepcopy(data)
    for item in normalized['questions']:
        if not isinstance(item, dict):
            raise ValueError('资料题目格式无效')
        # Identity comes from source position/content even if a model retained a printed label.
        for field in ('number', 'parentNumber', 'subNumber'):
            if type(item.get(field, 0)) is not int or not 0 <= item.get(field, 0) <= 999:
                raise ValueError('资料题目参考编号无效')
            item[field] = 0
    if not normalized['questions'] and not any(normalized.get(k) for k in
            ('continuationHtml', 'continuationBox', 'continuationFigureBox')):
        # Empty/non-question pages are valid here, never in the exam path.
        return []
    from paper_structure import printed_label
    items = parse_page(normalized)
    # Keep the optional printed number out of identity, continuity and answer matching.
    for item, raw in zip(items[len(items)-len(data['questions']):], data['questions']):
        if raw.get('number'):
            item['originalQuestionLabel'] = str(raw['number'])
            item['stemHtml'] = re.sub(r'^(\s*<p>)\s*'+str(raw['number'])+r'(?:、|[.．](?!\d))\s*',
                                      r'\1', item['stemHtml'], count=1)
        else:
            label = re.search(r'(?:例题|练习题?|习题|例)\s*[0-9０-９一二三四五六七八九十百]+(?=[】\]]?[：:]?$)', raw.get('section',''))
            if label:
                item['originalQuestionLabel'] = label[0]
    result = [clean_question({**item, 'mode': MODE}) for item in items]
    for item in result:
        if item.get('originalQuestionLabel'):
            item['printedLabel'] = printed_label(item)
    return result

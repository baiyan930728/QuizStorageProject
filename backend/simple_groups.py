"""Only batch independently checkable, single-expression arithmetic questions."""
import ast
import html
import os
import re
import xml.etree.ElementTree as ET


class GroupRetryError(RuntimeError):
    pass


def enabled(name):
    return os.environ.get(name, '1').lower() not in ('0', 'off', 'false')


def expression(markup):
    matches = re.findall(r'<math\b[^>]*>.*?</math>', markup, re.S)
    if len(matches) != 1:
        return None
    outside = html.unescape(re.sub('<[^>]+>', '', markup.replace(matches[0], '')))
    if re.sub(r'[计算求值答案：:。=\s]', '', outside):
        return None
    def convert(node):
        tag = node.tag.split('}')[-1]
        if tag == 'mn' and re.fullmatch(r'\d+(?:\.\d+)?', node.text or ''):
            return node.text
        if tag == 'mo':
            value = (node.text or '').strip().translate(str.maketrans({'×':'*', '÷':'/', '−':'-', '（':'(', '）':')', '［':'(', '］':')', '[':'(', ']':')'}))
            if value in ('+', '-', '*', '/', '(', ')'):
                return value
        if tag in ('math', 'mrow', 'mstyle'):
            parts = []
            for i, child in enumerate(node):
                if i and node[i-1].tag.split('}')[-1] == 'mn' and re.fullmatch(r'\d+', node[i-1].text or '') and child.tag.split('}')[-1] == 'mfrac':
                    parts[-1] = '(' + parts[-1] + '+' + convert(child) + ')'
                else:
                    parts.append(convert(child))
            return ''.join(parts)
        if tag == 'mfrac' and len(node) == 2:
            return '(' + convert(node[0]) + ')/(' + convert(node[1]) + ')'
        if tag == 'msup' and len(node) == 2:
            base, power = convert(node[0]), convert(node[1])
            if not re.fullmatch(r'\d{1,4}', base) or not re.fullmatch(r'[0-6]', power):
                raise ValueError('power is not a simple arithmetic task')
            return '(' + base + ')**(' + power + ')'
        if tag == 'mfenced' and node.get('open', '(') == '(' and node.get('close', ')') == ')' and len(node) == 1:
            return '(' + convert(node[0]) + ')'
        raise ValueError('unsupported arithmetic')
    try:
        result = convert(ET.fromstring(matches[0]))
        tree = ast.parse(result, mode='eval')
        if len(list(ast.walk(tree))) > 60:
            return None
        from math_check import _value
        _value(tree.body)  # Same bounded arithmetic subset as the independent checker.
        return result
    except (ValueError, SyntaxError, ET.ParseError, TypeError, ZeroDivisionError):
        return None


def eligible(draft):
    return (draft.get('mode') != 'inline_handwritten'
            and draft.get('transcriptionConfidence') == 'high'
            and not draft.get('figureHtml') and not draft.get('continuationPageImage')
            and not draft.get('warnings') and not draft.get('singleRetryReason')
            and (draft.get('mode') != 'paired' or draft.get('answerPairConfidence') == 'high')
            and expression(draft.get('stemHtml', '')) is not None)


def group_drafts(items, get_data=lambda x: x, retry=False):
    try:
        size = max(1, min(3, int(os.environ.get('QUIZ_CODEX_SIMPLE_GROUP_SIZE', '1'))))
    except ValueError:
        size = 1
    if size == 1 or retry:
        return [[item] for item in items]
    groups = []
    for item in items:
        data = get_data(item)
        previous = get_data(groups[-1][-1]) if groups else None
        if not retry and size > 1 and eligible(data) and groups and len(groups[-1]) < size and eligible(previous) and previous.get('page') == data.get('page'):
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups


def check_group(results, drafts):
    """Never trust a model's self-chosen check expression as the only batch check."""
    if len(drafts) < 2:
        return
    by_id = {r['draftId']: r for r in results}
    for draft in drafts:
        check_simple_result(by_id.get(draft['id'], {}), draft)


def check_simple_result(result, draft):
    from math_check import verify
    source = expression(draft['stemHtml'])
    answer = expression(result.get('answerHtml', ''))
    if answer is None:
        plain = html.unescape(re.sub('<[^>]+>', '', result.get('answerHtml', ''))).strip()
        if re.fullmatch(r'[+-]?\d+(?:\.\d+)?(?:/\d+)?', plain):
            answer = plain
    rewritten = expression(result.get('stemHtml', ''))
    if (result.get('confidence') != 'high' or result.get('symbolicCheck') is not True
            or not result.get('analysisHtml', '').strip() or not source or not answer or not rewritten
            or verify(source, answer) is not True
            or ast.dump(ast.parse(source, mode='eval')) != ast.dump(ast.parse(rewritten, mode='eval'))):
        raise GroupRetryError('合并结果未通过原题独立核算，拆回单题后台复核')
    result['stemHtml'] = draft['stemHtml']

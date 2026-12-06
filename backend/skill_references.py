"""Small, optional excerpts from the local olympiad skill; never model calls."""
from functools import lru_cache
import html
import os
from pathlib import Path
import re

REFERENCES = Path.home() / '.codex/skills/olympiad-math/references'
POLICY = ('按需奥数参考（仅作候选，先核对条件和教学进度；不改变正确的参考主解，不强求巧解或配图；'
          '分类以本题所求、实际方法及完整数据库目录为准，可多标签；例题不是本题答案。'
          '只用所附摘录，不为补充资料扫描其他技能文件或额外发起模型调用）：\n')

# Literal cues select potential method families, never the final classification.
CARD_CUES = {
    1: ('相同的', '每人至少', '非负整数解', '正整数解', '不记顺序', '不区别顺序', '不区分顺序', '数组', '可以重复'),
    2: ('简便计算', '巧算', '速算', '求和', '裂项', '凑整', '公因数', '9999'),
    3: ('比较大小', '从大到小', '整数部分', '估算', '取值范围', '放缩'),
    4: ('鸡兔', '盈亏', '等量代换', '如果全是', '答对', '答错'),
    5: ('工程', '合作', '注满', '放空', '牛吃草', '年龄', '浓度', '加盐', '加水', '蒸发'),
    6: ('相遇', '追及', '相向', '同向', '往返', '平均速度', '顺水', '逆水', '发车', '过桥', '车长', '隧道'),
    7: ('面积', '阴影', '中点', '对角线', '平行', '梯形', '割补', '周长'),
    8: ('整除', '余数', '个位数字', '质数', '约数', '进制', '倒序'),
    9: ('保证', '无论怎样', '轮流', '必胜', '最不利', '最坏', '最大积', '乘积最大'),
    10: ('线段图', '示意图', 'S-T', '辅助线', '延长', '树形图'),
}
BOUNDARY_CUES = {
    '一': ('排列组合', '选法'), '二': ('相同', '不同的', '数组', '分堆', '分组'),
    '三': ('平均',), '四': ('工作量', '工程', '加工', '分工'),
    '五': ('重叠', '容斥'), '六': ('数列', '求和', '裂项'),
    '七': ('全书', '单位', '量率'), '八': ('保证', '至少'),
    '九': ('方程', '列式'), '十': ('周期', '星期', '幂'),
    '十一': ('相遇', '速度比', '变速', '路程-时间'),
    '十二': ('材料', '统计表', '统计图', '购票须知'),
}


@lru_cache(maxsize=16)
def _read(path, modified, size):
    # Reject unexpectedly huge resources rather than reading/truncating conditions.
    if size > 128_000:
        return ''
    with Path(path).open(encoding='utf-8') as source:
        text = source.read(40_001)
    return text if len(text) <= 40_000 else ''


def _document(name):
    path = REFERENCES / name
    try:
        stat = path.stat()
        return _read(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, UnicodeError):
        return ''


def _sections(text):
    return [(m[1].strip(), m[2].strip()) for m in
            re.finditer(r'^## ([^\n]+)\n(.*?)(?=^## |\Z)', text, re.M | re.S)]


def _cards(text, query):
    candidates = []
    for title, body in _sections(text):
        number = re.match(r'卡\s*(\d+)\b', title)
        if not number:
            continue
        number = int(number[1])
        score = sum(cue.lower() in query for cue in CARD_CUES.get(number, ()))
        if not score:
            continue
        if number == 1 and score == 1 and '相同的' in query:
            # Merely identical objects do not imply an allocation/counting task.
            continue
        fields = dict(re.findall(r'^- \*\*([^*\n]+)\*\*[：:]([^\n]+)', body, re.M))
        # Conditions are atomic: never send a bare formula without its caveats.
        required = ('适用前提', '禁用情形', '摘要')
        if not all(fields.get(key) for key in required):
            continue
        keys = required + ('必须标注和核验',)
        snippet = title + '\n' + '\n'.join(key + '：' + fields[key].strip() for key in keys if fields.get(key))
        teaching = re.findall(r'^\*\*(?:适合年级|推荐结果)\*\*[^\n]+', body, re.M)
        if teaching:
            snippet += '\n' + '\n'.join(teaching)
        candidates.append((score, number, snippet))
    return [item[2] for item in sorted(candidates, key=lambda item: (-item[0], item[1]))[:2]]


def _pitfall(text, query, topics):
    candidates, primary = [], ''
    for line in text.splitlines():
        if line.startswith('### '):
            primary = line[4:].strip()
        match = re.match(r'- \*\*([^*\n]+)\*\*[：:](.+)', line)
        if not match:
            continue
        names = [name.strip().lower() for name in match[1].split('/')]
        score = sum(len(name) for name in names if name and name in query)
        if score:
            candidates.append((score, primary in topics, '易错点（' + primary + '）' + line[2:]))
    return max(candidates, key=lambda item: (item[0], item[1]))[2] if candidates else ''


def _boundary(text, query):
    candidates = []
    for title, body in _sections(text):
        key = title.split('、', 1)[0]
        score = sum(cue.lower() in query for cue in BOUNDARY_CUES.get(key, ()))
        if score:
            candidates.append((score, title, body))
    if not candidates:
        return ''
    # Skip long sections instead of splitting a comparison table or its conditions.
    for _, title, body in sorted(candidates, key=lambda item: (-item[0], item[1])):
        snippet = '分类边界参考：' + title + '\n' + body
        if len(snippet) <= 650:
            return snippet
    return ''


def reference_context(drafts):
    if os.environ.get('QUIZ_OLYMPIAD_REFERENCES', '1').lower() in ('0', 'off', 'false'):
        return ''
    try:
        limit = max(0, min(2000, int(os.environ.get('QUIZ_OLYMPIAD_REFERENCE_MAX_CHARS', '1400'))))
    except ValueError:
        limit = 1400
    if limit < len(POLICY) + 100:
        return ''
    query = html.unescape(re.sub('<[^>]+>', '', ' '.join(
        str(d.get(key, ''))[:6000] for d in drafts for key in ('stemHtml', 'rawText'))))[:18000].lower()
    if not query.strip():
        return ''
    topics = {d.get('topic') for d in drafts if isinstance(d.get('topic'), str)}
    cards = _cards(_document('clever-cards.md'), query)
    pitfall = _pitfall(_document('pitfalls.md'), query, topics)
    boundary = _boundary(_document('tagging.md'), query)
    # One method first; retain room for a boundary/pitfall before a second method.
    candidates = cards[:1] + [pitfall, boundary] + cards[1:]
    result, selected = POLICY, False
    for snippet in candidates:
        if snippet and len(result) + len(snippet) + 2 <= limit:
            result += snippet + '\n\n'
            selected = True
    return result.rstrip() if selected else ''

"""Budgeted method hints and optional solution material in the existing call."""
from functools import lru_cache
import os
from pathlib import Path
import re

from analysis_diagrams import render_diagram
from math_check import verify

METHODS = Path.home() / '.codex' / 'skills' / 'olympiad-math' / 'references' / 'solution-methods.md'


def enabled(name):
    return os.environ.get(name, '1').lower() not in ('0','off','false')


@lru_cache(maxsize=4)
def _sections(path, modified):
    text = Path(path).read_text(encoding='utf-8')[:12000]
    return {m[0]: m[1].strip() for m in re.findall(r'## ([A-L])\.[^\n]*\n(.*?)(?=\n## |\Z)', text, re.S)}


def method_context(drafts):
    text = re.sub('<[^>]+>', '', ' '.join(str(d.get(k,''))[:8000] for d in drafts for k in ('stemHtml','rawText','topic')))
    cues = [('H', ('多少种','多少组','计数','数组','排列','排列组合','不区分顺序','三角形个数')),
            ('J', ('三角形','几何','阴影','圆','面积','周长')),
            ('F', ('行程','相遇','追及','工程','浓度','购物','价格')),
            ('G', ('整除','余数','数论','质数','约数')),
            ('I', ('周期','操作','规律','博弈','策略','逻辑','不变量','染色')),
            ('E', ('比例','速度比','份数','百分数')),
            ('A', ('计算','巧算','求值','分数','裂项','化简')),
            ('D', ('方程','未知数','等量'))]
    selected = sorted(((sum(word in text for word in words), key) for key, words in cues), reverse=True)
    keys = [key for score,key in selected if score][:2]
    try:
        sections = _sections(str(METHODS), METHODS.stat().st_mtime_ns)
    except OSError:
        sections = {}
    parts = [sections[key][:380] for key in keys if key in sections]
    if 'H' in keys:
        parts.append('计数补充：允许重复且不计顺序时，可考虑把一组数对应到各数字出现次数，再用记号与隔板表示次数分配；相邻隔板表示该类出现零次。只有能解释一一对应且适龄时才补充，不机械套用。')
    return '\n'.join(parts)[:900]


def prompt_guidance(drafts, *, route=None):
    from simple_groups import expression
    pure_calculation = bool(drafts) and all(expression(d.get('stemHtml','')) is not None for d in drafts)
    policy = ('先给出一份完整、清楚、适龄的基础解法，analysisHtml只放主解。'
              '有可辨认且正确的答案卷时，主解继续优先沿用原思路，不因追求巧妙替换原方法。'
              '在当前解题过程内最多比较两个自然想到的候选；仅当另一方法明显更简洁、容易讲清且可核验时，'
              '在alternativeHtml补充一种简便思路，最多三个短段，不重复主解；否则返回空字符串。'
              '基础解法本身已简洁时不强行凑第二种。不得为寻找巧解额外搜索或做长时间试验。'
              '补充思路中的数学表达仍用MathML；alternativeCheckExpression和alternativeCheckResult填写独立核验式与同一最终结果，'
              '规则与主解核验字段相同，无法自动核验时留空并写明疑点。methodUsed仍表示主解来源。')
    if not enabled('QUIZ_SOLUTION_ALTERNATIVES'):
        policy += '本次关闭补充解法，alternativeHtml及两个alternativeCheck字段必须为空字符串。'
    if route and enabled('QUIZ_ANALYSIS_DIAGRAMS'):
        policy += ('接送方法仅是候选。先独立核对人数、速度、交接方式、时间和目标，不能为套用例题补条件。'
                   '条件不符时自行解题并将analysisDiagram设为null。符合时按教研行程图格式给出与主解一致的数据，禁止直接输出SVG。')
    elif enabled('QUIZ_ANALYSIS_DIAGRAMS') and not pure_calculation:
        policy += ('必要时用analysisDiagram提供一幅解析辅助图，原题没有图也可画；纯计算或文字已清楚时返回null。'
                   '辅助图只服务解题，不改题干，不替代原卷图；严禁直接在HTML中返回SVG、图片或绘图代码。'
                   '对象字段为caption、basis、points:[{id,x,y,label}]、lines:[{from,to,label,dashed,arrow}]、'
                   'polygons:[{points:[点ID],shade}]、circles:[{center,through}]、constraints:[{type,points:[点ID]}]，不用的数组为空。'
                   '画布600乘360，点坐标x在20至580、y在20至330；'
                   '点id用A等几何点名或p1等辅助ID，label为点名/对象标注，线label可写长度或方向说明。'
                   'circles的center和through均为点ID；polygons按顶点顺序，shade表示阴影。'
                   'lines可用dashed辅助线、arrow方向箭头。basis简述依据，caption简短说明图意。'
                   '不得凭外观新增相等或垂直等条件，辅助关系必须来自题设或已证推论，并在解析讲清。'
                   '线段图表达份数或数量比例时应按比绘制；若不按比例，caption必须注明示意图非按比例绘制。'
                   'constraints列出所用共线collinear、平行parallel、垂直perpendicular、等长equalLength、中点midpoint关系；'
                   '共线/中点用3个点ID（中点为第三个），其余用4个点ID表示两线段。'
                   '解析若新设点名、取中点、作辅助线或用新增交点推理，必须尽可能在同次输出的辅助图标出这些点和线，点名与文字一致；不能只在文字设点而图中缺失。'
                   '几何点和必要的长度、单位、方向必须标清。只画一幅，最多24点40线；复杂到无法可靠表达就返回null并在notes提示人工补图，不延长求解。')
    else:
        policy += ('本题为纯计算，不需要辅助图，analysisDiagram必须为null。' if pure_calculation
                   else '本次关闭辅助图，analysisDiagram必须为null。')
    hints = method_context(drafts)
    from skill_references import reference_context
    reference = reference_context(drafts)
    return (policy + ('\n按题型选取的olympiad-math方法参考：\n'+hints if hints else '')
            + ('\n' + reference if reference else ''))


def enhance_solution(item, *, route=None):
    """Optional failures must never throw away a valid basic explanation."""
    from codex_assist import safe_markup
    base = item['analysisHtml']
    drawing = item.pop('analysisDiagram', None)
    extra = item.pop('alternativeHtml', '')
    check = item.pop('alternativeCheckExpression', '')
    result = item.pop('alternativeCheckResult', '')
    notes = []
    if not re.sub('<[^>]*>', '', base).strip():
        return item  # An optional diagram/method cannot replace a missing basic explanation.
    if route and drawing is not None and enabled('QUIZ_ANALYSIS_DIAGRAMS') and '<svg' not in base:
        from travel_diagram import drawing as draw_route
        try:
            if not isinstance(drawing,dict) or 'route' not in drawing:
                raise ValueError('缺少分段数值')
            base += draw_route(drawing,route)
            item['analysisDiagramStatus']='rendered'
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError) as error:
            notes.append('接送线段图待复核，'+str(error)[:80])
            item['analysisDiagramStatus']='needs_review'
        drawing=None
    if drawing is not None and enabled('QUIZ_ANALYSIS_DIAGRAMS'):
        try:
            base += render_diagram(drawing)
            item['analysisDiagramStatus'] = 'rendered'
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as error:
            item['analysisDiagramStatus'] = 'needs_review'
            notes.append('辅助图未通过本地检查，已保留文字解析，需人工补图：'+str(error)[:120])
            base += '<p>辅助图待人工补充核对。</p>'
    if extra and enabled('QUIZ_SOLUTION_ALTERNATIVES'):
        if not isinstance(extra, str) or len(extra)>4000:
            notes.append('补充思路格式异常，已保留基础解法。')
        else:
            alternate_check = verify(check, result) if isinstance(check,str) and isinstance(result,str) else False
            same_result = verify(result, item.get('checkResult','')) if isinstance(result,str) else False
            if item.get('symbolicCheck') is False or alternate_check is False or same_result is False:
                notes.append('补充思路核算不一致，已舍弃补充并保留基础解法，请人工复核。')
            else:
                extra = safe_markup(extra)
                if re.sub('<[^>]*>', '', extra).strip() and extra != item['analysisHtml']:
                    base += '<p><strong>简便思路（补充）</strong></p>' + extra
                    item['alternativeCheck'] = alternate_check
                    if alternate_check is not True or same_result is not True:
                        notes.append('补充思路未完成独立符号核验，请人工核对。')
    item['analysisHtml'] = safe_markup(base, allow_diagrams=True)
    if notes:
        item['notes'] += '；' + '；'.join(notes)
    return item

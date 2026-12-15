"""Optional AI suggestions for a reviewed OCR draft.

Set OPENAI_API_KEY and QUIZ_AI_MODEL on the server. The API output always stays
in the draft queue and never bypasses administrator review.
"""
from __future__ import annotations

from taxonomy import CLASSIFICATION_RULE
from tag_catalog import allowed_names, prompt_catalog, CLASSIFICATION_GUIDANCE
from tag_reference import reference_context, POLICY as TAG_REFERENCE_POLICY

import base64
import ast
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import sympy


def available() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY") and os.environ.get("QUIZ_AI_MODEL"))


def check_arithmetic(expression: str, expected: str) -> str:
    if not expression or not expected or len(expression) > 160 or not re.fullmatch(r"-?\d+(?:/\d+|\.\d+)?", expected):
        return "未提供可核算的纯数字算式"
    def evaluate(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return sympy.Rational(str(node.value))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -evaluate(node.operand)
        if isinstance(node, ast.BinOp):
            left, right = evaluate(node.left), evaluate(node.right)
            if isinstance(node.op, ast.Add): return left + right
            if isinstance(node.op, ast.Sub): return left - right
            if isinstance(node.op, ast.Mult): return left * right
            if isinstance(node.op, ast.Div): return left / right
            if isinstance(node.op, ast.Pow) and right.q == 1 and abs(right.p) <= 10: return left ** right.p
        raise ValueError("算式含不支持的符号")
    try:
        actual = evaluate(ast.parse(expression, mode="eval").body)
        return "算术核对一致" if sympy.simplify(actual - sympy.Rational(expected)) == 0 else "算术核对不一致，需人工复核"
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError):
        return "未能独立核算，请人工复核"


def suggest(draft: dict, image: Path | None = None, tag_names: list[str] | None = None,
            answer_image: Path | None = None, tag_catalog=None) -> dict:
    from solution_enhancements import prompt_guidance, enhance_solution
    from codex_assist import safe_markup
    from math_check import verify
    if not available():
        raise ValueError("尚未配置 AI：请在服务器环境设置 OPENAI_API_KEY 和 QUIZ_AI_MODEL")
    import inline_handwriting
    same_paper = draft.get("mode") == inline_handwriting.MODE
    has_reference = bool(draft.get("answerReference") or answer_image)
    classification_reference=reference_context([draft],tag_catalog) if tag_catalog is not None else ''
    import teaching
    detail = teaching.match(tag_catalog, [draft], classification_reference)
    if detail:
        tag_catalog.trace = detail
    prompt = (
        "你是小学奥数题库审题助手。题干文本可能来自 OCR，原图仅用于核对。"
        "请识别题干是否完整、提出八大类之一的分类、难度，并按小学奥数常见方法写答案和解析。"
        "严格参照 olympiad-math 解题规范：辨别已知、所求、单位、限制，选适龄且符合训练目标的方法；解释关键关系，核对边界、单位与答案。"
        "先整理已知、所求与单位，选适合小学五年级的解法。应用题优先算术法，需要时补充方程法。浓度问题优先用浓度三角等适龄方法。"
        "解析直接连贯书写，不使用第一步、第二步等标题；说明关键关系为什么成立，并代回检验。"
        "解析按关键关系、计算、结论分成简短的 <p> 段落，段落之间自然换行；较长的式子单独成段，禁止把整篇解析挤成一行。"
        "几何题根据文字条件和原图核对点名与拓扑；不确定时不要猜。"
        "所有数学表达式使用完整 MathML，文字使用普通 HTML 文本。"
        "只返回 JSON 对象，字段为 topic,secondaryTags,difficulty,stemHtml,answerHtml,analysisHtml,handwrittenMethod,methodUsed,methodDecision,notes,checkExpression,checkResult,alternativeHtml,alternativeCheckExpression,alternativeCheckResult,analysisDiagram。"
        + prompt_guidance([draft],route=(detail or {}).get('route')) + (detail['context'] if detail else '') +
        "secondaryTags 仅从已有标签中选；若答案是纯数字，可给出一个只含数字与+-*/()的核算式及其纯数字结果。"
        "若题干或图形不足以求解，答案与解析返回空字符串，并在 notes 说明需要人工复核。"
        + CLASSIFICATION_RULE +
        "topic 只能是计算、几何、行程、数论、计数、组合、应用题、材料题。"
        + (inline_handwriting.SOLVE_RULE if same_paper else "答案卷存在时，默认沿用答案卷的解题思路，目标是在至少95%的可辨认且正确的题目中保留该思路。"
           "你的主要工作是识别手写/印刷答案、补充省略的推导、规范数学表达和独立核算。"
           "只有思路无法辨认、与题设冲突或数学上错误时才改用独立解法；methodUsed 填 reference 或 independent，methodDecision 必须说明是否沿用及改用原因。"
           "如果答案卷结果有误而方法可用，沿用方法、纠正计算并说明。不得为了达到比例而保留错误方法。"
           "题目卷存在时，stemHtml 必须留空，绝不改写题干。"
           if has_reference else "没有答案卷时独立生成适龄解法，methodUsed 填 independent，methodDecision 写“独立生成”。")
        + ("仅有答案卷：仅在答案页明确写出完整题干时才填写 stemHtml，否则留空并提示管理员补题干。"
           if draft.get("mode") == "answer_only" else "")
        + CLASSIFICATION_GUIDANCE + "已有二级标签：" + (json.dumps(prompt_catalog(tag_catalog),ensure_ascii=False) if tag_catalog is not None else "、".join(tag_names or [])[:3000])
        + (TAG_REFERENCE_POLICY+'\n相关分类参考：'+classification_reference if classification_reference else '')
        + "。题目卷文本：\n" + (draft.get("rawText", "")[:14000] if draft.get("mode") != "answer_only" else "（无题目卷）")
        + "\n答案卷识别文字：\n" + draft.get("answerReference", "")[:14000]
    )
    content = [{"type": "input_text", "text": prompt}]
    if image and image.is_file() and image.stat().st_size < 12 * 1024 * 1024:
        content.append({"type": "input_image", "image_url": "data:image/png;base64," + base64.b64encode(image.read_bytes()).decode()})
    if answer_image and answer_image.is_file() and answer_image.stat().st_size < 12 * 1024 * 1024:
        content.append({"type": "input_text", "text": "以下图片来自答案卷，请据此识别原解析的思路，不要用它覆盖题目卷题干。"})
        content.append({"type": "input_image", "image_url": "data:image/png;base64," + base64.b64encode(answer_image.read_bytes()).decode()})
    payload = {"model": os.environ["QUIZ_AI_MODEL"], "input": [{"role": "user", "content": content}], "store": False}
    request = Request("https://api.openai.com/v1/responses", data=json.dumps(payload).encode(), method="POST",
                      headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=120) as response:
            result = json.load(response)
    except HTTPError as error:
        raise ValueError(f"AI 服务返回 HTTP {error.code}") from error
    except (URLError, TimeoutError) as error:
        raise ValueError("AI 服务暂时不可用") from error
    text = "".join(part.get("text", "") for item in result.get("output", []) for part in item.get("content", []) if part.get("type") == "output_text")
    if text.startswith("```"):
        text = text.strip().strip("`").removeprefix("json").strip()
    try:
        suggestion = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError("AI 返回格式无效，请人工编辑") from error
    if not isinstance(suggestion, dict) or suggestion.get("topic") not in ("计算", "几何", "行程", "数论", "计数", "组合", "应用题", "材料题"):
        raise ValueError("AI 分类无效，请人工编辑")
    result = {key: suggestion.get(key, "") if isinstance(suggestion.get(key, ""), str) else "" for key in ("topic", "difficulty", "stemHtml", "answerHtml", "analysisHtml", "handwrittenMethod", "methodDecision", "notes")}
    result["methodUsed"] = suggestion.get("methodUsed") if suggestion.get("methodUsed") in ("reference", "independent") else "unclear"
    allowed=allowed_names(tag_catalog,suggestion['topic']) if tag_catalog is not None else set(tag_names or [])
    result["secondaryTags"] = list(dict.fromkeys(tag for tag in suggestion.get("secondaryTags", []) if isinstance(tag, str) and tag in allowed))[:5] if isinstance(suggestion.get("secondaryTags", []), list) else []
    result["mathCheck"] = check_arithmetic(str(suggestion.get("checkExpression", "")), str(suggestion.get("checkResult", "")))
    for field in ('stemHtml','answerHtml','analysisHtml'):
        result[field] = safe_markup(result[field], allow_diagrams=(field == 'analysisHtml'))
    for field in ('checkExpression','checkResult','alternativeHtml','alternativeCheckExpression','alternativeCheckResult','analysisDiagram'):
        result[field] = suggestion.get(field, None if field == 'analysisDiagram' else '')
    result['symbolicCheck'] = verify(str(result['checkExpression']), str(result['checkResult']))
    enhance_solution(result,route=(detail or {}).get('route'))
    return result

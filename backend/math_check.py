"""Evaluate a small, safe arithmetic subset with SymPy exact numbers."""
from __future__ import annotations

import ast

import sympy


def _value(node, variables=None):
    variables = variables or {}
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return sympy.Rational(str(node.value))
    if isinstance(node, ast.Name) and node.id in variables:
        return variables[node.id]
    if isinstance(node, ast.Tuple) and len(node.elts) <= 20:
        return tuple(_value(element, variables) for element in node.elts)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _value(node.operand, variables)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        left, right = _value(node.left, variables), _value(node.right, variables)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise ValueError("除数为零")
            return left / right
        if isinstance(node.op, ast.Mod):
            return left % right
        if isinstance(node.op, ast.Pow) and right.is_Integer and 0 <= right <= 20:
            return left ** int(right)
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left, right = _value(node.left, variables), _value(node.comparators[0], variables)
        op = node.ops[0]
        if isinstance(op, ast.Lt):
            return bool(left < right)
        if isinstance(op, ast.LtE):
            return bool(left <= right)
        if isinstance(op, ast.Gt):
            return bool(left > right)
        if isinstance(op, ast.GtE):
            return bool(left >= right)
        if isinstance(op, ast.Eq):
            return bool(left == right)
        if isinstance(op, ast.In) and isinstance(right, tuple):
            return left in right
    if isinstance(node, ast.IfExp):
        return _value(node.body if _value(node.test, variables) else node.orelse, variables)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        if node.func.id == "range" and 1 <= len(node.args) <= 3:
            args = [_value(arg, variables) for arg in node.args]
            if any(not value.is_Integer for value in args):
                raise ValueError("求和范围必须为整数")
            values = range(*map(int, args))
            if len(values) > 10000:
                raise ValueError("求和范围过大")
            return values
        if node.func.id == "sum" and len(node.args) == 1 and isinstance(node.args[0], ast.GeneratorExp):
            generator = node.args[0]
            if len(generator.generators) != 1:
                raise ValueError("不支持多层求和")
            loop = generator.generators[0]
            if not isinstance(loop.target, ast.Name) or loop.ifs or loop.is_async:
                raise ValueError("不支持该求和式")
            values = _value(loop.iter, variables)
            if not isinstance(values, range):
                raise ValueError("求和范围无效")
            return sum((_value(generator.elt, {**variables, loop.target.id: sympy.Integer(n)}) for n in values), sympy.Integer(0))
    raise ValueError("核算式包含不支持的语法")


def verify(expression: str, result: str) -> bool | None:
    """Return True/False for supported expressions, None when not evaluable."""
    try:
        expression_tree = ast.parse(expression, mode="eval")
        result_tree = ast.parse(result, mode="eval")
        if len(list(ast.walk(expression_tree))) > 120 or len(list(ast.walk(result_tree))) > 50:
            return None
        actual = _value(expression_tree.body)
        expected = _value(result_tree.body)
        if isinstance(actual, range) or isinstance(expected, range):
            return None
        return sympy.simplify(actual - expected) == 0
    except (ValueError, SyntaxError, TypeError, OverflowError, AttributeError):
        return None

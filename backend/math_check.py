"""Evaluate a small, safe arithmetic subset with SymPy exact numbers."""
from __future__ import annotations

import ast
import math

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
            if max(abs(left.p).bit_length(), left.q.bit_length()) * int(right) > 8192:
                raise ValueError("乘方超出核验预算")
            return left ** int(right)
    if isinstance(node, ast.Compare) and 1 <= len(node.ops) <= 4:
        left = _value(node.left, variables)
        for op, comparator in zip(node.ops, node.comparators):
            right = _value(comparator, variables)
            if isinstance(op, ast.Lt):
                accepted = left < right
            elif isinstance(op, ast.LtE):
                accepted = left <= right
            elif isinstance(op, ast.Gt):
                accepted = left > right
            elif isinstance(op, ast.GtE):
                accepted = left >= right
            elif isinstance(op, ast.Eq):
                accepted = left == right
            elif isinstance(op, ast.In) and isinstance(right, tuple):
                accepted = left in right
            else:
                raise ValueError('不支持该比较')
            if not accepted:
                return False
            left = right
        return True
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
        if len(expression) > 4096 or len(result) > 256:
            return None
        expression_tree = ast.parse(expression, mode="eval")
        result_tree = ast.parse(result, mode="eval")
        if len(list(ast.walk(expression_tree))) > 320 or len(list(ast.walk(result_tree))) > 50:
            return None
        actual = _value(expression_tree.body)
        expected = _value(result_tree.body)
        if isinstance(actual, range) or isinstance(expected, range):
            return None
        if sympy.simplify(actual - expected) == 0:
            return True
        # Accept only an IEEE-scale rounding of a simple exact fraction, never
        # a general tolerance that could hide a wrong count, integer or formula.
        constant = result_tree.body
        if isinstance(constant, ast.UnaryOp) and isinstance(constant.op, (ast.USub, ast.UAdd)):
            constant = constant.operand
        if (isinstance(constant, ast.Constant) and type(constant.value) is float
                and isinstance(actual, sympy.Rational) and not actual.is_Integer
                and len(str(abs(constant.value)).replace('.', '').replace('-', '')) >= 15
                and expected.limit_denominator(10000) == actual
                and math.isfinite(float(expected))):
            return bool(abs(actual - expected) <= sympy.Rational(str(math.ulp(float(expected)) * 2)))
        return False
    except (ValueError, SyntaxError, TypeError, OverflowError, AttributeError):
        return None

import ast
import unittest

from math_check import verify


class MathCheckTest(unittest.TestCase):
    def test_exact_rational(self):
        self.assertTrue(verify("(4+5/9-(2+2/5+64/100)/(3+1/25)+5/6)*(45/10)", "79/4"))
        self.assertFalse(verify("1/3+1/6", "2/3"))

    def test_bounded_pattern_sum(self):
        self.assertTrue(verify("sum(n if (n-1)%4 < 2 else -n for n in range(1,2002))", "1"))
        self.assertTrue(verify("sum(n if n % 4 in (1, 2) else -n for n in range(1, 2002))", "1"))
        self.assertTrue(verify("sum((n+1)*(n+2)/(n*(n+3)) for n in range(1,38,3))", "273/20"))
        self.assertIsNone(verify("__import__('os').system('x')", "0"))

    def test_float_rounding_only_for_simple_noninteger_fractions(self):
        self.assertIs(verify('100/(1+5)', '16.666666666666668'), True)
        self.assertIs(verify('1/3', '0.3333333333333333'), True)
        self.assertFalse(verify('1/3', '0.3333333'))
        self.assertFalse(verify('1/3', '0.3333333333333339'))
        self.assertFalse(verify('100', '100.00000000000001'))
        self.assertFalse(verify('2/7', '0.3333333333333333'))

    def test_long_but_bounded_multi_part_calculation(self):
        expression = '+'.join(f'(({n}/7)-({n}/7))**2' for n in range(1, 11))
        self.assertGreater(len(list(ast.walk(ast.parse(expression)))), 120)
        self.assertTrue(verify(expression, '0'))
        self.assertIsNone(verify('+'.join(['1'] * 200), '200'))
        self.assertIsNone(verify('(((2**20)**20)**20)**20', '0'))
        self.assertIsNone(verify('1' * 5000, '1'))

    def test_short_chained_bounds_are_checked_instead_of_marked_unsupported(self):
        self.assertIs(verify('99 if 99 < 1/sum(1/n for n in range(1980,2000)) < 100 else -1', '99'), True)
        self.assertIs(verify('99 if 98 < 100 < 99 else -1', '99'), False)
        self.assertIsNone(verify('1 if 1 < 2 < 3 < 4 < 5 < 6 else 0', '1'))


if __name__ == "__main__":
    unittest.main()

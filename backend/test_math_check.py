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


if __name__ == "__main__":
    unittest.main()

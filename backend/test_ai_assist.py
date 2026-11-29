import unittest

from ai_assist import check_arithmetic


class ArithmeticCheckTest(unittest.TestCase):
    def test_exact_fraction_and_mismatch(self):
        self.assertEqual(check_arithmetic("(1/3+1/6)*12", "6"), "算术核对一致")
        self.assertIn("不一致", check_arithmetic("(1/3+1/6)*12", "5"))

    def test_rejects_non_arithmetic_expression(self):
        self.assertIn("未能独立", check_arithmetic("__import__('os').system('echo bad')", "1"))


if __name__ == "__main__":
    unittest.main()

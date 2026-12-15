import unittest
from math_structure import detect
from teaching import plain


class StructureTest(unittest.TestCase):
    def test_formats(self):
        for expr in ('求1²+2²+3²+…+100²的值。','计算：4²+5²+6²+…+20²。',
                     '求从1到100的连续自然数平方和。','1至50的平方和',
                     r'\(4^2+5^{2}+\dots+n^2\)', '1²+2²+…+99²+100²',
                     plain('<math><msup><mn>1</mn><mn>2</mn></msup><mo>+</mo>'
                           '<msup><mn>2</mn><mn>2</mn></msup><mo>+</mo>'
                           '<msup><mn>3</mn><mn>2</mn></msup></math>')):
            with self.subTest(expr=expr):
                self.assertIn('squares',detect(expr))

    def test_odd_squares(self):
        for expr in ('5²+7²+9²+11²+…+23²','1^2+3^2+5^2','23²+21²+…+5²',
                     '5的平方+7的平方+9的平方一直加到23的平方','求从5到23的奇数平方和',
                     '前10个奇数的平方和','1²+3²+…+97²+99²'):
            with self.subTest(expr=expr):
                self.assertEqual(detect(expr), ['odd_squares'])
        for expr in ('2²+4²+6²+…+40²','5²+7²+9²+…+22²','5²+7²+11²',
                     '1²+5²+9²','5³+7³+9³','1²+2²+3²','1/5²+1/7²+1/9²'):
            self.assertNotIn('odd_squares',detect(expr))

    def test_negative(self):
        for expr in ('1³+2³+3³','1²+3²+5²','1²+2²+3²+…+10³','99×101',
                     '1/1²+1/2²+1/3²','从1到99的奇数平方和','1²+2²+3²+9²',
                     '1²+2²+…+1²','1/(1×2)+1/(2×3)+2/(3×4)','1+2+3+…+9+11'):
            with self.subTest(expr=expr):
                self.assertFalse({'squares','telescope','arithmetic'}.intersection(detect(expr)))

    def test_other_forms(self):
        for expr,key in [('2³+3³+…+20³','cubes'),('3+8+13+…+53','arithmetic'),
                         ('2/(1×3)+2/(3×5)+…+2/(37×39)','telescope'),
                         (r'\frac{1}{1\times2}+\frac{1}{2\times3}+\frac{1}{3\times4}','telescope'),
                         ('101²−99²','difference'),('(a+b)(a-b)','difference'),
                         ('25×37+63×25','distribute'),('25×(40+4)','distribute')]:
            with self.subTest(expr=expr):
                self.assertIn(key,detect(expr))

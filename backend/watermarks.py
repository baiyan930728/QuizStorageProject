"""Remove only clearly delimited advertising text, never colors or math pixels."""
import re

PROMOTION = re.compile(r'[（(][^()（）<>\n]{0,100}(?:资料\s*(?:&(?:amp;)?|＆)\s*推考|(?:微信|微[信号]|联系)[：:\s]*[A-Za-z][A-Za-z0-9_-]{4,})[^()（）<>\n]{0,100}[）)]',re.I)
RULE = ('忽略明确的资料推广、联系方式、二维码说明、装饰水印与重复页眉页脚；只排除确认为非题意的内容。'
        '正常红色数字、公式、点名和线条必须保留，绝不按颜色删除；水印与数学内容重叠而无法确认时 confidence=low，notes说明受影响位置，禁止猜补。')


def clean_text(value):
    return PROMOTION.sub('',value)

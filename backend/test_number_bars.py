import os
import unittest
from unittest.mock import patch

from codex_assist import safe_markup
from number_bars import unreadable
from simple_groups import group_drafts, eligible


class NumberBarTests(unittest.TestCase):
    stem = ('<p>六位自然数<math><mover><mrow><mn>1082</mn><mo>□</mo><mo>□</mo>'
            '</mrow><mo>¯</mo></mover></math>能被12整除。</p>')

    def test_bar(self):
        s = safe_markup(self.stem.replace('<mover>', '<mover style="color:red">'))
        self.assertNotIn('color:red',s)
        self.assertIn('border-top:',s)
        self.assertEqual(s.count('□'),2)
        self.assertEqual(safe_markup(s),s)
        self.assertFalse(unreadable(s))
        self.assertFalse(unreadable(self.stem))
        self.assertTrue(unreadable(s.replace('六位','五位')))
        self.assertTrue(unreadable(s+'另有□'))
        self.assertTrue(unreadable(s.replace('□','�')))
        self.assertTrue(unreadable('计算 1□2'))
        other='<math><mover><mi>x</mi><mo>→</mo></mover></math>'
        self.assertEqual(safe_markup(other), other)

    def test_independent_calls(self):
        d=dict(stemHtml='<math><mn>3</mn><mo>+</mo><mn>4</mn></math>',
               page=1,transcriptionConfidence='high')
        self.assertTrue(eligible(d))
        with patch.dict(os.environ):
            os.environ.pop('QUIZ_CODEX_SIMPLE_GROUP_SIZE',None)
            self.assertEqual(group_drafts([d,d]),[[d],[d]])
            os.environ['QUIZ_CODEX_SIMPLE_GROUP_SIZE']='invalid'
            self.assertEqual(group_drafts([d,d]),[[d],[d]])
            os.environ['QUIZ_CODEX_SIMPLE_GROUP_SIZE']='2'
            self.assertEqual(group_drafts([d,d],retry=True),[[d],[d]])

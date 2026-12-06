import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import skill_references as refs


def card(number, cue, marker):
    return (f'## 卡 {number}　{cue}\n\n'
            f'- **摘要**：{marker}，按题意选择方法。\n'
            '- **适用前提**：必须先确认对象与限制。\n'
            '- **禁用情形**：条件不符不能套用。\n'
            '- **必须标注和核验**：核对边界和结果。\n'
            '**正例一**：不要加载这一段完整例题或答案。\n')


class SkillReferencesTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.addCleanup(patch.stopall)
        patch.object(refs, 'REFERENCES', self.root).start()
        patch.dict(os.environ, {'QUIZ_OLYMPIAD_REFERENCES': '1',
                               'QUIZ_OLYMPIAD_REFERENCE_MAX_CHARS': '1400'}).start()
        self.cards = self.root / 'clever-cards.md'
        self.cards.write_text(card(1, '分配', '相同物品方案') + card(6, '行程', '同程比例关系')
                              + card(7, '几何', '辅助线建立关系'), encoding='utf-8')
        (self.root / 'pitfalls.md').write_text('### 行程\n- **平均速度**：总路程除以总时间。\n'
                                             '### 几何\n- **面积比**：先检查相似条件。\n', encoding='utf-8')
        (self.root / 'tagging.md').write_text('## 三、平均的边界\n平均速度和平均数要区分。\n'
                                            '## 十三、显示名建议\n不应该自动改名。\n', encoding='utf-8')

    def context(self, text):
        return refs.reference_context([{'stemHtml': text, 'topic': '行程'}])

    def test_selects_relevant_method_with_conditions_and_no_full_examples(self):
        result = self.context('两车相遇，求平均速度。')
        self.assertIn('同程比例关系', result)
        self.assertIn('必须先确认对象与限制', result)
        self.assertIn('条件不符不能套用', result)
        self.assertIn('总路程除以总时间', result)
        self.assertIn('平均速度和平均数要区分', result)
        for unrelated in ('相同物品方案', '辅助线建立关系', '完整例题或答案', '不应该自动改名'):
            self.assertNotIn(unrelated, result)

    def test_simple_arithmetic_and_reference_answer_do_not_trigger_unrelated_hints(self):
        self.assertEqual(self.context('<math><mn>3</mn><mo>+</mo><mn>4</mn></math>'), '')
        self.assertEqual(refs.reference_context([{'stemHtml': '3+4', 'answerReference': '相遇面积比'}]), '')

    def test_budget_preserves_whole_conditions_or_omits_card(self):
        self.cards.write_text(card(6, '行程', '过长摘要' * 250), encoding='utf-8')
        with patch.dict(os.environ, {'QUIZ_OLYMPIAD_REFERENCE_MAX_CHARS': '400'}):
            result = self.context('两车相遇，求平均速度。')
            self.assertLessEqual(len(result), 400)
            self.assertNotIn('过长摘要', result)
            self.assertIn('总路程除以总时间', result)
        with patch.dict(os.environ, {'QUIZ_OLYMPIAD_REFERENCE_MAX_CHARS': '999999'}):
            self.assertLessEqual(len(self.context('相遇平均速度')), 2000)

    def test_missing_conditions_never_send_bare_shortcut(self):
        self.cards.write_text('## 卡 6　行程\n- **摘要**：不应裸发的公式。\n', encoding='utf-8')
        self.assertNotIn('不应裸发的公式', self.context('两车相遇'))

    def test_teaching_restrictions_stay_with_the_card(self):
        self.cards.write_text(card(1, '分配', '相同物品方案') +
                              '**适合年级**：六年级拓展，须符合教学进度。\n'
                              '**推荐结果**：需要教师确认。\n', encoding='utf-8')
        result = self.context('不区别顺序的数组')
        self.assertIn('相同物品方案', result)
        self.assertIn('六年级拓展', result)
        self.assertIn('需要教师确认', result)
        self.assertEqual(self.context('两张相同的纸'), '')

    def test_file_changes_invalidate_read_cache_without_restart(self):
        first = self.context('相遇')
        self.assertIn('同程比例关系', first)
        self.cards.write_text(card(6, '行程', '新版满足时间相同才用速度比'), encoding='utf-8')
        second = self.context('相遇')
        self.assertNotEqual(first, second)
        self.assertIn('新版满足时间相同才用速度比', second)

    def test_missing_corrupt_or_large_resources_fall_back_to_core(self):
        for name in ('pitfalls.md', 'tagging.md'):
            (self.root / name).unlink()
        for content in (b'\xff\xfe\xfa', b'x' * 128001, b'# No sections'):
            self.cards.write_bytes(content)
            self.assertEqual(self.context('两车相遇'), '')
        self.cards.unlink()
        self.assertEqual(self.context('两车相遇'), '')
        from codex_assist import prompt_for
        prompt = prompt_for([{'id': 'a', 'number': 1, 'stemHtml': '两车相遇'}], False, {})
        self.assertIn('完整、清楚、适龄的基础解法', prompt)

    def test_switch_and_invalid_budget(self):
        with patch.dict(os.environ, {'QUIZ_OLYMPIAD_REFERENCES': 'off'}):
            self.assertEqual(self.context('相遇'), '')
        with patch.dict(os.environ, {'QUIZ_OLYMPIAD_REFERENCE_MAX_CHARS': '-1'}):
            self.assertEqual(self.context('相遇'), '')
        with patch.dict(os.environ, {'QUIZ_OLYMPIAD_REFERENCE_MAX_CHARS': 'not-a-number'}):
            self.assertIn('同程比例关系', self.context('相遇'))

    def test_selected_reference_change_invalidates_early_answer_cache(self):
        from early_answers import key
        draft = {'id': 'a', 'number': 1, 'stemHtml': '相遇', 'rawText': '相遇'}
        first = key(draft, self.root, {})
        self.cards.write_text(card(6, '行程', '更新后的条件与公式'), encoding='utf-8')
        self.assertNotEqual(first, key(draft, self.root, {}))

    def test_at_most_two_methods_for_multi_question_group(self):
        result = refs.reference_context([{'stemHtml': '数组相同的物品相遇平均速度阴影面积'}])
        self.assertLessEqual(sum(line.startswith('卡 ') for line in result.splitlines()), 2)
        self.assertLessEqual(len(result), 1400)


if __name__ == '__main__':
    unittest.main()

import tempfile
import unittest
from pathlib import Path
from server import initialize, database
from codex_assist import prompt_for
from tag_catalog import load_catalog
import teaching as t


class TeachingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'sample.db'
        self.d = dict(id='test',number=1,stemHtml='甲乙再次相遇',rawText='甲乙再次相遇')
        with database(self.path) as db:
            initialize(db)

    def save(self, **changes):
        item = dict(title='路程关系',kind='method',version=0,keywords='再次相遇，第二次相遇',
                    text='核对路程和',when='两端出发',exclude='环形')
        with database(self.path) as db:
            return t.save(db,{**item,**changes},'admin')

    def test_prompt_and_history(self):
        catalog = load_catalog(self.path)
        original = prompt_for([self.d],False,dict(catalog))
        self.assertEqual(prompt_for([self.d],False,catalog), original)
        self.save()
        active = load_catalog(self.path)
        trace=[]
        prompt=prompt_for([self.d],False,active,teaching_trace=trace)
        self.assertIn('核对路程和',prompt)
        self.assertEqual(prompt.replace(trace[0]['context'],''),original)
        self.assertEqual(prompt_for([self.d],False,catalog),original)
        self.assertNotIn('核对路程和',prompt_for([{**self.d,'stemHtml':'环形再次相遇'}],False,active))
        t.record(active,'test',[self.d],'提前解析',trace[0])
        with database(self.path) as db:
            self.assertEqual(t.history(db,2)[0]['detail'],trace[0])
            t.save(db,dict(t.settings(db),enabled=False,action='settings'),'admin')
        self.assertEqual(prompt_for([self.d],False,load_catalog(self.path)), original)

    def test_limits(self):
        for n in range(4):
            self.save(title=str(n))
        state=load_catalog(self.path).state
        self.assertEqual(len(t.select(state,self.d)['matches']),2)
        state[0]['budget']=300
        self.assertLessEqual(len(t.select(state,self.d)['context']),300)
        with database(self.path) as db:
            tag=db.execute("SELECT id FROM tags WHERE name='多次相遇'").fetchone()[0]
        self.save(title='辨别方向',keywords='',tagIds=[tag],priority=2)
        state=load_catalog(self.path).state
        self.assertEqual(t.select(state,dict(self.d,tagIds=[tag]))['matches'][0]['title'],'辨别方向')
        self.assertEqual(t.plain('<math><mfrac><mn>3</mn><mn>8</mn></mfrac></math>'),'(3)/(8)')

    def test_structure_overrides_broad_tags_and_keywords(self):
        with database(self.path) as db:
            tag=db.execute("SELECT id FROM tags WHERE name='巧算与速算'").fetchone()[0]
        self.save(structure='squares',tagIds=[tag],keywords='计算',exclude='不使用')
        catalog=load_catalog(self.path)
        with database(self.path) as db:
            for text,expected in [('1²+2²+…+99²',True),('计算1³+2³+3³',False),
                                  ('不使用公式计算1²+2²+3²',False),('计算99×101',False)]:
                preview=t.preview(db,{'stem':text})
                self.assertEqual(bool(preview['matches']),expected)
                prompt=prompt_for([{**self.d,'tagIds':[tag],'stemHtml':text}],False,catalog)
                self.assertEqual('核对路程和' in prompt,expected)
        self.save(structure='cubes',keywords='')
        with self.assertRaises(ValueError):
            self.save(structure='bad')

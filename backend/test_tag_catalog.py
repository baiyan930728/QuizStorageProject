import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from server import database, initialize
from tag_catalog import load_catalog, allowed_names
from codex_assist import prompt_for, validate_response, run_group
from early_answers import key


class TagCatalogTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name);self.db=self.folder/'quiz.db'
        with database(self.db) as db:
            initialize(db)
            parent=db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name='行程'").fetchone()[0]
            db.execute("INSERT INTO tags(parent_id,name,description,created_at) VALUES (?,?,?,'now')",(parent,'动态行程标签','识别行程中第二次及以后相遇的路程关系。'))
        self.draft={'id':'d1','number':1,'stemHtml':'<math><mn>3</mn><mo>+</mo><mn>4</mn></math>', 'rawText':'行程中第二次及以后相遇，求路程关系。'}
        self.response=dict(draftId='d1',topic='行程',secondaryTags=['动态行程标签','工程问题'],difficulty='易',
                           stemHtml=self.draft['stemHtml'],answerHtml='<math><mn>7</mn></math>',analysisHtml='<p>相加得答案。</p>',
                           confidence='high',methodUsed='independent',methodDecision='独立核算',handwrittenMethod='',notes='',checkExpression='3+4',checkResult='7')

    def test_custom_label_and_definition_are_sent_and_not_filtered_out(self):
        catalog=load_catalog(self.db)
        prompt=prompt_for([self.draft],False,catalog)
        self.assertIn('动态行程标签',prompt)
        self.assertIn('第二次及以后相遇',prompt)
        self.assertIn('不要只因题干出现某个关键词',prompt)
        result=validate_response({'questions':[self.response]},[self.draft],catalog)[0]
        self.assertEqual(result['secondaryTags'],['动态行程标签'])
        self.assertIn('工程问题',result['notes'])

    def test_active_catalog_is_persistent_and_snapshot_does_not_change_during_call(self):
        before=load_catalog(self.db)
        with database(self.db) as db:
            initialize(db)
            self.assertIn('动态行程标签',allowed_names(load_catalog(self.db),'行程'))
            db.execute("UPDATE tags SET active=0 WHERE name='动态行程标签'")
        after=load_catalog(self.db)
        self.assertNotIn('动态行程标签',allowed_names(after,'行程'))
        self.assertEqual(validate_response({'questions':[self.response]},[self.draft],before)[0]['secondaryTags'],['动态行程标签'])
        self.assertEqual(validate_response({'questions':[self.response]},[self.draft],after)[0]['secondaryTags'],[])
        self.assertNotEqual(key(self.draft,self.folder,before),key(self.draft,self.folder,after))

    def test_model_invocation_uses_the_same_catalog_for_prompt_and_validation(self):
        catalog=load_catalog(self.db);captured=[];response=self.response
        class Process:
            returncode=0
            def __init__(self,command):self.output=Path(command[command.index('--output-last-message')+1])
            def communicate(self,prompt,timeout):
                captured.append(prompt)
                self.output.write_text(json.dumps({'questions':[response]}),encoding='utf-8')
                return '',''
        with patch('codex_assist.shutil.which',return_value='fake-codex'),patch('codex_assist.subprocess.Popen',side_effect=lambda command,**kw:Process(command)) as model:
            result=run_group([self.draft],self.folder,False,catalog=catalog)
        self.assertEqual(model.call_count,1)
        self.assertIn('动态行程标签',captured[0])
        self.assertEqual(result[0]['secondaryTags'],['动态行程标签'])


if __name__=='__main__':
    unittest.main()

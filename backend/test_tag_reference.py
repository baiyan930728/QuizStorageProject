from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from docx import Document
from server import database,initialize
from import_tag_reference import import_document,read_document
from tag_catalog import load_catalog,prompt_catalog
from tag_reference import reference_context
from early_answers import key
from codex_assist import validate_response


class TagReferenceTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name);self.db=self.folder/'quiz.db';self.doc=self.folder/'guide.docx'
        with database(self.db) as db:
            initialize(db)
            self.parent=db.execute("SELECT id FROM tags WHERE parent_id IS NULL AND name='行程'").fetchone()[0]
            self.tag=db.execute("SELECT id FROM tags WHERE name='多次相遇' AND parent_id=?",(self.parent,)).fetchone()[0]
            db.execute("INSERT INTO tags(parent_id,name,description,created_at) VALUES (?,'S-T图','横坐标时间纵坐标路程的行程图','now')",(self.parent,))
            self.custom=db.execute('SELECT last_insert_rowid()').fetchone()[0]
        self.write_doc(self.tag,'多次相遇')

    def write_doc(self,tag_id,name):
        d=Document();t=d.add_table(rows=2,cols=3)
        for cell,text in zip(t.rows[0].cells,['标签ID','二级标签','填写说明（行程）']):cell.text=text
        for cell,text in zip(t.rows[1].cells,[str(tag_id),name,'识别说明：两人相向而行、往返后发生第二次相遇，分析各次相遇路程。\n相似标签区别：可与比例行程共同标注，不能只凭出现相遇字样判断。\n典型例题：\n① 两人往返后第二次相遇，求两地路程。答案：这里的答案不能发送。']):cell.text=text
        d.save(self.doc)

    def test_import_is_idempotent_and_preserves_administrator_tags(self):
        import_document(self.db,self.doc,True)
        with database(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM tag_reference').fetchone()[0],0)
        import_document(self.db,self.doc);import_document(self.db,self.doc)
        with database(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM tag_reference').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT name,description FROM tags WHERE id=?',(self.custom,)).fetchone()[:],('S-T图','横坐标时间纵坐标路程的行程图'))
            self.assertEqual(db.execute('SELECT description FROM tags WHERE id=?',(self.tag,)).fetchone()[0],'')
        catalog=load_catalog(self.db)
        self.assertIn('S-T图',prompt_catalog(catalog)['行程'])
        context=reference_context([{'stemHtml':'两人在两地往返，第二次相遇，求路程和速度之比。'}],catalog)
        self.assertIn('多次相遇',context)
        self.assertLessEqual(len(context),1800)
        self.assertNotIn('这里的答案',context)

    def test_mismatched_identity_is_rejected_without_partial_writes(self):
        self.write_doc(self.tag,'错误的标签名')
        with self.assertRaisesRegex(ValueError,'名称或归属'):import_document(self.db,self.doc)
        with database(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM tag_reference').fetchone()[0],0)

    def test_manual_new_tag_is_retrieved_and_reference_is_optional(self):
        catalog=load_catalog(self.db)
        d={'stemHtml':'一幅S-T图，横坐标表示时间，纵坐标表示路程，求行程中的速度。'}
        self.assertIn('S-T图',reference_context([d],catalog))
        self.assertEqual(reference_context([{'stemHtml':'3+4'}],catalog),'')
        with patch.dict('os.environ',{'QUIZ_TAG_REFERENCE':'0'}):self.assertEqual(reference_context([d],catalog),'')

    def test_reference_changes_invalidate_early_answer_cache(self):
        import_document(self.db,self.doc);before=load_catalog(self.db)
        d={'id':'q','number':1,'stemHtml':'两人相向行进，往返后第二次相遇，求路程。'}
        old=key(d,self.folder,before)
        with database(self.db) as db:
            row=json.loads(db.execute('SELECT data_json FROM tag_reference WHERE tag_id=?',(self.tag,)).fetchone()[0]);row['definition']+='特别注意第一次与第二次的条件。'
            db.execute('UPDATE tag_reference SET data_json=? WHERE tag_id=?',(json.dumps(row,ensure_ascii=False),self.tag))
        self.assertNotEqual(old,key(d,self.folder,load_catalog(self.db)))

    def test_multiple_tags_remain_legal_even_without_selected_reference(self):
        catalog=load_catalog(self.db)
        draft={'id':'d1','number':1,'stemHtml':'<math><mn>3</mn><mo>+</mo><mn>4</mn></math>'}
        self.assertEqual(reference_context([draft],catalog),'')
        response=dict(draftId='d1',topic='行程',secondaryTags=['S-T图','比例行程'],difficulty='易',
                      stemHtml='',answerHtml='<math><mn>7</mn></math>',analysisHtml='<p>相加得答案。</p>',
                      confidence='high',methodUsed='independent',methodDecision='独立核算',
                      handwrittenMethod='',notes='',checkExpression='3+4',checkResult='7')
        result=validate_response({'questions':[response]},[draft],catalog)[0]
        self.assertEqual(result['secondaryTags'],['S-T图','比例行程'])

    def test_group_context_budget_and_fallback_catalog(self):
        catalog={'行程':[{'name':f'相遇路程标签{i}','description':'相遇路程速度比例时间往返'*30} for i in range(30)]}
        with patch.dict('os.environ',{'QUIZ_TAG_REFERENCE_MAX_CHARS':'600'}):
            result=reference_context([{'stemHtml':'相遇路程速度比例时间往返'}]*3,catalog)
        self.assertLessEqual(len(result),600)
        self.assertLessEqual(len(json.loads(result)),4)
        self.assertEqual(len(prompt_catalog(catalog)['行程']),30)


if __name__=='__main__':unittest.main()

from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from analysis_diagrams import render_diagram, sanitize_svg
from codex_assist import prompt_for, run_group, safe_markup, validate_response, SCHEMA
from solution_enhancements import method_context


def diagram():
    return dict(caption='线段与中点关系', basis='E为AB中点，AB与CD平行，AB垂直AC，AB与CD等长。',
                points=[dict(id=n,x=x,y=y,label='') for n,x,y in
                        [('A',100,100),('B',300,100),('C',100,260),('D',300,260),('E',200,100)]],
                lines=[{'from':a,'to':b,'label':text,'dashed':dashed,'arrow':False}
                       for a,b,text,dashed in [('A','B','12千米',False),('A','C','',True)]],
                polygons=[dict(points=['A','B','D','C'],shade=True)], circles=[],
                constraints=[dict(type=kind,points=names) for kind,names in
                             [('parallel',['A','B','C','D']),('perpendicular',['A','B','A','C']),
                              ('equalLength',['A','B','C','D']),('midpoint',['A','B','E']),('collinear',['A','B','E'])]])


def draft():
    return dict(id='sample-001',number=1,stemHtml='<p>原题保持不变。</p>')


def response():
    return dict(draftId='sample-001',stemHtml=draft()['stemHtml'],answerHtml='<math><mn>495</mn></math>',
                analysisHtml='<p>按数字重复的五种情况分类求和。</p>',topic='计数',difficulty='较难',
                secondaryTags=[],handwrittenMethod='',methodUsed='independent',methodDecision='独立分类核算',
                notes='',confidence='high',checkExpression='9+72+36+252+126',checkResult='495')


class SolutionEnhancementTest(unittest.TestCase):
    def clean(self, item):
        return validate_response({'questions':[item]},[draft()],{})[0]

    def test_basic_diagram_renders_labels_and_survives_revalidation_and_pdf(self):
        item=response();item['analysisDiagram']=diagram()
        result=self.clean(item)
        self.assertEqual(result['stemHtml'],draft()['stemHtml'])
        self.assertTrue(result['analysisHtml'].startswith(item['analysisHtml']))
        self.assertIn('data-quiz-diagram="1"',result['analysisHtml'])
        markup=result['analysisHtml']
        root=ET.fromstring(markup[markup.index('<svg'):markup.index('</svg>')+6])
        text=''.join(root.itertext())
        for name in ('A','B','C','D','E','12千米'):
            self.assertIn(name,text)
        self.assertIn('font-style="italic"',result['analysisHtml'])
        again=self.clean(result)
        self.assertEqual(again['analysisHtml'],result['analysisHtml'])
        self.assertEqual(again['analysisHtml'].count('<svg'),1)
        from answer_pdf import build_html
        with tempfile.TemporaryDirectory() as folder:
            pdf_html=build_html('示例','YW',[{**result,'number':1}],Path(folder))
        self.assertIn('data-quiz-diagram="1"',pdf_html)

    def test_dense_geometry_keeps_all_labels_and_original_coordinates(self):
        data=json.loads(Path(__file__).with_name('dense_diagram_fixture.json').read_text(encoding='utf-8'))
        before=deepcopy(data)
        markup=render_diagram(data)
        self.assertEqual(data,before)
        root=ET.fromstring(markup[markup.index('<svg'):markup.index('</svg>')+6])
        texts=[''.join(node.itertext()) for node in root.iter() if node.tag.split('}')[-1]=='text']
        for point in data['points']:
            self.assertIn(point['id'],texts)
        self.assertEqual(len([n for n in root.iter() if n.tag.split('}')[-1]=='polygon']),1)
        self.assertTrue(sanitize_svg(ET.tostring(root,encoding='unicode')))
        self.assertIn('stroke-width="0.7"',markup)  # Far labels have leaders.

    def test_halo_vocabulary_is_bounded_and_inert(self):
        svg=render_diagram(diagram())
        svg=svg[svg.index('<svg'):svg.index('</svg>')+6]
        halo=svg.replace('<text ','<text stroke="#ffffff" stroke-width="3" paint-order="stroke fill" ',1)
        self.assertTrue(sanitize_svg(halo))
        self.assertFalse(sanitize_svg(halo.replace('stroke fill','url(evil)')))
        self.assertFalse(sanitize_svg(halo.replace('stroke-width="3"','stroke-width="30"')))

    def test_invalid_optional_diagrams_do_not_discard_basic_answer(self):
        variants=[]
        bad=diagram();bad['points'][1]['y']=140;variants.append(bad)
        bad=diagram();bad['lines'][0]['to']='missing';variants.append(bad)
        bad=diagram();bad['points'][0]['x']=float('nan');variants.append(bad)
        bad=diagram();bad['points'][0]['label']='Z';variants.append(bad)
        bad=diagram();bad['points'].append(deepcopy(bad['points'][0]));variants.append(bad)
        bad=diagram();bad['points']=[0,1];variants.append(bad)
        bad=diagram();bad['lines']*=30;variants.append(bad)
        bad=diagram();bad['polygons'][0]['points']=['A','D','B','C'];variants.append(bad)
        for drawing in variants:
            with self.subTest(drawing=drawing):
                item=response();item['analysisDiagram']=drawing
                result=self.clean(item)
                self.assertIn(item['analysisHtml'],result['analysisHtml'])
                self.assertEqual(result['answerHtml'],item['answerHtml'])
                self.assertEqual(result['analysisDiagramStatus'],'needs_review')
                self.assertNotIn('<svg',result['analysisHtml'])
                self.assertIn('人工',result['notes'])

    def test_each_coordinate_constraint_is_actually_checked(self):
        for kind,names in [('parallel',['A','B','A','C']),('perpendicular',['A','B','C','D']),
                           ('equalLength',['A','B','A','C']),('midpoint',['A','C','E']),
                           ('collinear',['A','B','C'])]:
            with self.subTest(kind=kind):
                data=diagram();data['constraints']=[dict(type=kind,points=names)]
                with self.assertRaises(ValueError):render_diagram(data)

    def test_direction_arrow_and_circle_are_available(self):
        data=diagram();data['lines'][0]['arrow']=True
        data['points'] += [dict(id='O',x=440,y=180,label='O'),dict(id='P',x=500,y=180,label='P')]
        data['circles']=[dict(center='O',through='P')]
        markup=render_diagram(data)
        self.assertIn('<circle',markup)
        self.assertGreater(markup.count('<polygon'),1)

    def test_svg_is_inert_and_only_preserved_for_analysis(self):
        markup=render_diagram(diagram())
        svg=markup[markup.index('<svg'):markup.index('</svg>')+6]
        self.assertNotIn('<svg',safe_markup(markup))
        self.assertIn('<svg',safe_markup(markup,allow_diagrams=True))
        attacks=[svg.replace('<svg ','<svg onload="alert(1)" ',1),
                 svg.replace('</svg>','<script>alert(1)</script></svg>'),
                 svg.replace('</svg>','<image href="https://example.com/leak"/></svg>'),
                 svg.replace('</svg>','<foreignObject><div>test</div></foreignObject></svg>'),
                 svg.replace('stroke="#26483f"','stroke="url(https://example.com/leak)"'),
                 svg.replace('data-quiz-diagram="1"','data-quiz-diagram="0"'),
                 '<!DOCTYPE svg [<!ENTITY test "hello">]>'+svg]
        for attack in attacks:
            self.assertEqual(sanitize_svg(attack),'')
            self.assertNotIn('<svg',safe_markup(attack,allow_diagrams=True))

    def test_valid_simpler_method_is_supplement_to_basic_and_reference_is_preserved(self):
        item=response();item.update(methodUsed='reference',handwrittenMethod='原稿分类思路',
            alternativeHtml='<p>补充：把次数分配对应到记号与隔板。</p>',
            alternativeCheckExpression='12*11*10*9/(4*3*2*1)',alternativeCheckResult='495')
        result=self.clean(item)
        self.assertTrue(result['analysisHtml'].startswith(item['analysisHtml']))
        self.assertIn('简便思路（补充）',result['analysisHtml'])
        self.assertTrue(result['alternativeCheck'])
        self.assertEqual(result['methodUsed'],'reference')
        self.assertEqual(result['handwrittenMethod'],'原稿分类思路')
        self.assertEqual(self.clean(result)['analysisHtml'],result['analysisHtml'])

    def test_bad_alternative_is_omitted_without_losing_basic_solution(self):
        for expression,answer in [('1+1','495'),('500','500')]:
            item=response();item.update(alternativeHtml='<p>错误巧解</p>',alternativeCheckExpression=expression,
                                        alternativeCheckResult=answer)
            result=self.clean(item)
            self.assertEqual(result['analysisHtml'],item['analysisHtml'])
            self.assertIn('核算不一致',result['notes'])
        item=response();item.update(alternativeHtml='<p>相同答案的另一种证明。</p>',
                                    alternativeCheckExpression='',alternativeCheckResult='')
        result=self.clean(item)
        self.assertIn('未完成独立符号核验',result['notes'])

    def test_missing_basic_explanation_cannot_be_replaced_by_optional_content(self):
        item=response();item.update(analysisHtml='',analysisDiagram=diagram(),alternativeHtml='<p>只有巧解</p>')
        self.assertEqual(self.clean(item)['analysisHtml'],'')

    def test_switches_remove_optional_generation_but_keep_basic_solution(self):
        item=response();item.update(analysisDiagram=diagram(),alternativeHtml='<p>简便方法</p>')
        with patch.dict('os.environ',{'QUIZ_ANALYSIS_DIAGRAMS':'0','QUIZ_SOLUTION_ALTERNATIVES':'0'}):
            self.assertEqual(self.clean(item)['analysisHtml'],item['analysisHtml'])
            prompt=prompt_for([draft()],False,{})
            self.assertIn('analysisDiagram必须为null',prompt)
            self.assertIn('本次关闭补充解法',prompt)

    def test_model_call_count_effort_timeout_and_basic_rules_stay_unchanged(self):
        item=response();item['analysisDiagram']=diagram()
        item['alternativeHtml']='';item['alternativeCheckExpression']='';item['alternativeCheckResult']=''
        with tempfile.TemporaryDirectory() as folder:
            def popen(command,**kwargs):
                self.assertIn('model_reasoning_effort="high"',command)
                self.assertEqual(command[command.index('--sandbox')+1],'read-only')
                output=Path(command[command.index('--output-last-message')+1])
                def communicate(prompt,timeout):
                    self.assertEqual(timeout,180)
                    self.assertIn('完整、清楚、适龄的基础解法',prompt)
                    self.assertIn('最多比较两个',prompt)
                    output.write_text(json.dumps({'questions':[item]}),encoding='utf-8')
                    return '',''
                return Mock(returncode=0,communicate=communicate)
            with patch('codex_assist.shutil.which',return_value='fake-codex'), \
                 patch('codex_assist.subprocess.Popen',side_effect=popen) as call:
                result=run_group([draft()],Path(folder),False,catalog={})
            self.assertEqual(call.call_count,1)
            self.assertEqual(result[0]['analysisDiagramStatus'],'rendered')

    def test_method_hints_are_bounded_and_schema_accepts_empty_optional_fields(self):
        hints=method_context([{'stemHtml':'不区分顺序的数组有多少组？'}])
        self.assertIn('隔板',hints)
        self.assertLessEqual(len(hints),900)
        schema=json.loads(SCHEMA.read_text(encoding='utf-8'))
        def strict_objects(node):
            if isinstance(node,dict):
                if node.get('type')=='object':
                    self.assertFalse(node['additionalProperties'])
                    self.assertEqual(set(node['required']),set(node['properties']))
                for value in node.values():strict_objects(value)
            elif isinstance(node,list):
                for value in node:strict_objects(value)
        strict_objects(schema)
        # Old cached responses with no optional fields still validate locally.
        self.assertEqual(self.clean(response())['analysisHtml'],response()['analysisHtml'])
        short=prompt_for([{'id':'q','number':1,'stemHtml':'<math><mn>3</mn><mo>+</mo><mn>4</mn></math>'}],False,{})
        self.assertIn('本题为纯计算，不需要辅助图',short)
        self.assertNotIn('点坐标x在20至580',short)

    def test_optional_api_route_uses_the_same_local_diagram_processing(self):
        from ai_assist import suggest
        item=response();item['analysisDiagram']=diagram()
        payload={'output':[{'content':[{'type':'output_text','text':json.dumps(item)}]}]}
        with patch.dict('os.environ',{'OPENAI_API_KEY':'test-placeholder','QUIZ_AI_MODEL':'test-model'}), \
             patch('ai_assist.urlopen',return_value=io.StringIO(json.dumps(payload))) as api:
            result=suggest(draft(),tag_catalog={})
        self.assertEqual(api.call_count,1)
        self.assertIn('data-quiz-diagram="1"',result['analysisHtml'])
        self.assertEqual(result['analysisDiagramStatus'],'rendered')

    def test_pdf_falls_back_locally_with_one_shared_time_budget(self):
        import pymupdf
        from answer_pdf import generate
        calls=[]
        def print_pdf(command,**kwargs):
            calls.append(kwargs['timeout'])
            if len(calls)==2:
                path=next(value.split('=',1)[1] for value in command if value.startswith('--print-to-pdf='))
                with pymupdf.open() as doc:
                    doc.new_page().insert_text((40,40),'Verified local PDF')
                    doc.save(path)
            return Mock(returncode=0,stderr=b'')
        with tempfile.TemporaryDirectory() as folder, \
             patch('answer_pdf.browser_executables',return_value=['first-browser','second-browser']), \
             patch('answer_pdf.subprocess.run',side_effect=print_pdf):
            output=generate('测试','YW',[{**response(),'number':1}],Path(folder))
            self.assertTrue(output.exists())
        self.assertEqual(len(calls),2)
        self.assertLessEqual(calls[1],calls[0])
        self.assertLessEqual(calls[0],120)

    def test_failed_pdf_does_not_replace_previous_download(self):
        from answer_pdf import generate
        with tempfile.TemporaryDirectory() as folder:
            previous=Path(folder)/'answer-and-analysis.pdf';previous.write_bytes(b'previous-reviewed-output')
            with patch('answer_pdf.browser_executables',return_value=['bad-browser']), \
                 patch('answer_pdf.subprocess.run',return_value=Mock(returncode=0,stderr=b'')):
                with self.assertRaises(RuntimeError):generate('测试','YW',[{**response(),'number':1}],Path(folder))
            self.assertEqual(previous.read_bytes(),b'previous-reviewed-output')


if __name__=='__main__':
    unittest.main()

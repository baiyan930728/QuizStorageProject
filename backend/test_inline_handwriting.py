"""Local fixtures only. Do not launch a real CLI or write to the production bank."""
import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import codex_assist
import inline_handwriting as inline
import page_transcription as pages
import server
import test_server
from test_solution_enhancements import response


def page():
    return dict(continuationHtml='', continuationBox=[], continuationFigureBox=[],
                continuationHandwritingBox=[], continuationMarkedFigure=False,
                continuationSection='', continuationNumber=0,
                questions=[dict(number=1, section='', parentNumber=0, subNumber=0,
                                stemHtml='<p>计算 4+5=____。</p>', confidence='high', notes='',
                                box=[.1,.1,.9,.25], figureBox=[], markedFigure=False,
                                handwritingBox=[.1,.3,.9,.6])])


class InlineTest(unittest.TestCase):
    def test_dedicated_prompts_and_cache(self):
        data = page()
        calls = []
        def spawn(cmd, **kwargs):
            def write_result(prompt, timeout):
                calls.append((cmd[cmd.index('--output-schema')+1],prompt))
                Path(cmd[cmd.index('--output-last-message')+1]).write_text(json.dumps(data),encoding='utf8')
                return '', None
            return Mock(returncode=0,communicate=write_result)
        with tempfile.TemporaryDirectory() as tmp, patch('codex_cli.require',return_value='fake'), patch('codex_cli.popen',spawn):
            work = Path(tmp)
            image = work/'page-001.png'
            Image.new('RGB',(600,600)).save(image)
            normal = pages.transcribe(image,'',1,work)
            first = pages.transcribe(image,'',1,work,handwritten=True)
            self.assertEqual(first,pages.transcribe(image,'',1,work,handwritten=True))
            self.assertNotIn('handwritingBox',normal[0])
            self.assertTrue(first[0]['handwritingBox'])
            self.assertEqual([s for s,_ in calls],[str(pages.SCHEMA),str(inline.SCHEMA)])
            self.assertEqual(calls[0][1],pages.prompt(1,''))
            self.assertIn('handwritingBox',calls[1][1])
        for mode in ('paired','question_only','answer_only','content_only'):
            prompt = codex_assist.prompt_for([dict(id='a',number=1,mode=mode)],mode=='paired',{})
            self.assertNotIn(inline.SOLVE_RULE,prompt)

    def test_bad_annotation(self):
        data=page()
        data['questions'][0]['handwritingBox']=[0,0,1,2]
        with self.assertRaises(ValueError):
            inline.parse(data)

    def test_upload_to_review(self):
        with tempfile.TemporaryDirectory() as tmp, patch('server.ROOT',Path(tmp)), patch('codex_assist.ROOT',Path(tmp)):
            self.exercise_upload()

    def exercise_upload(self):
        client = test_server.ServerTest()
        client.setUp()
        self.addCleanup(client.tearDown)
        runner = Mock()
        client.server.RequestHandlerClass = server.make_handler(client.db_path,codex_runner=runner)
        request = dict(entryMode=inline.MODE,sourceLabel='YW',questionFile=dict(
            filename='同卷.pdf',contentBase64=base64.b64encode(b'test').decode()))
        for invalid in [dict(request,answerFile=request['questionFile']),
                        dict(request,questionFile=dict(request['questionFile'],filename='卷.docx'))]:
            self.assertEqual(client.call('/api/uploads','POST',invalid)[0],400)

        def extract(path,folder):
            for n in range(1,4):
                Image.new('RGB',(600,600),'white').save(folder/f'page-{n:03}.png')
            return []
        with patch('server.extract',extract):
            status, saved=client.call('/api/uploads','POST',request)
        self.assertEqual(status,201,saved)
        self.assertEqual(saved['mode'],inline.MODE)
        uid=saved['id']
        root=server.ROOT/'data'/'uploads'/uid
        self.assertFalse((root/'answer').exists())
        first=page()
        first['questions'][0]['markedFigure']=True
        second=dict(page(),questions=[],continuationNumber=1,continuationHandwritingBox=[.1,.1,.9,.3])
        third=dict(second,continuationNumber=5)
        def transcribe(image,ocr,n,*args,**kwargs):
            self.assertTrue(kwargs['handwritten'])
            return inline.parse([first,second,third][n-1])
        with patch('page_transcription.transcribe',transcribe),patch('page_transcription._render_pdf_crop',return_value=False):
            self.assertEqual(pages.rebuild_upload(client.db_path,uid),1)
        d=client.call('/api/uploads/'+uid+'/drafts')[1][0]
        self.assertEqual(d['stemHtml'],first['questions'][0]['stemHtml'])
        self.assertTrue(any('辅助线' in w for w in d['warnings']))
        self.assertTrue(any('归属不明' in w for w in d['warnings']))
        with Image.open(root/Path(d['answerCropImage']).name) as crop:
            self.assertTrue(300<crop.height<400)
        def solve(cmd, **kwargs):
            images=[Path(cmd[i+1]).name for i,x in enumerate(cmd) if x=='--image']
            self.assertEqual(images,['question-001.png','handwriting-001.png'])
            def write_result(prompt,timeout):
                self.assertIn(inline.SOLVE_RULE,prompt)
                self.assertNotIn('无答案卷时按',prompt)
                answer=dict(response(),draftId=d['id'],stemHtml='',methodUsed='reference',
                            handwrittenMethod='凑十',methodDecision='核对无误',answerHtml='9',
                            analysisHtml='<p>4+5=9。</p>',checkExpression='4+5',checkResult='9')
                Path(cmd[cmd.index('--output-last-message')+1]).write_text(json.dumps(dict(questions=[answer])),encoding='utf8')
                return '',None
            return Mock(returncode=0,communicate=write_result)
        with patch('codex_cli.require',return_value='fake'),patch('codex_cli.popen',solve):
            result=codex_assist.run_group([d],root,False,catalog={})[0]
        inline.result_status(d,result)
        self.assertEqual(d['handwrittenMethod'],'凑十')
        inline.result_status(d,dict(methodUsed='independent'))
        self.assertEqual(d['handwrittenMethod'],'')
        self.assertIn('独立解题',d['answerMatchStatus'])

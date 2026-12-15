import tempfile
import unittest
from pathlib import Path
import teaching
from server import database, initialize
from travel_lessons import EXAMPLES, install
from travel_structure import detect_travel, TRAVEL
from travel_diagram import drawing
from test_solution_enhancements import draft, response
from codex_assist import validate_response, prompt_for


class TravelTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/'quiz.sqlite3'
        with database(self.path) as db:
            initialize(db)
            self.assertEqual(len(install(db)), 19)
            self.assertEqual(install(db), [])
        self.catalog = teaching.attach({}, self.path)

    def match(self, stem):
        return teaching.match(self.catalog, [dict(draft(), stemHtml=stem)], '')

    def test_examples(self):
        for key, _, stem, _ in EXAMPLES:
            with self.subTest(key=key):
                detail = self.match(stem+'请列式。')
                self.assertIn(TRAVEL[key], detail['structures'])
                self.assertEqual(detail['route'], key.split('_')[0])
                self.assertLessEqual(len(detail['context']), 1200)
                self.assertEqual({m['kind'] for m in detail['matches']},
                                 {'drawing','caution','method','example'})

    def test_variations_only_warn(self):
        for s in ['甲乙两人去50千米外，甲先骑自行车，放下车后步行，乙取车，同时到达。',
                  EXAMPLES[0][2]+'空车速度加倍。', EXAMPLES[1][2]+'另有两辆车。',
                  EXAMPLES[4][2]+'乙晚出发5分钟。', EXAMPLES[5][2]+'甲途中休息10分钟。']:
            self.assertEqual([m['kind'] for m in self.match(s)['matches']], ['caution'])
        for s in ['甲乙骑车相向而行，几小时相遇？','公交车往返两地，车上有40人。','汽车每次只能载两箱货物。']:
            self.assertFalse(detect_travel(s))

    def test_render(self):
        for idx, route, a in [(0,'shuttle',1),(4,'handoff',5)]:
            d = dict(draft(), stemHtml=EXAMPLES[idx][2])
            self.assertIn('行程图格式',prompt_for([d],False,self.catalog))
            data = dict(route=route,unit='份',rows=[dict(name='甲',before=0,ride=5,after=a),
                                                dict(name='乙',before=a,ride=5,after=0)])
            def clean(diagram):
                item = dict(response(),analysisDiagram=diagram,stemHtml=d['stemHtml'])
                return validate_response({'questions':[item]},[d],self.catalog)[0]
            self.assertIn('<svg',clean(data)['analysisHtml'])
            self.assertNotIn('<svg',clean(None)['analysisHtml'])
            data['rows'][1].update(before=3,ride=5+a-3)
            if route=='shuttle':
                data['rows'][1]['ride']=2
            self.assertEqual(clean(data)['analysisDiagramStatus'],'needs_review')
            with self.assertRaises(ValueError):
                drawing(data,route)

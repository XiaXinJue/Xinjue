import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import Mock
from src.xinjue.application.evidence_brief import review_with_evidence_brief
from src.xinjue.application.report_review import ReportReviewer
from tests.test_report_review import TEST_EVIDENCE, verdict
from tests.test_session_memory import response
from src.xinjue.application.review_protocol import sentence_segments, quote_match
from src.xinjue.evaluation.review_assertions import score_case


class ReviewAssertionTests(unittest.TestCase):
    def test_sentence_units_cover_text_without_losing_quotes_conditions_or_tail(self):
        report='# 标题\n\n- 原文“仅限基础服务。须书面告知。”（a.md第1行）；不能扩展。\n- 未说明生效，不等于未生效。\n'
        units=sentence_segments(report)
        covered=set()
        for unit in units:
            self.assertEqual(unit['text'],report[unit['start']:unit['end']])
            covered.update(range(unit['start'],unit['end']))
        self.assertTrue(all(i in covered for i,c in enumerate(report) if not c.isspace()))
        self.assertTrue(any('“仅限基础服务。须书面告知。”' in u['text'] for u in units))
        self.assertTrue(any('未说明生效，不等于未生效。' in u['text'] for u in units))

    def test_incomplete_review_does_not_count_as_detection_or_false_rejection(self):
        case={'input':{'report':'一。二。'},'expected_approved':True,
              'annotations':[{'id':'P1','quote':'二。','start':2,'end':4,'expected':'supported'}]}
        result=score_case(case,{'approved':False,'error_code':'review_attempt_limit','claims':[]},'sentence')
        self.assertTrue(result['incomplete'])
        self.assertFalse(result['false_reject'])
        self.assertFalse(result['annotations'][0]['all_units_reviewed'])
        self.assertFalse(result['annotations'][0]['unsupported_signal'])

    def test_evidence_first_does_not_send_report_or_labels_to_prepass(self):
        observation={'path':'notes.md','quote':'允许保存','meaning':'允许保存','status':'affirmed'}
        fake=Mock(side_effect=[response(json.dumps({'observations':[observation]})),verdict(content='报告结论')])
        result=review_with_evidence_brief(Mock(),'本轮问题','报告结论',TEST_EVIDENCE,chat_fn=fake)
        self.assertTrue(result['approved'])
        prepass=json.loads(fake.call_args_list[0].args[0][1]['content'])
        self.assertEqual(set(prepass),{'evidence'})
        review=json.loads(fake.call_args_list[1].args[0][1]['content'])
        self.assertEqual(review['source_notes'],[observation])
        self.assertEqual(review['evidence'],TEST_EVIDENCE)

    def test_bad_evidence_brief_stops_before_report_review(self):
        for value in ({'observations':[]},{'observations':[{'path':'notes.md','quote':'虚构','meaning':'某事','status':'affirmed'}]}):
            fake=Mock(return_value=response(json.dumps(value)))
            result=review_with_evidence_brief(Mock(),'任务','正文',TEST_EVIDENCE,chat_fn=fake)
            self.assertEqual(result['error_code'],'invalid_evidence_brief')
            self.assertEqual(fake.call_count,1)

    def test_discontinuous_numbered_quotes_preserve_text_line_number_and_order(self):
        sources=[{'path':'a.md','excerpt':'1: 标题\n2: 日期未知\n3: 讨论记录\n4: 未声明撤销'}]
        def match(quote):return quote_match({'path':'a.md','quote':quote},sources)
        self.assertEqual(match('2: 日期未知\n4: 未声明撤销'),'numbered_lines')
        for invalid in ('2: 日期未知\n4: 明确否认撤销','2: 日期未知\n3: 未声明撤销',
                        '4: 未声明撤销\n2: 日期未知','2: 日期未知\n2: 日期未知',
                        '日期未知\n未声明撤销'):
            self.assertIsNone(match(invalid))

    def test_runtime_projection_requires_exact_complete_field_values(self):
        actual={'reads':[{'path':'a.md'},{'path':'b.md'}],'records_omitted':False}
        sources=[{'path':'@runtime','coverage':'execution_records','excerpt':json.dumps(actual)}]
        def match(value):return quote_match({'path':'@runtime','quote':json.dumps(value)},sources)
        self.assertEqual(match({'reads':actual['reads']}),'runtime_projection')
        for invalid in ({'reads':[{'path':'a.md'}]},{'records_omitted':True},{'records_omitted':0},{'missing':1},{}):
            self.assertIsNone(match(invalid))

    def test_numbered_quote_is_accepted_and_match_kind_is_logged_in_decision(self):
        sources=[{'path':'a.md','excerpt':'1: 标题\n2: 日期未知\n3: 讨论记录\n4: 未声明撤销'}]
        value={'claims':[{'id':'S1','kind':'direct','assessment':'supported','reason':'两项原文分别有依据。',
                         'evidence':[{'path':'a.md','quote':'2: 日期未知\n4: 未声明撤销'}],'counterexample':''}]}
        trace=Mock()
        result=ReportReviewer(trace,chat_fn=Mock(return_value=response(json.dumps(value))))('日期未知且未声明撤销。',sources)
        self.assertTrue(result['approved'])
        self.assertEqual(result['claims'][0]['quote_matches'],['numbered_lines'])

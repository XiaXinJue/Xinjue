"""关键结论协议、非阻断建议与确定性交付的回归。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.xinjue.application.report_review import ReportReviewer
from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from src.xinjue.core.delivery import ReportDelivery
from src.xinjue.knowledge.documents import snapshot
from src.xinjue.storage.reports import report_excerpt
from src.xinjue.tools.documents import save_report
from tests.test_adaptive_reading import tool_response
from tests.test_session_memory import response
from tests.test_report_review import verdict, TEST_EVIDENCE


class ClaimReviewDeliveryTests(unittest.TestCase):
    def test_suggestions_do_not_block_and_task_is_included(self):
        fake = Mock(return_value=verdict(content='合理概括', suggestions=['可优化排版。']))
        review = ReportReviewer(Mock(), chat_fn=fake, task='回答用户问题')
        result = review('合理概括', TEST_EVIDENCE)
        self.assertTrue(result['approved'])
        self.assertEqual(result['suggestions'], ['可优化排版。'])
        self.assertEqual(json.loads(fake.call_args.args[0][1]['content'])['task'], '回答用户问题')

    def test_missing_fabricated_or_inconsistent_claims_are_rejected(self):
        claim = {'id': 'S1', 'kind': 'direct', 'assessment': 'supported', 'reason': '依据',
                 'evidence':[{'path':'notes.md','quote':'允许保存'}], 'counterexample':''}
        for value in (
            {'claims': [], 'issues': [], 'suggestions': []},
            {'claims': [dict(claim, id='S9')], 'issues': [], 'suggestions': []},
            {'claims': [dict(claim, evidence=[{'path':'notes.md','quote':'不存在'}])], 'issues': [], 'suggestions': []},
            {'claims': [claim], 'issues': [], 'suggestions': '不是数组'},
            {'claims': [dict(claim, reason='')], 'issues': [], 'suggestions': []},
        ):
            reviewer = ReportReviewer(Mock(), chat_fn=Mock(return_value=response(json.dumps(value))))
            self.assertEqual(reviewer('原文结论', TEST_EVIDENCE)['error_code'], 'invalid_review_response')

    def test_whole_report_issue_blocks_even_if_selected_claim_supported(self):
        fake = Mock(return_value=verdict(content='原文结论', issues=['另一处扩大了豁免范围。']))
        result = ReportReviewer(Mock(), chat_fn=fake)('原文结论\n豁免全部通知义务', TEST_EVIDENCE)
        self.assertFalse(result['approved'])
        self.assertEqual(result['error_code'], 'report_needs_revision')

    def test_excerpt_is_verbatim_and_does_not_take_other_sections(self):
        text = '# 报告\n\n## 结论\n- 期限30天。\n- 试用例外。\n\n## 限制\n另见资料。'
        excerpt = report_excerpt(text)
        self.assertIn('试用例外。', excerpt)
        self.assertIn(excerpt, text)
        self.assertNotIn('另见资料', excerpt)
        self.assertIn('省略', report_excerpt(text, limit=10))
        self.assertEqual(report_excerpt('没有结论章节'), '')

    def test_save_keeps_advice_out_of_report_and_returns_original_excerpt(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'notes.md').write_text('允许保存，保存不代表事实。', encoding='utf-8')
            source = {'path':'notes.md','start_line':1,'end_line':1,'sha256':snapshot(root,'notes.md')[1]}
            content = '# 报告\n## 结论\n允许保存，但不能据此认定事实。'
            reviewer = ReportReviewer(Mock(), chat_fn=Mock(return_value=verdict(content='允许保存，但不能据此认定事实。', suggestions=['可简化标题。'])))
            result = save_report(root, root/'out', 'r.md', content, [source], reviewer=reviewer)
            self.assertTrue(result['ok'])
            self.assertIn(result['delivery_excerpt'], content)
            self.assertEqual(result['suggestion_count'], 1)
            self.assertNotIn('可简化标题', Path(result['path']).read_text(encoding='utf-8'))

    def test_delivery_tracks_partial_failure_and_recovered_retries(self):
        delivery = ReportDelivery()
        delivery.observe('save_report', {'filename':'a.md'}, {'ok':True,'path':'/out/a.md','evidence_review':'not_reviewed'})
        delivery.observe('save_report', {'filename':'b.md'}, {'ok':False,'error':'未通过','issues':['结论无依据']})
        self.assertIn('尚未保存：b.md', delivery.render())
        self.assertIn('未进行语义复核', delivery.render())
        delivery.observe('save_report', {'filename':'b.md'}, {'ok':True,'path':'/out/b.md','evidence_review':'model_review_passed'})
        self.assertNotIn('尚未保存', delivery.render())
        self.assertIn('报告分段模型复核未发现阻断问题', delivery.render())
        delivery.observe('save_report', {'filename':'b.md'}, {'ok':False,'error':'同名文件已存在'})
        self.assertIn('已有成功报告保留', delivery.render())
        self.assertNotIn('尚未保存：b.md', delivery.render())

    def test_service_replaces_new_final_claims_and_persists_receipt(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            library = root/'library'
            library.mkdir()
            (library/'notes.md').write_text('只豁免期限，不豁免书面义务。', encoding='utf-8')
            source = {'path':'notes.md','start_line':1,'end_line':1,'sha256':snapshot(library,'notes.md')[1]}
            content = '# 报告\n## 结论\n只豁免期限，不豁免书面义务。'
            service = AgentService(data_root=root/'data', library_root=library)
            self.addCleanup(service.close)
            service.open_session()
            save = tool_response('save_report', {'filename':'r.md','content':content,'sources':[source]}, 1)
            with patch.object(agent, 'chat', side_effect=[save, response('豁免全部书面义务。')]), \
                 patch('src.xinjue.application.report_review.chat', return_value=verdict(content='只豁免期限，不豁免书面义务。', quote='只豁免期限')):
                result = service.send_message('保存报告并答复')
            self.assertEqual(result.status, 'completed')
            self.assertIn('只豁免期限，不豁免书面义务。', result.answer)
            self.assertNotIn('豁免全部书面义务。', result.answer)
            self.assertEqual(service.session.state['latest_answer']['text'], result.answer)
            self.assertEqual(service.session.messages[-1]['content'], result.answer)
            events = [json.loads(x) for x in result.trace_path.read_text(encoding='utf-8').splitlines()]
            self.assertTrue(any(e['event']=='delivery_rendered' and e['data']['original_answer']=='豁免全部书面义务。' for e in events))
            service.close()

"""复核格式恢复、原文覆盖与失败草稿的边界验证。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.xinjue.application.report_review import ReportReviewer
from src.xinjue.knowledge.documents import snapshot
from src.xinjue.knowledge.review_evidence import build_review_evidence
from src.xinjue.tools.documents import save_report
from src.xinjue.core.delivery import ReportDelivery
from tests.test_report_review import verdict, TEST_EVIDENCE
from tests.test_session_memory import response


class ReviewRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root/'notes.md'
        self.file.write_text('# 说明\n允许保存。\n保存不等于事实。\n', encoding='utf-8')
        self.source = {'path':'notes.md','start_line':2,'end_line':2,'sha256':snapshot(self.root,'notes.md')[1]}

    def test_format_recovery_is_bounded_and_reevaluates_same_evidence(self):
        fake = Mock(side_effect=[response('bad json'), verdict(content='草稿')])
        trace = Mock()
        reviewer = ReportReviewer(trace, chat_fn=fake)
        self.assertTrue(reviewer('草稿', TEST_EVIDENCE)['approved'])
        self.assertEqual(reviewer.attempts, 2)
        self.assertEqual(fake.call_args_list[0].args[0][1], fake.call_args_list[1].args[0][1])
        trace.record.assert_any_call('review_format_retry', previous_attempt=1)

    def test_recovery_may_reject_and_cannot_exceed_total_limit(self):
        fake = Mock(side_effect=[response('bad'), verdict('revise', ['无依据'], content='草稿')])
        reviewer = ReportReviewer(Mock(), chat_fn=fake, max_attempts=2)
        self.assertEqual(reviewer('草稿', TEST_EVIDENCE)['error_code'], 'report_needs_revision')
        self.assertEqual(reviewer('草稿', [])['error_code'], 'review_attempt_limit')
        self.assertEqual(fake.call_count, 2)
        invalid = Mock(return_value=response('bad'))
        reviewer = ReportReviewer(Mock(), chat_fn=invalid, max_attempts=3)
        self.assertEqual(reviewer('草稿', [])['error_code'], 'invalid_review_response')
        self.assertEqual(invalid.call_count, 2)
        self.assertEqual(reviewer('草稿', [])['error_code'], 'invalid_review_response')
        self.assertEqual(invalid.call_count, 3)

    def test_small_file_is_full_evidence_even_when_citation_is_partial(self):
        evidence = build_review_evidence(self.root, [self.source])
        self.assertEqual(evidence[0]['coverage'], 'full_file')
        self.assertEqual(evidence[0]['file_total_lines'], 3)
        self.assertEqual(evidence[0]['citation_ranges'], [{'start_line':2,'end_line':2}])
        self.assertIn('3: 保存不等于事实。', evidence[0]['excerpt'])

    def test_large_file_stays_cited_and_duplicate_citations_do_not_repeat_full_text(self):
        self.file.write_text('资料\n'*4000, encoding='utf-8')
        source = dict(self.source, sha256=snapshot(self.root,'notes.md')[1])
        evidence = build_review_evidence(self.root, [source, dict(source,start_line=3,end_line=3)])
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]['coverage'], 'context_ranges')
        self.assertEqual(evidence[0]['file_total_lines'], 4000)
        self.assertEqual(evidence[0]['excerpt'], '\n'.join(f'{i}: 资料' for i in range(1, 7)))
        self.assertEqual(evidence[0]['provided_ranges'], [{'start_line':1, 'end_line':6}])

    def test_rejected_drafts_are_unique_and_never_formal_reports(self):
        reject = Mock(return_value={'approved':False,'error_code':'report_needs_revision','issues':['需修改']})
        args = (self.root, self.root/'out', 'r.md', '草稿正文', [self.source])
        first = save_report(*args, reviewer=reject)
        second = save_report(*args, reviewer=reject)
        self.assertFalse(first['ok'])
        self.assertEqual(first['draft_status'], 'needs_revision')
        self.assertNotEqual(first['draft_path'], second['draft_path'])
        self.assertFalse((self.root/'out/r.md').exists())
        draft = Path(first['draft_path']).read_text(encoding='utf-8')
        self.assertIn('不是正式报告', draft)
        self.assertIn('草稿正文', draft)
        delivery = ReportDelivery()
        delivery.observe('save_report', {'filename':'r.md'}, first)
        self.assertIn('尚未保存', delivery.render())
        self.assertIn(first['draft_path'], delivery.render())

    def test_unavailable_review_and_failed_archive_have_distinct_results(self):
        reviewer = ReportReviewer(Mock(), chat_fn=Mock(side_effect=RuntimeError('offline')))
        result = save_report(self.root,self.root/'out','r.md','草稿',[self.source],reviewer=reviewer)
        self.assertEqual(result['draft_status'], 'review_incomplete')
        with patch('src.xinjue.tools.documents.save_review_draft', side_effect=ValueError('disk full')):
            result = save_report(self.root,self.root/'out','r.md','草稿',[self.source],reviewer=reviewer)
        self.assertIn('draft_error', result)
        self.assertNotIn('draft_path', result)

    def test_invalid_filename_is_rejected_before_review_or_archiving(self):
        reviewer = Mock()
        with self.assertRaises(ValueError):
            save_report(self.root,self.root/'out','../escape.md','草稿',[self.source],reviewer=reviewer)
        reviewer.assert_not_called()
        self.assertFalse((self.root/'out').exists())

    def test_failure_feedback_is_bounded_but_draft_retains_all_issues(self):
        issues = ['错误原因' * 100 + str(i) for i in range(10)]
        reject = Mock(return_value={'approved':False, 'error_code':'report_needs_revision',
                                    'issues':issues, 'claims':[{'claim':'大段报告'*2000}]})
        result = save_report(self.root,self.root/'out','r.md','草稿',[self.source],reviewer=reject)
        self.assertTrue(result['feedback_truncated'])
        self.assertEqual(result['issue_count'], 10)
        self.assertNotIn('claims', result)
        self.assertLess(len(json.dumps(result,ensure_ascii=False).encode()), 4000)
        self.assertIn(issues[-1], Path(result['draft_path']).read_text(encoding='utf-8'))

    def test_no_context_expansion_when_budget_is_exhausted(self):
        self.file.write_text('资料\n'*4000, encoding='utf-8')
        source = dict(self.source, sha256=snapshot(self.root,'notes.md')[1])
        evidence = build_review_evidence(self.root, [source], max_bytes=1)
        self.assertEqual(evidence[0]['coverage'], 'cited_ranges')
        self.assertEqual(evidence[0]['excerpt'], '2: 资料')

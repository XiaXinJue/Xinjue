"""覆盖缺口、假证据、部分复核和不确定状态的确定性回归。"""
import json
import unittest
from unittest.mock import Mock
from src.xinjue.application.report_review import ReportReviewer
from src.xinjue.application.review_protocol import report_segments
from tests.test_report_review import TEST_EVIDENCE
from tests.test_session_memory import response


def answer(request, assessment='supported', kind='direct'):
    payload = json.loads(request[1]['content'])
    return {'claims': [{'id': s['id'], 'kind': kind, 'assessment': assessment,
                       'reason': '核对指定证据。', 'evidence': [{'path': 'notes.md', 'quote': '允许保存'}],
                       'counterexample': '无额外前提。' if kind in ('inference', 'conflict') else ''}
                      for s in payload['segments']], 'issues': [], 'suggestions': []}


class CoverageTests(unittest.TestCase):
    def test_inventory_covers_all_non_whitespace_including_tail_and_long_paragraph(self):
        for text in ('标题\n\n正文。\n\n最后一句。\n', '  a\r\n \r\nb\r\n', '甲'*2000 + '\n', '  '):
            segments = report_segments(text)
            covered = set()
            for segment in segments:
                self.assertEqual(segment['text'], text[segment['start']:segment['end']])
                covered.update(range(segment['start'], segment['end']))
            self.assertTrue(all(i in covered for i, char in enumerate(text) if not char.isspace()))

    def test_every_segment_is_reviewed_across_batches(self):
        seen = []
        def chat(request, **kwargs):
            payload = json.loads(request[1]['content'])
            seen.extend(s['id'] for s in payload['segments'])
            return response(json.dumps(answer(request)))
        result = ReportReviewer(Mock(), chat_fn=chat, batch_size=2)('甲\n\n乙\n\n丙', TEST_EVIDENCE)
        self.assertTrue(result['approved'])
        self.assertEqual(seen, ['S1', 'S2', 'S3'])
        self.assertEqual(result['coverage']['checked_segments'], 3)

    def test_missing_duplicate_unknown_ids_and_fake_quote_fail_closed(self):
        def missing(v): v['claims'].pop()
        def duplicate(v): v['claims'][1]['id'] = 'S1'
        def unknown(v): v['claims'][1]['id'] = 'S99'
        def fake(v): v['claims'][0]['evidence'][0]['quote'] = '不允许保存'
        def wrong_file(v): v['claims'][0]['evidence'][0]['path'] = 'other.md'
        for mutate in (missing, duplicate, unknown, fake, wrong_file):
            def chat(request, **kwargs):
                value = answer(request)
                mutate(value)
                return response(json.dumps(value))
            result = ReportReviewer(Mock(), chat_fn=chat)('甲\n\n乙', TEST_EVIDENCE)
            self.assertEqual(result['error_code'], 'invalid_review_response')
            self.assertFalse(result['coverage']['complete'])

    def test_incomplete_second_batch_keeps_prior_decisions_without_approval(self):
        fake = Mock(side_effect=lambda request, **kwargs: response(json.dumps(answer(request))))
        result = ReportReviewer(Mock(), chat_fn=fake, max_attempts=1, batch_size=1)('甲\n\n乙', TEST_EVIDENCE)
        self.assertEqual(result['error_code'], 'review_attempt_limit')
        self.assertEqual(result['coverage']['checked_segments'], 1)
        self.assertFalse(result['approved'])

    def test_unsupported_cannot_pass_with_empty_issues(self):
        chat = lambda request, **kwargs: response(json.dumps(answer(request, 'unsupported')))
        result = ReportReviewer(Mock(), chat_fn=chat)('有错', TEST_EVIDENCE)
        self.assertEqual(result['error_code'], 'report_needs_revision')
        self.assertTrue(result['issues'])

    def test_insufficient_evidence_is_not_a_semantic_rejection(self):
        chat = lambda request, **kwargs: response(json.dumps(answer(request, 'insufficient_evidence')))
        result = ReportReviewer(Mock(), chat_fn=chat)('未知', TEST_EVIDENCE)
        self.assertEqual(result['error_code'], 'review_insufficient_evidence')
        self.assertTrue(result['coverage']['complete'])
        self.assertFalse(result['approved'])

    def test_conflict_requires_counterexample_and_prose_cannot_be_skipped(self):
        for skip in (True, False):
            def chat(request, **kwargs):
                value = answer(request, 'not_applicable' if skip else 'supported', 'non_claim' if skip else 'conflict')
                value['claims'][0]['counterexample'] = ''
                return response(json.dumps(value))
            result = ReportReviewer(Mock(), chat_fn=chat)('两者存在冲突', TEST_EVIDENCE)
            self.assertEqual(result['error_code'], 'invalid_review_response')

    def test_wrong_type_does_not_escape_validator(self):
        for field in ('id', 'kind', 'assessment', 'reason', 'evidence', 'counterexample'):
            def chat(request, **kwargs):
                value = answer(request)
                value['claims'][0][field] = {}
                return response(json.dumps(value))
            result = ReportReviewer(Mock(), chat_fn=chat)('陈述', TEST_EVIDENCE)
            self.assertFalse(result['approved'])

    def test_optional_advice_fields_do_not_replace_required_decisions(self):
        def chat(request, **kwargs):
            value = answer(request)
            return response(json.dumps({'claims':value['claims']}))
        result = ReportReviewer(Mock(), chat_fn=chat)('陈述', TEST_EVIDENCE)
        self.assertTrue(result['approved'])
        self.assertEqual(result['suggestions'], [])

    def test_retry_contains_specific_validation_error(self):
        requests = []
        def chat(request, **kwargs):
            requests.append(request)
            value = answer(request, kind='inference')
            if len(requests) == 1:
                value['claims'][0]['counterexample'] = ''
            return response(json.dumps(value))
        self.assertTrue(ReportReviewer(Mock(), chat_fn=chat)('推断', TEST_EVIDENCE)['approved'])
        self.assertIn('requires counterexample analysis', requests[1][0]['content'])

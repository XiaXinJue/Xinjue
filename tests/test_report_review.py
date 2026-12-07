"""报告复核关口：拒绝时不写文件，失败关闭，修订后可保存。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from src.xinjue.application.report_review import ReportReviewer
from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from src.xinjue.knowledge.documents import snapshot
from src.xinjue.tools.documents import save_report
from tests.test_session_memory import response
from src.xinjue.application.review_protocol import report_segments

TEST_EVIDENCE = [{'path': 'notes.md', 'excerpt': '1: 允许保存', 'coverage': 'full_file'}]


def verdict(value='approved', issues=None, content='草稿', suggestions=None, quote='允许保存'):
    return response(json.dumps({'claims': [{'id': s['id'], 'kind': 'direct',
        'assessment': 'supported' if value == 'approved' else 'unsupported', 'reason': '核对引用原文。',
        'evidence': [{'path':'notes.md','quote':quote}], 'counterexample':''} for s in report_segments(content)],
        'issues': issues or [], 'suggestions': suggestions or []}, ensure_ascii=False))


class ReportReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.library = self.root/'library'
        self.library.mkdir()
        self.file = self.library/'notes.md'
        self.file.write_text('允许保存模型回答。\n保存不代表已经核验。\n', encoding='utf-8')
        self.sources = [{'path': 'notes.md', 'start_line': 1, 'end_line': 2, 'sha256': snapshot(self.library,'notes.md')[1]}]

    def test_reject_then_revise_only_writes_approved_content(self):
        fake = Mock(side_effect=[verdict('revise', ['保存与核验不是同一件事，不能推断禁止保存。'], content='禁止保存模型回答。'),
                                 verdict(content='允许保存，但不能据此认定已核验。')])
        reviewer = ReportReviewer(Mock(), chat_fn=fake)
        bad = save_report(self.library, self.root/'out', 'r.md', '禁止保存模型回答。', self.sources, reviewer=reviewer)
        self.assertFalse(bad['ok'])
        self.assertEqual(bad['error_code'], 'report_needs_revision')
        self.assertFalse((self.root/'out'/'r.md').exists())
        good = save_report(self.library, self.root/'out', 'r.md', '允许保存，但不能据此认定已核验。', self.sources, reviewer=reviewer)
        self.assertTrue(good['ok'])
        self.assertEqual(good['evidence_review'], 'model_review_passed')
        request = json.loads(fake.call_args.args[0][1]['content'])
        self.assertIn('1: 允许保存模型回答。', request['evidence'][0]['excerpt'])
        self.assertEqual(fake.call_args.kwargs['tools'], [])

    def test_invalid_unavailable_or_over_limit_reviews_never_approve(self):
        for result in (response('bad json'), response('{"verdict":"approved","issues":["不支持"]}'),
                       response('{"verdict":"revise","issues":[]}'), response('{}'),
                       response('partial', reason='length'), response('{}', calls=[Mock()])):
            with self.subTest(result=result):
                reviewer = ReportReviewer(Mock(), chat_fn=Mock(return_value=result))
                self.assertFalse(reviewer('report', [])['approved'])
        fake = Mock(side_effect=RuntimeError('offline'))
        reviewer = ReportReviewer(Mock(), chat_fn=fake, max_attempts=1)
        self.assertEqual(reviewer('x', [])['error_code'], 'review_unavailable')
        self.assertEqual(reviewer('x', [])['error_code'], 'review_attempt_limit')
        self.assertEqual(fake.call_count, 1)
        bounded = ReportReviewer(Mock(), chat_fn=fake, input_budget_tokens=1024)
        self.assertEqual(bounded('x'*30000, [])['error_code'], 'review_input_too_large')

    def test_changes_during_review_block_save(self):
        def reviewing(content, evidence):
            self.file.write_text('已变化', encoding='utf-8')
            return {'approved': True}
        with self.assertRaises(ValueError):
            save_report(self.library, self.root/'out', 'r.md', '草稿', self.sources, reviewer=reviewing)
        self.assertFalse((self.root/'out'/'r.md').exists())

    def test_legacy_save_is_explicitly_unreviewed(self):
        result = save_report(self.library, self.root/'out', 'r.md', '草稿', self.sources)
        self.assertEqual(result['evidence_review'], 'not_reviewed')
        self.assertIn('未进行语义复核', Path(result['path']).read_text(encoding='utf-8'))

    def test_service_injects_reviewer_and_agent_can_revise(self):
        step = 0
        def main_chat(messages, tools, max_output_tokens):
            nonlocal step
            step += 1
            if step == 2:
                self.assertEqual(json.loads(messages[-1]['content'])['error_code'], 'report_needs_revision')
                self.assertFalse((self.root/'out'/'r.md').exists())
            if step == 3:
                self.assertEqual(json.loads(messages[-1]['content'])['evidence_review'], 'model_review_passed')
                return response('已保存')
            args = {'filename': 'r.md', 'content': '禁止保存' if step == 1 else '可保存但不代表核验', 'sources': self.sources}
            call = SimpleNamespace(id=f'c{step}', function=SimpleNamespace(name='save_report', arguments=json.dumps(args, ensure_ascii=False)))
            result = response(calls=[call], reason='tool_calls')
            result.message.model_dump.return_value = {'role': 'assistant', 'tool_calls': [
                {'id': call.id, 'type': 'function', 'function': {'name': 'save_report', 'arguments': call.function.arguments}}]}
            return result
        service = AgentService(session_root=self.root/'sessions', runs_root=self.root/'runs',
                               library_root=self.library, output_root=self.root/'out')
        try:
            service.open_session()
            with patch.object(agent, 'chat', side_effect=main_chat), patch('src.xinjue.application.report_review.chat', side_effect=[verdict('revise', ['不能从未核验推断禁止保存。'], content='禁止保存'), verdict(content='可保存但不代表核验')]) as review:
                result = service.send_message('整理资料并保存')
            self.assertEqual(result.status, 'completed')
            self.assertEqual(review.call_count, 2)
            events=[json.loads(line) for line in result.trace_path.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(sum(e['event']=='report_review_response' for e in events), 2)
            self.assertIn('可保存但不代表核验', (self.root/'out/r.md').read_text(encoding='utf-8'))
        finally:
            service.close()

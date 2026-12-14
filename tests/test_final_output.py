from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from src.xinjue.core.agent import run_turn
from src.xinjue.core.investigation import Investigation, PROGRESS_HEADER
from src.xinjue.core.task_policy import TaskPolicy
from src.xinjue.core.scope_review import apply_review, needs_scope_review


def response(content, tools=()):
    message = Mock(content=content, tool_calls=tools)
    message.model_dump.return_value = {"role": "assistant", "content": content}
    return SimpleNamespace(message=message, usage=None, model="test",
                           finish_reason="tool_calls" if tools else "stop")


class FinalOutputTests(TestCase):
    def test_link_only_current_complete_findings_to_read_sources(self):
        investigation = Investigation()
        source = dict(path='条款.md', sha256='v1', start_line=3, end_line=4)
        investigation.observe('read_file', {}, dict(source, ok=True, content='期限为三天。'))
        item = dict(question='期限', status='supported', sources=[source],
                    finding='期限为三天。', finding_kind='fact')
        investigation.update([item])
        answer = '- 期限为三天。\n不能确认期限为三天。'
        self.assertEqual(investigation.with_audit(answer),
                         '- 期限为三天。（原文明示：条款.md 第3–4行）\n不能确认期限为三天。')
        investigation.update([dict(item, status='unknown')])
        self.assertEqual(investigation.with_audit(answer), answer)

    def test_scope_review_replaces_only_cited_text(self):
        investigation = Investigation()
        investigation.observe('search_documents', {}, {'ok': True, 'matches': []})
        draft = '整体由规模驱动。分项贡献仍待核实。'
        verdict = '{"edits":[{"old":"整体由规模驱动。","new":"整体驱动尚待确认。"}]}'
        with patch("src.xinjue.core.agent.Investigation", return_value=investigation):
            answer, messages, _ = self.run_case_scope(draft, verdict)
        self.assertEqual(answer, '整体驱动尚待确认。分项贡献仍待核实。')
        self.assertEqual(messages[-1]['content'], answer)

    def run_case_scope(self, draft, verdict):
        messages = [dict(role='user', content='分析主要驱动因素')]
        trace = Mock()
        with patch("src.xinjue.core.agent.chat", side_effect=[response(draft), response(verdict)]) as chat:
            answer = run_turn(messages, trace)
        self.assertEqual(chat.call_args.kwargs['tools'], [])
        return answer, messages, trace

    def test_scope_guard_boundaries(self):
        self.assertFalse(needs_scope_review('营业收入是多少？', '其中营业收入为10元。'))
        self.assertIsNone(apply_review('甲甲', '{"edits":[{"old":"甲","new":"乙"}]}', True))
        self.assertIsNone(apply_review('甲', '{"edits":[{"old":"甲","new":"乙"}]}', False))
        self.assertEqual(apply_review('甲', '{"edits":[]}', False), '甲')

    def run_case(self, replies, limit=4):
        question = {"role": "user", "content": "是什么因素导致收入增长？"}
        messages = [question.copy()]
        trace = Mock()
        with patch("src.xinjue.core.agent.chat", side_effect=replies) as chat, patch(
                "src.xinjue.core.agent.execute_tool") as execute:
            answer = run_turn(messages, trace, task_policy=TaskPolicy(max_model_calls=limit))
        execute.assert_not_called()
        self.assertEqual(chat.call_count, len(replies))
        if len(replies) == 2:
            self.assertEqual(chat.call_args.kwargs["tools"], [])
            self.assertIn(question, chat.call_args.args[0])
        return answer, messages, trace

    def test_recovered_answer_only_in_history(self):
        valid = "现有证据无法区分价格和销量的贡献。"
        answer, messages, trace = self.run_case([response(PROGRESS_HEADER + " 内部状态"), response(valid)])
        self.assertEqual(answer, valid)
        self.assertEqual([m["content"] for m in messages[1:]], [valid])
        trace.record.assert_any_call("run_end", status="completed")

    def test_second_rejection_ends_without_publishing(self):
        for second in [response(PROGRESS_HEADER), response(" "), response(None, [Mock()])]:
            with self.subTest(second=second):
                answer, messages, trace = self.run_case([response(PROGRESS_HEADER), second])
                self.assertIn("本轮未完成", answer)
                self.assertEqual(len(messages), 1)
                self.assertFalse(any(c.args[0]=="final_answer" for c in trace.record.call_args_list))

    def test_budget_exhausted(self):
        answer, _, _ = self.run_case([response(PROGRESS_HEADER)], limit=1)
        self.assertIn("额度", answer)

    def test_pending_search_recovers_with_read_then_answer(self):
        investigation = Investigation()
        investigation.update([dict(question="两期收入", status="pending", sources=[])])
        investigation.observe("search_documents", {}, {"ok": True, "matches": []})
        call = SimpleNamespace(id="r", function=SimpleNamespace(name="read_document", arguments="{}"))
        read = response(None, [call])
        read.message.model_dump.return_value["tool_calls"] = [
            {"id": "r", "function": {"name": "read_document", "arguments": "{}"}}]
        trace = Mock()
        replies = [response(PROGRESS_HEADER), read, response("两期收入分别为10和9，同比下降。")]
        with patch("src.xinjue.core.agent.Investigation", return_value=investigation), patch(
                "src.xinjue.core.agent.chat", side_effect=replies) as chat, patch(
                "src.xinjue.core.agent.execute_tool", return_value=dict(ok=True, content="10、9",
                    path="report.md", sha256="v", start_line=1, end_line=2)) as execute:
            answer = run_turn([dict(role="user", content="比较收入")], trace)
        execute.assert_called_once()
        self.assertEqual(chat.call_args.kwargs["tools"], [])
        self.assertIn("同比下降", answer)
        self.assertEqual(len(investigation.reads), 1)

    def test_evidence_gap_is_valid(self):
        valid = "任务仍有待核实的事项，目前证据不足以判断销量的贡献。"
        self.assertEqual(self.run_case([response(valid)])[0], valid)

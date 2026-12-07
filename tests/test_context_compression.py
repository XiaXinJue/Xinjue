"""离线验证：python check_context_compression.py，不调用真实模型。"""
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.xinjue.core import agent
from src.xinjue.core.context_policy import ContextPolicy
from src.xinjue.core.context_compression import compress_history, SUMMARY_FIELDS
from src.xinjue.messages import message_groups


def response(content, finish_reason="stop", calls=None):
    """构造不访问API的模型响应替身。"""
    message = Mock(content=content, tool_calls=calls or [])
    message.model_dump.return_value = {"role": "assistant", "content": content}
    return SimpleNamespace(message=message, finish_reason=finish_reason,
                           usage={"prompt_tokens": 100, "completion_tokens": 50}, model="fake")


def summary_response():
    """返回符合六字段格式的模拟任务摘要。"""
    data = {key: [] for key in SUMMARY_FIELDS}
    data["goal"] = ["计算已付款订单总额"]
    data["facts_with_sources"] = ["orders.txt:2，已付款订单金额为120元"]
    data["pending"] = ["核对剩余订单"]
    return response(json.dumps(data, ensure_ascii=False))


def history():
    """构造包含旧历史、当前输入和配对工具结果的样本。"""
    return [
        {"role": "system", "content": "保留用户约束"},
        {"role": "user", "content": "只计算已付款订单"},
        {"role": "assistant", "content": "old " * 900},
        {"role": "user", "content": "继续核对并计算"},
        {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function",
         "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "orders.txt:2 金额120元"},
        {"role": "assistant", "content": "还需核对剩余订单"},
    ]


class CompressionTests(unittest.TestCase):
    """验证 CompressionTests。"""
    def setUp(self):
        # 压缩策略使用刻意缩小的预算测试，不依赖生产窗口大小。
        self.budget_patch = patch.object(agent, "DEFAULT_POLICY", ContextPolicy(input_limit_bytes=6656, headroom_bytes=1, tool_batch_bytes=20000, summary_input_bytes=6656, max_compressions=1))
        self.budget_patch.start()
        self.addCleanup(self.budget_patch.stop)

    def compress(self, messages, fake=None, total=8192, tools=None):
        """使用测试预算和模型替身调用真实压缩函数。"""
        return compress_history(messages, tools or [], Mock(),
            chat_fn=fake if fake is not None else Mock(return_value=summary_response()),
            context_budget_tokens=total, max_output_tokens=1024, safety_margin_tokens=512)

    def test_preserves_current_input_sources_and_tool_pair(self):
        """验证 preserves current input sources and tool pair。"""
        messages = history()
        original = copy.deepcopy(messages)
        candidate, reason = self.compress(messages)
        self.assertEqual(reason, "completed")
        self.assertEqual(messages, original)
        self.assertEqual(candidate[0], original[0])
        self.assertEqual(candidate[2:], original[3:])
        self.assertEqual(candidate[1]["role"], "assistant")
        self.assertIn("orders.txt:2", candidate[1]["content"])
        message_groups(candidate[1:])

    def test_invalid_and_truncated_summaries_leave_original(self):
        """验证 invalid and truncated summaries leave original。"""
        for result in (response("partial", "length"), response("not json"),
                       response("{}"), response("[]"), response('{"goal": "wrong"}'),
                       response("{}", calls=[{"id": "unexpected"}])):
            with self.subTest(result=result):
                messages = history()
                original = copy.deepcopy(messages)
                candidate, _ = self.compress(messages, Mock(return_value=result))
                self.assertIsNone(candidate)
                self.assertEqual(messages, original)

    def test_summary_call_error(self):
        """验证 summary call error。"""
        candidate, reason = self.compress(history(), Mock(side_effect=RuntimeError("offline")))
        self.assertIsNone(candidate)
        self.assertEqual(reason, "summary_call_failed")

    def test_summary_input_budget_prevents_call(self):
        """验证 summary input budget prevents call。"""
        messages = history()
        messages[2]["content"] *= 5
        fake = Mock()
        self.assertEqual(self.compress(messages, fake)[1], "summary_input_too_large")
        fake.assert_not_called()

    def test_fixed_input_or_tools_too_large(self):
        """验证 fixed input or tools too large。"""
        for large_input in (True, False):
            messages = history()
            tools = []
            if large_input:
                messages[3]["content"] = "x" * 9000
            else:
                tools = [{"description": "x" * 9000}]
            fake = Mock()
            self.assertEqual(self.compress(messages, fake, tools=tools)[1], "fixed_context_too_large")
            fake.assert_not_called()

    def test_retained_tool_result_too_large(self):
        """验证 retained tool result too large。"""
        messages = history()
        messages[5]["content"] = "x" * 9000
        fake = Mock()
        self.assertEqual(self.compress(messages, fake)[1], "retained_context_too_large")
        fake.assert_not_called()

    def test_bad_tool_pair_rejected(self):
        """验证 bad tool pair rejected。"""
        messages = history()
        messages[5]["tool_call_id"] = "wrong"
        fake = Mock()
        self.assertEqual(self.compress(messages, fake)[1], "invalid_history")
        fake.assert_not_called()

    def test_summary_must_fit_and_reduce_size(self):
        """验证 summary must fit and reduce size。"""
        data = {key: [] for key in SUMMARY_FIELDS}
        data["goal"] = ["x" * 8000]
        self.assertEqual(self.compress(history(), Mock(return_value=response(json.dumps(data))))[1],
                         "compressed_context_too_large")
        messages = history()
        messages[2]["content"] = "short"
        self.assertEqual(self.compress(messages)[1], "no_size_reduction")

    def test_agent_compresses_then_answers(self):
        """验证 agent compresses then answers。"""
        messages = history()
        # 工具定义占据输入预算；摘要调用不发送工具定义，所以旧历史仍可摘要。
        tools = [{"description": "x" * 3000}]
        trace = Mock()
        with patch.object(agent, "get_tool_definitions", return_value=tools), \
             patch.object(agent, "chat", side_effect=[summary_response(), response("总额120元")]) as fake, \
             patch.object(agent, "execute_tool") as execute:
            self.assertEqual(agent.run_turn(messages, trace), "总额120元")
        self.assertEqual(fake.call_count, 2)
        self.assertEqual(fake.call_args_list[0].kwargs["tools"], [])
        self.assertEqual(messages[-1]["content"], "总额120元")
        execute.assert_not_called()
        trace.record.assert_any_call("run_end", status="completed")

    def test_agent_failure_does_not_call_main_model_or_mutate(self):
        """验证 agent failure does not call main model or mutate。"""
        messages = history()
        original = copy.deepcopy(messages)
        with patch.object(agent, "get_tool_definitions", return_value=[{"description": "x" * 3000}]), \
             patch.object(agent, "chat", return_value=response("partial", "length")) as fake:
            self.assertIn("invalid_summary_response", agent.run_turn(messages, Mock()))
        fake.assert_called_once()
        self.assertEqual(messages, original)

    def test_one_compression_attempt_per_turn(self):
        """验证 one compression attempt per turn。"""
        messages = history()
        call = SimpleNamespace(id="new_call", function=SimpleNamespace(name="read_file", arguments="{}"))
        tool_response = response(None, "tool_calls", [call])
        tool_response.message.model_dump.return_value = {"role": "assistant", "tool_calls": [
            {"id": "new_call", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]}
        trace = Mock()
        with patch.object(agent, "get_tool_definitions", return_value=[{"description": "x" * 3000}]), \
             patch.object(agent, "chat", side_effect=[summary_response(), tool_response]) as fake, \
             patch.object(agent, "execute_tool", return_value={"text": "x" * 8000}), \
             patch("builtins.print"):
            answer = agent.run_turn(messages, trace)
        self.assertIn("再次超出预算", answer)
        self.assertEqual(fake.call_count, 2)
        trace.record.assert_any_call("run_end", status="context_budget_exceeded",
                                     reason="compression_attempt_limit", iteration=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

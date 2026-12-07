"""验证模型响应分支；模型和工具均使用替身。"""
import unittest

class ResponseTests(unittest.TestCase):
    """响应分支回归检查。"""
    def test_response(self):
        """检查回答、历史和工具执行是否符合预期。"""
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        from src.xinjue.core.agent import run_turn

        # 模拟模型返回的消息
        message = Mock()

        tool_call = {
            "id": "call_test_1",
            "type": "function",
            "function": {
                "name": "calculate",
                "arguments": "{}",
            },
        }

        message.tool_calls = [tool_call]
        message.model_dump.return_value = {
            "role": "assistant",
            "content": "",
            "tool_calls": [tool_call],
        }

        # 故意制造“结束原因与工具列表不一致”
        model_result = SimpleNamespace(
            message=message,
            usage=None,
            model="fake-model",
            finish_reason="stop",
        )

        messages = [{"role": "user", "content": "你好"}]
        original_messages = messages.copy()
        trace = Mock()

        with (
            patch("src.xinjue.core.agent.chat", return_value=model_result),
            patch("src.xinjue.core.agent.execute_tool") as fake_execute_tool,
        ):
            answer = run_turn(messages, trace)

        assert answer == "模型结束状态与工具调用列表不一致，本轮已停止。"
        assert messages == original_messages
        fake_execute_tool.assert_not_called()

        trace.record.assert_any_call(
            "run_end",
            status="invalid_response_structure",
            iteration=1,
            finish_reason="stop",
            has_tool_calls=True,
        )

        print("验证通过：结构不一致时停止，历史未改变，工具未执行。")

if __name__ == "__main__":
    unittest.main()

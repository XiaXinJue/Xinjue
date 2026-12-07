"""验证模型响应分支；模型和工具均使用替身。"""
import unittest

class ResponseTests(unittest.TestCase):
    """响应分支回归检查。"""
    def test_response(self):
        """检查回答、历史和工具执行是否符合预期。"""
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        from src.xinjue.core.agent import run_turn

        # 正常回答：有正文，没有工具调用。
        message = Mock()
        message.content = "你好！"
        message.tool_calls = []
        message.model_dump.return_value = {
            "role": "assistant",
            "content": "你好！",
        }

        model_result = SimpleNamespace(
            message=message,
            usage=None,
            model="fake-model",
            finish_reason="stop",
        )

        messages = [{"role": "user", "content": "你好"}]
        trace = Mock()

        with (
            patch("src.xinjue.core.agent.chat", return_value=model_result) as fake_chat,
            patch("src.xinjue.core.agent.execute_tool") as fake_execute_tool,
        ):
            answer = run_turn(messages, trace)

        assert answer == "你好！"
        assert messages == [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "你好！"},
        ]
        fake_chat.assert_called_once()
        fake_execute_tool.assert_not_called()

        trace.record.assert_any_call("final_answer", content="你好！")
        trace.record.assert_any_call("run_end", status="completed")

        print("验证通过：正常回答返回，消息已保存，未执行工具。")

if __name__ == "__main__":
    unittest.main()

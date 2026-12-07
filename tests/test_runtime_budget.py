"""生产窗口与批量工具响应的预算回归。"""
import unittest
from unittest.mock import Mock, patch
from src.xinjue.core import agent
from src.xinjue.core.context_budget import estimate_input_tokens
from src.xinjue.tools.registry import get_tool_definitions
from tests.test_session_memory import response


class RuntimeBudgetTests(unittest.TestCase):
    def test_two_recent_tool_groups_fit_without_compression(self):
        def request(ids):
            return {'role': 'assistant', 'tool_calls': [
                {'id': i, 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{}'}} for i in ids]}
        messages = [{'role': 'system', 'content': '资料助手'}, {'role': 'user', 'content': '比较三份资料'},
                    request(['list']), {'role': 'tool', 'tool_call_id': 'list', 'content': '文件清单'},
                    request(['a', 'b', 'c'])]
        messages += [{'role': 'tool', 'tool_call_id': i, 'content': '资料正文' * 150} for i in ('a', 'b', 'c')]
        self.assertGreater(estimate_input_tokens(messages, get_tool_definitions()), 6656)
        with patch.object(agent, 'chat', return_value=response('可以继续')) as chat, patch.object(agent, 'compress_history') as compress:
            self.assertEqual(agent.run_turn(messages, Mock()), '可以继续')
            chat.assert_called_once()
            compress.assert_not_called()

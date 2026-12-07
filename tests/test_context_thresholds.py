"""阈值、稳定前缀及终端状态的离线回归。"""
import io
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch
from src.xinjue.core.context_policy import DEFAULT_POLICY
from src.xinjue.core.context_window import ContextWindow
from src.xinjue.core.investigation import Investigation
from src.xinjue.core.request_context import with_retrieved_context
from src.xinjue.tools.disclosure import ToolDisclosure
from src.xinjue.tools.registry import TOOLS, get_tool_definitions
from src.xinjue.interfaces.context_status import ContextStatus
from src.xinjue.messages import validate_messages


class ContextThresholdTests(unittest.TestCase):
    def test_threshold_order_and_budget_ratio(self):
        for kwargs in ({'warn_percent': 85}, {'compact_goal_percent': 80}, {'recover_percent': 100}):
            with self.assertRaises(ValueError):
                replace(DEFAULT_POLICY, **kwargs)
        counter = Mock()
        counter.count.return_value = 800
        window = ContextWindow(replace(DEFAULT_POLICY, input_tokens=1000), counter, 100000)
        budget = window.check([], [])
        self.assertEqual(budget['occupancy'], .88)
        self.assertEqual(budget['budgeted_input_tokens'], 880)
        self.assertTrue(budget['allowed'])

    def test_cache_statistics_are_actual_and_unknown_stays_unknown(self):
        window = ContextWindow(DEFAULT_POLICY)
        self.assertEqual(window.observe({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 80}, 90)['cache_hit_ratio'], .8)
        self.assertEqual(window.observe({'prompt_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 0}}, 90)['cache_hit_ratio'], 0)
        self.assertIsNone(window.observe({'prompt_tokens': 100}, 90)['cache_hit_ratio'])
        self.assertIsNone(window.observe({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 200}, 90)['cache_hit_ratio'])

    def test_temporary_context_keeps_older_prefix_and_tool_pairs(self):
        messages = [{'role': 'system', 'content': '规则'}, {'role': 'user', 'content': '任务'},
                    {'role': 'assistant', 'content': '前期结果'},
                    {'role': 'assistant', 'tool_calls': [{'id': 'a', 'type': 'function',
                     'function': {'name': 'read_file', 'arguments': '{}'}}]},
                    {'role': 'tool', 'tool_call_id': 'a', 'content': '原文'}]
        candidate, _ = with_retrieved_context(messages, [], [{'source': 's', 'text': '旧信息'}], input_limit_bytes=20000)
        candidate = Investigation().inject(candidate, [], 20000)
        self.assertEqual(candidate[:3], messages[:3])
        self.assertEqual(candidate[-2:], messages[-2:])
        validate_messages(candidate)

    def test_tools_append_without_rewriting_catalogue_and_enable_group(self):
        registry = dict(TOOLS, update_investigation={'definition': {'function': {'name': 'update_investigation'}}},
                        pin_context={'definition': {'function': {'name': 'pin_context'}}})
        disclosure = ToolDisclosure(registry)
        before = get_tool_definitions(disclosure.visible())
        disclosure.activate(['inspect_documents'])
        after = get_tool_definitions(disclosure.visible())
        self.assertEqual(after[:len(before)], before)
        self.assertIn('pin_context', disclosure.visible())
        self.assertIn('update_investigation', disclosure.visible())

    def test_status_redirect_is_plain_text_and_tty_updates_one_line(self):
        budget = {'budgeted_input_tokens': 80000, 'input_limit_tokens': 100000,
                  'occupancy': .8, 'context_capacity_tokens': 1000000, 'context_state': '整理区'}
        for tty in (False, True):
            stream = io.StringIO()
            stream.isatty = lambda: tty
            status = ContextStatus(Mock(), stream)
            with patch('shutil.get_terminal_size', return_value=Mock(columns=200)):
                status({'event': 'request_token_budget', 'data': budget})
                status({'event': 'token_usage_check', 'data': {'cache_hit_ratio': .75, 'actual_input_tokens': 72000}})
                status({'event': 'run_end', 'data': {}})
            text = stream.getvalue()
            self.assertIn('80.0%', text)
            self.assertIn('缓存75%', text)
            self.assertEqual('\033' in text, tty)
            self.assertTrue(text.endswith('\n'))

"""上下文卸载的离线测试；不访问网络。"""
import copy
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.xinjue.core import agent
from src.xinjue.core.context_policy import ContextPolicy
from src.xinjue.core.context_budget import estimate_input_bytes
from src.xinjue.core.context_offload import compact_processed, limit_batch, size
from src.xinjue.application.service import AgentService
from src.xinjue.messages import validate_messages


def tool_group(name, result, arguments=None):
    return [{'role': 'assistant', 'tool_calls': [{'id': 'c1', 'type': 'function',
             'function': {'name': name, 'arguments': json.dumps(arguments or {})}}]},
            {'role': 'tool', 'tool_call_id': 'c1', 'content': json.dumps(result, ensure_ascii=False)}]


def read_result():
    return {'ok': True, 'path': 'x.md', 'start_line': 1, 'end_line': 20,
            'total_lines': 20, 'sha256': 'a'*64, 'has_more': False, 'next_start_line': None,
            'content': '\n'.join(f'{i}: ' + '资料内容'*30 for i in range(1, 21))}


class ContextOffloadTests(unittest.TestCase):
    def test_batch_shortening_preserves_lines_and_continuation(self):
        original = read_result()
        messages = tool_group('read_file', original)
        ok, changed, total = limit_batch(messages, 0, 1600)
        self.assertTrue(ok)
        self.assertEqual(changed, ['c1'])
        self.assertLessEqual(total, 1600)
        view = json.loads(messages[-1]['content'])
        self.assertEqual(view['end_line'], len(view['content'].splitlines()))
        self.assertEqual(view['next_start_line'], view['end_line'] + 1)
        self.assertTrue(original['content'].startswith(view['content']))
        self.assertEqual(view['sha256'], original['sha256'])
        validate_messages(messages)

    def test_current_unseen_body_stays_and_processed_body_can_be_offloaded(self):
        messages = tool_group('read_file', read_result())
        self.assertEqual(compact_processed(messages), (messages, []))
        messages.append({'role': 'assistant', 'content': '下一步'})
        original = copy.deepcopy(messages)
        candidate, changes = compact_processed(messages)
        self.assertTrue(changes)
        self.assertTrue(json.loads(candidate[1]['content'])['offloaded'])
        self.assertEqual(messages, original)
        validate_messages(candidate)

    def test_saved_report_removed_only_after_success(self):
        args = {'filename': 'r.md', 'content': '报告'*1500, 'sources': []}
        for success in (False, True):
            messages = tool_group('save_report', {'ok': success, 'path': 'outputs/r.md'}, args)
            candidate, changes = compact_processed(messages)
            self.assertEqual(bool(changes), success)
            self.assertEqual(json.loads(candidate[0]['tool_calls'][0]['function']['arguments'])['filename'], 'r.md')
            validate_messages(candidate)

    def test_non_rereadable_results_are_not_silently_lost(self):
        messages = tool_group('calculate', {'ok': True, 'result': 'x'*3000})
        original = copy.deepcopy(messages)
        self.assertFalse(limit_batch(messages, 0, 1000)[0])
        self.assertEqual(messages, original)

    def test_policy_validation(self):
        for kwargs in ({'input_limit_bytes': True}, {'headroom_bytes': 40000}, {'max_compressions': 0}):
            with self.assertRaises(ValueError):
                ContextPolicy(**kwargs)


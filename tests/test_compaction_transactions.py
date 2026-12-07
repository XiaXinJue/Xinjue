"""摘要前缀、按量保留及提交故障测试；只使用临时会话和模拟模型。"""
import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from src.xinjue.core.context_compression import compress_history, SUMMARY_FIELDS
from src.xinjue.core.context_policy import DEFAULT_POLICY
from src.xinjue.core.context_window import ContextWindow
from src.xinjue.core.context_recovery import TaskContext
from src.xinjue.core.context_selection import retained_group_count
from src.xinjue.models.profile import ModelProfile
from src.xinjue.models.token_count import TokenCounter
from src.xinjue.models import openai_chat
from src.xinjue.storage.session_memory import Session
from src.xinjue.storage.trace import Trace
from src.xinjue.messages import context_fingerprint, validate_messages
from tests.test_session_memory import response


class CompactionTransactionTests(unittest.TestCase):
    def setUp(self):
        self.policy = replace(DEFAULT_POLICY, input_tokens=15000, headroom_tokens=500, retain_tokens=200)
        self.window = ContextWindow(self.policy, TokenCounter(ModelProfile()), 1000000)
        self.messages = [{'role': 'system', 'content': '固定规则'}, {'role': 'user', 'content': '保留例外条件'},
                         {'role': 'assistant', 'content': '调查过程：核实证据。'*800},
                         {'role': 'user', 'content': '继续'}, {'role': 'assistant', 'content': '下一步读原文'}]
        self.ledger = TaskContext()
        self.ledger.capture(self.messages)
        self.tools = [{'type': 'function', 'function': {'name': 'read_file', 'description': '读文件',
                       'parameters': {'type': 'object', 'properties': {}}}}]
        summary = {key: [] for key in SUMMARY_FIELDS}
        summary['pending'] = ['回读原文']
        self.reply = response(json.dumps(summary))

    def compact(self, fake, trace=None):
        return compress_history(self.messages, self.tools, trace or Mock(), chat_fn=fake,
                                policy=self.policy, window=self.window, ledger=self.ledger)

    def test_summary_replays_prefix_and_tools_with_tool_execution_disabled(self):
        fake, trace = Mock(return_value=self.reply), Mock()
        candidate, status = self.compact(fake, trace)
        self.assertEqual(status, 'completed')
        request = fake.call_args.args[0]
        self.assertEqual(request[:-1], self.messages[:3])
        self.assertEqual(fake.call_args.kwargs['tools'], self.tools)
        self.assertEqual(fake.call_args.kwargs['tool_choice'], 'none')
        self.assertEqual(request[-1]['role'], 'user')
        self.assertEqual([m for m in candidate if m['role'] == 'user'], self.ledger.data['users'])
        validate_messages(candidate)
        events = [call.args[0] for call in trace.record.call_args_list]
        self.assertLess(events.index('compaction_transaction_start'), events.index('compaction_prepared'))
        self.assertLess(events.index('compaction_prepared'), events.index('context_compression_end'))

    def test_retention_is_budgeted_not_two_messages_and_preserves_tool_pair(self):
        groups = [[{'role': 'assistant', 'content': '调查内容'*3000}]]
        groups += [[{'role': 'assistant', 'content': '短步骤'}] for _ in range(4)]
        pair = [{'role': 'assistant', 'tool_calls': [{'id': 'a', 'type': 'function',
                 'function': {'name': 'read_file', 'arguments': '{}'}}]},
                {'role': 'tool', 'tool_call_id': 'a', 'content': '原文'}]
        groups.append(pair)
        count = retained_group_count(groups, self.window)
        self.assertGreater(count, 2)
        self.assertLess(count, len(groups))
        validate_messages(sum(groups[-count:], []))

    def test_concurrent_change_aborts_without_overwriting_new_input(self):
        def changed(*args, **kwargs):
            self.messages.append({'role': 'user', 'content': '新要求，不能丢失'})
            return self.reply
        candidate, reason = self.compact(changed)
        self.assertIsNone(candidate)
        self.assertEqual(reason, 'context_changed_during_compression')
        self.assertEqual(self.messages[-1]['content'], '新要求，不能丢失')

    def test_summary_tool_calls_are_rejected_and_never_executed(self):
        candidate, reason = self.compact(Mock(return_value=response(calls=[Mock()], reason='tool_calls')))
        self.assertIsNone(candidate)
        self.assertEqual(reason, 'invalid_summary_response')

    def test_session_commit_and_reopen(self):
        with TemporaryDirectory() as tmp:
            session = Session(root=Path(tmp)/'sessions')
            sid = session.session_id
            try:
                trace = Trace(session=session, runs_root=Path(tmp)/'runs')
                trace.record('history_checkpoint', messages=self.messages)
                candidate, status = self.compact(Mock(return_value=self.reply), trace)
                self.assertEqual(status, 'completed')
                self.assertEqual(session.state['compaction']['status'], 'committed')
                self.assertEqual(session.state['compaction']['after_hash'], context_fingerprint(candidate))
                self.assertEqual(session.messages, candidate)
            finally:
                session.close()
            restored = Session(sid, root=Path(tmp)/'sessions')
            try:
                self.assertEqual(restored.messages, candidate)
                self.assertEqual(restored.state['compaction']['status'], 'committed')
            finally:
                restored.close()

    def test_commit_write_failure_preserves_previous_checkpoint(self):
        with TemporaryDirectory() as tmp:
            session = Session(root=Path(tmp)/'sessions')
            try:
                trace = Trace(session=session, runs_root=Path(tmp)/'runs')
                trace.record('history_checkpoint', messages=self.messages)
                save = session.save
                def fail_commit():
                    if session.state.get('compaction', {}).get('status') == 'committed':
                        raise OSError('simulated disk error')
                    save()
                with patch.object(session, 'save', side_effect=fail_commit):
                    with self.assertRaises(OSError):
                        self.compact(Mock(return_value=self.reply), trace)
                self.assertEqual(session.messages, self.messages)
                self.assertEqual(session.state['compaction']['status'], 'aborted')
                state = json.loads((session.directory/'state.json').read_text(encoding='utf-8'))
                self.assertEqual(state['messages'], self.messages)
            finally:
                session.close()

    def test_interrupted_start_is_closed_on_new_run_without_replay(self):
        with TemporaryDirectory() as tmp:
            session = Session(root=Path(tmp)/'sessions')
            try:
                trace = Trace(session=session, runs_root=Path(tmp)/'runs')
                original = copy.deepcopy(session.messages)
                trace.record('compaction_transaction_start', operation_id='interrupted', before_hash=context_fingerprint(original))
                trace.record('run_start', user_input='继续')
                self.assertEqual(session.messages, original)
                self.assertEqual(session.state['compaction']['reason'], 'previous_run_interrupted')
            finally:
                session.close()

    def test_chat_adapter_passes_none_tool_choice(self):
        client = Mock()
        client.chat.completions.create.return_value = Mock(choices=[Mock(message=Mock(), finish_reason='stop')], usage=None, model='test')
        with patch.object(openai_chat, 'OpenAI', return_value=client), patch.object(openai_chat, 'get_api_key', return_value='test'):
            openai_chat.chat(self.messages, self.tools, max_output_tokens=100, tool_choice='none')
        self.assertEqual(client.chat.completions.create.call_args.kwargs['tool_choice'], 'none')

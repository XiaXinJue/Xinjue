"""新上下文策略：真实本地分词、受保护恢复、按需工具及故障注入；不调用云端。"""
import copy
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
try:
    import httpx
except ImportError:
    import httpx2 as httpx
from openai import APITimeoutError

from src.xinjue.core import agent
from src.xinjue.core.context_policy import DEFAULT_POLICY
from src.xinjue.core.context_window import ContextWindow
from src.xinjue.core.context_recovery import TaskContext, release_redundant, recover_history
from src.xinjue.core.context_compression import compress_history, SUMMARY_FIELDS
from src.xinjue.models.profile import ModelProfile, identify_provider, model_scope
from src.xinjue.models.token_count import TokenCounter
from src.xinjue.models import openai_chat
from src.xinjue.tools.disclosure import ToolDisclosure
from src.xinjue.tools.registry import TOOLS, get_tool_definitions
from src.xinjue.messages import validate_messages
from src.xinjue.application.service import AgentService
from tests.test_adaptive_reading import tool_response
from tests.test_session_memory import response


def group(name, args, result, ident):
    return [{'role': 'assistant', 'tool_calls': [{'id': ident, 'type': 'function',
             'function': {'name': name, 'arguments': json.dumps(args, ensure_ascii=False)}}]},
            {'role': 'tool', 'tool_call_id': ident, 'content': json.dumps(result, ensure_ascii=False)}]


class ContextManagementTests(TestCase):
    def setUp(self):
        self.profile = ModelProfile()
        self.counter = TokenCounter(self.profile)

    def test_real_tokenizer_and_capacity_are_not_byte_counts(self):
        messages = [{'role': 'user', 'content': '请调查资料中的有效期限与例外条件。'*2000}]
        actual = self.counter.count(messages, [])
        self.assertGreater(len(json.dumps(messages, ensure_ascii=False).encode('utf-8')), 32768)
        self.assertLess(actual, len(json.dumps(messages, ensure_ascii=False).encode('utf-8')))
        window = ContextWindow(DEFAULT_POLICY, self.counter, self.profile.context_tokens)
        self.assertTrue(window.check(messages, [])['allowed'])
        self.assertFalse(window.check(messages, [])['server_exact'])
        self.assertEqual(window.observe({'prompt_tokens': actual + 100}, actual)['difference_tokens'], 100)
        self.assertGreaterEqual(window.check(messages, [])['template_reserve_tokens'], 100)

    def test_model_identification_and_unknown_tokenizer_require_configuration(self):
        self.assertEqual(identify_provider('https://api.deepseek.com/v1'), 'deepseek')
        self.assertEqual(identify_provider('https://api.deepseek.com.evil.example'), 'custom')
        with self.assertRaises(ValueError):
            ModelProfile(model='unknown')
        with self.assertRaises(ValueError):
            ModelProfile(base_url='https://user:secret@example.org')
        with self.assertRaises(ValueError):
            TokenCounter(ModelProfile(tokenizer='missing-tokenizer.json'))

    def test_full_request_over_32kb_does_not_compress(self):
        messages = [{'role': 'user', 'content': '资料全文需要核对。'*3000}]
        with patch.object(agent, 'chat', return_value=response('已处理')) as chat, patch.object(agent, 'compress_history') as compress:
            self.assertEqual(agent.run_turn(messages, Mock()), '已处理')
            chat.assert_called_once()
            compress.assert_not_called()

    def test_disclosure_keeps_core_and_activates_before_execution(self):
        disclosure = ToolDisclosure(TOOLS)
        first = disclosure.visible()
        self.assertIn('read_file', first)
        self.assertIn('save_report', first)
        self.assertNotIn('calculate', first)
        self.assertLess(self.counter.count([], get_tool_definitions(first)),
                        self.counter.count([], get_tool_definitions(TOOLS)))
        disclosure.activate(['calculate'])
        self.assertIn('calculate', disclosure.visible())
        with self.assertRaises(ValueError):
            disclosure.activate(['invented'])
        responses = [tool_response('enable_tools', {'names': ['calculate']}, 1),
                     tool_response('calculate', {'operation': 'add', 'a': 2, 'b': 3}, 2), response('5')]
        with patch.object(agent, 'chat', side_effect=responses) as chat:
            self.assertEqual(agent.run_turn([{'role': 'user', 'content': '计算'}], Mock()), '5')
            self.assertIn('calculate', [t['function']['name'] for t in chat.call_args_list[1].kwargs['tools']])

    def test_duplicate_results_release_only_identical_versions(self):
        result = {'ok': True, 'content': '原文'*1000, 'path': 'a.md', 'sha256': 'a'*64, 'start_line': 1, 'end_line': 2}
        messages = group('read_file', {'path': 'a.md'}, result, 'a') + group('read_file', {'path': 'a.md'}, result, 'b')
        original = copy.deepcopy(messages)
        candidate, changes = release_redundant(messages)
        self.assertEqual(changes[0]['kind'], 'identical_result')
        self.assertEqual(json.loads(candidate[1]['content'])['duplicate_of'], 'b')
        self.assertEqual(messages, original)
        validate_messages(candidate)
        messages[-1]['content'] = json.dumps(dict(result, sha256='b'*64))
        self.assertEqual(release_redundant(messages)[1], [])

    def test_superseded_failure_draft_is_released_but_latest_is_preserved(self):
        args = {'filename': 'r.md', 'content': '失败草稿'*3000, 'sources': []}
        messages = group('save_report', args, {'ok': False, 'draft_path': 'draft1.md'}, 'a')
        messages += group('save_report', dict(args, content='修订草稿'), {'ok': False, 'draft_path': 'draft2.md'}, 'b')
        candidate, changes = release_redundant(messages)
        self.assertEqual(changes[0]['kind'], 'superseded_draft')
        self.assertEqual(candidate[2:], messages[2:])
        self.assertIn('draft1.md', candidate[1]['content'])

    def test_high_pressure_recovers_preserving_all_users_sources_and_pins(self):
        policy = replace(DEFAULT_POLICY, input_tokens=6000, headroom_tokens=500, safety_tokens=200, progressive_tools=False)
        messages = [{'role': 'user', 'content': '目标：不要覆盖 D:/报告.md'},
                    {'role': 'assistant', 'content': '旧的调查过程 '*12000},
                    {'role': 'user', 'content': '补充：例外条件必须保留。'},
                    {'role': 'assistant', 'content': '正在核对'}]
        saved = {'users': [], 'sources': [{'path': 'a.md', 'sha256': 'a'*64, 'start_line': 1, 'end_line': 3}],
                 'receipts': [], 'pins': ['只有书面同意才允许延长；a.md:3，待原文复核'], 'items': []}
        trace = Mock()
        with patch.object(agent, 'compress_history', return_value=(None, 'invalid_summary_json')) as summary, \
             patch.object(agent, 'chat', return_value=response('接续调查')) as chat, patch.object(agent, 'execute_tool') as execute:
            self.assertEqual(agent.run_turn(messages, trace, context_policy=policy, protected_context=saved), '接续调查')
            summary.assert_not_called()
            execute.assert_not_called()
            request = chat.call_args.args[0]
            self.assertEqual([m['content'] for m in request if m['role'] == 'user'],
                             ['目标：不要覆盖 D:/报告.md', '补充：例外条件必须保留。'])
            self.assertIn(saved['pins'][0], json.dumps(request, ensure_ascii=False))
            self.assertIn('a.md', json.dumps(request, ensure_ascii=False))
            validate_messages(messages)

    def test_protected_context_overflow_does_not_delete_requirements(self):
        messages = [{'role': 'user', 'content': '必须保留要求 '*6000}]
        original = copy.deepcopy(messages)
        ledger = TaskContext()
        ledger.capture(messages)
        window = ContextWindow(replace(DEFAULT_POLICY, input_tokens=1000, headroom_tokens=100), self.counter, 1_000_000)
        self.assertIsNone(recover_history(messages, ledger, [], window))
        self.assertEqual(messages, original)

    def test_transport_failures_open_circuit_without_executing_tools(self):
        error = APITimeoutError(request=httpx.Request('POST', 'https://example.org'))
        trace = Mock()
        with patch.object(agent, 'chat', side_effect=error) as chat, patch.object(agent, 'execute_tool') as execute:
            self.assertIn('熔断', agent.run_turn([{'role': 'user', 'content': '继续'}], trace))
            self.assertEqual(chat.call_count, 2)
            execute.assert_not_called()
            trace.record.assert_any_call('run_end', status='model_circuit_open', reason='consecutive_transport_failures')

    def test_task_context_survives_session_reopen(self):
        with TemporaryDirectory() as tmp:
            service = AgentService(data_root=Path(tmp)/'data', review_reports=False)
            try:
                sid = service.open_session().session_id
                with patch.object(agent, 'chat', return_value=response('完成')):
                    self.assertEqual(service.send_message('保留路径 D:/原文.md').status, 'completed')
                saved = copy.deepcopy(service.session.state['task_context'])
                service.close()
                service.open_session(sid)
                self.assertEqual(service.session.state['task_context'], saved)
                self.assertIn('D:/原文.md', saved['users'][0]['content'])
            finally:
                service.close()

    def test_successful_summary_cannot_drop_earlier_user_constraints(self):
        messages = [{'role': 'user', 'content': '不可覆盖；证据路径是 D:/资料/a.md'},
                    {'role': 'assistant', 'content': '调查过程：待核实。'*600},
                    {'role': 'user', 'content': '继续，保留例外。'},
                    {'role': 'assistant', 'content': '准备下一步'}]
        ledger = TaskContext()
        ledger.capture(messages)
        ledger.pin('条件必须同时成立，a.md:2–3，未核验')
        policy = replace(DEFAULT_POLICY, input_tokens=10000, headroom_tokens=500)
        window = ContextWindow(policy, self.counter, self.profile.context_tokens)
        summary = {key: [] for key in SUMMARY_FIELDS}
        summary['pending'] = ['核对原文']  # 模型故意遗漏所有用户约束。
        candidate, reason = compress_history(messages, [], Mock(), policy=policy, window=window,
            ledger=ledger, chat_fn=Mock(return_value=response(json.dumps(summary))))
        self.assertEqual(reason, 'completed')
        self.assertEqual([m for m in candidate if m['role'] == 'user'], ledger.data['users'])
        self.assertIn(ledger.data['pins'][0], json.dumps(candidate, ensure_ascii=False))
        validate_messages(candidate)

    def test_invalid_early_summary_keeps_original_context_and_continues(self):
        messages = [{'role': 'user', 'content': '不要覆盖原报告'},
                    {'role': 'assistant', 'content': '调查过程：待核实。'*600},
                    {'role': 'user', 'content': '继续核对'},
                    {'role': 'assistant', 'content': '尚未完成'}]
        policy = replace(DEFAULT_POLICY, input_tokens=4800, headroom_tokens=500, progressive_tools=False)
        trace = Mock()
        with patch.object(agent, 'get_tool_definitions', return_value=[]), patch.object(agent, 'chat', side_effect=[response('invalid json'), response('恢复后继续核对')]) as chat:
            self.assertEqual(agent.run_turn(messages, trace, context_policy=policy), '恢复后继续核对')
            self.assertEqual(chat.call_count, 2)
            self.assertEqual(chat.call_args_list[0].kwargs['tools'], [])
            trace.record.assert_any_call('context_compression_end', status='failed', reason='invalid_summary_json')
            self.assertTrue(any('调查过程：待核实。'*600 == m.get('content') for m in messages))

    def test_tool_failure_circuit_does_not_repeat_fourth_execution(self):
        replies = [tool_response('read_file', {'path': 'missing.md'}, i) for i in range(4)] + [response('资料缺失')]
        with patch.object(agent, 'chat', side_effect=replies), \
             patch.object(agent, 'execute_tool', return_value={'ok': False, 'error': 'missing'}) as execute:
            messages = [{'role': 'user', 'content': '读资料'}]
            self.assertEqual(agent.run_turn(messages, Mock()), '资料缺失')
            self.assertEqual(execute.call_count, 3)
            self.assertEqual(json.loads(messages[-2]['content'])['error_code'], 'tool_circuit_open')

    def test_resolved_error_and_superseded_plan_release_keep_latest(self):
        args = {'path': 'a.md'}
        messages = group('read_file', args, {'ok': False, 'error': '临时不可用'*1000}, 'a')
        messages += group('read_file', args, {'ok': True, 'content': '原文'}, 'b')
        messages += group('update_investigation', {'items': [{'question': '问题'*100, 'status': 'pending', 'sources': []}]}, {'ok': True}, 'c')
        messages += group('update_investigation', {'items': [{'question': '问题', 'status': 'unknown', 'sources': []}]}, {'ok': True}, 'd')
        candidate, changes = release_redundant(messages)
        self.assertEqual({c['kind'] for c in changes}, {'resolved_failure', 'superseded_plan'})
        self.assertEqual(candidate[-2:], messages[-2:])
        validate_messages(candidate)

    def test_recovery_preserves_saved_receipt_without_replaying_write(self):
        messages = [{'role': 'user', 'content': '生成报告'}]
        receipt = {'ok': True, 'path': 'outputs/r.md', 'evidence_review': 'model_review_passed'}
        messages += group('save_report', {'filename': 'r.md', 'content': '报告内容'*5000, 'sources': []}, receipt, 'saved')
        ledger = TaskContext()
        ledger.capture(messages)
        window = ContextWindow(replace(DEFAULT_POLICY, input_tokens=2000, headroom_tokens=100), self.counter, 1_000_000)
        candidate = recover_history(messages, ledger, [], window)
        self.assertIsNotNone(candidate)
        self.assertFalse(any(m.get('tool_calls') for m in candidate))
        self.assertIn('outputs/r.md', json.dumps(candidate, ensure_ascii=False))
        self.assertEqual(ledger.data['receipts'][0]['result'], receipt)
        validate_messages(candidate)

    def test_model_scope_routes_endpoint_model_and_credentials(self):
        profile = ModelProfile(model='custom-model', base_url='https://models.example.org/v1',
                               context_tokens=64000, tokenizer=self.profile.tokenizer, api_key_env='TEST_MODEL_KEY')
        client = Mock()
        client.chat.completions.create.return_value = Mock(
            choices=[Mock(message=Mock(), finish_reason='stop')], usage=None, model='custom-model')
        with patch.dict('os.environ', {'TEST_MODEL_KEY': 'test-only'}), model_scope(profile), \
             patch.object(openai_chat, 'OpenAI', return_value=client) as factory:
            openai_chat.chat([{'role': 'user', 'content': 'test'}], [], max_output_tokens=100)
            self.assertEqual(factory.call_args.kwargs['base_url'], profile.base_url)
            self.assertEqual(factory.call_args.kwargs['api_key'], 'test-only')
            kwargs = client.chat.completions.create.call_args.kwargs
            self.assertEqual(kwargs['model'], profile.model)
            self.assertNotIn('extra_body', kwargs)

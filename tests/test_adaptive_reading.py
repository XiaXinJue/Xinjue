"""规模分流、全文证据、执行额度与检索替换的离线验收。"""
import json
from dataclasses import replace
from src.xinjue.core.context_policy import DEFAULT_POLICY
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from src.xinjue.core.context_offload import compact_processed, limit_batch
from src.xinjue.core.task_policy import TaskPolicy
from src.xinjue.core.context_budget import estimate_input_bytes
from src.xinjue.interfaces.cli import main
from src.xinjue.knowledge.reading import encoded_bytes
from src.xinjue.tools.registry import create_registry, execute_tool
from tests.test_session_memory import response


def tool_response(name, args, index):
    call = SimpleNamespace(id=f'c{index}', function=SimpleNamespace(
        name=name, arguments=json.dumps(args, ensure_ascii=False)))
    result = response(calls=[call], reason='tool_calls')
    result.message.model_dump.return_value = {'role': 'assistant', 'tool_calls': [
        {'id': call.id, 'type': 'function', 'function': {'name': name, 'arguments': call.function.arguments}}]}
    return result


class AdaptiveReadingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.library = self.base / 'library'
        self.library.mkdir()
        (self.library / 'small.md').write_bytes(b'\xef\xbb\xbf# Notes\r\nA synonym: recollection.\r\n')
        (self.library / 'large.txt').write_text('长期记忆与资料检索\n' * 600, encoding='utf-8')
        self.registry = create_registry(self.library, self.base / 'reports')

    def execute(self, name, args, budget=6000):
        return execute_tool(name, json.dumps(args), registry=self.registry, result_budget_bytes=budget)

    def test_inspection_selects_full_text_or_search_and_counts_original_bytes(self):
        result = self.execute('inspect_documents', {'paths': ['small.md', 'large.txt', 'small.md']})
        self.assertTrue(result['scope_complete'])
        self.assertEqual(result['file_count'], 2)
        small, large = result['entries']
        self.assertEqual(small['file_bytes'], (self.library / 'small.md').stat().st_size)
        self.assertEqual(small['characters'], len((self.library/'small.md').read_bytes().decode('utf-8-sig')))
        self.assertEqual(small['strategy'], 'full_read')
        self.assertEqual(large['strategy'], 'search')
        self.assertEqual(result['strategy'], 'search_or_batch')
        full = self.execute('read_document', {'path': 'small.md'})
        self.assertEqual(small['full_result_bytes'], encoded_bytes(full))
        self.assertEqual(small['sha256'], full['sha256'])
        self.assertIn('recollection', full['content'])
        self.assertTrue(full['full_document'])
        self.assertFalse(full['has_more'])
        rejected = self.execute('read_document', {'path': 'large.txt'})
        self.assertFalse(rejected['ok'])
        self.assertNotIn('content', rejected)

    def test_reading_rechecks_changed_files_and_dynamic_budget(self):
        before = self.execute('inspect_documents', {'paths': ['small.md']})['entries'][0]
        self.assertFalse(self.execute('read_document', {'path': 'small.md'}, 100)['ok'])
        (self.library / 'small.md').write_text('changed\n', encoding='utf-8')
        after = self.execute('read_document', {'path': 'small.md'})
        self.assertNotEqual(before['sha256'], after['sha256'])
        self.assertIn('changed', after['content'])

    def test_errors_and_roots_are_explicit(self):
        for path in ('missing.md', '../escape.txt'):
            result = self.execute('inspect_documents', {'paths': [path]})
            self.assertFalse(result['scope_complete'])
            self.assertEqual(len(result['errors']), 1)
            self.assertFalse(self.execute('read_document', {'path': path})['ok'])
        for args in ({'paths': []}, {'paths': ['small.md'], 'max_result_bytes': 99999}):
            self.assertFalse(self.execute('inspect_documents', args)['ok'])
        (self.library / 'bad.txt').write_bytes(b'\xff')
        self.assertFalse(self.execute('inspect_documents', {'paths': ['bad.txt']})['scope_complete'])

    def test_full_read_can_be_compacted_without_claiming_full_delivery(self):
        read = self.execute('read_document', {'path': 'small.md'})
        read['content'] += '\n' + '\n'.join(f'{i}: ' + 'x'*100 for i in range(3, 30))
        read['end_line'] = read['total_lines'] = 29
        data = tool_response('read_document', {'path': 'small.md'}, 1).message.model_dump()
        messages = [data, {'role': 'tool', 'tool_call_id': 'c1', 'content': json.dumps(read)}]
        self.assertTrue(limit_batch(messages, 0, 1000)[0])
        view = json.loads(messages[1]['content'])
        self.assertFalse(view['full_document'])
        self.assertTrue(view['has_more'])
        messages.append({'role': 'assistant', 'content': '已处理'})
        compact, changes = compact_processed(messages)
        self.assertTrue(changes)
        self.assertTrue(json.loads(compact[1]['content'])['offloaded'])

    def test_retriever_can_be_injected_through_service(self):
        backend = Mock()
        backend.search.return_value = {'ok': True, 'matches': [], 'has_more': False,
                                     'next_offset': None, 'scan_complete': False, 'retrieval_method': 'test'}
        service = AgentService(data_root=self.base/'data', library_root=self.library,
                               document_retriever=backend, review_reports=False)
        self.addCleanup(service.close)
        service.open_session()
        result = execute_tool('search_documents', '{"keywords":["concept"]}', registry=service.tool_registry)
        self.assertEqual(result['retrieval_method'], 'test')
        backend.search.assert_called_once_with(self.library.resolve(), keywords=['concept'])
        self.assertEqual(self.execute('search_documents', {'keywords': ['记忆']})['retrieval_method'], 'keyword')

    def test_small_document_flow_after_session_restore(self):
        service = AgentService(data_root=self.base/'data', library_root=self.library, review_reports=False)
        self.addCleanup(service.close)
        sid = service.open_session().session_id
        service.close()
        service.open_session(sid)
        step = 0
        def chat(messages, tools, max_output_tokens):
            nonlocal step
            step += 1
            if step == 1:
                return tool_response('enable_tools', {'names': ['inspect_documents']}, step)
            if step == 2:
                return tool_response('inspect_documents', {'paths': ['small.md']}, step)
            if step == 3:
                self.assertEqual(json.loads(messages[-1]['content'])['strategy'], 'full_read')
                return tool_response('read_document', {'path': 'small.md'}, step)
            self.assertIn('recollection', json.loads(messages[-1]['content'])['content'])
            return response('全文已阅读')
        with patch.object(agent, 'chat', side_effect=chat):
            self.assertEqual(service.send_message('调查这份资料').status, 'completed')

    def test_task_can_exceed_eight_calls_and_respects_custom_limit(self):
        responses = [tool_response('calculate', {'operation': 'add', 'a': n, 'b': 1}, n) for n in range(9)]
        # 模型替身和执行器替身用于只验证额度，不消耗 API。
        with patch.object(agent, 'chat', side_effect=responses + [response('完成')]) as chat, \
             patch.object(agent, 'execute_tool', return_value={'ok': True, 'result': 1}):
            self.assertEqual(agent.run_turn([{'role': 'user', 'content': '多步任务'}], Mock()), '完成')
            self.assertEqual(chat.call_count, 10)
        trace = Mock()
        with patch.object(agent, 'chat', return_value=responses[0]) as chat, \
             patch.object(agent, 'execute_tool', return_value={'ok': True, 'result': 1}):
            result = agent.run_turn([{'role': 'user', 'content': '任务'}], trace, task_policy=TaskPolicy(2))
            self.assertIn('2次', result)
            self.assertEqual(chat.call_count, 2)
            trace.record.assert_any_call('run_end', status='iteration_limit', max_model_calls=2)

    def test_document_lookup_leaves_room_for_answer_and_optional_review(self):
        for question, draft, limit in [
                ('分析主要驱动因素', '分项贡献有据，整体归因仍缺证据。', 3),
                ('营业收入是多少？', '尚未取得营业收入数据。', 2)]:
            with self.subTest(question=question):
                replies = [tool_response('search_documents', {'keywords': ['收入']}, 1), response(draft)]
                if limit == 3:
                    replies.append(response('{"edits":[]}'))
                trace = Mock()
                with patch.object(agent, 'chat', side_effect=replies) as chat, patch.object(
                        agent, 'execute_tool', return_value={'ok': True, 'matches': []}) as execute:
                    answer = agent.run_turn([dict(role='user', content=question)], trace, task_policy=TaskPolicy(limit))
                if limit == 2:
                    self.assertIn('待核实', answer)
                    self.assertIn('指标、期间、单位和数值', answer)
                else:
                    self.assertEqual(answer, draft)
                execute.assert_called_once()
                self.assertEqual(chat.call_count, limit)
                closing = chat.call_args_list[1]
                self.assertNotIn('search_documents', [t['function']['name'] for t in closing.kwargs['tools']])
                trace.record.assert_any_call("answer_budget_reserved", remaining=limit - 1, iteration=2)

    def test_large_document_flow_uses_search_and_original_text(self):
        service = AgentService(data_root=self.base/'data', library_root=self.library, review_reports=False,
                               context_policy=replace(DEFAULT_POLICY, tool_batch_bytes=6000))
        self.addCleanup(service.close)
        service.open_session()
        step = 0
        def chat(messages, tools, max_output_tokens):
            nonlocal step
            step += 1
            self.assertLessEqual(estimate_input_bytes(messages, tools), 32768)
            if step == 1:
                return tool_response('enable_tools', {'names': ['inspect_documents']}, step)
            if step == 2:
                return tool_response('inspect_documents', {'paths': ['large.txt']}, step)
            if step == 3:
                self.assertEqual(json.loads(messages[-1]['content'])['entries'][0]['strategy'], 'search')
                return tool_response('search_documents', {'keywords': ['记忆'], 'limit': 1}, step)
            if step == 4:
                hit = json.loads(messages[-1]['content'])['matches'][0]
                return tool_response('read_file', {'path': hit['path'], 'start_line': hit['start_line'], 'max_lines': 10}, step)
            self.assertIn('长期记忆', json.loads(messages[-1]['content'])['content'])
            return response('已回读相关原文，未声称读完整个文件')
        with patch.object(agent, 'chat', side_effect=chat):
            self.assertEqual(service.send_message('调查大型资料').status, 'completed')

    def test_task_policy_and_cli_validation(self):
        for value in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                TaskPolicy(value)
        with patch('src.xinjue.interfaces.cli.AgentService') as service:
            service.return_value.sessions.return_value = []
            main(['--max-model-calls', '40', '--list-sessions'])
            self.assertEqual(service.call_args.kwargs['task_policy'].max_model_calls, 40)
        with patch('sys.stderr'), self.assertRaises(SystemExit) as error:
            main(['--max-model-calls', '0', '--list-sessions'])
        self.assertEqual(error.exception.code, 2)
